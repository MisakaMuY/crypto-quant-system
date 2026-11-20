import json
from copy import deepcopy

import pytest

from execution.exit_timing import last_exit_at


def settlement(actual=1000, known=1_000_000):
    proof = {
        "kind": "OWNED_STOP_SETTLEMENT_V1",
        "symbol": "BTC/USDT:USDT",
        "entry_client_id": "entry",
        "exit_order_id": "exit",
        "entry_order": {"fillTime": "500"},
        "closing_order": {
            "fillTime": str(actual),
            "uTime": str(actual),
            "ordId": "exit",
            "state": "filled",
            "reduceOnly": "true",
            "tdMode": "isolated",
        },
        "settlement": {"complete": True, "net_pnl": "-1"},
    }
    return {
        "event": "LIVE_POSITION_SETTLED",
        "known_at_ms": known,
        "symbol": "BTC/USDT:USDT",
        "order_ids": ["entry", "stop", "exit"],
        "evidence_json": json.dumps(
            {
                "entry_order_id": "entry",
                "settlement": proof["settlement"],
                "stop_proof": proof,
            }
        ),
    }


def test_delayed_bookkeeping_does_not_restart_the_unchanged_cooldown():
    event = settlement()
    assert last_exit_at([event], 1_000_000) == 1000
    cooldown = 25 * 60_000
    now = 2_000_000
    assert now - event["known_at_ms"] < cooldown
    assert now - last_exit_at([event], now) >= cooldown
    # A real, recent exit still remains inside exactly the same cooldown.
    recent = settlement(actual=1_999_000, known=now)
    assert now - last_exit_at([recent], now) < cooldown


def test_real_old_exit_cannot_be_used_before_the_fact_was_known():
    with pytest.raises(ValueError, match="not available"):
        last_exit_at([settlement()], 999_999)


@pytest.mark.parametrize("fault", ["future", "missing", "identity", "open", "cost", "margin"])
def test_incomplete_or_inconsistent_proof_preserves_conservative_observation_time(fault):
    event = settlement()
    data = json.loads(event["evidence_json"])
    proof = data["stop_proof"]
    if fault == "future":
        proof["closing_order"].update(fillTime="1000001", uTime="1000001")
    elif fault == "missing":
        del proof["closing_order"]["fillTime"]
    elif fault == "identity":
        proof["closing_order"]["ordId"] = "someone-elses-order"
    elif fault == "open":
        proof["closing_order"]["state"] = "partially_filled"
    elif fault == "cost":
        proof["settlement"]["complete"] = False
    else:
        proof["closing_order"]["tdMode"] = "cross"
    event["evidence_json"] = json.dumps(data)
    assert last_exit_at([event], 1_000_000) == event["known_at_ms"]


def test_latest_real_execution_wins_without_erasing_legacy_exit_cooldown():
    delayed = settlement(actual=1000, known=1_000_000)
    recent = settlement(actual=500_000, known=600_000)
    assert last_exit_at([recent, delayed], 1_000_000) == 500_000
    legacy = {"event": "LOCAL_PAPER_POSITION_SETTLED", "known_at_ms": 800_000}
    assert last_exit_at([recent, delayed, legacy], 1_000_000) == 800_000
    assert last_exit_at([], 1000) is None


def test_exit_evidence_is_not_modified_by_timing_projection():
    events = [settlement()]
    original = deepcopy(events)
    last_exit_at(events, 1_000_000)
    assert events == original


def test_frozen_plan_uses_confirmed_fill_time_but_keeps_original_parameters(tmp_path, monkeypatch):
    from decimal import Decimal

    from execution.history import AuditEvent
    from execution.live_plans import freeze_candidate
    from tests.test_live_demo_engine import engine
    from validation_strategies.range_reversion import PARAMETERS, RangeReversionPlugin

    instance, client, store, now = engine(tmp_path, monkeypatch)
    before = deepcopy(dict(PARAMETERS))
    event = settlement(actual=now[0] - 7_200_000, known=now[0])
    state = store.history.snapshot()[0]
    store.history.append(
        AuditEvent(
            "delayed-settlement",
            state,
            "LIVE_POSITION_SETTLED",
            now[0],
            state,
            "TEST",
            "FLAT",
            tuple(event["order_ids"]),
            event["symbol"],
            "0.1.0",
            event["evidence_json"],
        )
    )
    plan, _ = freeze_candidate(
        instance.scanner,
        store,
        {"instrument": "BTC-USDT-SWAP", "symbol": event["symbol"]},
        RangeReversionPlugin(),
        PARAMETERS,
        now[0],
        Decimal(100),
        3,
    )
    assert "COOLDOWN_ACTIVE" not in plan.reason_codes
    assert dict(PARAMETERS) == before and client.creates == []
