"""STR-005 reparameterized 5m research hypothesis: breakout pullback confirmation.

A frozen prior high is broken by a close, then price pulls back to the broken
level (old resistance acting as support) and reclaims it. Stop sits beyond the
broken level. No fitted weights; research only.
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
        "channel_bars": 20,
        "lookback": 12,
        "atr_period": 14,
        "pullback_atr": "0.25",
        "entry_buffer_atr": "0.25",
        "stop_atr": "0.5",
        "target_r": "2",
        "minimum_cost_multiple": "3",
        "holding_bars": 12,
        "cooldown_bars": 4,
    }
)


class BreakoutPullbackPlugin:
    spec = PluginSpec(
        "STR005_BREAKOUT_PULLBACK_5M_RESEARCH", "0.1.0", STEP, 40, True, ("IMMEDIATE",)
    )

    def analyze(self, history: tuple[Bar, ...], context: StrategyContext) -> SignalPlan:
        p, m = context.parameters, context.manifest
        expected = dict(PARAMETERS)
        expected["side_policy"] = p.get("side_policy")
        if dict(p) != expected or p.get("side_policy") not in {"AUTO", "LONG", "SHORT"}:
            raise ValueError("Freeze the exact STR005 5m research parameters")
        if len(history) < self.spec.minimum_history_bars:
            raise ValueError("Breakout pullback warmup missing")

        def make(reason, side="NO_TRADE", entry=None, stop=None, target=None):
            active = side != "NO_TRADE"
            return SignalPlan(
                case_id=f"{m.run_id}:STR005",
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

        channel = history[-(p["channel_bars"] + p["lookback"]) : -p["lookback"]]
        if len(channel) != p["channel_bars"]:
            return make("CHANNEL_HISTORY_INSUFFICIENT")
        recent = history[-p["lookback"] :]
        current = history[-1]

        if recent[0].close > max(b.high for b in channel):
            side, direction = "LONG", Decimal(1)
        elif recent[0].close < min(b.low for b in channel):
            side, direction = "SHORT", Decimal(-1)
        else:
            return make("BREAKOUT_NOT_CONFIRMED")
        if p["side_policy"] not in {"AUTO", side}:
            return make("SIDE_POLICY_NOT_PASSED")

        if side == "LONG":
            level = max(b.high for b in channel)
            pulled_back = min(b.low for b in recent) <= level + Decimal(p["pullback_atr"]) * a
            reclaimed = current.close > level
            stop = level - Decimal(p["stop_atr"]) * a
        else:
            level = min(b.low for b in channel)
            pulled_back = max(b.high for b in recent) >= level - Decimal(p["pullback_atr"]) * a
            reclaimed = current.close < level
            stop = level + Decimal(p["stop_atr"]) * a
        if not pulled_back:
            return make("PULLBACK_NOT_CONFIRMED")
        if not reclaimed:
            return make("RECLAIM_NOT_CONFIRMED")

        entry = current.close + direction * Decimal(p["entry_buffer_atr"]) * a
        target = entry + direction * Decimal(p["target_r"]) * abs(entry - stop)
        if min(entry, stop, target) <= 0 or direction * (entry - stop) <= 0:
            return make("INVALID_PRICE_LEVEL")
        return make("BREAKOUT_PULLBACK_RECLAIM", side, entry, stop, target)
