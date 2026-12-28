from fastapi.testclient import TestClient

import app.Controllers.runs_controller as runs_controller
from app.server import create_app


async def _noop_pipeline(*args: object, **kwargs: object) -> None:
    return None


def _pdf_files() -> dict[str, tuple[str, bytes, str]]:
    return {
        "requirements": ("requisitos.pdf", b"%PDF-1.4 req", "application/pdf"),
        "activities": ("atividades.pdf", b"%PDF-1.4 act", "application/pdf"),
    }


def test_health_and_config():
    client = TestClient(create_app())
    assert client.get("/api/health").json()["status"] == "ok"
    assert "name" in client.get("/api/config").json()


def test_reject_non_pdf_upload():
    client = TestClient(create_app())
    files = {
        "requirements": ("notes.txt", b"hello", "text/plain"),
        "activities": ("atividades.pdf", b"%PDF-1.4 act", "application/pdf"),
    }
    response = client.post(
        "/api/runs", files=files, data={"username": "u", "password": "p"}
    )
    assert response.status_code == 400


def test_create_run_and_fetch(monkeypatch):
    monkeypatch.setattr(runs_controller, "run_pipeline", _noop_pipeline)
    client = TestClient(create_app())
    response = client.post(
        "/api/runs",
        files=_pdf_files(),
        data={"username": "u", "password": "p", "config": ""},
    )
    assert response.status_code == 200
    run_id = response.json()["id"]

    state = client.get(f"/api/runs/{run_id}").json()
    assert state["id"] == run_id
    assert state["status"] == "PENDING"
    assert state["requirements_name"] == "requisitos.pdf"
    assert state["activities_name"] == "atividades.pdf"


def test_missing_run_returns_404():
    client = TestClient(create_app())
    assert client.get("/api/runs/inexistente").status_code == 404


def test_base_url_overrides_config(monkeypatch):
    captured: list[object] = []

    async def _capture(*args: object, **kwargs: object) -> None:
        captured.append(args[3])

    monkeypatch.setattr(runs_controller, "run_pipeline", _capture)
    client = TestClient(create_app())
    response = client.post(
        "/api/runs",
        files=_pdf_files(),
        data={"base_url": "https://alvo.exemplo.com/login", "username": "u", "password": "p"},
    )
    assert response.status_code == 200
    assert captured
    config = captured[0]
    assert config.base_url == "https://alvo.exemplo.com"
    assert config.auth.login_url == "https://alvo.exemplo.com/login"
    assert config.api_base.startswith("https://alvo.exemplo.com")


def test_delete_run_and_sse_events(monkeypatch):
    monkeypatch.setattr(runs_controller, "run_pipeline", _noop_pipeline)
    client = TestClient(create_app())
    response = client.post("/api/runs", files=_pdf_files())
    run_id = response.json()["id"]

    cancel_resp = client.post(f"/api/runs/{run_id}/cancel")
    assert cancel_resp.status_code == 200

    with client.stream("GET", f"/api/runs/{run_id}/events") as sse:
        body = "".join(sse.iter_text())
    assert '"status": "FAILED"' in body
    assert '"results": []' in body

    del_resp = client.delete(f"/api/runs/{run_id}")
    assert del_resp.status_code == 200
    assert client.get(f"/api/runs/{run_id}").status_code == 404
