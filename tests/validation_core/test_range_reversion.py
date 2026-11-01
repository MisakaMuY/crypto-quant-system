import json
import math
from dataclasses import replace
from decimal import Decimal as D

import pandas as pd
import pytest

from tests.validation_core.test_research_core import risk_config, setup_case
from validation_core.contracts import Bar, digest
from validation_core.local_data import (
    AVAILABILITY_MODEL,
    LocalCaseRequest,
    plan_local_p01,
    prepare_local_case,
    run_local_case,
)
from validation_core.plugins import StrategyContext, generate_frozen_plan, readonly
from validation_strategies.range_reversion import PARAMETERS, RangeReversionPlugin

STEP = 300_000


def fixture(short=False):
    prices = [D(str(round(200 + 2 * math.sin(i * 2 * math.pi / 8), 6))) for i in range(98)]
    prices += [D("196"), D("196.8")]
    if short:
        prices = [400 - p for p in prices]
    return tuple(
        Bar(i * STEP, (i + 1) * STEP, p, p + D(".1"), p - D(".1"), p, D(1), (i + 1) * STEP)
        for i, p in enumerate(prices)
    )


@pytest.mark.parametrize("short", [False, True])
def test_frozen_range_plan_preserves_mean_target_and_mirrors_are_labelled(tmp_path, short):
    m, _, _, _ = setup_case()
    m = replace(m, decision_at_ms=100 * STEP, evaluation_end_ms=110 * STEP)
    p = generate_frozen_plan(
        RangeReversionPlugin(), m, dict(PARAMETERS), fixture(short), tmp_path / "plan"
    )
    assert p.decision == ("SHORT" if short else "LONG")
    assert p.absolute_target_price == sum(b.close for b in fixture(short)[-20:]) / 20
    assert "REPARAMETERIZED_5M_HYPOTHESIS" in p.reason_codes
    assert ("SHORT_MIRROR_HYPOTHESIS" in p.reason_codes) == short


def test_cooldown_and_changed_parameters_cannot_silently_enter():
    m, _, _, _ = setup_case()
    m = replace(m, decision_at_ms=100 * STEP, evaluation_end_ms=110 * STEP)
    context = StrategyContext(
        m, readonly(dict(PARAMETERS)), digest(dict(PARAMETERS)), (), 99 * STEP
    )
    assert RangeReversionPlugin().analyze(fixture(), context).decision == "NO_TRADE"
    changed = dict(PARAMETERS) | {"bb_period": 21}
    with pytest.raises(ValueError, match="exact"):
        RangeReversionPlugin().analyze(fixture(), replace(context, parameters=readonly(changed)))


def test_local_bridge_freezes_and_replays_range_plan_with_unknown_funding(tmp_path):
    history = fixture()
    future = (Bar(100 * STEP, 101 * STEP, "196.8", "200", "196.5", "199", D(1), 101 * STEP),)
    all_bars = history + future

    class Data:
        def load_klines(self, symbol, interval, start, end, kind="trade", store_dir=None):
            frame = pd.DataFrame(
                [
                    {
                        "open_time": pd.Timestamp(b.start_ms, unit="ms", tz="UTC"),
                        "open": float(b.open),
                        "high": float(b.high),
                        "low": float(b.low),
                        "close": float(b.close),
                        "volume": float(b.volume),
                    }
                    for b in all_bars
                ]
            )
            return frame[
                (frame.open_time >= pd.Timestamp(start)) & (frame.open_time < pd.Timestamp(end))
            ]

        def load_funding(self, *args, **kwargs):
            return pd.DataFrame()

    request = LocalCaseRequest(
        "range",
        1,
        17,
        "BTCUSDT",
        0,
        100 * STEP,
        110 * STEP,
        "TRAIN",
        "synthetic-test",
        AVAILABILITY_MODEL,
    )
    prepare_local_case(request, risk_config(), tmp_path / "input", data_api=Data())
    plan_local_p01(
        tmp_path / "input",
        dict(PARAMETERS),
        tmp_path / "plugin",
        strategy="STR011_RANGE_5M_RESEARCH",
    )
    run_local_case(tmp_path / "input", tmp_path / "plugin" / "frozen.json", tmp_path / "result")
    result = json.loads((tmp_path / "result" / "ReplayResult.json").read_text())
    assert result["status"] == "CLOSED" and "TARGET" in result["reason_codes"]
    assert result["net_return"] is None
