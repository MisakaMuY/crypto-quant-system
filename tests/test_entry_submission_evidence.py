"""Submission evidence is diagnostic, never a fill or permission to resend."""

import json

import ccxt
import pytest

from execution.okx_demo import OkxDemoBroker
from tests.test_demo_controller import intent
from tests.test_okx_demo_broker import engine


def install_ack(client, *, read_error=False, ack_changes=None, order_changes=None):
    original_create = client.create_order
    original_read = client.privateGetTradeOrder
    reads = []

    def create(*args):
        original_create(*args)
        client.order.update({"ordId": "1234567890", **(order_changes or {})})
        return {
            "id": "1234567890",
            "clientOrderId": "intent1",
            "symbol": intent().symbol,
            **(ack_changes or {}),
        }

    def read(params):
        reads.append(params)
        if read_error:
            raise ccxt.OrderNotFound("SECRET TOKEN BODY")
        return original_read(params)

    client.create_order = create
    client.privateGetTradeOrder = read
    return reads


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (ccxt.RequestTimeout("SECRET"), "READ_TIMEOUT"),
        (ccxt.InvalidOrder("SECRET"), "ORDER_REQUEST_INVALID"),
        (ccxt.AuthenticationError("SECRET"), "AUTHENTICATION_FAILED"),
        (ValueError("SECRET"), "LOCAL_PROTOCOL_FAILURE"),
    ],
)
def test_entry_failure_records_safe_phase_once_and_never_retries(
    tmp_path, monkeypatch, error, category
):
    controller, broker, client = engine(tmp_path, monkeypatch)

    def fail(*args):
        client.creates.append(args)
        raise error

    client.create_order = fail
    assert controller.submit(intent(), 1000) == "RECONCILE"
    event = broker.history.find_event("transport-failure:intent1:ENTRY_SUBMISSION:" + category)
    evidence = json.loads(event["evidence_json"])
    assert evidence == {
        "phase": "ENTRY_SUBMISSION",
        "failure_category": category,
        "order_rejected": False,
        "automatic_write_retry": False,
    }
    assert "SECRET" not in json.dumps(broker.history.events())
    assert controller.submit(intent(), 1000) == "ALREADY_RECORDED_NO_RESUBMIT"
    assert len(client.creates) == 1


def test_ack_locator_survives_restart_and_requires_independent_stop_read(tmp_path, monkeypatch):
    controller, broker, client = engine(tmp_path, monkeypatch)
    reads = install_ack(client)
    assert controller.submit(intent(), 1000) == "OPEN"
    assert reads[-1] == {"instId": "BTC-USDT-SWAP", "ordId": "1234567890"}
    ack = broker.history.find_event("entry-ack:intent1")
    assert json.loads(ack["evidence_json"])["fill_confirmed"] is False
    client.algos = []
    restarted = OkxDemoBroker(client, risk_snapshot=lambda i: i.risk, clock=lambda: 1000)
    observation = restarted.reconcile_order("intent1")
    assert observation.known and observation.status == "FILLED"
    assert observation.protected_quantity == 0
    assert len(client.creates) == 1


def test_ack_without_independent_order_read_remains_unknown(tmp_path, monkeypatch):
    controller, broker, client = engine(tmp_path, monkeypatch)
    reads = install_ack(client, read_error=True)
    assert controller.submit(intent(), 1000) == "RECONCILE"
    assert not broker.reconcile_order("intent1").known
    assert reads[-1]["ordId"] == "1234567890"
    assert controller.submit(intent(), 1000) == "ALREADY_RECORDED_NO_RESUBMIT"
    assert len(client.creates) == 1


@pytest.mark.parametrize(
    "changes",
    [{"clOrdId": "foreign"}, {"instId": "DOGE-USDT-SWAP"}, {"ordId": "999"}],
)
def test_order_read_must_match_ack_and_original_identity(tmp_path, monkeypatch, changes):
    controller, broker, client = engine(tmp_path, monkeypatch)
    install_ack(client, order_changes=changes)
    assert controller.submit(intent(), 1000) == "RECONCILE"
    assert not broker.reconcile_order("intent1").known
    assert len(client.creates) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "SECRET"},
        {"id": 123},
        {"id": "1" * 33},
        {"clientOrderId": "foreign"},
        {"symbol": "DOGE/USDT:USDT"},
    ],
)
def test_unbound_or_invalid_ack_uses_original_client_id(tmp_path, monkeypatch, changes):
    controller, broker, client = engine(tmp_path, monkeypatch)
    reads = install_ack(client, ack_changes=changes)
    assert controller.submit(intent(), 1000) == "OPEN"
    assert broker.history.find_event("entry-ack:intent1") is None
    assert reads[-1] == {"instId": "BTC-USDT-SWAP", "clOrdId": "intent1"}
    assert "SECRET" not in json.dumps(broker.history.events())


def test_ack_persistence_failure_does_not_retry_create(tmp_path, monkeypatch):
    controller, broker, client = engine(tmp_path, monkeypatch)
    reads = install_ack(client)
    original_append = broker.history.append

    def append(event, **kwargs):
        if event.event == "ENTRY_ACK_LOCATOR_RECORDED":
            raise OSError("SECRET")
        return original_append(event, **kwargs)

    monkeypatch.setattr(broker.history, "append", append)
    assert controller.submit(intent(), 1000) == "OPEN"
    assert reads[-1]["clOrdId"] == "intent1"
    assert len(client.creates) == 1
    assert "SECRET" not in json.dumps(broker.history.events())
