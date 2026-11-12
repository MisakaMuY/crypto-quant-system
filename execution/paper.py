"""Local virtual account driven only by public quotes; no exchange orders/keys.

Fills, fees, funding and stops are model assumptions, recorded as such. The
SQLite virtual account is separate from the OKX demo account and survives UI
closure/restart. No method calls an authenticated exchange endpoint.
"""

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import ccxt

from exchange.okx import proxy_url
from execution.controller import (
    AccountObservation,
    DemoController,
    OrderObservation,
    PositionObservation,
)
from execution.history import AuditEvent
from execution.live_engine import LiveDemoEngine
from execution.market_scan import PublicScanner
from execution.research_report import demo_research_report
from execution.runtime_store import RuntimeStore
from risk.circuit import CircuitLedger
from risk.okx_snapshot import build_okx_risk, number
from validation_core.contracts import canonical, digest

ZERO = Decimal(0)
MODEL = {
    "version": "local-paper-1.0",
    "taker_fee": "0.0005",
    "slippage_bps": "2",
    "funding_model": "PRORATED_CONSERVATIVE_PUBLIC_RATE_CAP_RESERVE",
    "stop_model": "LOCAL_MARK_TRIGGER_NO_EXCHANGE_ORDER",
    "formal_admission": False,
}


def public_client():
    options = {
        "enableRateLimit": True,
        "timeout": 20_000,
        "verbose": False,
        "options": {"maxRetriesOnFailure": 0},
    }
    if proxy := proxy_url({}):
        options["httpsProxy"] = proxy
    client = ccxt.okx(options)
    client.set_sandbox_mode(True)
    return client


class PaperBroker:
    execution_venue = "LOCAL_PAPER"
    demo_verified = True

    def __init__(
        self,
        client,
        store: RuntimeStore,
        *,
        initial_equity=Decimal("1000"),
        risk_snapshot=None,
        clock=None,
    ):
        if any(getattr(client, k, None) for k in ("apiKey", "secret", "password")):
            raise ValueError("Local paper broker must not receive API credentials")
        self.client, self.store, self.history = client, store, store.history
        self.clock = clock or (lambda: time.time_ns() // 1_000_000)
        self.risk_snapshot = risk_snapshot
        self.scanner = PublicScanner(client, store, clock=self.clock)
        with closing(sqlite3.connect(store.path, timeout=5)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS paper_account (id INTEGER PRIMARY KEY CHECK(id=1), "
                "payload TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS paper_orders (id TEXT PRIMARY KEY, "
                "payload TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS paper_closed (id TEXT PRIMARY KEY, "
                "payload TEXT NOT NULL)"
            )
            db.execute(
                "INSERT OR IGNORE INTO paper_account VALUES (1,?)",
                (
                    canonical(
                        {
                            "initial_equity": str(initial_equity),
                            "cash": str(initial_equity),
                            "created_at_ms": self.clock(),
                            "position": None,
                            "model": MODEL,
                        }
                    ),
                ),
            )

    def account(self):
        with closing(sqlite3.connect(self.store.path, timeout=5)) as db:
            return json.loads(
                db.execute("SELECT payload FROM paper_account WHERE id=1").fetchone()[0]
            )

    def _rows(self, result):
        if (
            not isinstance(result, dict)
            or result.get("code") != "0"
            or not isinstance(result.get("data"), list)
        ):
            raise ValueError("Public data unknown")
        return result["data"]

    def _read(self, method, *args):
        allowed = (
            "publicGetMarketBooks",
            "publicGetPublicMarkPrice",
            "publicGetPublicInstruments",
            "publicGetPublicPositionTiers",
            "publicGetPublicFundingRate",
        )
        if not any(getattr(self.client, name, None) == method for name in allowed):
            raise ValueError("Local paper account cannot call private APIs")
        return {"code": "0", "data": self.scanner.read(method, *args)}

    def quote(self, symbol):
        identifier = symbol.replace("/USDT:USDT", "-USDT-SWAP")
        books = self.scanner.read(
            self.client.publicGetMarketBooks, {"instId": identifier, "sz": "5"}
        )
        marks = self.scanner.read(
            self.client.publicGetPublicMarkPrice, {"instType": "SWAP", "instId": identifier}
        )
        now = self.clock()
        if (
            len(books) != 1
            or len(marks) != 1
            or any(not 0 <= now - int(row["ts"]) <= 5000 for row in (books[0], marks[0]))
        ):
            raise ValueError("Quote stale")
        mark = number(marks[0]["markPx"], positive=True)
        self.last_quote = {"symbol": symbol, "mark": mark, "at_ms": int(marks[0]["ts"])}
        return books[0], mark

    def reconcile_account(self):
        position = self.account()["position"]
        return AccountObservation(self.clock(), True, position is not None, False)

    def observe_position(self, symbol):
        position = self.account()["position"]
        if position and position["symbol"] != symbol:
            return PositionObservation(self.clock(), False, None, None)
        return PositionObservation(
            self.clock(),
            True,
            Decimal(position["quantity"]) if position else ZERO,
            position["side"] if position else None,
        )

    def reconcile_order(self, client_id):
        with closing(sqlite3.connect(self.store.path, timeout=5)) as db:
            row = db.execute("SELECT payload FROM paper_orders WHERE id=?", (client_id,)).fetchone()
        if not row:
            return OrderObservation(False, "UNKNOWN", ZERO, ZERO)
        order = json.loads(row[0])
        position = self.account()["position"]
        protected = position and position["entry_client_id"] == client_id
        return OrderObservation(
            True,
            order["status"],
            Decimal(order["filled"]),
            ZERO,
            Decimal(position["quantity"]) if protected else ZERO,
            "paper-stop-" + client_id if protected else None,
            Decimal(position["stop"]) if protected else None,
            bool(protected),
            "MARK" if protected else None,
            Decimal(order["average_price"]) if order.get("average_price") else None,
        )

    def submit_protected_entry(self, intent, quantity):
        if (
            intent.risk.execution_venue != "LOCAL_PAPER"
            or self.risk_snapshot is None
            or self.risk_snapshot(intent) != intent.risk
        ):
            raise ValueError("Paper risk permit missing")
        event = self.history.find_event("intent:" + intent.client_id)
        if not event or event["reason"] != "INTENT_SHA256=" + digest(intent):
            raise ValueError("Durable paper intent missing")
        existing = self.reconcile_order(intent.client_id)
        if existing.known:
            return existing
        books, mark = self.quote(intent.symbol)
        direction = Decimal(1) if intent.risk.side == "LONG" else Decimal(-1)
        levels = books["asks" if direction > 0 else "bids"]
        remaining, cost = quantity, ZERO
        for level in levels:
            price, available = number(level[0], positive=True), number(level[1])
            take = min(remaining, available)
            cost += take * price
            remaining -= take
            if remaining <= 0:
                break
        average = cost / quantity * (1 + direction * Decimal(MODEL["slippage_bps"]) / 10_000)
        stop_crossed = (
            min(average, mark) <= intent.risk.stop_price
            if direction > 0
            else max(average, mark) >= intent.risk.stop_price
        )
        no_fill = (
            remaining > 0 or direction * (average - intent.risk.entry_limit) > 0 or stop_crossed
        )
        # A better short fill can increase notional/margin. Recheck the actual
        # modeled fill before committing it instead of over-allocating a sleeve.
        actual_notional = average * quantity * intent.risk.contract_size
        actual_capital = (
            actual_notional / intent.risk.leverage
            + actual_notional * intent.risk.taker_fee
            + quantity * intent.risk.estimated_funding_loss_per_contract
        )
        exit_stop = intent.risk.stop_price * (
            1 - direction * intent.risk.exit_slippage_bps / 10_000
        )
        actual_risk = quantity * (
            intent.risk.contract_size
            * (abs(average - exit_stop) + (average + exit_stop) * intent.risk.taker_fee)
            + intent.risk.estimated_funding_loss_per_contract
        )
        risk_cap = max(ZERO, intent.risk.equity * Decimal(".01") - intent.risk.occupied_stop_risk)
        if intent.risk.entry_risk_cap is not None:
            risk_cap = min(risk_cap, intent.risk.entry_risk_cap)
        no_fill = (
            no_fill
            or actual_capital > intent.risk.available_margin
            or actual_notional > intent.risk.remaining_nominal_budget
            or actual_risk > risk_cap
        )
        with closing(sqlite3.connect(self.store.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            account = json.loads(
                db.execute("SELECT payload FROM paper_account WHERE id=1").fetchone()[0]
            )
            if account["position"] is not None:
                raise ValueError("Paper account already has exposure")
            order = {
                "status": "CANCELLED" if no_fill else "FILLED",
                "filled": "0" if no_fill else str(quantity),
                "average_price": None if no_fill else str(average),
                "venue": "LOCAL_PAPER",
            }
            db.execute(
                "INSERT INTO paper_orders VALUES (?,?)", (intent.client_id, canonical(order))
            )
            if not no_fill:
                fee = average * quantity * intent.risk.contract_size * intent.risk.taker_fee
                account["cash"] = str(Decimal(account["cash"]) - fee)
                account["position"] = {
                    "strategy_id": intent.strategy_id,
                    "strategy_version": intent.strategy_version,
                    "research_track": (self.store.cached("research-track") or {}).get(
                        "id", "LEGACY"
                    ),
                    "plan_hash": intent.plan_hash,
                    "entry_client_id": intent.client_id,
                    "symbol": intent.symbol,
                    "side": intent.risk.side,
                    "quantity": str(quantity),
                    "entry_price": str(average),
                    "stop": str(intent.risk.stop_price),
                    "contract_size": str(intent.risk.contract_size),
                    "entry_fee": str(fee),
                    "fee_rate": str(intent.risk.taker_fee),
                    "opened_at_ms": self.clock(),
                    "last_mark_observed_ms": self.clock(),
                    "funding_reserve_per_contract": str(
                        intent.risk.estimated_funding_loss_per_contract
                    ),
                    "holding_ms": intent.risk.maximum_holding_ms,
                    "leverage": intent.risk.leverage,
                    "liquidation_bound": str(intent.risk.liquidation_bound),
                    "model": MODEL,
                }
                db.execute("UPDATE paper_account SET payload=? WHERE id=1", (canonical(account),))
        return self.reconcile_order(intent.client_id)

    def cancel_and_reconcile(self, client_id):
        return self.reconcile_order(client_id)

    def emergency_close(self, client_id, symbol, side, quantity, *, reduce_only):
        if reduce_only is not True:
            raise ValueError("Paper exits must reduce only")
        self._close(client_id, symbol, side, quantity, "CONTROLLER_EXIT")
        return self.account()["position"] is None

    def _close(self, client_id, symbol, side, quantity, reason):
        books, _mark = self.quote(symbol)
        direction = Decimal(1) if side == "LONG" else Decimal(-1)
        price = number(books["bids" if direction > 0 else "asks"][0][0], positive=True)
        price *= 1 - direction * Decimal(MODEL["slippage_bps"]) / 10_000
        with closing(sqlite3.connect(self.store.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM paper_orders WHERE id=?", (client_id,)).fetchone():
                return
            account = json.loads(
                db.execute("SELECT payload FROM paper_account WHERE id=1").fetchone()[0]
            )
            position = account["position"]
            if not position:
                db.execute(
                    "INSERT INTO paper_orders VALUES (?,?)",
                    (
                        client_id,
                        canonical({"status": "CANCELLED", "filled": "0", "average_price": None}),
                    ),
                )
                return
            if (
                position["symbol"] != symbol
                or position["side"] != side
                or quantity != Decimal(position["quantity"])
            ):
                raise ValueError("Paper exit exposure mismatch")
            contract, entry = Decimal(position["contract_size"]), Decimal(position["entry_price"])
            if reason == "MODEL_DATA_GAP_CONSERVATIVE_EXIT":
                price = (
                    min(price, Decimal(position["stop"]))
                    if direction > 0
                    else max(price, Decimal(position["stop"]))
                )
            gross = direction * (price - entry) * quantity * contract
            # Explicit isolated-margin model, not an exchange liquidation claim.
            if direction * (price - Decimal(position["liquidation_bound"])) <= 0:
                gross = max(gross, -(entry * quantity * contract / position["leverage"]))
                reason = "MODEL_LIQUIDATION_GAP"
            exit_fee = price * quantity * contract * Decimal(position["fee_rate"])
            funding = (
                quantity
                * Decimal(position["funding_reserve_per_contract"])
                * Decimal(max(0, self.clock() - position["opened_at_ms"]))
                / position["holding_ms"]
            )
            net = gross - Decimal(position["entry_fee"]) - exit_fee - funding
            account["cash"] = str(Decimal(account["cash"]) + gross - exit_fee - funding)
            account["position"] = None
            closed = {
                **position,
                "closed_at_ms": self.clock(),
                "exit_price": str(price),
                "exit_reason": reason,
                "gross_pnl": str(gross),
                "trading_fee": str(-(Decimal(position["entry_fee"]) + exit_fee)),
                "funding_fee": str(-funding),
                "modeled_net_pnl": str(net),
                "actual_exchange_net_pnl": None,
                "cost_basis": "MODEL_ASSUMPTION",
                "venue": "LOCAL_PAPER",
                "formal_admission": False,
            }
            db.execute(
                "INSERT INTO paper_closed VALUES (?,?)",
                (position["entry_client_id"], canonical(closed)),
            )
            db.execute(
                "INSERT INTO paper_orders VALUES (?,?)",
                (
                    client_id,
                    canonical(
                        {"status": "FILLED", "filled": str(quantity), "average_price": str(price)}
                    ),
                ),
            )
            db.execute("UPDATE paper_account SET payload=? WHERE id=1", (canonical(account),))

    def poll_model_stop(self):
        position = self.account()["position"]
        if not position:
            return
        _, mark = self.quote(position["symbol"])
        if self.clock() - position.get("last_mark_observed_ms", position["opened_at_ms"]) > 30_000:
            self._close(
                "paper-gap-" + position["entry_client_id"],
                position["symbol"],
                position["side"],
                Decimal(position["quantity"]),
                "MODEL_DATA_GAP_CONSERVATIVE_EXIT",
            )
            return
        crossed = (
            mark <= Decimal(position["stop"])
            if position["side"] == "LONG"
            else mark >= Decimal(position["stop"])
        )
        if crossed:
            self._close(
                "paper-stop-" + position["entry_client_id"],
                position["symbol"],
                position["side"],
                Decimal(position["quantity"]),
                "MODEL_MARK_STOP",
            )
        else:
            with closing(sqlite3.connect(self.store.path, timeout=5)) as db, db:
                account = json.loads(
                    db.execute("SELECT payload FROM paper_account WHERE id=1").fetchone()[0]
                )
                if (
                    account["position"]
                    and account["position"]["entry_client_id"] == position["entry_client_id"]
                ):
                    account["position"]["last_mark_observed_ms"] = self.clock()
                    db.execute(
                        "UPDATE paper_account SET payload=? WHERE id=1", (canonical(account),)
                    )

    def closed(self):
        with closing(sqlite3.connect(self.store.path, timeout=5)) as db:
            return [
                json.loads(r[0])
                for r in db.execute("SELECT payload FROM paper_closed ORDER BY rowid")
            ]


class PaperEngine(LiveDemoEngine):
    execution_venue = "LOCAL_PAPER"

    def __init__(
        self,
        client,
        scanner,
        store,
        investment,
        leverage,
        *,
        initial_equity=Decimal("1000"),
        ignore_simulation_circuit=False,
        experimental_candidates=False,
    ):
        if type(experimental_candidates) is not bool:
            raise ValueError("Explicit experimental candidate selection required")
        self.experimental_candidates = experimental_candidates
        self.clock = scanner.clock
        self.scanner, self.store = scanner, store
        self.investment, self.leverage = investment, leverage
        self.permits = {}
        from risk.simulation_circuit import SimulationCircuitPolicy

        self.simulation_policy = SimulationCircuitPolicy("LOCAL_PAPER", ignore_simulation_circuit)
        self.broker = PaperBroker(
            client,
            store,
            risk_snapshot=self._risk_permit,
            clock=self.clock,
            initial_equity=initial_equity,
        )
        self.circuit = CircuitLedger(store.path)
        self.broker.simulation_policy = self.simulation_policy
        self.controller = DemoController(
            store.history,
            self.broker,
            clock=self.clock,
            research_authorization=self._research_permit,
        )

    def circuit_snapshot(self):
        account = self.broker.account()
        closed = self.broker.closed()
        now = self.clock()
        start = max(now // 86_400_000 * 86_400_000, account["created_at_ms"])
        net = sum(
            (Decimal(r["modeled_net_pnl"]) for r in closed if r["closed_at_ms"] >= start), ZERO
        )
        equity = Decimal(account["cash"])
        if account["position"]:
            position = account["position"]
            _, mark = self.broker.quote(position["symbol"])
            direction = Decimal(1) if position["side"] == "LONG" else Decimal(-1)
            equity += (
                direction
                * (mark - Decimal(position["entry_price"]))
                * Decimal(position["quantity"])
                * Decimal(position["contract_size"])
            )
        return self.circuit.observe(
            now,
            max(Decimal(".00000001"), equity),
            verified_day_equity=Decimal(account["cash"]) - net if not account["position"] else None,
            completed_trades=tuple(
                (r["entry_client_id"], r["closed_at_ms"], Decimal(r["modeled_net_pnl"]))
                for r in closed
            ),
        )

    def risk_capital(self):
        cash = Decimal(self.broker.account()["cash"])
        return cash, cash, self.investment, ZERO, None

    def prepare_risk(self, plan, instrument):
        if self.broker.account()["position"] is not None:
            raise ValueError("Paper account already has exposure")
        client = self.broker.client
        tiers = self.scanner.read(
            client.publicGetPublicPositionTiers,
            {"instType": "SWAP", "tdMode": "isolated", "instFamily": instrument["instFamily"]},
        )
        funding = self.scanner.read(
            client.publicGetPublicFundingRate, {"instId": instrument["instId"]}
        )
        if len(funding) != 1:
            raise ValueError("Funding model source unknown")
        state = self.circuit_snapshot()
        now = state.known_at_ms
        from risk.funding_schedule import settlement_budget

        self.record(
            "FUNDING_RESERVE_ASSESSED",
            "FUNDING_SCHEDULE_OBSERVED",
            symbol=instrument["instId"],
            evidence=settlement_budget(funding[0], now, plan.hold_ms),
        )
        equity, available, investment, occupied, entry_cap = self.risk_capital()
        tick = number(instrument["tickSz"], positive=True)
        from decimal import ROUND_CEILING, ROUND_FLOOR

        entry = (plan.entry_limit / tick).to_integral_value(
            rounding=ROUND_FLOOR if plan.decision == "LONG" else ROUND_CEILING
        ) * tick
        stop = (plan.stop_price / tick).to_integral_value(
            rounding=ROUND_CEILING if plan.decision == "LONG" else ROUND_FLOOR
        ) * tick
        request = build_okx_risk(
            now_ms=now,
            observed_ms=now,
            side=plan.decision,
            entry=entry,
            stop=stop,
            investment=investment,
            leverage=self.leverage,
            holding_ms=plan.hold_ms,
            instrument=instrument,
            balance={
                "details": [
                    {
                        "ccy": "USDT",
                        "eq": str(equity),
                        "availEq": str(available),
                        "availBal": str(available),
                    }
                ]
            },
            fee={"takerU": str(-Decimal(MODEL["taker_fee"]))},
            funding=funding[0],
            tiers=tiers,
            circuit=state,
            admitted=False,
            flat_confirmed=True,
            research_authorized=True,
        )
        request = replace(
            request,
            execution_venue="LOCAL_PAPER",
            trade_permission=None,
            withdrawal_permission=None,
            atomic_stop_supported=False,
            model_stop_supported=True,
            cost_basis="MODEL_ASSUMPTION",
            occupied_stop_risk=occupied,
            entry_risk_cap=entry_cap,
        )
        self.broker.quote(instrument["instId"].replace("-USDT-SWAP", "/USDT:USDT"))
        return request, now, self.clock()

    def manage(self):
        self.broker.poll_model_stop()
        state = self.store.history.snapshot()[0]
        if self.broker.account()["position"]:
            # The base manager enforces frozen exits/holding caps through the
            # controller; settlement below comes only from the local ledger.
            events = self.store.history.events()
            reservation = next(e for e in reversed(events) if e["event"] == "ENTRY_INTENT_RESERVED")
            data = json.loads(reservation["evidence_json"])["intent"]
            exit_signal = False
            try:
                from execution.live_source import verify_live_archive as verify_plugin_archive

                location = self.store.cached("live-plan:" + data["plan_hash"])
                manifest, plan = verify_plugin_archive(Path(location["path"]))
                exit_signal, reason = self.position_exit(
                    manifest, plan, data, reservation["known_at_ms"]
                )
                if exit_signal:
                    self.record("LOCAL_PAPER_EXIT_SIGNAL", reason, symbol=data["symbol"])
            except Exception:
                self.record("LOCAL_PAPER_EXIT_DATA_UNKNOWN", "KEEP_MODEL_STOP_AND_HOLDING_CAP")
            state = self.controller.monitor(self.clock(), exit_signal=exit_signal)
        for closed in self.broker.closed():
            key = "paper-settled:" + closed["entry_client_id"]
            if self.store.history.find_event(key):
                continue
            with self.controller._exclusive():
                before, _ = self.store.history.snapshot()
                self.store.history.append(
                    AuditEvent(
                        key,
                        before,
                        "LOCAL_PAPER_POSITION_SETTLED",
                        self.clock(),
                        "HALTED",
                        closed["exit_reason"],
                        "FLAT",
                        (closed["entry_client_id"],),
                        closed["symbol"],
                        evidence_json=canonical(closed),
                    )
                )
            state = "HALTED"
        circuit = self.circuit_snapshot()
        if (
            not self.broker.account()["position"]
            and not self.simulation_policy.blocks(circuit)
            and state not in {"ENTRY_PENDING", "EXIT_PENDING"}
        ):
            return self.controller.reconcile(self.clock()) if state != "READY" else "READY"
        return self.store.history.snapshot()[0]

    def manual_resume(self, note):
        if self.broker.account()["position"]:
            raise ValueError("Paper position still open")
        state = self.circuit_snapshot()
        if self.simulation_policy.ignore_loss_limits:
            if state.daily_loss_fraction is None:
                raise ValueError("Fresh verified daily baseline required")
            self.record(
                "SIMULATION_CIRCUIT_TEST_RESUME",
                "LOSS_LIMITS_IGNORED_FOR_TEST",
                evidence={"simulation_policy": self.simulation_policy},
            )
        else:
            self.circuit.manual_resume(
                self.clock(), confirmed_flat=True, data_complete=True, note=note
            )
        return self.controller.reconcile(self.clock())


def paper_feedback(store):
    if store.cached("paper-allocation") is not None:
        from execution.paper_portfolio import portfolio_feedback

        return portfolio_feedback(store)
    return single_paper_feedback(store)


def single_paper_feedback(store):
    report = demo_research_report(store.history)
    broker_closed = []
    with closing(sqlite3.connect(store.path, timeout=5)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='paper_closed'").fetchone():
            broker_closed = [
                json.loads(r[0])
                for r in db.execute("SELECT payload FROM paper_closed ORDER BY rowid")
            ]
    report.update(
        kind="LOCAL_PAPER_RESEARCH_FEEDBACK_V1",
        venue="LOCAL_PAPER",
        model=MODEL,
        local_closed_positions=len(broker_closed),
        local_settlements=broker_closed,
        modeled_net_pnl=str(sum((Decimal(r["modeled_net_pnl"]) for r in broker_closed), ZERO)),
        actual_exchange_net_pnl=None,
    )
    return report
