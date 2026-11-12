import json
from dataclasses import replace
from decimal import Decimal as D

import pytest

from tests.validation_core.test_research_core import setup_case
from validation_core.contracts import Bar, digest
from validation_core.plugins import StrategyContext, generate_frozen_plan, readonly
from validation_strategies.nr7 import PARAMETERS, Nr7BreakoutPlugin

STEP = 300_000


def fixture(short=False):
    bars = []
    for i in range(28):
        close = D(100)
        bars.append(Bar(i * STEP, (i + 1) * STEP, close, close + D(1), close - D(1), close, D(10), (i + 1) * STEP))
    # NR7 compression bar: narrowest range of the last 7.
    bars.append(Bar(28 * STEP, 29 * STEP, D(100), D("100.05"), D("99.95"), D(100), D(10), 29 * STEP))
    # Breakout bar closes beyond the compression bar, with elevated volume.
    if short:
        bars.append(Bar(29 * STEP, 30 * STEP, D(100), D("100.5"), D("98.0"), D("98.5"), D(30), 30 * STEP))
    else:
        bars.append(Bar(29 * STEP, 30 * STEP, D(100), D(102), D("99.5"), D("101.5"), D(30), 30 * STEP))
    return tuple(bars)


@pytest.mark.parametrize("short", [False, True])
def test_frozen_nr7_plan_breaks_out_and_mirrors_are_labelled(tmp_path, short):
    m, _, _, _ = setup_case()
    m = replace(m, decision_at_ms=30 * STEP, evaluation_end_ms=40 * STEP)
    plan = generate_frozen_plan(Nr7BreakoutPlugin(), m, dict(PARAMETERS), fixture(short), tmp_path / "plan")
    assert plan.decision == ("SHORT" if short else "LONG")
    assert "REPARAMETERIZED_5M_HYPOTHESIS" in plan.reason_codes
    assert ("SHORT_MIRROR_HYPOTHESIS" in plan.reason_codes) == short
    assert plan.target_r >= D(PARAMETERS["target_r"])


def test_no_compression_no_breakout_and_changed_parameters_do_not_enter():
    m, _, _, _ = setup_case()
    m = replace(m, decision_at_ms=30 * STEP, evaluation_end_ms=40 * STEP)
    plugin = Nr7BreakoutPlugin()
    # A plain trendless history never forms an NR7 compression breakout.
    flat = tuple(
        Bar(i * STEP, (i + 1) * STEP, D(100), D(101), D(99), D(100), D(10), (i + 1) * STEP)
        for i in range(30)
    )
    assert plugin.analyze(flat, StrategyContext(m, readonly(dict(PARAMETERS)), digest(dict(PARAMETERS)), ())).decision == "NO_TRADE"
    changed = dict(PARAMETERS) | {"lookback": 8}
    with pytest.raises(ValueError, match="exact"):
        plugin.analyze(flat, StrategyContext(m, readonly(changed), digest(changed), ()))
