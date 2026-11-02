import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from tests.validation_core.test_local_data import MemoryData
from validation_core.contracts import canonical
from validation_core.costs import DEFAULT_COST_PROFILE
from validation_core.local_data import (
    LIMITATIONS,
    LocalCaseRequest,
    plan_local_p01,
    prepare_local_case,
    run_local_case,
)
from validation_core.replay import FundingEvent, SimulationConfig
from validation_strategies.p01 import DEFAULT_PARAMETERS


@pytest.fixture
def inputs():
    api = MemoryData()
    # Keep first two future bars below target, so the funding event precedes exit.
    rows = api.trade.index[api.trade.open_time >= api.trade.open_time.iloc[6048]][:2]
    entry = api.trade.loc[rows[0], "open"]
    for frame in (api.trade, api.mark):
        frame.loc[rows, "high"] = entry + 0.05
        frame.loc[rows, "close"] = entry
    request = LocalCaseRequest(
        "cost-scenario-toy",
        1,
        7,
        "TOY",
        0,
        api.t,
        api.t + 14_400_000,
        "TRAIN",
        "synthetic-v02",
        "BAR_CLOSE_ASSUMED",
    )
    profile = replace(
        DEFAULT_COST_PROFILE,
        profile_id="fictional-cost-scenario",
        fee_venue="OKX",
        fee_source_uri="fixture://not-actual-fees",
        funding_mode="EXPLICIT_EVENTS",
        funding_venue="OKX",
        funding_source_uri="fixture://not-actual-funding",
        funding_interval_ms=3_600_000,
    )
    return api, request, SimulationConfig(), profile


def complete_case(tmp_path, inputs, rate="0.0001", config=None):
    api, request, default_config, profile = inputs
    case, plugin, result = tmp_path / "input", tmp_path / "plugin", tmp_path / "results"
    prepare_local_case(
        request,
        config or default_config,
        case,
        data_api=api,
        cost_profile=profile,
        funding_events=(FundingEvent(api.t + 300_000, rate, "160"),),
    )
    plan_local_p01(case, dict(DEFAULT_PARAMETERS), plugin)
    response = run_local_case(case, plugin / "frozen.json", result)
    return response, json.loads((result / "ReplayResult.json").read_text())


def test_default_keeps_binance_source_and_okx_target_distinct(tmp_path, inputs):
    api, request, config, _ = inputs
    prepared = prepare_local_case(request, config, tmp_path / "case", data_api=api)
    quality = prepared["quality"]
    assert quality["cost_profile"]["market_data_venue"] == "BINANCE_USDM"
    assert quality["cost_profile"]["execution_venue"] == "OKX"
    assert quality["cost_profile"]["fee_venue"] == "UNVERIFIED"
    assert "TARGET_VENUE_DIFFERS_FROM_HISTORICAL_DATA" in quality["limitations"]
    assert not quality["funding_complete"]


@pytest.mark.parametrize("rate", ["0.0001", "-0.0002"])
def test_external_signed_funding_config_changes_model_not_completeness(tmp_path, inputs, rate):
    response, result = complete_case(tmp_path, inputs, rate)
    entries = [x for x in result["ledger"] if x["kind"] == "FUNDING"]
    assert len(entries) == 1
    assert Decimal(entries[0]["cashflow"]) == -Decimal(rate) * Decimal(result["quantity"]) * 160
    assert "CROSS_VENUE_COST_SCENARIO" in response["quality"]["limitations"]
    assert result["status"] == "CLOSED" and result["net_return"] is None
    assert not result["cost_complete"]


def test_fee_rate_changes_by_config_without_replay_algorithm_change(tmp_path, inputs):
    _, request, config, _ = inputs
    _, free = complete_case(tmp_path / "a", inputs, config=replace(config, taker_fee="0"))
    _, paid = complete_case(tmp_path / "b", inputs, config=replace(config, taker_fee="0.001"))
    assert sum(Decimal(x["cashflow"]) for x in free["ledger"] if x["kind"].endswith("FEE")) == 0
    assert sum(Decimal(x["cashflow"]) for x in paid["ledger"] if x["kind"].endswith("FEE")) < 0
    a = json.loads((tmp_path / "a/input/manifest.json").read_text())
    b = json.loads((tmp_path / "b/input/manifest.json").read_text())
    assert a["simulation_config_hash"] != b["simulation_config_hash"]
    assert a["run_id"] == b["run_id"] == request.run_id


def test_funding_file_not_read_by_planning_then_tampering_rejected(tmp_path, inputs, monkeypatch):
    api, request, config, profile = inputs
    case, plugin = tmp_path / "case", tmp_path / "plugin"
    prepare_local_case(
        request,
        config,
        case,
        data_api=api,
        cost_profile=profile,
        funding_events=(FundingEvent(api.t + 300_000, "0.001", "160"),),
    )
    original = Path.read_bytes

    def guarded(path):
        if path in {case / name for name in ("funding.json", "trade.json", "mark.json")}:
            raise AssertionError("Planning must not open future cost/market data")
        return original(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", guarded)
        plan_local_p01(case, dict(DEFAULT_PARAMETERS), plugin)
    (case / "funding.json").write_text("[]")
    with pytest.raises(ValueError, match="Source checksum mismatch: FUNDING"):
        run_local_case(case, plugin / "frozen.json", tmp_path / "result")


@pytest.mark.parametrize("bad", ["missing_file", "discarded_file", "out_of_window", "duplicate"])
def test_funding_input_errors_fail_before_data_api(tmp_path, inputs, bad):
    api, request, config, profile = inputs
    event = FundingEvent(api.t + 300_000, "0.001", "160")
    events = (event,)
    if bad == "missing_file":
        events = None
    if bad == "discarded_file":
        profile = DEFAULT_COST_PROFILE
    if bad == "out_of_window":
        events = (replace(event, timestamp_ms=request.evaluation_end_ms),)
    if bad == "duplicate":
        events = (event, event)
    with pytest.raises(ValueError):
        prepare_local_case(
            request,
            config,
            tmp_path / "case",
            data_api=api,
            cost_profile=profile,
            funding_events=events,
        )
    assert api.calls == []


def test_cadence_or_empty_events_cannot_infer_complete_funding(tmp_path, inputs):
    api, request, config, profile = inputs
    report = prepare_local_case(
        request,
        config,
        tmp_path / "case",
        data_api=api,
        cost_profile=replace(profile, funding_interval_ms=28_800_000),
        funding_events=(),
    )
    assert report["quality"]["explicit_funding_input_events"] == 0
    assert not report["quality"]["funding_complete"]
    assert json.loads((tmp_path / "case/funding.json").read_text()) == []


@pytest.mark.parametrize(
    "change",
    [
        {"market_data_venue": "UNKNOWN"},
        {"funding_interval_ms": 0},
        {"funding_interval_ms": True},
        {"funding_mode": "ASSUME_ZERO"},
    ],
)
def test_profile_does_not_relabel_data_or_silently_make_up_funding(change):
    with pytest.raises(ValueError):
        replace(DEFAULT_COST_PROFILE, **change)


def test_cost_profile_archive_is_bound_to_frozen_case(tmp_path, inputs):
    api, request, config, _ = inputs
    case, plugin = tmp_path / "case", tmp_path / "plugin"
    prepare_local_case(request, config, case, data_api=api)
    plan_local_p01(case, dict(DEFAULT_PARAMETERS), plugin)
    (case / "CostProfile.json").write_text("{}")
    (case / "trade.json").unlink()
    with pytest.raises(ValueError, match="cost profile changed"):
        run_local_case(case, plugin / "frozen.json", tmp_path / "result")


def test_venue_labels_cannot_be_swapped_onto_another_frozen_case(tmp_path, inputs):
    api, request, config, _ = inputs
    first, second, plugin = tmp_path / "first", tmp_path / "second", tmp_path / "plugin"
    prepare_local_case(request, config, first, data_api=api)
    prepare_local_case(
        request,
        config,
        second,
        data_api=api,
        cost_profile=replace(DEFAULT_COST_PROFILE, execution_venue="BINANCE_USDM"),
    )
    plan_local_p01(first, dict(DEFAULT_PARAMETERS), plugin)
    (second / "trade.json").unlink()
    with pytest.raises(ValueError, match="provenance does not match"):
        run_local_case(second, plugin / "frozen.json", tmp_path / "result")


def test_bridge_v01_archives_stay_legacy_without_relabeling(tmp_path, inputs):
    api, request, config, _ = inputs
    case, plugin = tmp_path / "case", tmp_path / "plugin"
    prepare_local_case(request, config, case, data_api=api)
    path = case / "LocalDataReceipt.json"
    receipt = json.loads(path.read_text())
    receipt["bridge_version"] = "0.1.0"
    del receipt["files"]["CostProfile.json"]
    for name in ("cost_profile", "explicit_funding_input_events", "raw_funding_observations_venue"):
        del receipt["quality"][name]
    receipt["quality"]["limitations"] = LIMITATIONS
    path.write_text(canonical(receipt) + "\n")
    (case / "CostProfile.json").unlink()
    plan_local_p01(case, dict(DEFAULT_PARAMETERS), plugin)
    result = run_local_case(case, plugin / "frozen.json", tmp_path / "result")
    assert "cost_profile" not in result["quality"]


def test_cli_passes_external_profile_and_funding_without_network(
    tmp_path, inputs, monkeypatch, capsys
):
    import data
    from validation_core.__main__ import main

    api, request, config, profile = inputs
    monkeypatch.setattr(data, "load_klines", api.load_klines)
    monkeypatch.setattr(data, "load_funding", api.load_funding)
    for name, payload in (
        ("request", request),
        ("config", config),
        ("profile", profile),
        ("funding", (FundingEvent(api.t + 300_000, "0.001", "160"),)),
    ):
        (tmp_path / f"{name}.json").write_text(canonical(payload))
    argv = ["validation_core", "prepare-local", "--output", str(tmp_path / "case")]
    for flag, name in (
        ("request", "request"),
        ("config", "config"),
        ("cost-profile", "profile"),
        ("funding-events", "funding"),
    ):
        argv += [f"--{flag}", str(tmp_path / f"{name}.json")]
    monkeypatch.setattr("sys.argv", argv)
    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["quality"]["explicit_funding_input_events"] == 1
    assert "CROSS_VENUE_COST_SCENARIO" in result["quality"]["limitations"]
