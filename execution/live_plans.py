"""Freeze research signals from current closed OKX bars, without account writes."""

from hashlib import sha256
from pathlib import Path

from execution.history import AuditEvent
from execution.live_source import verify_live_archive
from execution.research_report import failure_reason
from execution.runtime_store import exclusive_file
from validation_core.contracts import RunManifest, SourceRef, canonical, digest
from validation_core.plugins import generate_frozen_plan


def annotate_analysis(scan, bindings, *, final=False):
    """Classify display metadata without constructing a strategy or permitting an order."""
    from execution.live_engine import regime_matches

    completed = 0
    for row in scan["rows"]:
        reason = row.get("reason", "")
        if reason == "PLAN_EVALUATION_REQUIRED":
            intervals = [
                factory.spec.execution_interval_ms
                for factory, _params, regime in bindings.values()
                if regime_matches(row.get("regime"), regime)
            ]
            due = [step for step in intervals if scan["decision_at_ms"] % step == 0]
            if not intervals:
                row.update(
                    reason="NO_STRATEGY_FOR_REGIME", analysis_status="NO_MATCHING_RESEARCH_STRATEGY"
                )
            elif not due:
                row.update(
                    reason="WAIT_STRATEGY_BAR_CLOSE",
                    analysis_status="WAIT_BAR_CLOSE",
                    next_decision_at_ms=min(
                        (scan["decision_at_ms"] // step + 1) * step for step in intervals
                    ),
                )
            elif final:
                row.update(reason="ANALYSIS_DEFERRED_EXECUTION_STATE", analysis_status="DEFERRED")
            else:
                row["analysis_status"] = "ANALYZING"
        elif reason.startswith("RESEARCH_SIGNAL:"):
            row["analysis_status"] = "COMPLETE"
        elif reason.startswith(("DATA:", "REGIME_UNKNOWN:")) or reason == "CLOSED_HISTORY_UNKNOWN":
            row["analysis_status"] = "INPUT_OR_ANALYSIS_ERROR"
        elif not row.get("analysis_status"):
            row["analysis_status"] = "EXECUTION_OR_DATA_STATE"
        completed += row.get("analysis_status") != "ANALYZING"
    scan["analysis_progress"] = {"completed": completed, "total": len(scan["rows"])}
    return scan


def freeze_candidate(
    scanner, store, row, plugin, parameters, cutoff, investment, leverage, *, venue="LIVE_DEMO"
):
    exits = [
        e["known_at_ms"]
        for e in store.history.events()
        if e["event"] in {"LIVE_POSITION_SETTLED", "LOCAL_PAPER_POSITION_SETTLED"}
    ]
    last_exit = max(exits) if exits else None
    if last_exit is not None and last_exit > cutoff:
        raise ValueError("Execution state was not available at the decision cutoff")
    history = scanner.history(
        row["instrument"],
        plugin.spec.execution_interval_ms,
        plugin.spec.minimum_history_bars,
        cutoff,
    )
    root = Path(__file__).resolve().parents[1]
    code_hash = digest(
        {
            str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest()
            for folder in ("validation_strategies", "validation_core")
            for p in sorted((root / folder).glob("*.py"))
        }
    )
    market_source = getattr(scanner, "source", {"id": "LEGACY_UNSPECIFIED"})
    binding = {
        "investment": str(investment),
        "leverage": leverage,
        "market_data_source": market_source,
    }
    diagnostic = getattr(plugin, "diagnostics", None)
    factors = diagnostic(history) if diagnostic else None
    if diagnostic:
        binding["factor_observations"] = factors
    source_hash = digest((plugin.spec, dict(parameters), code_hash, market_source))
    run_id = (
        "live-v2-"
        + digest(
            (
                row["symbol"],
                plugin.spec,
                cutoff,
                source_hash,
                investment,
                leverage,
                last_exit,
                venue,
            )
        )[:24]
    )
    archive = store.path.parent / "live-plans" / run_id
    if archive.exists():
        manifest, plan = verify_live_archive(archive)
    else:
        manifest = RunManifest(
            run_id,
            0,
            0,
            row["symbol"],
            plugin.spec.execution_interval_ms,
            plugin.spec.execution_interval_ms,
            history[0].start_ms,
            cutoff,
            cutoff + 86_400_000,
            venue,
            investment,
            "sha256:" + code_hash,
            digest(binding),
            (
                SourceRef(
                    "TRADE_OHLCV",
                    "HistoryPrefix.json",
                    sha256((canonical(history) + "\n").encode()).hexdigest(),
                ),
            ),
        )
        plan = generate_frozen_plan(
            plugin, manifest, dict(parameters), history, archive, last_exit_at_ms=last_exit
        )
        (archive / "MarketDataSource.json").write_bytes((canonical(binding) + "\n").encode())
        verify_live_archive(archive)
    store.cache("live-plan:" + digest(plan), {"path": str(archive)})
    row.update(
        selected_strategy=plan.strategy_id,
        strategy_version=plan.strategy_version,
        research_authorized=True,
        decision=plan.decision,
        reason="RESEARCH_SIGNAL:" + ",".join(plan.reason_codes),
        plan_hash=digest(plan),
        formally_admitted=False,
        actual_observed_at_ms=scanner.clock(),
        market_data_source=market_source,
        signal_diagnostics=factors,
    )
    with exclusive_file(store.path.with_suffix(".lock")):
        if store.history.find_event("live-plan:" + digest(plan)) is not None:
            return plan, archive
        state, known_at = store.history.snapshot()
        store.history.append(
            AuditEvent(
                "live-plan:" + digest(plan),
                state,
                "LIVE_RESEARCH_PLAN",
                max(known_at, row["actual_observed_at_ms"]),
                state,
                ",".join(plan.reason_codes),
                "UNKNOWN",
                symbol=row["symbol"],
                strategy_version=plan.strategy_version,
                evidence_json=canonical(
                    {
                        "plan": plan,
                        "manifest": manifest,
                        "plan_hash": digest(plan),
                        "actual_observed_at_ms": row["actual_observed_at_ms"],
                        "formal_admission": False,
                        "market_data_source": market_source,
                        "signal_diagnostics": factors,
                    }
                ),
            )
        )
    return plan, archive


def plan_observation(
    scanner, store, scan, investment, leverage, *, venue="LIVE_DEMO", progress=lambda: None
):
    from execution.live_engine import deployed_plugins, regime_matches, research_versions

    scan["analysis_progress"] = {"completed": 0, "total": len(scan["rows"])}
    for index, row in enumerate(scan["rows"]):
        matched = False
        versions = (
            research_versions("LOCAL_PAPER") if venue == "LOCAL_PAPER" else research_versions()
        )
        for strategy, _version in versions:
            factory, parameters, regime = deployed_plugins()[strategy]
            plugin = factory()
            if not regime_matches(row["regime"], regime):
                continue
            matched = True
            interval = plugin.spec.execution_interval_ms
            if scan["decision_at_ms"] % interval:
                row.update(
                    analysis_status="WAIT_BAR_CLOSE",
                    reason="WAIT_STRATEGY_BAR_CLOSE",
                    next_decision_at_ms=(scan["decision_at_ms"] // interval + 1) * interval,
                )
                progress()
                continue
            row.update(analysis_status="ANALYZING", selected_strategy=strategy)
            progress()
            try:
                freeze_candidate(
                    scanner,
                    store,
                    row,
                    plugin,
                    parameters,
                    scan["decision_at_ms"],
                    investment,
                    leverage,
                    venue=venue,
                )
                row["analysis_status"] = "COMPLETE"
            except Exception as error:
                category, reason = failure_reason(error)
                row.update(
                    reason=category + ":" + reason,
                    decision="NO_TRADE",
                    analysis_status="INPUT_OR_ANALYSIS_ERROR",
                )
            progress()
        if not matched:
            row["analysis_status"] = "NO_MATCHING_RESEARCH_STRATEGY"
            if row.get("reason") == "PLAN_EVALUATION_REQUIRED":
                row["reason"] = "NO_STRATEGY_FOR_REGIME"
            progress()
        scan["analysis_progress"]["completed"] = index + 1
        progress()
    return scan
