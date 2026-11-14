import time

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QMainWindow, QMessageBox, QSystemTrayIcon

from app.financial import NEGATIVE, NEUTRAL, POSITIVE, color, signed
from app.main_window import MainWindow
from app.observations import ConnectionIndicator, ReadObserver
from app.pages.okx_trading import OkxTradingPage
from app.tray import WindowTray
from execution.okx_account import account_report, network_report
from tests.test_okx_demo_broker import Client, response


def test_display_snapshot_has_no_pending_order_reads_or_execution_authority(tmp_path):
    client = Client()
    client.privateGetAccountBalance = lambda _: response(
        {
            "details": [
                {"ccy": "USDT", "eq": "1000", "availEq": "800", "availBal": "799", "upl": "-2"}
            ]
        }
    )
    client.privateGetAccountPositions = lambda _: response(
        {
            "instId": "BTC-USDT-SWAP",
            "pos": "2",
            "markPx": "100",
            "upl": "-2",
            "uplRatio": "-0.01234",
            "posSide": "net",
        }
    )

    def forbidden(*_):
        raise AssertionError("Display refresh must not query orders or grant trading")

    client.privateGetTradeOrdersPending = forbidden
    report = account_report(tmp_path / ".env", "demo", factory=lambda *_: client, display_only=True)
    assert report["kind"] == "OKX_DISPLAY_ONLY_V1" and report["connected"]
    assert report["positions"][0]["return_percent"] == "-1.23400"
    assert report["positions"][0]["ownership"] == "NOT_RECONCILED"
    assert report["trade_authorization"] is False and "exposure" not in report
    assert client.creates == [] and client.leverages == []


def test_position_read_failure_cannot_become_flat_or_connected(tmp_path):
    client = Client()
    client.privateGetAccountBalance = lambda _: response(
        {"details": [{"ccy": "USDT", "eq": "1000", "availEq": "800", "availBal": "799"}]}
    )
    client.privateGetAccountPositions = lambda _: response(
        {"instId": "BTC-USDT-SWAP", "pos": "NaN"}
    )
    report = account_report(tmp_path / ".env", "demo", factory=lambda *_: client, display_only=True)
    assert not report["connected"] and "positions" not in report


@pytest.mark.parametrize(
    "value,expected",
    [
        ("2", POSITIVE),
        ("-1", NEGATIVE),
        (0, NEUTRAL),
        (None, NEUTRAL),
        ("NaN", NEUTRAL),
        ("Infinity", NEUTRAL),
    ],
)
def test_financial_palette_missing_is_neutral(value, expected):
    assert color(value) == expected
    if value is None:
        assert signed(value) == "—"


def test_fast_view_never_replaces_startup_account_authority(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("app.pages.okx_trading.okx_history_path", lambda: None)
    page = OkxTradingPage(env_path=tmp_path / "missing.env")
    report = {
        "kind": "OKX_DISPLAY_ONLY_V1",
        "mode": "demo",
        "connected": True,
        "trade_authorization": False,
        "observed_at_ms": time.time_ns() // 1_000_000,
        "equity_usdt": "123",
        "available_usdt": "100",
        "unrealized_pnl_usdt": "-1",
        "positions": [
            {
                "instrument": "BTC-USDT-SWAP",
                "mark_price": "101",
                "unrealized_pnl_usdt": "-1",
                "return_percent": "-0.5",
            }
        ],
    }
    page._receive_live_view(report)
    assert page.account_read is None and not page.start_button.isEnabled()
    assert "-1.0000" in page.overview.values[1].text()
    assert NEGATIVE in page.overview.values[1].styleSheet()
    assert page.live_positions.item(0, 3).text() == "-0.50"
    page._receive_live_view({"connected": False})
    assert page.live_positions.rowCount() == 1  # Last value retained, explicitly stale.
    assert "最后记录" in page.live_stamp.text()
    assert NEUTRAL in page.overview.values[1].styleSheet()
    page.exchange_mode.setCurrentIndex(1)
    assert page._live_view is None and page.live_positions.rowCount() == 0
    page._receive_live_view(report)  # A delayed demo response cannot leak into live mode.
    assert page._live_view is None


def test_connection_indicator_uses_measured_latency_and_unknown_failure(qapp):
    indicator = ConnectionIndicator()
    indicator.update_report({"kind": "OKX_NETWORK_V1", "connected": True, "latency_ms": 350})
    assert "顺畅" in indicator.title.text() and "350 ms" in indicator.detail.text()
    indicator.update_report({"kind": "OKX_NETWORK_V1", "connected": False})
    assert "失败" in indicator.title.text() and "350" not in indicator.detail.text()
    indicator.last_success = time.time() - 40
    indicator.observer.start = lambda *_: None
    indicator.refresh()
    assert "过期" in indicator.title.text()


def test_public_probe_uses_no_credentials_and_returns_roundtrip_latency():
    class Public:
        apiKey = secret = password = None
        publicGetPublicTime = staticmethod(lambda: response({"ts": "123456789"}))

    report = network_report(factory=Public)
    assert report["connected"] and report["latency_ms"] >= 0
    Public.apiKey = "SYNTHETIC"
    assert not network_report(factory=Public)["connected"]


def test_close_to_tray_restore_and_missing_tray_fallback(qapp, monkeypatch):
    window = QMainWindow()
    window.tray = WindowTray(window)
    monkeypatch.setattr(window.tray, "available", lambda: True)
    window.show()
    event = QCloseEvent()
    MainWindow.closeEvent(window, event)
    assert not event.isAccepted() and not window.isVisible()
    window.tray.activated(QSystemTrayIcon.ActivationReason.DoubleClick)
    assert window.isVisible()
    monkeypatch.setattr(window.tray, "available", lambda: False)
    event = QCloseEvent()
    MainWindow.closeEvent(window, event)
    assert event.isAccepted()
    window.tray.icon.hide()


def test_cancel_tray_exit_keeps_ui_and_background_untouched(qapp, monkeypatch):
    window = QMainWindow()
    tray = WindowTray(window)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    tray.request_exit()
    assert not tray.exiting


def test_observer_timeout_kills_only_owned_read_process(qapp):
    parent = QMainWindow()
    observer = ReadObserver(parent)

    class Process:
        killed = False

        class Finished:
            def connect(self, callback):
                pass

        finished = Finished()

        def kill(self):
            self.killed = True

        def deleteLater(self):
            pass

    process = Process()
    observer.process = process
    results = []
    observer.received.connect(results.append)
    observer.expire()
    assert process.killed and observer.process is None
    assert results[0]["reason"] == "READ_OBSERVER_TIMEOUT"


def test_alive_service_with_halted_controller_is_not_shown_as_trading_normally(qapp):
    from app.trade_overview import TradeOverview

    overview = TradeOverview()
    overview.update_view(
        {"controller_state": "HALTED_WITH_EXPOSURE"},
        active=True,
        balance="未读取",
        pnl="未读取",
        resume="",
    )
    assert "异常" in overview.state.text()
    assert "不能继续开仓" in overview.reason.text()


def test_unread_and_confirmed_flat_views_do_not_reserve_an_empty_table(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("app.pages.okx_trading.okx_history_path", lambda: None)
    page = OkxTradingPage(env_path=tmp_path / "missing.env")
    assert page.live_positions.isHidden() and not page.live_empty.isHidden()
    page._receive_live_view(
        {
            "kind": "OKX_DISPLAY_ONLY_V1",
            "mode": "demo",
            "connected": True,
            "trade_authorization": False,
            "observed_at_ms": time.time_ns() // 1_000_000,
            "equity_usdt": "100",
            "available_usdt": "100",
            "positions": [],
        }
    )
    assert page.live_positions.isHidden() and "当前无" in page.live_empty.text()
    page._receive_live_view({"connected": False})
    assert "最后记录" in page.live_empty.text()


def test_indicator_summarizes_warm_samples_separately_from_cold_connect(qapp):
    indicator = ConnectionIndicator()
    for ms in [300, 500, 400]:
        indicator.update_report(
            {"kind": "OKX_NETWORK_V1", "connected": True, "latency_ms": ms, "cold_latency_ms": 2200}
        )
    assert "400 ms" in indicator.detail.text() and "0/3" in indicator.detail.text()
    assert "2200" in indicator.toolTip() and "接口响应" in indicator.title.text()
