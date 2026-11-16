"""OKX demo transport through ccxt, with journal-bound, fail-closed submission.

No strategy is admitted here. The default has no risk snapshot provider and
cannot submit entries. Account configuration and order acknowledgements are
never treated as proof that an attached stop is active.
"""

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path

import ccxt

from exchange.okx import has_keys, live_trading, load_env, make_client
from execution.controller import (
    AccountObservation,
    EntryIntent,
    OrderObservation,
    PositionObservation,
)
from execution.history import AuditEvent, DemoHistory
from execution.transport_diagnostics import failure_category
from risk.pretrade import PretradeRequest, assess_pretrade
from risk.simulation_circuit import SimulationCircuitPolicy
from validation_core.contracts import digest

ZERO = Decimal(0)
ALGO_TYPES = ("conditional", "oco", "trigger", "move_order_stop")


class DemoTransportError(RuntimeError):
    """Contains a stable reason only, never an exchange exception or credentials."""


def _decimal(value, *, positive=False) -> Decimal:
    if isinstance(value, bool) or value is None or value == "":
        raise DemoTransportError("MISSING_EXCHANGE_NUMBER")
    try:
        number = Decimal(str(value))
    except Exception:
        raise DemoTransportError("INVALID_EXCHANGE_NUMBER") from None
    if not number.is_finite() or number < 0 or (positive and number == 0):
        raise DemoTransportError("INVALID_EXCHANGE_NUMBER")
    return number


def account_history_path(uid: str) -> Path:
    """One user-local store for an exchange account, shared by all worktrees."""
    if not isinstance(uid, str) or not re.fullmatch(r"[0-9]+", uid):
        raise DemoTransportError("ACCOUNT_ID_UNKNOWN")
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise DemoTransportError("LOCAL_STATE_DIRECTORY_UNKNOWN")
    identity = sha256(("okx-demo:" + uid).encode()).hexdigest()
    return Path(base) / "CryptoQuantSystem" / "okx-demo" / identity / "history.sqlite3"


def client_from_local_env(path: Path):
    """Demo-only factory. Unlike diagnostics this never probes a live account."""
    env = load_env(path)
    # A live request in either source is a configuration error, not an override.
    if live_trading(env) or env.get("LIVE_TRADING", "").strip().lower() == "true":
        raise DemoTransportError("LIVE_TRADING_FORBIDDEN")
    if not has_keys(env):
        raise DemoTransportError("DEMO_CREDENTIALS_MISSING")
    try:
        client = make_client(env, demo=True)
        client.options["maxRetriesOnFailure"] = 0
        client.verbose = False
        return client
    except Exception:
        raise DemoTransportError("DEMO_CLIENT_INITIALIZATION_FAILED") from None


class OkxDemoBroker:
    execution_venue = "OKX_DEMO"
    """Transport for DemoController; construction performs read-only identity checks.

    An independent snapshot provider must recompute all PretradeRequest inputs
    from trusted evidence. Until it is wired, entries always fail closed. The
    account must be net mode with read+trade and no withdrawal permission; this
    adapter never changes position mode, transfers funds or enables live trading.
    """

    def __init__(
        self,
        client,
        *,
        risk_snapshot: Callable[[EntryIntent], PretradeRequest] | None = None,
        clock: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
        sleeper: Callable[[float], None] = time.sleep,
        entry_quote_check: Callable[[EntryIntent], dict] | None = None,
        simulation_policy: SimulationCircuitPolicy | None = None,
        read_client_factory=None,
    ):
        self.client, self.clock, self.sleeper = client, clock, sleeper
        self._read_client_factory = read_client_factory
        self._last_read_failure = None
        self._last_read_reconnect_ms = None
        self.risk_snapshot = risk_snapshot
        self.entry_quote_check = entry_quote_check
        self.simulation_policy = simulation_policy or SimulationCircuitPolicy("OKX_DEMO")
        if self.simulation_policy.venue != "OKX_DEMO":
            raise ValueError("OKX broker requires demo circuit policy")
        self._uid = None
        self._check_transport()
        config = self._configuration()
        self._uid = config["uid"]
        self.history = DemoHistory(account_history_path(self._uid))

    @property
    def demo_verified(self) -> bool:
        try:
            self._check_transport()
            return self._uid is not None
        except DemoTransportError:
            return False

    def _check_transport(self):
        c = self.client
        if (
            c.id != "okx"
            or c.options.get("sandboxMode") is not True
            or (c.headers or {}).get("x-simulated-trading") != "1"
            or c.enableRateLimit is not True
            or c.options.get("maxRetriesOnFailure", 0) != 0
            or c.verbose is not False
            or type(c.timeout) is not int
            or not 0 < c.timeout <= 30_000
        ):
            raise DemoTransportError("DEMO_TRANSPORT_NOT_VERIFIED")

    def _read(self, method, *args):
        self._last_read_failure = None
        for attempt in range(3):
            self._check_transport()
            try:
                return self._call(method, *args)
            except (ccxt.NetworkError, ccxt.RateLimitExceeded) as error:
                self._last_read_failure = failure_category(error)
                if attempt == 2:
                    break
                self.sleeper(0.25 * (attempt + 1))
            except Exception as error:
                self._last_read_failure = failure_category(error)
                break
        raise DemoTransportError("EXCHANGE_READ_UNKNOWN") from None

    def _record_failure(self, client_id, phase, category):
        """Record the first distinct failure; a diagnostic can never authorize a retry."""
        try:
            key = "transport-failure:" + client_id + ":" + phase + ":" + category
            if self.history.find_event(key):
                return
            event = self._tracked(client_id)
            state = self.history.snapshot()[0]
            self.history.append(
                AuditEvent(
                    key,
                    state,
                    "TRANSPORT_FAILURE_OBSERVED",
                    self.clock(),
                    state,
                    category,
                    "UNKNOWN",
                    (client_id,),
                    event["symbol"],
                    evidence_json=json.dumps(
                        {
                            "phase": phase,
                            "failure_category": category,
                            "order_rejected": False,
                            "automatic_write_retry": False,
                        }
                    ),
                )
            )
        except Exception:
            pass  # Logging failure must not change the execution decision.

    def _renew_read_client(self):
        factory = getattr(self, "_read_client_factory", None)
        now = self.clock()
        prior_at = getattr(self, "_last_read_reconnect_ms", None)
        if factory is None or prior_at is not None and now - prior_at < 30_000:
            return False
        self._last_read_reconnect_ms = now
        prior = self.client
        try:
            self.client = factory()
            self._check_transport()
            # _configuration requires the exact original UID, mode and permissions.
            self._configuration()
            return True
        except Exception:
            self.client = prior
            return False

    def _record_entry_ack(self, intent, response):
        """Keep a bound locator only; an acknowledgement proves neither fill nor stop."""
        if not isinstance(response, dict):
            return
        order_id = response.get("id")
        if (
            not isinstance(order_id, str)
            or re.fullmatch(r"[0-9]{1,32}", order_id) is None
            or response.get("clientOrderId") != intent.client_id
            or response.get("symbol") != intent.symbol
        ):
            return
        try:
            state = self.history.snapshot()[0]
            self.history.append(
                AuditEvent(
                    "entry-ack:" + intent.client_id,
                    state,
                    "ENTRY_ACK_LOCATOR_RECORDED",
                    self.clock(),
                    state,
                    "ACK_REQUIRES_INDEPENDENT_ORDER_AND_STOP_READS",
                    "UNKNOWN",
                    (intent.client_id,),
                    intent.symbol,
                    evidence_json=json.dumps(
                        {
                            "exchange_order_id": order_id,
                            "locator_only": True,
                            "fill_confirmed": False,
                            "protection_confirmed": False,
                        }
                    ),
                )
            )
        except Exception:
            # The create already happened. Failure to save a locator cannot retry it.
            self._record_failure(intent.client_id, "ACK_PERSISTENCE", "LOCAL_PROTOCOL_FAILURE")

    def _entry_order_locator(self, client_id, event):
        if event["event"] != "ENTRY_INTENT_RESERVED":
            return None
        ack = self.history.find_event("entry-ack:" + client_id)
        if (
            not ack
            or ack["event"] != "ENTRY_ACK_LOCATOR_RECORDED"
            or ack["symbol"] != event["symbol"]
            or ack["order_ids"] != [client_id]
        ):
            return None
        evidence = json.loads(ack["evidence_json"])
        order_id = evidence.get("exchange_order_id")
        if (
            evidence.get("locator_only") is True
            and isinstance(order_id, str)
            and re.fullmatch(r"[0-9]{1,32}", order_id) is not None
        ):
            return order_id
        return None

    @staticmethod
    def _call(method, *args):
        # ccxt 4.5.91 decimal_to_precision changes the calling thread's rounding
        # context. Keep exchange formatting from changing later risk arithmetic.
        with localcontext():
            return method(*args)

    @staticmethod
    def _rows(response) -> list[dict]:
        if (
            not isinstance(response, dict)
            or response.get("code") != "0"
            or not isinstance(response.get("data"), list)
            or any(not isinstance(row, dict) for row in response["data"])
        ):
            raise DemoTransportError("EXCHANGE_RESPONSE_UNKNOWN")
        return response["data"]

    def _configuration(self):
        rows = self._rows(self._read(self.client.privateGetAccountConfig))
        if len(rows) != 1:
            raise DemoTransportError("ACCOUNT_CONFIGURATION_UNKNOWN")
        config = rows[0]
        permissions = set(str(config.get("perm", "")).split(","))
        if permissions != {"read_only", "trade"}:
            raise DemoTransportError("API_PERMISSIONS_UNSAFE_OR_UNKNOWN")
        # Restrict to single-currency futures mode; other equity/margin semantics
        # need a separately verified implementation, not an inferred conversion.
        if config.get("posMode") != "net_mode" or config.get("acctLv") != "2":
            raise DemoTransportError("ACCOUNT_MODE_NOT_SUPPORTED")
        uid = config.get("uid")
        if not isinstance(uid, str) or not re.fullmatch(r"[0-9]+", uid):
            raise DemoTransportError("ACCOUNT_ID_UNKNOWN")
        if self._uid is not None and self._uid != uid:
            raise DemoTransportError("ACCOUNT_ID_CHANGED")
        return config

    def reconcile_account(self) -> AccountObservation:
        started = self.clock()
        try:
            self._configuration()
            positions = self._rows(self._read(self.client.privateGetAccountPositions, {}))
            # Signed net positions must not be interpreted as a zero default.
            open_position = False
            for row in positions:
                value = row.get("pos")
                if value is None or value == "" or isinstance(value, bool):
                    raise DemoTransportError("POSITION_SIZE_UNKNOWN")
                number = Decimal(str(value))
                if not number.is_finite():
                    raise DemoTransportError("POSITION_SIZE_UNKNOWN")
                open_position |= number != 0
            orders = self._rows(
                self._read(self.client.privateGetTradeOrdersPending, {"limit": "100"})
            )
            any_orders = bool(orders)
            for kind in ALGO_TYPES:
                pending = self._rows(
                    self._read(
                        self.client.privateGetTradeOrdersAlgoPending,
                        {"ordType": kind, "limit": "100"},
                    )
                )
                any_orders |= bool(pending)
            self._check_transport()
            if not 0 <= self.clock() - started <= 10_000:
                raise DemoTransportError("ACCOUNT_SNAPSHOT_STALE")
            # Oldest observation, not the time at which the last request finished.
            return AccountObservation(started, True, open_position, any_orders)
        except Exception:
            return AccountObservation(started, False, None, None)

    @staticmethod
    def stop_client_id(client_id: str) -> str:
        return "s" + sha256(client_id.encode()).hexdigest()[:31]

    def _tracked(self, client_id):
        for event in reversed(self.history.events()):
            if event["event"] not in {"ENTRY_INTENT_RESERVED", "EMERGENCY_CLOSE_RESERVED"}:
                continue
            # An exit reservation also references its entry; it must not shadow
            # that entry's identity or discard its intent/protection evidence.
            if not event["order_ids"] or client_id != event["order_ids"][-1]:
                continue
            return event
        raise DemoTransportError("ORDER_NOT_IN_ACCOUNT_JOURNAL")

    def quarantined_symbols(self) -> set[str]:
        return {
            e["symbol"]
            for e in self.history.events()
            if e["event"] == "UNRESOLVED_REDUCE_ONLY_EXIT_QUARANTINED"
        }

    def exit_is_quarantined(self, client_id: str) -> bool:
        """Unknown exit stays unknown, with its entire instrument excluded."""
        return any(
            e["event"] == "UNRESOLVED_REDUCE_ONLY_EXIT_QUARANTINED"
            and e["order_ids"][-1:] == [client_id]
            for e in self.history.events()
        )

    def confirmed_stop_settlement(self, client_id: str) -> dict | None:
        from execution.stop_reconciliation import verified_stop_settlement

        try:
            self._configuration()
            event = self.history.find_event("intent:" + client_id)
            if not event or event["event"] != "ENTRY_INTENT_RESERVED":
                return None
            intent = json.loads(event["evidence_json"])["intent"]
            proofs = [
                e
                for e in self.history.events()
                if e["event"] == "EXCHANGE_STOP_CONFIRMED" and e["order_ids"][:1] == [client_id]
            ]
            if len(proofs) != 1:
                return None
            confirmed = json.loads(proofs[0]["evidence_json"])["order_observation"]
            stop_id = confirmed["stop_order_id"]
            instrument = intent["symbol"].replace("/USDT:USDT", "-USDT-SWAP")
            entry = self._rows(
                self._read(
                    self.client.privateGetTradeOrder, {"instId": instrument, "clOrdId": client_id}
                )
            )
            stop = self._rows(self._read(self.client.privateGetTradeOrderAlgo, {"algoId": stop_id}))
            if len(entry) != 1 or len(stop) != 1 or stop[0].get("state") != "effective":
                return None
            if _decimal(confirmed["filled"], positive=True) != _decimal(
                entry[0].get("accFillSz"), positive=True
            ):
                return None
            closing = self._rows(
                self._read(
                    self.client.privateGetTradeOrder,
                    {"instId": instrument, "ordId": stop[0]["ordId"]},
                )
            )
            if len(closing) != 1:
                return None
            rows = self._rows(
                self._read(
                    self.client.privateGetAccountPositionsHistory,
                    {"instType": "SWAP", "instId": instrument, "limit": "100"},
                )
            )
            fills = None
            if entry[0].get("fillTime") not in (None, ""):
                fills = self._rows(
                    self._read(
                        self.client.privateGetTradeFillsHistory,
                        {
                            "instType": "SWAP",
                            "instId": instrument,
                            "begin": str(event["known_at_ms"]),
                            "end": str(self.clock()),
                            "limit": "100",
                        },
                    )
                )
            proof = verified_stop_settlement(
                intent,
                event["known_at_ms"],
                stop_id,
                entry[0],
                stop[0],
                closing[0],
                rows,
                self.clock(),
                fills=fills,
            )
            if proof is None or stop[0].get("algoClOrdId") != self.stop_client_id(client_id):
                return None
            position = self.observe_position(intent["symbol"])
            if not position.complete or position.quantity != 0:
                return None
            return proof
        except Exception:
            return None

    def _reserve_write(self, client_id, operation, symbol):
        """Durable once-only transport attempt, including crashes before send."""
        event_id = "transport:" + operation + ":" + client_id
        if self.history.find_event(event_id) is not None:
            raise DemoTransportError("TRANSPORT_WRITE_ALREADY_ATTEMPTED")
        state, _ = self.history.snapshot()
        self.history.append(
            AuditEvent(
                event_id,
                state,
                "TRANSPORT_WRITE_RESERVED",
                self.clock(),
                state,
                operation,
                "UNKNOWN",
                (client_id,),
                symbol,
            ),
            require_new=True,
        )

    def _market(self, symbol):
        markets = self._read(self.client.load_markets)
        market = markets.get(symbol) if isinstance(markets, dict) else None
        if not market or any(
            market.get(name) is not True for name in ("active", "swap", "linear", "contract")
        ):
            raise DemoTransportError("INSTRUMENT_NOT_ELIGIBLE")
        if market.get("settle") != "USDT" or market.get("quote") != "USDT":
            raise DemoTransportError("INSTRUMENT_NOT_ELIGIBLE")
        if market.get("symbol") != symbol or not market.get("id"):
            raise DemoTransportError("INSTRUMENT_ID_UNKNOWN")
        return market

    def _exact_amount(self, symbol, value):
        if _decimal(self._call(self.client.amount_to_precision, symbol, str(value))) != value:
            raise DemoTransportError("QUANTITY_PRECISION_MISMATCH")

    def submit_protected_entry(self, intent: EntryIntent, quantity: Decimal) -> OrderObservation:
        if intent.symbol in self.quarantined_symbols():
            raise DemoTransportError("UNRESOLVED_EXIT_SYMBOL_QUARANTINED")
        if intent.risk.execution_venue != "OKX_DEMO":
            raise DemoTransportError("PAPER_REQUEST_CANNOT_REACH_OKX")
        self._check_transport()
        event = self._tracked(intent.client_id)
        if (
            event["event"] != "ENTRY_INTENT_RESERVED"
            or event["event_id"] != "intent:" + intent.client_id
            or event["reason"] != "INTENT_SHA256=" + digest(intent)
            or self.history.snapshot()[0] != "ENTRY_PENDING"
        ):
            raise DemoTransportError("ENTRY_RESERVATION_MISMATCH")
        evidence = json.loads(event["evidence_json"])
        if _decimal(evidence["risk_decision"]["quantity"], positive=True) != quantity:
            raise DemoTransportError("RESERVED_QUANTITY_MISMATCH")
        if self.risk_snapshot is None:
            raise DemoTransportError("VERIFIED_RISK_PROVIDER_MISSING")
        actual = self.risk_snapshot(intent)
        if not isinstance(actual, PretradeRequest) or actual != intent.risk:
            raise DemoTransportError("RISK_SNAPSHOT_CHANGED")
        decision = assess_pretrade(actual, simulation_policy=self.simulation_policy)
        if not decision.allowed or decision.quantity != quantity:
            raise DemoTransportError("PRETRADE_NOT_AUTHORIZED")
        self._configuration()
        account = self.reconcile_account()
        if (
            not account.complete
            or account.positions_open is not False
            or account.orders_open is not False
        ):
            raise DemoTransportError("ACCOUNT_NOT_CONFIRMED_FLAT")
        market = self._market(intent.symbol)
        if _decimal(market.get("contractSize"), positive=True) != actual.contract_size:
            raise DemoTransportError("CONTRACT_SIZE_CHANGED")
        self._exact_amount(intent.symbol, quantity)
        for value in (actual.entry_limit, actual.stop_price):
            if (
                _decimal(self._call(self.client.price_to_precision, intent.symbol, str(value)))
                != value
            ):
                raise DemoTransportError("PRICE_PRECISION_MISMATCH")
        # Set leverage only after confirmed flat; do not automatically retry a write.
        self._check_transport()
        self._reserve_write(intent.client_id, "SET_LEVERAGE", intent.symbol)
        try:
            result = self._call(
                self.client.set_leverage,
                actual.leverage,
                intent.symbol,
                {"marginMode": "isolated", "posSide": "net"},
            )
            if not self._leverage_matches(result, market["id"], actual.leverage):
                raise DemoTransportError("LEVERAGE_NOT_CONFIRMED")
        except Exception:
            # A write acknowledgement is not the state. Never resend the write;
            # a fresh, exact readback can independently confirm the target state.
            try:
                result = self._read(
                    self.client.privateGetAccountLeverageInfo,
                    {"instId": market["id"], "mgnMode": "isolated"},
                )
                if not self._leverage_matches(result, market["id"], actual.leverage):
                    raise DemoTransportError("LEVERAGE_NOT_CONFIRMED")
            except Exception:
                raise DemoTransportError("LEVERAGE_WRITE_UNKNOWN") from None
        quote_known_at = intent.quote_observed_at_ms
        if self.entry_quote_check is not None:
            quote = self.entry_quote_check(intent)
            quote_known_at = quote.get("known_at_ms")
            if type(quote_known_at) is not int:
                raise DemoTransportError("FRESH_QUOTE_UNKNOWN")
            price = _decimal(
                quote.get("ask") if actual.side == "LONG" else quote.get("bid"), positive=True
            )
            mark = _decimal(quote.get("mark"), positive=True)
            direction = Decimal(1) if actual.side == "LONG" else Decimal(-1)
            outside_limit = direction * (price - actual.entry_limit) > 0
            stop_crossed = (
                min(price, mark) <= actual.stop_price
                if actual.side == "LONG"
                else max(price, mark) >= actual.stop_price
            )
            if outside_limit or stop_crossed:
                raise DemoTransportError("FRESH_QUOTE_OUTSIDE_LIMIT_OR_STOP")
            state, _ = self.history.snapshot()
            self.history.append(
                AuditEvent(
                    "quote:" + intent.client_id,
                    state,
                    "FRESH_ENTRY_QUOTE_VERIFIED",
                    self.clock(),
                    state,
                    "FROZEN_PRICE_AND_STOP_LIMITS_RECHECKED",
                    "FLAT",
                    (intent.client_id,),
                    intent.symbol,
                    intent.strategy_version,
                    json.dumps(
                        {k: str(v) if isinstance(v, Decimal) else v for k, v in quote.items()}
                    ),
                ),
                require_new=True,
            )
        now = self.clock()
        if (
            now >= intent.expires_at_ms
            or not 0 <= now - intent.account_observed_at_ms <= 10_000
            or not 0 <= now - quote_known_at <= 2_000
        ):
            raise DemoTransportError("INTENT_STALE_AFTER_PREFLIGHT")
        params = {
            "marginMode": "isolated",
            "posSide": "net",
            "timeInForce": "FOK",
            "clientOrderId": intent.client_id,
            "reduceOnly": False,
            "attachAlgoOrds": [
                {
                    "attachAlgoClOrdId": self.stop_client_id(intent.client_id),
                    "slTriggerPx": str(actual.stop_price),
                    "slTriggerPxType": "mark",
                    "slOrdPx": "-1",
                }
            ],
        }
        self._check_transport()
        state = self.history.snapshot()[0]
        self.history.append(
            AuditEvent(
                "entry-deadline:" + intent.client_id,
                state,
                "ENTRY_REQUEST_DEADLINE_RESERVED",
                self.clock(),
                state,
                "EXCHANGE_REQUEST_DEADLINE_NOT_ORDER_TERMINAL_PROOF",
                "UNKNOWN",
                (intent.client_id,),
                intent.symbol,
                evidence_json=json.dumps({"expTime": str(intent.expires_at_ms)}),
            ),
            require_new=True,
        )
        self._reserve_write(intent.client_id, "CREATE_ENTRY", intent.symbol)
        original_headers = self.client.headers
        try:
            # OKX REST expects a header, not a create-order JSON parameter.
            # The controller's execution lock covers this synchronous call.
            self.client.headers = {**original_headers, "expTime": str(intent.expires_at_ms)}
            # Never retry a create, even when no acknowledgement reaches us.
            acknowledgement = self._call(
                self.client.create_order,
                intent.symbol,
                "limit",
                "buy" if actual.side == "LONG" else "sell",
                str(quantity),
                str(actual.entry_limit),
                params,
            )
        except Exception as error:
            self._record_failure(intent.client_id, "ENTRY_SUBMISSION", failure_category(error))
            raise DemoTransportError("ORDER_SUBMISSION_UNKNOWN_QUERY_CLIENT_ID") from None
        finally:
            self.client.headers = original_headers
        self._record_entry_ack(intent, acknowledgement)
        return self.reconcile_order(intent.client_id)

    def _leverage_matches(self, response, instrument, leverage):
        rows = self._rows(response)
        return (
            len(rows) == 1
            and rows[0].get("instId") == instrument
            and rows[0].get("mgnMode") == "isolated"
            and rows[0].get("posSide") == "net"
            and _decimal(rows[0].get("lever")) == leverage
        )

    def reconcile_order(self, client_id: str) -> OrderObservation:
        observation = self._reconcile_order_once(client_id)
        if observation.failure_code and self._last_read_failure and self._renew_read_client():
            # Only repeat the original GETs; no CREATE/CANCEL/LEVERAGE call is retried.
            return self._reconcile_order_once(client_id)
        return observation

    def _reconcile_order_once(self, client_id: str) -> OrderObservation:
        phase = "JOURNAL_IDENTITY"
        try:
            event = self._tracked(client_id)
            if (
                event["event"] == "ENTRY_INTENT_RESERVED"
                and self.history.find_event("transport:SET_LEVERAGE:" + client_id) is not None
                and self.history.find_event("transport:CREATE_ENTRY:" + client_id) is None
            ):
                # Modern broker writes CREATE_ENTRY durably before any send.
                # Controller reconciliation holds the same execution lock as
                # submission. A leverage-only attempt cannot be a missing order.
                # Legacy intents without this phase journal remain unknown.
                return OrderObservation(True, "NOT_SUBMITTED", ZERO, ZERO)
            phase = "ACCOUNT_CONFIGURATION"
            self._configuration()
            phase = "INSTRUMENT_READ"
            market = self._market(event["symbol"])
            phase = "ORDER_READ"
            order_id = self._entry_order_locator(client_id, event)
            locator = {"ordId": order_id} if order_id else {"clOrdId": client_id}
            rows = self._rows(
                self._read(
                    self.client.privateGetTradeOrder,
                    {"instId": market["id"], **locator},
                )
            )
            if len(rows) != 1:
                raise DemoTransportError("ORDER_NOT_FOUND_IS_NOT_A_REJECTION")
            order = rows[0]
            if (
                order.get("clOrdId") != client_id
                or order.get("instId") != market["id"]
                or order_id is not None
                and order.get("ordId") != order_id
            ):
                raise DemoTransportError("ORDER_IDENTITY_MISMATCH")
            size = _decimal(order.get("sz"), positive=True)
            filled = _decimal(order.get("accFillSz"))
            if filled > size:
                raise DemoTransportError("ORDER_FILL_INVALID")
            states = {
                "filled": "FILLED",
                "canceled": "CANCELLED",
                "mmp_canceled": "CANCELLED",
                "live": "OPEN",
                "partially_filled": "PARTIAL",
            }
            status = states.get(order.get("state"))
            if status is None or (status == "FILLED" and filled != size):
                raise DemoTransportError("ORDER_STATUS_UNKNOWN")
            remaining = ZERO if status in {"FILLED", "CANCELLED"} else size - filled
            average = (
                _decimal(order["avgPx"], positive=True)
                if filled > 0 and order.get("avgPx") not in (None, "")
                else None
            )
            observation = OrderObservation(True, status, filled, remaining, average_price=average)
            if event["event"] != "ENTRY_INTENT_RESERVED" or filled == 0:
                return observation
            try:
                pending = self._rows(
                    self._read(
                        self.client.privateGetTradeOrdersAlgoPending,
                        {"instId": market["id"], "ordType": "conditional", "limit": "100"},
                    )
                )
            except Exception as error:
                # The fill is known even when the protection read fails. Keep
                # that fact so the controller attempts a reduce-only exit.
                category = self._last_read_failure or failure_category(error)
                self._record_failure(client_id, "PROTECTION_READ", category)
                return replace(observation, failure_code=category)
            stops = [s for s in pending if s.get("algoClOrdId") == self.stop_client_id(client_id)]
            if len(stops) != 1:
                return observation
            stop = stops[0]
            intent_data = json.loads(event["evidence_json"])["intent"]
            expected_side = "sell" if intent_data["risk"]["side"] == "LONG" else "buy"
            if (
                stop.get("instId") != market["id"]
                or stop.get("side") != expected_side
                or stop.get("state") != "live"
                or stop.get("tdMode") != "isolated"
                or stop.get("posSide") != "net"
                or stop.get("slOrdPx") != "-1"
                or stop.get("reduceOnly") not in (True, "true")
                or stop.get("slTriggerPxType") != "mark"
                or not stop.get("algoId")
            ):
                return observation
            return replace(
                observation,
                protected_quantity=_decimal(stop.get("sz"), positive=True),
                stop_order_id=str(stop["algoId"]),
                stop_price=_decimal(stop.get("slTriggerPx")),
                stop_reduce_only=True,
                stop_reference="MARK",
            )
        except Exception as error:
            category = self._last_read_failure or failure_category(error)
            self._record_failure(client_id, phase, category)
            return OrderObservation(False, "UNKNOWN", ZERO, ZERO, failure_code=category)

    def cancel_and_reconcile(self, client_id: str) -> OrderObservation:
        event = self._tracked(client_id)
        self._configuration()
        market = self._market(event["symbol"])
        self._check_transport()
        self._reserve_write(client_id, "CANCEL_ENTRY", event["symbol"])
        try:
            self._call(
                self.client.privatePostTradeCancelOrder,
                {"instId": market["id"], "clOrdId": client_id},
            )
        except Exception:
            pass  # A cancellation acknowledgement is not final order proof.
        return self.reconcile_order(client_id)

    def observe_position(self, symbol: str) -> PositionObservation:
        started = self.clock()
        try:
            self._configuration()
            market = self._market(symbol)
            rows = self._rows(
                self._read(
                    self.client.privateGetAccountPositions,
                    {"instId": market["id"]},
                )
            )
            if len(rows) > 1:
                raise DemoTransportError("POSITION_MODE_UNKNOWN")
            if not rows:
                return PositionObservation(started, True, ZERO, None)
            row = rows[0]
            if (
                row.get("instId") != market["id"]
                or row.get("posSide") != "net"
                or row.get("mgnMode") != "isolated"
                or row.get("pos") in (None, "")
                or isinstance(row["pos"], bool)
            ):
                raise DemoTransportError("POSITION_IDENTITY_UNKNOWN")
            signed = Decimal(str(row["pos"]))
            if not signed.is_finite() or not 0 <= self.clock() - started <= 10_000:
                raise DemoTransportError("POSITION_UNKNOWN_OR_STALE")
            return PositionObservation(
                started,
                True,
                abs(signed),
                "LONG" if signed > 0 else "SHORT" if signed < 0 else None,
            )
        except Exception:
            return PositionObservation(started, False, None, None)

    def cleanup_flat_stop(self, client_id: str) -> bool:
        """Cancel only this journal's stop after its symbol is verified flat."""
        event = self._tracked(client_id)
        position = self.observe_position(event["symbol"])
        if not position.complete or position.quantity != 0:
            return False
        order = self.reconcile_order(client_id)
        if (
            not order.known
            or order.status not in {"FILLED", "CANCELLED", "REJECTED"}
            or order.remaining != 0
        ):
            return False
        market = self._market(event["symbol"])
        pending = self._rows(
            self._read(
                self.client.privateGetTradeOrdersAlgoPending,
                {"instId": market["id"], "ordType": "conditional", "limit": "100"},
            )
        )
        own = [s for s in pending if s.get("algoClOrdId") == self.stop_client_id(client_id)]
        if not own:
            return True
        if (
            len(own) != 1
            or own[0].get("reduceOnly") not in (True, "true")
            or not own[0].get("algoId")
        ):
            return False
        if self.history.find_event("transport:CANCEL_FLAT_STOP:" + client_id):
            return False
        self._reserve_write(client_id, "CANCEL_FLAT_STOP", event["symbol"])
        try:
            self._call(
                self.client.privatePostTradeCancelAlgos,
                [{"algoId": str(own[0]["algoId"]), "instId": market["id"]}],
            )
        except Exception as error:
            self._record_failure(client_id, "FLAT_STOP_CANCEL", failure_category(error))
            return False
        remaining = self._rows(
            self._read(
                self.client.privateGetTradeOrdersAlgoPending,
                {"instId": market["id"], "ordType": "conditional", "limit": "100"},
            )
        )
        return not any(s.get("algoClOrdId") == self.stop_client_id(client_id) for s in remaining)

    def emergency_close(self, client_id, symbol, side, quantity, *, reduce_only):
        event = self._tracked(client_id)
        if (
            event["event"] != "EMERGENCY_CLOSE_RESERVED"
            or event["symbol"] != symbol
            or self.history.snapshot()[0] != "EXIT_PENDING"
            or reduce_only is not True
            or side not in {"LONG", "SHORT"}
        ):
            raise DemoTransportError("EMERGENCY_CLOSE_NOT_RESERVED")
        self._configuration()
        self._market(symbol)
        self._exact_amount(symbol, _decimal(quantity, positive=True))
        self._check_transport()
        evidence = json.loads(event["evidence_json"])
        if _decimal(evidence["order_observation"]["filled"], positive=True) != quantity:
            raise DemoTransportError("EMERGENCY_CLOSE_QUANTITY_MISMATCH")
        entry = self.history.find_event("intent:" + event["order_ids"][0])
        if not entry or json.loads(entry["evidence_json"])["intent"]["risk"]["side"] != side:
            raise DemoTransportError("EMERGENCY_CLOSE_SIDE_MISMATCH")
        self._reserve_write(client_id, "CREATE_EMERGENCY_EXIT", symbol)
        try:
            self._call(
                self.client.create_order,
                symbol,
                "market",
                "sell" if side == "LONG" else "buy",
                str(quantity),
                None,
                {
                    "marginMode": "isolated",
                    "posSide": "net",
                    "reduceOnly": True,
                    "clientOrderId": client_id,
                },
            )
        except Exception as error:
            self._record_failure(client_id, "EXIT_SUBMISSION", failure_category(error))
            return False
        order = self.reconcile_order(client_id)
        if not order.known or order.status != "FILLED" or order.remaining != 0:
            return False
        account = self.reconcile_account()
        # Leftover stops also keep the controller halted until reconciled.
        return account.complete and account.positions_open is False and account.orders_open is False
