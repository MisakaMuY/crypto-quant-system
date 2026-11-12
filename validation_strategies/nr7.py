"""STR-023 reparameterized 5m research hypothesis: NR7 compression breakout.

A completed bar whose range is the narrowest of the last ``lookback`` bars is a
compression bar; a subsequent close beyond its high/low is a directional
resolution, filtered by relative volume. Conservative stop beyond the opposite
side of the compression range. No fitted weights; research only.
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
        "lookback": 7,
        "atr_period": 14,
        "rvol_period": 20,
        "rvol_min": "1.2",
        "entry_buffer_atr": "0.25",
        "stop_atr": "0.5",
        "target_r": "1.5",
        "minimum_cost_multiple": "3",
        "holding_bars": 6,
        "cooldown_bars": 4,
    }
)


def _relative_volume(history: tuple[Bar, ...], period: int) -> Decimal | None:
    current = history[-1].volume
    prior = [b.volume for b in history[-(period + 1) : -1]]
    if current is None or any(v is None for v in prior):
        return None
    average = sum(prior, Decimal(0)) / len(prior)
    return current / average if average > 0 else None


class Nr7BreakoutPlugin:
    spec = PluginSpec("STR023_NR7_BREAKOUT_5M_RESEARCH", "0.1.0", STEP, 30, True, ("IMMEDIATE",))

    def analyze(self, history: tuple[Bar, ...], context: StrategyContext) -> SignalPlan:
        p, m = context.parameters, context.manifest
        expected = dict(PARAMETERS)
        expected["side_policy"] = p.get("side_policy")
        if dict(p) != expected or p.get("side_policy") not in {"AUTO", "LONG", "SHORT"}:
            raise ValueError("Freeze the exact STR023 5m research parameters")
        if len(history) < self.spec.minimum_history_bars:
            raise ValueError("NR7 warmup missing")

        def make(reason, side="NO_TRADE", entry=None, stop=None, target=None):
            active = side != "NO_TRADE"
            return SignalPlan(
                case_id=f"{m.run_id}:STR023",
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

        lookback = p["lookback"]
        candidate = history[-2]
        prior = history[-(lookback + 1) : -2]  # the lookback-1 bars before the candidate
        if len(prior) != lookback - 1:
            return make("COMPRESSION_HISTORY_INSUFFICIENT")
        candidate_range = candidate.high - candidate.low
        if candidate_range <= 0 or any(candidate_range >= b.high - b.low for b in prior):
            return make("NR7_COMPRESSION_NOT_CONFIRMED")

        rvol = _relative_volume(history, p["rvol_period"])
        if rvol is None:
            return make("RELATIVE_VOLUME_UNKNOWN")
        if rvol < Decimal(p["rvol_min"]):
            return make("RELATIVE_VOLUME_NOT_CONFIRMED")

        current = history[-1]
        if current.close > candidate.high:
            side, direction = "LONG", Decimal(1)
        elif current.close < candidate.low:
            side, direction = "SHORT", Decimal(-1)
        else:
            return make("BREAKOUT_NOT_CONFIRMED")
        if p["side_policy"] not in {"AUTO", side}:
            return make("SIDE_POLICY_NOT_PASSED")

        stop = (
            candidate.low - Decimal(p["stop_atr"]) * a
            if side == "LONG"
            else candidate.high + Decimal(p["stop_atr"]) * a
        )
        entry = current.close + direction * Decimal(p["entry_buffer_atr"]) * a
        target = entry + direction * Decimal(p["target_r"]) * abs(entry - stop)
        if min(entry, stop, target) <= 0 or direction * (entry - stop) <= 0:
            return make("INVALID_PRICE_LEVEL")
        # Target is derived from target_r, so reward is exact by construction; the
        # SignalPlan guard keeps it on the profit side without division rounding.
        return make("NR7_VOLUME_BREAKOUT", side, entry, stop, target)
