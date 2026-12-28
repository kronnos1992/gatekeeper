from __future__ import annotations

import json
import unicodedata
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class Verdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    PARTIAL = "PARTIAL"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    BLOCKED = "BLOCKED"
    UNVERIFIABLE = "UNVERIFIABLE"


class Decision(str, Enum):
    APPROVE = "APPROVE"
    APPROVE_WITH_CONDITIONS = "APPROVE_WITH_CONDITIONS"
    REJECT = "REJECT"
    HOLD = "HOLD"


class StepType(str, Enum):
    GOTO = "goto"
    FILL = "fill"
    CLICK = "click"
    PRESS = "press"
    WAIT = "wait"
    ASSERT_TEXT = "assert_text"
    ASSERT_URL = "assert_url"
    API_CALL = "api_call"
    ASSERT_JSON = "assert_json"


class RunStatus(str, Enum):
    PENDING = "PENDING"
    INGESTING = "INGESTING"
    EXECUTING = "EXECUTING"
    JUDGING = "JUDGING"
    REPORTING = "REPORTING"
    DONE = "DONE"
    FAILED = "FAILED"


_PRIORITY_MAP = {
    "baixa": "low",
    "low": "low",
    "media": "medium",
    "medium": "medium",
    "alta": "high",
    "high": "high",
    "critica": "critical",
    "critical": "critical",
}


def _norm_priority(value: object) -> str:
    raw = str(value or "medium").strip()
    folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", raw) if not unicodedata.combining(ch)
    ).lower()
    return _PRIORITY_MAP.get(folded, "medium")


class Step(BaseModel):
    type: StepType
    target: str = ""
    value: str = ""
    expect: str = ""
    method: str = "GET"
    body: dict[str, Any] | None = None

    @field_validator("method", mode="before")
    @classmethod
    def _coerce_method(cls, v: object) -> str:
        text = str(v or "").strip().upper()
        return text or "GET"

    @field_validator("body", mode="before")
    @classmethod
    def _coerce_body(cls, v: object) -> dict[str, Any] | None:
        if v is None or v == "":
            return None
        if isinstance(v, dict):
            return v
        if isinstance(v, str):
            text = v.strip()
            if not text:
                return None
            try:
                parsed = json.loads(text)
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                return None
        return None


class TestCase(BaseModel):
    __test__ = False

    id: str
    title: str
    doc_ref: str = ""
    status: str = ""
    route_hint: str = ""
    mutates_data: bool = False
    preconditions: list[str] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)
    expected: str = ""
    acceptance: list[str] = Field(default_factory=list)
    priority: str = "medium"

    @field_validator("priority", mode="before")
    @classmethod
    def _coerce_priority(cls, v: object) -> str:
        return _norm_priority(v)


class StepOutcome(BaseModel):
    step_index: int
    step_type: str
    ok: bool
    detail: str = ""


class Evidence(BaseModel):
    kind: str
    path: str
    note: str = ""


class TestResult(BaseModel):
    __test__ = False

    case_id: str
    title: str
    verdict: Verdict
    confidence: float = 0.0
    severity: str = "medium"
    reasoning: str = ""
    evidence: list[Evidence] = Field(default_factory=list)
    outcomes: list[StepOutcome] = Field(default_factory=list)


class ExtraCheck(BaseModel):
    id: str
    title: str
    kind: str = "manual"
    path: str = ""
    expect_text: str = ""
    method: str = "GET"
    expect_status: int = 200
    verdict: Verdict = Verdict.UNVERIFIABLE
    on_fail: Verdict = Verdict.FAIL
    on_missing: Verdict = Verdict.NOT_IMPLEMENTED
    severity: str = "medium"
    note: str = ""


class Report(BaseModel):
    run_id: str
    system: str
    decision: Decision
    summary: str
    results: list[TestResult] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    requirements_ref: str = ""
    activities_ref: str = ""
    executed_at: str = ""
    methodology: str = ""
    environment: str = ""
    coverage: float = 0.0


class RunState(BaseModel):
    id: str
    status: RunStatus = RunStatus.PENDING
    progress: int = 0
    message: str = ""
    requirements_name: str = ""
    activities_name: str = ""
    cases: list[TestCase] = Field(default_factory=list)
    results: list[TestResult] = Field(default_factory=list)
    report: Report | None = None
    error: str = ""
    created_at: str = ""
    updated_at: str = ""
