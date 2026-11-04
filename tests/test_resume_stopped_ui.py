import time

from app.pages import okx_trading
from execution.runtime_store import RuntimeStore


def test_stopped_service_is_explicit_and_offer_is_read_only(qapp, tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    store = RuntimeStore(path)
    store.begin(
        "test",
        {
            "status": "STOPPED_FLAT_OBSERVER",
            "heartbeat_ms": time.time_ns() // 1_000_000,
            "investment": "146",
            "leverage": 1,
        },
    )
    store.control(stop=True)
    monkeypatch.setattr(okx_trading, "okx_history_path", lambda: path)
    page = okx_trading.OkxTradingPage(env_path=tmp_path / "missing.env")
    assert "服务已停止" in page.running_settings.text()
    assert "只读" in page.resume_button.text() and page.resume_button.isEnabled()
    called = []
    monkeypatch.setattr(okx_trading, "start_resume_check", lambda page, args: called.append(args))
    page.resume_service()
    assert "--check-only" in called[0]
    assert store.snapshot()["pause_requested"] and store.snapshot()["stop_requested"]
    page.record_resume_result(
        {"ok": False, "reason": "DAILY_LOSS_LIMIT", "daily_loss_fraction": ".302834"}
    )
    page.poll_service()
    assert "30.2834%" in page.resume_result_label.text()
    assert "历史检查结果" in page.resume_result_label.text()


def test_active_service_recovery_does_not_offer_a_second_concurrent_check(
    qapp, tmp_path, monkeypatch
):
    path = tmp_path / "history.sqlite3"
    store = RuntimeStore(path)
    store.begin("test", {"status": "SCANNING", "heartbeat_ms": time.time_ns() // 1_000_000})
    store.control(pause=True)
    monkeypatch.setattr(okx_trading, "okx_history_path", lambda: path)
    page = okx_trading.OkxTradingPage(env_path=tmp_path / "missing.env")
    assert page.resume_button.text() == "人工复核后恢复"
    page._resume_process = object()
    page.poll_service()
    assert not page.resume_button.isEnabled()
    page._resume_process = None
