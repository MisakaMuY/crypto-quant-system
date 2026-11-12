"""Register immutable model experiment reports for the existing review collector."""

import json
import os
from hashlib import sha256
from pathlib import Path

from execution.runtime_store import exclusive_file
from validation_core.contracts import canonical, digest

REGISTRY = (
    Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CryptoQuantSystem/model-reviews.json"
)


def checked_report(folder: Path, kind: str, *, full=True):
    names = {
        "REGRESSION": ("RegressionReport.json", "Selection.json"),
        "PAPER": ("PaperExperimentReport.json", "ExperimentSpec.json"),
    }
    if kind not in names:
        raise ValueError("Unknown model evidence kind")
    receipt_path = folder / (
        "Receipt.json" if kind == "REGRESSION" else "PaperExperimentReceipt.json"
    )
    # Inspect the declared development calendar before opening outcome files.
    spec = json.loads((folder / names[kind][1]).read_bytes())
    if kind == "REGRESSION":
        jobs = spec.get("jobs", [])
        if (
            spec.get("split") != "REGRESSION"
            or not jobs
            or any(not 1_609_459_200_000 <= j["decision_at_ms"] < 1_735_689_600_000 for j in jobs)
        ):
            raise ValueError("Model development evidence crossed the TRAIN calendar")
    receipt = json.loads(receipt_path.read_bytes())
    files = receipt["files"]
    if not set(names[kind]) <= files.keys():
        raise ValueError("Model evidence receipt omits required reports")
    for name, expected in files.items():
        path = (folder / name).resolve()
        if not path.is_relative_to(folder.resolve()) or path.suffix not in {".json", ".sqlite3"}:
            raise ValueError("Model evidence file escaped its archive")
        if full or name in names[kind]:
            if sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError("Registered model evidence changed")
    report = json.loads((folder / names[kind][0]).read_bytes())
    spec = json.loads((folder / names[kind][1]).read_bytes())
    if kind == "REGRESSION":
        if (
            report.get("kind") != "FROZEN_MULTIFACTOR_REGRESSION_V1"
            or report.get("split") != "REGRESSION"
            or spec.get("split") != "REGRESSION"
            or report.get("formal_admission") is not False
        ):
            raise ValueError("Only identified regression research can be collected")
        jobs = {j["run_id"]: j for j in spec["jobs"]}
        for row in report["rows"]:
            job = jobs[row["source_run_id"]]
            if (
                row["split"] != "REGRESSION"
                or row["decision_at_ms"] != job["decision_at_ms"]
                or row["symbol"] != job["symbol"]
                or not 1_609_459_200_000 <= row["decision_at_ms"] < 1_735_689_600_000
            ):
                raise ValueError("Model development evidence crossed the TRAIN calendar")
    elif (
        report.get("venue") != "LOCAL_PAPER"
        or report.get("experiment_finished") is not True
        or report.get("credentials_loaded") is not False
        or report.get("private_api_calls") != 0
        or report.get("exchange_orders_submitted") != 0
    ):
        raise ValueError("Only finished credential-free local model experiments can be collected")
    return report, spec, receipt_path


def register_model_report(folder: Path, kind: str, *, registry: Path = REGISTRY):
    report, spec, receipt = checked_report(folder, kind, full=True)
    entry = {
        "folder": str(folder.resolve()),
        "kind": kind,
        "receipt_sha256": sha256(receipt.read_bytes()).hexdigest(),
    }
    # Build the small polling index once, after full archive verification.
    cached = folder / "CollectorObservations.json"
    content = (
        canonical(_build_observations(folder, kind, report, spec, receipt, entry)) + "\n"
    ).encode()
    if cached.exists() and cached.read_bytes() != content:
        raise ValueError("Model observation index changed")
    if not cached.exists():
        cached.write_bytes(content)
    entry["observations_sha256"] = sha256(content).hexdigest()
    registry.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file(registry.with_suffix(".lock")):
        current = json.loads(registry.read_bytes()) if registry.exists() else []
        if entry not in current:
            current.append(entry)
            temporary = registry.with_suffix(".tmp")
            temporary.write_bytes((canonical(current) + "\n").encode())
            os.replace(temporary, registry)
    return entry


def observations(registry: Path = REGISTRY):
    result = {}
    if not registry.is_file():
        return []
    for entry in json.loads(registry.read_bytes()):
        folder = Path(entry["folder"])
        report, spec, receipt = checked_report(folder, entry["kind"], full=False)
        if sha256(receipt.read_bytes()).hexdigest() != entry["receipt_sha256"]:
            raise ValueError("Registered model receipt changed")
        cached = (folder / "CollectorObservations.json").read_bytes()
        if sha256(cached).hexdigest() != entry["observations_sha256"]:
            raise ValueError("Registered model observation index changed")
        for item in json.loads(cached):
            result[item["identity"]] = item
    return list(result.values())


def _build_observations(folder, kind, report, spec, receipt, entry):
    result = {}
    if kind == "REGRESSION":
        for row in report["rows"]:
            if row["status"] == "NO_TRADE":
                continue
            if row["status"] == "INPUT_OR_EVALUATION_ERROR":
                identity = digest(
                    [
                        "MODEL_INPUT_ERROR",
                        report["strategy"],
                        spec["parameters_sha256"],
                        row["symbol"],
                        row["decision_at_ms"],
                        row.get("input_issue"),
                    ]
                )
                result[identity] = {
                    "identity": identity,
                    "source": "HISTORICAL_MODEL_RESEARCH",
                    "split": "REGRESSION",
                    "status": row["status"],
                    "symbol": row["symbol"],
                    "strategy": report["strategy"],
                    "reason_codes": row.get("reason_codes", []),
                    "cost_complete": False,
                    "receipt_path": str(receipt),
                    "receipt_hash": entry["receipt_sha256"],
                    "formal_admission": False,
                }
                continue
            case = (folder / row["artifact_dir"]).resolve()
            if not case.is_relative_to(folder.resolve()):
                raise ValueError("Model case escaped its archive")
            files = {name.replace("\\", "/") for name in json.loads(receipt.read_bytes())["files"]}
            for relative in (
                "plugin/HistoryPrefix.json",
                "input/config.json",
                "results/ReplayResult.json",
            ):
                if (case / relative).relative_to(folder.resolve()).as_posix() not in files:
                    raise ValueError("Model case omitted from receipt")
            prefix = json.loads((case / "plugin/HistoryPrefix.json").read_bytes())
            config = json.loads((case / "input/config.json").read_bytes())
            replay = json.loads((case / "results/ReplayResult.json").read_bytes())
            identity = digest(
                [
                    "MODEL_REGRESSION",
                    report["strategy"],
                    report["strategy_version"],
                    spec["parameters_sha256"],
                    row["symbol"],
                    row["decision_at_ms"],
                    digest(prefix),
                    digest(config),
                    row["status"],
                    digest(replay["ledger"]),
                ]
            )
            result[identity] = {
                "identity": identity,
                "source": "HISTORICAL_MODEL_RESEARCH",
                "split": "REGRESSION",
                "status": row["status"],
                "symbol": row["symbol"],
                "strategy": report["strategy"],
                "version": report["strategy_version"],
                "reason_codes": row["reason_codes"],
                "cost_complete": row["cost_complete"],
                "receipt_path": str(receipt),
                "receipt_hash": entry["receipt_sha256"],
                "formal_admission": False,
            }
    else:
        for row in report["local_settlements"]:
            identity = digest(["LOCAL_PAPER", row["entry_client_id"]])
            result[identity] = {
                "identity": identity,
                "source": "LOCAL_PAPER_MODEL",
                "status": "CLOSED",
                "symbol": row["symbol"],
                "strategy": row["strategy_id"],
                "version": row["strategy_version"],
                "modeled_net_pnl": row["modeled_net_pnl"],
                "exit_reason": row["exit_reason"],
                "actual_exchange_net_pnl": None,
                "receipt_path": str(receipt),
                "receipt_hash": entry["receipt_sha256"],
            }
    return list(result.values())


def seal_paper_report(folder: Path):
    files = {
        name: sha256((folder / name).read_bytes()).hexdigest()
        for name in (
            "PaperExperimentReport.json",
            "ExperimentSpec.json",
            "local-paper/history.sqlite3",
        )
    }
    (folder / "PaperExperimentReceipt.json").write_bytes(
        (canonical({"files": files}) + "\n").encode()
    )
