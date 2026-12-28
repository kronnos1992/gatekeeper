import asyncio

import pytest

from app.Models.domain import RunStatus
from app.Services.storage import RunStore, get_store


def test_create_update_and_list(tmp_path):
    store = RunStore(tmp_path)

    async def flow() -> None:
        state = await store.create("doc.pdf")
        assert (tmp_path / state.id / "state.json").exists()

        updated = await store.update(state.id, progress=50, message="meio")
        assert updated is not None
        assert updated.progress == 50

        fetched = await store.get(state.id)
        assert fetched is not None
        assert fetched.message == "meio"

        runs = await store.list()
        assert runs[0].id == state.id

    asyncio.run(flow())


def test_rehydrates_from_disk_and_marks_interrupted(tmp_path):
    done = RunStore(tmp_path)

    async def seed() -> tuple[str, str]:
        finished = await done.create("a.pdf")
        await done.update(finished.id, status=RunStatus.DONE, progress=100)
        running = await done.create("b.pdf")
        await done.update(running.id, status=RunStatus.EXECUTING, progress=40)
        return finished.id, running.id

    finished_id, running_id = asyncio.run(seed())

    restarted = RunStore(tmp_path)

    async def check() -> None:
        finished = await restarted.get(finished_id)
        running = await restarted.get(running_id)
        assert finished is not None and finished.status == RunStatus.DONE
        assert running is not None and running.status == RunStatus.FAILED
        assert "interrompida" in (running.error or "").lower()
        assert len(await restarted.list()) == 2

    asyncio.run(check())


def test_run_dir_rejects_invalid_ids(tmp_path):
    store = RunStore(tmp_path)
    with pytest.raises(ValueError):
        store.run_dir("../escape")


def test_delete_and_prune(tmp_path):
    store = RunStore(tmp_path)

    async def flow() -> None:
        r1 = await store.create("a.pdf")
        await store.update(r1.id, status=RunStatus.DONE)
        r2 = await store.create("b.pdf")
        await store.update(r2.id, status=RunStatus.DONE)
        r3 = await store.create("c.pdf")
        await store.update(r3.id, status=RunStatus.EXECUTING)

        removed = await store.prune(max_runs=1)
        assert removed == 1
        assert await store.get(r3.id) is not None

        remaining = await store.list()
        assert len(remaining) == 2

        assert await store.delete(r3.id) is True
        assert await store.get(r3.id) is None

    asyncio.run(flow())


def test_get_store_reacts_to_runs_dir_env(tmp_path, monkeypatch):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    monkeypatch.setenv("GATEKEEPER_RUNS_DIR", str(dir_a))
    assert get_store().runs_dir == dir_a
    monkeypatch.setenv("GATEKEEPER_RUNS_DIR", str(dir_b))
    assert get_store().runs_dir == dir_b
