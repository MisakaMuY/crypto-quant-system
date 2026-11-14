"""Demo-only order controller with durable intent and protection observations."""

import json
import os
import re
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Protocol
from uuid import uuid4

from execution.history import AuditEvent, DemoHistory
from execution.transport_diagnostics import failure_category
from risk.pretrade import PretradeRequest, assess_pretrade
from validation_core.contracts import canonical, digest

# Export only known internal protocol codes, never exchange exception bodies.
SUBMISSION_FAILURE_CODES = {
    "LEVERAGE_WRITE_UNKNOWN",
    "LEVERAGE_NOT_CONFIRMED",
    "FRESH_QUOTE_OUTSIDE_LIMIT_OR_STOP",
    "INTENT_STALE_AFTER_PREFLIGHT",
    "ACCOUNT_NOT_CONFIRMED_FLAT",
    "ORDER_SUBMISSION_UNKNOWN_QUERY_CLIENT_ID",
}


@dataclass(frozen=True)
class EntryIntent:
    client_id: str
    symbol: str
    strategy_id: str
    strategy_version: str
    plan_hash: str
    expires_at_ms: int
    account_observed_at_ms: int
    quote_observed_at_ms: int
    risk: PretradeRequest


@dataclass(frozen=True)
class AccountObservation:
    known_at_ms: int
    complete: bool
    positions_open: bool | None
    orders_open: bool | None


@dataclass(frozen=True)
class OrderObservation:
    known: bool
    status: str
    filled: Decimal
    remaining: Decimal
    protected_quantity: Decimal = Decimal(0)
    stop_order_id: str | None = None
    stop_price: Decimal | None = None
    stop_reduce_only: bool = False
    stop_reference: str | None = None
    average_price: Decimal | None = None
    failure_code: str | None = None


@dataclass(frozen=True)
class PositionObservation:
    known_at_ms: int
    complete: bool
    quantity: Decimal | None
    side: str | None


class DemoBroker(Protocol):
    demo_verified: bool

    def reconcile_account(self) -> AccountObservation: ...
    def submit_protected_entry(
        self, intent: EntryIntent, quantity: Decimal
    ) -> OrderObservation: ...
    def cancel_and_reconcile(self, client_id: str) -> OrderObservation: ...
    def reconcile_order(self, client_id: str) -> OrderObservation: ...
    def observe_position(self, symbol: str) -> PositionObservation: ...
    def emergency_close(
        self, client_id: str, symbol: str, side: str, quantity: Decimal, *, reduce_only: bool
    ) -> bool: ...


class DemoController:
    """Single-active-entry controller per persistent store, fail closed on restart.

    Admission is checked through an injected evidence verifier, defaulting to
    refusal. Caller booleans alone cannot enable a strategy. The future broker
    adapter must verify instrument rules and real stop observations independently.
    """

    def __init__(
        self,
        history: DemoHistory,
        broker: DemoBroker,
        admission: Callable[[EntryIntent], bool] = lambda _: False,
        clock: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
        research_authorization: Callable[[EntryIntent], bool] = lambda _: False,
    ):
        if broker.demo_verified is not True:
            raise ValueError("Only a verified demo broker is allowed")
        bound_history = getattr(broker, "history", None)
        if bound_history is not None and bound_history.path.resolve() != history.path.resolve():
            raise ValueError("Controller must use the broker's account-bound history")
        self.history, self.broker, self.admission = history, broker, admission
        self.clock = clock
        self.research_authorization = research_authorization
        self.simulation_policy = getattr(broker, "simulation_policy", None)

    @contextmanager
    def _exclusive(self):
        path = self.history.path.with_suffix(".lock")
        with path.open("a+b") as stream:
            stream.seek(0, 2)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno in {11, 13}:
                    raise OSError("Execution journal busy") from None
                raise
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def _record(
        self,
        event_id,
        event,
        now,
        to_state,
        reason,
        position,
        intent=None,
        order_ids=(),
        evidence=None,
        identity=None,
    ):
        state, _ = self.history.snapshot()
        self.history.append(
            AuditEvent(
                event_id,
                state,
                event,
                now,
                to_state,
                reason,
                position,
                order_ids,
                intent.symbol if intent else identity.get("symbol") if identity else None,
                intent.strategy_version
                if intent
                else identity.get("strategy_version")
                if identity
                else None,
                canonical(evidence) if evidence is not None else None,
            )
        )

    def reconcile(self, now_ms: int) -> str:
        with self._exclusive():
            return self._reconcile(now_ms)

    def _reconcile(self, now_ms: int) -> str:
        if self.broker.demo_verified is not True:
            return "DEMO_NOT_VERIFIED"
        prior_state = self.history.snapshot()[0]
        events = self.history.events() if prior_state not in {"DISABLED", "READY", "HALTED"} else []
        indices = [i for i, e in enumerate(events) if e["event"] == "ENTRY_INTENT_RESERVED"]
        tracked = (
            list(
                dict.fromkeys(
                    oid
                    for e in events[indices[-1] :]
                    if e["event"] in {"ENTRY_INTENT_RESERVED", "EMERGENCY_CLOSE_RESERVED"}
                    for oid in e["order_ids"]
                )
            )
            if indices
            else []
        )
        # Keep periodic audit evidence without inserting an identical request pair
        # every service tick. Reads still run on every call, including after restart.
        token = "reconcile:" + digest({"tracked": tracked, "bucket": now_ms // 300_000})
        if self.history.find_event(token) is None:
            self._record(
                token, "RECONCILE_REQUESTED", now_ms, "RECONCILE", "READ_ACCOUNT_FIRST", "UNKNOWN"
            )
        orders, terminal = [], True
        for client_id in tracked:
            try:
                order = self.broker.reconcile_order(client_id)
                known_terminal = (
                    order.known is True
                    and order.status in {"FILLED", "CANCELLED", "REJECTED", "NOT_SUBMITTED"}
                    and order.remaining == 0
                )
                orders.append({"client_id": client_id, "observation": order})
                terminal = terminal and known_terminal
            except Exception as error:
                terminal = False
                orders.append({"client_id": client_id, "failure_category": failure_category(error)})
        try:
            # Account reads remain useful diagnostics when a tracked request is
            # unresolved. They must NEVER override the separate terminal check.
            observation = self.broker.reconcile_account()
            now_ms = self.clock()
            valid = (
                observation.complete is True
                and type(observation.known_at_ms) is int
                and 0 <= now_ms - observation.known_at_ms <= 10_000
            )
            account_failure = None
        except Exception as error:
            now_ms = self.clock()
            valid = False
            observation = None
            account_failure = failure_category(error)
        flat = (
            terminal
            and valid
            and observation.positions_open is False
            and observation.orders_open is False
        )
        target = "READY" if flat else "HALTED_WITH_EXPOSURE"
        reason = (
            "CONFIRMED_FLAT"
            if flat
            else ("TRACKED_ORDER_UNRESOLVED" if not terminal else "ACCOUNT_UNKNOWN_OR_EXPOSED")
        )
        signature = {
            "request": token,
            "orders": orders,
            "account_fresh": valid,
            "account_complete": observation.complete if observation else None,
            "positions_open": observation.positions_open if observation else None,
            "orders_open": observation.orders_open if observation else None,
            "account_failure": account_failure,
            "target": target,
        }
        result_id = "reconcile-result:" + digest(signature)
        previous = self.history.find_event(result_id)
        if previous and self.history.snapshot()[0] == target:
            return target
        if previous:
            result_id += ":" + uuid4().hex
        self._record(
            result_id,
            "RECONCILE_RESULT",
            now_ms,
            target,
            reason,
            "FLAT" if flat else "UNKNOWN",
            evidence={
                "account_observation": observation,
                "tracked_orders": orders,
                "tracked_terminal": terminal,
                "account_failure": account_failure,
            },
        )
        return self.history.snapshot()[0]

    def monitor(self, now_ms: int, *, exit_signal: bool = False) -> str:
        """Manage an existing position even when no new strategy is admitted.

        The service supplies causal, frozen-strategy exit signals. Holding time
        starts at the durable entry reservation, conservatively before any fill.
        Unknown observations halt new entries; the exchange stop remains active.
        """
        with self._exclusive():
            if self.broker.demo_verified is not True:
                return "DEMO_NOT_VERIFIED"
            state = self.history.snapshot()[0]
            if state not in {"OPEN", "HALTED_WITH_EXPOSURE"}:
                return state
            events = self.history.events()
            reservations = [e for e in events if e["event"] == "ENTRY_INTENT_RESERVED"]
            if not reservations:
                return state
            reservation = reservations[-1]
            subsequent = events[events.index(reservation) + 1 :]
            if not any(
                e["event"] in {"EXCHANGE_STOP_CONFIRMED", "MODEL_STOP_CONFIRMED"}
                for e in subsequent
            ):
                return state
            # A previous uncertain close must be resolved by its original ID.
            # Monitoring must never manufacture a second exit request.
            if any(e["event"] == "EMERGENCY_CLOSE_RESERVED" for e in subsequent):
                return state
            data = json.loads(reservation["evidence_json"])["intent"]
            client_id = data["client_id"]
            token = uuid4().hex
            try:
                position = self.broker.observe_position(data["symbol"])
                now_ms = self.clock()
                if (
                    position.complete is not True
                    or type(position.known_at_ms) is not int
                    or not 0 <= now_ms - position.known_at_ms <= 10_000
                    or not isinstance(position.quantity, Decimal)
                    or not position.quantity.is_finite()
                    or position.quantity < 0
                    or (position.quantity > 0 and position.side != data["risk"]["side"])
                ):
                    raise ValueError("Position not verified")
                if position.quantity == 0:
                    account = self.broker.reconcile_account()
                    now_ms = self.clock()
                    flat = (
                        account.complete is True
                        and account.positions_open is False
                        and account.orders_open is False
                        and 0 <= now_ms - account.known_at_ms <= 10_000
                    )
                    self._record(
                        token,
                        "POSITION_ENDED_OBSERVED",
                        now_ms,
                        "HALTED" if flat else "HALTED_WITH_EXPOSURE",
                        "SETTLEMENT_REQUIRED" if flat else "REMAINDER_OR_ACCOUNT_UNKNOWN",
                        "FLAT" if flat else "UNKNOWN",
                        order_ids=(client_id,),
                        evidence={"position_observation": position},
                        identity=data,
                    )
                    return self.history.snapshot()[0]
                order = self.broker.reconcile_order(client_id)
                now_ms = self.clock()
                if not 0 <= now_ms - position.known_at_ms <= 10_000:
                    raise ValueError("Position became stale during protection query")
                protected = (
                    order.known is True
                    and order.stop_reduce_only is True
                    and order.stop_reference == "MARK"
                    and bool(order.stop_order_id)
                    and order.stop_price == Decimal(data["risk"]["stop_price"])
                    and order.protected_quantity == position.quantity
                )
                deadline = reservation["known_at_ms"] + data["risk"]["maximum_holding_ms"]
                reason = (
                    "STOP_NOT_VERIFIED"
                    if not protected
                    else "MAXIMUM_HOLDING_TIME"
                    if now_ms >= deadline
                    else "STRATEGY_EXIT_SIGNAL"
                    if exit_signal is True
                    else None
                )
                if reason == "STOP_NOT_VERIFIED":
                    # The exchange stop may have filled between the position
                    # read and pending-algo read. Re-read before creating an
                    # unnecessary reduce-only close for an already flat symbol.
                    current = self.broker.observe_position(data["symbol"])
                    checked_at = self.clock()
                    if (
                        current.complete is not True
                        or current.quantity is None
                        or not 0 <= checked_at - current.known_at_ms <= 10_000
                    ):
                        raise ValueError("Position changed during stop reconciliation")
                    if current.quantity == 0:
                        self._record(
                            token,
                            "POSITION_ENDED_OBSERVED",
                            checked_at,
                            "HALTED",
                            "STOP_FILL_RECONCILIATION_REQUIRED",
                            "FLAT",
                            order_ids=(client_id,),
                            evidence={"position_observation": current},
                            identity=data,
                        )
                        return "HALTED"
                    if current.quantity != position.quantity or current.side != position.side:
                        raise ValueError("Position changed during stop reconciliation")
                if reason is None:
                    self._record(
                        token,
                        "POSITION_MONITORED",
                        now_ms,
                        "OPEN",
                        "PROTECTION_CONFIRMED",
                        "OPEN",
                        order_ids=(client_id, order.stop_order_id),
                        evidence={"position_observation": position, "order_observation": order},
                        identity=data,
                    )
                    return "OPEN"
                close_id = uuid4().hex
                self._record(
                    token,
                    "EMERGENCY_CLOSE_RESERVED",
                    now_ms,
                    "EXIT_PENDING",
                    reason,
                    "OPEN",
                    order_ids=(client_id, close_id),
                    evidence={
                        "order_observation": replace(order, filled=position.quantity),
                        "position_observation": position,
                    },
                    identity=data,
                )
                flat = (
                    self.broker.emergency_close(
                        close_id,
                        data["symbol"],
                        data["risk"]["side"],
                        position.quantity,
                        reduce_only=True,
                    )
                    is True
                )
                now_ms = self.clock()
                self._record(
                    token + ":result",
                    "MANAGED_EXIT_RESULT",
                    now_ms,
                    "HALTED" if flat else "HALTED_WITH_EXPOSURE",
                    "SETTLEMENT_REQUIRED" if flat else "CLOSE_STATE_UNKNOWN",
                    "FLAT" if flat else "UNKNOWN",
                    order_ids=(close_id,),
                    identity=data,
                )
            except Exception:
                self._record(
                    token + ":unknown",
                    "POSITION_MONITOR_UNKNOWN",
                    self.clock(),
                    "HALTED_WITH_EXPOSURE",
                    "MANUAL_RECONCILIATION_REQUIRED",
                    "UNKNOWN",
                    order_ids=(client_id,),
                    identity=data,
                )
            return self.history.snapshot()[0]

    def submit(self, intent: EntryIntent, now_ms: int) -> str:
        with self._exclusive():
            return self._submit(intent, now_ms)

    def _submit(self, intent: EntryIntent, now_ms: int) -> str:
        if intent.symbol in getattr(self.broker, "quarantined_symbols", lambda: set())():
            return "UNRESOLVED_EXIT_SYMBOL_QUARANTINED"
        if intent.risk.execution_venue != getattr(self.broker, "execution_venue", "OKX_DEMO"):
            return "EXECUTION_VENUE_MISMATCH"
        if self.broker.demo_verified is not True:
            return "DEMO_NOT_VERIFIED"
        if any(
            type(t) is not int or t < 0
            for t in (
                now_ms,
                intent.expires_at_ms,
                intent.account_observed_at_ms,
                intent.quote_observed_at_ms,
            )
        ):
            raise ValueError("Intent timestamps must be nonnegative integer UTC milliseconds")
        if not re.fullmatch(r"[A-Za-z0-9]{1,32}", intent.client_id):
            raise ValueError("Invalid client order identifier")
        if not intent.symbol.endswith("/USDT:USDT") or not re.fullmatch(
            r"[a-f0-9]{64}", intent.plan_hash
        ):
            raise ValueError("Expected a USDT perpetual symbol and frozen plan hash")
        intent_hash = digest(intent)
        event_id = "intent:" + intent.client_id
        existing = self.history.find_event(event_id)
        if existing:
            if existing["reason"] != "INTENT_SHA256=" + intent_hash:
                raise ValueError("Client order identifier was reused for a different intent")
            return "ALREADY_RECORDED_NO_RESUBMIT"
        if self.history.snapshot()[0] != "READY":
            return "NOT_READY"
        if (
            now_ms >= intent.expires_at_ms
            or not 0 <= now_ms - intent.account_observed_at_ms <= 10_000
            or not 0 <= now_ms - intent.quote_observed_at_ms <= 2_000
        ):
            self.history.append(
                AuditEvent(
                    event_id,
                    "READY",
                    "PRETRADE_REJECTED_STALE",
                    now_ms,
                    "READY",
                    "INTENT_SHA256=" + intent_hash,
                    "FLAT",
                    (intent.client_id,),
                    intent.symbol,
                    intent.strategy_version,
                    canonical({"intent": intent, "controller_version": "demo-protocol-0.1"}),
                )
            )
            return "STALE_OR_FUTURE_SNAPSHOT"
        try:
            admitted = self.admission(intent) is True
        except Exception:
            admitted = False
        try:
            research_allowed = self.research_authorization(intent) is True
        except Exception:
            research_allowed = False
        risk = assess_pretrade(
            replace(
                intent.risk,
                strategy_admitted=admitted,
                research_demo_authorized=research_allowed,
            ),
            simulation_policy=self.simulation_policy,
        )
        if not risk.allowed:
            self.history.append(
                AuditEvent(
                    event_id,
                    "READY",
                    "PRETRADE_REJECTED:" + risk.reason,
                    now_ms,
                    "READY",
                    "INTENT_SHA256=" + intent_hash,
                    "FLAT",
                    (intent.client_id,),
                    intent.symbol,
                    intent.strategy_version,
                    canonical(
                        {
                            "intent": intent,
                            "risk_decision": risk,
                            "controller_version": "demo-protocol-0.1",
                        }
                    ),
                )
            )
            return risk.reason
        # The compare-and-set transaction wins before any external submission.
        # A second writer observing READY cannot append another READY->PENDING event.
        self.history.append(
            AuditEvent(
                event_id,
                "READY",
                "ENTRY_INTENT_RESERVED",
                now_ms,
                "ENTRY_PENDING",
                "INTENT_SHA256=" + intent_hash,
                "FLAT",
                (intent.client_id,),
                intent.symbol,
                intent.strategy_version,
                canonical(
                    {
                        "intent": intent,
                        "risk_decision": risk,
                        "controller_version": "demo-protocol-0.1",
                        "simulation_policy": self.simulation_policy,
                    }
                ),
            )
        )
        try:
            observation = self.broker.submit_protected_entry(intent, risk.quantity)
        except Exception as error:
            self._record(
                event_id + ":unknown",
                "ORDER_UNKNOWN",
                self.clock(),
                "RECONCILE",
                "QUERY_BEFORE_ANY_RETRY",
                "UNKNOWN",
                intent,
                (intent.client_id,),
                evidence={
                    "failure_code": str(error)
                    if str(error) in SUBMISSION_FAILURE_CODES
                    else "SUBMISSION_PROTOCOL_FAILURE",
                },
            )
            return "RECONCILE"
        try:
            return self._observe(intent, risk.quantity, observation, self.clock())
        except Exception:
            self._record(
                event_id + ":protocol-error",
                "BROKER_PROTOCOL_ERROR",
                self.clock(),
                "HALTED_WITH_EXPOSURE",
                "ORDER_OBSERVATION_INVALID",
                "UNKNOWN",
                intent,
            )
            return "HALTED_WITH_EXPOSURE"

    def _observe(self, intent, maximum, observation, now):
        key = "intent:" + intent.client_id

        def halt(reason, position="UNKNOWN"):
            self._record(
                key + ":halt",
                "EXPOSURE_UNRESOLVED",
                now,
                "HALTED_WITH_EXPOSURE",
                reason,
                position,
                intent,
                (intent.client_id,),
            )
            return "HALTED_WITH_EXPOSURE"

        if observation.known is not True or observation.status == "UNKNOWN":
            self._record(
                key + ":unknown",
                "ORDER_UNKNOWN",
                now,
                "RECONCILE",
                "QUERY_BEFORE_ANY_RETRY",
                "UNKNOWN",
                intent,
                (intent.client_id,),
            )
            return "RECONCILE"
        for value in (observation.filled, observation.remaining):
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                return halt("INVALID_ORDER_OBSERVATION")
        if observation.remaining > 0 or observation.status == "PARTIAL":
            self._record(
                key + ":cancel",
                "CANCEL_AND_RECONCILE",
                now,
                "RECONCILE",
                "PARTIAL_OR_OPEN_REMAINDER",
                "UNKNOWN",
                intent,
                (intent.client_id,),
            )
            try:
                observation = self.broker.cancel_and_reconcile(intent.client_id)
                now = self.clock()
            except Exception:
                now = self.clock()
                return halt("CANCELLATION_STATE_UNKNOWN")
            if observation.known is not True or observation.remaining != 0:
                return halt("REMAINDER_UNRESOLVED")
            if (
                not isinstance(observation.filled, Decimal)
                or not observation.filled.is_finite()
                or observation.filled < 0
            ):
                return halt("INVALID_RECONCILED_FILL")
        if observation.filled == 0:
            if observation.status not in {"REJECTED", "CANCELLED"}:
                return halt("ZERO_FILL_STATUS_UNRESOLVED")
            self._record(
                key + ":empty", "ENTRY_NOT_FILLED", now, "READY", "NO_EXPOSURE", "FLAT", intent
            )
            return "READY"
        if observation.status not in {"FILLED", "CANCELLED"}:
            return halt("FILL_STATUS_UNRESOLVED", "OPEN")
        protected = (
            observation.filled <= maximum
            and isinstance(observation.stop_order_id, str)
            and bool(observation.stop_order_id.strip())
            and isinstance(observation.protected_quantity, Decimal)
            and observation.protected_quantity.is_finite()
            and observation.protected_quantity == observation.filled
            and observation.stop_price == intent.risk.stop_price
            and observation.stop_reduce_only is True
            and observation.stop_reference == "MARK"
        )
        if protected:
            self._record(
                key + ":open",
                "MODEL_STOP_CONFIRMED"
                if getattr(self.broker, "execution_venue", "OKX_DEMO") == "LOCAL_PAPER"
                else "EXCHANGE_STOP_CONFIRMED",
                now,
                "OPEN",
                "FILLED_QUANTITY_PROTECTED",
                "OPEN",
                intent,
                (intent.client_id, observation.stop_order_id),
                evidence={"order_observation": observation, "maximum_quantity": maximum},
            )
            return "OPEN"
        close_id = uuid4().hex
        self._record(
            key + ":close",
            "EMERGENCY_CLOSE_RESERVED",
            now,
            "EXIT_PENDING",
            "EXCESS_FILL" if observation.filled > maximum else "STOP_NOT_VERIFIED",
            "OPEN",
            intent,
            (intent.client_id, close_id),
            evidence={"order_observation": observation, "maximum_quantity": maximum},
        )
        try:
            flat = (
                self.broker.emergency_close(
                    close_id, intent.symbol, intent.risk.side, observation.filled, reduce_only=True
                )
                is True
            )
        except Exception:
            flat = False
        self._record(
            key + ":closed",
            "EMERGENCY_CLOSE_RESULT",
            self.clock(),
            "HALTED" if flat else "HALTED_WITH_EXPOSURE",
            "CONFIRMED_FLAT" if flat else "CLOSE_STATE_UNKNOWN",
            "FLAT" if flat else "UNKNOWN",
            intent,
            (close_id,),
        )
        return self.history.snapshot()[0]
