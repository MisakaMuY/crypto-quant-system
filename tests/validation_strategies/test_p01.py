import hashlib
import json
from dataclasses import replace
from decimal import Decimal

import pytest

from validation_core.contracts import Bar, RunManifest, SourceRef, canonical, digest
from validation_core.plugins import BackgroundObservation, generate_frozen_plan
from validation_core.replay import SimulationConfig, replay
from validation_strategies.p01 import DEFAULT_PARAMETERS, P01Plugin, atr_adx


def case():
    bars = []
    for i in range(21 * 288):
        price = Decimal("100") + Decimal(i) / 100
        bars.append(
            Bar(
                i * 300_000,
                (i + 1) * 300_000,
                price,
                price + Decimal("0.1"),
                price - Decimal("0.1"),
                price,
                "1",
            )
        )
    previous = bars[-2].close
    close = previous + Decimal("0.17")
    bars[-1] = Bar(
        bars[-1].start_ms,
        bars[-1].end_ms,
        previous,
        close + Decimal("0.05"),
        previous - Decimal("0.05"),
        close,
        "2",
    )
    cutoff = bars[-1].end_ms
    config = SimulationConfig(funding_complete=False, minimum_notional="1")
    manifest = RunManifest(
        "p01-toy",
        1,
        7,
        "TOY",
        300_000,
        300_000,
        0,
        cutoff,
        cutoff + 14_400_000,
        "TRAIN",
        "100",
        "p01-test",
        digest(config),
        (
            SourceRef("TRADE_OHLCV", "fixture://trade", "0" * 64),
            SourceRef("MARK_OHLC", "fixture://mark", "1" * 64),
        ),
    )
    return manifest, tuple(bars), config


def test_wilder_seed_and_no_trend_boundary():
    trend = tuple(
        Bar(i * 300_000, (i + 1) * 300_000, 100 + i, 101 + i, 99 + i, 100 + i, "1")
        for i in range(40)
    )
    atr, adx = atr_adx(trend)
    assert atr[12] is None and atr[13] == 2
    assert adx[25] is None and adx[26] == 100 and adx[-1] == 100
    flat = tuple(
        replace(b, open=Decimal(100), high=Decimal(101), low=Decimal(99), close=Decimal(100))
        for b in trend
    )
    assert atr_adx(flat)[1][-1] == 0


def test_complete_breakout_plan_has_frozen_exits_and_no_quantity(tmp_path):
    manifest, bars, _ = case()
    plan = generate_frozen_plan(
        P01Plugin(), manifest, dict(DEFAULT_PARAMETERS), bars, tmp_path / "plan"
    )
    assert plan.decision == "LONG" and plan.mode == "IMMEDIATE"
    b = max(x.high for x in bars[-21:-1])
    assert plan.stop_price == b - Decimal("0.2")
    assert plan.failure_close_price == b - Decimal("0.02")
    assert plan.stagnation_ms == 3_600_000 and plan.stagnation_min_r == 1
    assert plan.hold_ms == 14_400_000 and plan.stop_reference == "MARK"
    assert plan.expected_return is None and not hasattr(plan, "quantity")


@pytest.mark.parametrize("failure", ["volume", "extension", "price"])
def test_failed_signal_is_an_archived_no_trade(tmp_path, failure):
    manifest, bars, _ = case()
    last = bars[-1]
    if failure == "volume":
        last = replace(last, volume=Decimal("1"))
    if failure == "extension":
        last = replace(last, high=last.high + 2)
    if failure == "price":
        last = replace(last, close=bars[-2].close)
    plan = generate_frozen_plan(
        P01Plugin(), manifest, dict(DEFAULT_PARAMETERS), bars[:-1] + (last,), tmp_path / failure
    )
    assert plan.decision == "NO_TRADE" and (tmp_path / failure / "frozen.json").exists()


def test_macro_only_pauses_on_event_time_not_value_direction(tmp_path):
    manifest, bars, _ = case()
    parameters = dict(DEFAULT_PARAMETERS, macro_filter_enabled=True, macro_pause_ms=300_000)
    t = manifest.decision_at_ms
    observation = BackgroundObservation(
        "TOY_CPI", t - 600_000, t - 60_000, t - 60_000, "v1", "1", "pct", "fixture://macro"
    )
    a = generate_frozen_plan(
        P01Plugin(), manifest, parameters, bars, tmp_path / "a", (observation,)
    )
    b = generate_frozen_plan(
        P01Plugin(),
        manifest,
        parameters,
        bars,
        tmp_path / "b",
        (replace(observation, value=Decimal("-999")),),
    )
    assert a.decision == b.decision == "NO_TRADE"
    assert a.reason_codes == b.reason_codes == ("MACRO_RELEASE_PAUSE",)


def test_cooldown_is_known_state_not_a_future_fact(tmp_path):
    manifest, bars, _ = case()
    plan = generate_frozen_plan(
        P01Plugin(),
        manifest,
        dict(DEFAULT_PARAMETERS),
        bars,
        tmp_path / "cooldown",
        last_exit_at_ms=manifest.decision_at_ms - 300_000,
    )
    assert plan.reason_codes == ("COOLDOWN_ACTIVE",)
    with pytest.raises(ValueError, match="future exit"):
        generate_frozen_plan(
            P01Plugin(),
            manifest,
            dict(DEFAULT_PARAMETERS),
            bars,
            tmp_path / "future",
            last_exit_at_ms=manifest.decision_at_ms + 1,
        )


def test_real_frozen_intent_flows_through_core_on_synthetic_future(tmp_path):
    manifest, bars, config = case()
    plan = generate_frozen_plan(
        P01Plugin(), manifest, dict(DEFAULT_PARAMETERS), bars, tmp_path / "plan"
    )
    entry = bars[-1].close
    t = manifest.decision_at_ms
    future = (Bar(t, t + 300_000, entry, entry + 2, entry - Decimal("0.01"), entry + 1, "1"),)
    mark = (Bar(t, t + 300_000, entry, entry + 2, entry - Decimal("0.01"), entry + 1),)
    result = replay(manifest, plan, config, future, mark)
    assert result.status == "CLOSED" and "TARGET" in result.reason_codes
    assert result.sizing_mode == "FIXED_CAPITAL"
    assert result.net_return is None  # no invented complete funding coverage


def test_missing_parameters_are_not_silently_defaulted(tmp_path):
    manifest, bars, _ = case()
    with pytest.raises(ValueError, match="every P01 parameter"):
        generate_frozen_plan(P01Plugin(), manifest, {}, bars, tmp_path / "bad")


def test_cli_history_to_frozen_to_replay(tmp_path, monkeypatch, capsys):
    from validation_core.__main__ import main

    manifest, history, config = case()
    entry, t = history[-1].close, manifest.decision_at_ms
    future = (Bar(t, t + 300_000, entry, entry + 2, entry - Decimal("0.01"), entry + 1, "1"),)
    mark = (replace(future[0], volume=None),)
    sources = []
    for name, kind, payload in (
        ("trade", "TRADE_OHLCV", future),
        ("mark", "MARK_OHLC", mark),
    ):
        path = tmp_path / f"{name}.json"
        path.write_text(canonical(payload), encoding="utf-8")
        sources.append(SourceRef(kind, path.name, hashlib.sha256(path.read_bytes()).hexdigest()))
    manifest = replace(manifest, sources=tuple(sources))
    for name, payload in (
        ("manifest", manifest),
        ("history", history),
        ("parameters", dict(DEFAULT_PARAMETERS)),
        ("config", config),
    ):
        (tmp_path / f"{name}.json").write_text(canonical(payload), encoding="utf-8")
    archive, result = tmp_path / "archive", tmp_path / "result"
    monkeypatch.setattr(
        "sys.argv",
        [
            "validation_core",
            "plan-p01",
            "--manifest",
            str(tmp_path / "manifest.json"),
            "--history",
            str(tmp_path / "history.json"),
            "--parameters",
            str(tmp_path / "parameters.json"),
            "--output",
            str(archive),
        ],
    )
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "LONG"
    monkeypatch.setattr(
        "sys.argv",
        [
            "validation_core",
            "run",
            "--frozen",
            str(archive / "frozen.json"),
            "--config",
            str(tmp_path / "config.json"),
            "--trade",
            str(tmp_path / "trade.json"),
            "--mark",
            str(tmp_path / "mark.json"),
            "--output",
            str(result),
        ],
    )
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "CLOSED"
    report = json.loads((result / "ReplayResult.json").read_text())
    assert report["net_return"] is None and "TARGET" in report["reason_codes"]
