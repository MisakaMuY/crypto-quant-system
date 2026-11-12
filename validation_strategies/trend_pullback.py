"""STR-004 reparameterized 5m research hypothesis: trend pullback continuation.

In an established trend (close on the right side of the slow EMA), a limited
pullback that touches the fast EMA and then reclaims it is a continuation
entry. Stop beyond the pullback extreme; target is derived from target_r.
"""

from decimal import Decimal
from types import MappingProxyType

from validation_core.contracts import Bar, digest
from validation_core.plugins import PluginSpec, StrategyContext
from validation_core.signal_plan import SignalPlan
from validation_strategies.p01 import atr_adx

STEP = 300_000
PARAMETERS = MappingProxyType(
    {
        "side_policy": "AUTO",
        "ema_fast": 20,
        "ema_slow": 50,
        "atr_period": 14,
        "touch_atr": "0.25",
        "entry_buffer_atr": "0.25",
        "stop_atr": "0.5",
        "target_r": "2",
        "minimum_cost_multiple": "3",
        "holding_bars": 12,
        "cooldown_bars": 4,
        "pullback_bars": 8,
    }
)


def ema_series(history: tuple[Bar, ...], period: int) -> list[Decimal]:
    if len(history) < period:
        raise ValueError("EMA warmup missing")
    seed = sum(b.close for b in history[:period]) / period
    values = [seed]
    alpha = Decimal(2) / (period + 1)
    for bar in history[period:]:
        seed += alpha * (bar.close - seed)
        values.append(seed)
    return values


class TrendPullbackPlugin:
    spec = PluginSpec("STR004_TREND_PULLBACK_5M_RESEARCH", "0.1.0", STEP, 60, True, ("IMMEDIATE",))

    def analyze(self, history: tuple[Bar, ...], context: StrategyContext) -> SignalPlan:
        p, m = context.parameters, context.manifest
        expected = dict(PARAMETERS)
        expected["side_policy"] = p.get("side_policy")
        if dict(p) != expected or p.get("side_policy") not in {"AUTO", "LONG", "SHORT"}:
            raise ValueError("Freeze the exact STR004 5m research parameters")
        if len(history) < self.spec.minimum_history_bars:
            raise ValueError("Trend pullback warmup missing")

        def make(reason, side="NO_TRADE", entry=None, stop=None, target=None):
            active = side != "NO_TRADE"
            return SignalPlan(
                case_id=f"{m.run_id}:STR004",
                manifest_hash=digest(m),
                strategy_id=self.spec.strategy_id,
                strategy_version=self.spec.strategy_version,
                parameter_set_id=context.parameter_set_id,
                known_at_ms=m.decision_at_ms,
                mode="IMMEDIATE",
                decision=side,
                reason_codes=(reason, "REPARAMETERIZED_5M_HYPOTHESIS")
                + (("SHORT_MIRROR_HYPOTHESIS",) if side == "SHORT" else ()),
                valid_until_ms=m.decision_at_ms + STEP,
                hold_ms=p["holding_bars"] * STEP,
                entry_limit=entry,
                stop_price=stop,
                stop_reference="MARK",
                target_r=Decimal(p["target_r"]) if active else None,
                trigger=None,
                trigger_price=None,
                absolute_target_price=target,
                minimum_target_r=str(p["target_r"]),
                minimum_cost_multiple=str(p["minimum_cost_multiple"]),
                signal_exit=None,
            )

        if (
            context.last_exit_at_ms is not None
            and m.decision_at_ms - context.last_exit_at_ms < p["cooldown_bars"] * STEP
        ):
            return make("COOLDOWN_ACTIVE")
        atr, _ = atr_adx(history, p["atr_period"])
        a = atr[-1]
        if a is None or a <= 0:
            return make("INDICATOR_UNKNOWN")

        fast = ema_series(history, p["ema_fast"])[-1]
        slow = ema_series(history, p["ema_slow"])[-1]
        current = history[-1]
        if current.close > slow:
            side, direction = "LONG", Decimal(1)
        elif current.close < slow:
            side, direction = "SHORT", Decimal(-1)
        else:
            return make("TREND_NOT_ESTABLISHED")
        if p["side_policy"] not in {"AUTO", side}:
            return make("SIDE_POLICY_NOT_PASSED")

        pullback = history[-p["pullback_bars"] :]
        if side == "LONG":
            touched = min(b.low for b in pullback) <= fast + Decimal(p["touch_atr"]) * a
            resumed = current.close > fast
        else:
            touched = max(b.high for b in pullback) >= fast - Decimal(p["touch_atr"]) * a
            resumed = current.close < fast
        if not touched:
            return make("PULLBACK_NOT_CONFIRMED")
        if not resumed:
            return make("RESUMPTION_NOT_CONFIRMED")

        if side == "LONG":
            stop = min(b.low for b in pullback) - Decimal(p["stop_atr"]) * a
        else:
            stop = max(b.high for b in pullback) + Decimal(p["stop_atr"]) * a
        entry = current.close + direction * Decimal(p["entry_buffer_atr"]) * a
        target = entry + direction * Decimal(p["target_r"]) * abs(entry - stop)
        if min(entry, stop, target) <= 0 or direction * (entry - stop) <= 0:
            return make("INVALID_PRICE_LEVEL")
        return make("TREND_PULLBACK_RESUMPTION", side, entry, stop, target)
