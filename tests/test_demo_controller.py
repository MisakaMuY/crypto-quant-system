import json
from dataclasses import replace
from decimal import Decimal as D

import pytest

from execution.controller import AccountObservation, DemoController, EntryIntent, OrderObservation
from execution.history import DemoHistory
from tests.test_pretrade import request


def intent():
    return EntryIntent(
        "intent1", "BTC/USDT:USDT", "SYNTHETIC_TEST", "0.1", "a" * 64, 10000, 1000, 1000, request()
    )


class Broker:
    demo_verified = True

    def __init__(self):
        self.submissions = 0
        self.account_reads = 0
        self.cancels = 0
        self.closes = []
        self.timeout = False
        self.protected = True
        self.partial = False
        self.close_proven = True
        self.order_known = False

    def reconcile_account(self):
        self.account_reads += 1
        return AccountObservation(1000, True, False, False)

    def submit_protected_entry(self, entry, quantity):
        self.submissions += 1
        if self.timeout:
            raise TimeoutError()
        if self.partial:
            return OrderObservation(True, "PARTIAL", D(".1"), D(".1"))
        return OrderObservation(
            True,
            "FILLED",
            quantity,
            D(0),
            quantity if self.protected else D(0),
            "stop1" if self.protected else None,
            entry.risk.stop_price,
            True,
            "MARK",
        )

    def cancel_and_reconcile(self, client_id):
        self.cancels += 1
        return OrderObservation(
            True, "CANCELLED", D(".15"), D(0), D(".15"), "stop1", D(99), True, "MARK"
        )

    def reconcile_order(self, client_id):
        return OrderObservation(
            self.order_known, "CANCELLED" if self.order_known else "UNKNOWN", D(0), D(0)
        )

    def emergency_close(self, *args, **kwargs):
        self.closes.append((args, kwargs))
        return self.close_proven


def controller(tmp_path, broker=None, admitted=True):
    broker = broker or Broker()
    history = DemoHistory(tmp_path / "demo.sqlite")
    engine = DemoController(history, broker, admission=lambda _: admitted, clock=lambda: 1000)
    assert engine.reconcile(1000) == "READY"
    return engine, broker


def test_intent_is_durable_and_never_submitted_twice_after_restart(tmp_path):
    engine, broker = controller(tmp_path)
    assert engine.submit(intent(), 1000) == "OPEN"
    restarted = DemoController(DemoHistory(tmp_path / "demo.sqlite"), broker, clock=lambda: 1000)
    assert restarted.submit(intent(), 1000) == "ALREADY_RECORDED_NO_RESUBMIT"
    assert broker.submissions == 1
    evidence = json.loads(engine.history.find_event("intent:intent1")["evidence_json"])
    assert evidence["intent"]["plan_hash"] == "a" * 64
    assert evidence["intent"]["risk"]["equity"] == "1000"
    assert D(evidence["risk_decision"]["quantity"]) > 0
    with pytest.raises(ValueError, match="different intent"):
        restarted.submit(replace(intent(), expires_at_ms=11000), 1000)


def test_default_admission_refuses_caller_boolean_and_stale_intents_are_audited(tmp_path):
    broker = Broker()
    history = DemoHistory(tmp_path / "demo.sqlite")
    engine = DemoController(history, broker, clock=lambda: 1000)
    engine.reconcile(1000)
    assert engine.submit(intent(), 1000) == "NO_ADMITTED_STRATEGY"
    assert "NO_ADMITTED_STRATEGY" in history.find_event("intent:intent1")["event"]
    assert broker.submissions == 0
    engine = DemoController(history, broker, admission=lambda _: True, clock=lambda: 1000)
    stale = replace(intent(), client_id="stale", quote_observed_at_ms=0)
    assert engine.submit(stale, 5000) == "STALE_OR_FUTURE_SNAPSHOT"
    assert broker.submissions == 0


def test_timeout_does_not_allow_flat_account_to_hide_unresolved_submission(tmp_path):
    broker = Broker()
    broker.timeout = True
    engine, broker = controller(tmp_path, broker)
    assert engine.submit(intent(), 1000) == "RECONCILE"
    assert engine.reconcile(1000) == "HALTED_WITH_EXPOSURE"
    assert broker.account_reads == 2  # fresh account fact cannot override the unknown order
    assert engine.submit(replace(intent(), client_id="different"), 1000) == "NOT_READY"
    assert broker.submissions == 1
    broker.order_known = True
    assert engine.reconcile(1000) == "READY"


def test_partial_fill_cancels_and_rechecks_final_filled_quantity(tmp_path):
    broker = Broker()
    broker.partial = True
    engine, broker = controller(tmp_path, broker)
    assert engine.submit(intent(), 1000) == "OPEN"
    assert broker.cancels == 1 and broker.submissions == 1 and broker.closes == []


@pytest.mark.parametrize("close_proven", [True, False])
def test_missing_protection_requires_reduce_only_emergency_exit_and_halt(tmp_path, close_proven):
    broker = Broker()
    broker.protected = False
    broker.close_proven = close_proven
    engine, broker = controller(tmp_path, broker)
    assert engine.submit(intent(), 1000) == ("HALTED" if close_proven else "HALTED_WITH_EXPOSURE")
    assert len(broker.closes) == 1 and broker.closes[0][1]["reduce_only"] is True
    assert broker.closes[0][0][2] == "LONG"


def test_unverified_demo_is_rejected_before_any_broker_call(tmp_path):
    broker = Broker()
    broker.demo_verified = False
    with pytest.raises(ValueError, match="demo"):
        DemoController(DemoHistory(tmp_path / "demo.sqlite"), broker)
    assert broker.account_reads == 0 and broker.submissions == 0


def test_competing_worker_cannot_reconcile_while_an_entry_is_being_submitted(tmp_path):
    engine, broker = controller(tmp_path)
    other = DemoController(DemoHistory(tmp_path / "demo.sqlite"), Broker(), clock=lambda: 1000)
    original = broker.submit_protected_entry

    def competing(entry, quantity):
        with pytest.raises(OSError):
            other.reconcile(1000)
        return original(entry, quantity)

    broker.submit_protected_entry = competing
    assert engine.submit(intent(), 1000) == "OPEN" and broker.submissions == 1


def test_response_is_recorded_when_observed_after_the_external_call(tmp_path):
    engine, broker = controller(tmp_path)
    timestamp = [1000]
    engine.clock = lambda: timestamp[0]
    original = broker.submit_protected_entry

    def response(entry, quantity):
        timestamp[0] = 1500
        return original(entry, quantity)

    broker.submit_protected_entry = response
    assert engine.submit(intent(), 1000) == "OPEN"
    events = engine.history.events()
    assert events[-2]["known_at_ms"] == 1000 and events[-1]["known_at_ms"] == 1500


def test_cancel_uncertainty_stops_before_any_blind_exit_or_reentry(tmp_path):
    broker = Broker()
    broker.partial = True
    engine, broker = controller(tmp_path, broker)

    def timeout(_):
        raise TimeoutError()

    broker.cancel_and_reconcile = timeout
    assert engine.submit(intent(), 1000) == "HALTED_WITH_EXPOSURE"
    assert broker.submissions == 1 and broker.closes == []


def test_demo_verification_is_checked_again_before_submission(tmp_path):
    engine, broker = controller(tmp_path)
    broker.demo_verified = False
    assert engine.submit(intent(), 1000) == "DEMO_NOT_VERIFIED" and broker.submissions == 0
