import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.Controllers.runs_controller as runs_controller
from app.Models.config import (
    AuthConfig,
    SystemConfig,
    load_named_config,
    validate_system_config_urls,
    validate_target_url,
)
from app.server import create_app
from app.Services.pipeline.executor import Executor
from app.Services.storage import get_store


def _pdf_files() -> dict[str, tuple[str, bytes, str]]:
    return {
        "requirements": ("req.pdf", b"%PDF-1.4 req", "application/pdf"),
        "activities": ("act.pdf", b"%PDF-1.4 act", "application/pdf"),
    }


def test_named_config_rejects_traversal():
    with pytest.raises(ValueError):
        load_named_config("../pyproject.toml")
    with pytest.raises(ValueError):
        load_named_config("config/system.yaml")
    assert isinstance(load_named_config("system.example.yaml"), SystemConfig)
    assert isinstance(load_named_config(""), SystemConfig)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/login",
        "http://localhost:3000",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5",
        "http://user:pass@exemplo.com",
        "ftp://exemplo.com",
        "exemplo.com",
    ],
)
def test_validate_target_url_rejects_unsafe(url):
    with pytest.raises(ValueError):
        validate_target_url(url)


def test_validate_target_url_allows_public_and_override():
    assert validate_target_url("https://exemplo.com/login") == "https://exemplo.com/login"
    assert validate_target_url("http://127.0.0.1:3000", allow_private=True) == "http://127.0.0.1:3000"


async def _noop(*args: object, **kwargs: object) -> None:
    return None


def test_api_rejects_config_traversal(monkeypatch):
    monkeypatch.setattr(runs_controller, "run_pipeline", _noop)
    client = TestClient(create_app())
    response = client.post("/api/runs", files=_pdf_files(), data={"config": "../pyproject.toml"})
    assert response.status_code == 400


def test_api_rejects_private_target(monkeypatch):
    monkeypatch.setattr(runs_controller, "run_pipeline", _noop)
    client = TestClient(create_app())
    response = client.post("/api/runs", files=_pdf_files(), data={"base_url": "http://127.0.0.1:8000"})
    assert response.status_code == 400


def test_api_rejects_fake_pdf():
    client = TestClient(create_app())
    files = {
        "requirements": ("req.pdf", b"not a pdf at all", "application/pdf"),
        "activities": _pdf_files()["activities"],
    }
    response = client.post("/api/runs", files=files)
    assert response.status_code == 400


def test_api_rejects_oversized_pdf(monkeypatch):
    monkeypatch.setenv("GATEKEEPER_MAX_UPLOAD_MB", "0")
    client = TestClient(create_app())
    files = {
        "requirements": ("req.pdf", b"%PDF-1.4" + b"x" * (1024 * 1024), "application/pdf"),
        "activities": _pdf_files()["activities"],
    }
    response = client.post("/api/runs", files=files)
    assert response.status_code == 413


def test_runs_static_exposes_only_reports_and_evidence():
    import asyncio

    store = get_store()
    state = asyncio.run(store.create("req.pdf", "act.pdf"))
    run_dir = store.run_dir(state.id)
    (run_dir / "evidence").mkdir(exist_ok=True)
    (run_dir / "evidence" / "shot.png").write_bytes(b"png")
    (run_dir / "report.html").write_text("<p>ok</p>", encoding="utf-8")

    client = TestClient(create_app())
    assert client.get(f"/runs/{state.id}/report.html").status_code == 200
    assert client.get(f"/runs/{state.id}/evidence/shot.png").status_code == 200
    assert client.get(f"/runs/{state.id}/state.json").status_code == 404
    assert client.get(f"/runs/{state.id}/requirements.pdf").status_code == 404


def test_validate_target_url_rejects_ipv4_mapped_ipv6():
    with pytest.raises(ValueError):
        validate_target_url("http://[::ffff:127.0.0.1]/admin")


def test_validate_system_config_urls_rejects_private_yaml(monkeypatch):
    bad = SystemConfig(
        base_url="https://alvo.exemplo.com",
        api_base="http://127.0.0.1:8080/api",
        auth=AuthConfig(login_url="https://alvo.exemplo.com/login"),
    )
    with pytest.raises(ValueError):
        validate_system_config_urls(bad)

    monkeypatch.setattr(runs_controller, "load_named_config", lambda _name: bad)
    monkeypatch.setattr(runs_controller, "run_pipeline", _noop)
    client = TestClient(create_app())
    response = client.post("/api/runs", files=_pdf_files())
    assert response.status_code == 400


def test_executor_blocks_ssrf_step_urls_and_scopes_bearer_token(tmp_path):
    cfg = SystemConfig(
        base_url="https://alvo.exemplo.com",
        api_base="https://api.alvo.exemplo.com/v1",
    )
    ex = Executor(cfg, tmp_path, "u", "p", allow_private=False)
    ex._token = "secret-jwt"

    with pytest.raises(ValueError):
        ex._url("http://169.254.169.254/latest/meta-data")
    with pytest.raises(ValueError):
        ex._api_url("http://127.0.0.1:9000/internal")
    with pytest.raises(ValueError):
        ex._url("file:///etc/passwd")

    assert ex._auth_headers_for("https://api.alvo.exemplo.com/v1/users") == {
        "Authorization": "Bearer secret-jwt"
    }
    assert ex._auth_headers_for("https://outro.exemplo.com/steal") == {}


def test_executor_screenshot_sanitizes_traversal(tmp_path):
    saved: list[str] = []

    class FakePage:
        async def screenshot(self, path: str, full_page: bool = True) -> None:
            saved.append(path)
            Path(path).write_bytes(b"png")

    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "u", "p")
    ex.page = FakePage()

    rel = asyncio.run(ex._screenshot("../../etc/passwd"))
    assert rel == "evidence/etc_passwd.png"
    assert Path(saved[0]).resolve().parent == (tmp_path / "evidence").resolve()
