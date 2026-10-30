"""Versioned 5m two-sided P01 research rules; all levels are frozen at T."""

from decimal import Decimal
from types import MappingProxyType

from validation_core.contracts import Bar, FrozenPlan, decimal, digest
from validation_core.plugins import PluginSpec, StrategyContext
from validation_strategies.p01 import DAY_MS, DEFAULT_PARAMETERS, atr_adx

DUAL_PARAMETERS = MappingProxyType(
    {
        **DEFAULT_PARAMETERS,
        "mode": "IMMEDIATE",
        "side_policy": "AUTO",
        "conditional_deadline_ms": 3_600_000,
        "setup_distance_atr": "1",
    }
)
STEP = 300_000


def validate_parameters(p):
    if set(p) != set(DUAL_PARAMETERS):
        raise ValueError("Freeze every dual P01 parameter")
    if p["mode"] not in {"IMMEDIATE", "CONDITIONAL"} or p["side_policy"] not in {
        "AUTO",
        "LONG",
        "SHORT",
    }:
        raise ValueError("Unknown P01 mode/side policy")
    for key, default in DUAL_PARAMETERS.items():
        if type(default) is int:
            if type(p[key]) is not int or p[key] < 0 or (default > 0 and p[key] == 0):
                raise ValueError("Invalid P01 integer parameter")
        elif key not in {"mode", "side_policy"} and isinstance(default, str):
            if not isinstance(p[key], str) or decimal(p[key]) <= 0:
                raise ValueError("P01 numeric parameters must be positive decimal strings")
    if tuple(
        p[x] for x in ("channel_bars", "atr_period", "adx_period", "sma_period", "rvol_days")
    ) != (20, 14, 14, 20, 20):
        raise ValueError("P01 dual v1 fixes indicator periods")
    if p["macro_filter_enabled"] is not False or p["macro_pause_ms"] != 0:
        raise ValueError("Dual v1 has no macro data adapter; filter must remain disabled")
    if p["stagnation_ms"] > p["hold_ms"] or any(
        p[x] % STEP
        for x in (
            "hold_ms",
            "stagnation_ms",
            "entry_deadline_ms",
            "conditional_deadline_ms",
            "cooldown_ms",
        )
    ):
        raise ValueError("P01 time limits must align with 5m and holding limits")


def relative_volume(by_start: dict, current: Bar) -> Decimal | None:
    """Current volume over the 20 prior UTC days' same 5m slot; None if any sample is missing.

    Shared by analyze() and the batch scan prefilter so both use one definition.
    """
    day, slot = divmod(current.start_ms, DAY_MS)
    samples = [by_start.get((day - back) * DAY_MS + slot) for back in range(1, 21)]
    if any(x is None or x.volume is None for x in samples):
        return None
    average = sum(x.volume for x in samples) / 20
    if average <= 0 or current.volume is None:
        return None
    return current.volume / average


class P01DualPlugin:
    spec = PluginSpec("P01_DUAL_5M", "1.0.0", STEP, 21 * 288, True, ("IMMEDIATE", "CONDITIONAL"))

    def analyze(self, history: tuple[Bar, ...], context: StrategyContext) -> FrozenPlan:
        p, m = context.parameters, context.manifest
        validate_parameters(p)
        if len(history) < self.spec.minimum_history_bars:
            raise ValueError("P01 dual requires 21 days of final 5m history")
        deadline = (
            p["entry_deadline_ms"] if p["mode"] == "IMMEDIATE" else p["conditional_deadline_ms"]
        )
        if m.evaluation_end_ms < m.decision_at_ms + deadline + p["hold_ms"]:
            raise ValueError("Evaluation must cover entry deadline plus full holding horizon")

        def make(reason, side="NO_TRADE", entry=None, stop=None, trigger=None, failure=None):
            active = side != "NO_TRADE"
            return FrozenPlan(
                f"{m.run_id}:P01_DUAL",
                digest(m),
                self.spec.strategy_id,
                self.spec.strategy_version,
                context.parameter_set_id,
                m.decision_at_ms,
                p["mode"],
                side,
                (reason,),
                m.decision_at_ms + deadline,
                p["hold_ms"],
                entry,
                stop,
                "MARK",
                decimal(p["target_r"]) if active else None,
                ("CLOSE_ABOVE" if side == "LONG" else "CLOSE_BELOW")
                if active and p["mode"] == "CONDITIONAL"
                else None,
                trigger,
                failure_close_price=failure,
                stagnation_ms=p["stagnation_ms"] if active else None,
                stagnation_min_r=decimal(p["stagnation_min_r"]) if active else None,
            )

        if context.last_exit_at_ms is not None and (
            m.decision_at_ms - context.last_exit_at_ms < p["cooldown_ms"]
        ):
            return make("COOLDOWN_ACTIVE")
        current = history[-1]
        atr, adx = atr_adx(history)
        a = atr[-2]
        if a is None or a <= 0:
            return make("ATR_UNAVAILABLE")
        sma = sum(x.close for x in history[-20:]) / 20
        if adx[-1] is None or adx[-1] < decimal(p["adx_min"]) or current.close == sma:
            return make("TREND_GATE_NOT_PASSED")
        side = "LONG" if current.close > sma else "SHORT"
        if p["side_policy"] not in {"AUTO", side}:
            return make("SIDE_POLICY_NOT_PASSED")
        d = Decimal(1) if side == "LONG" else Decimal(-1)
        rvol = relative_volume({x.start_ms: x for x in history}, current)
        if rvol is None:
            return make("RVOL_BASELINE_UNAVAILABLE")
        if rvol < decimal(p["rvol_min"]):
            return make("RELATIVE_VOLUME_NOT_CONFIRMED")
        boundary = (
            max(x.high for x in history[-21:-1])
            if side == "LONG"
            else min(x.low for x in history[-21:-1])
        )
        trigger = boundary + d * decimal(p["breakout_buffer_atr"]) * a
        if current.high - current.low > decimal(p["max_bar_range_atr"]) * a:
            return make("BREAKOUT_OVEREXTENDED")
        if p["mode"] == "IMMEDIATE":
            if d * (current.close - trigger) <= 0:
                return make("BREAKOUT_NOT_CONFIRMED")
            if d * (current.close - boundary) > decimal(p["max_extension_atr"]) * a:
                return make("BREAKOUT_OVEREXTENDED")
            entry = current.close + d * decimal(p["entry_limit_buffer_atr"]) * a
            frozen_trigger = None
        else:
            if d * (current.close - trigger) >= 0:
                return make("CONDITION_ALREADY_PASSED_AT_T")
            if d * (trigger - current.close) > decimal(p["setup_distance_atr"]) * a:
                return make("SETUP_TOO_FAR_FROM_TRIGGER")
            entry = trigger + d * decimal(p["entry_limit_buffer_atr"]) * a
            frozen_trigger = trigger
        stop = boundary - d * decimal(p["stop_atr"]) * a
        failure = boundary - d * decimal(p["failure_buffer_atr"]) * a
        if min(entry, stop, failure, trigger) <= 0 or d * (entry - stop) <= 0:
            return make("INVALID_PRICE_LEVEL")
        return make(
            "CHANNEL_VOLUME_BREAKOUT"
            if p["mode"] == "IMMEDIATE"
            else "FROZEN_CHANNEL_BREAKOUT_SETUP",
            side,
            entry,
            stop,
            frozen_trigger,
            failure,
        )
