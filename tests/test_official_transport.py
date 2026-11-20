"""Official adapter + original controller protocol, without network or credentials."""

import json
import subprocess
from decimal import Decimal as D

import ccxt
import pytest

from exchange.official import ENDPOINTS, RUNTIME, OfficialClient
from execution.controller import DemoController
from execution.okx_demo import OkxDemoBroker
from tests.test_demo_controller import intent
from tests.test_okx_demo_broker import Client, response


def fixture_request(fake, calls):
    def request(method, endpoint, params, headers):
        calls.append((method, endpoint, params, headers))
        if endpoint == "public/instruments":
            return response(
                {
                    "instId": "BTC-USDT-SWAP",
                    "state": "live",
                    "ctType": "linear",
                    "settleCcy": "USDT",
                    "ctVal": "1",
                    "lotSz": ".001",
                    "tickSz": ".01",
                }
            )
        if endpoint == "account/set-leverage":
            assert params["mgnMode"] == "isolated"
            return fake.set_leverage(params["lever"], "BTC/USDT:USDT", params)
        if method == "POST" and endpoint == "trade/order":
            assert headers.get("expTime") == "10000"
            fake.create_order(
                "BTC/USDT:USDT",
                "limit",
                params["side"],
                params["sz"],
                params.get("px"),
                {
                    "clientOrderId": params["clOrdId"],
                    "reduceOnly": params["reduceOnly"],
                    "attachAlgoOrds": params.get("attachAlgoOrds", []),
                },
            )
            fake.order["ordId"] = "123456789"
            return response({"ordId": "123456789", "sCode": "0", "clOrdId": params["clOrdId"]})
        methods = {
            "account/config": lambda p: fake.privateGetAccountConfig(),
            "account/positions": fake.privateGetAccountPositions,
            "trade/orders-pending": fake.privateGetTradeOrdersPending,
            "trade/orders-algo-pending": fake.privateGetTradeOrdersAlgoPending,
            "trade/order": fake.privateGetTradeOrder,
        }
        return methods[endpoint](params)

    return request


def test_original_risk_controller_entry_ack_fill_and_stop_through_official_adapter(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    calls = []
    fake = Client()
    client = OfficialClient({}, allow_writes=True, request=fixture_request(fake, calls))
    broker = OkxDemoBroker(client, risk_snapshot=lambda i: i.risk, clock=lambda: 1000)
    controller = DemoController(
        broker.history, broker, admission=lambda _: True, clock=lambda: 1000
    )
    assert controller.reconcile(1000) == "READY"
    assert controller.submit(intent(), 1000) == "OPEN"
    assert controller.submit(intent(), 1000) == "ALREADY_RECORDED_NO_RESUBMIT"
    writes = [r for r in calls if r[0] == "POST"]
    assert len(writes) == 2
    body = writes[-1][2]
    assert body["ordType"] == "fok" and body["tdMode"] == "isolated"
    assert body["attachAlgoOrds"][0]["slTriggerPxType"] == "mark"
    assert "expTime" not in client.headers
    assert broker.history.events()[-1]["event"] == "EXCHANGE_STOP_CONFIRMED"


def test_timeout_remains_unknown_and_create_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    fake, calls = Client(), []
    fake.fail_create = True
    client = OfficialClient({}, allow_writes=True, request=fixture_request(fake, calls))
    broker = OkxDemoBroker(client, risk_snapshot=lambda i: i.risk, clock=lambda: 1000)
    controller = DemoController(
        broker.history, broker, admission=lambda _: True, clock=lambda: 1000
    )
    controller.reconcile(1000)
    assert controller.submit(intent(), 1000) == "RECONCILE"
    assert controller.reconcile(1000) == "HALTED_WITH_EXPOSURE"
    assert len(fake.creates) == 1
    assert "SECRET" not in json.dumps(broker.history.events())


def test_read_only_and_live_clients_cannot_write():
    for client in [OfficialClient({}), OfficialClient({}, demo=False, allow_writes=True)]:
        with pytest.raises(ccxt.PermissionDenied):
            client._request("POST", "trade/order", {})


def test_dynamic_get_methods_have_stable_identity_for_scanner():
    client = OfficialClient({})
    assert client.publicGetPublicTime is client.publicGetPublicTime
    assert all(callable(getattr(client, key)) for key in ENDPOINTS)


def test_credentials_are_visible_to_existing_public_only_guard():
    client = OfficialClient({"OKX_API_KEY": "synthetic-placeholder"})
    assert client.apiKey


def test_all_default_factories_use_official_core_and_preserve_source_separation(monkeypatch):
    from data.okx_history import METHODS
    from data.okx_history import public_client as historical
    from exchange.okx import make_client
    from execution.paper import public_client as simulated

    monkeypatch.delenv("LIVE_TRADING", raising=False)
    clients = [make_client({}), historical(), simulated()]
    assert all(isinstance(client, OfficialClient) for client in clients)
    assert [c.options["sandboxMode"] for c in clients] == [True, False, True]
    assert all(not c._writes and not c.apiKey for c in clients)
    assert all(callable(getattr(clients[1], name)) for name in METHODS)


def test_step_precision_not_decimal_places():
    client = OfficialClient({})
    client.markets = {"test": {"info": {"lotSz": "2.5", "tickSz": ".25"}}}
    assert D(client.amount_to_precision("test", "8")) == D("7.5")
    assert D(client.price_to_precision("test", "8.14")) == D("8.25")


def test_real_vendor_bridge_denies_arbitrary_endpoints_without_network():
    import shutil

    result = subprocess.run(
        [shutil.which("node"), str(RUNTIME)],
        input=json.dumps({"id": 1, "method": "POST", "endpoint": "asset/withdrawal"}) + "\n",
        text=True,
        capture_output=True,
        timeout=10,
    )
    packet = json.loads(result.stdout)
    assert not packet["ok"] and packet["kind"] == "PROTOCOL_REJECTED"
    assert "message" not in packet
