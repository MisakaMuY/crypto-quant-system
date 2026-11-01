"""Pre-registered H1 iteration: prepare new TRAIN windows and summarize observed results."""

import hashlib
import json
from collections import Counter, defaultdict
from decimal import Decimal

from validation_core.contracts import RunManifest, canonical, digest
from validation_core.generation import (
    DUAL_STRATEGIES,
    load_previous,
    overlaps,
    paired_window,
    r_statistics,
    sample_generation,
    validate_spec,
    window,
)

TRAIN_START_MS = 1_609_459_200_000  # 2021-01-01 UTC
TRAIN_END_MS = 1_735_689_600_000  # 2025-01-01 UTC, exclusive


def prepare_h1_iteration(
    previous,
    candidates,
    count,
    seed,
    code_version,
    windows_per_symbol=3,
    scan_ms=86_400_000,
    *,
    observed_archives,
    observed_cases=(),
):
    parent = load_previous(previous)
    if parent[1]["status"] != "COMPLETE":
        raise ValueError("Resolve parent batch errors before starting a new generation")
    if any(row["status"] == "INCOMPLETE_DATA" for row in parent[1]["rows"]):
        raise ValueError("Resolve parent incomplete-data cases before starting a new generation")
    if not observed_archives:
        raise ValueError("Explicit observed archives are required for sample isolation")
    observed = [load_previous(path) for path in observed_archives]
    consumed = [*parent[1]["consumed_windows"]]
    for archive_spec, report in observed:
        registered = {canonical(w) for w in report["consumed_windows"]}
        if not all(canonical(window(job)) in registered for job in archive_spec["jobs"]):
            raise ValueError("Observed archive omits windows from its frozen jobs")
        consumed.extend(report["consumed_windows"])
    case_identities = []
    for case in observed_cases:
        receipt_bytes = (case / "LocalDataReceipt.json").read_bytes()
        receipt = json.loads(receipt_bytes)
        if not isinstance(receipt, dict) or not isinstance(receipt.get("files"), dict):
            raise ValueError("Invalid observed case receipt")
        for name in ("manifest.json", "history.json", "request.json", "config.json"):
            if hashlib.sha256((case / name).read_bytes()).hexdigest() != receipt["files"].get(name):
                raise ValueError("Observed case input checksum changed")
        manifest = RunManifest.from_dict(json.loads((case / "manifest.json").read_bytes()))
        if manifest.split == "SEALED_OOS" or digest(manifest) != receipt.get("manifest_hash"):
            raise ValueError("Invalid observed case manifest or sealed input")
        consumed.append(
            {
                "symbol": manifest.symbol,
                "split": manifest.split,
                "front_start_ms": manifest.front_start_ms,
                "decision_at_ms": manifest.decision_at_ms,
                "evaluation_end_ms": manifest.evaluation_end_ms,
            }
        )
        receipt_hash = hashlib.sha256(receipt_bytes).hexdigest()
        case_identities.append(f"Observed case manifest={digest(manifest)} receipt={receipt_hash}")
    parent_scans = {
        canonical(j["parameters"])
        for j in parent[0]["jobs"]
        if j["strategy"] == "P01_DUAL_5M" and j["parameters"].get("mode") == "SCAN"
    }
    if len(parent_scans) != 1:
        raise ValueError("H1 needs one consistent frozen baseline SCAN parameter set")
    parameters = json.loads(next(iter(parent_scans)))
    if parameters.pop("scan_ms") != scan_ms:
        raise ValueError("H1 must preserve the parent's scan_ms")
    parameters["mode"] = "IMMEDIATE"
    eligible = [
        c
        for c in candidates
        if c["split"] == "TRAIN"
        and TRAIN_START_MS <= c["front_start_ms"] - 300_000 < c["decision_at_ms"]
        and c["evaluation_end_ms"] <= TRAIN_END_MS
        and not any(
            overlaps({**c, "front_start_ms": c["front_start_ms"] - 300_000}, old)
            for old in consumed
        )
    ]
    spec = sample_generation(
        eligible,
        count,
        seed,
        parent[0]["generation"] + 1,
        code_version,
        parent[0]["config"],
        parent[0]["cost_profile"],
        parent[0]["universe_source"],
        windows_per_symbol,
        ("SCAN",),
        scan_ms,
        DUAL_STRATEGIES,
        parameters,
    )
    spec["parent_spec_hash"] = digest(parent[0])
    spec["changes"] = [
        "H1: baseline v1.0 versus one closed confirmation bar v1.1; same new TRAIN windows",
        "H5: stop ledger decomposition only; no fill-policy or other parameter changes",
        *sorted({f"Observed archive spec={digest(s)} report={digest(r)}" for s, r in observed}),
        *sorted(set(case_identities)),
        *[tag for tag in parent[0]["changes"] if tag.startswith("RECOVERY_MANIFEST_SHA256=")],
    ]
    validate_spec(spec, parent)
    return spec


def iteration_summary(spec, report):
    """Outcome associations only; no automatic strategy admission or causal claim."""
    rows = [r for r in report["rows"] if r["split"] == "TRAIN"]
    strategies = {}
    for strategy in sorted({r["strategy"] for r in rows}):
        selected = [r for r in rows if r["strategy"] == strategy]
        exits = Counter(code for r in selected for code in r["reason_codes"])
        strategies[strategy] = {
            "modeled_r": r_statistics(selected),
            "status_counts": dict(Counter(r["status"] for r in selected)),
            "observed_exit_reason_counts": dict(exits),
            "unknown_net_cases": sum(r["net_return"] is None for r in selected),
        }
    by_window = defaultdict(dict)
    jobs = {j["run_id"]: j for j in spec["jobs"]}
    for row in rows:
        key = canonical(paired_window(jobs[row["run_id"]]))
        if row["mode"] == "SCAN":
            by_window[key][row["strategy"]] = row
    pairs, jointly_closed, by_symbol = 0, 0, defaultdict(list)
    for group in by_window.values():
        if not all(s in group for s in DUAL_STRATEGIES):
            continue
        pairs += 1
        baseline, h1 = (group[s] for s in DUAL_STRATEGIES)
        if all(r["status"] == "CLOSED" and r["r_multiple"] is not None for r in (baseline, h1)):
            jointly_closed += 1
            by_symbol[h1["symbol"]].append(
                Decimal(h1["r_multiple"]) - Decimal(baseline["r_multiple"])
            )
    means = [sum(xs) / len(xs) for xs in by_symbol.values()]
    return {
        "version": "0.1.0",
        "analysis_split": "TRAIN",
        "excluded_non_train_cases": len(report["rows"]) - len(rows),
        "generation": spec["generation"],
        "spec_hash": digest(spec),
        "report_hash": digest(report),
        "status": "NO_TRAIN_DATA"
        if not rows
        else "COMPLETE_WITH_ERRORS"
        if any(r["status"] == "ERROR" for r in rows)
        else "REPLAY_INCOMPLETE_DATA"
        if any(r["status"] == "INCOMPLETE_DATA" for r in rows)
        else "REPLAY_COMPLETE",
        "strategy_admitted": False,
        "interpretation": "OBSERVED_ASSOCIATIONS_NOT_CAUSAL_FAILURE_PROOFS",
        "strategies": strategies,
        "paired_scan": {
            "window_pairs": pairs,
            "jointly_closed_pairs": jointly_closed,
            "symbols_with_jointly_closed_pairs": len(means),
            "mean_of_symbol_mean_modeled_r_delta": str(sum(means) / len(means)) if means else None,
            "selection_warning": "JOINTLY_CLOSED_ONLY_NOT_AN_ALL_WINDOW_POLICY_RETURN",
        },
        "next_action": "RESOLVE_INPUT_ERRORS"
        if any(r["status"] in {"ERROR", "INCOMPLETE_DATA"} for r in rows)
        else "REVIEW_TRAIN_AGGREGATES_AND_STOP_AUDITS_BEFORE_FREEZING_NEXT_HYPOTHESIS",
        "limitations": [
            "MODELED_R_IS_NOT_COMPLETE_NET_R_WHEN_FUNDING_IS_UNPRICED",
            "NO_CONFIDENCE_BOUND_OR_ADMISSION_RESULT_IS_INFERRED",
            "VALIDATION_AND_SEALED_OOS_MUST_NOT_BE_USED_TO_ADJUST_PARAMETERS",
        ],
    }
