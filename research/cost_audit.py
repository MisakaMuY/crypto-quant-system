"""Offline cost reconciliation of frozen TRAIN/REGRESSION cases; never an admission."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from validation_core.contracts import canonical, decimal, digest
from validation_core.generation import load_previous, read_json
from validation_core.local_data import local_plan_inputs, run_local_case

ZERO = Decimal(0)
SEALED_START = 1_767_225_600_000
SEALED_END = 1_790_812_800_000


def _research_boundary(values: dict) -> None:
    if values["split"] not in {"TRAIN", "REGRESSION"}:
        raise ValueError("Cost engineering accepts only TRAIN/REGRESSION")
    if values["front_start_ms"] < SEALED_END and values["evaluation_end_ms"] > SEALED_START:
        raise ValueError("Sealed calendar data cannot enter cost engineering")


def _within(root: Path, path: Path) -> Path:
    path = path.resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Case artifact path escaped archive")
    return path


def _components(result: dict, observations: list[dict]) -> dict:
    """Fees are assumptions; price PnL already embeds modeled slippage."""
    ledger = result["ledger"]
    entries = [x for x in ledger if x["kind"] == "ENTRY_FEE"]
    exits = [x for x in ledger if x["kind"] == "EXIT_PNL"]
    if len(entries) != 1 or len(exits) != 1:
        raise ValueError("Expected one closed position")
    entry, exit_ = entries[0], exits[0]
    amounts = Counter()
    for event in ledger:
        if event["kind"] not in {"ENTRY_FEE", "EXIT_FEE", "EXIT_PNL", "FUNDING"}:
            raise ValueError("Unknown ledger cashflow")
        amounts[event["kind"]] += decimal(event["cashflow"])
    modeled_pnl = decimal(result["modeled_pnl"])
    if abs(sum(amounts.values(), ZERO) - modeled_pnl) > Decimal("1e-22"):
        raise ValueError("Ledger does not reconcile to modeled PnL")
    definite, boundary, outside = [], [], []
    prior = -1
    for event in observations:
        at = event["timestamp_ms"]
        if type(at) is not int or at <= prior:
            raise ValueError("Funding observations must be ordered and unique")
        decimal(event["rate"])
        prior = at
        if at < entry["event_start_ms"] or at > exit_["event_end_ms"]:
            outside.append(at)
        elif at == entry["event_start_ms"] or at >= exit_["event_start_ms"]:
            boundary.append(at)
        else:
            definite.append(at)
    # Comparing whole reruns also changes fills/sizing/exit paths. Never call this
    # difference an additive slippage debit on the original position.
    comparisons = []
    for scenario in result["slippage_sensitivity"]:
        comparisons.append(
            {
                "slippage_bps": scenario["slippage_bps"],
                "status": scenario["status"],
                "paired_model_pnl_difference": (
                    decimal(result["initial_equity"])
                    * (decimal(scenario["modeled_return"]) - decimal(result["modeled_return"]))
                    if scenario["status"] == "CLOSED"
                    else None
                ),
            }
        )
    return {
        "modeled_pnl": modeled_pnl,
        "price_pnl_after_modeled_slippage": amounts["EXIT_PNL"],
        "assumed_fee_cashflow": amounts["ENTRY_FEE"] + amounts["EXIT_FEE"],
        "explicit_priced_funding_cashflow": (
            amounts["FUNDING"] if any(x["kind"] == "FUNDING" for x in ledger) else None
        ),
        "net_return": result["net_return"],
        "cost_complete": result["cost_complete"],
        "funding_observations_definitely_held_ms": definite,
        "funding_observations_boundary_uncertain_ms": boundary,
        "funding_observations_outside_holding_ms": outside,
        "funding_coverage_verified": False,
        "funding_missing_settlement_marks": sum(
            x.get("settlement_mark") is None for x in observations
        ),
        "paired_slippage_scenarios_not_additive_costs": comparisons,
    }


def audit_batch(root: Path) -> dict:
    """Verify sources, reproduce closed ledgers, then explain known/unknown costs."""
    root = root.resolve()
    metadata = read_json(root / "GenerationSpec.json")
    for job in metadata["jobs"]:
        _research_boundary(job)  # Before opening reports or any future data.
    spec, report = load_previous(root)
    jobs = {j["run_id"]: j for j in spec["jobs"]}
    rows = report["rows"]
    if len(jobs) != len(rows) or {x["run_id"] for x in rows} != set(jobs):
        raise ValueError("Batch rows do not match frozen jobs")
    audited = []
    with TemporaryDirectory(prefix="quant-cost-audit-") as temporary:
        for row in rows:
            job = jobs[row["run_id"]]
            if row["split"] != job["split"] or row["symbol"] != job["symbol"]:
                raise ValueError("Row identity differs from frozen job")
            if row["status"] != "CLOSED":
                continue
            case = _within(root, root / row["artifact_dir"])
            for child in ("input", "plugin", "results"):
                _within(case, case / child)
            manifest_raw = read_json(case / "input/manifest.json")
            _research_boundary(manifest_raw)
            manifest, _, receipt = local_plan_inputs(case / "input")
            if (
                manifest.run_id != job["run_id"]
                or manifest.symbol != job["symbol"]
                or manifest.split != job["split"]
                or manifest.generation != spec["generation"]
                or manifest.seed != spec["seed"]
                or not job["front_start_ms"] <= manifest.front_start_ms
                or not job["decision_at_ms"] <= manifest.decision_at_ms
                or not manifest.evaluation_end_ms <= job["evaluation_end_ms"]
                or manifest.simulation_config_hash != digest(spec["config"])
                or read_json(case / "input/CostProfile.json") != spec["cost_profile"]
            ):
                raise ValueError("Case identity/config/cost profile differs from batch")
            output = Path(temporary) / str(len(audited))
            run_local_case(case / "input", case / "plugin/frozen.json", output)
            original_path = case / "results/ReplayResult.json"
            result = read_json(original_path)
            if result != read_json(output / "ReplayResult.json"):
                raise ValueError("Archived ledger differs from reproduced frozen replay")
            for key in ("status", "plan_hash", "modeled_return", "net_return", "cost_complete"):
                if result[key] != row[key]:
                    raise ValueError("Replay result differs from receipted batch row")
            quality = json.loads(receipt)["quality"]
            audited.append(
                {
                    "run_id": row["run_id"],
                    "symbol": row["symbol"],
                    "split": row["split"],
                    "artifact_dir": row["artifact_dir"],
                    "input_receipt_sha256": sha256(receipt).hexdigest(),
                    "replay_result_sha256": sha256(original_path.read_bytes()).hexdigest(),
                    "plugin_receipt_sha256": sha256(
                        (case / "plugin/PluginReceipt.json").read_bytes()
                    ).hexdigest(),
                    "frozen_replay_reproduced": True,
                    "cost_profile": spec["cost_profile"],
                    "limitations": quality["limitations"],
                    **_components(result, read_json(case / "input/funding-unpriced.json")),
                }
            )
    return {
        "kind": "S1_HISTORICAL_COST_AUDIT_V1",
        "source_batch": str(root),
        "source_receipt_sha256": sha256((root / "BatchReceipt.json").read_bytes()).hexdigest(),
        "generation_label": spec["generation"],
        "frozen_spec_hash": digest(spec),
        "batch_status_counts": dict(Counter(x["status"] for x in rows)),
        "closed_cases_reproduced": len(audited),
        "cases_with_definite_funding_observations": sum(
            bool(x["funding_observations_definitely_held_ms"]) for x in audited
        ),
        "cases_with_boundary_funding_observations": sum(
            bool(x["funding_observations_boundary_uncertain_ms"]) for x in audited
        ),
        "sum_case_assumed_fee_cashflow_not_portfolio_pnl": sum(
            (x["assumed_fee_cashflow"] for x in audited), ZERO
        ),
        "sum_case_modeled_pnl_not_portfolio_pnl": sum((x["modeled_pnl"] for x in audited), ZERO),
        "sum_case_price_pnl_after_slippage_not_portfolio_pnl": sum(
            (x["price_pnl_after_modeled_slippage"] for x in audited), ZERO
        ),
        "case_rows": audited,
        "formal_admission": False,
        "historical_validation_success": False,
        "ranking_allowed": False,
        "automatic_parameter_changes": False,
        "limitations": [
            "COST_DIAGNOSTIC_NOT_COMPLETE_NET_PERFORMANCE",
            "EMPTY_FUNDING_OBSERVATIONS_DO_NOT_PROVE_ZERO_FUNDING",
            "PAIRED_CASES_ARE_NOT_INDEPENDENT_TRADES_OR_A_PORTFOLIO",
            "FEES_AND_SLIPPAGE_ARE_FROZEN_MODEL_ASSUMPTIONS",
            "MODEL_REPRODUCIBILITY_DOES_NOT_VERIFY_EXCHANGE_COSTS",
        ],
    }


def write_audit(root: Path, output: Path) -> dict:
    if output.exists():
        raise FileExistsError(output)
    report = audit_batch(root)
    raw = (canonical(report) + "\n").encode("utf-8")
    output.mkdir(parents=True, exist_ok=False)
    (output / "CostAudit.json").write_bytes(raw)
    (output / "CostAuditReceipt.json").write_bytes(
        (
            canonical(
                {
                    "kind": "S1_COST_AUDIT_RECEIPT_V1",
                    "files": {"CostAudit.json": sha256(raw).hexdigest()},
                    "source_receipt_sha256": report["source_receipt_sha256"],
                }
            )
            + "\n"
        ).encode("utf-8")
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = write_audit(args.batch, args.output)
    print(canonical({k: v for k, v in report.items() if k != "case_rows"}))


if __name__ == "__main__":
    main()
