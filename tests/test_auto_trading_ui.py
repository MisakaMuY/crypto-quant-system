from app.pages.auto_trading import AutoTradingPage
from execution.history import AuditEvent, DemoHistory


def test_local_paper_entry_is_available_without_admission_or_credentials(qapp, tmp_path):
    path = tmp_path / "demo.sqlite"
    page = AutoTradingPage(path)
    assert page.amount.value() == 100 and page.leverage.value() == 3
    assert page.leverage.maximum() == 100
    assert page.start_button.isEnabled() and not path.exists()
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
    assert page.start_button.isEnabled()


def test_unreadable_history_keeps_trading_disabled(qapp, tmp_path):
    path = tmp_path / "broken.sqlite"
    path.write_bytes(b"not a sqlite database")
    page = AutoTradingPage(path)
    assert not page.start_button.isEnabled()
    assert "交易历史暂时无法读取" in page.status.text()


def test_local_status_exposes_virtual_balance_and_complete_candidate_reason(
    qapp, tmp_path, monkeypatch
):
    import time

    from app.pages import auto_trading
    from execution.runtime_store import RuntimeStore

    path = tmp_path / "local-paper" / "history.sqlite3"
    store = RuntimeStore(path)
    reason = "RESEARCH_SIGNAL:VOLUME_NOT_CONFIRMED"
    store.begin(
        "test",
        {
            "status": "LOCAL_PAPER_RUNNING",
            "heartbeat_ms": time.time_ns() // 1_000_000,
            "execution_enabled": True,
            "virtual_cash": "1000",
            "local_closed_positions": 0,
            "scan": {
                "rows": [
                    {
                        "instrument": "BTC-USDT-SWAP",
                        "regime": "TREND",
                        "decision": "NO_TRADE",
                        "reason": reason,
                    }
                ]
            },
        },
    )
    monkeypatch.setattr(auto_trading, "latest_history_path", lambda: path)
    page = AutoTradingPage()
    assert "虚拟现金 1000.0000 USDT" in page.runtime_status.text()
    assert "当前空仓" in page.runtime_status.text()
    assert page.candidates.item(0, 4).text().startswith("策略条件尚未满足，保持空仓")
    assert page.candidates.item(0, 4).toolTip() == reason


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
