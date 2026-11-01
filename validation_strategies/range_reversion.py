"""STR-011 reparameterized 5m research hypothesis; not the native 1h control."""

from decimal import Decimal
from types import MappingProxyType

from validation_core.contracts import Bar, digest
from validation_core.plugins import PluginSpec, StrategyContext
from validation_core.signal_plan import SignalPlan, bands
from validation_strategies.p01 import atr_adx

STEP = 300_000
PARAMETERS = MappingProxyType(
    {
        "side_policy": "AUTO",
        "bb_period": 20,
        "bb_width": "2",
        "atr_period": 14,
        "adx_period": 14,
        "adx_max": "20",
        "ema_period": 50,
        "ema_slope_bars": 20,
        "ema_slope_atr_max": "0.5",
        "stop_atr": "0.5",
        "entry_buffer_atr": "0.25",
        "minimum_target_r": "1.2",
        "minimum_cost_multiple": "3",
        "holding_bars": 8,
        "cooldown_bars": 5,
        "exit_rule": "ADX30_BB20_OUTSIDE",
    }
)


def ema_delta(history: tuple[Bar, ...]) -> Decimal:
    if len(history) < 70:
        raise ValueError("EMA50/20 needs 70 warmup bars")
    ema = sum(b.close for b in history[:50]) / 50
    values = [ema]
    for bar in history[50:]:
        ema += Decimal(2) / 51 * (bar.close - ema)
        values.append(ema)
    return values[-1] - values[-21]


class RangeReversionPlugin:
    spec = PluginSpec("STR011_RANGE_5M_RESEARCH", "0.1.0", STEP, 70, True, ("IMMEDIATE",))

    def analyze(self, history: tuple[Bar, ...], context: StrategyContext) -> SignalPlan:
        p, m = context.parameters, context.manifest
        expected = dict(PARAMETERS)
        expected["side_policy"] = p.get("side_policy")
        if dict(p) != expected or p.get("side_policy") not in {"AUTO", "LONG", "SHORT"}:
            raise ValueError("Freeze the exact STR011 5m research parameters")
        if len(history) < 70:
            raise ValueError("Range strategy warmup missing")

        def make(reason, side="NO_TRADE", entry=None, stop=None, target=None):
            active = side != "NO_TRADE"
            return SignalPlan(
                case_id=f"{m.run_id}:STR011",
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
                hold_ms=8 * STEP,
                entry_limit=entry,
                stop_price=stop,
                stop_reference="MARK",
                target_r=abs(target - entry) / abs(entry - stop) if active else None,
                trigger=None,
                trigger_price=None,
                absolute_target_price=target,
                minimum_target_r="1.2",
                minimum_cost_multiple="3",
                signal_exit="ADX30_BB20_OUTSIDE" if active else None,
            )

        if (
            context.last_exit_at_ms is not None
            and m.decision_at_ms - context.last_exit_at_ms < 5 * STEP
        ):
            return make("COOLDOWN_ACTIVE")
        atr, adx = atr_adx(history)
        a = atr[-1]
        if a is None or a <= 0 or adx[-1] is None:
            return make("INDICATOR_UNKNOWN")
        if adx[-1] >= 20 or abs(ema_delta(history)) >= Decimal("0.5") * a:
            return make("RANGE_GATE_NOT_PASSED")
        mean, lower, upper = bands(history)
        _, previous_lower, previous_upper = bands(history[:-1])
        previous, current = history[-2], history[-1]
        if previous.close < previous_lower and lower < current.close < mean:
            side, direction = "LONG", Decimal(1)
        elif previous.close > previous_upper and mean < current.close < upper:
            side, direction = "SHORT", Decimal(-1)
        else:
            return make("BAND_REENTRY_NOT_CONFIRMED")
        if p["side_policy"] not in {"AUTO", side}:
            return make("SIDE_POLICY_NOT_PASSED")
        stop = (
            min(b.low for b in history[-3:]) - Decimal("0.5") * a
            if side == "LONG"
            else max(b.high for b in history[-3:]) + Decimal("0.5") * a
        )
        entry = current.close + direction * Decimal("0.25") * a
        if min(entry, stop, mean) <= 0 or direction * (entry - stop) <= 0:
            return make("INVALID_PRICE_LEVEL")
        if direction * (mean - entry) / abs(entry - stop) < Decimal("1.2"):
            return make("INSUFFICIENT_FROZEN_REWARD")
        return make("BAND_REENTRY", side, entry, stop, mean)
