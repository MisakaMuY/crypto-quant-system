import copy
import json
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from execution.controller import OrderObservation
from execution.history import AuditEvent
from execution.stop_reconciliation import verified_stop_settlement
from tests.test_demo_controller import intent
from tests.test_live_demo_engine import engine
from tests.test_okx_demo_broker import engine as controller_engine
from tests.test_okx_demo_broker import response


def proof_inputs():
    data = {
        "client_id": "entry",
        "symbol": "SOL/USDT:USDT",
        "risk": {"side": "SHORT", "stop_price": "82.24", "contract_size": "1"},
    }
    common = dict(
        instId="SOL-USDT-SWAP",
        tdMode="isolated",
        posSide="net",
        state="filled",
        sz="17.5",
        accFillSz="17.5",
        feeCcy="USDT",
    )
    entry = dict(
        common,
        clOrdId="entry",
        side="sell",
        avgPx="81.97",
        fee="-.7172375",
        reduceOnly="false",
        cTime="1100",
    )
    close = dict(
        common,
        ordId="stop-fill",
        algoId="stop",
        side="buy",
        avgPx="82.26",
        fee="-.719775",
        reduceOnly="true",
        uTime="2000",
    )
    stop = dict(
        instId="SOL-USDT-SWAP",
        tdMode="isolated",
        posSide="net",
        algoId="stop",
        ordId="stop-fill",
        state="effective",
        failCode="0",
        side="buy",
        reduceOnly="true",
        slOrdPx="-1",
        slTriggerPxType="mark",
        slTriggerPx="82.24",
        sz="17.5",
        actualSz="17.5",
        triggerTime="2000",
    )
    row = dict(
        posId="position",
        instType="SWAP",
        ccy="USDT",
        instId="SOL-USDT-SWAP",
        mgnMode="isolated",
        posSide="net",
        cTime="1100",
        uTime="2000",
        closeTotalPos="17.5",
        openMaxPos="17.5",
        openAvgPx="81.97",
        closeAvgPx="82.26",
        pnl="-5.075",
        fee="-1.4370125",
        fundingFee="0",
        liqPenalty="0",
        settledPnl="",
        realizedPnl="-6.5120125",
    )
    return [data, 1000, "stop", entry, stop, close, [row], 3000]


def test_realistic_bound_stop_fill_preserves_loss_and_complete_costs():
    proof = verified_stop_settlement(*proof_inputs())
    assert proof["settlement"].net_pnl == D("-6.5120125")
    assert proof["exit_order_id"] == "stop-fill"


def test_position_open_time_uses_complete_first_fill_not_order_creation_or_last_fill():
    args = proof_inputs()
    args[3].update(ordId="entry-order", fillTime="1100", uTime="1102")
    args[6][0]["cTime"] = "1101"
    common = {
        "ordId": "entry-order",
        "clOrdId": "entry",
        "instId": "SOL-USDT-SWAP",
        "side": "sell",
        "posSide": "net",
    }
    fills = [
        {**common, "tradeId": "first", "ts": "1101", "fillSz": "10"},
        {**common, "tradeId": "last", "ts": "1102", "fillSz": "7.5"},
    ]
    assert verified_stop_settlement(*args) is None
    proof = verified_stop_settlement(*args, fills=fills)
    assert proof and proof["position_opened_at_ms"] == 1101
    assert proof["settlement"].net_pnl == D("-6.5120125")
    assert verified_stop_settlement(*args, fills=fills[:1]) is None
    assert verified_stop_settlement(*args, fills=[fills[0], fills[0]]) is None
    assert (
        verified_stop_settlement(*args, fills=[{**fills[0], "clOrdId": "manual"}, fills[1]]) is None
    )


@pytest.mark.parametrize(
    "index,key,value",
    [
        (3, "clOrdId", "manual-entry"),
        (4, "algoId", "other-stop"),
        (4, "state", "live"),
        (4, "actualSz", "1"),
        (4, "slTriggerPx", "99"),
        (5, "ordId", "other-order"),
        (5, "reduceOnly", "false"),
        (5, "side", "sell"),
        (5, "tdMode", "cross"),
        (5, "fee", "0"),
    ],
)
def test_stop_chain_mismatch_never_settles(index, key, value):
    args = proof_inputs()
    args[index][key] = value
    assert verified_stop_settlement(*args) is None


def test_missing_costs_or_mixed_manual_position_never_settles():
    args = proof_inputs()
    args[6][0]["fundingFee"] = ""
    assert verified_stop_settlement(*args) is None
    args = proof_inputs()
    args[6][0]["openMaxPos"] = "20"
    assert verified_stop_settlement(*args) is None


def test_stop_trigger_between_position_and_protection_read_does_not_send_close(
    tmp_path, monkeypatch
):
    controller, broker, client = controller_engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    original = broker.reconcile_order

    def filled_while_reading(identifier):
        client.algos = []
        client.positions = []
        return original(identifier)

    monkeypatch.setattr(broker, "reconcile_order", filled_while_reading)
    assert controller.monitor(1000) == "HALTED"
    assert len(client.creates) == 1
    assert not any(e["event"] == "EMERGENCY_CLOSE_RESERVED" for e in broker.history.events())


def test_historical_stop_settlement_quarantines_only_unknown_exit_symbol(tmp_path, monkeypatch):
    instance, client, store, now = engine(tmp_path, monkeypatch)
    scan = {
        "decision_at_ms": now[0],
        "rows": [{"instrument": "BTC-USDT-SWAP", "symbol": "BTC/USDT:USDT", "regime": "RANGE"}],
    }
    assert instance.cycle(scan) == "OPEN"
    reservation = next(e for e in store.history.events() if e["event"] == "ENTRY_INTENT_RESERVED")
    data = json.loads(reservation["evidence_json"])["intent"]
    entry_id = data["client_id"]
    cid = "unknown-close"
    store.history.append(
        AuditEvent(
            "reserved-close",
            "OPEN",
            "EMERGENCY_CLOSE_RESERVED",
            now[0],
            "EXIT_PENDING",
            "STOP_NOT_VERIFIED",
            "OPEN",
            (entry_id, cid),
            data["symbol"],
            data["strategy_version"],
            "{}",
        )
    )
    store.history.append(
        AuditEvent(
            "transport:CREATE_EMERGENCY_EXIT:" + cid,
            "EXIT_PENDING",
            "TRANSPORT_WRITE_RESERVED",
            now[0],
            "HALTED_WITH_EXPOSURE",
            "CREATE_EMERGENCY_EXIT",
            "UNKNOWN",
            (cid,),
            data["symbol"],
        )
    )
    proof = verified_stop_settlement(*proof_inputs())
    proof.update(symbol=data["symbol"], entry_client_id=entry_id)
    monkeypatch.setattr(
        instance.broker, "confirmed_stop_settlement", lambda _: copy.deepcopy(proof)
    )
    # Test state coordination; the real broker's full proof validation is tested above.
    client.positions = []
    client.algos = []
    monkeypatch.setattr(
        instance.broker,
        "reconcile_order",
        lambda identifier: (
            OrderObservation(False, "UNKNOWN", D(0), D(0))
            if identifier == cid
            else OrderObservation(True, "FILLED", D(1), D(0))
        ),
    )
    assert instance.manage() == "READY"
    assert instance.broker.quarantined_symbols() == {data["symbol"]}
    assert "ETH/USDT:USDT" not in instance.broker.quarantined_symbols()
    assert instance.broker.exit_is_quarantined(cid)
    assert len([e for e in store.history.events() if e["event"] == "LIVE_POSITION_SETTLED"]) == 1
    assert instance.manage() == "READY"
    assert len(client.creates) == 1
    # A direct controller call cannot bypass the symbol quarantine or reserve a new entry.
    assert instance.controller.submit(intent(), now[0]) == "UNRESOLVED_EXIT_SYMBOL_QUARANTINED"
    monkeypatch.setattr(
        instance, "_account_circuit", lambda *_: SimpleNamespace(daily_loss_fraction=D(0))
    )
    monkeypatch.setattr(instance.circuit, "manual_resume", lambda *_args, **_kw: None)
    assert instance.manual_resume("authorized normal recovery") == "READY"
    assert len(client.creates) == 1
    assert not any(e["event"] == "TRANSPORT_WRITE_REJECTED" for e in store.history.events())


def test_exit_reference_does_not_shadow_entry_identity(tmp_path, monkeypatch):
    controller, broker, _ = controller_engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    broker.history.append(
        AuditEvent(
            "reserved",
            "OPEN",
            "EMERGENCY_CLOSE_RESERVED",
            1000,
            "EXIT_PENDING",
            "TEST",
            "OPEN",
            (intent().client_id, "close"),
            intent().symbol,
        )
    )
    assert broker._tracked(intent().client_id)["event"] == "ENTRY_INTENT_RESERVED"
    assert broker._tracked("close")["event"] == "EMERGENCY_CLOSE_RESERVED"


def test_broker_reads_bound_stop_and_history_without_any_exit_write(tmp_path, monkeypatch):
    controller, broker, client = controller_engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    quantity = D(client.creates[0][3])
    args = proof_inputs()
    data, _, _, entry, stop, closing, rows, _ = args
    row = rows[0]
    for value in [entry, stop, closing, row]:
        value["instId"] = "BTC-USDT-SWAP"
    entry.update(
        clOrdId=intent().client_id,
        side="buy",
        cTime="1000",
        sz=str(quantity),
        accFillSz=str(quantity),
        avgPx="100",
        fee="-.05",
    )
    stop.update(
        algoId="9876",
        algoClOrdId=broker.stop_client_id(intent().client_id),
        triggerTime="1500",
        slTriggerPx="99",
        side="sell",
        sz=str(quantity),
        actualSz=str(quantity),
    )
    closing.update(
        algoId="9876",
        uTime="1500",
        side="sell",
        sz=str(quantity),
        accFillSz=str(quantity),
        avgPx="99",
        fee="-.05",
    )
    row.update(
        instId="BTC-USDT-SWAP",
        cTime="1000",
        uTime="1500",
        openMaxPos=str(quantity),
        closeTotalPos=str(quantity),
        openAvgPx="100",
        closeAvgPx="99",
        pnl=str(-quantity),
        fee="-.1",
        realizedPnl=str(-quantity - D(".1")),
    )
    client.positions = []
    client.algos = []
    client.privateGetTradeOrder = lambda params: response(entry if "clOrdId" in params else closing)
    client.privateGetTradeOrderAlgo = lambda params: response(stop)
    client.privateGetAccountPositionsHistory = lambda params: response(row)
    broker.clock = lambda: 2000
    proof = broker.confirmed_stop_settlement(intent().client_id)
    assert proof["settlement"].net_pnl == -quantity - D(".1")
    assert len(client.creates) == 1
    closing["accFillSz"] = "0"
    assert broker.confirmed_stop_settlement(intent().client_id) is None
