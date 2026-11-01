from app.pages.auto_trading import AutoTradingPage
from execution.history import AuditEvent, DemoHistory


def test_unadmitted_demo_entry_is_disabled_and_reading_does_not_create_history(qapp, tmp_path):
    path = tmp_path / "demo.sqlite"
    page = AutoTradingPage(path)
    assert page.amount.value() == 100 and page.leverage.value() == 3
    assert page.leverage.maximum() == 100
    assert not page.start_button.isEnabled() and not path.exists()
    assert "尚无通过验证的策略" in page.status.text()


def test_audit_history_is_displayed_without_enabling_orders(qapp, tmp_path):
    path = tmp_path / "demo.sqlite"
    history = DemoHistory(path)
    history.append(
        AuditEvent(
            "e1",
            "DISABLED",
            "START_DEMO_REQUESTED",
            1000,
            "RECONCILE",
            "CHECK_FIRST",
            "UNKNOWN",
            symbol="BTC/USDT:USDT",
        )
    )
    page = AutoTradingPage(path)
    assert page.table.rowCount() == 1
    assert page.table.item(0, 1).text() == "BTC/USDT:USDT"
    assert not page.start_button.isEnabled()


def test_unreadable_history_keeps_trading_disabled(qapp, tmp_path):
    path = tmp_path / "broken.sqlite"
    path.write_bytes(b"not a sqlite database")
    page = AutoTradingPage(path)
    assert not page.start_button.isEnabled()
    assert "交易历史暂时无法读取" in page.status.text()


def test_verified_readonly_connection_binds_history_without_enabling_orders(qapp, tmp_path):
    path = tmp_path / "account-bound.sqlite"
    DemoHistory(path)
    page = AutoTradingPage(tmp_path / "old.sqlite")
    page._show_connection(
        {
            "connected": True,
            "history_path": str(path),
            "positions_open": False,
            "orders_open": False,
        }
    )
    assert page.history_path == path
    assert "账户已确认空仓" in page.status.text()
    assert not page.start_button.isEnabled()
    page._show_connection({"connected": False, "reason": "ACCOUNT_MODE_NOT_SUPPORTED"})
    assert "合约模式" in page.status.text()
    assert not page.start_button.isEnabled()
