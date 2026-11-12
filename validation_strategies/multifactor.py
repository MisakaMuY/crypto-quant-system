"""Frozen STR001/002/036 short-horizon research composition; no fitted weights."""

import json
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType

from validation_core.contracts import digest
from validation_core.plugins import PluginSpec
from validation_core.signal_plan import SignalPlan
from validation_strategies.p01 import atr_adx

STEP = 300_000
HYPOTHESIS = (
    Path(__file__).resolve().parents[1]
    / "docs/research/S1/hypotheses/STR036-short-horizon-v0.1.0.json"
)
PARAMETERS = MappingProxyType(json.loads(HYPOTHESIS.read_bytes())["parameters"])


def ema(history, period):
    value = sum(b.close for b in history[:period]) / period
    for bar in history[period:]:
        value += Decimal(2) / (period + 1) * (bar.close - value)
    return value


def factor_observations(history):
    if len(history) < 70:
        raise ValueError("Short-horizon factors require 70 closed bars")
    atr, _ = atr_adx(history)
    a = atr[-1]
    if a is None or a <= 0:
        return None
    trend = (ema(history, 6) - ema(history, 20)) / a
    momentum = (history[-1].close - history[-4].close) / a

    def clip(value):
        return min(Decimal(1), max(Decimal(-1), value))

    score = (clip(trend) + clip(momentum)) / 2
    volume = history[-1].volume
    prior = [b.volume for b in history[-21:-1]]
    ratio = (
        None
        if volume is None or any(v is None for v in prior)
        else (volume / (sum(prior) / 20) if sum(prior) > 0 else None)
    )
    return {
        "atr": a,
        "atr_fraction": a / history[-1].close,
        "ema_atr": trend,
        "momentum_atr": momentum,
        "score": score,
        "volume": volume,
        "volume_ratio": ratio,
    }


class ShortHorizonMultifactorPlugin:
    spec = PluginSpec("STR036_SHORT_HORIZON_5M_RESEARCH", "0.1.0", STEP, 70, True, ("IMMEDIATE",))
    diagnostics = staticmethod(factor_observations)

    def analyze(self, history, context):
        if (
            sha256(HYPOTHESIS.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            != "025d0a51ab45495746fc6194df1c347d00def781c950e9f03e205625fddb30b9"
        ):
            raise ValueError("Frozen multifactor hypothesis changed")
        if dict(context.parameters) != dict(PARAMETERS):
            raise ValueError("Freeze the exact short-horizon hypothesis parameters")
        p, m = context.parameters, context.manifest

        def make(reason, side="NO_TRADE", entry=None, stop=None):
            active = side != "NO_TRADE"
            return SignalPlan(
                case_id=m.run_id + ":STR036",
                manifest_hash=digest(m),
                strategy_id=self.spec.strategy_id,
                strategy_version=self.spec.strategy_version,
                parameter_set_id=context.parameter_set_id,
                known_at_ms=m.decision_at_ms,
                mode="IMMEDIATE",
                decision=side,
                reason_codes=(reason, "FIXED_WEIGHT_RESEARCH_HYPOTHESIS"),
                valid_until_ms=m.decision_at_ms + STEP,
                hold_ms=3 * STEP,
                entry_limit=entry,
                stop_price=stop,
                stop_reference="MARK",
                target_r=Decimal(p["target_r"]) if active else None,
                trigger=None,
                trigger_price=None,
                stagnation_ms=2 * STEP if active else None,
                stagnation_min_r=Decimal(p["stagnation_min_r"]) if active else None,
                minimum_target_r=Decimal(p["target_r"]),
                minimum_cost_multiple=Decimal(p["minimum_cost_multiple"]),
                signal_exit="MULTIFACTOR_DIRECTION_FLIP" if active else None,
            )

        f = factor_observations(history)
        if f is None:
            return make("MULTIFACTOR_ATR_UNAVAILABLE")
        if (
            f["volume_ratio"] is None
            or f["volume"] <= 0
            or f["volume_ratio"] < Decimal(p["volume_ratio_min"])
        ):
            return make("MULTIFACTOR_ACTIVITY_NOT_CONFIRMED")
        if (
            not Decimal(p["atr_fraction_min"])
            <= f["atr_fraction"]
            <= Decimal(p["atr_fraction_max"])
        ):
            return make("MULTIFACTOR_VOLATILITY_OUTSIDE_RESEARCH_RANGE")
        if f["ema_atr"] * f["momentum_atr"] <= 0 or abs(f["score"]) < Decimal(p["score_min"]):
            return make("MULTIFACTOR_DIRECTION_NOT_CONFIRMED")
        direction = Decimal(1) if f["score"] > 0 else Decimal(-1)
        side = "LONG" if direction > 0 else "SHORT"
        entry = history[-1].close + direction * Decimal(p["entry_buffer_atr"]) * f["atr"]
        stop = history[-1].close - direction * Decimal(p["stop_atr"]) * f["atr"]
        if min(entry, stop) <= 0:
            return make("MULTIFACTOR_PRICE_INVALID")
        modeled_cost = entry * (
            2 * Decimal(p["assumed_taker_fee"]) + 2 * Decimal(p["assumed_slippage_bps"]) / 10000
        )
        if (
            Decimal(p["target_r"]) * abs(entry - stop)
            < Decimal(p["minimum_cost_multiple"]) * modeled_cost
        ):
            return make("MULTIFACTOR_REWARD_BELOW_MODELED_COST")
        return make("MULTIFACTOR_DIRECTION_CONFIRMED", side, entry, stop)
