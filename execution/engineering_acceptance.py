"""Explicit single demo transport acceptance, separate from strategy performance.

Default is no execution. The CLI requires the fixed human-authorized one-shot
token. It uses the existing account-bound journal and broker, never a live key,
does not resume the automatic service and never closes an unowned position.
"""

import argparse
import json
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from execution.controller import DemoController, EntryIntent
from execution.history import AuditEvent
from execution.okx_demo import DemoTransportError, OkxDemoBroker, client_from_local_env
from execution.runtime_store import RuntimeStore, exclusive_file
from execution.settlement import closed_position_settlement
from risk.engineering_session import AUTHORIZATION, BUDGET, EngineeringSession
from risk.okx_snapshot import build_okx_risk, number
from risk.pretrade import assess_pretrade
from validation_core.contracts import canonical, digest

SYMBOL = "BTC/USDT:USDT"
INSTRUMENT = "BTC-USDT-SWAP"
IDENTITY = "ENGINEERING_ACCEPTANCE_ONLY"


def now():
    return time.time_ns() // 1_000_000


def record(history, event, evidence, *, order_ids=(), state=None):
    prior = history.snapshot()[0]
    history.append(
        AuditEvent(
            uuid4().hex,
            prior,
            event,
            now(),
            state or prior,
            "NOT_A_STRATEGY_SIGNAL_OR_PERFORMANCE",
            "UNKNOWN",
            order_ids,
            SYMBOL,
            "engineering-acceptance-1",
            canonical(evidence),
        )
    )


class AcceptanceClient:
    """Same ccxt transport, with a durable one-opening-attempt limit."""

    def __init__(self, client, session):
        self.client, self.session = client, session
        self.errors = []

    def __getattr__(self, name):
        return getattr(self.client, name)

    def create_order(self, symbol, kind, side, quantity, price, params):
        if not params.get("reduceOnly"):
            if symbol != SYMBOL or params.get("marginMode") != "isolated":
                raise ValueError("ACCEPTANCE_ORDER_SCOPE_MISMATCH")
            self.session.reserve_entry(params["clientOrderId"])
        try:
            return self.client.create_order(symbol, kind, side, quantity, price, params)
        except Exception as error:
            codes = re.findall(r'"(?:sCode|code)"\s*:\s*"(\d+)"', str(error))
            self.errors.append({"error_type": type(error).__name__, "codes": codes})
            raise


def close_owned(controller, intent):
    broker = controller.broker
    order = broker.reconcile_order(intent.client_id)
    position = broker.observe_position(intent.symbol)
    if (
        not order.known
        or order.filled <= 0
        or order.remaining != 0
        or not position.complete
        or position.quantity != order.filled
        or position.side != intent.risk.side
    ):
        raise ValueError("OWNED_ACCEPTANCE_EXPOSURE_NOT_CONFIRMED")
    close_id = "cqexit" + uuid4().hex[:26]
    with controller._exclusive():
        record(
            controller.history,
            "EMERGENCY_CLOSE_RESERVED",
            {"order_observation": order, "purpose": "ENGINEERING_ACCEPTANCE_EXIT"},
            order_ids=(intent.client_id, close_id),
            state="EXIT_PENDING",
        )
    broker.emergency_close(
        close_id, intent.symbol, intent.risk.side, order.filled, reduce_only=True
    )
    return close_id


def run_acceptance(client, output: Path, authorization: str):
    if authorization != AUTHORIZATION:
        raise ValueError("EXPLICIT_DEMO_ACCEPTANCE_AUTHORIZATION_REQUIRED")
    raw_broker = OkxDemoBroker(client)
    store = RuntimeStore(raw_broker.history.path)
    account = raw_broker.reconcile_account()
    if (
        not account.complete
        or account.positions_open is not False
        or account.orders_open is not False
    ):
        raise ValueError("PRESERVE_MANUAL_POSITIONS_ACCOUNT_MUST_BE_FLAT")
    output.mkdir(parents=True, exist_ok=False)
    # Pause and gracefully stop the ordinary service, without unpausing it later.
    store.control(pause=True, stop=True)
    return _wait_and_run(client, raw_broker, store, output, authorization)


def _wait_and_run(client, raw_broker, store, output, authorization):
    lock = store.path.with_suffix(".service.lock")
    for _ in range(30):
        try:
            context = exclusive_file(lock)
            context.__enter__()
            break
        except OSError:
            time.sleep(1)
    else:
        raise ValueError("ORDINARY_SERVICE_STILL_OWNS_EXECUTION")
    try:
        return _run_locked(client, raw_broker, store, output, authorization)
    finally:
        context.__exit__(None, None, None)


def _run_locked(client, raw_broker, store, output, authorization):
    backup = output / "AccountBefore.sqlite3"
    with closing(sqlite3.connect(store.path)) as source, closing(sqlite3.connect(backup)) as target:
        source.backup(target)
    archive_hash = sha256(backup.read_bytes()).hexdigest()
    session = EngineeringSession(store.path.parent / "engineering-issue90.sqlite3")
    balances = raw_broker._rows(raw_broker._read(client.privateGetAccountBalance, {"ccy": "USDT"}))
    equity = number(
        next(r for r in balances[0]["details"] if r["ccy"] == "USDT")["eq"], positive=True
    )
    try:
        previous = session.snapshot()
    except ValueError:
        previous = None
    if previous:
        if previous["authorization"] != authorization or previous["entry_attempted"]:
            raise ValueError("ACCEPTANCE_SINGLE_ENTRY_ALREADY_ATTEMPTED_NO_RESET")
        # A failed preflight resumes the same epoch, never a new equity baseline.
        session.observe(now(), equity)
    else:
        session.begin(authorization, now(), equity, archive_hash)
    wrapped = AcceptanceClient(client, session)
    broker = OkxDemoBroker(wrapped)
    controller = DemoController(broker.history, broker)
    if controller.reconcile(now()) != "READY":
        raise ValueError("ACCOUNT_NOT_CONFIRMED_FLAT")
    record(broker.history, "ENGINEERING_ACCEPTANCE_EPOCH", session.snapshot())
    report = {
        "kind": "OKX_DEMO_ENGINEERING_ACCEPTANCE_V1",
        "purpose": IDENTITY,
        "formal_admission": False,
        "strategy_performance": False,
        "archive_sha256": archive_hash,
        "session": session.snapshot(),
    }

    def save():
        report["known_at_ms"] = now()
        report["transport_errors"] = wrapped.errors
        report["session"] = session.snapshot()
        (output / "Acceptance.json").write_text(canonical(report), encoding="utf-8")

    try:
        # Warm ccxt's market cache before collecting the time-sensitive snapshot.
        client.load_markets()
        instrument = broker._rows(
            broker._read(
                client.publicGetPublicInstruments, {"instType": "SWAP", "instId": INSTRUMENT}
            )
        )[0]
        fee = broker._rows(
            broker._read(
                client.privateGetAccountTradeFee,
                {"instType": "SWAP", "instFamily": instrument["instFamily"]},
            )
        )[0]
        fee = {**fee, "takerU": fee.get("takerU") or fee.get("taker")}
        tiers = broker._rows(
            broker._read(
                client.publicGetPublicPositionTiers,
                {"instType": "SWAP", "tdMode": "isolated", "instFamily": instrument["instFamily"]},
            )
        )
        balance = broker._rows(broker._read(client.privateGetAccountBalance, {"ccy": "USDT"}))[0]
        current_equity = number(
            next(r for r in balance["details"] if r["ccy"] == "USDT")["eq"], positive=True
        )
        for _ in range(30):
            funding = broker._rows(
                broker._read(client.publicGetPublicFundingRate, {"instId": INSTRUMENT})
            )[0]
            if 0 <= now() - int(funding["ts"]) <= 45_000:
                break
            time.sleep(1)
        else:
            raise ValueError("ACCEPTANCE_FRESH_FUNDING_UNAVAILABLE")
        report["risk_input_times"] = {
            "local_ms": now(),
            "funding_ts": funding.get("ts"),
            "funding_instrument": funding.get("instId"),
            "instrument": instrument.get("instId"),
        }
        save()
        stamp = now()
        circuit = session.observe(stamp, current_equity)
        book = broker._rows(
            broker._read(client.publicGetMarketBooks, {"instId": INSTRUMENT, "sz": "1"})
        )[0]
        tick = number(instrument["tickSz"], positive=True)
        entry = (
            number(book["asks"][0][0], positive=True) * Decimal("1.001") / tick
        ).to_integral_value(rounding=ROUND_CEILING) * tick
        stop = (entry * Decimal(".995") / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
        risk = build_okx_risk(
            now_ms=now(),
            observed_ms=stamp,
            side="LONG",
            entry=entry,
            stop=stop,
            investment=BUDGET,
            leverage=3,
            holding_ms=60_000,
            instrument=instrument,
            balance=balance,
            fee=fee,
            funding=funding,
            tiers=tiers,
            circuit=circuit,
            admitted=False,
            flat_confirmed=True,
            research_authorized=True,
        )
        minimum = (risk.minimum_quantity / risk.quantity_step).to_integral_value(
            rounding=ROUND_CEILING
        ) * risk.quantity_step
        risk = replace(
            risk,
            remaining_nominal_budget=minimum * risk.contract_size * entry,
            entry_risk_cap=Decimal(1),
        )
        decision = assess_pretrade(risk)
        if not decision.allowed or decision.quantity != minimum or decision.margin > BUDGET:
            raise ValueError("MINIMUM_ACCEPTANCE_ORDER_RISK_REJECTED")
        identifier = "cqeng" + uuid4().hex[:27]
        intent = EntryIntent(
            identifier,
            SYMBOL,
            IDENTITY,
            "engineering-acceptance-1",
            digest({"purpose": IDENTITY, "session": session.snapshot(), "risk": risk}),
            stamp + 10_000,
            stamp,
            int(book["ts"]),
            risk,
        )
        report.update(intent=asdict(intent), risk_decision=asdict(decision))
        save()

        def permit(candidate):
            return candidate == intent and not session.snapshot()["entry_attempted"]

        def risk_provider(candidate):
            if not permit(candidate):
                raise ValueError("ACCEPTANCE_INTENT_NOT_AUTHORIZED")
            fresh = broker._rows(broker._read(client.privateGetAccountBalance, {"ccy": "USDT"}))[0]
            actual = number(
                next(r for r in fresh["details"] if r["ccy"] == "USDT")["eq"], positive=True
            )
            state = session.observe(now(), actual)
            if state.latched or abs(actual - current_equity) > Decimal(".00000001"):
                raise ValueError("ACCEPTANCE_ACCOUNT_CHANGED_REVIEW_REQUIRED")
            return risk

        def fresh_quote(candidate):
            book = broker._rows(
                broker._read(client.publicGetMarketBooks, {"instId": INSTRUMENT, "sz": "1"})
            )[0]
            mark = broker._rows(
                broker._read(
                    client.publicGetPublicMarkPrice, {"instType": "SWAP", "instId": INSTRUMENT}
                )
            )[0]
            stamp = min(int(book["ts"]), int(mark["ts"]))
            if not 0 <= now() - stamp <= 2000:
                raise ValueError("ACCEPTANCE_QUOTE_STALE")
            return {
                "known_at_ms": stamp,
                "ask": number(book["asks"][0][0], positive=True),
                "bid": number(book["bids"][0][0], positive=True),
                "mark": number(mark["markPx"], positive=True),
            }

        broker.entry_quote_check = fresh_quote
        broker.risk_snapshot = risk_provider
        controller.research_authorization = permit
        report["submit_state"] = controller.submit(intent, now())
        save()
        # Query the original IDs only. Never retry an entry or manufacture another close.
        for _ in range(30):
            opening = broker.reconcile_order(identifier)
            report["opening"] = asdict(opening)
            if opening.known and opening.filled > 0:
                if controller.history.snapshot()[0] == "RECONCILE":
                    with controller._exclusive():
                        controller._observe(intent, minimum, opening, now())
                report["protection_confirmed"] = any(
                    e["event"] == "EXCHANGE_STOP_CONFIRMED" and identifier in e["order_ids"]
                    for e in broker.history.events()
                )
                if controller.history.snapshot()[0] == "OPEN" and not report.get("exit_client_id"):
                    report["exit_client_id"] = close_owned(controller, intent)
            if opening.known and opening.filled > 0:
                broker.cleanup_flat_stop(identifier)
            account = broker.reconcile_account()
            report["flat_after"] = (
                account.complete
                and account.positions_open is False
                and account.orders_open is False
            )
            if report["flat_after"] and opening.known and opening.filled > 0:
                rows = broker._rows(
                    broker._read(
                        client.privateGetAccountPositionsHistory,
                        {"instType": "SWAP", "instId": INSTRUMENT, "limit": "100"},
                    )
                )
                matches = [
                    closed_position_settlement(
                        r,
                        instrument=INSTRUMENT,
                        quantity=opening.filled,
                        opened_after_ms=stamp,
                        closed_before_ms=now(),
                    )
                    for r in rows
                ]
                complete = [s for s in matches if s.complete]
                if len(complete) == 1:
                    report["settlement"] = asdict(complete[0])
                    break
            save()
            if opening.known and opening.filled == 0 and opening.remaining == 0:
                break
            time.sleep(1)
        report["success"] = bool(
            report.get("protection_confirmed")
            and report.get("flat_after")
            and report.get("settlement")
        )
        record(broker.history, "ENGINEERING_ACCEPTANCE_RESULT", report, order_ids=(identifier,))
        store.rolling_cache("engineering-acceptance-result", report)
        save()
        return report
    except Exception as error:
        report.update(
            success=False,
            error_type=type(error).__name__,
            reason=str(error)
            if type(error) in {ValueError, DemoTransportError}
            else "ACCEPTANCE_CHECK_FAILED",
        )
        save()
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--authorization", required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({"executed": False, "reason": "EXPLICIT_EXECUTE_REQUIRED"}))
        return
    result = run_acceptance(client_from_local_env(args.env_file), args.output, args.authorization)
    print(canonical(result))


if __name__ == "__main__":
    main()
