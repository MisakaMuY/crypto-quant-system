"""Apply one preregistered candidate to all immediate windows of a TRAIN batch."""

import argparse
import json
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from validation_core.__main__ import run_files
from validation_core.contracts import canonical, digest
from validation_core.generation import load_previous
from validation_core.local_data import local_plan_inputs
from validation_core.plugins import generate_frozen_plan
from validation_strategies.multifactor import (
    HYPOTHESIS,
    PARAMETERS,
    STEP,
    ShortHorizonMultifactorPlugin,
)


def evaluate(parent: Path, output: Path):
    spec, report = load_previous(parent)
    if any(j["split"] not in {"TRAIN", "REGRESSION"} for j in spec["jobs"]):
        raise ValueError("Candidate development accepts TRAIN-calendar research parents only")
    jobs = [
        j
        for j in spec["jobs"]
        if j["parameters"].get("mode") == "IMMEDIATE" and j["strategy"] == "P01_DUAL_5M"
    ]
    if not jobs or output.exists():
        raise ValueError("Unchanged immediate TRAIN windows and a new output are required")
    selected = [{k: j[k] for k in ("run_id", "symbol", "decision_at_ms")} for j in jobs]
    output.mkdir(parents=True)
    (output / "Selection.json").write_bytes(
        (
            canonical(
                {
                    "selection": "ALL_IMMEDIATE_PARENT_JOBS_NO_RESULT_FILTER",
                    "jobs": selected,
                    "parent_receipt_sha256": sha256(
                        (parent / "BatchReceipt.json").read_bytes()
                    ).hexdigest(),
                    "hypothesis_sha256": sha256(HYPOTHESIS.read_bytes()).hexdigest(),
                    "parameters_sha256": digest(dict(PARAMETERS)),
                    "split": "REGRESSION",
                }
            )
            + "\n"
        ).encode()
    )
    by_run = {r["run_id"]: r for r in report["rows"]}
    results = []
    for job in jobs:
        row = {
            "source_run_id": job["run_id"],
            "symbol": job["symbol"],
            "decision_at_ms": job["decision_at_ms"],
            "split": "REGRESSION",
        }
        try:
            original = (parent / by_run[job["run_id"]]["artifact_dir"]).resolve()
            if not original.is_relative_to(parent.resolve()):
                raise ValueError("Parent artifact escaped its archive")
            m, history, _ = local_plan_inputs(original / "input")
            if (
                m.split not in {"TRAIN", "REGRESSION"}
                or not 1_609_459_200_000 <= m.decision_at_ms < 1_735_689_600_000
            ):
                raise ValueError("TRAIN calendar boundary required")
            causal = tuple(
                b
                for b in history
                if b.end_ms <= m.decision_at_ms and b.available_at_ms <= m.decision_at_ms
            )
            row["source_bars_excluded_by_causal_cutoff"] = len(history) - len(causal)
            history = causal[-70:]
            m = replace(
                m,
                run_id="mfx-reg-" + job["run_id"],
                split="REGRESSION",
                front_start_ms=m.decision_at_ms - 70 * STEP,
                code_version="sha256:" + sha256(Path(__file__).read_bytes()).hexdigest(),
            )
            case = output / "cases" / job["run_id"]
            plan = generate_frozen_plan(
                ShortHorizonMultifactorPlugin(), m, dict(PARAMETERS), history, case / "plugin"
            )
            # Evaluation files are opened only after freezing the causal plan.
            inputs = case / "input"
            inputs.mkdir()
            for name in ("trade.json", "mark.json", "config.json"):
                (inputs / name).write_bytes((original / "input" / name).read_bytes())
            run_files(
                case / "plugin/frozen.json",
                inputs / "config.json",
                inputs / "trade.json",
                case / "results",
                mark=inputs / "mark.json",
            )
            replay = json.loads((case / "results/ReplayResult.json").read_bytes())
            row.update(
                {
                    k: replay[k]
                    for k in (
                        "status",
                        "cost_complete",
                        "modeled_return",
                        "net_return",
                        "reason_codes",
                    )
                }
            )
            row.update(
                decision=plan.decision,
                signal_reasons=plan.reason_codes,
                plan_hash=digest(plan),
                artifact_dir=str(case.relative_to(output)),
            )
        except Exception as error:
            known = {
                "Insufficient/current final history bar missing": "CURRENT_OR_WARMUP_BAR_MISSING",
                "Only the completed available history prefix may be supplied": (
                    "CAUSAL_PREFIX_INVALID"
                ),
                "History interval/gap/order error": "HISTORY_GAP_OR_ORDER",
            }
            row.update(
                status="INPUT_OR_EVALUATION_ERROR",
                error=type(error).__name__,
                input_issue=known.get(
                    str(error),
                    "ARCHIVE_INPUT_MISSING"
                    if isinstance(error, FileNotFoundError)
                    else "UNCLASSIFIED_EVALUATION_FAILURE",
                ),
            )
        results.append(row)
    summary = {
        "kind": "FROZEN_MULTIFACTOR_REGRESSION_V1",
        "split": "REGRESSION",
        "strategy": ShortHorizonMultifactorPlugin.spec.strategy_id,
        "strategy_version": ShortHorizonMultifactorPlugin.spec.strategy_version,
        "parent_batch": str(parent.resolve()),
        "cases": len(results),
        "status_counts": dict(Counter(r["status"] for r in results)),
        "signal_counts": dict(Counter(r.get("decision", "UNKNOWN") for r in results)),
        "complete_cost_closed": sum(
            r["status"] == "CLOSED" and r.get("cost_complete") is True for r in results
        ),
        "formal_admission": False,
        "generation_promotion": False,
        "profitability_verified": False,
        "parameter_changes_after_results": False,
        "rows": results,
    }
    (output / "RegressionReport.json").write_bytes((canonical(summary) + "\n").encode())
    files = {
        str(p.relative_to(output)): sha256(p.read_bytes()).hexdigest()
        for p in sorted(output.rglob("*.json"))
    }
    (output / "Receipt.json").write_bytes((canonical({"files": files}) + "\n").encode())
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = evaluate(args.parent, args.output)
    from research.model_evidence import register_model_report

    register_model_report(args.output, "REGRESSION")
    print(canonical({k: v for k, v in report.items() if k != "rows"}))


if __name__ == "__main__":
    main()
