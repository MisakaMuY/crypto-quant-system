import json
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pandas as pd
import pytest

from tests.validation_core.test_generation import save
from tests.validation_core.test_research_core import risk_config
from tests.validation_core.test_scan import (
    DAY,
    HISTORY,
    HOUR,
    SIGNAL_AT,
    SPIKE,
    STEP,
    ScanData,
    scan_job,
    spec_with,
)
from validation_core.contracts import SourceRef, digest
from validation_core.generation import (
    first_signal,
    load_previous,
    run_generation,
    sample_generation,
    validate_spec,
)
from validation_core.iteration import prepare_h1_iteration
from validation_core.local_data import AVAILABILITY_MODEL, LocalCaseRequest, bars_from_frame
from validation_core.plugins import StrategyContext, clean_parameters, readonly
from validation_strategies.p01_confirm import P01ConfirmPlugin
from validation_strategies.p01_dual import DUAL_PARAMETERS, P01DualPlugin

CONFIRM_AT = SIGNAL_AT + STEP


class ConfirmData(ScanData):
    def __init__(self, failed=False, short=False):
        super().__init__()
        breakout = self.trade.loc[SPIKE, "close"]
        close = breakout - (0.20 if failed else -0.03)
        self.trade.loc[SPIKE + 1, ["open", "high", "low", "close", "volume"]] = [
            breakout,
            max(breakout, close) + 0.03,
            min(breakout, close) - 0.03,
            close,
            1.0,
        ]
        if short:
            old = self.trade.copy()
            for dest, origin in (
                ("open", "open"),
                ("close", "close"),
                ("high", "low"),
                ("low", "high"),
            ):
                self.trade[dest] = 400 - old[origin]
        self.mark = self.trade.copy()
        self.mark["volume"] = 0.0


def h1_job(**changes):
    return scan_job(
        **{"strategy": "P01_DUAL_CONFIRM_5M", "decision_at_ms": HISTORY + STEP, **changes}
    )


def analyze(api, at=CONFIRM_AT, last_exit=None):
    frame = api.trade[api.trade.open_time < pd.Timestamp(at, unit="ms", tz="UTC")]
    history = bars_from_frame(frame.reset_index(drop=True), 0, at, "trade")
    manifest = LocalCaseRequest(
        "h1", 2, 9, "TOY", 0, at, at + 5 * HOUR, "TRAIN", "test", AVAILABILITY_MODEL
    ).manifest(risk_config(), (SourceRef("TRADE_OHLCV", "fixture://trade", "0" * 64),))
    context = StrategyContext(
        manifest, readonly(clean_parameters(dict(DUAL_PARAMETERS))), "test", (), last_exit
    )
    return history, context, P01ConfirmPlugin().analyze(history, context)


@pytest.mark.parametrize("short", [False, True])
def test_h1_waits_one_close_and_freezes_original_stop_and_channel(short):
    history, ctx, plan = analyze(ConfirmData(short=short))
    baseline = P01DualPlugin().analyze(
        history[:-1], replace(ctx, manifest=replace(ctx.manifest, decision_at_ms=SIGNAL_AT))
    )
    assert plan.decision == ("SHORT" if short else "LONG")
    assert plan.known_at_ms == CONFIRM_AT and plan.strategy_version == "1.1.0"
    assert plan.stop_price == baseline.stop_price
    assert plan.failure_close_price == baseline.failure_close_price
    assert plan.manifest_hash == digest(ctx.manifest)
    assert plan.reason_codes == ("H1_ONE_BAR_CONFIRMED",)


@pytest.mark.parametrize("short", [False, True])
def test_failed_confirmation_never_opens(short):
    _, _, plan = analyze(ConfirmData(failed=True, short=short))
    assert plan.decision == "NO_TRADE" and plan.reason_codes == ("H1_CONFIRMATION_FAILED",)
    assert plan.stop_price is None and plan.entry_limit is None


def test_cooldown_is_checked_at_confirmation_not_previous_breakout():
    cooldown = DUAL_PARAMETERS["cooldown_ms"]
    assert analyze(ConfirmData(), last_exit=CONFIRM_AT - cooldown)[2].decision == "LONG"
    assert analyze(ConfirmData(), last_exit=CONFIRM_AT - cooldown + STEP)[2].decision == "NO_TRADE"


def test_scan_prefilter_uses_breakout_volume_not_confirmation_volume():
    api = ConfirmData()
    signal, stats = first_signal(h1_job(), risk_config(), data_api=api)
    assert api.trade.loc[SPIKE + 1, "volume"] < Decimal(DUAL_PARAMETERS["rvol_min"])
    assert signal == CONFIRM_AT and stats["volume_prefilter_passed"] == 1
    api.trade.loc[
        api.trade.open_time >= pd.Timestamp(CONFIRM_AT, unit="ms", tz="UTC"), "volume"
    ] = 1000000
    assert first_signal(h1_job(), risk_config(), data_api=api)[0] == signal


def test_h1_scan_enters_only_after_confirmation_and_writes_automatic_summary(tmp_path):
    spec = spec_with([h1_job()])
    run_generation(save(tmp_path / "spec.json", spec), tmp_path / "out", data_api=ConfirmData())
    _, report = load_previous(tmp_path / "out")
    row = report["rows"][0]
    assert row["status"] != "ERROR" and row["scan"]["signal_at_ms"] == CONFIRM_AT
    result = json.loads((tmp_path / "out/cases/scan/results/ReplayResult.json").read_text())
    entries = [x for x in result["ledger"] if x["kind"] == "ENTRY_FEE"]
    assert entries and entries[0]["event_start_ms"] == CONFIRM_AT
    assert (tmp_path / "out/cases/scan/results/StopCostAudit.json").exists()
    summary = json.loads((tmp_path / "out/IterationReview.json").read_text())["structured_summary"]
    assert summary["status"] == "REPLAY_COMPLETE" and not summary["strategy_admitted"]
    assert report["rows"][0]["net_return"] is None  # funding still unpriced


def test_h1_history_and_mode_are_preflight_requirements():
    with pytest.raises(ValueError, match="21 days"):
        validate_spec(spec_with([h1_job(decision_at_ms=HISTORY)]))
    job = h1_job()
    job["parameters"] = {**DUAL_PARAMETERS, "mode": "CONDITIONAL"}
    with pytest.raises(ValueError, match="H1 supports"):
        validate_spec(spec_with([job]))


def test_sampling_pairs_versions_on_identical_windows():
    job = h1_job()
    candidate = {
        k: job[k]
        for k in ("symbol", "split", "front_start_ms", "decision_at_ms", "evaluation_end_ms")
    }
    candidate["evaluation_end_ms"] = HISTORY + 30 * HOUR
    candidate["front_start_ms"] = STEP
    template = spec_with([job])
    spec = sample_generation(
        [candidate],
        1,
        9,
        2,
        "test",
        template["config"],
        template["cost_profile"],
        "fixture://",
        modes=("SCAN",),
        scan_ms=HOUR,
        strategies=("P01_DUAL_5M", "P01_DUAL_CONFIRM_5M"),
    )
    assert len(spec["jobs"]) == 2 and len({j["run_id"] for j in spec["jobs"]}) == 2
    assert spec["jobs"][0]["parameters"] == spec["jobs"][1]["parameters"]
    assert spec["jobs"][0]["front_start_ms"] - spec["jobs"][1]["front_start_ms"] == STEP


def test_parent_with_incomplete_data_is_not_eligible_even_if_batch_finished(tmp_path):
    api = ScanData()
    api.trade["volume"] = 0.0
    run_generation(
        save(tmp_path / "parent.json", spec_with([scan_job()])), tmp_path / "parent", data_api=api
    )
    _, report = load_previous(tmp_path / "parent")
    assert report["status"] == "COMPLETE" and report["rows"][0]["status"] == "INCOMPLETE_DATA"
    with pytest.raises(ValueError, match="incomplete-data"):
        prepare_h1_iteration(
            tmp_path / "parent", [], 1, 17, "test", 1, HOUR, observed_archives=[tmp_path / "parent"]
        )


def test_prepare_next_generation_excludes_consumed_and_non_train_windows(tmp_path):
    run_generation(
        save(tmp_path / "parent.json", spec_with([scan_job()])),
        tmp_path / "parent",
        data_api=ScanData(),
    )
    base = {
        k: h1_job()[k]
        for k in ("symbol", "split", "front_start_ms", "decision_at_ms", "evaluation_end_ms")
    }
    base = {
        **base,
        "front_start_ms": 1_625_097_600_000,
        "decision_at_ms": 1_625_097_600_000 + 22 * DAY,
        "evaluation_end_ms": 1_625_097_600_000 + 22 * DAY + 30 * HOUR,
    }
    outside = deepcopy(base) | {"symbol": "OTHER", "split": "VALIDATION"}
    next_spec = prepare_h1_iteration(
        tmp_path / "parent",
        [base, outside],
        1,
        17,
        "test",
        1,
        HOUR,
        observed_archives=[tmp_path / "parent"],
    )
    assert next_spec["generation"] == 2 and next_spec["parent_spec_hash"]
    assert {j["symbol"] for j in next_spec["jobs"]} == {"TOY"}
    assert {j["strategy"] for j in next_spec["jobs"]} == {"P01_DUAL_5M", "P01_DUAL_CONFIRM_5M"}
    with pytest.raises(ValueError, match="Not enough"):
        prepare_h1_iteration(
            tmp_path / "parent",
            [outside],
            1,
            17,
            "test",
            1,
            HOUR,
            observed_archives=[tmp_path / "parent"],
        )


def test_next_generation_inherits_non_default_parameters_and_scan_duration(tmp_path):
    parent_job = scan_job()
    parent_job["parameters"].update(side_policy="LONG", target_r="3")
    parent_spec = spec_with([parent_job])
    recovery_tag = "RECOVERY_MANIFEST_SHA256=" + "a" * 64
    parent_spec["changes"] = [recovery_tag]
    run_generation(
        save(tmp_path / "parent.json", parent_spec),
        tmp_path / "parent",
        data_api=ScanData(),
    )
    start = 1_625_097_600_000
    candidate = {
        "symbol": "TOY",
        "split": "TRAIN",
        "front_start_ms": start,
        "decision_at_ms": start + 22 * DAY,
        "evaluation_end_ms": start + 22 * DAY + 30 * HOUR,
    }
    spec = prepare_h1_iteration(
        tmp_path / "parent",
        [candidate],
        1,
        17,
        "test",
        1,
        HOUR,
        observed_archives=[tmp_path / "parent"],
    )
    assert all(
        j["parameters"]["side_policy"] == "LONG" and j["parameters"]["target_r"] == "3"
        for j in spec["jobs"]
    )
    assert all(j["parameters"]["scan_ms"] == HOUR for j in spec["jobs"])
    assert recovery_tag in spec["changes"]
    with pytest.raises(ValueError, match="scan_ms"):
        prepare_h1_iteration(
            tmp_path / "parent",
            [candidate],
            1,
            17,
            "test",
            1,
            2 * HOUR,
            observed_archives=[tmp_path / "parent"],
        )


def test_independent_receipted_archive_excludes_overlapping_train_window(tmp_path):
    parent = tmp_path / "parent"
    run_generation(
        save(tmp_path / "parent.json", spec_with([scan_job()])), parent, data_api=ScanData()
    )
    offset = 1_625_097_600_000
    api = ScanData()
    for frame in (api.trade, api.mark):
        frame["open_time"] += pd.Timedelta(milliseconds=offset)
    other_job = scan_job(
        front_start_ms=offset,
        decision_at_ms=offset + HISTORY,
        evaluation_end_ms=offset + HISTORY + 6 * HOUR,
    )
    other = tmp_path / "observed"
    run_generation(save(tmp_path / "other.json", spec_with([other_job])), other, data_api=api)
    candidate = {
        "symbol": "TOY",
        "split": "TRAIN",
        "front_start_ms": offset - DAY,
        "decision_at_ms": offset + HISTORY,
        "evaluation_end_ms": offset + HISTORY + 30 * HOUR,
    }
    with pytest.raises(ValueError, match="Not enough"):
        prepare_h1_iteration(parent, [candidate], 1, 17, "test", 1, HOUR, observed_archives=[other])
    next_start = other_job["evaluation_end_ms"]
    boundary = candidate | {
        "front_start_ms": next_start,
        "decision_at_ms": next_start + 22 * DAY,
        "evaluation_end_ms": next_start + 22 * DAY + 30 * HOUR,
    }
    with pytest.raises(ValueError, match="Not enough"):
        prepare_h1_iteration(parent, [boundary], 1, 17, "test", 1, HOUR, observed_archives=[other])
    with pytest.raises(ValueError, match="Explicit observed archives"):
        prepare_h1_iteration(parent, [candidate], 1, 17, "test", 1, HOUR, observed_archives=[])
    observed_case = other / "cases" / "scan" / "input"
    with pytest.raises(ValueError, match="Not enough"):
        prepare_h1_iteration(
            parent,
            [candidate],
            1,
            17,
            "test",
            1,
            HOUR,
            observed_archives=[parent],
            observed_cases=[observed_case],
        )
    with (observed_case / "history.json").open("a", encoding="utf-8") as history:
        history.write(" ")
    with pytest.raises(ValueError, match="case input checksum"):
        prepare_h1_iteration(
            parent,
            [candidate],
            1,
            17,
            "test",
            1,
            HOUR,
            observed_archives=[parent],
            observed_cases=[observed_case],
        )
    candidate["symbol"] = "OTHER"
    frozen = prepare_h1_iteration(
        parent, [candidate], 1, 17, "test", 1, HOUR, observed_archives=[other]
    )
    assert any("Observed archive spec=" in change for change in frozen["changes"])
    with (other / "BatchReport.json").open("a", encoding="utf-8") as report:
        report.write(" ")
    with pytest.raises(ValueError, match="checksum"):
        prepare_h1_iteration(parent, [candidate], 1, 17, "test", 1, HOUR, observed_archives=[other])
