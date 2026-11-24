"""Immutable JSON file boundary for an offline, single-case research replay."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

from validation_core.contracts import (
    Bar,
    EvaluationWindow,
    FrozenPlan,
    GenerationReport,
    RunManifest,
    SourceRef,
    canonical,
    checked_keys,
    decimal,
    digest,
    freeze_plan,
    guard_new_evaluation,
    load_frozen,
)
from validation_core.plugins import (
    BackgroundObservation,
    generate_frozen_plan,
    verify_plugin_archive,
)
from validation_core.replay import FundingEvent, SimulationConfig, replay
from validation_core.sampling import release_final, sample_files


def read_source(path: Path | None, kind: str, manifest: RunManifest) -> list:
    refs = [s for s in manifest.sources if s.kind == kind]
    if path is None:
        if refs:
            raise ValueError(f"Missing file for declared source {kind}")
        return []
    raw = path.read_bytes()
    if len(refs) != 1 or hashlib.sha256(raw).hexdigest() != refs[0].sha256:
        raise ValueError(f"Source checksum mismatch: {kind}")
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("Source must be a JSON array")
    return data


def run_files(
    frozen: Path,
    config_path: Path,
    trade: Path,
    output: Path,
    mark: Path | None = None,
    funding_path: Path | None = None,
    consumed_path: Path | None = None,
    stress_bps: str = "2",
) -> dict:
    # The frozen decision is read/validated BEFORE any evaluation market file.
    manifest, plan = load_frozen(frozen)
    if manifest.split in {"LIVE_DEMO", "LOCAL_PAPER"}:
        raise ValueError("Live demo signal archives are not historical evaluation cases")
    if (frozen.parent / "PluginReceipt.json").exists():
        if verify_plugin_archive(frozen.parent) != (manifest, plan):
            raise ValueError("Plugin archive does not match this frozen input")
    from validation_core.signal_plan import SignalPlan

    history = ()
    if isinstance(plan, SignalPlan) and plan.signal_exit and plan.decision != "NO_TRADE":
        if not (frozen.parent / "PluginReceipt.json").is_file():
            raise ValueError("Signal plans require receipt-verified history")
        history = tuple(
            Bar(**b) for b in json.loads((frozen.parent / "HistoryPrefix.json").read_bytes())
        )
    data = json.loads(config_path.read_text(encoding="utf-8"))
    checked_keys(SimulationConfig, data)
    config = SimulationConfig(**data)
    consumed = ()
    if consumed_path is not None:
        consumed = tuple(
            RunManifest.from_dict(x) for x in json.loads(consumed_path.read_text(encoding="utf-8"))
        )
    guard_new_evaluation(manifest, consumed)
    bars = tuple(Bar(**b) for b in read_source(trade, "TRADE_OHLCV", manifest))
    marks = tuple(Bar(**b) for b in read_source(mark, "MARK_OHLC", manifest))
    funding = tuple(FundingEvent(**f) for f in read_source(funding_path, "FUNDING", manifest))
    result = replay(manifest, plan, config, bars, marks, funding, history=history)
    stress = decimal(stress_bps)
    if stress <= 0:
        raise ValueError("Stress must be positive")
    scenarios = []
    for bps in sorted(
        {
            max(decimal(0), config.slippage_bps - stress),
            config.slippage_bps,
            config.slippage_bps + stress,
        }
    ):
        scenario_config = replace(config, slippage_bps=bps)
        scenario_manifest = replace(manifest, simulation_config_hash=digest(scenario_config))
        scenario_plan = replace(plan, manifest_hash=digest(scenario_manifest))
        scenario = replay(
            scenario_manifest, scenario_plan, scenario_config, bars, marks, funding, history=history
        )
        scenarios.append(
            {
                "slippage_bps": str(bps),
                "status": scenario.status,
                "modeled_return": scenario.modeled_return,
                "net_return": scenario.net_return,
                "config_hash": digest(scenario_config),
                "origin_plan_hash": digest(plan),
            }
        )
    result = replace(result, slippage_sensitivity=tuple(scenarios))
    report = GenerationReport(
        manifest.schema_version,
        manifest.generation,
        (manifest.run_id,),
        manifest.split,
        (EvaluationWindow(manifest.symbol, manifest.front_start_ms, manifest.evaluation_end_ms),),
        (plan.case_id,) if manifest.split == "REGRESSION" else (),
        False,
        ("SINGLE_CASE_RESEARCH", "NO_STRATEGY_ADMISSION"),
    )
    # Exclusive directory creation: an earlier report is never silently replaced.
    output.mkdir(parents=True, exist_ok=False)
    for name, payload in (
        ("RunManifest", manifest),
        ("FrozenPlan", plan),
        ("ReplayResult", result),
        ("GenerationReport", report),
    ):
        (output / f"{name}.json").write_text(canonical(payload) + "\n", encoding="utf-8")
    from validation_core.stop_audit import stop_cost_audit

    (output / "StopCostAudit.json").write_text(
        canonical(stop_cost_audit(plan, config, result)) + "\n", encoding="utf-8"
    )
    return {
        "status": result.status,
        "output": str(output),
        "plan_hash": digest(plan),
        "synthetic_performance_is_not_strategy_evidence": True,
    }


def demo(root: Path) -> dict:
    """A fixed toy intent, not P01 or an AI prediction, with no network access."""
    root.mkdir(parents=True, exist_ok=False)
    config = SimulationConfig(funding_complete=True)
    # Fixture generator is the evaluator, not an analyst; no empirical blind claim.
    bars = (
        Bar(300_000, 600_000, "100", "100.4", "99.6", "100.2"),
        Bar(600_000, 900_000, "100.2", "103", "100", "102"),
    )
    (root / "trade.json").write_text(canonical(bars), encoding="utf-8")
    (root / "funding.json").write_text("[]", encoding="utf-8")
    refs = tuple(
        SourceRef(kind, path.name, hashlib.sha256(path.read_bytes()).hexdigest())
        for kind, path in (("TRADE_OHLCV", root / "trade.json"), ("FUNDING", root / "funding.json"))
    )
    manifest = RunManifest(
        "toy-demo",
        0,
        7,
        "SYNTHETIC",
        300_000,
        300_000,
        0,
        300_000,
        1_200_000,
        "TRAIN",
        "100",
        "core-v0.3",
        digest(config),
        refs,
    )
    plan = FrozenPlan(
        "toy-case",
        digest(manifest),
        "TOY_FIXED_INTENT",
        "0.1",
        "toy-1",
        300_000,
        "IMMEDIATE",
        "LONG",
        ("SYNTHETIC_FIXTURE",),
        600_000,
        600_000,
        "100.5",
        "99",
        "TRADE",
        "2",
        None,
        None,
    )
    (root / "config.json").write_text(canonical(config), encoding="utf-8")
    freeze_plan(root / "frozen.json", manifest, plan)
    return run_files(
        root / "frozen.json",
        root / "config.json",
        root / "trade.json",
        root / "results",
        funding_path=root / "funding.json",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("demo", help="Run a toy fixture, no real market claims")
    sample.add_argument("--output", type=Path, required=True)
    run = commands.add_parser("run", help="Replay a previously frozen single case")
    for name in ("frozen", "config", "trade", "output"):
        run.add_argument(f"--{name}", type=Path, required=True)
    for name in ("mark", "funding", "consumed"):
        run.add_argument(f"--{name}", type=Path)
    run.add_argument("--stress-bps", default="2")
    planning = commands.add_parser("plan-p01", help="Freeze P01 from normalized history only")
    for name in ("manifest", "history", "parameters", "output"):
        planning.add_argument(f"--{name}", type=Path, required=True)
    planning.add_argument("--background", type=Path)
    planning.add_argument("--last-exit-at-ms", type=int)
    local_prepare = commands.add_parser(
        "prepare-local", help="Export a local research case, no download"
    )
    for name in ("request", "config", "output"):
        local_prepare.add_argument(f"--{name}", type=Path, required=True)
    local_prepare.add_argument("--store-dir", type=Path)
    local_prepare.add_argument("--cost-profile", type=Path)
    local_prepare.add_argument("--funding-events", type=Path)
    local_prepare.add_argument("--okx-archive", type=Path)
    local_plan = commands.add_parser(
        "plan-local-p01", aliases=["plan-local-strategy"], help="Freeze a registered local strategy"
    )
    for name in ("case", "parameters", "output"):
        local_plan.add_argument(f"--{name}", type=Path, required=True)
    local_plan.add_argument("--last-exit-at-ms", type=int)
    local_plan.add_argument(
        "--strategy",
        choices=(
            "G1_P01_5M_LONG",
            "P01_DUAL_5M",
            "P01_DUAL_CONFIRM_5M",
            "STR011_RANGE_5M_RESEARCH",
            "STR017_FALSE_BREAK_15M_RESEARCH",
        ),
        default="G1_P01_5M_LONG",
    )
    generation = commands.add_parser("run-generation", help="Run a frozen local research batch")
    for name in ("spec", "output"):
        generation.add_argument(f"--{name}", type=Path, required=True)
    generation.add_argument("--store-dir", type=Path)
    generation.add_argument("--recovery-manifest", type=Path)
    generation.add_argument("--previous", type=Path)
    review = commands.add_parser(
        "review-batch", help="Summarize receipt-verified failures without modifying old runs"
    )
    review.add_argument("--previous", type=Path, required=True)
    review.add_argument("--output", type=Path, required=True)
    review.add_argument("--paper-feedback", type=Path)
    sample_generation = commands.add_parser("sample-generation", help="Seeded paired-mode jobs")
    for name in ("candidates", "config", "cost-profile", "output"):
        sample_generation.add_argument(f"--{name}", type=Path, required=True)
    for name, default in (("count", 30), ("seed", 7), ("generation", 1)):
        sample_generation.add_argument(f"--{name}", type=int, default=default)
    sample_generation.add_argument("--code-version", required=True)
    sample_generation.add_argument("--universe-source", required=True)
    sample_generation.add_argument("--windows-per-symbol", type=int, default=1)
    sample_generation.add_argument(
        "--strategies",
        nargs="+",
        default=["P01_DUAL_5M"],
        choices=[
            "ADAPTIVE_V2_5M",
            "P01_DUAL_5M",
            "P01_DUAL_CONFIRM_5M",
            "STR004_TREND_PULLBACK_5M_RESEARCH",
            "STR005_BREAKOUT_PULLBACK_5M_RESEARCH",
            "STR011_RANGE_5M_RESEARCH",
            "STR017_FALSE_BREAK_15M_RESEARCH",
            "STR023_NR7_BREAKOUT_5M_RESEARCH",
            "STR036_SHORT_HORIZON_5M_RESEARCH",
        ],
    )
    sample_generation.add_argument(
        "--modes", nargs="+", default=["IMMEDIATE", "CONDITIONAL"],
        choices=["IMMEDIATE", "CONDITIONAL", "SCAN"],
    )  # fmt: skip
    sample_generation.add_argument("--scan-hours", type=int, help="SCAN watch length (frozen)")
    sample_generation.add_argument("--observed-sources", type=Path)
    h1 = commands.add_parser(
        "prepare-h1-iteration", help="Freeze the next paired H1 TRAIN generation"
    )
    for name in ("previous", "candidates", "output"):
        h1.add_argument(f"--{name}", type=Path, required=True)
    h1.add_argument(
        "--observed-archive",
        type=Path,
        action="append",
        required=True,
        help="Receipt-verified observed batch directory; repeat for all independent batches",
    )
    h1.add_argument(
        "--observed-case",
        type=Path,
        action="append",
        default=[],
        help="Receipt-verified standalone case input directory; repeat for all observed cases",
    )
    h1.add_argument("--count", type=int, default=200)
    h1.add_argument("--seed", type=int, required=True)
    h1.add_argument("--code-version", required=True)
    h1.add_argument("--windows-per-symbol", type=int, default=3)
    h1.add_argument("--scan-hours", type=int, default=24)
    from_pool = commands.add_parser(
        "pool-candidates", help="Point-in-time candidate windows from the monthly coin pool"
    )
    from_pool.add_argument("--pool", type=Path, required=True, help="pool_top*.csv (data pool)")
    from_pool.add_argument("--first-month", required=True)
    from_pool.add_argument("--last-month", required=True)
    from_pool.add_argument("--split", default="TRAIN")
    from_pool.add_argument("--history-days", type=int, default=21)
    from_pool.add_argument("--eval-hours", type=int, default=6)
    from_pool.add_argument("--per-symbol-month", type=int, default=1)
    from_pool.add_argument("--seed", type=int, default=7)
    from_pool.add_argument("--output", type=Path, required=True)
    local_run = commands.add_parser(
        "run-local", help="Replay a frozen local case with quality flags"
    )
    for name in ("case", "frozen", "output"):
        local_run.add_argument(f"--{name}", type=Path, required=True)
    local_run.add_argument("--consumed", type=Path)
    batch = commands.add_parser(
        "sample", help="Freeze seeded research/final metadata, no price reads"
    )
    for name in ("candidates", "sampling-config", "output"):
        batch.add_argument(f"--{name}", type=Path, required=True)
    release = commands.add_parser("release-final", help="Release metadata only after study closure")
    for name in ("batch", "study-closed", "output"):
        release.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "demo":
            result = demo(args.output)
        elif args.command == "review-batch":
            from validation_core.failure_review import write_failure_review

            result = write_failure_review(args.previous, args.output, args.paper_feedback)
        elif args.command == "prepare-local":
            from validation_core.costs import (
                DEFAULT_COST_PROFILE,
                OKX_COST_PROFILE,
                VenueCostProfile,
            )
            from validation_core.local_data import case_request_from_dict, prepare_local_case

            values = json.loads(args.request.read_text(encoding="utf-8"))
            config_values = json.loads(args.config.read_text(encoding="utf-8"))
            checked_keys(SimulationConfig, config_values)
            profile = DEFAULT_COST_PROFILE
            data_api = None
            if args.okx_archive is not None:
                from data.okx_history import ArchiveReader

                data_api = ArchiveReader(args.okx_archive)
                profile = OKX_COST_PROFILE
            if args.cost_profile is not None:
                profile_values = json.loads(args.cost_profile.read_text(encoding="utf-8"))
                checked_keys(VenueCostProfile, profile_values)
                profile = VenueCostProfile(**profile_values)
            funding_events = None
            if args.funding_events is not None:
                event_values = json.loads(args.funding_events.read_text(encoding="utf-8"))
                if not isinstance(event_values, list):
                    raise ValueError("External funding input must be an array")
                for event in event_values:
                    checked_keys(FundingEvent, event)
                funding_events = tuple(FundingEvent(**x) for x in event_values)
            result = prepare_local_case(
                case_request_from_dict(values),
                SimulationConfig(**config_values),
                args.output,
                args.store_dir,
                data_api=data_api,
                cost_profile=profile,
                funding_events=funding_events,
            )
        elif args.command in {"plan-local-p01", "plan-local-strategy"}:
            from validation_core.local_data import plan_local_p01

            result = plan_local_p01(
                args.case,
                json.loads(args.parameters.read_text(encoding="utf-8")),
                args.output,
                args.last_exit_at_ms,
                args.strategy,
            )
        elif args.command == "run-generation":
            from validation_core.generation import run_generation

            data_api = None
            if args.recovery_manifest is not None:
                from validation_core.recovery import SupplementedData

                if args.store_dir is None:
                    raise ValueError("Recovery requires an explicit --store-dir")
                data_api = SupplementedData(args.store_dir, args.recovery_manifest)
                recovery_tag = f"RECOVERY_MANIFEST_SHA256={data_api.manifest_sha256}"
                if recovery_tag not in json.loads(args.spec.read_bytes())["changes"]:
                    raise ValueError("Frozen spec must identify the recovery manifest checksum")
            result = run_generation(
                args.spec,
                args.output,
                args.store_dir,
                args.previous,
                data_api=data_api,
                progress=lambda done, total: print(
                    f"PROGRESS {done}/{total}", file=sys.stderr, flush=True
                ),
            )
        elif args.command == "prepare-h1-iteration":
            from validation_core.generation import read_json
            from validation_core.iteration import prepare_h1_iteration

            spec = prepare_h1_iteration(
                args.previous,
                read_json(args.candidates),
                args.count,
                args.seed,
                args.code_version,
                args.windows_per_symbol,
                args.scan_hours * 3_600_000,
                observed_archives=args.observed_archive,
                observed_cases=args.observed_case,
            )
            with args.output.open("x", encoding="utf-8") as target:
                target.write(canonical(spec) + "\n")
            result = {
                "output": str(args.output),
                "spec_hash": digest(spec),
                "generation": spec["generation"],
                "state": "FROZEN_NOT_RUN",
                "jobs": len(spec["jobs"]),
            }
        elif args.command == "sample-generation":
            from validation_core.generation import read_json, sample_generation, sampling_audit

            candidates = read_json(args.candidates)
            isolation = None
            if args.output.exists():
                raise ValueError("Frozen specification already exists")
            if args.observed_sources is not None:
                from research.evidence import isolate_candidates

                candidates, isolation = isolate_candidates(
                    candidates, read_json(args.observed_sources)
                )
            spec = sample_generation(
                candidates,
                args.count,
                args.seed,
                args.generation,
                args.code_version,
                read_json(args.config),
                read_json(args.cost_profile),
                args.universe_source,
                args.windows_per_symbol,
                tuple(args.modes),
                args.scan_hours * 3_600_000 if args.scan_hours is not None else None,
                tuple(args.strategies),
            )
            if isolation is not None:
                spec["changes"].append("Observed sample exclusion receipt: " + digest(isolation))
                with (args.output.parent / "SamplingIsolation.json").open(
                    "x", encoding="utf-8"
                ) as stream:
                    stream.write(canonical(isolation) + "\n")
            audit = sampling_audit(candidates, spec)
            spec["changes"].append("Frozen random sampling audit: " + digest(audit))
            with (args.output.parent / "SamplingAudit.json").open("x", encoding="utf-8") as stream:
                stream.write(canonical(audit) + "\n")
            with args.output.open("x", encoding="utf-8") as target:
                target.write(canonical(spec) + "\n")
            result = {
                "output": str(args.output),
                "spec_hash": digest(spec),
                "jobs": len(spec["jobs"]),
            }
        elif args.command == "pool-candidates":
            from validation_core.generation import pool_candidates

            candidates = pool_candidates(
                args.pool,
                args.first_month,
                args.last_month,
                args.split,
                args.history_days * 86_400_000,
                args.eval_hours * 3_600_000,
                args.per_symbol_month,
                args.seed,
            )
            with args.output.open("x", encoding="utf-8") as target:
                target.write(canonical(candidates) + "\n")
            result = {
                "output": str(args.output),
                "candidates": len(candidates),
                "symbols": len({c["symbol"] for c in candidates}),
            }
        elif args.command == "run-local":
            from validation_core.local_data import run_local_case

            result = run_local_case(args.case, args.frozen, args.output, args.consumed)
        elif args.command == "plan-p01":
            from validation_strategies.p01 import P01Plugin

            manifest = RunManifest.from_dict(json.loads(args.manifest.read_text(encoding="utf-8")))
            history = tuple(Bar(**x) for x in json.loads(args.history.read_text(encoding="utf-8")))
            parameters = json.loads(args.parameters.read_text(encoding="utf-8"))
            background = (
                tuple(
                    BackgroundObservation(**x)
                    for x in json.loads(args.background.read_text(encoding="utf-8"))
                )
                if args.background
                else ()
            )
            plan = generate_frozen_plan(
                P01Plugin(),
                manifest,
                parameters,
                history,
                args.output,
                background,
                args.last_exit_at_ms,
            )
            result = {
                "decision": plan.decision,
                "plan_hash": digest(plan),
                "output": str(args.output),
            }
        elif args.command == "sample":
            result = sample_files(args.candidates, args.sampling_config, args.output)
        elif args.command == "release-final":
            result = release_final(args.batch, args.study_closed, args.output)
        else:
            result = run_files(
                args.frozen,
                args.config,
                args.trade,
                args.output,
                args.mark,
                args.funding,
                args.consumed,
                args.stress_bps,
            )
    except (ValueError, TypeError, OSError) as error:
        parser.exit(2, f"Validation failed: {error}\n")
    print(canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
