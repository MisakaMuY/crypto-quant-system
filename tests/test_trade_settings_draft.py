import time

from PySide6.QtTest import QTest

from app.pages import auto_trading
from execution.runtime_store import RuntimeStore


def test_running_settings_can_be_drafted_without_poll_overwrite_or_runtime_mutation(
    qapp, tmp_path, monkeypatch
):
    path = tmp_path / "local-paper/history.sqlite3"
    store = RuntimeStore(path)
    store.begin(
        "test",
        {
            "status": "LOCAL_PAPER_RUNNING",
            "heartbeat_ms": time.time_ns() // 1_000_000,
            "investment": "100",
            "leverage": 3,
            "max_positions": 5,
            "universe_mode": "NORMAL",
        },
    )
    monkeypatch.setattr(auto_trading, "latest_history_path", lambda: path)
    page = auto_trading.AutoTradingPage()
    assert page.amount.isEnabled()
    before = store.snapshot()
    assert page.amount.isEnabled() and page.leverage.isEnabled()
    page.amount.lineEdit().selectAll()
    QTest.keyClicks(page.amount.lineEdit(), "350")
    page.amount.interpretText()
    page.leverage.setValue(7)
    page.universe_mode.setCurrentIndex(1)
    page.poll_service()
    assert page.amount.value() == 350 and page.leverage.value() == 7
    assert page.universe_mode.currentData() == "MAINSTREAM"
    assert "100 USDT" in page.running_settings.text()
    assert "尚未应用" in page.settings_note.text()
    assert not page.start_button.isEnabled()
    assert store.snapshot() == before
    page.cancel_settings_button.click()
    assert page.amount.value() == 100 and page.leverage.value() == 3
    assert page.amount.isEnabled()


def test_native_single_position_limit_remains_locked_in_draft(qapp, tmp_path, monkeypatch):
    from app.pages import okx_trading

    monkeypatch.setattr(okx_trading, "okx_history_path", lambda: None)
    page = okx_trading.OkxTradingPage(env_path=tmp_path / "missing.env")
    page.edit_settings_button.click()
    assert page.amount.isEnabled() and page.leverage.isEnabled()
    assert not page.allocation_mode.isEnabled()
    assert page.allocation_mode.currentData() == 1
