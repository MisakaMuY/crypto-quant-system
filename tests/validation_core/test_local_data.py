import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from validation_core.contracts import canonical
from validation_core.local_data import (
    LocalCaseRequest,
    bars_from_frame,
    funding_observations,
    plan_local_p01,
    prepare_local_case,
    run_local_case,
)
from validation_core.replay import SimulationConfig
from validation_strategies.p01 import DEFAULT_PARAMETERS

STEP = 300_000


class MemoryData:
    def __init__(self):
        rows = []
        for i in range(21 * 288):
            p = 100 + i / 100
            rows.append(
                {
                    "open_time": pd.Timestamp(i * STEP, unit="ms", tz="UTC"),
                    "open": p,
                    "high": p + 0.1,
                    "low": p - 0.1,
                    "close": p,
                    "volume": 1.0,
                }
            )
        previous = rows[-2]["close"]
        rows[-1].update(
            open=previous,
            high=previous + 0.22,
            low=previous - 0.05,
            close=previous + 0.17,
            volume=2.0,
        )
        self.t = len(rows) * STEP
        entry = rows[-1]["close"]
        for i in range(48):
            rows.append(
                {
                    "open_time": pd.Timestamp(self.t + i * STEP, unit="ms", tz="UTC"),
                    "open": entry,
                    "high": entry + 2,
                    "low": entry - 0.01,
                    "close": entry + 1,
                    "volume": 1.0,
                }
            )
        self.trade = pd.DataFrame(rows)
        self.mark = self.trade.copy()
        self.mark["volume"] = 0.0
        self.funding = pd.DataFrame(
            [
                {
                    "funding_time": pd.Timestamp(self.t + 8, unit="ms", tz="UTC"),
                    "funding_interval_hours": 8,
                    "funding_rate": 0.0001,
                }
            ]
        )
        self.calls = []

    def load_klines(self, symbol, interval, start, end, kind, store_dir=None):
        self.calls.append((kind, start, end))
        frame = self.trade if kind == "trade" else self.mark
        return frame[
            (frame.open_time >= pd.Timestamp(start)) & (frame.open_time < pd.Timestamp(end))
        ].reset_index(drop=True)

    def load_funding(self, symbol, start, end, store_dir=None):
        self.calls.append(("funding", start, end))
        return self.funding.copy()


@pytest.fixture
def fixture():
    api = MemoryData()
    request = LocalCaseRequest(
        "local-toy",
        1,
        7,
        "TOY",
        0,
        api.t,
        api.t + 48 * STEP,
        "TRAIN",
        "synthetic-test",
        "BAR_CLOSE_ASSUMED",
    )
    return api, request, SimulationConfig()


def test_local_bridge_preserves_unpriced_funding_and_mark_identity(tmp_path, fixture):
    api, request, config = fixture
    case = tmp_path / "case"
    report = prepare_local_case(request, config, case, data_api=api)
    raw_funding = json.loads((case / "funding-unpriced.json").read_text())
    assert raw_funding[0]["timestamp_ms"] == api.t + 8
    assert raw_funding[0]["settlement_mark"] is None
    assert report["quality"]["funding_complete"] is False
    assert json.loads((case / "mark.json").read_text())[0]["volume"] is None
    assert report["quality"]["present_bars"] == {"history": 6048, "trade": 48, "mark": 48}
    assert len(api.calls) == 4
    with pytest.raises(FileExistsError):
        prepare_local_case(request, config, case, data_api=api)


def test_planning_never_opens_future_and_replay_checks_its_checksum(tmp_path, fixture, monkeypatch):
    api, request, config = fixture
    case, frozen = tmp_path / "case", tmp_path / "plugin"
    prepare_local_case(request, config, case, data_api=api)
    original = Path.read_bytes
    future = {case / name for name in ("trade.json", "mark.json", "funding-unpriced.json")}

    def guarded(path):
        if path in future:
            raise AssertionError("Planning opened future dataset")
        return original(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", guarded)
        result = plan_local_p01(case, dict(DEFAULT_PARAMETERS), frozen)
    assert result["decision"] == "LONG"
    (case / "trade.json").write_text("[]")
    with pytest.raises(ValueError, match="Source checksum"):
        run_local_case(case, frozen / "frozen.json", tmp_path / "results")


def test_missing_mark_stays_incomplete_and_empty_funding_not_complete(tmp_path, fixture):
    api, request, config = fixture
    api.mark = api.mark.iloc[:0]
    api.funding = api.funding.iloc[:0]
    case, frozen, output = tmp_path / "case", tmp_path / "plugin", tmp_path / "results"
    prepare_local_case(request, config, case, data_api=api)
    plan_local_p01(case, dict(DEFAULT_PARAMETERS), frozen)
    result = run_local_case(case, frozen / "frozen.json", output)
    assert result["status"] == "INCOMPLETE_DATA"
    report = json.loads((output / "ReplayResult.json").read_text())
    assert report["net_return"] is None and not report["cost_complete"]


@pytest.mark.parametrize("bad", ["final", "availability", "cost_complete"])
def test_unsupported_research_assumptions_fail_before_data_access(tmp_path, fixture, bad):
    api, request, config = fixture
    if bad == "final":
        request = replace(request, split="SEALED_OOS")
    if bad == "availability":
        request = replace(request, availability_model="MEASURED_REALTIME")
    if bad == "cost_complete":
        config = replace(config, funding_complete=True)
    with pytest.raises(ValueError):
        prepare_local_case(request, config, tmp_path / "case", data_api=api)
    assert api.calls == [] and not (tmp_path / "case").exists()


def test_leveraged_risk_budget_runs_through_local_bridge(tmp_path, fixture):
    api, request, _ = fixture
    config = SimulationConfig(
        sizing_mode="RISK_BUDGET", risk_fraction="0.01", gross_leverage_cap="3",
        exchange_leverage="3",
    )  # fmt: skip
    case, frozen, output = tmp_path / "case", tmp_path / "plugin", tmp_path / "results"
    prepare_local_case(request, config, case, data_api=api)
    plan_local_p01(case, dict(DEFAULT_PARAMETERS), frozen)
    run_local_case(case, frozen / "frozen.json", output)
    report = json.loads((output / "ReplayResult.json").read_text())
    assert report["sizing_mode"] == "RISK_BUDGET" and report["status"] == "CLOSED"
    notional, margin = Decimal(report["notional"]), Decimal(report["margin"])
    assert notional <= 3 * Decimal(report["initial_equity"]) and margin == notional / 3
    assert Decimal(report["risk_amount"]) <= Decimal("1")  # 1% of 100 USDT
    assert report["r_multiple"] is not None and report["liquidation_price"] is not None
    assert report["net_return"] is None  # leverage does not make unknown funding complete


@pytest.mark.parametrize("bad", ["duplicate", "future", "nan", "naive", "submillisecond"])
def test_invalid_local_history_is_not_silently_repaired(fixture, bad):
    api, request, _ = fixture
    frame = api.trade.iloc[:3].copy()
    if bad == "duplicate":
        frame = pd.concat([frame, frame.iloc[-1:]], ignore_index=True)
    if bad == "future":
        frame.loc[2, "open_time"] = pd.Timestamp(request.decision_at_ms, unit="ms", tz="UTC")
    if bad == "nan":
        frame.loc[2, "close"] = float("nan")
    if bad == "naive":
        frame["open_time"] = frame.open_time.dt.tz_localize(None)
    if bad == "submillisecond":
        # Construct the invalid input at ns precision; pandas 3 rejects inserting
        # this value into a us column before the bridge can validate it.
        frame["open_time"] = frame.open_time.dt.as_unit("ns")
        frame.loc[2, "open_time"] += pd.Timedelta(nanoseconds=1)
    with pytest.raises(ValueError):
        bars_from_frame(frame, 0, request.decision_at_ms, "trade")


@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
@pytest.mark.parametrize("kind", ["trade", "mark", "funding"])
def test_parquet_time_units_preserve_exact_epoch_milliseconds(tmp_path, fixture, unit, kind):
    api, _, _ = fixture
    start = 1_704_067_200_000  # 2024-01-01T00:00:00Z
    if kind == "funding":
        frame, column = api.funding.copy(), "funding_time"
        times = [start + (1000 if unit == "s" else 1008)]
    else:
        frame, column = api.trade.iloc[:3].copy(), "open_time"
        times = [start + i * STEP for i in range(3)]
    frame[column] = pd.Series(pd.to_datetime(times, unit="ms", utc=True)).dt.as_unit(unit)
    path = tmp_path / "timestamps.parquet"
    frame.to_parquet(path, index=False)
    loaded = pd.read_parquet(path)
    # Parquet represents seconds as milliseconds; us/ns remain distinct.
    assert loaded[column].dt.unit == ("ms" if unit == "s" else unit)
    for source in (frame, loaded):
        if kind == "funding":
            events = funding_observations(source, start, start + 3 * STEP)
            assert [event["timestamp_ms"] for event in events] == times
        else:
            bars = bars_from_frame(source, start, start + 3 * STEP, kind)
            assert [bar.start_ms for bar in bars] == times
            assert [bar.end_ms for bar in bars] == [at + STEP for at in times]


@pytest.mark.parametrize("unit,offset_ns", [("us", 1000), ("ns", 1)])
@pytest.mark.parametrize("kind", ["trade", "funding"])
def test_submillisecond_times_rejected_without_truncation(fixture, unit, offset_ns, kind):
    api, request, _ = fixture
    if kind == "funding":
        frame, column = api.funding.copy(), "funding_time"
    else:
        frame, column = api.trade.iloc[:3].copy(), "open_time"
    frame[column] = frame[column].dt.as_unit(unit)
    frame.loc[0, column] += pd.Timedelta(nanoseconds=offset_ns)
    with pytest.raises(ValueError, match="Timestamp must retain exact milliseconds"):
        if kind == "funding":
            funding_observations(frame, request.decision_at_ms, request.evaluation_end_ms)
        else:
            bars_from_frame(frame, 0, request.decision_at_ms, kind)


def test_history_gap_is_counted_then_rejected_by_plugin(tmp_path, fixture):
    api, request, config = fixture
    api.trade = api.trade.drop(index=5)
    case = tmp_path / "case"
    result = prepare_local_case(request, config, case, data_api=api)
    assert result["quality"]["present_bars"]["history"] == 6047
    with pytest.raises(ValueError, match="Insufficient"):
        plan_local_p01(case, dict(DEFAULT_PARAMETERS), tmp_path / "plugin")


def test_optional_local_receipt_tampering_is_detected_first(tmp_path, fixture):
    api, request, config = fixture
    case, frozen = tmp_path / "case", tmp_path / "plugin"
    prepare_local_case(request, config, case, data_api=api)
    plan_local_p01(case, dict(DEFAULT_PARAMETERS), frozen)
    (frozen / "LocalDataReceipt.json").write_text("{}")
    (case / "trade.json").unlink()
    with pytest.raises(ValueError, match="archive changed"):
        run_local_case(case, frozen / "frozen.json", tmp_path / "results")


def test_real_data_api_parquet_and_cli_roundtrip(tmp_path, fixture, monkeypatch, capsys):
    from data import store
    from validation_core.__main__ import main

    api, request, config = fixture
    root = tmp_path / "data"
    for kind, frame in (("trade", api.trade), ("mark", api.mark), ("funding", api.funding)):
        path = store.month_path(root, kind, "TOY", "1970-01", None if kind == "funding" else "5m")
        store.write_month(frame, path)
    for name, value in (
        ("request", request),
        ("config", config),
        ("parameters", dict(DEFAULT_PARAMETERS)),
    ):
        (tmp_path / f"{name}.json").write_text(canonical(value))
    case, frozen, results = tmp_path / "case", tmp_path / "plugin", tmp_path / "results"
    commands = [
        [
            "prepare-local",
            "--request",
            str(tmp_path / "request.json"),
            "--config",
            str(tmp_path / "config.json"),
            "--store-dir",
            str(root),
            "--output",
            str(case),
        ],
        [
            "plan-local-p01",
            "--case",
            str(case),
            "--parameters",
            str(tmp_path / "parameters.json"),
            "--output",
            str(frozen),
        ],
        [
            "run-local",
            "--case",
            str(case),
            "--frozen",
            str(frozen / "frozen.json"),
            "--output",
            str(results),
        ],
    ]
    for args in commands:
        monkeypatch.setattr("sys.argv", ["validation_core", *args])
        assert main() == 0
        response = json.loads(capsys.readouterr().out)
    assert response["status"] == "CLOSED"
    report = json.loads((results / "ReplayResult.json").read_text())
    assert "TARGET" in report["reason_codes"]
    assert report["net_return"] is None and report["net_pnl"] is None
    assert report["sizing_mode"] == "FIXED_CAPITAL" and report["initial_equity"] == "100"
    assert (results / "LocalDataReceipt.json").is_file()
