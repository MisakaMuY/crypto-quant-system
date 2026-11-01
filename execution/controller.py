"""Demo-only control protocol. No real broker adapter or UI activation yet."""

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
from risk.pretrade import PretradeRequest, assess_pretrade
from validation_core.contracts import canonical, digest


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


class DemoBroker(Protocol):
    demo_verified: bool

    def reconcile_account(self) -> AccountObservation: ...
    def submit_protected_entry(
        self, intent: EntryIntent, quantity: Decimal
    ) -> OrderObservation: ...
    def cancel_and_reconcile(self, client_id: str) -> OrderObservation: ...
    def reconcile_order(self, client_id: str) -> OrderObservation: ...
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
    ):
        if broker.demo_verified is not True:
            raise ValueError("Only a verified demo broker is allowed")
        self.history, self.broker, self.admission = history, broker, admission
        self.clock = clock

    @contextmanager
    def _exclusive(self):
        path = self.history.path.with_suffix(".lock")
        with path.open("a+b") as stream:
            stream.seek(0, 2)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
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
                intent.symbol if intent else None,
                intent.strategy_version if intent else None,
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
        token = uuid4().hex
        self._record(
            token, "RECONCILE_REQUESTED", now_ms, "RECONCILE", "READ_ACCOUNT_FIRST", "UNKNOWN"
        )
        try:
            # Resolve tracked submissions before trusting a flat account: a
            # timed-out request might otherwise still arrive after the read.
            if prior_state not in {"DISABLED", "READY", "HALTED"}:
                events = self.history.events()
                indices = [i for i, e in enumerate(events) if e["event"] == "ENTRY_INTENT_RESERVED"]
                if indices:
                    tracked = [
                        oid
                        for e in events[indices[-1] :]
                        if e["event"] in {"ENTRY_INTENT_RESERVED", "EMERGENCY_CLOSE_RESERVED"}
                        for oid in e["order_ids"]
                    ]
                    for client_id in dict.fromkeys(tracked):
                        order = self.broker.reconcile_order(client_id)
                        if (
                            order.known is not True
                            or order.status not in {"FILLED", "CANCELLED", "REJECTED"}
                            or order.remaining != 0
                        ):
                            raise ValueError("Tracked order is not terminal")
            observation = self.broker.reconcile_account()
            now_ms = self.clock()
            valid = observation.complete is True and 0 <= now_ms - observation.known_at_ms <= 10_000
            valid = valid and type(observation.known_at_ms) is int
        except Exception:
            now_ms = self.clock()
            valid = False
            observation = None
        flat = valid and observation.positions_open is False and observation.orders_open is False
        self._record(
            token + ":result",
            "RECONCILE_RESULT",
            now_ms,
            "READY" if flat else "HALTED_WITH_EXPOSURE",
            "CONFIRMED_FLAT" if flat else "ACCOUNT_UNKNOWN_OR_EXPOSED",
            "FLAT" if flat else "UNKNOWN",
            evidence={"account_observation": observation},
        )
        return self.history.snapshot()[0]

    def submit(self, intent: EntryIntent, now_ms: int) -> str:
        with self._exclusive():
            return self._submit(intent, now_ms)

    def _submit(self, intent: EntryIntent, now_ms: int) -> str:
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
        risk = assess_pretrade(replace(intent.risk, strategy_admitted=admitted))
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
                    }
                ),
            )
        )
        try:
            observation = self.broker.submit_protected_entry(intent, risk.quantity)
        except Exception:
            self._record(
                event_id + ":unknown",
                "ORDER_UNKNOWN",
                self.clock(),
                "RECONCILE",
                "QUERY_BEFORE_ANY_RETRY",
                "UNKNOWN",
                intent,
                (intent.client_id,),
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
                "EXCHANGE_STOP_CONFIRMED",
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
