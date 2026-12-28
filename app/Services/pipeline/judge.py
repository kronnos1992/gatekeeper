from __future__ import annotations

from app.Models.domain import Evidence, StepOutcome, StepType, TestCase, TestResult, Verdict
from app.Services.llm import LLMClient

VERIFICATION_STEPS = {
    StepType.ASSERT_TEXT.value,
    StepType.ASSERT_URL.value,
    StepType.ASSERT_JSON.value,
    StepType.API_CALL.value,
}


async def judge_case(
    case: TestCase,
    outcomes: list[StepOutcome],
    evidence: list[Evidence],
    observed: str,
    llm: LLMClient,
    activities: str = "",
) -> TestResult:
    base = dict(
        case_id=case.id,
        title=case.title,
        severity=case.priority,
        evidence=evidence,
        outcomes=outcomes,
    )

    if not outcomes:
        return TestResult(verdict=Verdict.UNVERIFIABLE, confidence=0.3, reasoning="Sem passos executaveis", **base)

    failed = [outcome for outcome in outcomes if not outcome.ok]
    if failed:
        detail = "; ".join(f"passo {o.step_index}: {o.detail}" for o in failed)
        return TestResult(verdict=Verdict.FAIL, confidence=0.75, reasoning=detail, **base)

    if llm.available() and case.expected:
        data = await llm.judge(case.title, case.expected, case.acceptance, observed, activities)
        if data:
            return TestResult(
                verdict=Verdict(data["verdict"]),
                confidence=float(data.get("confidence", 0.6)),
                reasoning=str(data.get("reasoning", "")),
                **base,
            )

    if not any(o.step_type in VERIFICATION_STEPS for o in outcomes):
        return TestResult(
            verdict=Verdict.UNVERIFIABLE,
            confidence=0.3,
            reasoning="Passos executados sem asserções nem chamadas API; não é possível aprovar automaticamente",
            **base,
        )

    return TestResult(
        verdict=Verdict.PASS,
        confidence=0.6,
        reasoning="Todos os passos de verificação passaram",
        **base,
    )
