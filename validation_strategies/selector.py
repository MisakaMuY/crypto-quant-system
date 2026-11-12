"""Auditable research selection over already-frozen plans; never trading admission."""

from dataclasses import dataclass

from validation_core.contracts import FrozenPlan, digest
from validation_strategies.regime import RegimeSnapshot

REGISTERED = {
    "P01_DUAL_5M": ("1.0.0", "TREND", 300_000),
    "STR011_RANGE_5M_RESEARCH": ("0.1.0", "RANGE", 300_000),
    "STR017_FALSE_BREAK_15M_RESEARCH": ("0.1.0", "TRANSITION", 900_000),
}


@dataclass(frozen=True)
class ResearchSelection:
    known_at_ms: int
    regime: str
    selected_strategy: str | None
    selected_version: str | None
    plan_hash: str | None
    candidates: tuple[str, ...]
    excluded: tuple[tuple[str, str], ...]
    reason: str
    regime_snapshot: RegimeSnapshot
    execution_admitted: bool = False
    selector_version: str = "research-selector-0.1"


def select_research_plan(
    snapshot: RegimeSnapshot, plans: tuple[FrozenPlan, ...]
) -> ResearchSelection:
    seen = set()
    accepted, excluded = [], []
    for plan in plans:
        identity = (plan.strategy_id, plan.strategy_version)
        if identity in seen:
            raise ValueError("Duplicate strategy version in one decision snapshot")
        seen.add(identity)
        registered = REGISTERED.get(plan.strategy_id)
        if plan.known_at_ms != snapshot.known_at_ms:
            reason = "PLAN_CUTOFF_MISMATCH"
        elif registered is None or registered[0] != plan.strategy_version:
            reason = "UNREGISTERED_RESEARCH_VERSION"
        elif snapshot.state == "UNKNOWN":
            reason = "REGIME_UNKNOWN"
        elif registered[1] != snapshot.state:
            reason = "REGIME_NOT_ELIGIBLE"
        elif snapshot.interval_ms != 300_000 or snapshot.known_at_ms % registered[2]:
            reason = "STRATEGY_DECISION_BAR_NOT_CLOSED"
        elif plan.decision == "NO_TRADE":
            reason = "PLUGIN_NO_TRADE:" + ",".join(plan.reason_codes)
        elif snapshot.state == "TREND" and plan.decision != snapshot.direction:
            reason = "TREND_DIRECTION_MISMATCH"
        else:
            accepted.append(plan)
            continue
        excluded.append((plan.strategy_id, reason))
    for strategy, (version, _, _) in REGISTERED.items():
        if (strategy, version) not in seen:
            excluded.append((strategy, "PLAN_NOT_SUPPLIED"))
    winner = accepted[0] if len(accepted) == 1 else None
    return ResearchSelection(
        snapshot.known_at_ms,
        snapshot.state,
        winner.strategy_id if winner else None,
        winner.strategy_version if winner else None,
        digest(winner) if winner else None,
        tuple(sorted(p.strategy_id for p in accepted)),
        tuple(sorted(excluded)),
        "RESEARCH_CANDIDATE"
        if winner
        else "AMBIGUOUS_CANDIDATES"
        if accepted
        else "NO_ELIGIBLE_PLAN",
        snapshot,
    )
