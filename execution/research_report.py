"""Export observed demo failures for research, without self-tuning or admission."""

import json
from collections import Counter
from decimal import Decimal

from validation_core.contracts import digest

KNOWN_REASONS = {
    "Unsupported live history request": ("DATA", "HISTORY_REQUEST_UNSUPPORTED"),
    "Execution state was not available at the decision cutoff": (
        "EXECUTION",
        "DECISION_PRECEDES_LAST_EXIT",
    ),
    "Required OKX risk field unknown": ("RISK", "RISK_FIELD_UNKNOWN"),
    "Complete live strategy history unavailable": ("DATA", "HISTORY_INCOMPLETE"),
    "Previously cached confirmed candle changed": ("DATA", "CANDLE_REVISION_CONFLICT"),
    "No executable quote within frozen limits": ("EXECUTION", "QUOTE_OUTSIDE_FROZEN_LIMIT"),
    "Quote stale": ("EXECUTION", "QUOTE_STALE"),
    "Prior account settlement unknown": ("COST", "SETTLEMENT_UNKNOWN"),
    "Unclassified account cashflow": ("RISK", "UNCLASSIFIED_ACCOUNT_CASHFLOW"),
    "Account risk occupied or unknown": ("RISK", "ACCOUNT_OCCUPIED_OR_UNKNOWN"),
    "Funding snapshot unknown or stale": ("RISK", "FUNDING_SNAPSHOT_UNKNOWN"),
    "Tier coverage or leverage unknown": ("RISK", "TIER_OR_LEVERAGE_UNKNOWN"),
    "Daily bills coverage incomplete": ("COST", "DAILY_BILLS_INCOMPLETE"),
    "No verified liquidation cushion": ("RISK", "LIQUIDATION_CUSHION_INSUFFICIENT"),
    "Risk snapshot stale or unrelated circuit": ("RISK", "RISK_SNAPSHOT_STALE"),
}


def failure_reason(error):
    # Only known internal validation strings may be exported. API exception text
    # is never included, even if it contains credentials or request headers.
    if type(error) is ValueError and str(error) in KNOWN_REASONS:
        return KNOWN_REASONS[str(error)]
    return "UNKNOWN", type(error).__name__


def demo_research_report(history) -> dict:
    events = history.events()
    test_only = any(
        (json.loads(e.get("evidence_json") or "{}").get("simulation_policy") or {}).get(
            "ignore_loss_limits"
        )
        is True
        for e in events
        if e["event"] in {"ENTRY_INTENT_RESERVED", "SIMULATION_CIRCUIT_POLICY"}
    )
    failures, signals = Counter(), Counter()
    sources = Counter()
    settlements = []
    for event in events:
        if event["event"] in {
            "LIVE_RESEARCH_CANDIDATE_SKIPPED",
            "LIVE_RESEARCH_RISK_REJECTED",
            "LIVE_EXIT_SIGNAL_UNKNOWN",
            "BROKER_PROTOCOL_ERROR",
            "ORDER_UNKNOWN",
            "EXPOSURE_UNRESOLVED",
            "ENTRY_NOT_FILLED",
            "LOCAL_PAPER_EXIT_DATA_UNKNOWN",
        }:
            failures[event["reason"]] += 1
        if event["event"] == "LIVE_RESEARCH_PLAN":
            signals[(event.get("strategy_version"), event["reason"])] += 1
            evidence = json.loads(event.get("evidence_json") or "{}")
            sources[(evidence.get("market_data_source") or {}).get("id", "LEGACY_UNSPECIFIED")] += 1
        if event["event"] == "LIVE_POSITION_SETTLED":
            evidence = json.loads(event["evidence_json"])
            settlements.append(
                {"event_id": event["event_id"], "symbol": event["symbol"], **evidence}
            )
    known = [
        Decimal(s["settlement"]["net_pnl"])
        for s in settlements
        if s["settlement"]["complete"] is True and s["settlement"]["net_pnl"] is not None
    ]
    return {
        "kind": "LIVE_DEMO_RESEARCH_FEEDBACK_V1",
        "formal_admission": False,
        "historical_validation_result": False,
        "simulation_circuit_test_only": test_only,
        "events_sha256": digest(events),
        "failure_counts": dict(sorted(failures.items())),
        "signal_counts": [
            {"strategy_version": version, "reason": reason, "count": count}
            for (version, reason), count in sorted(signals.items(), key=lambda item: str(item[0]))
        ],
        "market_data_source_counts": dict(sorted(sources.items())),
        "closed_positions": len(settlements),
        "known_net_positions": len(known),
        "net_pnl": str(sum(known)) if settlements and len(known) == len(settlements) else None,
        "settlements": settlements,
        "use": "FORM_NEW_FROZEN_HYPOTHESES_THEN_RUN_INDEPENDENT_HISTORICAL_VALIDATION",
    }
