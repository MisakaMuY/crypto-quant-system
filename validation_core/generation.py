"""Immutable local batches and observed diagnostics, never an automatic optimizer."""

from __future__ import annotations

import csv
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from validation_core.contracts import SourceRef, canonical, checked_keys, digest, integer, required
from validation_core.costs import VenueCostProfile
from validation_core.local_data import (
    AVAILABILITY_MODEL,
    LocalCaseRequest,
    TimeframeCaseRequest,
    plan_local_p01,
    prepare_local_case,
    run_local_case,
)
from validation_core.replay import SimulationConfig
from validation_strategies.adaptive_v2 import PARAMETERS as ADAPTIVE_V2_PARAMETERS
from validation_strategies.breakout_pullback import PARAMETERS as BREAKOUT_PULLBACK_PARAMETERS
from validation_strategies.false_break import PARAMETERS as FALSE_PARAMETERS
from validation_strategies.multifactor import PARAMETERS as MULTIFACTOR_PARAMETERS
from validation_strategies.nr7 import PARAMETERS as NR7_PARAMETERS
from validation_strategies.p01 import DEFAULT_PARAMETERS
from validation_strategies.p01_confirm import P01ConfirmPlugin
from validation_strategies.p01_dual import DUAL_PARAMETERS, validate_parameters
from validation_strategies.range_reversion import PARAMETERS as RANGE_PARAMETERS
from validation_strategies.trend_pullback import PARAMETERS as TREND_PULLBACK_PARAMETERS

DUAL_STRATEGIES = ("P01_DUAL_5M", "P01_DUAL_CONFIRM_5M")
# Research strategies the backtest batch may sample; frozen parameters, IMMEDIATE-only.
RESEARCH_STRATEGIES = {
    "ADAPTIVE_V2_5M": ADAPTIVE_V2_PARAMETERS,
    "P01_DUAL_5M": DUAL_PARAMETERS,
    "P01_DUAL_CONFIRM_5M": DUAL_PARAMETERS,
    "STR004_TREND_PULLBACK_5M_RESEARCH": TREND_PULLBACK_PARAMETERS,
    "STR005_BREAKOUT_PULLBACK_5M_RESEARCH": BREAKOUT_PULLBACK_PARAMETERS,
    "STR011_RANGE_5M_RESEARCH": RANGE_PARAMETERS,
    "STR017_FALSE_BREAK_15M_RESEARCH": FALSE_PARAMETERS,
    "STR023_NR7_BREAKOUT_5M_RESEARCH": NR7_PARAMETERS,
    "STR036_SHORT_HORIZON_5M_RESEARCH": MULTIFACTOR_PARAMETERS,
}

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


def paired_window(job):
    """Same decision/evaluation, allowing version-specific indicator warmup."""
    return {key: job[key] for key in sorted(WINDOW_KEYS - {"front_start_ms"})}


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
        if job["strategy"] == "P01_DUAL_CONFIRM_5M":
            if job["parameters"].get("mode") not in {"SCAN", "IMMEDIATE"}:
                raise ValueError("H1 supports only IMMEDIATE and SCAN")
            if job["decision_at_ms"] - job["front_start_ms"] < (
                P01ConfirmPlugin.spec.minimum_history_bars * STEP_MS
            ):
                raise ValueError("H1 needs 21 days plus one confirmation bar; use 22 days")
        if job["strategy"] in DUAL_STRATEGIES and job["parameters"].get("mode") == "SCAN":
            base, scan_ms = scan_parameters(job["parameters"])
            watch_end = job["decision_at_ms"] + scan_ms
            if job["evaluation_end_ms"] < watch_end + base["entry_deadline_ms"] + base["hold_ms"]:
                raise ValueError("SCAN window must cover the watch period plus entry and holding")
        elif job["strategy"] in DUAL_STRATEGIES:
            validate_parameters(job["parameters"])
        elif job["strategy"] in RESEARCH_STRATEGIES:
            if set(job["parameters"]) != set(RESEARCH_STRATEGIES[job["strategy"]]):
                raise ValueError("Freeze the exact research strategy parameters")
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
            if (
                paired_window(left) != paired_window(right)
                and left["symbol"] == right["symbol"]
                and left["decision_at_ms"] < right["evaluation_end_ms"]
                and right["decision_at_ms"] < left["evaluation_end_ms"]
            ):
                # Overlapping watch/evaluation periods would count one signal twice.
                raise ValueError("Windows of one symbol must not share evaluation time")
    return config, profile


SCAN_MAX_MS = 7 * 86_400_000
SAMPLED_MODES = ("IMMEDIATE", "CONDITIONAL", "SCAN")


def scan_parameters(parameters):
    """A SCAN job = frozen dual IMMEDIATE rules + a frozen watch length (scan_ms)."""
    if not isinstance(parameters, dict) or parameters.get("mode") != "SCAN":
        raise ValueError("Not a SCAN job")
    base = {k: v for k, v in parameters.items() if k != "scan_ms"}
    base["mode"] = "IMMEDIATE"
    validate_parameters(base)
    scan_ms = parameters.get("scan_ms")
    integer(scan_ms, "scan_ms")
    if not 0 < scan_ms <= SCAN_MAX_MS or scan_ms % STEP_MS:
        raise ValueError("scan_ms must be a positive 5m multiple of at most 7 days")
    return base, scan_ms


def first_signal(job, config, store_dir=None, data_api=None):
    """Watch from T bar by bar; return the first decision time whose P01 plan trades.

    Each candidate time t sees only bars that closed by t (the same history prefix the
    single-case pipeline would freeze). Relative volume is a necessary condition of the
    plugin, so bars failing it are skipped without changing which signal is first.
    """
    from validation_core.local_data import bars_from_frame, iso
    from validation_core.plugins import StrategyContext, clean_parameters, readonly
    from validation_strategies.p01_dual import P01DualPlugin, relative_volume

    base, scan_ms = scan_parameters(job["parameters"])
    history_ms = job["decision_at_ms"] - job["front_start_ms"]
    start, stop = job["front_start_ms"], job["decision_at_ms"] + scan_ms
    if data_api is None:
        import data as data_api
    frame = data_api.load_klines(
        job["symbol"], "5m", iso(start), iso(stop), kind="trade", store_dir=store_dir
    )
    bars = bars_from_frame(frame, start, stop, "trade")
    index = {bar.start_ms: i for i, bar in enumerate(bars)}
    by_start = {bar.start_ms: bar for bar in bars}
    confirm = job["strategy"] == "P01_DUAL_CONFIRM_5M"
    plugin = P01ConfirmPlugin() if confirm else P01DualPlugin()
    minimum = Decimal(base["rvol_min"])
    parameters = readonly(clean_parameters(base))
    deadline_hold = base["entry_deadline_ms"] + base["hold_ms"]
    stats = Counter()
    reasons = Counter()
    volume_unknown_causes = Counter()

    def audit():
        return {
            **dict(stats),
            "first_failed_gate_counts": dict(sorted(reasons.items())),
            "relative_volume_unknown_causes": dict(sorted(volume_unknown_causes.items())),
            "reason_basis": "FIRST_FAILED_GATE_PER_WATCHED_BAR_NOT_ALL_FAILED_CONDITIONS",
            "analysis_complete": not any(
                stats[k] for k in ("missing_bars", "history_gaps", "unknown_relative_volume")
            ),
            "strategy_thresholds_unchanged": True,
        }

    for t in range(job["decision_at_ms"], stop, STEP_MS):
        stats["bars_watched"] += 1
        current = by_start.get(t - STEP_MS)
        if current is None:
            stats["missing_bars"] += 1
            continue
        first = index.get(t - history_ms)
        if first is None or index[current.start_ms] - first + 1 != history_ms // STEP_MS:
            stats["history_gaps"] += 1
            continue
        volume_bar = by_start.get(current.start_ms - STEP_MS) if confirm else current
        rvol = relative_volume(by_start, volume_bar) if volume_bar is not None else None
        if rvol is None:
            stats["unknown_relative_volume"] += 1
            # Diagnostic only: retain the same unknown status, never invent RVOL=0.
            samples = (
                [
                    by_start.get(volume_bar.start_ms - back * 86_400_000)
                    for back in range(1, base["rvol_days"] + 1)
                ]
                if volume_bar is not None
                else []
            )
            if (
                not samples
                or volume_bar.volume is None
                or any(x is None or x.volume is None for x in samples)
            ):
                volume_unknown_causes["MISSING_SAMPLE_OR_VOLUME"] += 1
            elif sum(x.volume for x in samples) <= 0:
                volume_unknown_causes["NONPOSITIVE_BASELINE"] += 1
            else:
                volume_unknown_causes["UNCLASSIFIED"] += 1
            continue
        if rvol < minimum:
            stats["volume_prefilter_rejected"] += 1
            reasons["RELATIVE_VOLUME_NOT_CONFIRMED"] += 1
            continue
        stats["volume_prefilter_passed"] += 1
        history = bars[first : index[current.start_ms] + 1]
        manifest = LocalCaseRequest(
            job["run_id"], 0, 0, job["symbol"], t - history_ms, t, t + deadline_hold,
            job["split"], "scan", AVAILABILITY_MODEL,
        ).manifest(config, (SourceRef("TRADE_OHLCV", "scan://trade", "0" * 64),))  # fmt: skip
        plan = plugin.analyze(history, StrategyContext(manifest, parameters, "scan", ()))
        stats["plugin_evaluations"] += 1
        if plan.decision != "NO_TRADE":
            stats["signals_found"] += 1
            return t, audit()
        reasons.update(plan.reason_codes)
    return None, audit()


def request(spec, job):
    factory = (
        TimeframeCaseRequest
        if job["strategy"] == "STR017_FALSE_BREAK_15M_RESEARCH"
        else LocalCaseRequest
    )
    return factory(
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


def _median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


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
    # Windows of one coin share regime and look-back data: aggregate per coin first.
    by_symbol = defaultdict(list)
    for row, x in zip(closed, values, strict=True):
        by_symbol[row.get("symbol")].append(x)
    symbol_means = [sum(xs) / len(xs) for xs in by_symbol.values()]
    return {
        "trades": len(values),
        "effective_sample_size": len(symbol_means),
        "effective_sample_unit": "SYMBOL",
        "mean_of_symbol_mean_r": str(sum(symbol_means) / len(symbol_means)),
        "median_of_symbol_mean_r": str(_median(symbol_means)),
        "symbols_with_positive_mean_r": sum(x > 0 for x in symbol_means),
        "basis": "MODELED_CASHFLOW_FUNDING_MAY_BE_UNPRICED",
        "win_rate": str(len(wins) / Decimal(len(values))),
        "mean_r": str(sum(values) / len(values)),
        "median_r": str(_median(values)),
        "average_win_r": str(sum(wins) / len(wins)) if wins else None,
        "average_loss_r": str(sum(losses) / len(losses)) if losses else None,
        "payoff_ratio": str((sum(wins) / len(wins)) / abs(sum(losses) / len(losses)))
        if wins and losses and sum(losses)
        else None,
        "profit_factor_r": str(sum(wins) / abs(sum(losses))) if wins and sum(losses) else None,
        "worst_r": str(min(values)),
        "best_r": str(max(values)),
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
    progress=None,
):
    """progress(done, total) is called before each case and once at the end."""
    spec = read_json(spec_path)
    parent = load_previous(previous) if previous else None
    config, profile = validate_spec(spec, parent)
    output.mkdir(parents=True, exist_ok=False)
    frozen = output / "GenerationSpec.json"
    frozen.write_text(canonical(spec) + "\n", encoding="utf-8")
    rows = []
    for job in spec["jobs"]:
        if progress:
            progress(len(rows), len(spec["jobs"]))
        root = output / "cases" / job["run_id"]
        row = {
            "run_id": job["run_id"],
            "symbol": job["symbol"],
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
            case_request, parameters = request(spec, job), job["parameters"]
            if row["mode"] == "SCAN":
                row["stage"] = "SCAN"
                signal_at, watched = first_signal(job, config, store_dir, data_api)
                row["scan"] = {
                    "watch_start_ms": job["decision_at_ms"],
                    "signal_at_ms": signal_at,
                    **watched,
                }
                if any(
                    watched.get(key, 0)
                    for key in ("missing_bars", "history_gaps", "unknown_relative_volume")
                ):
                    row.update(
                        status="INCOMPLETE_DATA",
                        cost_complete=False,
                        stage="COMPLETE",
                        reason_codes=["SCAN_DATA_UNKNOWN"],
                    )
                    rows.append(row)
                    continue
                if signal_at is None:
                    # Watched the whole frozen period without a signal: a known zero, no position.
                    row.update(
                        status="NO_TRADE",
                        decision="NO_TRADE",
                        net_return="0",
                        modeled_return="0",
                        cost_complete=True,
                        stage="COMPLETE",
                        reason_codes=["SCAN_NO_SIGNAL"],
                        signal_reasons=["SCAN_NO_SIGNAL"],
                    )
                    rows.append(row)
                    continue
                parameters, _ = scan_parameters(job["parameters"])
                history_ms = job["decision_at_ms"] - job["front_start_ms"]
                case_request = replace(
                    case_request,
                    front_start_ms=signal_at - history_ms,
                    decision_at_ms=signal_at,
                    evaluation_end_ms=signal_at
                    + parameters["entry_deadline_ms"]
                    + parameters["hold_ms"],
                )
            row["stage"] = "PREPARE"
            prepared = prepare_local_case(
                case_request,
                config,
                root / "input",
                store_dir,
                data_api=data_api,
                cost_profile=profile,
            )
            row["quality"] = prepared["quality"]
            row["stage"] = "PLAN"
            planned = plan_local_p01(
                root / "input", parameters, root / "plugin", strategy=job["strategy"]
            )
            if row["mode"] == "SCAN" and planned["decision"] == "NO_TRADE":
                raise ValueError("Scan signal was not reproduced by the frozen single-case plan")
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
    if progress:
        progress(len(rows), len(spec["jobs"]))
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
    from validation_core.iteration import iteration_summary

    review["structured_summary"] = iteration_summary(spec, report)
    for name, value in (("BatchReport.json", report), ("IterationReview.json", review)):
        (output / name).write_text(canonical(value) + "\n", encoding="utf-8")
    names = ("GenerationSpec.json", "BatchReport.json", "IterationReview.json")
    receipt = {
        "version": VERSION,
        "files": {name: hashlib.sha256((output / name).read_bytes()).hexdigest() for name in names},
    }
    (output / "BatchReceipt.json").write_text(canonical(receipt) + "\n", encoding="utf-8")
    from validation_core.failure_review import write_failure_review

    write_failure_review(output, output / "analysis")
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
    """Point-in-time candidates from the monthly universe pool (docs/data/universe.md).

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
    if split not in {"TRAIN", "VALIDATION", "REGRESSION", "FORWARD_RESEARCH"}:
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
        if split == "FORWARD_RESEARCH":
            from validation_core.contracts import FORWARD_RESEARCH_START_MS

            start = max(start, FORWARD_RESEARCH_START_MS + history_ms)
        slots = (end - evaluation_ms - start) // STEP_MS + 1
        if slots <= 0:
            continue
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


def sampling_audit(candidates: list[dict], spec: dict) -> dict:
    """Describe the frozen draw without reading prices or ranking realized outcomes."""

    def unique(items):
        return sorted(
            {(x["symbol"], x["decision_at_ms"], x["evaluation_end_ms"], x["split"]) for x in items}
        )

    def distribution(items):
        stamps = [datetime.fromtimestamp(x[1] / 1000, UTC) for x in items]
        return {
            "windows": len(items),
            "distinct_symbols": len({x[0] for x in items}),
            "by_month_utc": dict(sorted(Counter(t.strftime("%Y-%m") for t in stamps).items())),
            "by_hour_utc": dict(sorted(Counter(f"{t.hour:02d}" for t in stamps).items())),
            "by_weekday_utc": dict(sorted(Counter(t.strftime("%A") for t in stamps).items())),
        }

    return {
        "kind": "FROZEN_RANDOM_SAMPLING_AUDIT_V1",
        "seed": spec["seed"],
        "universe_source": spec["universe_source"],
        "candidates_after_isolation": distribution(unique(candidates)),
        "selected": distribution(unique(spec["jobs"])),
        "selected_windows": [
            {"symbol": s, "decision_at_ms": t, "evaluation_end_ms": e, "split": p}
            for s, t, e, p in unique(spec["jobs"])
        ],
        "selection": "UNIFORM_DISTINCT_SYMBOLS_THEN_RANDOM_ELIGIBLE_WINDOWS",
        "uniform_calendar_months_guaranteed": False,
        "outcomes_or_prices_used_for_sampling": False,
    }


def sample_generation(
    candidates,
    count: int,
    seed: int,
    generation: int,
    code_version: str,
    config: dict,
    cost_profile: dict,
    universe_source: str,
    windows_per_symbol: int = 1,
    modes: tuple[str, ...] = ("IMMEDIATE", "CONDITIONAL"),
    scan_ms: int | None = None,
    strategies: tuple[str, ...] = ("P01_DUAL_5M",),
    base_parameters: dict | None = None,
):
    """Seeded sampling from an explicit eligibility list, paired across the given modes.

    With windows_per_symbol > 1 each coin gets up to that many windows whose evaluation
    periods do not overlap; they are still one coin (see effective_sample_size).
    """
    integer(seed, "seed")
    integer(count, "count")
    integer(windows_per_symbol, "windows_per_symbol")
    frozen_parameters = dict(DUAL_PARAMETERS) if base_parameters is None else dict(base_parameters)
    validate_parameters(frozen_parameters)
    if (
        not strategies
        or len(set(strategies)) != len(strategies)
        or not set(strategies) <= set(RESEARCH_STRATEGIES)
    ):
        raise ValueError("Select distinct registered research strategies")
    if (
        not windows_per_symbol
        or not modes
        or not set(modes) <= {"IMMEDIATE", "CONDITIONAL", "SCAN"}
    ):
        raise ValueError("Need >=1 window per symbol and known modes")
    if ("SCAN" in modes) != (scan_ms is not None):
        raise ValueError("scan_ms is required exactly when SCAN is sampled")
    by_symbol = defaultdict(list)
    for item in candidates:
        if not isinstance(item, dict) or set(item) != WINDOW_KEYS:
            raise ValueError("Candidate fields must be explicit symbol/window/split records")
        if "STR017_FALSE_BREAK_15M_RESEARCH" in strategies:
            # Use only original eligible slots already aligned to the common grid.
            # Never shift a previously screened window into an excluded interval.
            if any(
                item[key] % 900_000
                for key in ("front_start_ms", "decision_at_ms", "evaluation_end_ms")
            ):
                continue
        by_symbol[item["symbol"]].append(item)
    if not 0 < count <= len(by_symbol):
        raise ValueError("Not enough distinct eligible symbols; do not silently repeat coins")
    rng = random.Random(seed)
    jobs = []
    for index, symbol in enumerate(rng.sample(sorted(by_symbol), count)):
        options = sorted(by_symbol[symbol], key=canonical)
        if windows_per_symbol == 1:
            chosen = [rng.choice(options)]
        else:
            rng.shuffle(options)
            chosen = []
            for item in options:
                if len(chosen) == windows_per_symbol:
                    break
                if all(
                    item["evaluation_end_ms"] <= c["decision_at_ms"]
                    or c["evaluation_end_ms"] <= item["decision_at_ms"]
                    for c in chosen
                ):
                    chosen.append(item)
            chosen.sort(key=lambda c: c["decision_at_ms"])
        for number, selected in enumerate(chosen):
            for mode in modes:
                suffix = (
                    f"{index}_{mode}" if windows_per_symbol == 1 else f"{index}_{number}_{mode}"
                )
                for strategy in strategies:
                    if strategy in DUAL_STRATEGIES:
                        parameters = {**frozen_parameters, "mode": mode}
                        if mode == "SCAN":
                            parameters["scan_ms"] = scan_ms
                    else:
                        if mode != "IMMEDIATE":
                            continue
                        parameters = dict(RESEARCH_STRATEGIES[strategy])
                    start = selected["front_start_ms"] - (
                        STEP_MS if strategy == "P01_DUAL_CONFIRM_5M" else 0
                    )
                    jobs.append(
                        {
                            **selected,
                            "front_start_ms": start,
                            "run_id": f"g{generation}_{suffix}"
                            + (f"_{strategy}" if len(strategies) > 1 else ""),
                            "strategy": strategy,
                            "parameters": dict(parameters),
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
