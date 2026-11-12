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


def test_active_annotation_never_constructs_strategy_or_changes_trade_decision():
    class Plugin:
        spec = SimpleNamespace(execution_interval_ms=900000)

        def __init__(self):
            raise AssertionError("Status projection must not execute a strategy")

    bindings = {"P": (Plugin, {}, "TRANSITION")}
    scan = {
        "decision_at_ms": 1200000,
        "rows": [
            {"regime": "TRANSITION", "reason": "PLAN_EVALUATION_REQUIRED", "decision": "NO_TRADE"},
            {
                "regime": "TREND",
                "reason": "RESEARCH_SIGNAL:ENTRY",
                "decision": "LONG",
                "plan_hash": "frozen",
            },
            {"regime": "UNKNOWN", "reason": "CLOSED_HISTORY_UNKNOWN", "decision": "NO_TRADE"},
        ],
    }
    live_plans.annotate_analysis(scan, bindings, final=True)
    assert scan["rows"][0]["reason"] == "WAIT_STRATEGY_BAR_CLOSE"
    assert scan["rows"][0]["next_decision_at_ms"] == 1800000
    assert scan["rows"][1]["decision"] == "LONG" and scan["rows"][1]["plan_hash"] == "frozen"
    assert scan["rows"][2]["reason"] == "CLOSED_HISTORY_UNKNOWN"
    assert scan["analysis_progress"] == {"completed": 3, "total": 3}
    due = {
        "decision_at_ms": 1800000,
        "rows": [
            {"regime": "TRANSITION", "reason": "PLAN_EVALUATION_REQUIRED", "decision": "NO_TRADE"},
        ],
    }
    live_plans.annotate_analysis(due, bindings)
    assert due["rows"][0]["analysis_status"] == "ANALYZING"
    assert due["analysis_progress"]["completed"] == 0
    live_plans.annotate_analysis(due, bindings, final=True)
    assert due["rows"][0]["analysis_status"] == "DEFERRED"
    assert due["rows"][0]["decision"] == "NO_TRADE"


def test_ui_projects_legacy_active_rows_without_writing_ledger(qapp, tmp_path, monkeypatch):
    import time

    from app.pages import auto_trading
    from execution.live_engine import deployed_plugins
    from execution.model_release import model_status
    from execution.runtime_store import RuntimeStore

    path = tmp_path / "history.sqlite3"
    store = RuntimeStore(path)
    store.begin(
        "test",
        {
            "status": "LOCAL_PAPER_RUNNING",
            "heartbeat_ms": time.time_ns() // 1000000,
            "model_deployment": model_status(
                {
                    name: binding
                    for name, binding in deployed_plugins().items()
                    if name
                    not in {
                        "STR036_SHORT_HORIZON_5M_RESEARCH",
                        "STR023_NR7_BREAKOUT_5M_RESEARCH",
                    }
                }
            ),
            "scan": {
                "decision_at_ms": 1200000,
                "rows": [
                    {
                        "instrument": "BTC-USDT-SWAP",
                        "regime": "TRANSITION",
                        "decision": "NO_TRADE",
                        "reason": "PLAN_EVALUATION_REQUIRED",
                    }
                ],
            },
        },
    )
    monkeypatch.setattr(auto_trading, "latest_history_path", lambda: path)
    page = auto_trading.AutoTradingPage()
    assert "收盘" in page.candidates.item(0, 4).text()
    assert page.candidates.item(0, 3).text() == "等待收盘"
    assert "00:30" in page.candidates.item(0, 4).text()
    assert "1/1" in page.runtime_status.text()
    assert store.snapshot()["scan"]["rows"][0]["reason"] == "PLAN_EVALUATION_REQUIRED"
