"""Unresolved submissions stay blocked while independent account facts stay visible."""

import json
from dataclasses import replace
from types import SimpleNamespace

import ccxt

from execution.controller import AccountObservation, DemoController
from execution.live_engine import LiveDemoEngine
from tests.test_demo_controller import Broker, controller, intent


def unknown_engine(tmp_path):
    broker = Broker()
    broker.timeout = True
    engine, broker = controller(tmp_path, broker)
    assert engine.submit(intent(), 1000) == "RECONCILE"
    return engine, broker


def results(engine):
    return [e for e in engine.history.events() if e["event"] == "RECONCILE_RESULT"]


def test_unknown_order_keeps_fresh_flat_fact_without_becoming_ready(tmp_path):
    engine, broker = unknown_engine(tmp_path)
    assert engine.reconcile(1000) == "HALTED_WITH_EXPOSURE"
    last = results(engine)[-1]
    assert last["reason"] == "TRACKED_ORDER_UNRESOLVED"
    data = json.loads(last["evidence_json"])
    assert data["account_observation"]["complete"] is True
    assert data["account_observation"]["positions_open"] is False
    assert data["tracked_terminal"] is False
    assert data["tracked_orders"][0]["client_id"] == "intent1"
    assert broker.submissions == 1 and broker.closes == []


def test_repeated_result_deduplicates_across_restart_but_reads_continue(tmp_path):
    engine, broker = unknown_engine(tmp_path)
    clock = [1000]
    broker.reconcile_account = lambda: AccountObservation(clock[0], True, False, False)
    engine.clock = lambda: clock[0]
    assert engine.reconcile(clock[0]) == "HALTED_WITH_EXPOSURE"
    before = len(engine.history.events())
    restarted = DemoController(engine.history, broker, clock=lambda: clock[0])
    reads = []
    original = broker.reconcile_order
    broker.reconcile_order = lambda cid: (reads.append(cid), original(cid))[1]
    for _ in range(20):
        clock[0] += 10_000
        assert restarted.reconcile(clock[0]) == "HALTED_WITH_EXPOSURE"
    assert len(engine.history.events()) == before
    assert len(reads) == 20 and broker.submissions == 1
    # A periodic audit checkpoint is retained, not every ten-second tick.
    clock[0] = 301_000
    assert restarted.reconcile(clock[0]) == "HALTED_WITH_EXPOSURE"
    assert len(engine.history.events()) == before + 2


def test_changed_order_fact_is_recorded_and_verified_terminal_can_recover(tmp_path):
    engine, broker = unknown_engine(tmp_path)
    engine.reconcile(1000)
    before = len(results(engine))
    original = broker.reconcile_order
    broker.reconcile_order = lambda cid: replace(original(cid), failure_code="READ_TIMEOUT")
    assert engine.reconcile(1000) == "HALTED_WITH_EXPOSURE"
    assert len(results(engine)) == before + 1
    broker.reconcile_order = original
    broker.order_known = True
    assert engine.reconcile(1000) == "READY"
    assert results(engine)[-1]["reason"] == "CONFIRMED_FLAT"
    assert broker.submissions == 1


def test_account_read_failure_is_separate_and_secret_is_never_logged(tmp_path):
    engine, broker = unknown_engine(tmp_path)

    def fail():
        raise ccxt.AuthenticationError("SECRET HEADER BODY")

    broker.reconcile_account = fail
    assert engine.reconcile(1000) == "HALTED_WITH_EXPOSURE"
    data = json.loads(results(engine)[-1]["evidence_json"])
    assert data["account_observation"] is None
    assert data["account_failure"] == "AUTHENTICATION_FAILED"
    assert "SECRET" not in json.dumps(engine.history.events())
    broker.order_known = True
    assert engine.reconcile(1000) == "HALTED_WITH_EXPOSURE"


def test_stale_flat_snapshot_never_authorizes_even_with_terminal_order(tmp_path):
    engine, broker = unknown_engine(tmp_path)
    broker.order_known = True
    engine.clock = lambda: 20_000
    assert engine.reconcile(1000) == "HALTED_WITH_EXPOSURE"


def test_exit_signal_record_is_per_entry_and_does_not_repeat(tmp_path):
    engine, _ = controller(tmp_path)
    live = object.__new__(LiveDemoEngine)
    live.controller = engine
    live.store = SimpleNamespace(history=engine.history)
    live.clock = lambda: 1000
    for _ in range(505):
        live.record("LIVE_STRATEGY_EXIT_SIGNAL", "FROZEN_TARGET_REACHED", event_id="entry1-target")
    live.record("LIVE_STRATEGY_EXIT_SIGNAL", "FROZEN_TARGET_REACHED", event_id="entry2-target")
    signals = [e for e in engine.history.events() if e["event"] == "LIVE_STRATEGY_EXIT_SIGNAL"]
    assert len(signals) == 2
