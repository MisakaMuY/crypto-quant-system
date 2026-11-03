from app.pages.okx_trading import OkxTradingPage
from execution.okx_account import account_client, account_report
from tests.test_okx_demo_broker import Client, response


def test_environment_specific_balance_reads_never_send_orders(tmp_path):
    client = Client()
    client.privateGetAccountBalance = lambda _: response(
        {"details": [{"ccy": "USDT", "eq": "1200", "availEq": "800", "availBal": "750"}]}
    )
    demo = account_report(tmp_path / ".env", "demo", factory=lambda *_: client)
    assert demo["connected"] and demo["available_usdt"] == "750"
    assert demo["execution_enabled"] is False and demo["live_execution_enabled"] is False
    assert "uid" not in demo and client.creates == [] and client.leverages == []
    assert demo["exposure"]["state"] == "OBSERVED_FLAT"
    assert demo["exposure"]["trade_authorization"] is False
    mismatch = account_report(tmp_path / ".env", "live", factory=lambda *_: client)
    assert not mismatch["connected"] and mismatch["reason"] == "ACCOUNT_ENVIRONMENT_MISMATCH"


def test_missing_real_read_credentials_cannot_reuse_demo_keys_or_construct_a_live_client(
    tmp_path, monkeypatch
):
    import pytest

    from execution.okx_demo import DemoTransportError

    path = tmp_path / ".env"
    path.write_text(
        "OKX_API_KEY=SYNTHETIC\nOKX_API_SECRET=SYNTHETIC\nOKX_API_PASSPHRASE=SYNTHETIC\n"
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("Cannot build a live client with demo credentials")

    monkeypatch.setattr("execution.okx_account.make_client", forbidden)
    with pytest.raises(DemoTransportError, match="LIVE_READ_CREDENTIALS_MISSING"):
        account_client(path, "live")


def test_live_cli_execution_has_no_route_even_when_user_selects_live(monkeypatch, capsys):
    from execution.__main__ import main

    def forbidden(*args, **kwargs):
        raise AssertionError("Cannot construct a trading account client for live")

    monkeypatch.setattr("execution.okx_account.account_client", forbidden)
    assert main(["okx-run", "--mode", "live"]) == 1
    assert "LIVE_EXECUTION_NOT_IMPLEMENTED_OR_AUTHORIZED" in capsys.readouterr().out


def test_exchange_page_defaults_to_demo_and_live_selection_cannot_start_or_show_local_data(
    qapp, tmp_path, monkeypatch
):
    monkeypatch.setattr("app.pages.okx_trading.okx_history_path", lambda: None)
    page = OkxTradingPage(env_path=tmp_path / "missing.env")
    assert page.exchange_mode.currentData() == "demo"
    assert page.allocation_mode.currentData() == 1
    assert not page.start_button.isEnabled()
    page.exchange_mode.setCurrentIndex(1)
    assert page.session_path() is None
    assert not page.start_button.isEnabled() and not page.resume_button.isEnabled()
    assert page.table.rowCount() == 0 and "仅可读取资金" in page.runtime_status.text()


def test_read_account_rejects_withdraw_permission_and_unknown_money(tmp_path):
    client = Client()
    client.privateGetAccountConfig = lambda: response(
        {"uid": "123", "perm": "read_only,trade,withdraw", "acctLv": "2", "posMode": "net_mode"}
    )
    report = account_report(tmp_path / ".env", "demo", factory=lambda *_: client)
    assert report["reason"] == "API_PERMISSIONS_UNSAFE_OR_UNKNOWN"
    client.privateGetAccountConfig = lambda: response(
        {"uid": "123", "perm": "read_only,trade", "acctLv": "2", "posMode": "net_mode"}
    )
    client.privateGetAccountBalance = lambda _: response(
        {"details": [{"ccy": "USDT", "eq": "1000", "availEq": "", "availBal": "1000"}]}
    )
    assert (
        account_report(tmp_path / ".env", "demo", factory=lambda *_: client)["connected"] is False
    )


def test_exchange_connection_never_replaces_local_session(tmp_path, monkeypatch):
    import json

    from execution import service
    from execution.runtime_store import RuntimeStore

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    base = tmp_path / "CryptoQuantSystem"
    local = base / "local-paper" / "test" / "history.sqlite3"
    RuntimeStore(local)
    latest = base / "demo-session.json"
    latest.write_text(json.dumps({"history_path": str(local)}), encoding="utf-8")
    before = latest.read_bytes()
    monkeypatch.setattr(service, "LATEST", latest)
    monkeypatch.setattr(service, "OKX_LATEST", base / "okx-demo-session.json")
    monkeypatch.setattr(service, "client_from_local_env", lambda _: Client())
    _client, store, _account = service.connect_store(tmp_path / "ignored.env")
    assert latest.read_bytes() == before
    assert service.latest_history_path() == local
    assert service.okx_history_path() == store.path


def test_read_only_exposure_keeps_signed_positions_and_never_claims_ownership():
    from execution.okx_account import exposure_report

    client = Client()
    client.positions = [
        {"instId": "BTC-USDT-SWAP", "pos": "-2", "posSide": "net", "mgnMode": "cross"}
    ]
    client.algos = [{"ordType": "trigger"}]
    report = exposure_report(client)
    assert report["complete"] and report["state"] == "EXPOSURE_REQUIRES_RECONCILIATION"
    assert report["positions"][0]["signed_contracts"] == "-2"
    assert report["positions"][0]["ownership"] == "NOT_RECONCILED"
    assert report["pending_orders_present"] and not report["trade_authorization"]
    assert not client.creates and not client.cancels and not client.leverages


def test_exposure_failure_or_invalid_quantity_is_unknown_not_flat():
    from execution.okx_account import exposure_report

    client = Client()
    for value in (None, "", "NaN", True):
        client.positions = [{"instId": "BTC-USDT-SWAP", "pos": value}]
        report = exposure_report(client)
        assert not report["complete"] and report["positions"] is None
        assert report["pending_orders_present"] is None
    client.positions = []
    client.privateGetTradeOrdersAlgoPending = lambda _: {"code": "500", "data": []}
    assert exposure_report(client)["state"] == "ACCOUNT_EXPOSURE_UNKNOWN"


def test_pause_explanation_does_not_hide_unreconciled_exposure(qapp, tmp_path, monkeypatch):
    import time

    from execution.runtime_store import RuntimeStore

    path = tmp_path / "history.sqlite3"
    store = RuntimeStore(path)
    store.begin(
        "owner",
        {
            "kind": "DEMO_RUNTIME_V1",
            "status": "OBSERVING_NO_ORDERS",
            "controller_state": "HALTED_WITH_EXPOSURE",
            "heartbeat_ms": time.time_ns() // 1000000,
            "positions": [],
            "blockers": ["USER_PAUSED_NEW_ENTRIES"],
        },
    )
    monkeypatch.setattr("app.pages.okx_trading.okx_history_path", lambda: path)
    page = OkxTradingPage(env_path=tmp_path / ".env")
    assert "账本核对" in page.runtime_status.text()
    assert "账户持仓/挂单" in page.account_exposure_label.text()
