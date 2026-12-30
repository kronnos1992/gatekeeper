import asyncio
from pathlib import Path

from app.Models.domain import RunStatus, Step, StepType, TestCase, Verdict
from app.Services.llm import _chunks
from app.Services.pipeline import runner
from app.Services.storage import RunStore


def test_llm_chunks_cover_whole_document():
    text = "a" * 25000
    parts = _chunks(text, size=10000, overlap=500)
    assert len(parts) > 2
    assert parts[0].startswith("a")
    assert parts[-1].endswith("a")
    assert len(_chunks("pequeno", size=10000)) == 1


def test_case_is_executable():
    plain = TestCase(id="C1", title="T", steps=[Step(type=StepType.GOTO, target="")])
    assert not runner._case_is_executable(plain)
    assert runner._case_is_executable(
        TestCase(id="C2", title="T", steps=[Step(type=StepType.ASSERT_TEXT, expect="ok")])
    )
    assert runner._case_is_executable(
        TestCase(id="C3", title="T", steps=[Step(type=StepType.GOTO, target="/dashboard")])
    )


class NoLLM:
    def available(self) -> bool:
        return False


class FakeExecutor:
    async def run_case(self, case: TestCase):
        return [], [], "obs"


def test_crawl_cases_do_not_false_pass(tmp_path):
    store = RunStore(tmp_path)

    async def flow() -> None:
        state = await store.create("req.pdf", "act.pdf")
        cases = [TestCase(id="TC-001", title="Gestão de perfis", priority="medium")]
        findings = [
            {"path": "/administracao/perfis", "label": "Perfis", "module": "Perfis", "rendered": True}
        ]
        results = await runner._evaluate_crawl_cases(
            state.id, store, FakeExecutor(), cases, findings, [("Perfis", "concluido")], NoLLM(), ""
        )
        assert results[0].verdict == Verdict.UNVERIFIABLE
        assert "não é possível confirmar" in results[0].reasoning

    asyncio.run(flow())


def test_crawl_cases_propagate_failing_page(tmp_path):
    store = RunStore(tmp_path)

    async def flow() -> None:
        state = await store.create("req.pdf", "act.pdf")
        cases = [TestCase(id="TC-001", title="Gestão de perfis", priority="high")]
        findings = [
            {
                "path": "/administracao/perfis",
                "label": "Perfis",
                "module": "Perfis",
                "rendered": False,
                "verdict": Verdict.FAIL,
            }
        ]
        results = await runner._evaluate_crawl_cases(
            state.id, store, FakeExecutor(), cases, findings, [("Perfis", "concluido")], NoLLM(), ""
        )
        assert results[0].verdict == Verdict.FAIL

    asyncio.run(flow())


def test_crawl_cases_propagate_failing_page_without_prepopulated_verdict(tmp_path):
    store = RunStore(tmp_path)

    async def flow() -> None:
        state = await store.create("req.pdf", "act.pdf")
        finding = {
            "path": "/administracao/perfis",
            "label": "Perfis",
            "module": "Perfis",
            "rendered": True,
            "em_breve": True,
            "api_error": False,
        }
        runner._finding_result(1, finding)
        assert finding["verdict"] == Verdict.NOT_IMPLEMENTED

        cases = [TestCase(id="TC-001", title="Perfis", priority="high")]
        results = await runner._evaluate_crawl_cases(
            state.id, store, FakeExecutor(), cases, [finding], [("Perfis", "concluido")], NoLLM(), ""
        )
        assert results[0].verdict == Verdict.NOT_IMPLEMENTED

    asyncio.run(flow())


def test_run_pipeline_preserves_original_pdf_names(tmp_path, monkeypatch):
    from app.Models.config import SystemConfig
    from app.Models.domain import StepOutcome

    store = RunStore(tmp_path)

    class MockExecutor:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def login(self):
            return None

        async def run_case(self, case: TestCase):
            return (
                [StepOutcome(step_index=0, step_type="assert_text", ok=True, detail="ok")],
                [],
                "obs",
            )

        async def run_agent_case(self, case: TestCase, llm=None, **kwargs):
            outcomes, evidence, observed = await self.run_case(case)
            return outcomes, evidence, observed, {"verdict": "PASS", "confidence": 0.9, "reasoning": "ok"}

    async def fake_pdf(run_dir: Path) -> Path:
        p = run_dir / "report.pdf"
        p.write_bytes(b"%PDF-1.4")
        return p

    from app.Models import config as config_mod
    from app.Services.pipeline import ingest as ingest_mod

    monkeypatch.setattr(runner, "Executor", MockExecutor)
    monkeypatch.setattr(runner, "extract_text", lambda _p: "1. Login\nfaz login")
    monkeypatch.setattr(ingest_mod, "extract_text", lambda _p: "1. Login\nfaz login")
    monkeypatch.setattr(runner, "render_pdf", fake_pdf)
    monkeypatch.setattr(config_mod, "_load_dotenv", lambda _root: None)
    for k in (
        "GEMINI_API_KEY", "OPENAI_API_KEY", "GATEKEEPER_LLM_API_KEY",
        "GATEKEEPER_LLM_BASE_URL", "GATEKEEPER_LLM_MODEL",
        "GATEKEEPER_LLM_PROVIDERS", "GATEKEEPER_LLM_API_KEYS",
        "GATEKEEPER_LLM_MODELS", "GATEKEEPER_LLM_BASE_URLS",
        "GATEKEEPER_LLM_FALLBACK_MODEL", "GATEKEEPER_LLM_FALLBACK_BASE_URL",
    ):
        monkeypatch.delenv(k, raising=False)

    async def flow() -> None:
        state = await store.create("Manual_Requisitos_v2.pdf", "Atividades_Dez.pdf")
        run_dir = store.run_dir(state.id)
        req = run_dir / "requirements.pdf"
        act = run_dir / "activities.pdf"
        req.write_bytes(b"%PDF-1.4")
        act.write_bytes(b"%PDF-1.4")

        await runner.run_pipeline(
            state.id,
            req,
            act,
            SystemConfig(name="Demo", base_url="https://alvo.exemplo.com"),
            "u",
            "p",
            "",
            store,
        )
        final = await store.get(state.id)
        assert final is not None
        assert final.status == RunStatus.DONE
        assert final.report is not None
        assert final.report.requirements_ref == "Manual_Requisitos_v2.pdf"
        assert final.report.activities_ref == "Atividades_Dez.pdf"

    asyncio.run(flow())


def test_cancel_marks_run_failed(tmp_path):
    store = RunStore(tmp_path)

    async def flow() -> None:
        state = await store.create("req.pdf", "act.pdf")
        runner.request_cancel(state.id)
        try:
            runner._check_cancel(state.id)
            assert False, "deveria ter lançado RunCancelled"
        except runner.RunCancelled:
            pass
        await store.update(state.id, status=RunStatus.FAILED, error="Cancelada pelo utilizador")
        assert (await store.get(state.id)).status == RunStatus.FAILED
        return state.id

    asyncio.run(flow())
