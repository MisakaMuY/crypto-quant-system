"""One bounded demo-only reduction after an expired owned holding deadline.

An absent old order remains unknown. Recovery requires a fresh, unmodified owned
position, complete bounded fill history and its original live exchange stop.
There is at most one extra reduce-only request; the symbol is quarantined after
verified settlement. This never creates an entry or restores trading permission.
"""

import json
from dataclasses import asdict
from decimal import Decimal
from hashlib import sha256

from execution.controller import DemoController
from execution.history import AuditEvent
from execution.okx_demo import ALGO_TYPES
from execution.settlement import closed_position_settlement
from validation_core.contracts import canonical


class RecoveryRefusal(ValueError):
    """Only fixed internal refusal codes; never wraps exchange exception text."""


def recover_owned_exit(broker, entry_id, *, apply=False):
    controller = DemoController(broker.history, broker, clock=broker.clock)
    with controller._exclusive():
        return _recover_locked(broker, entry_id, apply=apply)


def _append(broker, key, event, reason, data, ids, evidence, state=None, position="UNKNOWN"):
    if broker.history.find_event(key):
        return
    current = broker.history.snapshot()[0]
    broker.history.append(
        AuditEvent(
            key,
            current,
            event,
            broker.clock(),
            state or current,
            reason,
            position,
            tuple(ids),
            data["symbol"],
            data["strategy_version"],
            canonical(evidence),
        )
    )


def _recover_locked(broker, entry_id, *, apply):
    if broker.demo_verified is not True or broker.execution_venue != "OKX_DEMO":
        raise RecoveryRefusal("DEMO_ONLY_RECOVERY")
    events = broker.history.events()
    entries = [e for e in events if e["event"] == "ENTRY_INTENT_RESERVED"]
    if not entries or entries[-1]["order_ids"] != [entry_id]:
        raise RecoveryRefusal("LATEST_OWNED_ENTRY_REQUIRED")
    reserved = entries[-1]
    data = json.loads(reserved["evidence_json"])["intent"]
    if data["client_id"] != entry_id or data["risk"]["execution_venue"] != "OKX_DEMO":
        raise RecoveryRefusal("ENTRY_IDENTITY_MISMATCH")
    subsequent = events[events.index(reserved) + 1 :]
    recovery_id = sha256(("owned-deadline-recovery-v1:" + entry_id).encode()).hexdigest()[:32]
    key = "owned-deadline-recovery:" + entry_id
    result = {
        "kind": "OWNED_DEMO_EXIT_RECOVERY_V1",
        "entry_client_id": entry_id,
        "recovery_client_id": recovery_id,
        "apply": apply,
        "orders_submitted": 0,
        "old_exit_rejected": False,
        "trading_resumed": False,
    }
    if any(e["event"] == "LIVE_POSITION_SETTLED" for e in subsequent):
        return {**result, "state": "ALREADY_SETTLED"}
    prior = broker.history.find_event(key)
    if not prior:
        exits = [e for e in subsequent if e["event"] == "EMERGENCY_CLOSE_RESERVED"]
        if len(exits) != 1:
            raise RecoveryRefusal("ONE_ORIGINAL_UNRESOLVED_EXIT_REQUIRED")
        if broker.history.snapshot()[0] != "HALTED_WITH_EXPOSURE":
            raise RecoveryRefusal("HALTED_OWNED_POSITION_REQUIRED")
        started = broker.clock()
        if started < reserved["known_at_ms"] + data["risk"]["maximum_holding_ms"]:
            raise RecoveryRefusal("HOLDING_DEADLINE_NOT_REACHED")
        original = exits[0]["order_ids"][-1]
        unknown = broker.reconcile_order(original)
        if unknown.known:
            raise RecoveryRefusal("ORIGINAL_EXIT_MUST_BE_RECONCILED_NORMALLY")
        opened = broker.reconcile_order(entry_id)
        position = broker.observe_position(data["symbol"])
        if (
            not opened.known
            or opened.status != "FILLED"
            or opened.remaining != 0
            or opened.average_price is None
            or opened.filled <= 0
            or not position.complete
            or position.side != data["risk"]["side"]
            or position.quantity != opened.filled
            or opened.protected_quantity != opened.filled
            or not opened.stop_reduce_only
            or opened.stop_reference != "MARK"
            or opened.stop_price != Decimal(data["risk"]["stop_price"])
        ):
            raise RecoveryRefusal("UNCHANGED_OWNED_POSITION_AND_STOP_REQUIRED")
        instrument = broker._market(data["symbol"])["id"]
        fills = broker._rows(
            broker._read(
                broker.client.privateGetTradeFillsHistory,
                {
                    "instType": "SWAP",
                    "instId": instrument,
                    "begin": str(reserved["known_at_ms"]),
                    "end": str(started),
                    "limit": "100",
                },
            )
        )
        if not fills or len(fills) >= 100 or len({f.get("tradeId") for f in fills}) != len(fills):
            raise RecoveryRefusal("COMPLETE_BOUNDED_FILL_HISTORY_REQUIRED")
        side = "buy" if data["risk"]["side"] == "LONG" else "sell"
        if any(
            f.get("instId") != instrument
            or f.get("clOrdId") != entry_id
            or not f.get("tradeId")
            or f.get("side") != side
            or f.get("posSide") != "net"
            or not reserved["known_at_ms"] <= int(f["ts"]) <= started
            for f in fills
        ):
            raise RecoveryRefusal("OTHER_TRADING_ACTIVITY_REFUSED")
        if sum((Decimal(f["fillSz"]) for f in fills), Decimal(0)) != opened.filled:
            raise RecoveryRefusal("OWNED_FILL_QUANTITY_MISMATCH")
        pending = broker._rows(
            broker._read(
                broker.client.privateGetTradeOrdersPending, {"instId": instrument, "limit": "100"}
            )
        )
        if pending:
            raise RecoveryRefusal("OTHER_PENDING_ORDERS_REFUSED")
        algos = []
        for kind in ALGO_TYPES:
            algos.extend(
                broker._rows(
                    broker._read(
                        broker.client.privateGetTradeOrdersAlgoPending,
                        {"instId": instrument, "ordType": kind, "limit": "100"},
                    )
                )
            )
        if len(algos) != 1 or algos[0].get("algoId") != opened.stop_order_id:
            raise RecoveryRefusal("OTHER_ALGO_ORDERS_REFUSED")
        if not 0 <= broker.clock() - started <= 10_000:
            raise RecoveryRefusal("RECOVERY_PROOF_STALE")
        evidence = {
            "kind": "OWNED_DEADLINE_RECOVERY_GUARD_V1",
            "original_exit": original,
            "entry_client_id": entry_id,
            "order_observation": asdict(opened),
            "position_observation": asdict(position),
            "fills": fills,
            "observed_at_ms": started,
            "old_exit_rejected": False,
        }
        result["guard"] = evidence
        if not apply:
            return {**result, "state": "READY_FOR_BOUNDED_REDUCTION"}
        _append(
            broker,
            key,
            "EMERGENCY_CLOSE_RESERVED",
            "OWNED_MAX_HOLDING_RECOVERY",
            data,
            [entry_id, recovery_id],
            evidence,
            "EXIT_PENDING",
            "OPEN",
        )
        # A durable reservation is consumed even if submission raises or times out.
        # Re-running this operation only reconciles the SAME recovery ID.
        try:
            broker.emergency_close(
                recovery_id, data["symbol"], data["risk"]["side"], opened.filled, reduce_only=True
            )
        except Exception:
            pass
        result["submission_attempts"] = int(
            broker.history.find_event("transport:CREATE_EMERGENCY_EXIT:" + recovery_id) is not None
        )
    elif not apply:
        return {**result, "state": "RECOVERY_ALREADY_RESERVED_QUERY_ONLY"}
    closing = broker.reconcile_order(recovery_id)
    expected = Decimal(
        json.loads(broker.history.find_event(key)["evidence_json"])["order_observation"]["filled"]
    )
    result["orders_submitted"] = 1 if closing.known and closing.status == "FILLED" else None
    position = broker.observe_position(data["symbol"])
    if (
        not closing.known
        or closing.status != "FILLED"
        or closing.remaining != 0
        or closing.filled != expected
        or not position.complete
        or position.quantity != 0
    ):
        return {**result, "state": "RECOVERY_PENDING_OR_UNKNOWN"}
    broker.cleanup_flat_stop(entry_id)
    account = broker.reconcile_account()
    if (
        not account.complete
        or account.positions_open is not False
        or account.orders_open is not False
    ):
        return {**result, "state": "FLAT_SYMBOL_ACCOUNT_RECONCILIATION_PENDING"}
    market = broker._market(data["symbol"])
    entry_rows = broker._rows(
        broker._read(
            broker.client.privateGetTradeOrder, {"instId": market["id"], "clOrdId": entry_id}
        )
    )
    close_rows = broker._rows(
        broker._read(
            broker.client.privateGetTradeOrder, {"instId": market["id"], "clOrdId": recovery_id}
        )
    )
    rows = broker._rows(
        broker._read(
            broker.client.privateGetAccountPositionsHistory,
            {"instType": "SWAP", "instId": market["id"], "limit": "100"},
        )
    )
    if len(entry_rows) != 1 or len(close_rows) != 1:
        return {**result, "state": "COMPLETE_COST_PROOF_PENDING"}
    entry, close = entry_rows[0], close_rows[0]
    for order, expected_side, client_id in (
        (entry, "buy" if data["risk"]["side"] == "LONG" else "sell", entry_id),
        (close, "sell" if data["risk"]["side"] == "LONG" else "buy", recovery_id),
    ):
        if (
            order.get("clOrdId") != client_id
            or order.get("instId") != market["id"]
            or order.get("tdMode") != "isolated"
            or order.get("posSide") != "net"
            or order.get("side") != expected_side
            or order.get("state") != "filled"
            or order.get("feeCcy") != "USDT"
            or Decimal(order["sz"]) != closing.filled
            or Decimal(order["accFillSz"]) != closing.filled
        ):
            return {**result, "state": "COMPLETE_COST_PROOF_PENDING"}
    if close.get("reduceOnly") not in (True, "true"):
        raise RecoveryRefusal("RECOVERY_REDUCE_ONLY_PROOF_REQUIRED")
    matches = []
    guard = json.loads(broker.history.find_event(key)["evidence_json"])
    first_fill = min(int(f["ts"]) for f in guard["fills"])
    for row in rows:
        if int(row.get("cTime", "-1")) != first_fill or int(row.get("uTime", "-1")) != int(
            close["uTime"]
        ):
            continue
        settled = closed_position_settlement(
            row,
            instrument=market["id"],
            quantity=closing.filled,
            opened_after_ms=reserved["known_at_ms"],
            closed_before_ms=broker.clock(),
        )
        gross = (
            (Decimal(close["avgPx"]) - Decimal(entry["avgPx"]))
            * expected
            * Decimal(data["risk"]["contract_size"])
        )
        if data["risk"]["side"] == "SHORT":
            gross = -gross
        if (
            settled.complete
            and settled.gross_pnl == gross
            and settled.average_entry_price == Decimal(entry["avgPx"])
            and settled.average_exit_price == Decimal(close["avgPx"])
            and settled.trading_fee == Decimal(entry["fee"]) + Decimal(close["fee"])
        ):
            matches.append(settled)
    if len(matches) != 1:
        return {**result, "state": "COMPLETE_COST_PROOF_PENDING"}
    original = json.loads(broker.history.find_event(key)["evidence_json"])["original_exit"]
    proof = {
        "entry_order": entry,
        "closing_order": close,
        "settlement": matches[0],
        "original_exit_still_unknown": original,
        "future_entry_for_symbol_prohibited": True,
    }
    _append(
        broker,
        "exit-quarantine:" + original,
        "UNRESOLVED_REDUCE_ONLY_EXIT_QUARANTINED",
        "OWNED_POSITION_CLOSED_BY_VERIFIED_DEADLINE_RECOVERY",
        data,
        [original],
        proof,
        position="FLAT",
    )
    _append(
        broker,
        "owned-recovery-settled:" + entry_id,
        "LIVE_POSITION_SETTLED",
        "RECOVERY_CLOSE_AND_COSTS_RECONCILED",
        data,
        [entry_id, recovery_id],
        {**proof, "intent": data, "formal_admission": False},
        "HALTED",
        "FLAT",
    )
    return {**result, "state": "SETTLED_REMAIN_HALTED", "settlement": asdict(matches[0])}
