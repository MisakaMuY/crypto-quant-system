from dataclasses import replace
from decimal import Decimal as D

import pytest

from validation_core.contracts import Bar
from validation_strategies.regime import classify_regime

STEP = 300_000


def history(short=False):
    result = []
    for i in range(100):
        price = D(200) + (-1 if short else 1) * D(i) / 10
        result.append(
            Bar(
                i * STEP,
                (i + 1) * STEP,
                price,
                price + D("0.2"),
                price - D("0.2"),
                price,
                D(1),
                (i + 1) * STEP,
            )
        )
    return tuple(result)


def test_trend_snapshot_is_directional_and_short_mirror_is_labelled():
    long = classify_regime(history(), 100 * STEP, STEP)
    short = classify_regime(history(short=True), 100 * STEP, STEP)
    assert (long.state, long.direction) == ("TREND", "LONG")
    assert (short.state, short.direction) == ("TREND", "SHORT")
    assert "SHORT_MIRROR_HYPOTHESIS" in short.reasons


def test_future_or_late_available_data_cannot_enter_the_snapshot():
    bars = history()
    with pytest.raises(ValueError, match="closed and available"):
        classify_regime(bars, 99 * STEP, STEP)
    late = bars[:-1] + (replace(bars[-1], available_at_ms=101 * STEP),)
    with pytest.raises(ValueError, match="closed and available"):
        classify_regime(late, 100 * STEP, STEP)


def test_unknown_data_is_explicit_instead_of_no_signal():
    bars = history()
    assert classify_regime(bars[:60], 60 * STEP, STEP).reasons == ("INDICATOR_WARMUP_INSUFFICIENT",)
    assert classify_regime(bars[:-1], 100 * STEP, STEP).reasons == ("CURRENT_BAR_MISSING",)
    gapped = bars[:30] + bars[31:]
    assert classify_regime(gapped, 100 * STEP, STEP).state == "UNKNOWN"


def test_original_hourly_control_cannot_be_mixed_with_project_period_regime():
    with pytest.raises(ValueError, match="project-period"):
        classify_regime(history(), 100 * STEP, 3_600_000)


def test_range_and_transition_are_distinct_research_states():
    sideways = []
    for i in range(100):
        price = D(200) + D("0.1") * (1 if i % 2 else -1)
        sideways.append(
            Bar(
                i * STEP,
                (i + 1) * STEP,
                price,
                price + D("0.2"),
                price - D("0.2"),
                price,
                D(1),
                (i + 1) * STEP,
            )
        )
    assert classify_regime(tuple(sideways), 100 * STEP, STEP).state == "RANGE"
    bars = history()
    close = sum(b.close for b in bars[-20:-1]) / 19
    last = replace(bars[-1], close=close, low=close - D("0.2"))
    assert classify_regime(bars[:-1] + (last,), 100 * STEP, STEP).state == "TRANSITION"
