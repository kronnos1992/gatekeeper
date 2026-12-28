from app.Models.domain import TestResult, Verdict
from app.Services.pipeline.report import build_report, render_html


def _result(case_id: str, verdict: Verdict) -> TestResult:
    return TestResult(case_id=case_id, title=case_id, verdict=verdict, reasoning="x")


def test_approve_when_all_pass():
    report = build_report("r", "sys", [_result("tc1", Verdict.PASS), _result("tc2", Verdict.PASS)])
    assert report.decision.value == "APPROVE"


def test_reject_on_failure():
    report = build_report("r", "sys", [_result("tc1", Verdict.PASS), _result("tc2", Verdict.FAIL)])
    assert report.decision.value == "REJECT"
    assert any("tc2" in item for item in report.recommendations)


def test_conditions_on_partial_or_blocked():
    report = build_report("r", "sys", [_result("tc1", Verdict.PARTIAL)])
    assert report.decision.value == "APPROVE_WITH_CONDITIONS"


def test_hold_when_empty():
    report = build_report("r", "sys", [])
    assert report.decision.value == "HOLD"


def test_low_severity_failure_is_conditional():
    low = TestResult(case_id="tc1", title="tc1", verdict=Verdict.FAIL, severity="low", reasoning="x")
    report = build_report("r", "sys", [low])
    assert report.decision.value == "APPROVE_WITH_CONDITIONS"


def test_coverage_reported_and_summarised():
    results = [_result("tc1", Verdict.PASS), _result("tc2", Verdict.UNVERIFIABLE)]
    report = build_report("r", "sys", results)
    assert report.coverage == 0.5
    assert "50%" in report.summary
    assert any("cobertura" in item.lower() for item in report.recommendations)


def test_methodology_and_environment_are_stored():
    report = build_report("r", "sys", [_result("tc1", Verdict.PASS)], methodology="M", environment="E")
    assert report.methodology == "M"
    assert report.environment == "E"


def test_zero_coverage_unverifiable_returns_hold():
    report = build_report("r", "sys", [_result("tc1", Verdict.UNVERIFIABLE)])
    assert report.decision.value == "HOLD"
    assert report.coverage == 0.0


def test_all_not_implemented_returns_reject():
    report = build_report("r", "sys", [_result("tc1", Verdict.NOT_IMPLEMENTED)])
    assert report.decision.value == "REJECT"


def test_render_html_writes_html_and_json(tmp_path):
    report = build_report("run123", "Sistema X", [_result("tc1", Verdict.PASS)])
    html = render_html(report, tmp_path)
    assert "Sistema X" in html
    assert (tmp_path / "report.html").exists()
    assert (tmp_path / "report.json").exists()
