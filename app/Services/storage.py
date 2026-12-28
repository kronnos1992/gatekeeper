from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.Models.config import load_env
from app.Models.domain import RunState, RunStatus

logger = logging.getLogger(__name__)
_VALID_RUN_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_text(path: Path, content: str) -> None:
    tmp = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


class RunStore:
    def __init__(self, runs_dir: str | Path | None = None) -> None:
        base = Path(runs_dir) if runs_dir else Path(load_env().runs_dir)
        self.runs_dir = base
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._runs: dict[str, RunState] = {}
        self._lock = asyncio.Lock()
        self._waiters: dict[str, set[asyncio.Event]] = {}
        self._hydrate()

    def _notify(self, run_id: str) -> None:
        waiters = self._waiters.get(run_id)
        if not waiters:
            return
        for event in list(waiters):
            event.set()

    async def wait_change(self, run_id: str, timeout: float = 15.0) -> None:
        event = asyncio.Event()
        bucket = self._waiters.setdefault(run_id, set())
        bucket.add(event)
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            bucket.discard(event)
            if not bucket:
                self._waiters.pop(run_id, None)

    def _hydrate(self) -> None:
        for entry in sorted(self.runs_dir.iterdir()):
            if not entry.is_dir():
                continue
            state_path = entry / "state.json"
            if not state_path.exists():
                continue
            try:
                state = RunState.model_validate_json(state_path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                logger.warning("Estado inválido ignorado: %s", state_path)
                continue
            if state.status not in (RunStatus.DONE, RunStatus.FAILED):
                state = state.model_copy(
                    update={
                        "status": RunStatus.FAILED,
                        "message": "Interrompida",
                        "error": "Execução interrompida por reinício do serviço",
                        "updated_at": _now(),
                    }
                )
                self._persist(state)
            self._runs[state.id] = state

    def run_dir(self, run_id: str) -> Path:
        if not _VALID_RUN_ID.fullmatch(run_id or ""):
            raise ValueError("Identificador de execução inválido")
        path = self.runs_dir / run_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _persist(self, state: RunState) -> None:
        target = self.run_dir(state.id) / "state.json"
        _atomic_write_text(target, state.model_dump_json(indent=2))

    async def create(self, requirements_name: str, activities_name: str = "") -> RunState:
        async with self._lock:
            run_id = uuid4().hex[:12]
            stamp = _now()
            state = RunState(
                id=run_id,
                requirements_name=requirements_name,
                activities_name=activities_name,
                created_at=stamp,
                updated_at=stamp,
            )
            self._runs[run_id] = state
            await asyncio.to_thread(self._persist, state)
            return state

    async def get(self, run_id: str) -> RunState | None:
        if not _VALID_RUN_ID.fullmatch(run_id or ""):
            return None
        async with self._lock:
            state = self._runs.get(run_id)
            if state is not None:
                return state
            state = await asyncio.to_thread(self._read_sync, run_id)
            if state is not None:
                self._runs[run_id] = state
            return state

    async def list(self) -> list[RunState]:
        async with self._lock:
            return sorted(self._runs.values(), key=lambda s: s.created_at, reverse=True)

    async def update(self, run_id: str, **changes: object) -> RunState | None:
        if not _VALID_RUN_ID.fullmatch(run_id or ""):
            return None
        async with self._lock:
            state = self._runs.get(run_id)
            if state is None:
                state = await asyncio.to_thread(self._read_sync, run_id)
                if state is None:
                    return None
                self._runs[run_id] = state
            updated = state.model_copy(update={**changes, "updated_at": _now()})
            self._runs[run_id] = updated
            await asyncio.to_thread(self._persist, updated)
            self._notify(run_id)
            return updated

    async def delete(self, run_id: str) -> bool:
        if not _VALID_RUN_ID.fullmatch(run_id or ""):
            return False
        async with self._lock:
            existed = self._runs.pop(run_id, None) is not None
            target = self.runs_dir / run_id
            if target.exists():
                await asyncio.to_thread(shutil.rmtree, target, True)
                existed = True
            self._notify(run_id)
            return existed

    async def prune(self, max_runs: int) -> int:
        if max_runs <= 0:
            return 0
        async with self._lock:
            ordered = sorted(self._runs.values(), key=lambda s: s.created_at, reverse=True)
            finished = [s for s in ordered if s.status in (RunStatus.DONE, RunStatus.FAILED)]
            to_remove = finished[max_runs:]
            removed = 0
            for state in to_remove:
                self._runs.pop(state.id, None)
                target = self.runs_dir / state.id
                if target.exists():
                    await asyncio.to_thread(shutil.rmtree, target, True)
                removed += 1
            return removed

    def _read_sync(self, run_id: str) -> RunState | None:
        if not _VALID_RUN_ID.fullmatch(run_id or ""):
            return None
        state_path = self.runs_dir / run_id / "state.json"
        if not state_path.exists():
            return None
        try:
            return RunState.model_validate_json(state_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return None


_store: RunStore | None = None


def get_store() -> RunStore:
    global _store
    desired = Path(load_env().runs_dir)
    if _store is None or _store.runs_dir != desired:
        _store = RunStore(desired)
    return _store


def write_json(path: Path, data: object) -> None:
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2, default=str))
