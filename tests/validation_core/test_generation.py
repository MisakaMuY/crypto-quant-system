import json
from copy import deepcopy
from dataclasses import asdict

import pytest

from tests.validation_core.test_local_data import MemoryData
from validation_core.contracts import canonical, digest
from validation_core.costs import DEFAULT_COST_PROFILE
from validation_core.generation import load_previous, run_generation, sample_generation
from validation_core.replay import SimulationConfig
from validation_strategies.p01_dual import DUAL_PARAMETERS


def specification(api):
    jobs = []
    for mode in ("IMMEDIATE", "CONDITIONAL"):
        jobs.append(
            {
                "run_id": mode,
                "symbol": "TOY",
                "front_start_ms": 0,
                "decision_at_ms": api.t,
                "evaluation_end_ms": api.t + 6 * 3_600_000,
                "split": "TRAIN",
                "strategy": "P01_DUAL_5M",
                "parameters": dict(DUAL_PARAMETERS, mode=mode),
            }
        )
    return {
        "version": "0.1.0",
        "generation": 1,
        "seed": 7,
        "code_version": "synthetic-test",
        "parent_spec_hash": None,
        "changes": [],
        "universe_source": "fixture://eligible",
        "config": asdict(SimulationConfig()),
        "cost_profile": asdict(DEFAULT_COST_PROFILE),
        "jobs": jobs,
    }


def save(path, spec):
    path.write_text(canonical(spec), encoding="utf-8")
    return path


def test_batch_freezes_before_data_access_and_keeps_failures_nulls_and_no_trade(tmp_path):
    output = tmp_path / "batch"

    class Data(MemoryData):
        def load_klines(self, symbol, *args, **kwargs):
            assert (output / "GenerationSpec.json").is_file()
            if symbol == "BAD":
                raise OSError("Unavailable historical data")
            return super().load_klines(symbol, *args, **kwargs)

    api = Data()
    spec = specification(api)
    spec["jobs"].append({**deepcopy(spec["jobs"][0]), "run_id": "failure", "symbol": "BAD"})
    response = run_generation(save(tmp_path / "spec.json", spec), output, data_api=api)
    _, report = load_previous(output)
    assert response["case_count"] == 3
    assert report["summary"]["status_counts"] == {"CLOSED": 1, "ERROR": 1, "NO_TRADE": 1}
    assert report["summary"]["mean_case_net_return"] is None
    assert report["summary"]["closed_trade_win_rate"] is None
    assert report["summary"]["ranking_allowed"] is False
    assert report["rows"][0]["net_return"] is None
    assert report["rows"][1]["net_return"] == "0"
    assert report["rows"][2]["error"]["type"] == "OSError"
    assert report["rows"][1]["quality"]["funding_complete"] is False
    assert len(report["groups"]) == 3
    review = json.loads((output / "analysis" / "FailureReview.json").read_bytes())
    assert (
        review["historical_cases"] == 3
        and review["category_counts"]["DATA_OR_REPLAY_INCOMPLETE"] == 1
    )
    assert (output / "analysis" / "ReviewReceipt.json").is_file()
    with pytest.raises(FileExistsError):
        run_generation(tmp_path / "spec.json", output, data_api=api)


def test_next_generation_requires_parent_changes_and_consumed_windows_are_regression(tmp_path):
    api = MemoryData()
    first = specification(api)
    run_generation(save(tmp_path / "first.json", first), tmp_path / "g1", data_api=api)
    second = deepcopy(first)
    second.update(generation=2, parent_spec_hash=digest(first), changes=["Review first-gen exits"])
    calls = len(api.calls)
    with pytest.raises(ValueError, match="REGRESSION"):
        run_generation(
            save(tmp_path / "next.json", second),
            tmp_path / "g2",
            previous=tmp_path / "g1",
            data_api=api,
        )
    assert len(api.calls) == calls and not (tmp_path / "g2").exists()
    for job in second["jobs"]:
        job["split"] = "REGRESSION"
    run_generation(
        save(tmp_path / "next.json", second),
        tmp_path / "g2",
        previous=tmp_path / "g1",
        data_api=api,
    )
    _, report = load_previous(tmp_path / "g2")
    assert report["generation"] == 2 and report["blindness_guarantee"] is False
    (tmp_path / "g1" / "BatchReport.json").write_text("{}")
    with pytest.raises(ValueError, match="checksum"):
        load_previous(tmp_path / "g1")


@pytest.mark.parametrize("bad", ["path", "duplicate", "split", "leverage", "sealed"])
def test_invalid_batch_fails_before_data_or_output(tmp_path, bad):
    api = MemoryData()
    spec = specification(api)
    if bad == "path":
        spec["jobs"][0]["run_id"] = "../outside"
    if bad == "duplicate":
        spec["jobs"][1]["run_id"] = spec["jobs"][0]["run_id"]
    if bad == "split":
        spec["jobs"][1]["split"] = "VALIDATION"
    if bad == "leverage":
        spec["config"]["exchange_leverage"] = "20"
    if bad == "sealed":
        spec["jobs"][0]["split"] = "SEALED_OOS"
    with pytest.raises(ValueError):
        run_generation(save(tmp_path / "spec.json", spec), tmp_path / "output", data_api=api)
    assert not api.calls and not (tmp_path / "output").exists()


def test_seeded_sampling_is_order_stable_distinct_coin_and_paired_modes():
    spec = specification(MemoryData())
    base = {
        k: spec["jobs"][0][k]
        for k in ("symbol", "front_start_ms", "decision_at_ms", "evaluation_end_ms", "split")
    }
    candidates = [{**base, "symbol": f"TOY{x}"} for x in range(40)]
    args = (30, 7, 1, "synthetic", spec["config"], spec["cost_profile"], "fixture://coins")
    first = sample_generation(candidates, *args)
    assert first == sample_generation(list(reversed(candidates)), *args)
    assert len(first["jobs"]) == 60 and len({j["symbol"] for j in first["jobs"]}) == 30
    assert {j["parameters"]["mode"] for j in first["jobs"]} == {"IMMEDIATE", "CONDITIONAL"}
    with pytest.raises(ValueError, match="distinct"):
        sample_generation(candidates[:2], *args)


def test_generation_cli_has_a_working_json_contract(tmp_path, monkeypatch, capsys):
    from validation_core.__main__ import main

    spec = specification(MemoryData())
    # Exercise a fully offline error report through the real CLI rather than fabricating returns.
    path = save(tmp_path / "spec.json", spec)
    monkeypatch.setattr(
        "sys.argv",
        [
            "validation_core",
            "run-generation",
            "--spec",
            str(path),
            "--output",
            str(tmp_path / "out"),
            "--store-dir",
            str(tmp_path / "empty-data"),
        ],
    )
    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["case_count"] == 2 and result["status_counts"] == {"ERROR": 2}
    assert result["mean_case_net_return"] is None
