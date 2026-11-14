"""Research-demo strategy -> verified risk -> controller; never a live client."""

import json
import time
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from pathlib import Path
from types import MappingProxyType
from uuid import uuid4

from execution.controller import DemoController, EntryIntent
from execution.history import AuditEvent
from execution.live_plans import freeze_candidate
from execution.live_source import verify_live_archive as verify_plugin_archive
from execution.model_release import ModelCodeChanged, implementation_hashes
from execution.okx_demo import OkxDemoBroker
from execution.research_report import failure_reason
from execution.settlement import closed_position_settlement
from risk.circuit import DAY, CircuitLedger
from risk.okx_snapshot import build_okx_risk, number
from risk.pretrade import assess_pretrade
from risk.simulation_circuit import SimulationCircuitPolicy
from validation_core.contracts import canonical, digest
from validation_core.signal_plan import SignalPlan, exit_signal_met
from validation_strategies.breakout_pullback import PARAMETERS as BREAKOUT_PULLBACK_PARAMETERS
from validation_strategies.breakout_pullback import BreakoutPullbackPlugin
from validation_strategies.false_break import PARAMETERS as FALSE_PARAMETERS
from validation_strategies.false_break import FalseBreakPlugin
from validation_strategies.multifactor import PARAMETERS as MULTIFACTOR_PARAMETERS
from validation_strategies.multifactor import ShortHorizonMultifactorPlugin
from validation_strategies.nr7 import PARAMETERS as NR7_PARAMETERS
from validation_strategies.nr7 import Nr7BreakoutPlugin
from validation_strategies.p01_dual import DUAL_PARAMETERS, P01DualPlugin
from validation_strategies.range_reversion import PARAMETERS as RANGE_PARAMETERS
from validation_strategies.range_reversion import RangeReversionPlugin
from validation_strategies.trend_pullback import PARAMETERS as TREND_PULLBACK_PARAMETERS
from validation_strategies.trend_pullback import TrendPullbackPlugin

RESEARCH_PATH = Path(__file__).resolve().parents[1] / "config" / "demo_research.json"
PLUGINS = MappingProxyType(
    {
        "P01_DUAL_5M": (P01DualPlugin, DUAL_PARAMETERS, "TREND"),
        "STR011_RANGE_5M_RESEARCH": (RangeReversionPlugin, RANGE_PARAMETERS, "RANGE"),
        "STR017_FALSE_BREAK_15M_RESEARCH": (FalseBreakPlugin, FALSE_PARAMETERS, "TRANSITION"),
        "STR004_TREND_PULLBACK_5M_RESEARCH": (
            TrendPullbackPlugin,
            TREND_PULLBACK_PARAMETERS,
            "TREND",
        ),
        "STR005_BREAKOUT_PULLBACK_5M_RESEARCH": (
            BreakoutPullbackPlugin,
            BREAKOUT_PULLBACK_PARAMETERS,
            "TREND",
        ),
        "STR023_NR7_BREAKOUT_5M_RESEARCH": (Nr7BreakoutPlugin, NR7_PARAMETERS, "TRANSITION"),
        "STR036_SHORT_HORIZON_5M_RESEARCH": (
            ShortHorizonMultifactorPlugin,
            MULTIFACTOR_PARAMETERS,
            "ANY_KNOWN",
        ),
    }
)


LOADED_IMPLEMENTATIONS = implementation_hashes(PLUGINS)


def deployed_plugins():
    from execution.model_release import released_plugins

    if implementation_hashes(PLUGINS) != LOADED_IMPLEMENTATIONS:
        raise ModelCodeChanged("MODEL_CODE_CHANGED_RESTART_REQUIRED")
    return released_plugins(PLUGINS)


def research_versions(venue="OKX_DEMO", *, include_experimental=False):
    if include_experimental and venue != "LOCAL_PAPER":
        raise ValueError("Experimental candidates are local research only")
    policy = json.loads(RESEARCH_PATH.read_text(encoding="utf-8"))
    if (
        policy.get("schema_version") != "1.0"
        or policy.get("purpose") != "RESEARCH_DEMO_NOT_FORMAL_ADMISSION"
        or policy.get("one_active_position") is not True
    ):
        raise ValueError("Research policy unknown")
    if policy.get("enabled") is not True:
        return ()
    versions = tuple(tuple(row) for row in policy["strategies"])
    if venue == "LOCAL_PAPER":
        versions += tuple(tuple(row) for row in policy.get("local_paper_candidates", []))
        if include_experimental:
            versions += tuple(tuple(row) for row in policy.get("experimental_local_candidates", []))
    if any(s not in PLUGINS or PLUGINS[s][0].spec.strategy_version != v for s, v in versions):
        raise ValueError("Unregistered research strategy")
    bindings = deployed_plugins()
    return tuple((s, bindings[s][0].spec.strategy_version) for s, _v in versions)


def regime_matches(actual, expected):
    return (
        actual == expected or expected == "ANY_KNOWN" and actual in {"TREND", "RANGE", "TRANSITION"}
    )


def research_venue_allowed(venue):
    if venue == "OKX_DEMO":
        from execution.model_release import native_demo_release_ready

        if not native_demo_release_ready():
            return False
    policy = json.loads(RESEARCH_PATH.read_text(encoding="utf-8"))
    return policy.get("enabled") is True and venue in policy.get("allowed_execution_venues", [])


class LiveDemoEngine:
    def __init__(
        self,
        client,
        scanner,
        store,
        investment,
        leverage,
        *,
        ignore_simulation_circuit=False,
        read_client_factory=None,
    ):
        self.clock = getattr(scanner, "exchange_clock", lambda: time.time_ns() // 1_000_000)
        self.scanner, self.store = scanner, store
        self.investment, self.leverage = investment, leverage
        self.permits = {}
        self.simulation_policy = SimulationCircuitPolicy("OKX_DEMO", ignore_simulation_circuit)
        self.broker = OkxDemoBroker(
            client,
            risk_snapshot=self._risk_permit,
            entry_quote_check=self._fresh_quote,
            simulation_policy=self.simulation_policy,
            clock=self.clock,
            read_client_factory=read_client_factory,
        )
        self.circuit = CircuitLedger(store.path)
        self.controller = DemoController(
            store.history,
            self.broker,
            research_authorization=self._research_permit,
            clock=self.clock,
        )

    def _research_permit(self, intent):
        control = self.store.snapshot()
        if control and (control["pause_requested"] or control["stop_requested"]):
            return False
        permit = self.permits.get(intent.client_id)
        return research_venue_allowed(intent.risk.execution_venue) and bool(
            permit
            and permit[0] == intent
            and (intent.strategy_id, intent.strategy_version)
            in (
                research_versions(
                    "LOCAL_PAPER",
                    include_experimental=getattr(self, "experimental_candidates", False),
                )
                if intent.risk.execution_venue == "LOCAL_PAPER"
                else research_versions()
            )
        )

    def _risk_permit(self, intent):
        if (
            not self._research_permit(intent)
            or not 0 <= self.clock() - self.permits[intent.client_id][1] <= 10_000
        ):
            raise ValueError("Trusted risk permit missing or stale")
        return intent.risk

    def record(self, event, reason, *, symbol=None, evidence=None, event_id=None):
        with self.controller._exclusive():
            if event_id is not None and self.store.history.find_event(event_id):
                return
            state, _ = self.store.history.snapshot()
            self.store.history.append(
                AuditEvent(
                    event_id or uuid4().hex,
                    state,
                    event,
                    self.clock(),
                    state,
                    reason,
                    "UNKNOWN",
                    symbol=symbol,
                    evidence_json=canonical(evidence) if evidence else None,
                )
            )

    def _rows(self, method, params):
        return self.broker._rows(self.broker._read(method, params))

    def _fresh_quote(self, intent):
        identifier = intent.symbol.replace("/USDT:USDT", "-USDT-SWAP")
        books = self._rows(
            self.broker.client.publicGetMarketBooks, {"instId": identifier, "sz": "1"}
        )
        marks = self._rows(
            self.broker.client.publicGetPublicMarkPrice, {"instType": "SWAP", "instId": identifier}
        )
        now = self.clock()
        if (
            len(books) != 1
            or len(marks) != 1
            or any(not 0 <= now - int(r["ts"]) <= 2000 for r in (books[0], marks[0]))
        ):
            raise ValueError("Quote stale")
        return {
            "known_at_ms": min(int(books[0]["ts"]), int(marks[0]["ts"])),
            "ask": number(books[0]["asks"][0][0], positive=True),
            "bid": number(books[0]["bids"][0][0], positive=True),
            "mark": number(marks[0]["markPx"], positive=True),
        }

    def _bills(self, now):
        result, cursor, seen = [], None, set()
        # Large manual fills can produce more than 5,000 bills in one day.
        # Preserve the complete-day requirement; a bounded traversal must end
        # with a short page, never silently accept a truncated prefix.
        for _ in range(200):
            params = {
                "ccy": "USDT",
                "begin": str(max(now // DAY * DAY, self.circuit.epoch_start())),
                "end": str(now),
                "limit": "100",
            }
            if cursor:
                params["after"] = cursor
            rows = self._rows(self.broker.client.privateGetAccountBills, params)
            identifiers = [r.get("billId") for r in rows]
            if any(not isinstance(i, str) or not i.isdigit() or i in seen for i in identifiers):
                break
            if len(set(identifiers)) != len(identifiers):
                break
            seen.update(identifiers)
            result.extend(rows)
            if len(rows) < 100:
                return result
            new_cursor = rows[-1].get("billId")
            if not new_cursor or new_cursor == cursor:
                break
            cursor = new_cursor
        raise ValueError("Daily bills coverage incomplete")

    def prepare_risk(self, plan, instrument):
        c, b = self.broker.client, self.broker
        account = b.reconcile_account()
        if (
            not account.complete
            or account.positions_open is not False
            or account.orders_open is not False
        ):
            raise ValueError("Account risk occupied or unknown")
        balances = self._rows(c.privateGetAccountBalance, {"ccy": "USDT"})
        fees = self._rows(
            c.privateGetAccountTradeFee,
            {"instType": "SWAP", "instFamily": instrument["instFamily"]},
        )
        tiers = self._rows(
            c.publicGetPublicPositionTiers,
            {"instType": "SWAP", "tdMode": "isolated", "instFamily": instrument["instFamily"]},
        )
        funding = self._rows(c.publicGetPublicFundingRate, {"instId": instrument["instId"]})
        bills = self._bills(self.clock())
        now = self.clock()
        if len(balances) != 1 or len(fees) != 1 or len(funding) != 1:
            raise ValueError("Risk inputs incomplete")
        from risk.funding_schedule import settlement_budget

        self.record(
            "FUNDING_RESERVE_ASSESSED",
            "FUNDING_SCHEDULE_OBSERVED",
            symbol=instrument["instId"],
            evidence=settlement_budget(funding[0], now, plan.hold_ms),
        )
        state = self._account_circuit(balances, bills, now)
        tick = number(instrument["tickSz"], positive=True)
        entry = (plan.entry_limit / tick).to_integral_value(
            rounding=ROUND_FLOOR if plan.decision == "LONG" else ROUND_CEILING
        ) * tick
        stop = (plan.stop_price / tick).to_integral_value(
            rounding=ROUND_CEILING if plan.decision == "LONG" else ROUND_FLOOR
        ) * tick
        fee = dict(fees[0])
        if fee.get("takerU") in (None, ""):
            fee["takerU"] = fee.get("taker")
        request = build_okx_risk(
            now_ms=now,
            observed_ms=now,
            side=plan.decision,
            entry=entry,
            stop=stop,
            investment=self.investment,
            leverage=self.leverage,
            holding_ms=plan.hold_ms,
            instrument=instrument,
            balance=balances[0],
            fee=fee,
            funding=funding[0],
            tiers=tiers,
            circuit=state,
            admitted=False,
            flat_confirmed=True,
            research_authorized=True,
        )
        books = self._rows(c.publicGetMarketBooks, {"instId": instrument["instId"], "sz": "1"})
        quote_time = self.clock()
        if len(books) != 1 or not 0 <= quote_time - int(books[0]["ts"]) <= 2000:
            raise ValueError("Quote stale")
        quote = number(books[0]["asks" if plan.decision == "LONG" else "bids"][0][0], positive=True)
        direction = Decimal(1) if plan.decision == "LONG" else Decimal(-1)
        if direction * (quote - entry) > 0 or direction * (quote - stop) <= 0:
            raise ValueError("No executable quote within frozen limits")
        return request, now, quote_time

    def _account_history(self):
        result, cursor = [], None
        for _ in range(50):
            params = {"instType": "SWAP", "limit": "100"}
            if cursor is not None:
                params["after"] = str(cursor)
            rows = self._rows(self.broker.client.privateGetAccountPositionsHistory, params)
            result.extend(rows)
            if len(rows) < 100:
                return result
            stamp = min(int(r["uTime"]) for r in rows)
            if cursor is not None and stamp >= cursor:
                break
            cursor = stamp
        raise ValueError("Account position history incomplete")

    def _account_circuit(self, balances, bills, now):
        from execution.account_reconciliation import reconcile_flat_account

        epoch = self.circuit.epoch_start()
        history = [r for r in self._account_history() if int(r["uTime"]) >= epoch]
        audit = reconcile_flat_account(balances, bills, history, now, epoch_start=epoch)
        self.last_account_reconciliation = {
            "equity": str(audit.equity),
            "day_equity": str(audit.day_equity),
            "day_net": str(audit.day_net),
            "bill_count": len(bills),
            "closed_positions_today": sum(
                item[1] >= max(now // DAY * DAY, epoch) for item in audit.completed
            ),
            "account_risk_only": True,
            "strategy_performance_attribution": False,
        }
        return self.circuit.observe(
            now,
            audit.equity,
            verified_day_equity=audit.day_equity,
            completed_trades=audit.completed,
        )

    def manual_resume(self, note, *, clear_circuit=True):
        with self.controller._exclusive():
            self._settle_confirmed_stop_locked()
            events = self.store.history.events()
            reservations = [
                i for i, e in enumerate(events) if e["event"] == "ENTRY_INTENT_RESERVED"
            ]
            if reservations:
                attempted = [
                    oid
                    for e in events[reservations[-1] :]
                    if e["event"] == "TRANSPORT_WRITE_RESERVED"
                    and e["reason"] in {"CREATE_ENTRY", "CREATE_EMERGENCY_EXIT"}
                    for oid in e["order_ids"]
                ]
                for identifier in attempted:
                    order = self.broker.reconcile_order(identifier)
                    if (
                        not order.known
                        or order.status not in {"FILLED", "CANCELLED", "REJECTED"}
                        or order.remaining != 0
                    ):
                        if getattr(self.broker, "exit_is_quarantined", lambda _id: False)(
                            identifier
                        ):
                            # The attempt is NOT declared rejected/filled. Its
                            # instrument remains prohibited at the broker edge.
                            continue
                        raise ValueError("Attempted order unresolved")
            account = self.broker.reconcile_account()
            if (
                not account.complete
                or account.positions_open is not False
                or account.orders_open is not False
            ):
                raise ValueError("Manual resume requires confirmed flat account")
            balances = self._rows(self.broker.client.privateGetAccountBalance, {"ccy": "USDT"})
            bills = self._bills(self.clock())
            account_state = self._account_circuit(balances, bills, self.clock())
            if not self.simulation_policy.ignore_loss_limits and (
                account_state.daily_loss_fraction is not None
                and account_state.daily_loss_fraction >= Decimal(".03")
            ):
                from execution.resume_diagnostics import DailyLossLimit

                raise DailyLossLimit(account_state.daily_loss_fraction)
            if self.simulation_policy.ignore_loss_limits:
                if account_state.daily_loss_fraction is None:
                    raise ValueError("Fresh verified daily baseline required")
            elif clear_circuit:
                self.circuit.manual_resume(
                    self.clock(), confirmed_flat=True, data_complete=True, note=note
                )
            elif account_state.daily_loss_fraction is None or account_state.latched:
                raise ValueError("Circuit remains latched; manual recovery required")
            state, _ = self.store.history.snapshot()
            self.store.history.append(
                AuditEvent(
                    uuid4().hex,
                    state,
                    "MANUAL_DEMO_RESUME" if clear_circuit else "EXPLICIT_START_RECHECKED",
                    self.clock(),
                    "READY",
                    "ACCOUNT_AND_COSTS_RECHECKED",
                    "FLAT",
                    evidence_json=canonical(
                        {
                            "note": note,
                            "formal_admission": False,
                            "simulation_policy": self.simulation_policy,
                        }
                    ),
                )
            )
            return "READY"

    def cycle(self, scan, publish=lambda: None):
        state = self.store.history.snapshot()[0]
        if state in {"OPEN", "HALTED_WITH_EXPOSURE", "HALTED", "EXIT_PENDING", "RECONCILE"}:
            state = self.manage()
            if state != "READY":
                return state
        if not research_venue_allowed(getattr(self, "execution_venue", "OKX_DEMO")):
            return "EXECUTION_VENUE_DISABLED"
        if state != "READY":
            state = self.controller.reconcile(self.clock())
        if state != "READY":
            return state
        instruments = {
            r["instId"]: r
            for r in self.scanner.read(
                self.broker.client.publicGetPublicInstruments, {"instType": "SWAP"}
            )
        }
        for row in scan["rows"]:
            publish()
            if row["symbol"] in getattr(self.broker, "quarantined_symbols", lambda: set())():
                row.update(
                    decision="NO_TRADE",
                    analysis_status="EXECUTION_BLOCKED",
                    reason="本合约旧减仓请求仍待核对；原仓位已由交易所止损平仓结算，暂不重开此合约。",
                    execution_result="UNRESOLVED_EXIT_SYMBOL_QUARANTINED",
                )
                continue
            row["strategy_checks"] = []
            blocked, armed_display = None, None
            versions = (
                research_versions(
                    "LOCAL_PAPER",
                    include_experimental=getattr(self, "experimental_candidates", False),
                )
                if getattr(self, "execution_venue", "OKX_DEMO") == "LOCAL_PAPER"
                else research_versions()
            )
            for strategy, _version in versions:
                factory, parameters, regime = deployed_plugins()[strategy]
                plugin = factory()
                if (
                    not regime_matches(row["regime"], regime)
                    or scan["decision_at_ms"] % plugin.spec.execution_interval_ms
                ):
                    continue
                cutoff = scan["decision_at_ms"]
                try:
                    plan, archive = freeze_candidate(
                        self.scanner,
                        self.store,
                        row,
                        plugin,
                        parameters,
                        cutoff,
                        self.investment,
                        self.leverage,
                        venue=getattr(self, "execution_venue", "LIVE_DEMO"),
                    )
                    check = {
                        "strategy_id": strategy,
                        "version": _version,
                        "decision": plan.decision,
                        "signal_reasons": plan.reason_codes,
                    }
                    row["strategy_checks"].append(check)
                    if plan.decision == "NO_TRADE" or self.clock() >= plan.valid_until_ms:
                        continue
                    if plan.mode == "CONDITIONAL":
                        armed = self.store.cached("live-armed") or {"plans": {}}
                        armed["plans"].setdefault(
                            digest(plan), {"path": str(archive), "state": "ARMED"}
                        )
                        self.store.rolling_cache("live-armed", armed)
                        armed_display = {
                            "selected_strategy": strategy,
                            "strategy_version": _version,
                            "signal_decision": plan.decision,
                            "decision": "WAIT_TRIGGER",
                            "reason": "FROZEN_CONDITIONAL_PLAN_ARMED",
                        }
                        self.record(
                            "LIVE_RESEARCH_WAITING_TRIGGER",
                            "FROZEN_CONDITIONAL_PLAN_ARMED",
                            symbol=row["symbol"],
                        )
                        continue
                    result = self.submit_plan(plan, instruments[row["instrument"]])
                    check["execution_result"] = result
                    row["execution_result"] = result
                    if result in {"OPEN", "RECONCILE", "HALTED_WITH_EXPOSURE", "HALTED"}:
                        return result
                    blocked = {
                        "selected_strategy": strategy,
                        "strategy_version": _version,
                        "signal_decision": plan.decision,
                        "decision": "NO_TRADE",
                        "reason": "EXECUTION_BLOCKED:"
                        + ("ENTRY_NOT_FILLED" if result == "READY" else result),
                        "analysis_status": "EXECUTION_BLOCKED",
                    }
                except Exception as error:
                    category, reason = failure_reason(error)
                    row["strategy_checks"].append(
                        {
                            "strategy_id": strategy,
                            "version": _version,
                            "status": "INPUT_OR_EXECUTION_ERROR",
                            "reason": reason,
                        }
                    )
                    self.record(
                        "LIVE_RESEARCH_CANDIDATE_SKIPPED",
                        category + ":" + reason,
                        symbol=row["symbol"],
                        evidence={
                            "strategy_id": strategy,
                            "strategy_version": _version,
                            "decision_at_ms": cutoff,
                            "category": category,
                        },
                    )
            if armed_display or blocked:
                row.update(armed_display or blocked)
        return self.store.history.snapshot()[0]

    def submit_plan(self, plan, instrument, *, expires_at_ms=None):
        if (
            instrument["instId"].replace("-USDT-SWAP", "/USDT:USDT")
            in getattr(self.broker, "quarantined_symbols", lambda: set())()
        ):
            return "UNRESOLVED_EXIT_SYMBOL_QUARANTINED"
        control = self.store.snapshot()
        if control and (control["pause_requested"] or control["stop_requested"]):
            return "USER_PAUSED_NEW_ENTRIES"
        risk, observed, quoted = self.prepare_risk(plan, instrument)
        decision = assess_pretrade(risk, simulation_policy=self.simulation_policy)
        if not decision.allowed:
            self.record("LIVE_RESEARCH_RISK_REJECTED", decision.reason, symbol=instrument["instId"])
            return decision.reason
        from risk.signal_reward import cost_observation_allowed, reward_rejection

        reward_reason = reward_rejection(plan, risk)
        if reward_reason:
            policy = json.loads(RESEARCH_PATH.read_text(encoding="utf-8"))
            observe = cost_observation_allowed(
                reward_reason, risk.execution_venue, policy.get("cost_observation", {})
            )
            self.record(
                "SIMULATION_COST_OBSERVATION" if observe else "LIVE_RESEARCH_RISK_REJECTED",
                reward_reason,
                symbol=instrument["instId"],
                evidence={"plan_hash": digest(plan), "costs_still_in_risk_budget": True},
            )
            if not observe:
                return reward_reason
        identifier = digest(("research-demo", plan.case_id, digest(plan)))[:32]
        symbol = instrument["instId"].replace("-USDT-SWAP", "/USDT:USDT")
        intent = EntryIntent(
            identifier,
            symbol,
            plan.strategy_id,
            plan.strategy_version,
            digest(plan),
            expires_at_ms or plan.valid_until_ms,
            observed,
            quoted,
            risk,
        )
        self.permits[identifier] = (intent, observed)
        return self.controller.submit(intent, self.clock())

    def tick(self, *, new_entries=True):
        state = self.store.history.snapshot()[0]
        if state != "READY":
            return self.manage()
        if not new_entries:
            return state
        armed = self.store.cached("live-armed") or {"plans": {}}
        for key, item in armed["plans"].items():
            if item["state"] != "ARMED":
                continue
            manifest, plan = verify_plugin_archive(Path(item["path"]))
            if digest(plan) != key:
                raise ValueError("Armed plan identity changed")
            step = manifest.execution_interval_ms
            cutoff = self.scanner.server_time() // step * step
            if cutoff > plan.valid_until_ms:
                item["state"] = "EXPIRED"
                continue
            instrument_id = manifest.symbol.replace("/USDT:USDT", "-USDT-SWAP")
            history = self.scanner.history(instrument_id, step, 70, cutoff)
            for bar in history:
                if not plan.known_at_ms < bar.end_ms <= plan.valid_until_ms:
                    continue
                if (
                    isinstance(plan, SignalPlan)
                    and plan.entry_cancel_price is not None
                    and (
                        bar.low < plan.entry_cancel_price
                        if plan.decision == "LONG"
                        else bar.high > plan.entry_cancel_price
                    )
                ):
                    item["state"] = "CANCELLED"
                    break
                triggered = (
                    bar.close > plan.trigger_price
                    if plan.trigger == "CLOSE_ABOVE"
                    else bar.close < plan.trigger_price
                )
                if not triggered:
                    continue
                # Actual receipt precedes order submission. Never backdate an
                # entry to the historical next-open price; late signals expire.
                item.update(
                    state="TRIGGER_OBSERVED",
                    triggered_bar_end_ms=bar.end_ms,
                    observed_at_ms=self.clock(),
                )
                self.store.rolling_cache("live-armed", armed)
                if self.clock() > bar.end_ms + 10_000:
                    item["state"] = "MISSED_ENTRY_LATENCY_CAP"
                    break
                instruments = self.scanner.read(
                    self.broker.client.publicGetPublicInstruments, {"instType": "SWAP"}
                )
                instrument = next(r for r in instruments if r["instId"] == instrument_id)
                result = self.submit_plan(plan, instrument, expires_at_ms=bar.end_ms + 10_000)
                self.record(
                    "LIVE_CONDITIONAL_TRIGGER_RESULT",
                    result,
                    symbol=manifest.symbol,
                    evidence={
                        "plan_hash": key,
                        "trigger_bar_end_ms": bar.end_ms,
                        "actual_observed_ms": item["observed_at_ms"],
                    },
                )
                self.store.rolling_cache("live-armed", armed)
                return self.store.history.snapshot()[0]
        self.store.rolling_cache("live-armed", armed)
        return self.store.history.snapshot()[0]

    def _settle_confirmed_stop_locked(self) -> bool:
        """Execution lock is held; stop proof never resolves an absent order.

        An unresolved reduce-only request cannot open exposure, but could close
        a future position in the same symbol. Quarantine that symbol durably
        before allowing the rest of the account to resume normal checks.
        """
        events = self.store.history.events()
        reservations = [e for e in events if e["event"] == "ENTRY_INTENT_RESERVED"]
        if not reservations or not hasattr(self.broker, "confirmed_stop_settlement"):
            return False
        reservation = reservations[-1]
        subsequent = events[events.index(reservation) + 1 :]
        if any(e["event"] == "LIVE_POSITION_SETTLED" for e in subsequent):
            return False
        data = json.loads(reservation["evidence_json"])["intent"]
        proof = self.broker.confirmed_stop_settlement(data["client_id"])
        if proof is None:
            return False
        account = self.broker.reconcile_account()
        if (
            not account.complete
            or account.positions_open is not False
            or account.orders_open is not False
            or not 0 <= self.clock() - account.known_at_ms <= 10_000
        ):
            return False
        for e in subsequent:
            if e["event"] != "EMERGENCY_CLOSE_RESERVED":
                continue
            identifier = e["order_ids"][-1]
            if not self.store.history.find_event("transport:CREATE_EMERGENCY_EXIT:" + identifier):
                continue
            order = self.broker.reconcile_order(identifier)
            if order.known and order.status in {"FILLED", "CANCELLED", "REJECTED"}:
                continue
            identity = "exit-quarantine:" + identifier
            if self.store.history.find_event(identity):
                continue
            state = self.store.history.snapshot()[0]
            self.store.history.append(
                AuditEvent(
                    identity,
                    state,
                    "UNRESOLVED_REDUCE_ONLY_EXIT_QUARANTINED",
                    self.clock(),
                    state,
                    "OWNED_POSITION_CLOSED_BY_CONFIRMED_STOP_EXIT_ATTEMPT_STILL_UNKNOWN",
                    "FLAT",
                    (identifier,),
                    data["symbol"],
                    data["strategy_version"],
                    canonical(
                        {
                            "entry_client_id": data["client_id"],
                            "stop_proof": proof,
                            "future_entry_for_symbol_prohibited": True,
                        }
                    ),
                )
            )
        state = self.store.history.snapshot()[0]
        self.store.history.append(
            AuditEvent(
                "stop-settlement:" + data["client_id"],
                state,
                "LIVE_POSITION_SETTLED",
                self.clock(),
                "HALTED",
                "EXCHANGE_PROTECTIVE_STOP_FILLED_AND_COSTS_RECONCILED",
                "FLAT",
                (data["client_id"], proof["stop_order_id"], proof["exit_order_id"]),
                data["symbol"],
                data["strategy_version"],
                canonical(
                    {
                        "settlement": proof["settlement"],
                        "intent": data,
                        "stop_proof": proof,
                        "formal_admission": False,
                        "entry_order_id": data["client_id"],
                        "exit_reasons": ["EXCHANGE_STOP"],
                    }
                ),
            )
        )
        return True

    def manage(self):
        events = self.store.history.events()
        reservations = [e for e in events if e["event"] == "ENTRY_INTENT_RESERVED"]
        state = self.store.history.snapshot()[0]
        if not reservations:
            return self.controller.reconcile(self.clock()) if state != "READY" else state
        reservation = reservations[-1]
        data = json.loads(reservation["evidence_json"])["intent"]
        subsequent = events[events.index(reservation) + 1 :]
        settled = [e for e in subsequent if e["event"] == "LIVE_POSITION_SETTLED"]
        if settled:
            if (
                state == "HALTED"
                and settled[-1]["reason"] == "EXCHANGE_PROTECTIVE_STOP_FILLED_AND_COSTS_RECONCILED"
            ):
                return self.controller.reconcile(self.clock())
            return state
        if not any(
            e["event"] in {"EXCHANGE_STOP_CONFIRMED", "EMERGENCY_CLOSE_RESERVED"}
            for e in subsequent
        ):
            return self.controller.reconcile(self.clock())
        if state in {"OPEN", "HALTED_WITH_EXPOSURE"}:
            exit_signal = False
            try:
                location = self.store.cached("live-plan:" + data["plan_hash"])
                manifest, plan = verify_plugin_archive(Path(location["path"]))
                if digest(plan) != data["plan_hash"]:
                    raise ValueError("Managed plan changed")
                exit_signal, reason = self.position_exit(
                    manifest, plan, data, reservation["known_at_ms"]
                )
                if exit_signal:
                    self.record(
                        "LIVE_STRATEGY_EXIT_SIGNAL",
                        reason,
                        symbol=data["symbol"],
                        evidence={"plan_hash": data["plan_hash"]},
                        event_id="strategy-exit:"
                        + digest(
                            {
                                "entry": data["client_id"],
                                "plan": data["plan_hash"],
                                "reason": reason,
                            }
                        ),
                    )
            except Exception:
                # Unknown strategy exit data cannot erase the exchange stop or
                # the independently enforced maximum holding deadline.
                self.record(
                    "LIVE_EXIT_SIGNAL_UNKNOWN",
                    "CONTINUE_HARD_STOP_AND_HOLDING_CAP",
                    symbol=data["symbol"],
                )
            state = self.controller.monitor(self.clock(), exit_signal=exit_signal)
        if state not in {"HALTED", "HALTED_WITH_EXPOSURE", "EXIT_PENDING", "RECONCILE"}:
            return state
        with self.controller._exclusive():
            stop_settled = self._settle_confirmed_stop_locked()
        if stop_settled:
            return self.controller.reconcile(self.clock())
        self.broker.cleanup_flat_stop(data["client_id"])
        account = self.broker.reconcile_account()
        if (
            not account.complete
            or account.positions_open is not False
            or account.orders_open is not False
        ):
            return state
        # Resolve every tracked exit ID before accepting a flat observation.
        for event in subsequent:
            if event["event"] == "EMERGENCY_CLOSE_RESERVED":
                close = self.broker.reconcile_order(event["order_ids"][-1])
                if (
                    not close.known
                    or close.status not in {"FILLED", "CANCELLED"}
                    or close.remaining != 0
                ):
                    return state
        opening = self.broker.reconcile_order(data["client_id"])
        if not opening.known or opening.filled <= 0:
            return state
        instrument = data["symbol"].replace("/USDT:USDT", "-USDT-SWAP")
        rows = self._rows(
            self.broker.client.privateGetAccountPositionsHistory,
            {"instType": "SWAP", "instId": instrument, "limit": "100"},
        )
        settlements = [
            closed_position_settlement(
                row,
                instrument=instrument,
                quantity=opening.filled,
                opened_after_ms=reservation["known_at_ms"],
                closed_before_ms=self.clock(),
            )
            for row in rows
        ]
        matches = [s for s in settlements if s.complete]
        if len(matches) != 1:
            self.record(
                "LIVE_SETTLEMENT_PENDING",
                "COMPLETE_POSITION_COSTS_NOT_CONFIRMED",
                symbol=data["symbol"],
            )
            return state
        self.record(
            "LIVE_POSITION_SETTLED",
            "COST_COMPONENTS_RECONCILED",
            symbol=data["symbol"],
            evidence={
                "settlement": matches[0],
                "intent": data,
                "formal_admission": False,
                "entry_order_id": data["client_id"],
                "exit_reasons": [
                    e["reason"] for e in subsequent if e["event"] == "EMERGENCY_CLOSE_RESERVED"
                ],
            },
        )
        # Protective failures require manual intervention; an ordinary strategy
        # or maximum-time exit can return to fresh pretrade/circuit checks.
        protective_failure = any(
            e["reason"] in {"STOP_NOT_VERIFIED", "EXCESS_FILL"}
            for e in subsequent
            if e["event"] == "EMERGENCY_CLOSE_RESERVED"
        )
        if protective_failure:
            return state
        return self.controller.reconcile(self.clock())

    def position_exit(self, manifest, plan, data, reserved_at_ms):
        order = self.broker.reconcile_order(data["client_id"])
        if not order.known or order.average_price is None:
            raise ValueError("ACTUAL_FILL_PRICE_UNKNOWN")
        identifier = data["symbol"].replace("/USDT:USDT", "-USDT-SWAP")
        books = self._rows(
            self.broker.client.publicGetMarketBooks, {"instId": identifier, "sz": "1"}
        )
        if len(books) != 1 or not 0 <= self.clock() - int(books[0]["ts"]) <= 2000:
            raise ValueError("Quote stale")
        direction = Decimal(1) if plan.decision == "LONG" else Decimal(-1)
        quote = number(books[0]["bids" if plan.decision == "LONG" else "asks"][0][0], positive=True)
        distance = abs(order.average_price - Decimal(data["risk"]["stop_price"]))
        if distance <= 0:
            return True, "ACTUAL_ENTRY_STOP_DISTANCE_INVALID"
        absolute = plan.absolute_target_price if isinstance(plan, SignalPlan) else None
        target = absolute or order.average_price + direction * plan.target_r * distance
        if direction * (quote - target) >= 0:
            return True, "FROZEN_TARGET_REACHED"
        key = "live-observed-mfe:" + data["client_id"]
        prior = self.store.cached(key) or {"maximum_observed_r": "0"}
        maximum = max(
            Decimal(prior["maximum_observed_r"]),
            direction * (quote - order.average_price) / distance,
        )
        self.store.rolling_cache(
            key, {"maximum_observed_r": str(maximum), "known_at_ms": self.clock()}
        )
        if (
            plan.stagnation_ms is not None
            and self.clock() - reserved_at_ms >= plan.stagnation_ms
            and maximum < plan.stagnation_min_r
        ):
            return True, "OBSERVED_NO_FOLLOW_THROUGH"
        if (
            plan.failure_close_price is not None
            or isinstance(plan, SignalPlan)
            and plan.signal_exit
        ):
            step = manifest.execution_interval_ms
            cutoff = self.scanner.server_time() // step * step
            count = (cutoff - manifest.front_start_ms) // step
            history = self.scanner.history(identifier, step, count, cutoff)
            if (
                history[-1].end_ms > reserved_at_ms
                and plan.failure_close_price is not None
                and direction * (history[-1].close - plan.failure_close_price) < 0
            ):
                return True, "FROZEN_STRUCTURE_FAILED"
            if isinstance(plan, SignalPlan) and plan.signal_exit and exit_signal_met(plan, history):
                return True, "FROZEN_INDICATOR_EXIT"
        return False, "HOLD_WITH_EXCHANGE_STOP"
