"""No credentials or exchange network: fake responses plus real ccxt compiler."""

import copy
import json
from dataclasses import replace
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, getcontext, localcontext
from decimal import Decimal as D

import ccxt
import pytest

from execution.controller import DemoController
from execution.okx_demo import (
    DemoTransportError,
    OkxDemoBroker,
    account_history_path,
    client_from_local_env,
)
from tests.test_demo_controller import intent


def response(*rows):
    return {"code": "0", "data": list(rows)}


class Client:
    id = "okx"
    enableRateLimit = True
    verbose = False
    timeout = 1000

    def __init__(self):
        self.options = {"sandboxMode": True, "maxRetriesOnFailure": 0}
        self.headers = {"x-simulated-trading": "1"}
        self.config = {
            "uid": "1234",
            "perm": "read_only,trade",
            "posMode": "net_mode",
            "acctLv": "2",
        }
        self.positions, self.pending, self.algos = [], [], []
        self.creates, self.leverages, self.cancels = [], [], []
        self.read_count = 0
        self.order = None
        self.fail_create = False
        self.fail_reads = 0
        self.market = {
            "id": "BTC-USDT-SWAP",
            "symbol": "BTC/USDT:USDT",
            "active": True,
            "swap": True,
            "linear": True,
            "contract": True,
            "settle": "USDT",
            "quote": "USDT",
            "contractSize": 1,
        }

    def privateGetAccountConfig(self):  # noqa: N802
        self.read_count += 1
        if self.fail_reads:
            self.fail_reads -= 1
            raise ccxt.RequestTimeout("SECRET MUST NEVER LEAK")
        return response(copy.deepcopy(self.config))

    def privateGetAccountPositions(self, params):  # noqa: N802
        return response(*self.positions)

    def privateGetTradeOrdersPending(self, params):  # noqa: N802
        return response(*self.pending)

    def privateGetTradeOrdersAlgoPending(self, params):  # noqa: N802
        return response(
            *(s for s in self.algos if s.get("ordType", "conditional") == params["ordType"])
        )

    def load_markets(self):
        return {self.market["symbol"]: self.market}

    def amount_to_precision(self, symbol, value):
        return str(D(value).quantize(D(".001")))

    def price_to_precision(self, symbol, value):
        return str(D(value).quantize(D(".01")))

    def set_leverage(self, leverage, symbol, params):
        self.leverages.append((leverage, symbol, params))
        return response(
            {
                "instId": self.market["id"],
                "mgnMode": "isolated",
                "posSide": "net",
                "lever": str(leverage),
            }
        )

    def create_order(self, symbol, kind, side, amount, price, params):
        self.creates.append((symbol, kind, side, amount, price, params))
        if self.fail_create:
            raise ccxt.RequestTimeout("SECRET MUST NEVER LEAK")
        self.order = {
            "clOrdId": params["clientOrderId"],
            "instId": self.market["id"],
            "sz": amount,
            "accFillSz": amount,
            "state": "filled",
        }
        if not params.get("reduceOnly"):
            self.positions = [
                {
                    "instId": self.market["id"],
                    "posSide": "net",
                    "mgnMode": "isolated",
                    "pos": amount if side == "buy" else str(-D(amount)),
                }
            ]
            self.algos = [
                {
                    "algoClOrdId": params["attachAlgoOrds"][0]["attachAlgoClOrdId"],
                    "algoId": "9876",
                    "instId": self.market["id"],
                    "side": "sell" if side == "buy" else "buy",
                    "state": "live",
                    "tdMode": "isolated",
                    "posSide": "net",
                    "sz": amount,
                    "slOrdPx": "-1",
                    "reduceOnly": "true",
                    "slTriggerPxType": "mark",
                    "slTriggerPx": "99",
                }
            ]
        else:
            self.positions, self.algos = [], []
        return {"id": "ack-without-protection-proof"}

    def privateGetTradeOrder(self, params):  # noqa: N802
        if self.order is None:
            raise ccxt.OrderNotFound("SECRET MUST NEVER LEAK")
        return response(self.order)

    def privatePostTradeCancelOrder(self, params):  # noqa: N802
        self.cancels.append(params)
        if self.order:
            self.order["state"] = "canceled"
        return response({"sCode": "0"})


def broker(tmp_path, monkeypatch, *, provider=True):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    client = Client()
    instance = OkxDemoBroker(
        client,
        risk_snapshot=(lambda i: i.risk) if provider else None,
        clock=lambda: 1000,
        sleeper=lambda _: None,
    )
    return instance, client


def engine(tmp_path, monkeypatch, *, provider=True):
    instance, client = broker(tmp_path, monkeypatch, provider=provider)
    controller = DemoController(
        instance.history, instance, admission=lambda _: True, clock=lambda: 1000
    )
    assert controller.reconcile(1000) == "READY"
    return controller, instance, client


def test_account_path_shared_by_worktrees_and_distinct_for_accounts(tmp_path, monkeypatch):
    first, _ = broker(tmp_path, monkeypatch)
    second = OkxDemoBroker(Client(), clock=lambda: 1000)
    assert first.history.path == second.history.path == account_history_path("1234")
    assert account_history_path("5678") != first.history.path
    assert "1234" not in str(first.history.path.relative_to(tmp_path))
    monkeypatch.delenv("LOCALAPPDATA")
    with pytest.raises(DemoTransportError, match="DIRECTORY_UNKNOWN"):
        account_history_path("1234")


@pytest.mark.parametrize(
    "change",
    [
        {"perm": "read_only,trade,withdraw"},
        {"perm": "trade"},
        {"perm": ""},
        {"posMode": "long_short_mode"},
        {"acctLv": "3"},
        {"uid": ""},
    ],
)
def test_unknown_permissions_and_account_modes_are_not_assumed_safe(tmp_path, monkeypatch, change):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    client = Client()
    client.config.update(change)
    with pytest.raises(DemoTransportError):
        OkxDemoBroker(client)
    assert client.creates == []


def test_actual_submission_is_fok_isolated_mark_stop_and_ack_is_requeried(tmp_path, monkeypatch):
    controller, instance, client = engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    args = client.creates[0]
    assert args[:3] == (intent().symbol, "limit", "buy")
    assert args[5] == {
        "marginMode": "isolated",
        "posSide": "net",
        "timeInForce": "FOK",
        "clientOrderId": "intent1",
        "reduceOnly": False,
        "attachAlgoOrds": [
            {
                "attachAlgoClOrdId": instance.stop_client_id("intent1"),
                "slTriggerPx": "99",
                "slTriggerPxType": "mark",
                "slOrdPx": "-1",
            }
        ],
    }
    event = controller.history.events()[-1]
    assert event["event"] == "EXCHANGE_STOP_CONFIRMED"
    assert "9876" in event["order_ids"]
    assert controller.submit(intent(), 1000) == "ALREADY_RECORDED_NO_RESUBMIT"
    assert len(client.creates) == 1


def test_default_adapter_has_no_risk_provider_and_cannot_submit(tmp_path, monkeypatch):
    controller, _, client = engine(tmp_path, monkeypatch, provider=False)
    assert controller.submit(intent(), 1000) == "RECONCILE"
    assert client.creates == client.leverages == []


def test_unjournaled_or_changed_risk_cannot_submit(tmp_path, monkeypatch):
    instance, client = broker(tmp_path, monkeypatch)
    with pytest.raises(DemoTransportError, match="JOURNAL"):
        instance.submit_protected_entry(intent(), D(1))
    controller = DemoController(
        instance.history, instance, admission=lambda _: True, clock=lambda: 1000
    )
    controller.reconcile(1000)
    instance.risk_snapshot = lambda i: replace(i.risk, equity=D(1001))
    assert controller.submit(intent(), 1000) == "RECONCILE"
    assert client.creates == client.leverages == []


def test_timeout_never_retries_create_and_not_found_stays_unknown(tmp_path, monkeypatch):
    controller, instance, client = engine(tmp_path, monkeypatch)
    client.fail_create = True
    assert controller.submit(intent(), 1000) == "RECONCILE"
    assert len(client.creates) == 1
    assert controller.reconcile(1000) == "HALTED_WITH_EXPOSURE"
    assert instance.reconcile_order("intent1").known is False
    assert "SECRET" not in json.dumps(controller.history.events())
    restarted = OkxDemoBroker(client, risk_snapshot=lambda i: i.risk, clock=lambda: 1000)
    assert restarted.history.path == instance.history.path
    assert (
        DemoController(restarted.history, restarted, clock=lambda: 1000).submit(intent(), 1000)
        == "ALREADY_RECORDED_NO_RESUBMIT"
    )
    assert len(client.creates) == 1


def test_read_retries_are_bounded_but_write_retry_is_disabled(tmp_path, monkeypatch):
    instance, client = broker(tmp_path, monkeypatch)
    before = client.read_count
    client.fail_reads = 2
    assert instance.reconcile_account().complete
    assert client.read_count - before == 3
    client.fail_reads = 9
    assert not instance.reconcile_account().complete
    client.options["maxRetriesOnFailure"] = 1
    assert instance.demo_verified is False


@pytest.mark.parametrize("value", [None, "", "NaN", "Infinity", True])
def test_unknown_position_size_does_not_become_flat(tmp_path, monkeypatch, value):
    instance, client = broker(tmp_path, monkeypatch)
    client.positions = [{"pos": value}]
    assert not instance.reconcile_account().complete


def test_signed_position_algos_and_changed_identity_block_new_entries(tmp_path, monkeypatch):
    instance, client = broker(tmp_path, monkeypatch)
    client.positions = [{"pos": "-2"}]
    assert instance.reconcile_account().positions_open is True
    client.positions = []
    client.algos = [{"ordType": "trigger", "algoId": "unrelated"}]
    assert instance.reconcile_account().orders_open is True
    client.config["uid"] = "9999"
    assert not instance.reconcile_account().complete


@pytest.mark.parametrize(
    "changes",
    [
        {"reduceOnly": "false"},
        {"slTriggerPxType": "last"},
        {"sz": "0.001"},
        {"slTriggerPx": "98"},
        {"state": "canceled"},
        {"tdMode": "cross"},
        {"algoClOrdId": "unrelated"},
        {"side": "buy"},
        {"slOrdPx": "98"},
    ],
)
def test_real_stop_mismatch_causes_one_reduce_only_exit_and_halt(tmp_path, monkeypatch, changes):
    controller, _, client = engine(tmp_path, monkeypatch)
    original = client.create_order

    def create(*args):
        result = original(*args)
        if not args[5]["reduceOnly"]:
            client.algos[0].update(changes)
        return result

    client.create_order = create
    assert controller.submit(intent(), 1000) == "HALTED"
    assert len(client.creates) == 2
    assert client.creates[-1][1:3] == ("market", "sell")
    assert client.creates[-1][5]["reduceOnly"] is True


@pytest.fixture
def isolated_ccxt_decimal():
    with localcontext():
        yield


def test_ccxt_compiler_produces_native_protected_request_without_network(isolated_ccxt_decimal):
    client = ccxt.okx({"enableRateLimit": True})
    client.set_sandbox_mode(True)
    market = {
        "id": "BTC-USDT-SWAP",
        "symbol": "BTC/USDT:USDT",
        "base": "BTC",
        "quote": "USDT",
        "settle": "USDT",
        "type": "swap",
        "spot": False,
        "swap": True,
        "future": False,
        "option": False,
        "contract": True,
        "linear": True,
        "inverse": False,
        "contractSize": 1,
        "precision": {"amount": 0.001, "price": 0.01},
        "limits": {"amount": {"min": 0.001, "max": None}},
    }
    client.set_markets([market])
    request = client.create_order_request(
        "BTC/USDT:USDT",
        "limit",
        "buy",
        "1.234",
        "100",
        {
            "marginMode": "isolated",
            "posSide": "net",
            "timeInForce": "FOK",
            "clientOrderId": "entry1",
            "reduceOnly": False,
            "attachAlgoOrds": [
                {
                    "attachAlgoClOrdId": "stop1",
                    "slTriggerPx": "99",
                    "slTriggerPxType": "mark",
                    "slOrdPx": "-1",
                }
            ],
        },
    )
    assert request["ordType"] == "fok" and request["tdMode"] == "isolated"
    assert request["posSide"] == "net" and request["sz"] == "1.234"
    assert request["attachAlgoOrds"][0]["slTriggerPxType"] == "mark"
    exit_request = client.create_order_request(
        "BTC/USDT:USDT",
        "market",
        "sell",
        "1.234",
        None,
        {
            "marginMode": "isolated",
            "posSide": "net",
            "reduceOnly": True,
            "clientOrderId": "exit1",
        },
    )
    assert exit_request["reduceOnly"] is True and exit_request["tdMode"] == "isolated"


def test_exchange_precision_does_not_change_later_risk_rounding(tmp_path, monkeypatch):
    controller, _, client = engine(tmp_path, monkeypatch)
    original = client.price_to_precision

    def alters_context(*args):
        getcontext().rounding = ROUND_HALF_UP
        return original(*args)

    client.price_to_precision = alters_context
    with localcontext() as context:
        context.rounding = ROUND_HALF_EVEN
        assert controller.submit(intent(), 1000) == "OPEN"
        assert context.rounding == ROUND_HALF_EVEN
        assert format(D("2.505"), ".2f") == "2.50"


def test_stop_query_failure_preserves_known_fill_and_attempts_reduce_only_exit(
    tmp_path, monkeypatch
):
    controller, _, client = engine(tmp_path, monkeypatch)
    original = client.privateGetTradeOrdersAlgoPending

    def fail_after_entry(params):
        if client.order is not None and len(client.creates) == 1:
            raise ccxt.RequestTimeout("SECRET MUST NEVER LEAK")
        return original(params)

    client.privateGetTradeOrdersAlgoPending = fail_after_entry
    assert controller.submit(intent(), 1000) == "HALTED"
    assert len(client.creates) == 2 and client.creates[-1][5]["reduceOnly"] is True


def test_factory_refuses_live_flag_from_either_source_without_opening_account(
    tmp_path, monkeypatch
):
    path = tmp_path / ".env"
    path.write_text("LIVE_TRADING=true\n", encoding="utf-8")
    monkeypatch.setenv("LIVE_TRADING", "false")
    with pytest.raises(DemoTransportError, match="LIVE_TRADING_FORBIDDEN"):
        client_from_local_env(path)
    path.write_text("LIVE_TRADING=false\n", encoding="utf-8")
    monkeypatch.setenv("LIVE_TRADING", "true")
    with pytest.raises(DemoTransportError, match="LIVE_TRADING_FORBIDDEN"):
        client_from_local_env(path)
