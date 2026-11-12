from dataclasses import replace
from decimal import Decimal as D

import pytest

from tests.validation_core.test_research_core import setup_case
from validation_core.contracts import Bar, digest
from validation_core.plugins import StrategyContext, generate_frozen_plan, readonly
from validation_strategies.breakout_pullback import PARAMETERS, BreakoutPullbackPlugin

STEP = 300_000


def fixture(short=False):
    bars = []
    # Frozen channel: 28 flat bars around 100.
    for i in range(28):
        bars.append(Bar(i * STEP, (i + 1) * STEP, D(100), D("100.5"), D("99.5"), D(100), D(10), (i + 1) * STEP))
    # Breakout bar at recent[0] (close above the channel high), then a shallow
    # pullback near the broken level and a reclaim.
    bars.append(Bar(28 * STEP, 29 * STEP, D(100), D(102), D("99.8"), D("101.5"), D(10), 29 * STEP))
    for j, close in enumerate([D("100.8"), D("100.7"), D("100.6"), D("100.7"), D("100.8"), D("100.9"), D("101.0"), D("101.1"), D("101.0"), D("101.1")], start=29):
        bars.append(Bar(j * STEP, (j + 1) * STEP, close, close + D("0.2"), close - D("0.2"), close, D(10), (j + 1) * STEP))
    bars.append(Bar(39 * STEP, 40 * STEP, D("101.1"), D("101.3"), D("100.9"), D("101.2"), D(10), 40 * STEP))
    if short:
        bars = [
            Bar(b.start_ms, b.end_ms, 200 - b.open, 200 - b.low, 200 - b.high, 200 - b.close, b.volume, b.available_at_ms)
            for b in bars
        ]
    return tuple(bars)


@pytest.mark.parametrize("short", [False, True])
def test_frozen_breakout_pullback_plan_reclaims_and_mirrors_are_labelled(tmp_path, short):
    m, _, _, _ = setup_case()
    m = replace(m, decision_at_ms=40 * STEP, evaluation_end_ms=60 * STEP)
    plan = generate_frozen_plan(BreakoutPullbackPlugin(), m, dict(PARAMETERS), fixture(short), tmp_path / "plan")
    assert plan.decision == ("SHORT" if short else "LONG")
    assert "REPARAMETERIZED_5M_HYPOTHESIS" in plan.reason_codes
    assert ("SHORT_MIRROR_HYPOTHESIS" in plan.reason_codes) == short


def test_no_breakout_and_changed_parameters_do_not_enter():
    m, _, _, _ = setup_case()
    m = replace(m, decision_at_ms=40 * STEP, evaluation_end_ms=60 * STEP)
    plugin = BreakoutPullbackPlugin()
    flat = tuple(
        Bar(i * STEP, (i + 1) * STEP, D(100), D("100.5"), D("99.5"), D(100), D(10), (i + 1) * STEP)
        for i in range(40)
    )
    ctx = StrategyContext(m, readonly(dict(PARAMETERS)), digest(dict(PARAMETERS)), ())
    assert plugin.analyze(flat, ctx).decision == "NO_TRADE"
    changed = dict(PARAMETERS) | {"lookback": 13}
    with pytest.raises(ValueError, match="exact"):
        plugin.analyze(flat, StrategyContext(m, readonly(changed), digest(changed), ()))
