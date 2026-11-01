"""One-case, one-position OHLC research model, never an exchange simulator.

Close-based triggers fill at the NEXT bar open. Ambiguous funding boundaries
invalidate complete-cost returns. OHLC stop-first is explicitly a model assumption.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from validation_core.contracts import (
    Bar,
    FrozenPlan,
    RunManifest,
    decimal,
    digest,
    integer,
)
from validation_core.signal_plan import SignalPlan, exit_signal_met

ZERO = Decimal("0")
ONE = Decimal("1")
# AGENTS.md §3: risk per trade <= 1% of equity; leverage hard cap 100x (decision 0009).
RISK_FRACTION_MIN = Decimal("0.001")
RISK_FRACTION_MAX = Decimal("0.01")
LEVERAGE_MAX = Decimal("100")


@dataclass(frozen=True)
class SimulationConfig:
    sizing_mode: str = "FIXED_CAPITAL"
    contract_size: Decimal = ONE
    quantity_step: Decimal = Decimal("0.001")
    minimum_quantity: Decimal = Decimal("0.001")
    minimum_notional: Decimal = Decimal("5")
    risk_fraction: Decimal | None = None
    gross_leverage_cap: Decimal = ONE
    exchange_leverage: Decimal = ONE
    reserved_notional: Decimal = ZERO
    reserved_capital: Decimal = ZERO
    maximum_holding_ms: int | None = None
    taker_fee: Decimal = Decimal("0.0005")
    slippage_bps: Decimal = Decimal("2")
    funding_complete: bool = False
    margin_mode: str = "ISOLATED"
    # Research assumption, not a verified venue tier; drives the isolated liquidation bound.
    maintenance_margin_rate: Decimal = Decimal("0.005")

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            if (
                name not in {"sizing_mode", "funding_complete", "margin_mode", "maximum_holding_ms"}
                and getattr(self, name) is not None
            ):
                object.__setattr__(self, name, decimal(getattr(self, name)))
        for name in ("contract_size", "quantity_step", "minimum_quantity", "minimum_notional"):
            if getattr(self, name) <= 0:
                raise ValueError(f"Invalid {name}")
        if self.sizing_mode == "FIXED_CAPITAL":
            if (
                self.risk_fraction is not None
                or self.gross_leverage_cap != ONE
                or self.exchange_leverage != ONE
            ):
                raise ValueError("Fixed-capital research requires no risk fraction and 1x only")
            if self.reserved_notional != ZERO:
                raise ValueError(
                    "Use reserved_capital, not reserved_notional, in fixed-capital mode"
                )
        elif self.sizing_mode == "RISK_BUDGET":
            if (
                self.risk_fraction is None
                or not RISK_FRACTION_MIN <= self.risk_fraction <= RISK_FRACTION_MAX
            ):
                raise ValueError("Risk per trade must be between 0.1% and 1%")
            if self.reserved_capital != ZERO:
                raise ValueError("Use reserved_notional in risk-budget mode")
        else:
            raise ValueError("Unknown sizing mode")
        if self.maximum_holding_ms is not None:
            integer(self.maximum_holding_ms, "maximum_holding_ms")
            if not self.maximum_holding_ms:
                raise ValueError("Holding cap must be positive")
        if not (
            ONE <= self.gross_leverage_cap <= LEVERAGE_MAX
            and ONE <= self.exchange_leverage <= LEVERAGE_MAX
        ):
            raise ValueError("Leverage must be between 1 and 5")
        if self.gross_leverage_cap > self.exchange_leverage:
            raise ValueError("Gross cap cannot exceed configured margin leverage in this model")
        if (
            min(self.taker_fee, self.slippage_bps, self.reserved_notional, self.reserved_capital)
            < ZERO
        ):
            raise ValueError("Negative costs/reservation")
        if self.taker_fee >= ONE or self.slippage_bps >= 10_000:
            raise ValueError("Invalid cost magnitude")
        if not ZERO < self.maintenance_margin_rate < ONE / self.exchange_leverage:
            raise ValueError("Maintenance margin must be positive and below initial margin")
        if type(self.funding_complete) is not bool or self.margin_mode != "ISOLATED":
            raise ValueError("Explicit funding coverage and isolated mode required")


@dataclass(frozen=True)
class FundingEvent:
    timestamp_ms: int
    rate: Decimal
    mark_price: Decimal

    def __post_init__(self) -> None:
        integer(self.timestamp_ms, "funding timestamp")
        object.__setattr__(self, "rate", decimal(self.rate))
        object.__setattr__(self, "mark_price", decimal(self.mark_price))
        if self.mark_price <= 0:
            raise ValueError("Invalid funding mark price")


@dataclass(frozen=True)
class LedgerEvent:
    known_at_ms: int
    event_start_ms: int
    event_end_ms: int
    kind: str
    quantity: Decimal
    price: Decimal | None
    cashflow: Decimal


@dataclass(frozen=True)
class ReplayResult:
    schema_version: str
    case_id: str
    plan_hash: str
    status: str
    mode: str
    quantity: Decimal
    initial_equity: Decimal
    ending_equity: Decimal | None
    modeled_return: Decimal | None
    net_return: Decimal | None
    cost_complete: bool
    min_notional_skip: bool
    reason_codes: tuple[str, ...]
    ledger: tuple[LedgerEvent, ...]
    sizing_mode: str = "FIXED_CAPITAL"
    holding_cap_ms: int = 0
    modeled_pnl: Decimal | None = None
    net_pnl: Decimal | None = None
    slippage_sensitivity: tuple[dict, ...] = ()
    # Isolated-margin exposure of the filled position; null when nothing was opened.
    notional: Decimal | None = None
    margin: Decimal | None = None
    effective_leverage: Decimal | None = None
    liquidation_price: Decimal | None = None
    risk_amount: Decimal | None = None
    r_multiple: Decimal | None = None  # modeled PnL / 1R (funding may be unpriced)
    net_r_multiple: Decimal | None = None  # net PnL / 1R; null whenever net cost is unknown


def liquidation_price(entry: Decimal, direction: Decimal, config: SimulationConfig) -> Decimal:
    """Isolated linear USDT-M bound where position equity reaches maintenance margin.

    Margin posted = notional / exchange_leverage; fees and tiers are ignored (assumption).
    """
    inverse = ONE / config.exchange_leverage
    if direction > ZERO:
        return entry * (ONE - inverse) / (ONE - config.maintenance_margin_rate)
    return entry * (ONE + inverse) / (ONE + config.maintenance_margin_rate)


def size_position(
    equity: Decimal, worst_entry: Decimal, stop: Decimal, config: SimulationConfig
) -> tuple[Decimal, str]:
    """q is contracts; all per-contract costs are USDT. Never round up."""
    equity, worst_entry, stop = map(decimal, (equity, worst_entry, stop))
    if min(equity, worst_entry, stop) <= ZERO or worst_entry == stop:
        return ZERO, "INVALID_RISK_DISTANCE"
    m = config.contract_size
    if config.sizing_mode == "FIXED_CAPITAL":
        available = max(ZERO, equity - config.reserved_capital)
        q = available / (m * worst_entry * (ONE + config.taker_fee))
    else:
        per_contract = m * (
            abs(worst_entry - stop)
            + (worst_entry + stop) * config.taker_fee
            + stop * config.slippage_bps / 10_000
        )
        available = max(ZERO, config.gross_leverage_cap * equity - config.reserved_notional)
        q = min(equity * config.risk_fraction / per_contract, available / (m * worst_entry))
    q = (q / config.quantity_step).to_integral_value(rounding=ROUND_FLOOR) * config.quantity_step
    if q < config.minimum_quantity:
        return ZERO, "MIN_QUANTITY_SKIP"
    if q * m * worst_entry < config.minimum_notional:
        return ZERO, "MIN_NOTIONAL_SKIP"
    return q, "SIZED"


def replay(
    manifest: RunManifest,
    plan: FrozenPlan,
    config: SimulationConfig,
    bars: tuple[Bar, ...],
    marks: tuple[Bar, ...] = (),
    funding: tuple[FundingEvent, ...] = (),
    *,
    history: tuple[Bar, ...] = (),
) -> ReplayResult:
    """Evaluate an already-frozen plan; caller must freeze before loading future data."""
    if plan.manifest_hash != digest(manifest) or plan.known_at_ms != manifest.decision_at_ms:
        raise ValueError("Plan/manifest mismatch")
    if manifest.simulation_config_hash != digest(config):
        raise ValueError("Simulation settings changed after freezing")
    if plan.valid_until_ms > manifest.evaluation_end_ms:
        raise ValueError("Entry deadline exceeds evaluation window")
    if isinstance(plan, SignalPlan) and plan.signal_exit and plan.decision != "NO_TRADE":
        if len(history) < 70 or history[-1].end_ms != manifest.decision_at_ms:
            raise ValueError("Signal exits require a complete frozen history prefix")
        if any(
            b.end_ms > manifest.decision_at_ms
            or b.available_at_ms is None
            or b.available_at_ms > manifest.decision_at_ms
            or b.end_ms - b.start_ms != manifest.execution_interval_ms
            or (i and history[i - 1].end_ms != b.start_ms)
            for i, b in enumerate(history)
        ):
            raise ValueError("Signal history has future data or gaps")
    closed_history = list(history)
    holding_cap_ms = min(plan.hold_ms, config.maximum_holding_ms or plan.hold_ms)
    if holding_cap_ms % manifest.execution_interval_ms:
        raise ValueError("Holding cap must align with execution bars")
    if list(f.timestamp_ms for f in funding) != sorted({f.timestamp_ms for f in funding}):
        raise ValueError("Funding must be ordered and unique")
    if len({b.start_ms for b in marks}) != len(marks):
        raise ValueError("Duplicate mark bar")
    mark_by_time = {b.start_ms: b for b in marks}
    kinds = {s.kind for s in manifest.sources}
    complete = config.funding_complete and "FUNDING" in kinds
    reasons = ["OHLC_MODEL_NOT_LIVE_EXECUTION"]
    ledger: list[LedgerEvent] = []
    quantity = ZERO
    entry = ZERO
    entry_at = 0
    pending = plan.mode == "IMMEDIATE"
    direction = ONE if plan.decision == "LONG" else -ONE
    target = ZERO
    pending_exit_reason: str | None = None
    maximum_favorable_r = ZERO
    notional = margin = liquidation = risk_amount = None

    def result(status: str, reason: str, ending: Decimal | None = None) -> ReplayResult:
        modeled = (ending / manifest.initial_equity - ONE) if ending is not None else None
        result_complete = complete and status not in {"CENSORED", "INCOMPLETE_DATA"}
        modeled_pnl = (ending - manifest.initial_equity) if ending is not None else None
        net_pnl = modeled_pnl if result_complete else None
        opened = bool(quantity) and notional is not None
        closed = opened and status == "CLOSED"
        return ReplayResult(
            manifest.schema_version,
            plan.case_id,
            digest(plan),
            status,
            plan.mode,
            quantity,
            manifest.initial_equity,
            ending,
            modeled,
            modeled if result_complete else None,
            result_complete,
            reason == "MIN_NOTIONAL_SKIP",
            tuple(dict.fromkeys([*reasons, reason])),
            tuple(ledger),
            sizing_mode=config.sizing_mode,
            holding_cap_ms=holding_cap_ms,
            modeled_pnl=modeled_pnl,
            net_pnl=net_pnl,
            notional=notional if opened else None,
            margin=margin if opened else None,
            effective_leverage=notional / manifest.initial_equity if opened else None,
            liquidation_price=liquidation if opened else None,
            risk_amount=risk_amount if opened else None,
            r_multiple=modeled_pnl / risk_amount if closed and modeled_pnl is not None else None,
            net_r_multiple=net_pnl / risk_amount if closed and net_pnl is not None else None,
        )

    def close(price: Decimal, lo: int, hi: int, reason: str) -> ReplayResult:
        nonlocal complete
        price *= ONE - direction * config.slippage_bps / 10_000
        pnl = direction * quantity * config.contract_size * (price - entry)
        fee = abs(quantity * config.contract_size * price) * config.taker_fee
        if pnl - fee <= -margin:
            # Isolated margin: a gap through the liquidation bound loses the posted margin,
            # not more; the venue's liquidation fee/insurance split is not modeled.
            reason, price, pnl, fee = "LIQUIDATED", liquidation, -margin, ZERO
            reasons.append("LIQUIDATION_FEE_NOT_MODELED")
            complete = False
        ledger.append(LedgerEvent(hi, lo, hi, "EXIT_PNL", quantity, price, pnl))
        ledger.append(LedgerEvent(hi, lo, hi, "EXIT_FEE", quantity, price, -fee))
        for event in funding:
            if event.timestamp_ms < entry_at or event.timestamp_ms > hi:
                continue
            if event.timestamp_ms == entry_at or lo <= event.timestamp_ms <= hi:
                # Actual ordering cannot be recovered from these data.
                reasons.append("FUNDING_ORDER_UNCERTAIN")
                complete = False
                continue
            cashflow = -event.rate * direction * quantity * config.contract_size * event.mark_price
            ledger.append(
                LedgerEvent(
                    event.timestamp_ms,
                    event.timestamp_ms,
                    event.timestamp_ms,
                    "FUNDING",
                    quantity,
                    event.mark_price,
                    cashflow,
                )
            )
        ledger.sort(key=lambda event: event.known_at_ms)
        ending = manifest.initial_equity + sum((event.cashflow for event in ledger), ZERO)
        return result("CLOSED", reason, ending)

    if plan.decision == "NO_TRADE":
        # NO_TRADE remains a frozen auditable decision and does not inspect future.
        complete = True
        return result("NO_TRADE", "NO_TRADE", manifest.initial_equity)
    if plan.entry_limit is None or plan.stop_price is None or plan.target_r is None:
        raise ValueError("Incomplete trading plan")
    if direction * (plan.entry_limit - plan.stop_price) <= ZERO:
        raise ValueError("Stop is on wrong side of worst entry")
    if direction * (plan.stop_price - liquidation_price(plan.entry_limit, direction, config)) <= 0:
        # Red line, checked before any future bar: the entry limit is the worst admissible
        # fill, so if the stop clears that liquidation bound it clears every actual fill's.
        complete = True
        return result("REJECTED", "STOP_BEYOND_LIQUIDATION", manifest.initial_equity)
    if plan.stop_reference == "MARK" and "MARK_OHLC" not in kinds:
        return result("INCOMPLETE_DATA", "MARK_SOURCE_MISSING")

    expected_start = manifest.decision_at_ms
    for bar in bars:
        if (
            bar.start_ms != expected_start
            or bar.end_ms - bar.start_ms != manifest.execution_interval_ms
        ):
            return result("INCOMPLETE_DATA", "DATA_GAP_OR_ORDER_ERROR")
        expected_start = bar.end_ms
        closed_history.append(bar)  # consulted for signals only after this bar's close below
        if (
            not quantity
            and isinstance(plan, SignalPlan)
            and plan.entry_cancel_price is not None
            and (
                bar.start_ms < plan.valid_until_ms
                or (pending and bar.start_ms == plan.valid_until_ms)
            )
        ):
            cancel_quote = bar.open if pending else (bar.low if direction > 0 else bar.high)
            invalid = direction * (cancel_quote - plan.entry_cancel_price) <= 0
            if invalid:
                complete = True
                return result("CANCELLED", "SETUP_INVALIDATED", manifest.initial_equity)
        if quantity and plan.stop_reference == "MARK":
            open_mark = mark_by_time.get(bar.start_ms)
            if open_mark is None or open_mark.end_ms != bar.end_ms:
                return result("INCOMPLETE_DATA", "MARK_BAR_MISSING")
            if direction * (open_mark.open - liquidation) <= ZERO:
                return result("INCOMPLETE_DATA", "MARK_LIQUIDATION_PATH_UNCERTAIN")
        if quantity and (pending_exit_reason or bar.start_ms >= manifest.evaluation_end_ms):
            return close(bar.open, bar.start_ms, bar.start_ms, pending_exit_reason or "TIME_EXIT")
        boundary_signal_entry = (
            isinstance(plan, SignalPlan)
            and plan.mode == "CONDITIONAL"
            and pending
            and bar.start_ms == plan.valid_until_ms
        )
        if not quantity and bar.start_ms >= plan.valid_until_ms and not boundary_signal_entry:
            complete = True
            return result("EXPIRED", "ENTRY_EXPIRED", manifest.initial_equity)
        reference = bar
        if plan.stop_reference == "MARK":
            reference = mark_by_time.get(bar.start_ms)
            if reference is None or reference.end_ms != bar.end_ms:
                return result("INCOMPLETE_DATA", "MARK_BAR_MISSING")
        if not quantity and pending:
            entry = bar.open * (ONE + direction * config.slippage_bps / 10_000)
            if direction * (entry - plan.entry_limit) > ZERO:
                complete = True
                return result("REJECTED", "ENTRY_LIMIT_EXCEEDED", manifest.initial_equity)
            if direction * (entry - plan.stop_price) <= ZERO:
                complete = True
                return result("REJECTED", "ENTRY_BEYOND_STOP", manifest.initial_equity)
            if direction * (reference.open - plan.stop_price) <= ZERO:
                complete = True
                return result("REJECTED", "ENTRY_REFERENCE_BEYOND_STOP", manifest.initial_equity)
            sizing_price = entry if config.sizing_mode == "FIXED_CAPITAL" else plan.entry_limit
            quantity, reason = size_position(
                manifest.initial_equity, sizing_price, plan.stop_price, config
            )
            if quantity and config.sizing_mode == "RISK_BUDGET":
                # A short may fill above its lower entry limit; recheck the cap
                # using the actual fill, while never increasing the original size.
                fill_quantity, fill_reason = size_position(
                    manifest.initial_equity, entry, plan.stop_price, config
                )
                quantity = min(quantity, fill_quantity)
                if not quantity:
                    reason = fill_reason
            if not quantity:
                complete = True
                return result("REJECTED", reason, manifest.initial_equity)
            # The minimum notional must also hold at the modeled actual fill.
            if quantity * config.contract_size * entry < config.minimum_notional:
                quantity = ZERO
                complete = True
                return result("REJECTED", "MIN_NOTIONAL_SKIP", manifest.initial_equity)
            notional = quantity * config.contract_size * entry
            margin = notional / config.exchange_leverage
            liquidation = liquidation_price(entry, direction, config)
            risk_amount = quantity * config.contract_size * abs(entry - plan.stop_price)
            entry_at = bar.start_ms
            target = entry + direction * plan.target_r * abs(entry - plan.stop_price)
            if isinstance(plan, SignalPlan) and plan.absolute_target_price is not None:
                target = plan.absolute_target_price
            projected_cost = (
                entry + target
            ) * config.taker_fee + target * config.slippage_bps / 10_000
            if target <= ZERO or abs(target - entry) <= projected_cost:
                quantity = ZERO
                complete = True
                return result("REJECTED", "COST_OR_TARGET_REJECTED", manifest.initial_equity)
            if isinstance(plan, SignalPlan) and (
                direction * (target - entry) / abs(entry - plan.stop_price) < plan.minimum_target_r
                or direction * (target - entry) < plan.minimum_cost_multiple * projected_cost
            ):
                quantity = ZERO
                complete = True
                return result("REJECTED", "TARGET_REWARD_OR_COST_GATE", manifest.initial_equity)
            fee = quantity * config.contract_size * entry * config.taker_fee
            ledger.append(
                LedgerEvent(entry_at, entry_at, entry_at, "ENTRY_FEE", quantity, entry, -fee)
            )

        if quantity and plan.stop_reference == "MARK":
            liquidation_hit = (
                reference.low <= liquidation if direction > ZERO else reference.high >= liquidation
            )
            if liquidation_hit:
                # OHLC cannot establish whether a stop, liquidation, or target
                # executed first, nor the liquidation fill/fees.
                return result("INCOMPLETE_DATA", "MARK_LIQUIDATION_PATH_UNCERTAIN")

        stop_hit = (
            reference.low <= plan.stop_price
            if direction > ZERO
            else reference.high >= plan.stop_price
        )
        if not quantity:
            if stop_hit:
                complete = True
                return result("CANCELLED", "INVALIDATED_BEFORE_TRIGGER", manifest.initial_equity)
            if bar.end_ms < plan.valid_until_ms or (
                isinstance(plan, SignalPlan) and bar.end_ms == plan.valid_until_ms
            ):
                if plan.trigger == "CLOSE_ABOVE":
                    pending = bar.close > plan.trigger_price
                elif plan.trigger == "CLOSE_BELOW":
                    pending = bar.close < plan.trigger_price
            continue

        target_hit = bar.high >= target if direction > ZERO else bar.low <= target
        if stop_hit:
            if target_hit:
                reasons.append("PATH_UNCERTAIN_STOP_FIRST")
            gap = (
                reference.open <= plan.stop_price
                if direction > ZERO
                else reference.open >= plan.stop_price
            )
            if gap:
                return close(bar.open, bar.start_ms, bar.start_ms, "STOP_GAP")
            if plan.stop_reference == "MARK":
                reasons.append("CROSS_PRICE_PATH_UNCERTAIN_WORST_BAR_FILL")
                price = bar.low if direction > ZERO else bar.high
            else:
                price = plan.stop_price
            return close(price, bar.start_ms, bar.end_ms, "STOP")
        if target_hit:
            return close(target, bar.start_ms, bar.end_ms, "TARGET")
        if isinstance(plan, SignalPlan) and plan.signal_exit:
            if bar.available_at_ms is None or bar.available_at_ms > bar.end_ms:
                return result("INCOMPLETE_DATA", "RULE_DATA_UNAVAILABLE")
            if exit_signal_met(plan, tuple(closed_history)):
                pending_exit_reason = "EXIT_RULE_MET:ADX30_BB20_OUTSIDE"
                continue
        favorable = bar.high - entry if direction > ZERO else entry - bar.low
        maximum_favorable_r = max(maximum_favorable_r, favorable / abs(entry - plan.stop_price))
        if (
            plan.failure_close_price is not None
            and direction * (bar.close - plan.failure_close_price) < ZERO
        ):
            pending_exit_reason = "STRUCTURE_FAILED"
        elif (
            plan.stagnation_ms is not None
            and bar.end_ms - entry_at >= plan.stagnation_ms
            and maximum_favorable_r < plan.stagnation_min_r
        ):
            pending_exit_reason = "NO_FOLLOW_THROUGH"
        elif bar.end_ms - entry_at >= holding_cap_ms:
            pending_exit_reason = (
                "HOLDING_CAP" if config.maximum_holding_ms is not None else "TIME_EXIT"
            )
    return result("CENSORED", "INSUFFICIENT_FUTURE_OR_EXIT_QUOTE")
