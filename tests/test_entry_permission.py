import time

import pytest

from app.entry_status import entry_permission_text


def ready(**changes):
    return dict(
        {
            "status": "OBSERVING_NO_ORDERS",
            "pause_requested": False,
            "stop_requested": False,
            "execution_enabled": True,
            "controller_state": "READY",
            "blockers": [],
        },
        **changes,
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"pause_requested": True},
        {"stop_requested": True},
        {"execution_enabled": False},
        {"controller_state": "HALTED_WITH_EXPOSURE"},
        {"circuit": {"latched": True}},
        {"blockers": ["ACCOUNT_MODE_NOT_SUPPORTED"]},
        {"pause_requested": None},
        {"status": "LOCAL_PAPER_DATA_UNKNOWN"},
    ],
)
def test_blocked_or_unknown_states_never_claim_entries_allowed(changes):
    assert "已允许" not in entry_permission_text(ready(**changes), active=True, reasons={})


def test_old_scan_pause_is_filtered_but_other_blockers_and_stale_heartbeat_remain():
    snapshot = ready(blockers=["USER_PAUSED_NEW_ENTRIES"])
    assert "已允许新开仓" in entry_permission_text(snapshot, active=True, reasons={})
    assert "已允许" not in entry_permission_text(snapshot, active=False, reasons={})
    snapshot["blockers"].append("CIRCUIT_BREAKER")
    assert "熔断" in entry_permission_text(
        snapshot, active=True, reasons={"CIRCUIT_BREAKER": "熔断"}
    )


def test_ui_pause_resume_transition_uses_live_flag_without_waiting_for_full_scan(
    qapp, tmp_path, monkeypatch
):
    from app.pages import auto_trading
    from execution.runtime_store import RuntimeStore

    path = tmp_path / "local-paper/history.sqlite3"
    store = RuntimeStore(path)
    payload = ready(
        status="LOCAL_PAPER_RUNNING",
        controller_state="PORTFOLIO_RUNNING",
        heartbeat_ms=time.time_ns() // 1_000_000,
        blockers=["USER_PAUSED_NEW_ENTRIES"],
    )
    store.begin("test", payload)
    store.control(pause=True)
    monkeypatch.setattr(auto_trading, "latest_history_path", lambda: path)
    page = auto_trading.AutoTradingPage()
    assert "新开仓已暂停" in page.runtime_status.text()
    store.control(pause=False)
    page.poll_service()
    assert "已允许新开仓" in page.runtime_status.text()
    assert "新开仓已暂停" not in page.runtime_status.text()
    payload["heartbeat_ms"] = 1
    store.publish("test", payload)
    page.poll_service()
    assert "已允许新开仓" not in page.runtime_status.text()
