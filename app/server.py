from __future__ import annotations

import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from app.Controllers.config_controller import router as config_router
from app.Controllers.runs_controller import router as runs_router
from app.Models.config import load_env


class RunArtifacts(StaticFiles):
    """Serve apenas relatórios e evidências; nunca state.json nem PDFs de entrada."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        parts = [p for p in path.lstrip("/").split("/") if p]
        if (
            len(parts) < 2
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", parts[0])
            or any(".." in p for p in parts)
        ):
            raise HTTPException(status_code=404, detail="Artefacto indisponível")
        rest = parts[1:]
        allowed = rest in (["report.html"], ["report.pdf"]) or (
            rest[0] == "evidence" and len(rest) >= 2 and all("/" not in p and "\\" not in p for p in rest)
        )
        if not allowed:
            raise HTTPException(status_code=404, detail="Artefacto indisponível")
        response = await super().get_response(path, scope)
        if rest[0] == "evidence" and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def create_app() -> FastAPI:
    env = load_env()
    application = FastAPI(title="Gatekeeper", version="0.1.0")
    application.add_middleware(GZipMiddleware, minimum_size=500)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(config_router)
    application.include_router(runs_router)

    runs_dir = Path(env.runs_dir)
    runs_dir.mkdir(parents=True, exist_ok=True)
    application.mount("/runs", RunArtifacts(directory=runs_dir), name="runs")

    views = Path(env.web_dist)
    if views.exists():
        application.mount("/", StaticFiles(directory=str(views), html=True), name="views")

    return application


_app: FastAPI | None = None


def __getattr__(name: str) -> object:
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
