import asyncio
from types import SimpleNamespace

from app.Models.config import AuthConfig, SystemConfig
from app.Models.domain import ExtraCheck, Step, StepType, TestCase, Verdict
from app.Services.pipeline.executor import Executor


class FakePage:
    def __init__(self, url: str = "https://alvo.exemplo.com/dashboard", body: str = "Conteudo OK") -> None:
        self.url = url
        self.body = body
        self.waits: list[int] = []
        self.storage: dict[str, dict[str, str]] = {"local": {}, "session": {}}
        self.goto_fail = False
        self.calls: list[str] = []

    async def goto(self, url: str, **kwargs: object) -> None:
        self.calls.append(f"goto:{url}")
        if self.goto_fail:
            raise RuntimeError("navigation failed")
        self.url = url

    async def wait_for_load_state(self, state: str, timeout: int = 8000) -> None:
        return None

    async def wait_for_timeout(self, ms: int) -> None:
        self.waits.append(ms)

    async def inner_text(self, selector: str) -> str:
        return self.body

    async def title(self) -> str:
        return "Dashboard"

    async def screenshot(self, path: str, full_page: bool = True) -> None:
        from pathlib import Path

        Path(path).write_bytes(b"png")

    async def evaluate(self, script: str, arg: object = None):
        if "localStorage" in script and isinstance(arg, str):
            return self.storage["local"].get(arg) or self.storage["session"].get(arg)
        return {"body": self.body, "navText": "", "main": self.body, "heads": []}


def test_empty_assert_steps_fail_and_wait_is_capped(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "u", "p")
    page = FakePage()
    ex.page = page

    ok, detail = asyncio.run(ex._run_step(Step(type=StepType.ASSERT_TEXT, expect="")))
    assert not ok
    assert "vazio" in detail

    ok, detail = asyncio.run(ex._run_step(Step(type=StepType.ASSERT_URL, expect="")))
    assert not ok
    assert "vazia" in detail

    ok, _ = asyncio.run(ex._run_step(Step(type=StepType.WAIT, value="999999")))
    assert ok
    assert page.waits == [15000]


def test_run_case_stops_after_failed_action_step(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "u", "p")
    page = FakePage()
    page.goto_fail = True
    ex.page = page

    case = TestCase(
        id="TC/01",
        title="Caso com falha inicial",
        steps=[
            Step(type=StepType.GOTO, target="/inicio"),
            Step(type=StepType.ASSERT_TEXT, expect="Dashboard"),
        ],
    )
    outcomes, evidence, _ = asyncio.run(ex.run_case(case))
    assert len(outcomes) == 1
    assert not outcomes[0].ok
    assert evidence and evidence[0].path == "evidence/tc_01.png"


def test_assert_json_nested_and_list(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "u", "p")
    ex._last_json = {"items": [{"id": 42, "status": "ok"}]}

    ok, _ = asyncio.run(ex._run_step(Step(type=StepType.ASSERT_JSON, target="items.0.id", expect="42")))
    assert ok
    ok, _ = asyncio.run(ex._run_step(Step(type=StepType.ASSERT_JSON, target="items.5.id", expect="42")))
    assert not ok


def test_capture_token_from_session_storage_and_plain_token(tmp_path):
    cfg = SystemConfig(
        base_url="https://alvo.exemplo.com",
        auth=AuthConfig(token_keys=["auth_session"]),
    )
    ex = Executor(cfg, tmp_path, "u", "p")
    page = FakePage()
    page.storage["session"]["auth_session"] = "opaque_session_token_123456"
    ex.page = page

    asyncio.run(ex._capture_token())
    assert ex._token == "opaque_session_token_123456"


def test_on_response_captures_graphql_and_api_subdomain(tmp_path):
    cfg = SystemConfig(base_url="https://alvo.exemplo.com")
    ex = Executor(cfg, tmp_path, "u", "p")

    r1 = SimpleNamespace(
        url="https://alvo.exemplo.com/graphql",
        status=200,
        request=SimpleNamespace(method="POST"),
    )
    r2 = SimpleNamespace(
        url="https://api.alvo.exemplo.com/v2/users",
        status=200,
        request=SimpleNamespace(method="GET"),
    )
    r3 = SimpleNamespace(
        url="https://alvo.exemplo.com/assets/app.js",
        status=200,
        request=SimpleNamespace(method="GET"),
    )
    ex._on_response(r1)
    ex._on_response(r2)
    ex._on_response(r3)
    assert [c["path"] for c in ex._api_calls] == ["/graphql", "/v2/users"]


def test_evaluate_check_api_and_ui(tmp_path):
    cfg = SystemConfig(
        base_url="https://alvo.exemplo.com",
        api_base="https://alvo.exemplo.com/api",
    )
    ex = Executor(cfg, tmp_path, "u", "p")
    ex.page = FakePage(body="X" * 80 + " Perfis de Acesso")

    class FakeHTTP:
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code

        async def request(self, method: str, url: str, headers=None):
            return SimpleNamespace(status_code=self.status_code)

    ex._http = FakeHTTP(404)  # type: ignore[assignment]
    res_api = asyncio.run(
        ex.evaluate_check(
            ExtraCheck(id="C1", title="API", kind="api", path="vehicles", expect_status=200)
        )
    )
    assert res_api["verdict"] == Verdict.NOT_IMPLEMENTED

    res_ui = asyncio.run(
        ex.evaluate_check(
            ExtraCheck(id="C2", title="UI", kind="ui", path="/perfis", expect_text="Perfis de Acesso")
        )
    )
    assert res_ui["verdict"] == Verdict.PASS
