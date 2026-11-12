from dataclasses import replace
from decimal import Decimal as D

import pytest

from tests.validation_core.test_research_core import setup_case
from validation_core.contracts import Bar, digest
from validation_core.plugins import StrategyContext, generate_frozen_plan, readonly
from validation_strategies.trend_pullback import PARAMETERS, TrendPullbackPlugin

STEP = 300_000


def fixture(short=False):
    bars = []
    # Steady 52-bar uptrend (or downtrend), then a shallow pullback that touches
    # the fast EMA and resumes past it on the final bar.
    for i in range(52):
        close = D(100) + D(i) * D("0.2")
        bars.append(Bar(i * STEP, (i + 1) * STEP, close, close + D("0.2"), close - D("0.2"), close, D(10), (i + 1) * STEP))
    # Pullback leg: dip low below the fast EMA, then reclaim it.
    dips = [D("109.5"), D("108.9"), D("108.9"), D("109.6"), D("110.0"), D("110.4"), D("110.8"), D("111.2")]
    for j, close in enumerate(dips):
        i = 52 + j
        low = close - D("0.3")
        bars.append(Bar(i * STEP, (i + 1) * STEP, close, close + D("0.3"), low, close, D(10), (i + 1) * STEP))
    if short:
        bars = [Bar(b.start_ms, b.end_ms, 200 - b.open, 200 - b.low, 200 - b.high, 200 - b.close, b.volume, b.available_at_ms) for b in bars]
    return tuple(bars)


@pytest.mark.parametrize("short", [False, True])
def test_frozen_trend_pullback_plan_resumes_and_mirrors_are_labelled(tmp_path, short):
    m, _, _, _ = setup_case()
    m = replace(m, decision_at_ms=60 * STEP, evaluation_end_ms=80 * STEP)
    plan = generate_frozen_plan(TrendPullbackPlugin(), m, dict(PARAMETERS), fixture(short), tmp_path / "plan")
    assert plan.decision == ("SHORT" if short else "LONG")
    assert "REPARAMETERIZED_5M_HYPOTHESIS" in plan.reason_codes
    assert ("SHORT_MIRROR_HYPOTHESIS" in plan.reason_codes) == short


def test_flat_market_and_changed_parameters_do_not_enter():
    m, _, _, _ = setup_case()
    m = replace(m, decision_at_ms=60 * STEP, evaluation_end_ms=80 * STEP)
    plugin = TrendPullbackPlugin()
    flat = tuple(
        Bar(i * STEP, (i + 1) * STEP, D(100), D("100.5"), D("99.5"), D(100), D(10), (i + 1) * STEP)
        for i in range(60)
    )
    ctx = StrategyContext(m, readonly(dict(PARAMETERS)), digest(dict(PARAMETERS)), ())
    assert plugin.analyze(flat, ctx).decision == "NO_TRADE"
    changed = dict(PARAMETERS) | {"ema_fast": 21}
    with pytest.raises(ValueError, match="exact"):
        plugin.analyze(flat, StrategyContext(m, readonly(changed), digest(changed), ()))
