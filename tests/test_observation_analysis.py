from decimal import Decimal
from types import SimpleNamespace

from execution import live_engine, live_plans


def test_observation_completes_analysis_without_entering_execution(monkeypatch):
    class Plugin:
        spec = SimpleNamespace(execution_interval_ms=900000)

    monkeypatch.setattr(live_engine, "research_versions", lambda: (("STRATEGY", "1"),))
    monkeypatch.setattr(
        live_engine, "deployed_plugins", lambda: {"STRATEGY": (Plugin, {}, "TREND")}
    )
    calls = []

    def freeze(*args, **kwargs):
        row = args[2]
        row.update(reason="RESEARCH_SIGNAL:BREAKOUT_NOT_CONFIRMED", decision="NO_TRADE")
        calls.append(row)

    monkeypatch.setattr(live_plans, "freeze_candidate", freeze)

    def scan(t, regime="TREND"):
        return {
            "decision_at_ms": t,
            "rows": [{"regime": regime, "reason": "PLAN_EVALUATION_REQUIRED"}],
        }

    progress = []
    first = scan(900000)
    live_plans.plan_observation(
        None, None, first, Decimal(100), 3, progress=lambda: progress.append(True)
    )
    assert first["rows"][0]["analysis_status"] == "COMPLETE" and len(calls) == 1
    assert len(progress) == 3
    assert first["analysis_progress"] == {"completed": 1, "total": 1}
    second = scan(1200000)
    live_plans.plan_observation(None, None, second, Decimal(100), 3)
    assert second["rows"][0]["next_decision_at_ms"] == 1800000
    assert second["rows"][0]["reason"] == "WAIT_STRATEGY_BAR_CLOSE" and len(calls) == 1
    third = scan(1800000, "RANGE")
    live_plans.plan_observation(None, None, third, Decimal(100), 3)
    assert third["rows"][0]["reason"] == "NO_STRATEGY_FOR_REGIME"


def test_stale_starting_record_is_not_rendered_as_running(qapp, tmp_path, monkeypatch):
    from app.pages import auto_trading
    from execution.runtime_store import RuntimeStore

    path = tmp_path / "history.sqlite3"
    store = RuntimeStore(path)
    store.begin("test", {"status": "STARTING", "heartbeat_ms": 1, "positions": []})
    monkeypatch.setattr(auto_trading, "latest_history_path", lambda: path)
    page = auto_trading.AutoTradingPage()
    assert "状态更新已中断" in page.runtime_status.text()
    monkeypatch.setattr(auto_trading, "latest_history_path", lambda: None)
    page._launch_requested_ms = 1
    page.poll_service()
    assert "超过1分钟" in page.runtime_status.text()
