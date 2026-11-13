"""Receipt-verified research inventory and the union of already observed windows."""

import json
import os
from hashlib import sha256
from pathlib import Path

from research.baseline import load_baseline
from validation_core.contracts import RunManifest, canonical, digest
from validation_core.generation import load_previous

REGISTRY = Path(__file__).resolve().parents[1] / "config/research_sources.local.json"


def register_batch(path: Path, registry: Path = REGISTRY) -> None:
    metadata = json.loads((path / "GenerationSpec.json").read_bytes())
    if any(j["split"] == "SEALED_OOS" for j in metadata["jobs"]):
        raise ValueError("Sealed batches cannot enter research registry")
    load_previous(path)
    from execution.runtime_store import exclusive_file

    with exclusive_file(registry.with_suffix(".lock")):
        sources = json.loads(registry.read_bytes()) if registry.is_file() else []
        source = {"kind": "BATCH", "path": str(path.resolve())}
        if source not in sources:
            sources.append(source)
            temporary = registry.with_suffix(".tmp")
            temporary.write_text(canonical(sources) + "\n", encoding="utf-8")
            os.replace(temporary, registry)


def isolate_candidates(candidates: list[dict], sources: list[dict]):
    from validation_core.generation import overlaps

    evidence = observed_evidence(sources)
    if any(c["split"] == "SEALED_OOS" for c in candidates):
        raise ValueError("Sealed candidates are not available for research sampling")
    eligible = [
        c
        for c in candidates
        if c["split"] == "REGRESSION"
        or not any(
            overlaps({**c, "front_start_ms": c["front_start_ms"] - 300_000}, old)
            for old in evidence["observed_windows"]
        )
    ]
    return eligible, {
        "kind": "S1_SAMPLING_ISOLATION_V1",
        "evidence_hash": digest(evidence),
        "source_receipts": evidence["sources"],
        "candidates_before": len(candidates),
        "candidates_after": len(eligible),
        "observed_windows": len(evidence["observed_windows"]),
        "regression_reuse_is_explicit": True,
    }


def observed_evidence(sources: list[dict]) -> dict:
    from research.locations import ArchiveLocations

    locations = ArchiveLocations()
    windows, records = {}, []
    for source in sources:
        path = locations.resolve(Path(source["path"]))
        kind = source["kind"]
        if kind == "BATCH":
            metadata = json.loads((path / "GenerationSpec.json").read_bytes())
            if any(j["split"] == "SEALED_OOS" for j in metadata["jobs"]):
                raise ValueError("Sealed evidence must not be opened for S1 iteration")
            spec, report = load_previous(path)
            consumed = report["consumed_windows"]
            receipt = path / "BatchReceipt.json"
            record = {
                "kind": kind,
                "path": str(path.resolve()),
                "generation_label": spec["generation"],
                "status": report["status"],
                "jobs": len(spec["jobs"]),
                "formal_admission": False,
            }
            from validation_core.generation import window

            if not {canonical(window(j)) for j in spec["jobs"]} <= {canonical(w) for w in consumed}:
                raise ValueError("Observed batch omits frozen job windows")
        elif kind == "CASE":
            receipt = path / "LocalDataReceipt.json"
            manifest_raw = json.loads((path / "manifest.json").read_bytes())
            if manifest_raw["split"] == "SEALED_OOS":
                raise ValueError("Sealed cases cannot enter research iteration")
            manifest = RunManifest.from_dict(manifest_raw)
            data = json.loads(receipt.read_bytes())
            for name in ("manifest.json", "history.json", "request.json", "config.json"):
                if sha256((path / name).read_bytes()).hexdigest() != data["files"].get(name):
                    raise ValueError("Observed case source changed")
            if digest(manifest) != data["manifest_hash"]:
                raise ValueError("Observed case identity mismatch")
            consumed = [
                {
                    key: getattr(manifest, key)
                    for key in (
                        "symbol",
                        "split",
                        "front_start_ms",
                        "decision_at_ms",
                        "evaluation_end_ms",
                    )
                }
            ]
            record = {"kind": kind, "path": str(path.resolve()), "formal_admission": False}
        else:
            raise ValueError("Unknown observed research source")
        record["receipt_sha256"] = sha256(receipt.read_bytes()).hexdigest()
        records.append(record)
        for window in consumed:
            windows[canonical(window)] = window
    return {
        "sources": records,
        "observed_windows": [windows[k] for k in sorted(windows)],
        "policy": "EXCLUDE_UNION_FROM_NEW_UNSEEN_SAMPLES_OLD_WINDOWS_ARE_REGRESSION",
    }


def write_snapshot(sources: list[dict], output: Path, *, paper_feedback: dict | None = None):
    baseline = load_baseline()
    evidence = observed_evidence(sources)
    if paper_feedback is not None and (
        paper_feedback.get("venue") != "LOCAL_PAPER"
        or paper_feedback.get("formal_admission") is not False
    ):
        raise ValueError("Only identified paper research feedback may enter S1 snapshot")
    payload = {
        "kind": "S1_RESEARCH_EVIDENCE_SNAPSHOT_V1",
        "baseline_id": "S1",
        "baseline_hash": digest(baseline),
        "evidence": evidence,
        "paper_feedback": paper_feedback,
        "formal_admission": False,
        "automatic_parameter_changes": False,
        "historical_validation_success": False,
    }
    output.mkdir(parents=True, exist_ok=False)
    raw = (canonical(payload) + "\n").encode("utf-8")
    (output / "ResearchSnapshot.json").write_bytes(raw)
    (output / "Receipt.json").write_text(
        canonical(
            {
                "kind": "S1_RESEARCH_SNAPSHOT_HASHES_V1",
                "files": {"ResearchSnapshot.json": sha256(raw).hexdigest()},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return payload
