import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from app.amount_input import AmountInput


@pytest.mark.parametrize("method", ["type", "paste"])
def test_oversized_amount_commits_ceiling_instead_of_rejecting_last_digit(qapp, method):
    spin = AmountInput()
    spin.setRange(1, 1_000_000)
    spin.setDecimals(2)
    spin.setSuffix(" USDT")
    spin.setValue(100)
    capped = []
    spin.capped.connect(capped.append)
    spin.lineEdit().selectAll()
    if method == "type":
        QTest.keyClicks(spin.lineEdit(), "2500000")
    else:
        qapp.clipboard().setText("2500000.50")
        spin.lineEdit().paste()
    assert "2500000" in spin.lineEdit().text()
    QTest.keyClick(spin.lineEdit(), Qt.Key.Key_Return)
    assert spin.value() == 1_000_000 and capped == [1_000_000]
    assert "1000000.00" in spin.text()


def test_native_account_ceiling_is_rounded_down_and_only_changes_editable_draft(
    qapp, tmp_path, monkeypatch
):
    from app.pages import okx_trading

    monkeypatch.setattr(okx_trading, "okx_history_path", lambda: None)
    page = okx_trading.OkxTradingPage(env_path=tmp_path / "missing.env")
    page.account_read = {
        "connected": True,
        "mode": "demo",
        "available_usdt": "94996.5199",
        "observed_at_ms": time.time_ns() // 1_000_000,
    }
    page.amount.lineEdit().selectAll()
    QTest.keyClicks(page.amount.lineEdit(), "200000")
    QTest.keyClick(page.amount.lineEdit(), Qt.Key.Key_Return)
    assert page.amount.value() == 94996.51
    assert "94996.51" in page.amount_notice.text()
    assert page._service_pid is None and not page.start_button.isEnabled()
    page.account_read["observed_at_ms"] = 0
    assert page.amount_limit() == 1_000_000
    page.account_read.update(available_usdt="0.50", observed_at_ms=time.time_ns() // 1_000_000)
    # An account below the 1 USDT minimum cannot be rounded up into a tradable balance.
    page.amount.setValue(100)
    page._commit_amount()
    assert page.amount.value() == 100


def test_raw_typing_marks_draft_before_delayed_commit(qapp, tmp_path, monkeypatch):
    from app.pages import auto_trading

    monkeypatch.setattr(auto_trading, "latest_history_path", lambda: None)
    page = auto_trading.AutoTradingPage(tmp_path / "unused.sqlite3")
    page.amount.lineEdit().selectAll()
    QTest.keyClicks(page.amount.lineEdit(), "9999999")
    assert page._editing_settings
    page.poll_service()
    assert "9999999" in page.amount.lineEdit().text()
    page.amount.interpretText()
    assert page.amount.value() == 1_000_000
