"""Executa uma análise completa do Gatekeeper contra o sistema real, sem depender do servidor web.

Uso:
    python3 scripts/run_deep_analysis.py <requirements.pdf> <activities.pdf> <base_url> <username>
A palavra-passe é lida da variável de ambiente GATEKEEPER_TARGET_PASSWORD (nunca persistida).
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from app.Models.config import load_named_config, load_system_config
from app.Services.pipeline.runner import run_pipeline
from app.Services.storage import RunStore


async def main() -> None:
    if len(sys.argv) < 5:
        raise SystemExit(
            "Uso: run_deep_analysis.py <requirements.pdf> <activities.pdf> <base_url> <username>"
        )
    requirements = Path(sys.argv[1]).expanduser().resolve()
    activities = Path(sys.argv[2]).expanduser().resolve()
    base_url = sys.argv[3]
    username = sys.argv[4]
    password = os.environ.get("GATEKEEPER_TARGET_PASSWORD", "")
    if not password:
        raise SystemExit("Defina GATEKEEPER_TARGET_PASSWORD no ambiente")

    config = load_named_config("system.yaml") if Path("config/system.yaml").exists() else load_system_config()
    config.auth.login_url = base_url
    from urllib.parse import urlsplit

    parts = urlsplit(base_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    config.base_url = origin
    if config.api_base:
        api_parts = urlsplit(config.api_base)
        path = api_parts.path.rstrip("/")
        config.api_base = f"{origin}{path}" if path else origin
    if config.auth.post_login_url:
        post_parts = urlsplit(config.auth.post_login_url)
        config.auth.post_login_url = f"{origin}{post_parts.path}"

    store = RunStore()
    state = await store.create(requirements.name, activities.name)
    run_dir = store.run_dir(state.id)
    (run_dir / "requirements.pdf").write_bytes(requirements.read_bytes())
    (run_dir / "activities.pdf").write_bytes(activities.read_bytes())

    print(f"RUN_ID={state.id}", flush=True)
    await run_pipeline(
        state.id,
        run_dir / "requirements.pdf",
        run_dir / "activities.pdf",
        config,
        username,
        password,
        "",
        store,
    )
    final = await store.get(state.id)
    print("FINAL_STATUS=", final.status if final else "?", flush=True)
    print("MESSAGE=", final.message if final else "", flush=True)
    if final and final.report:
        print("DECISION=", final.report.decision.value, flush=True)
        print("COVERAGE=", final.report.coverage, flush=True)
        print("REPORT_HTML=", run_dir / "report.html", flush=True)
        print("REPORT_PDF=", run_dir / "report.pdf", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
