import asyncio

from app.Models.domain import StepOutcome, TestCase, Verdict
from app.Services.pipeline.judge import judge_case


class NoLLM:
    def available(self) -> bool:
        return False


class FakeLLM:
    def __init__(self, verdict: str) -> None:
        self.verdict = verdict

    def available(self) -> bool:
        return True

    async def judge(self, *args: object) -> dict[str, object]:
        return {"verdict": self.verdict, "confidence": 0.9, "reasoning": "fake"}


def _case() -> TestCase:
    return TestCase(id="TC-001", title="Login", expected="login ok")


def test_fail_on_failed_step():
    outcomes = [StepOutcome(step_index=0, step_type="goto", ok=False, detail="erro x")]
    result = asyncio.run(judge_case(_case(), outcomes, [], "obs", NoLLM()))
    assert result.verdict == Verdict.FAIL


def test_unverifiable_without_assertions():
    outcomes = [StepOutcome(step_index=0, step_type="goto", ok=True, detail="ok")]
    result = asyncio.run(judge_case(_case(), outcomes, [], "obs", NoLLM()))
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.confidence == 0.3


def test_pass_deterministic_with_assertion():
    outcomes = [
        StepOutcome(step_index=0, step_type="goto", ok=True, detail="ok"),
        StepOutcome(step_index=1, step_type="assert_text", ok=True, detail="'ok' presente"),
    ]
    result = asyncio.run(judge_case(_case(), outcomes, [], "obs", NoLLM()))
    assert result.verdict == Verdict.PASS
    assert result.confidence == 0.6


def test_unverifiable_when_no_steps():
    result = asyncio.run(judge_case(_case(), [], [], "obs", NoLLM()))
    assert result.verdict == Verdict.UNVERIFIABLE


def test_llm_verdict_is_used():
    outcomes = [StepOutcome(step_index=0, step_type="goto", ok=True, detail="ok")]
    result = asyncio.run(judge_case(_case(), outcomes, [], "obs", FakeLLM("PARTIAL")))
    assert result.verdict == Verdict.PARTIAL
    assert result.confidence == 0.9
