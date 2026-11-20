import copy
import json

import ccxt
import pytest

from execution.controller import OrderObservation
from execution.live_engine import LiveDemoEngine
from execution.transport_diagnostics import failure_category
from tests.test_demo_controller import intent
from tests.test_okx_demo_broker import Client, engine


def failing_read(*_):
    raise ccxt.RequestTimeout("SECRET API KEY MUST NOT APPEAR IN A RECEIPT")


def test_read_transport_recovery_requires_same_account_and_does_not_repeat_writes(
    tmp_path, monkeypatch
):
    controller, broker, old = engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    fresh = Client()
    fresh.order, fresh.algos = copy.deepcopy(old.order), copy.deepcopy(old.algos)
    old.privateGetTradeOrder = failing_read
    broker._read_client_factory = lambda: fresh
    observation = broker.reconcile_order(intent().client_id)
    assert observation.known and observation.protected_quantity > 0
    assert broker.client is fresh
    assert len(old.creates) == 1 and fresh.creates == fresh.leverages == fresh.cancels == []
    failures = [e for e in broker.history.events() if e["event"] == "TRANSPORT_FAILURE_OBSERVED"]
    assert len(failures) == 1
    assert failures[0]["reason"] == "READ_TIMEOUT"
    assert json.loads(failures[0]["evidence_json"])["phase"] == "ORDER_READ"
    assert "SECRET" not in json.dumps(failures)


@pytest.mark.parametrize("mismatch", ["uid", "live", "permission"])
def test_read_replacement_rejects_other_account_live_or_unsafe_permissions(
    tmp_path, monkeypatch, mismatch
):
    controller, broker, old = engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    fresh = Client()
    if mismatch == "uid":
        fresh.config["uid"] = "9999"
    elif mismatch == "live":
        fresh.options["sandboxMode"] = False
        fresh.headers.clear()
    else:
        fresh.config["perm"] = "read_only,trade,withdraw"
    old.privateGetTradeOrder = failing_read
    factories = []
    broker._read_client_factory = lambda: factories.append(1) or fresh
    assert not broker.reconcile_order(intent().client_id).known
    assert broker.client is old and fresh.creates == []
    assert not broker.reconcile_order(intent().client_id).known
    assert len(factories) == 1  # Rate-bound reconnect, no loop or write retry.
    failures = [e for e in broker.history.events() if e["event"] == "TRANSPORT_FAILURE_OBSERVED"]
    assert len(failures) == 1  # One receipt per distinct failure identity.


def test_missing_fill_price_is_not_a_strategy_exit_signal():
    from decimal import Decimal
    from types import SimpleNamespace

    instance = LiveDemoEngine.__new__(LiveDemoEngine)
    instance.broker = SimpleNamespace(
        reconcile_order=lambda _: OrderObservation(
            False, "UNKNOWN", Decimal(0), Decimal(0), failure_code="READ_TIMEOUT"
        )
    )
    with pytest.raises(ValueError, match="ACTUAL_FILL_PRICE_UNKNOWN"):
        instance.position_exit(None, None, {"client_id": "known-original-id"}, 1000)


def test_not_found_is_a_read_failure_not_a_rejection():
    assert failure_category(ccxt.OrderNotFound("SECRET")) == "ORDER_NOT_FOUND_UNCONFIRMED"
    assert failure_category(RuntimeError("SECRET")) == "LOCAL_PROTOCOL_FAILURE"


@pytest.mark.parametrize("code", ["51008", "SECRET", "51SECRET", "５１００８", 51008, None])
def test_official_error_retains_only_a_bounded_ascii_numeric_code(code):
    from exchange.okx import safe_error

    error = ccxt.ExchangeError("SECRET API KEY MUST NOT APPEAR")
    error.exchange_code = code
    category = failure_category(error)
    assert category == ("OKX_CODE_51008" if code == "51008" else "EXCHANGE_RESPONSE_ERROR")
    assert "SECRET" not in category + safe_error(error)
