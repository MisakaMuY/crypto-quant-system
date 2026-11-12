from execution.history import DemoHistory
from execution.research_report import demo_research_report, failure_reason


def test_empty_demo_feedback_keeps_unknown_net_and_does_not_self_admit(tmp_path):
    report = demo_research_report(DemoHistory(tmp_path / "history.sqlite"))
    assert report["net_pnl"] is None and report["closed_positions"] == 0
    assert report["formal_admission"] is False and report["historical_validation_result"] is False


def test_failure_export_only_uses_known_internal_reasons_not_api_text():
    assert failure_reason(ValueError("Quote stale")) == ("EXECUTION", "QUOTE_STALE")
    assert failure_reason(RuntimeError("SECRET MUST NEVER LEAK")) == ("UNKNOWN", "RuntimeError")
