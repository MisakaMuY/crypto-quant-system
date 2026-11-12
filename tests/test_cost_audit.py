import json
from hashlib import sha256

import pytest

from research.cost_audit import _components, audit_batch, write_audit
from tests.validation_core.test_generation import save, specification
from tests.validation_core.test_local_data import MemoryData
from validation_core.contracts import canonical
from validation_core.generation import run_generation


@pytest.fixture
def batch(tmp_path):
    api = MemoryData()
    root = tmp_path / "batch"
    run_generation(save(tmp_path / "spec.json", specification(api)), root, data_api=api)
    return root


def test_audit_reproduces_ledger_keeps_unpriced_cost_unknown_and_never_overwrites(batch, tmp_path):
    old = {p: sha256(p.read_bytes()).hexdigest() for p in batch.rglob("*") if p.is_file()}
    output = tmp_path / "audit"
    report = write_audit(batch, output)
    assert report["closed_cases_reproduced"] == 1
    assert report["ranking_allowed"] is report["historical_validation_success"] is False
    row = report["case_rows"][0]
    assert row["net_return"] is None and row["cost_complete"] is False
    assert row["explicit_priced_funding_cashflow"] is None
    assert row["funding_coverage_verified"] is False
    assert row["assumed_fee_cashflow"] < 0
    assert row["frozen_replay_reproduced"] is True
    receipt = json.loads((output / "CostAuditReceipt.json").read_bytes())
    assert (
        receipt["files"]["CostAudit.json"]
        == sha256((output / "CostAudit.json").read_bytes()).hexdigest()
    )
    with pytest.raises(FileExistsError):
        write_audit(batch, output)
    assert old == {p: sha256(p.read_bytes()).hexdigest() for p in old}


@pytest.mark.parametrize("target", ["input/funding-unpriced.json", "results/ReplayResult.json"])
def test_source_or_ledger_corruption_is_rejected(batch, target):
    path = batch / "cases/IMMEDIATE" / target
    if target.startswith("input"):
        path.write_text("[] ", encoding="utf-8")
    else:
        result = json.loads(path.read_bytes())
        result["ledger"][0]["cashflow"] = "-99"
        path.write_text(canonical(result), encoding="utf-8")
    with pytest.raises(ValueError):
        audit_batch(batch)


@pytest.mark.parametrize("split", ["VALIDATION", "FORWARD_RESEARCH", "SEALED_OOS"])
def test_disallowed_splits_rejected_before_any_outcome_read(tmp_path, monkeypatch, split):
    (tmp_path / "GenerationSpec.json").write_text(canonical({"jobs": [{"split": split}]}))

    def forbidden(*args):
        pytest.fail("Outcomes opened before split preflight")

    monkeypatch.setattr("research.cost_audit.load_previous", forbidden)
    with pytest.raises(ValueError, match="TRAIN/REGRESSION"):
        audit_batch(tmp_path)


def test_funding_boundaries_are_not_treated_as_exact_settlement_and_cost_not_double_counted():
    result = {
        "ledger": [
            {"kind": "ENTRY_FEE", "event_start_ms": 100, "event_end_ms": 100, "cashflow": "-1"},
            {"kind": "EXIT_PNL", "event_start_ms": 400, "event_end_ms": 500, "cashflow": "10"},
            {"kind": "EXIT_FEE", "cashflow": "-1"},
        ],
        "modeled_pnl": "8",
        "modeled_return": ".08",
        "initial_equity": "100",
        "net_return": None,
        "cost_complete": False,
        "slippage_sensitivity": [],
    }
    observations = [
        {"timestamp_ms": t, "rate": ".0001", "settlement_mark": None}
        for t in (99, 100, 101, 400, 500, 501)
    ]
    report = _components(result, observations)
    assert report["funding_observations_definitely_held_ms"] == [101]
    assert report["funding_observations_boundary_uncertain_ms"] == [100, 400, 500]
    assert report["funding_observations_outside_holding_ms"] == [99, 501]
    assert report["price_pnl_after_modeled_slippage"] + report["assumed_fee_cashflow"] == 8
    assert report["net_return"] is None


def test_sealed_calendar_cannot_be_disguised_as_regression(tmp_path, monkeypatch):
    (tmp_path / "GenerationSpec.json").write_text(
        canonical(
            {
                "jobs": [
                    {
                        "split": "REGRESSION",
                        "front_start_ms": 1767225600000,
                        "evaluation_end_ms": 1767312000000,
                    }
                ]
            }
        )
    )

    def forbidden(*args):
        pytest.fail("Sealed outcomes read")

    monkeypatch.setattr("research.cost_audit.load_previous", forbidden)
    with pytest.raises(ValueError, match="Sealed calendar"):
        audit_batch(tmp_path)


def test_receipted_batch_cannot_redirect_to_an_external_case(batch):
    path = batch / "BatchReport.json"
    report = json.loads(path.read_bytes())
    report["rows"][0]["artifact_dir"] = "../external"
    path.write_text(canonical(report))
    receipt_path = batch / "BatchReceipt.json"
    receipt = json.loads(receipt_path.read_bytes())
    receipt["files"][path.name] = sha256(path.read_bytes()).hexdigest()
    receipt_path.write_text(canonical(receipt))
    with pytest.raises(ValueError, match="escaped archive"):
        audit_batch(batch)
