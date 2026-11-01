"""STR-017 15m false-break research, using only completed UTC sessions/hours."""

from decimal import Decimal
from types import MappingProxyType

from validation_core.contracts import Bar, digest
from validation_core.plugins import PluginSpec, StrategyContext
from validation_core.signal_plan import SignalPlan
from validation_strategies.p01 import atr_adx

STEP, HOUR, DAY = 900_000, 3_600_000, 86_400_000
PARAMETERS = MappingProxyType(
    {
        "side_policy": "AUTO",
        "atr_period": 14,
        "hourly_adx_period": 14,
        "hourly_adx_max": "25",
        "break_depth_atr_min": "0.1",
        "break_depth_atr_max": "1",
        "reclaim_atr": "0.05",
        "stop_buffer_atr": "0.1",
        "entry_buffer_atr": "0.25",
        "armed_bars": 3,
        "holding_bars": 12,
        "target_r": "2",
        "cooldown_bars": 5,
        "minimum_quote_turnover_proxy": "1000000",
    }
)


def completed_hours(history: tuple[Bar, ...]) -> tuple[Bar, ...]:
    groups = {}
    for bar in history:
        groups.setdefault(bar.start_ms // HOUR * HOUR, []).append(bar)
    result = []
    for start, group in sorted(groups.items()):
        if [b.start_ms for b in group] != [start + i * STEP for i in range(4)]:
            continue
        result.append(
            Bar(
                start,
                start + HOUR,
                group[0].open,
                max(b.high for b in group),
                min(b.low for b in group),
                group[-1].close,
                sum(b.volume for b in group),
                start + HOUR,
            )
        )
    return tuple(result)


class FalseBreakPlugin:
    spec = PluginSpec("STR017_FALSE_BREAK_15M_RESEARCH", "0.1.0", STEP, 196, True, ("CONDITIONAL",))

    def analyze(self, history: tuple[Bar, ...], context: StrategyContext) -> SignalPlan:
        p, m = context.parameters, context.manifest
        expected = dict(PARAMETERS)
        expected["side_policy"] = p.get("side_policy")
        if dict(p) != expected or p.get("side_policy") not in {"AUTO", "LONG", "SHORT"}:
            raise ValueError("Freeze the exact STR017 15m research parameters")
        if len(history) < 196:
            raise ValueError("STR017 warmup missing")

        def make(
            reason, side="NO_TRADE", entry=None, stop=None, trigger=None, boundary=None, cancel=None
        ):
            active = side != "NO_TRADE"
            return SignalPlan(
                case_id=f"{m.run_id}:STR017",
                manifest_hash=digest(m),
                strategy_id=self.spec.strategy_id,
                strategy_version=self.spec.strategy_version,
                parameter_set_id=context.parameter_set_id,
                known_at_ms=m.decision_at_ms,
                mode="CONDITIONAL",
                decision=side,
                reason_codes=(reason, "LIQUIDITY_PROXY_AND_COOLDOWN_HYPOTHESES")
                + (("SHORT_MIRROR_HYPOTHESIS",) if side == "SHORT" else ()),
                valid_until_ms=m.decision_at_ms + 3 * STEP,
                hold_ms=12 * STEP,
                entry_limit=entry,
                stop_price=stop,
                stop_reference="MARK",
                target_r="2" if active else None,
                trigger=("CLOSE_ABOVE" if side == "LONG" else "CLOSE_BELOW") if active else None,
                trigger_price=trigger,
                failure_close_price=boundary,
                entry_cancel_price=cancel,
                minimum_target_r="1.2",
                minimum_cost_multiple="1",
            )

        if (
            context.last_exit_at_ms is not None
            and m.decision_at_ms - context.last_exit_at_ms < 5 * STEP
        ):
            return make("COOLDOWN_ACTIVE")
        current = history[-1]
        day_start = current.start_ms // DAY * DAY
        yesterday = [b for b in history if day_start - DAY <= b.start_ms < day_start]
        if len(yesterday) != 96:
            return make("YESTERDAY_SESSION_UNKNOWN")
        hours = completed_hours(history)
        _, adx = atr_adx(hours)
        if not adx or adx[-1] is None:
            return make("HOURLY_ADX_UNKNOWN")
        if adx[-1] >= 25:
            return make("HOURLY_TREND_GATE_NOT_PASSED")
        if any(b.volume is None for b in history[-96:]):
            return make("LIQUIDITY_UNKNOWN")
        turnover = sum(b.close * b.volume for b in history[-96:])
        if turnover < Decimal("1000000"):
            return make("LIQUIDITY_PROXY_NOT_PASSED")
        atr, _ = atr_adx(history[:-1])
        a = atr[-1]
        if a is None or a <= 0:
            return make("ATR_UNKNOWN")
        low, high = min(b.low for b in yesterday), max(b.high for b in yesterday)
        long = (
            current.low < low - Decimal(".1") * a
            and current.close > low + Decimal(".05") * a
            and low - current.low <= a
        )
        short = (
            current.high > high + Decimal(".1") * a
            and current.close < high - Decimal(".05") * a
            and current.high - high <= a
        )
        if long == short:
            return make("FALSE_BREAK_NOT_CONFIRMED" if not long else "AMBIGUOUS_DIRECTION")
        side, direction = ("LONG", Decimal(1)) if long else ("SHORT", Decimal(-1))
        if p["side_policy"] not in {"AUTO", side}:
            return make("SIDE_POLICY_NOT_PASSED")
        trigger = current.high if long else current.low
        cancel = current.low if long else current.high
        entry = trigger + direction * Decimal(".25") * a
        stop = cancel - direction * Decimal(".1") * a
        if min(entry, stop, trigger) <= 0:
            return make("INVALID_PRICE_LEVEL")
        return make(
            "FALSE_BREAK_RECLAIM", side, entry, stop, trigger, low if long else high, cancel
        )
