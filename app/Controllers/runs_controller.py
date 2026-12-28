from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from app.Models.config import (
    load_env,
    load_named_config,
    validate_system_config_urls,
    validate_target_url,
)
from app.Models.domain import RunState, RunStatus
from app.Services.pipeline.runner import request_cancel, run_pipeline
from app.Services.storage import get_store

router = APIRouter(prefix="/api/runs", tags=["runs"])


async def _read_pdf(upload: UploadFile, max_bytes: int) -> bytes:
    if not upload.filename or not upload.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=400, detail="Envie os dois ficheiros PDF (requisitos e atividades)"
        )
    chunks: list[bytes] = []
    total = 0
    while chunk := await upload.read(1024 * 1024):
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Ficheiro {upload.filename} excede o limite de {max_bytes // (1024 * 1024)} MB",
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    if len(data) < 8 or b"%PDF-" not in data[:1024]:
        raise HTTPException(status_code=400, detail=f"Ficheiro {upload.filename} não é um PDF válido")
    return data


@router.post("")
async def create_run(
    background: BackgroundTasks,
    requirements: UploadFile = File(...),
    activities: UploadFile = File(...),
    base_url: str = Form(""),
    username: str = Form(""),
    password: str = Form(""),
    totp: str = Form(""),
    config: str = Form(""),
    status_filter: str = Form(""),
    allow_mutations: str = Form(""),
) -> dict[str, str]:
    env = load_env()
    max_bytes = max(1, env.max_upload_mb) * 1024 * 1024
    requirements_bytes = await _read_pdf(requirements, max_bytes)
    activities_bytes = await _read_pdf(activities, max_bytes)

    try:
        system_config = load_named_config(config.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if allow_mutations.strip():
        system_config.allow_mutations = allow_mutations.strip().lower() in ("1", "true", "yes", "sim")

    provided_url = base_url.strip()
    if provided_url:
        try:
            provided_url = await asyncio.to_thread(
                validate_target_url, provided_url, env.allow_private_targets
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        system_config.auth.login_url = provided_url
        parts = urlsplit(provided_url)
        new_base = (
            f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else provided_url
        )
        system_config.base_url = new_base
        if system_config.api_base:
            api_parts = urlsplit(system_config.api_base)
            if api_parts.netloc and api_parts.netloc.lower() != parts.netloc.lower():
                api_path = api_parts.path.rstrip("/")
                system_config.api_base = f"{new_base}{api_path}" if api_path else new_base
        else:
            system_config.api_base = new_base
        if system_config.auth.post_login_url:
            post_parts = urlsplit(system_config.auth.post_login_url)
            if post_parts.netloc and post_parts.netloc.lower() != parts.netloc.lower():
                post_path = post_parts.path
                system_config.auth.post_login_url = f"{new_base}{post_path}" if post_path else new_base

    try:
        await asyncio.to_thread(
            validate_system_config_urls, system_config, env.allow_private_targets
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    store = get_store()
    state = await store.create(requirements.filename or "requirements.pdf", activities.filename or "")
    run_dir = store.run_dir(state.id)
    await asyncio.to_thread((run_dir / "requirements.pdf").write_bytes, requirements_bytes)
    await asyncio.to_thread((run_dir / "activities.pdf").write_bytes, activities_bytes)

    background.add_task(
        run_pipeline,
        state.id,
        run_dir / "requirements.pdf",
        run_dir / "activities.pdf",
        system_config,
        username,
        password,
        totp,
        store,
        status_filter=status_filter,
    )
    return {"id": state.id}


@router.get("")
async def list_runs() -> dict[str, list[dict[str, object]]]:
    store = get_store()
    runs = await store.list()
    return {
        "runs": [
            {
                "id": run.id,
                "status": run.status,
                "progress": run.progress,
                "message": run.message,
                "requirements_name": run.requirements_name,
                "activities_name": run.activities_name,
                "created_at": run.created_at,
                "decision": run.report.decision.value if run.report else None,
            }
            for run in runs
        ]
    }


@router.get("/{run_id}", response_model=RunState)
async def get_run(run_id: str) -> RunState:
    state = await get_store().get(run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Execução não encontrada")
    return state


@router.delete("/{run_id}")
async def delete_run(run_id: str) -> dict[str, str]:
    store = get_store()
    state = await store.get(run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Execução não encontrada")
    if state.status not in (RunStatus.DONE, RunStatus.FAILED):
        request_cancel(run_id)
    await store.delete(run_id)
    return {"status": "DELETED"}


@router.post("/{run_id}/cancel")
async def cancel_run(run_id: str) -> dict[str, str]:
    store = get_store()
    state = await store.get(run_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Execução não encontrada")
    if state.status in (RunStatus.DONE, RunStatus.FAILED):
        return {"status": state.status.value}
    request_cancel(run_id)
    await store.update(run_id, status=RunStatus.FAILED, message="Cancelada", error="Cancelada pelo utilizador")
    return {"status": "CANCELLED"}


@router.get("/{run_id}/events")
async def run_events(run_id: str) -> StreamingResponse:
    store = get_store()
    if await store.get(run_id) is None:
        raise HTTPException(status_code=404, detail="Execução não encontrada")

    async def stream():
        last_stamp = ""
        while True:
            current = await store.get(run_id)
            if current is None:
                break
            stamp = f"{current.updated_at}:{current.status}:{current.progress}:{len(current.results)}"
            if stamp != last_stamp:
                payload = json.dumps(
                    {
                        "status": current.status,
                        "progress": current.progress,
                        "message": current.message,
                        "error": current.error,
                        "results": [
                            {
                                "case_id": r.case_id,
                                "title": r.title,
                                "verdict": r.verdict.value,
                                "confidence": r.confidence,
                                "reasoning": r.reasoning,
                                "severity": r.severity,
                                "evidence": [ev.model_dump() for ev in r.evidence],
                            }
                            for r in current.results
                        ],
                    }
                )
                yield f"data: {payload}\n\n"
                last_stamp = stamp
            if current.status in (RunStatus.DONE, RunStatus.FAILED):
                break
            try:
                await store.wait_change(run_id, timeout=15.0)
            except asyncio.CancelledError:
                break

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/{run_id}/report")
async def get_report(run_id: str) -> dict[str, object]:
    state = await get_store().get(run_id)
    if state is None or state.report is None:
        raise HTTPException(status_code=404, detail="Relatório indisponível")
    return state.report.model_dump()


@router.get("/{run_id}/report.html")
async def get_report_html(run_id: str) -> FileResponse:
    store = get_store()
    if await store.get(run_id) is None:
        raise HTTPException(status_code=404, detail="Execução não encontrada")
    path = store.run_dir(run_id) / "report.html"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Relatório ainda não gerado")
    return FileResponse(path, media_type="text/html")


@router.get("/{run_id}/report.pdf")
async def get_report_pdf(run_id: str) -> FileResponse:
    from app.Services.pipeline.report import render_pdf

    store = get_store()
    if await store.get(run_id) is None:
        raise HTTPException(status_code=404, detail="Execução não encontrada")
    run_dir = store.run_dir(run_id)
    if not (run_dir / "report.html").exists():
        raise HTTPException(status_code=404, detail="Relatório ainda não gerado")
    path = run_dir / "report.pdf"
    if not path.exists():
        try:
            path = await render_pdf(run_dir)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Falha ao gerar PDF: {exc}") from exc
    return FileResponse(path, media_type="application/pdf", filename=f"relatorio-{run_id}.pdf")
