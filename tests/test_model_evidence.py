"""Evidence integrity, development boundaries, and cheap repeat polling."""

import json
import shutil
from hashlib import sha256
from pathlib import Path

import pytest

from research.model_evidence import checked_report, observations, register_model_report


def archive(folder, *, status="CLOSED", at=1700000000000, artifact="case"):
    folder.mkdir(parents=True)
    job = {"run_id": "r1", "decision_at_ms": at, "symbol": "BTCUSDT"}
    spec = {"split": "REGRESSION", "jobs": [job], "parameters_sha256": "frozen"}
    row = {
        "source_run_id": "r1",
        "split": "REGRESSION",
        "decision_at_ms": at,
        "symbol": "BTCUSDT",
        "status": status,
        "artifact_dir": artifact,
        "reason_codes": ["TEST"],
        "cost_complete": False,
    }
    report = {
        "kind": "FROZEN_MULTIFACTOR_REGRESSION_V1",
        "split": "REGRESSION",
        "formal_admission": False,
        "strategy": "model",
        "strategy_version": "0.1",
        "rows": [row],
    }
    files = {
        "Selection.json": spec,
        "RegressionReport.json": report,
        "case/plugin/HistoryPrefix.json": [1, 2],
        "case/input/config.json": {"fee": 0.001},
        "case/results/ReplayResult.json": {"ledger": []},
    }
    hashes = {}
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        hashes[name] = sha256(path.read_bytes()).hexdigest()
    (folder / "Receipt.json").write_text(json.dumps({"files": hashes}), encoding="utf-8")
    return folder


def test_idempotence_and_case_dedup(tmp_path):
    a = archive(tmp_path / "a")
    b = tmp_path / "b"
    shutil.copytree(a, b)
    registry = tmp_path / "registry.json"
    register_model_report(a, "REGRESSION", registry=registry)
    register_model_report(a, "REGRESSION", registry=registry)
    register_model_report(b, "REGRESSION", registry=registry)
    assert len(json.loads(registry.read_bytes())) == 2
    assert len(observations(registry)) == 1


@pytest.mark.parametrize("status,expected", [("NO_TRADE", 0), ("INPUT_OR_EVALUATION_ERROR", 1)])
def test_no_trade_does_not_pad_evidence_and_errors_are_retained(tmp_path, status, expected):
    folder = archive(tmp_path / "a", status=status)
    registry = tmp_path / "registry.json"
    register_model_report(folder, "REGRESSION", registry=registry)
    assert len(observations(registry)) == expected


def test_polling_does_not_reread_case_files(tmp_path, monkeypatch):
    folder = archive(tmp_path / "a")
    registry = tmp_path / "registry.json"
    register_model_report(folder, "REGRESSION", registry=registry)
    original = Path.read_bytes

    def guard(path):
        if "case" in path.parts:
            pytest.fail("Poll reread large case artifact")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", guard)
    assert len(observations(registry)) == 1


@pytest.mark.parametrize(
    "filename", ["RegressionReport.json", "Receipt.json", "CollectorObservations.json"]
)
def test_tampered_registered_evidence_rejected(tmp_path, filename):
    folder = archive(tmp_path / "a")
    registry = tmp_path / "registry.json"
    register_model_report(folder, "REGRESSION", registry=registry)
    with (folder / filename).open("ab") as f:
        f.write(b" ")
    with pytest.raises(ValueError, match="changed"):
        observations(registry)


def test_sealed_declaration_rejected_before_outcomes(tmp_path):
    folder = archive(tmp_path / "a", at=1770000000000)
    (folder / "RegressionReport.json").unlink()
    with pytest.raises(ValueError, match="TRAIN calendar"):
        checked_report(folder, "REGRESSION")


def test_case_path_cannot_escape_receipt(tmp_path):
    folder = archive(tmp_path / "a", artifact="../outside")
    with pytest.raises(ValueError, match="escaped"):
        register_model_report(folder, "REGRESSION", registry=tmp_path / "registry.json")


def test_unfinished_paper_not_collected(tmp_path):
    folder = tmp_path / "paper"
    folder.mkdir()
    data = {
        "ExperimentSpec.json": {},
        "PaperExperimentReport.json": {"venue": "LOCAL_PAPER", "experiment_finished": False},
    }
    hashes = {}
    for name, value in data.items():
        path = folder / name
        path.write_text(json.dumps(value), encoding="utf-8")
        hashes[name] = sha256(path.read_bytes()).hexdigest()
    (folder / "PaperExperimentReceipt.json").write_text(json.dumps({"files": hashes}))
    with pytest.raises(ValueError, match="finished credential-free"):
        register_model_report(folder, "PAPER", registry=tmp_path / "registry.json")
