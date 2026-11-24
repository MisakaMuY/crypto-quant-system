"""G1 P01: fixed 5m, long-only, independently implemented from the reviewed spec.

No imported strategy source. No indicator voting score is treated as probability.
"""

from __future__ import annotations

import functools
from decimal import Decimal
from types import MappingProxyType

from validation_core.contracts import Bar, FrozenPlan, decimal, digest
from validation_core.plugins import PluginSpec, StrategyContext

DAY_MS = 86_400_000
DEFAULT_PARAMETERS = MappingProxyType(
    {
        "channel_bars": 20,
        "atr_period": 14,
        "adx_period": 14,
        "sma_period": 20,
        "adx_min": "20",
        "breakout_buffer_atr": "0.10",
        "max_extension_atr": "1",
        "max_bar_range_atr": "3",
        "rvol_days": 20,
        "rvol_min": "1.5",
        "entry_limit_buffer_atr": "0.25",
        "stop_atr": "1",
        "target_r": "2",
        "stagnation_ms": 3_600_000,
        "stagnation_min_r": "1",
        "hold_ms": 14_400_000,
        "failure_buffer_atr": "0.1",
        "entry_deadline_ms": 300_000,
        "cooldown_ms": 1_500_000,
        "macro_filter_enabled": False,
        "macro_pause_ms": 0,
    }
)


def wilder(values: list[Decimal], period: int) -> list[Decimal | None]:
    result: list[Decimal | None] = [None] * len(values)
    if len(values) >= period:
        result[period - 1] = sum(values[:period], Decimal(0)) / period
        for i in range(period, len(values)):
            result[i] = (result[i - 1] * (period - 1) + values[i]) / period
    return result


@functools.lru_cache(maxsize=512)
def _atr_adx_cached(
    history: tuple[Bar, ...], period: int = 14
) -> tuple[tuple[Decimal | None, ...], tuple[Decimal | None, ...]]:
    tr, plus, minus = [], [], []
    for i, bar in enumerate(history):
        if i == 0:
            tr.append(bar.high - bar.low)
            plus.append(Decimal(0))
            minus.append(Decimal(0))
        else:
            previous = history[i - 1]
            tr.append(
                max(
                    bar.high - bar.low,
                    abs(bar.high - previous.close),
                    abs(bar.low - previous.close),
                )
            )
            up, down = bar.high - previous.high, previous.low - bar.low
            plus.append(up if up > down and up > 0 else Decimal(0))
            minus.append(down if down > up and down > 0 else Decimal(0))
    atr, pdm, mdm = wilder(tr, period), wilder(plus, period), wilder(minus, period)
    dx = []
    for i in range(period - 1, len(history)):
        denominator = pdm[i] + mdm[i]
        dx.append(100 * abs(pdm[i] - mdm[i]) / denominator if denominator else Decimal(0))
    adx: list[Decimal | None] = [None] * len(history)
    for index, value in enumerate(wilder(dx, period), start=period - 1):
        adx[index] = value
    return tuple(atr), tuple(adx)


def atr_adx(
    history: tuple[Bar, ...], period: int = 14
) -> tuple[list[Decimal | None], list[Decimal | None]]:
    key = history if isinstance(history, tuple) else tuple(history)
    atr_t, adx_t = _atr_adx_cached(key, period)
    return list(atr_t), list(adx_t)


class P01Plugin:
    spec = PluginSpec("G1_P01_5M_LONG", "1.0.0", 300_000, 21 * 288, True, ("IMMEDIATE",))

    def analyze(self, history: tuple[Bar, ...], context: StrategyContext) -> FrozenPlan:
        if len(history) < self.spec.minimum_history_bars:
            raise ValueError("P01 requires at least 21 days of 5m history")
        p = context.parameters
        if set(p) != set(DEFAULT_PARAMETERS):
            raise ValueError("Freeze every P01 parameter; unknown/missing keys are not ignored")
        for key in (
            "channel_bars",
            "atr_period",
            "adx_period",
            "sma_period",
            "rvol_days",
            "stagnation_ms",
            "hold_ms",
            "entry_deadline_ms",
            "cooldown_ms",
        ):
            if type(p[key]) is not int or p[key] <= 0:
                raise ValueError("P01 integer parameters must be positive")
        if (
            p["channel_bars"],
            p["atr_period"],
            p["adx_period"],
            p["sma_period"],
            p["rvol_days"],
        ) != (20, 14, 14, 20, 20):
            raise ValueError(
                "G1 v1 fixes indicator periods; change strategy version for a new experiment"
            )
        for key in (
            "adx_min",
            "breakout_buffer_atr",
            "max_extension_atr",
            "max_bar_range_atr",
            "rvol_min",
            "entry_limit_buffer_atr",
            "stop_atr",
            "target_r",
            "stagnation_min_r",
            "failure_buffer_atr",
        ):
            if decimal(p[key]) <= 0:
                raise ValueError("P01 decimal parameters must be positive")
        if (
            type(p["macro_filter_enabled"]) is not bool
            or type(p["macro_pause_ms"]) is not int
            or p["macro_pause_ms"] < 0
        ):
            raise ValueError("Invalid macro event-filter parameters")
        if p["stagnation_ms"] > p["hold_ms"] or p["hold_ms"] % 300_000:
            raise ValueError("P01 holding settings must be aligned and consistent")
        manifest = context.manifest
        if manifest.evaluation_end_ms < manifest.decision_at_ms + p["hold_ms"]:
            raise ValueError("P01 case needs its full registered evaluation horizon")

        def plan(reason: str, entry=None, stop=None, failure=None):
            return FrozenPlan(
                f"{manifest.run_id}:P01",
                digest(manifest),
                self.spec.strategy_id,
                self.spec.strategy_version,
                context.parameter_set_id,
                manifest.decision_at_ms,
                "IMMEDIATE",
                "LONG" if entry is not None else "NO_TRADE",
                (reason,),
                manifest.decision_at_ms + p["entry_deadline_ms"],
                p["hold_ms"],
                entry,
                stop,
                "MARK",
                decimal(p["target_r"]) if entry is not None else None,
                None,
                None,
                failure_close_price=failure,
                stagnation_ms=p["stagnation_ms"] if entry is not None else None,
                stagnation_min_r=decimal(p["stagnation_min_r"]) if entry is not None else None,
            )

        if (
            context.last_exit_at_ms is not None
            and manifest.decision_at_ms - context.last_exit_at_ms < p["cooldown_ms"]
        ):
            return plan("COOLDOWN_ACTIVE")
        if p["macro_filter_enabled"]:
            if not p["macro_pause_ms"] or not context.background:
                return plan("MACRO_FILTER_UNKNOWN")
            if any(
                manifest.decision_at_ms - x.released_at_ms < p["macro_pause_ms"]
                for x in context.background
            ):
                return plan("MACRO_RELEASE_PAUSE")
        current = history[-1]
        atr, adx = atr_adx(history)
        a = atr[-2]
        if a is None or a <= 0:
            return plan("ATR_UNAVAILABLE")
        sma = sum(x.close for x in history[-20:]) / 20
        if adx[-1] is None or adx[-1] < decimal(p["adx_min"]) or current.close <= sma:
            return plan("TREND_GATE_NOT_PASSED")
        by_start = {x.start_ms: x for x in history}
        day, slot = divmod(current.start_ms, DAY_MS)
        baseline = []
        for back in range(1, 21):
            previous = by_start.get((day - back) * DAY_MS + slot)
            if previous is None or previous.volume is None:
                return plan("RVOL_BASELINE_UNAVAILABLE")
            baseline.append(previous.volume)
        average_volume = sum(baseline) / 20
        if average_volume <= 0 or current.volume is None:
            return plan("RVOL_BASELINE_UNAVAILABLE")
        b = max(x.high for x in history[-21:-1])
        if current.close <= b + decimal(p["breakout_buffer_atr"]) * a:
            return plan("BREAKOUT_NOT_CONFIRMED")
        if current.volume / average_volume < decimal(p["rvol_min"]):
            return plan("RELATIVE_VOLUME_NOT_CONFIRMED")
        if (
            current.close - b > decimal(p["max_extension_atr"]) * a
            or current.high - current.low > decimal(p["max_bar_range_atr"]) * a
        ):
            return plan("BREAKOUT_OVEREXTENDED")
        stop = b - decimal(p["stop_atr"]) * a
        if stop <= 0:
            return plan("INVALID_STOP")
        return plan(
            "CHANNEL_VOLUME_BREAKOUT",
            current.close + decimal(p["entry_limit_buffer_atr"]) * a,
            stop,
            b - decimal(p["failure_buffer_atr"]) * a,
        )
