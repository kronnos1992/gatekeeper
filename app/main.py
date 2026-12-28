from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
from pathlib import Path

from app.Models.config import load_env


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_ready(port: int, timeout: float = 30.0) -> bool:
    import httpx

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            response = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1.0)
            if response.status_code == 200:
                return True
        except httpx.HTTPError:
            time.sleep(0.2)
    return False


def _serve(port: int) -> None:
    import uvicorn

    from app.server import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="info")


def _configure_frozen_browsers() -> None:
    if not getattr(sys, "frozen", False) or os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    bundled = Path(getattr(sys, "_MEIPASS", "")) / "playwright_browsers"
    if bundled.exists():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(bundled)


def main() -> None:
    _configure_frozen_browsers()
    parser = argparse.ArgumentParser(description="Gatekeeper")
    parser.add_argument("--server", action="store_true", help="Correr apenas o servidor (dev)")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()

    env = load_env()
    port = args.port or env.port or _free_port()

    if args.server:
        _serve(port)
        return

    import uvicorn
    import webview

    from app.server import create_app

    application = create_app()
    server = uvicorn.Server(
        uvicorn.Config(application, host="127.0.0.1", port=port, log_level="info")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    if not _wait_ready(port):
        raise SystemExit("Servidor nao arrancou")

    webview.create_window("Gatekeeper", f"http://127.0.0.1:{port}", width=1200, height=820)
    webview.start()
    server.should_exit = True
    thread.join(timeout=5.0)


if __name__ == "__main__":
    main()
