"""Immutable local batches and observed diagnostics, never an automatic optimizer."""

from __future__ import annotations

import csv
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from validation_core.contracts import SourceRef, canonical, checked_keys, digest, integer, required
from validation_core.costs import VenueCostProfile
from validation_core.local_data import (
    AVAILABILITY_MODEL,
    LocalCaseRequest,
    plan_local_p01,
    prepare_local_case,
    run_local_case,
)
from validation_core.replay import SimulationConfig
from validation_strategies.p01 import DEFAULT_PARAMETERS
from validation_strategies.p01_dual import DUAL_PARAMETERS, validate_parameters

VERSION = "0.1.0"
SPEC_KEYS = {
    "version",
    "generation",
    "seed",
    "code_version",
    "parent_spec_hash",
    "changes",
    "universe_source",
    "config",
    "cost_profile",
    "jobs",
}
JOB_KEYS = {
    "run_id",
    "symbol",
    "front_start_ms",
    "decision_at_ms",
    "evaluation_end_ms",
    "split",
    "strategy",
    "parameters",
}
WINDOW_KEYS = {"symbol", "front_start_ms", "decision_at_ms", "evaluation_end_ms", "split"}


def read_json(path: Path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def window(job):
    return {key: job[key] for key in sorted(WINDOW_KEYS)}


def overlaps(current, prior):
    return current["symbol"] == prior["symbol"] and (
        current["front_start_ms"] < prior["evaluation_end_ms"]
        and prior["front_start_ms"] < current["evaluation_end_ms"]
    )


def load_previous(root: Path):
    receipt = read_json(root / "BatchReceipt.json")
    if set(receipt) != {"version", "files"} or receipt["version"] != VERSION:
        raise ValueError("Invalid parent batch receipt")
    if set(receipt["files"]) != {"GenerationSpec.json", "BatchReport.json", "IterationReview.json"}:
        raise ValueError("Invalid parent report files")
    for name, checksum in receipt["files"].items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != checksum:
            raise ValueError("Parent report checksum changed")
    spec, report = read_json(root / "GenerationSpec.json"), read_json(root / "BatchReport.json")
    if report["spec_hash"] != digest(spec) or report["generation"] != spec["generation"]:
        raise ValueError("Parent spec/report identity mismatch")
    return spec, report


def validate_spec(spec, previous=None):
    if not isinstance(spec, dict) or set(spec) != SPEC_KEYS or spec["version"] != VERSION:
        raise ValueError("Exact generation spec fields/version required")
    for name in ("generation", "seed"):
        integer(spec[name], name)
    required(spec["code_version"])
    required(spec["universe_source"])
    checked_keys(SimulationConfig, spec["config"])
    checked_keys(VenueCostProfile, spec["cost_profile"])
    config, profile = SimulationConfig(**spec["config"]), VenueCostProfile(**spec["cost_profile"])
    if profile.funding_mode != "UNPRICED":
        raise ValueError("Batch v1 requires UNPRICED; explicit event files use single-case API")
    if not isinstance(spec["changes"], list) or any(
        not isinstance(x, str) or not x.strip() for x in spec["changes"]
    ):
        raise ValueError("Generation changes must be an array of explanations")
    if previous is None:
        if spec["parent_spec_hash"] is not None:
            raise ValueError("Parent archive is required for an iteration")
    elif (
        spec["parent_spec_hash"] != digest(previous[0])
        or spec["generation"] != previous[0]["generation"] + 1
        or not spec["changes"]
    ):
        raise ValueError("Next generation needs matching parent, increment and change rationale")
    if not isinstance(spec["jobs"], list) or not spec["jobs"]:
        raise ValueError("Nonempty frozen jobs required")
    seen = set()
    for job in spec["jobs"]:
        if not isinstance(job, dict) or set(job) != JOB_KEYS:
            raise ValueError("Exact job fields required")
        if not isinstance(job["run_id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]+", job["run_id"]):
            raise ValueError("Use a safe unique run_id without path components")
        if job["run_id"] in seen:
            raise ValueError("Duplicate run_id")
        seen.add(job["run_id"])
        if job["strategy"] == "P01_DUAL_5M":
            validate_parameters(job["parameters"])
        elif job["strategy"] != "G1_P01_5M_LONG" or set(job["parameters"]) != set(
            DEFAULT_PARAMETERS
        ):
            raise ValueError("Unknown strategy/parameters")
        request(spec, job).manifest(
            config,
            (
                # Preflight validates all times/config without reading any market data.
                SourceRef("TRADE_OHLCV", "preflight://trade", "0" * 64),
            ),
        )
        if (
            previous
            and job["split"] != "REGRESSION"
            and any(overlaps(job, old) for old in previous[1]["consumed_windows"])
        ):
            raise ValueError(
                "Consumed/overlapping window must be REGRESSION in the next generation"
            )
    # The same window across modes is a paired experiment, not extra independent data.
    for i, left in enumerate(spec["jobs"]):
        for right in spec["jobs"][i + 1 :]:
            if left["split"] != right["split"] and overlaps(left, right):
                raise ValueError("History/label overlap across batch splits")
    return config, profile


def request(spec, job):
    return LocalCaseRequest(
        job["run_id"],
        spec["generation"],
        spec["seed"],
        job["symbol"],
        job["front_start_ms"],
        job["decision_at_ms"],
        job["evaluation_end_ms"],
        job["split"],
        spec["code_version"],
        AVAILABILITY_MODEL,
    )


def r_statistics(rows):
    """Per-trade R statistics on MODELED cashflows (funding may be unpriced).

    R = modeled PnL / initial price risk, so cases of different size and leverage are
    comparable. Observations for review only: never a ranking or admission score.
    """
    closed = [r for r in rows if r["status"] == "CLOSED" and r.get("r_multiple") is not None]
    values = [Decimal(r["r_multiple"]) for r in closed]
    if not values:
        return {"trades": 0}
    wins, losses = [x for x in values if x > 0], [x for x in values if x <= 0]
    streak = longest = 0
    for x in values:  # in frozen job order, not a time-ordered equity curve
        streak = streak + 1 if x <= 0 else 0
        longest = max(longest, streak)
    ordered = sorted(values)
    middle = len(ordered) // 2
    median = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    return {
        "trades": len(values),
        "basis": "MODELED_CASHFLOW_FUNDING_MAY_BE_UNPRICED",
        "win_rate": str(len(wins) / Decimal(len(values))),
        "mean_r": str(sum(values) / len(values)),
        "median_r": str(median),
        "average_win_r": str(sum(wins) / len(wins)) if wins else None,
        "average_loss_r": str(sum(losses) / len(losses)) if losses else None,
        "payoff_ratio": str((sum(wins) / len(wins)) / abs(sum(losses) / len(losses)))
        if wins and losses and sum(losses)
        else None,
        "profit_factor_r": str(sum(wins) / abs(sum(losses))) if wins and sum(losses) else None,
        "worst_r": str(ordered[0]),
        "best_r": str(ordered[-1]),
        "longest_losing_streak_in_job_order": longest,
        "liquidations": sum("LIQUIDATED" in r["reason_codes"] for r in closed),
        "max_effective_leverage": str(
            max(Decimal(r["effective_leverage"]) for r in closed if r["effective_leverage"])
        ),
    }


def summarize(rows):
    closed = [r for r in rows if r["status"] == "CLOSED"]
    known_closed = [r for r in closed if r["net_return"] is not None]
    all_known = all(r["net_return"] is not None for r in rows)
    net = [Decimal(r["net_return"]) for r in known_closed]
    return {
        "modeled_r": r_statistics(rows),
        "case_count": len(rows),
        "status_counts": dict(sorted(Counter(r["status"] for r in rows).items())),
        "closed_trades": len(closed),
        "closed_trades_with_known_net": len(known_closed),
        "closed_trade_win_rate": (
            str(sum(x > 0 for x in net) / Decimal(len(net)))
            if net and len(net) == len(closed)
            else None
        ),
        "mean_case_net_return": (
            str(sum(Decimal(r["net_return"]) for r in rows) / len(rows))
            if rows and all_known
            else None
        ),
        "unknown_net_cases": sum(r["net_return"] is None for r in rows),
        "ranking_allowed": False,
    }


def run_generation(
    spec_path: Path,
    output: Path,
    store_dir: Path | None = None,
    previous: Path | None = None,
    *,
    data_api=None,
):
    spec = read_json(spec_path)
    parent = load_previous(previous) if previous else None
    config, profile = validate_spec(spec, parent)
    output.mkdir(parents=True, exist_ok=False)
    frozen = output / "GenerationSpec.json"
    frozen.write_text(canonical(spec) + "\n", encoding="utf-8")
    rows = []
    for job in spec["jobs"]:
        root = output / "cases" / job["run_id"]
        row = {
            "run_id": job["run_id"],
            "strategy": job["strategy"],
            "mode": job["parameters"].get("mode", "IMMEDIATE"),
            "split": job["split"],
            "side_policy": job["parameters"].get("side_policy", "LONG"),
            "status": "ERROR",
            "decision": None,
            "net_return": None,
            "modeled_return": None,
            "sizing_mode": config.sizing_mode,
            "r_multiple": None,
            "net_r_multiple": None,
            "effective_leverage": None,
            "reason_codes": [],
            "quality": None,
            "cost_complete": None,
            "plan_hash": None,
            "signal_reasons": [],
            "error": None,
            "artifact_dir": f"cases/{job['run_id']}",
            "stage": "PREPARE",
        }
        try:
            prepared = prepare_local_case(
                request(spec, job),
                config,
                root / "input",
                store_dir,
                data_api=data_api,
                cost_profile=profile,
            )
            row["quality"] = prepared["quality"]
            row["stage"] = "PLAN"
            planned = plan_local_p01(
                root / "input", job["parameters"], root / "plugin", strategy=job["strategy"]
            )
            row["decision"] = planned["decision"]
            plan = read_json(root / "plugin" / "frozen.json")["plan"]
            row["plan_hash"] = planned["plan_hash"]
            row["signal_reasons"] = plan["reason_codes"]
            row["stage"] = "REPLAY"
            run_local_case(root / "input", root / "plugin" / "frozen.json", root / "results")
            replay = read_json(root / "results" / "ReplayResult.json")
            row.update(
                {
                    k: replay[k]
                    for k in (
                        "status",
                        "net_return",
                        "modeled_return",
                        "r_multiple",
                        "net_r_multiple",
                        "effective_leverage",
                        "reason_codes",
                        "cost_complete",
                    )
                }
            )
            row["stage"] = "COMPLETE"
        except Exception as error:
            # Keep data/input failures as failures; never manufacture zero PnL or resample.
            row["status"] = "ERROR"
            row["error"] = {"type": type(error).__name__, "message": str(error)}
        rows.append(row)
    groups = defaultdict(list)
    for row in rows:
        key = (
            row["strategy"],
            row["mode"],
            row["side_policy"],
            row["decision"] or "UNAVAILABLE",
            row["split"],
            row["sizing_mode"],  # fixed-capital and risk-budget results are never pooled
        )
        groups[key].append(row)
    windows = (parent[1]["consumed_windows"] if parent else []) + [window(j) for j in spec["jobs"]]
    unique_windows = {canonical(w): w for w in windows}
    report = {
        "version": VERSION,
        "status": "COMPLETE_WITH_ERRORS"
        if any(r["status"] == "ERROR" for r in rows)
        else "COMPLETE",
        "generation": spec["generation"],
        "spec_hash": digest(spec),
        "parent_spec_hash": spec["parent_spec_hash"],
        "rows": rows,
        "groups": [
            {
                "strategy": key[0],
                "mode": key[1],
                "side_policy": key[2],
                "decision": key[3],
                "split": key[4],
                "sizing_mode": key[5],
                **summarize(group),
            }
            for key, group in sorted(groups.items())
        ],
        "summary": summarize(rows),
        "consumed_windows": list(unique_windows.values()),
        "blindness_guarantee": False,
        "independent_sample_count": None,
        "strategy_admission": False,
        "limitations": [
            "INDEPENDENT_100_USDT_CASES_NOT_SHARED_EQUITY_CURVE",
            "NO_PORTFOLIO_DRAWDOWN_OR_SHARPE",
            "HISTORICAL_UNIVERSE_NOT_VERIFIED",
            "NO_COMPLETE_COST_TRADE_RANKING",
            "5M_ONLY",
            "NO_LIVE_EXECUTION",
        ],
    }
    observations = defaultdict(list)
    for row in rows:
        for code in {row["status"], *row["reason_codes"], *row.get("signal_reasons", [])}:
            observations[code].append(row["run_id"])
    review = {
        "version": VERSION,
        "generation": spec["generation"],
        "spec_hash": digest(spec),
        "changes": spec["changes"],
        "observations": dict(sorted(observations.items())),
        "interpretation": "OUTCOME_CODES_ARE_OBSERVATIONS_NOT_CAUSAL_FAILURE_PROOFS",
        "next_step": "Review on TRAIN, freeze parameter changes, retest old windows as REGRESSION; "
        "evaluate new non-overlapping VALIDATION windows. No automatic promotion.",
    }
    for name, value in (("BatchReport.json", report), ("IterationReview.json", review)):
        (output / name).write_text(canonical(value) + "\n", encoding="utf-8")
    names = ("GenerationSpec.json", "BatchReport.json", "IterationReview.json")
    receipt = {
        "version": VERSION,
        "files": {name: hashlib.sha256((output / name).read_bytes()).hexdigest() for name in names},
    }
    (output / "BatchReceipt.json").write_text(canonical(receipt) + "\n", encoding="utf-8")
    return {
        "output": str(output),
        "spec_hash": digest(spec),
        "status": report["status"],
        **report["summary"],
    }


STEP_MS = 300_000
MAX_POOL_HISTORY_MS = 28 * 86_400_000  # stays within month M-1, which the pool downloads


def _month_start_ms(month: str) -> int:
    year, number = map(int, month.split("-"))
    return int(datetime(year, number, 1, tzinfo=UTC).timestamp() * 1000)


def pool_candidates(
    pool_csv: Path,
    first_month: str,
    last_month: str,
    split: str,
    history_ms: int,
    evaluation_ms: int,
    per_symbol_month: int,
    seed: int,
):
    """Point-in-time candidates from Claude's monthly pool (docs/data/universe.md).

    A symbol is eligible for T in month M only if it is in M's pool, which was ranked
    from data before M. T is a seeded 5m slot such that the whole evaluation stays in M.
    """
    for name, value in (("history_ms", history_ms), ("evaluation_ms", evaluation_ms)):
        integer(value, name)
        if not value or value % STEP_MS:
            raise ValueError(f"{name} must be a positive multiple of 5m")
    integer(per_symbol_month, "per_symbol_month")
    if not per_symbol_month or history_ms > MAX_POOL_HISTORY_MS:
        raise ValueError("Need >=1 window per symbol-month and history within the prior month")
    if split not in {"TRAIN", "VALIDATION", "REGRESSION"}:
        raise ValueError("Pool candidates are research splits; SEALED_OOS uses the release flow")
    with pool_csv.open(encoding="utf-8", newline="") as stream:
        members = sorted(
            {
                (row["month"], row["symbol"])
                for row in csv.DictReader(stream)
                if first_month <= row["month"] <= last_month
            }
        )
    if not members:
        raise ValueError("No pool members in the requested months")
    rng = random.Random(seed)
    candidates = []
    for month, symbol in members:
        start = _month_start_ms(month)
        year, number = map(int, month.split("-"))
        end = _month_start_ms(f"{year + number // 12}-{number % 12 + 1:02d}")
        slots = (end - evaluation_ms - start) // STEP_MS + 1
        for slot in sorted(rng.sample(range(slots), min(per_symbol_month, slots))):
            decision = start + slot * STEP_MS
            candidates.append(
                {
                    "symbol": symbol,
                    "front_start_ms": decision - history_ms,
                    "decision_at_ms": decision,
                    "evaluation_end_ms": decision + evaluation_ms,
                    "split": split,
                }
            )
    return candidates


def sample_generation(
    candidates,
    count: int,
    seed: int,
    generation: int,
    code_version: str,
    config: dict,
    cost_profile: dict,
    universe_source: str,
):
    """Seeded sampling from an explicit eligibility list, paired across both modes."""
    integer(seed, "seed")
    integer(count, "count")
    by_symbol = defaultdict(list)
    for item in candidates:
        if not isinstance(item, dict) or set(item) != WINDOW_KEYS:
            raise ValueError("Candidate fields must be explicit symbol/window/split records")
        by_symbol[item["symbol"]].append(item)
    if not 0 < count <= len(by_symbol):
        raise ValueError("Not enough distinct eligible symbols; do not silently repeat coins")
    rng = random.Random(seed)
    jobs = []
    for index, symbol in enumerate(rng.sample(sorted(by_symbol), count)):
        selected = rng.choice(sorted(by_symbol[symbol], key=canonical))
        for mode in ("IMMEDIATE", "CONDITIONAL"):
            jobs.append(
                {
                    **selected,
                    "run_id": f"g{generation}_{index}_{mode}",
                    "strategy": "P01_DUAL_5M",
                    "parameters": {**DUAL_PARAMETERS, "mode": mode},
                }
            )
    spec = {
        "version": VERSION,
        "generation": generation,
        "seed": seed,
        "code_version": code_version,
        "parent_spec_hash": None,
        "changes": [],
        "universe_source": universe_source,
        "config": config,
        "cost_profile": cost_profile,
        "jobs": jobs,
    }
    validate_spec(spec)
    return spec
