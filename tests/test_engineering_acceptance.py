import json
import time
from decimal import Decimal as D

import pytest

from execution.engineering_acceptance import AcceptanceClient, run_acceptance
from risk.engineering_session import AUTHORIZATION, EngineeringSession
from tests.test_live_demo_engine import ResearchClient
from tests.test_okx_demo_broker import response


def test_epoch_cannot_be_recreated_and_manual_changes_after_start_count(tmp_path):
    session = EngineeringSession(tmp_path / "acceptance.sqlite3")
    with pytest.raises(ValueError, match="AUTHORIZATION"):
        session.begin("", 1000, D(95000), "0" * 64)
    session.begin(AUTHORIZATION, 1000, D(95000), "0" * 64)
    assert session.observe(1001, D(95000)).daily_loss_fraction == 0
    state = session.observe(1002, D(94997))
    assert state.latched and state.daily_loss_fraction == D(".03")
    with pytest.raises(ValueError, match="NO_RESET"):
        session.begin(AUTHORIZATION, 1003, D(94997), "0" * 64)
    with pytest.raises(ValueError, match="EXPIRED"):
        session.observe(1_801_000, D(95000))


def test_entry_attempt_is_durable_and_never_retried_after_transport_timeout(tmp_path):
    session = EngineeringSession(tmp_path / "acceptance.sqlite3")
    session.begin(AUTHORIZATION, 1000, D(1000), "0" * 64)

    class Client:
        def create_order(self, *args):
            raise TimeoutError('SECRET; "code":"500"')

    client = AcceptanceClient(Client(), session)
    args = (
        "BTC/USDT:USDT",
        "limit",
        "buy",
        ".01",
        "100",
        {"marginMode": "isolated", "reduceOnly": False, "clientOrderId": "own-id"},
    )
    with pytest.raises(TimeoutError):
        client.create_order(*args)
    with pytest.raises(ValueError, match="ALREADY_ATTEMPTED"):
        client.create_order(*args)
    assert client.errors == [{"error_type": "TimeoutError", "codes": ["500"]}]
    assert session.snapshot()["entry_id"] == "own-id"


def fake_client():
    def clock():
        return time.time_ns() // 1_000_000

    client = ResearchClient(clock)
    client.started = clock()

    def history(_params):
        if len(client.creates) < 2:
            return response()
        return response(
            {
                "posId": "own-test-position",
                "instId": "BTC-USDT-SWAP",
                "instType": "SWAP",
                "ccy": "USDT",
                "mgnMode": "isolated",
                "posSide": "net",
                "type": "2",
                "cTime": str(clock()),
                "uTime": str(clock()),
                "closeTotalPos": client.creates[0][3],
                "openAvgPx": "196.8",
                "closeAvgPx": "196.5",
                "pnl": "-.001",
                "fee": "-.0001",
                "fundingFee": "0",
                "liqPenalty": "0",
                "settledPnl": "",
                "realizedPnl": "-.0011",
            }
        )

    client.privateGetAccountPositionsHistory = history
    return client


def test_engineering_entry_stop_exit_and_settlement_without_strategy_admission(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    client = fake_client()
    report = run_acceptance(client, tmp_path / "evidence", AUTHORIZATION)
    assert report["success"] and report["protection_confirmed"] and report["flat_after"]
    assert report["formal_admission"] is False and report["strategy_performance"] is False
    assert len(client.creates) == 2 and client.creates[-1][5]["reduceOnly"] is True
    assert client.creates[0][3] == ".001" or D(client.creates[0][3]) == D(".001")
    assert D(report["settlement"]["net_pnl"]) == D("-.0011")
    assert client.leverages[0][0] == 3
    stored = json.loads((tmp_path / "evidence/Acceptance.json").read_text(encoding="utf-8"))
    assert stored["success"] is True
    # A second command cannot create a fresh epoch or submit another entry.
    with pytest.raises(ValueError, match="NO_RESET"):
        run_acceptance(client, tmp_path / "second-evidence", AUTHORIZATION)
    assert len(client.creates) == 2


def test_native_page_displays_completed_engineering_test_separately(qapp, tmp_path, monkeypatch):
    from app.pages import okx_trading
    from execution.okx_demo import account_history_path

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    client = fake_client()
    run_acceptance(client, tmp_path / "evidence", AUTHORIZATION)
    monkeypatch.setattr(okx_trading, "okx_history_path", lambda: account_history_path("1234"))
    page = okx_trading.OkxTradingPage(env_path=tmp_path / "missing.env")
    page.poll_service()
    assert "工程验收已完成" in page.acceptance_label.text()
    assert "不是量策盈利成绩" in page.acceptance_label.text()


def test_manual_position_is_preserved_and_not_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    client = fake_client()
    client.positions = [
        {"instId": "BTC-USDT-SWAP", "pos": "-1", "posSide": "net", "mgnMode": "cross"}
    ]
    with pytest.raises(ValueError, match="PRESERVE_MANUAL"):
        run_acceptance(client, tmp_path / "blocked", AUTHORIZATION)
    assert not client.creates and not client.leverages


def test_wrong_authorization_never_constructs_broker_or_touches_account(tmp_path):
    with pytest.raises(ValueError, match="AUTHORIZATION"):
        run_acceptance(object(), tmp_path / "blocked", "")


def test_unverified_stop_triggers_only_owned_reduce_only_exit(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    client = fake_client()
    original = client.create_order

    def missing_stop(*args):
        result = original(*args)
        if not args[5].get("reduceOnly"):
            client.algos = []
        return result

    client.create_order = missing_stop
    report = run_acceptance(client, tmp_path / "evidence", AUTHORIZATION)
    assert report["flat_after"] and not report["success"]
    assert not report["protection_confirmed"] and len(client.creates) == 2
    assert client.creates[-1][5]["reduceOnly"] is True


def test_old_account_circuit_is_archived_and_never_reset_by_acceptance(tmp_path, monkeypatch):
    import sqlite3

    from execution.okx_demo import account_history_path
    from execution.runtime_store import RuntimeStore
    from risk.circuit import CircuitLedger

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    path = account_history_path("1234")
    RuntimeStore(path)
    ledger = CircuitLedger(path)
    ledger.observe(1000, D(900), verified_day_equity=D(1000))
    with sqlite3.connect(path) as db:
        before = db.execute("SELECT payload FROM circuit_state").fetchone()[0]
    client = fake_client()
    report = run_acceptance(client, tmp_path / "evidence", AUTHORIZATION)
    assert report["success"]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT payload FROM circuit_state").fetchone()[0] == before
    with sqlite3.connect(tmp_path / "evidence/AccountBefore.sqlite3") as db:
        assert db.execute("SELECT payload FROM circuit_state").fetchone()[0] == before
