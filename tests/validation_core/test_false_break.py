import json
from dataclasses import replace
from decimal import Decimal as D

import pandas as pd
import pytest

from tests.validation_core.test_research_core import risk_config, setup_case
from validation_core.contracts import Bar, digest
from validation_core.local_data import (
    AVAILABILITY_MODEL,
    TimeframeCaseRequest,
    plan_local_p01,
    prepare_local_case,
    run_local_case,
)
from validation_core.plugins import StrategyContext, readonly
from validation_core.replay import replay
from validation_strategies.false_break import PARAMETERS, STEP, FalseBreakPlugin, completed_hours


def fixture(short=False):
    bars = [
        Bar(i * STEP, (i + 1) * STEP, "100", "100.2", "99.8", "100", "1000", (i + 1) * STEP)
        for i in range(196)
    ]
    bars[-1] = replace(bars[-1], low=D("99.5"))
    if short:
        bars = [
            replace(b, open=200 - b.open, high=200 - b.low, low=200 - b.high, close=200 - b.close)
            for b in bars
        ]
    return tuple(bars)


def context():
    m, _, _, _ = setup_case()
    m = replace(
        m,
        execution_interval_ms=STEP,
        analysis_interval_ms=STEP,
        decision_at_ms=196 * STEP,
        evaluation_end_ms=212 * STEP,
    )
    return StrategyContext(m, readonly(dict(PARAMETERS)), digest(dict(PARAMETERS)), ())


@pytest.mark.parametrize("short", [False, True])
def test_false_break_freezes_utc_levels_and_short_assumption(short):
    p = FalseBreakPlugin().analyze(fixture(short), context())
    assert p.decision == ("SHORT" if short else "LONG")
    assert p.failure_close_price == (D("100.2") if short else D("99.8"))
    assert p.entry_cancel_price == (D("100.5") if short else D("99.5"))
    assert ("SHORT_MIRROR_HYPOTHESIS" in p.reason_codes) == short


def test_unclosed_hour_is_never_aggregated_and_arm_invalidation_prevents_entry():
    hours = completed_hours(fixture()[:-1])
    assert hours[-1].end_ms == 192 * STEP
    ctx = context()
    p = FalseBreakPlugin().analyze(fixture(), ctx)
    c = risk_config(taker_fee="0", slippage_bps="0")
    m = replace(ctx.manifest, simulation_config_hash=digest(c))
    p = replace(p, manifest_hash=digest(m))
    bar = Bar(196 * STEP, 197 * STEP, "100", "100.3", "99.4", "100.25", "1000", 197 * STEP)
    result = replay(m, p, c, (bar,), (bar,))
    assert result.status == "CANCELLED" and "SETUP_INVALIDATED" in result.reason_codes


def test_touching_signal_extreme_is_not_a_break_of_the_setup():
    ctx = context()
    p = FalseBreakPlugin().analyze(fixture(), ctx)
    c = risk_config(taker_fee="0", slippage_bps="0")
    m = replace(ctx.manifest, simulation_config_hash=digest(c))
    p = replace(p, manifest_hash=digest(m))
    bar = Bar(196 * STEP, 197 * STEP, "100", "100.15", "99.5", "100.1", "1000", 197 * STEP)
    result = replay(m, p, c, (bar,), (bar,))
    assert result.status == "CENSORED" and "SETUP_INVALIDATED" not in result.reason_codes


def test_15m_bridge_accepts_third_close_trigger_and_fills_next_open(tmp_path):
    future = tuple(
        Bar((196 + i) * STEP, (197 + i) * STEP, *values, "1000", (197 + i) * STEP)
        for i, values in enumerate(
            [
                ("100", "100.15", "99.6", "100.1"),
                ("100.1", "100.15", "99.6", "100.1"),
                ("100.1", "100.3", "99.6", "100.25"),
                ("100.25", "102", "100", "101"),
            ]
        )
    )
    bars = fixture() + future

    class Data:
        def load_klines(self, symbol, interval, start, end, kind="trade", store_dir=None):
            assert interval == "15m"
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
                    for b in bars
                ]
            )
            return frame[
                (frame.open_time >= pd.Timestamp(start)) & (frame.open_time < pd.Timestamp(end))
            ]

        def load_funding(self, *args, **kwargs):
            return pd.DataFrame()

    request = TimeframeCaseRequest(
        "false-break",
        1,
        17,
        "BTCUSDT",
        0,
        196 * STEP,
        212 * STEP,
        "TRAIN",
        "synthetic-test",
        AVAILABILITY_MODEL,
        STEP,
    )
    prepare_local_case(request, risk_config(), tmp_path / "input", data_api=Data())
    plan_local_p01(
        tmp_path / "input",
        dict(PARAMETERS),
        tmp_path / "plugin",
        strategy="STR017_FALSE_BREAK_15M_RESEARCH",
    )
    run_local_case(tmp_path / "input", tmp_path / "plugin" / "frozen.json", tmp_path / "result")
    result = json.loads((tmp_path / "result" / "ReplayResult.json").read_text())
    assert result["status"] == "CLOSED" and "TARGET" in result["reason_codes"]
    assert result["ledger"][0]["known_at_ms"] == 199 * STEP
    assert result["net_return"] is None
