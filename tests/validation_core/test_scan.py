"""SCAN mode: watch from a random T and act on the first causal P01 signal."""

import json
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal

import pandas as pd
import pytest

from tests.validation_core.test_generation import save
from tests.validation_core.test_local_data import MemoryData
from tests.validation_core.test_research_core import risk_config
from validation_core.contracts import SourceRef
from validation_core.costs import DEFAULT_COST_PROFILE
from validation_core.generation import (
    first_signal,
    load_previous,
    r_statistics,
    run_generation,
    sample_generation,
    scan_parameters,
    validate_spec,
)
from validation_core.local_data import AVAILABILITY_MODEL, LocalCaseRequest
from validation_core.plugins import StrategyContext, clean_parameters, readonly
from validation_strategies.p01_dual import DUAL_PARAMETERS, P01DualPlugin

STEP, DAY, HOUR = 300_000, 86_400_000, 3_600_000
HISTORY = 21 * DAY
SPIKE = 21 * 288 + 6  # 30 minutes after the watch starts


class ScanData(MemoryData):
    """22+ days of a steady uptrend; one volume breakout bar 30 minutes after T."""

    def __init__(self):
        rows = []
        for i in range(23 * 288):
            p = 100 + i / 100
            rows.append({"open_time": pd.Timestamp(i * STEP, unit="ms", tz="UTC"), "open": p,
                         "high": p + 0.1, "low": p - 0.1, "close": p, "volume": 1.0})  # fmt: skip
        previous = rows[SPIKE - 1]["close"]
        rows[SPIKE].update(open=previous, high=previous + 0.22, low=previous - 0.05,
                           close=previous + 0.17, volume=2.0)  # fmt: skip
        self.trade = pd.DataFrame(rows)
        self.mark = self.trade.copy()
        self.mark["volume"] = 0.0
        self.funding = pd.DataFrame(columns=["funding_time", "funding_interval_hours",
                                             "funding_rate"])  # fmt: skip
        self.t = HISTORY  # watch start T
        self.calls = []


def scan_job(scan_ms=HOUR, evaluation_hours=6, **changes):
    parameters = {**DUAL_PARAMETERS, "mode": "SCAN", "scan_ms": scan_ms}
    return {"run_id": "scan", "symbol": "TOY", "front_start_ms": 0, "decision_at_ms": HISTORY,
            "evaluation_end_ms": HISTORY + evaluation_hours * HOUR, "split": "TRAIN",
            "strategy": "P01_DUAL_5M", "parameters": parameters, **changes}  # fmt: skip


def spec_with(jobs, config=None):
    return {"version": "0.1.0", "generation": 1, "seed": 7, "code_version": "synthetic-test",
            "parent_spec_hash": None, "changes": [], "universe_source": "fixture://scan",
            "config": config or asdict(risk_config()), "cost_profile": asdict(DEFAULT_COST_PROFILE),
            "jobs": jobs}  # fmt: skip


SIGNAL_AT = (SPIKE + 1) * STEP  # the spike bar closes here


def test_first_signal_is_the_spike_close():
    signal, stats = first_signal(scan_job(), risk_config(), data_api=ScanData())
    assert signal == SIGNAL_AT
    # Watched T, T+5m, ..., T+35m (the spike bar opens at T+30m and closes at T+35m).
    assert stats["bars_watched"] == 8 and stats["volume_prefilter_passed"] == 1
    assert stats["first_failed_gate_counts"] == {"RELATIVE_VOLUME_NOT_CONFIRMED": 7}
    assert stats["analysis_complete"] and stats["signals_found"] == 1


def test_low_volume_does_not_hide_a_gap_in_the_required_history():
    api = ScanData()
    api.trade = api.trade[api.trade.open_time != pd.Timestamp(3 * DAY, unit="ms", tz="UTC")]
    signal, stats = first_signal(scan_job(scan_ms=30 * 60000), risk_config(), data_api=api)
    assert signal is None and stats["analysis_complete"] is False
    assert stats["history_gaps"] == 6


def test_prefilter_never_skips_a_signal_the_full_rules_would_take():
    """Brute force: run the plugin at every watched time; the first trade must agree."""
    api, job = ScanData(), scan_job()
    base, scan_ms = scan_parameters(job["parameters"])
    frame = api.trade
    plugin, parameters = P01DualPlugin(), readonly(clean_parameters(base))
    first = None
    for t in range(HISTORY, HISTORY + scan_ms, STEP):
        rows = frame[(frame.open_time >= pd.Timestamp(t - HISTORY, unit="ms", tz="UTC"))
                     & (frame.open_time < pd.Timestamp(t, unit="ms", tz="UTC"))]  # fmt: skip
        from validation_core.local_data import bars_from_frame

        history = bars_from_frame(rows.reset_index(drop=True), t - HISTORY, t, "trade")
        manifest = LocalCaseRequest("scan", 0, 0, "TOY", t - HISTORY, t, t + 5 * HOUR, "TRAIN",
                                    "scan", AVAILABILITY_MODEL).manifest(
            risk_config(), (SourceRef("TRADE_OHLCV", "scan://trade", "0" * 64),)
        )  # fmt: skip
        plan = plugin.analyze(history, StrategyContext(manifest, parameters, "scan", ()))
        if plan.decision != "NO_TRADE":
            first = t
            break
    assert first == first_signal(job, risk_config(), data_api=api)[0] == SIGNAL_AT


def test_no_signal_inside_the_frozen_watch_is_a_known_zero(tmp_path):
    job = scan_job(scan_ms=30 * 60_000)  # ends exactly when the spike bar would close
    run_generation(save(tmp_path / "spec.json", spec_with([job])), tmp_path / "out",
                   data_api=ScanData())  # fmt: skip
    _, report = load_previous(tmp_path / "out")
    row = report["rows"][0]
    assert row["mode"] == "SCAN" and row["status"] == "NO_TRADE"
    assert row["reason_codes"] == ["SCAN_NO_SIGNAL"] and row["net_return"] == "0"
    assert row["scan"]["signal_at_ms"] is None and row["scan"]["bars_watched"] == 6
    assert row["scan"]["first_failed_gate_counts"] == {"RELATIVE_VOLUME_NOT_CONFIRMED": 6}
    assert row["scan"]["analysis_complete"] is True


def test_scan_hands_the_signal_to_the_frozen_single_case_pipeline(tmp_path):
    run_generation(save(tmp_path / "spec.json", spec_with([scan_job()])), tmp_path / "out",
                   data_api=ScanData())  # fmt: skip
    _, report = load_previous(tmp_path / "out")
    row = report["rows"][0]
    assert row["scan"]["signal_at_ms"] == SIGNAL_AT and row["decision"] == "LONG"
    assert row["stage"] == "COMPLETE" and row["sizing_mode"] == "RISK_BUDGET"
    manifest = json.loads((tmp_path / "out" / "cases" / "scan" / "input" / "manifest.json")
                          .read_text())  # fmt: skip
    assert manifest["decision_at_ms"] == SIGNAL_AT  # frozen at the signal, not at T
    assert manifest["front_start_ms"] == SIGNAL_AT - HISTORY
    assert any(g["mode"] == "SCAN" for g in report["groups"])


@pytest.mark.parametrize("missing_before_signal", [True, False, "unknown_volume"])
def test_missing_watch_data_is_unknown_not_zero_pnl_or_a_later_trade(
    tmp_path, missing_before_signal
):
    api = ScanData()
    if missing_before_signal == "unknown_volume":
        api.trade["volume"] = 0.0
    elif missing_before_signal:
        at = pd.Timestamp(HISTORY + STEP, unit="ms", tz="UTC")
        api.trade = api.trade[api.trade.open_time != at].reset_index(drop=True)
    else:
        api.trade = api.trade[api.trade.open_time < pd.Timestamp(HISTORY, unit="ms", tz="UTC")]
    run_generation(
        save(tmp_path / "spec.json", spec_with([scan_job()])), tmp_path / "out", data_api=api
    )
    _, report = load_previous(tmp_path / "out")
    row = report["rows"][0]
    assert row["status"] == "INCOMPLETE_DATA" and row["decision"] is None
    assert row["net_return"] is None and row["modeled_return"] is None
    assert row["cost_complete"] is False and row["reason_codes"] == ["SCAN_DATA_UNKNOWN"]
    assert row["scan"]["analysis_complete"] is False
    if missing_before_signal == "unknown_volume":
        assert row["scan"]["relative_volume_unknown_causes"] == {"NONPOSITIVE_BASELINE": 12}
    else:
        assert row["scan"]["relative_volume_unknown_causes"] == {}


@pytest.mark.parametrize(
    "changes",
    [
        {"evaluation_end_ms": HISTORY + 5 * HOUR},  # cannot cover 1h watch + entry + 4h hold
        {"parameters": {**DUAL_PARAMETERS, "mode": "SCAN", "scan_ms": 1}},
        {"parameters": {**DUAL_PARAMETERS, "mode": "SCAN", "scan_ms": 8 * DAY}},
        {"parameters": {**DUAL_PARAMETERS, "mode": "SCAN"}},
    ],
)
def test_invalid_scan_jobs_fail_before_data(changes):
    with pytest.raises(ValueError):
        validate_spec(spec_with([scan_job(**changes)]))


def test_windows_of_one_coin_may_not_share_evaluation_time():
    first = scan_job()
    later = deepcopy(first) | {"run_id": "later", "front_start_ms": HOUR,
                               "decision_at_ms": HISTORY + HOUR,
                               "evaluation_end_ms": HISTORY + 7 * HOUR}  # fmt: skip
    with pytest.raises(ValueError, match="share evaluation"):
        validate_spec(spec_with([first, later]))
    apart = later | {"front_start_ms": 6 * HOUR, "decision_at_ms": HISTORY + 6 * HOUR,
                     "evaluation_end_ms": HISTORY + 12 * HOUR}  # fmt: skip
    validate_spec(spec_with([first, apart]))  # back-to-back windows are fine


def candidates(symbols=3, per_symbol=8):
    return [{"symbol": f"C{s}", "split": "TRAIN", "front_start_ms": k * DAY,
             "decision_at_ms": HISTORY + k * DAY,
             "evaluation_end_ms": HISTORY + k * DAY + 30 * HOUR}
            for s in range(symbols) for k in range(per_symbol)]  # fmt: skip


def test_multi_window_sampling_keeps_windows_apart_and_pairs_modes():
    args = (2, 7, 1, "synthetic", asdict(risk_config()), asdict(DEFAULT_COST_PROFILE), "fx://")
    spec = sample_generation(candidates(), *args, windows_per_symbol=3,
                             modes=("IMMEDIATE", "SCAN"), scan_ms=24 * HOUR)  # fmt: skip
    assert spec == sample_generation(candidates(), *args, windows_per_symbol=3,
                                     modes=("IMMEDIATE", "SCAN"), scan_ms=24 * HOUR)  # fmt: skip
    assert len(spec["jobs"]) == 2 * 3 * 2 and len({j["symbol"] for j in spec["jobs"]}) == 2
    for symbol in {j["symbol"] for j in spec["jobs"]}:
        windows = sorted({(j["decision_at_ms"], j["evaluation_end_ms"])
                          for j in spec["jobs"] if j["symbol"] == symbol})  # fmt: skip
        assert len(windows) == 3
        assert all(a[1] <= b[0] for a, b in zip(windows, windows[1:], strict=False))
    scan = [j for j in spec["jobs"] if j["parameters"]["mode"] == "SCAN"]
    assert all(j["parameters"]["scan_ms"] == 24 * HOUR for j in scan)
    with pytest.raises(ValueError, match="scan_ms"):
        sample_generation(candidates(), *args, modes=("SCAN",))


def test_r_statistics_cluster_by_coin():
    rows = [{"status": "CLOSED", "symbol": s, "r_multiple": r, "reason_codes": [],
             "effective_leverage": "1"}
            for s, r in (("A", "2"), ("A", "2"), ("A", "2"), ("B", "-1"))]  # fmt: skip
    stats = r_statistics(rows)
    assert stats["trades"] == 4 and stats["effective_sample_size"] == 2
    assert Decimal(stats["mean_r"]) == Decimal("1.25")  # per trade: dominated by coin A
    assert Decimal(stats["mean_of_symbol_mean_r"]) == Decimal("0.5")  # per coin
    assert stats["symbols_with_positive_mean_r"] == 1
