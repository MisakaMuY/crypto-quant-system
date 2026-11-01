"""Deterministic research allocation, not an authorization to place orders.

The caller must independently validate sizing, exchange protection, circuit breakers,
reconciliation and strategy admission before any execution is permitted.
"""

from dataclasses import dataclass
from decimal import Decimal

MAX_SHARE = Decimal("0.01")


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    symbol: str
    score: Decimal
    stop_risk: Decimal


@dataclass(frozen=True)
class Allocation:
    candidate_id: str
    symbol: str
    allocated_risk: Decimal
    reason: str


def _positive_decimal(value: Decimal, name: str) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be a finite positive Decimal")


def allocate_research_budget(
    equity: Decimal,
    occupied_risk: Decimal | None,
    candidates: list[Candidate],
    *,
    share: Decimal,
) -> tuple[Allocation, ...]:
    """Allocate whole candidate risks by descending score, then symbol and ID.

    ``occupied_risk`` includes existing positions and pending order reservations.
    ``None`` means the total cannot be established: no candidate receives budget.
    Risk amounts must include the caller's estimated entry/exit costs. A stop loss
    is an estimate and does not cap loss from gaps, execution failure or liquidation.
    The share is explicit so a research assumption cannot silently become a setting.
    """
    _positive_decimal(equity, "equity")
    _positive_decimal(share, "share")
    if share > MAX_SHARE:
        raise ValueError("research share exceeds 1%")
    if occupied_risk is not None and (
        not isinstance(occupied_risk, Decimal) or not occupied_risk.is_finite() or occupied_risk < 0
    ):
        raise ValueError("occupied_risk must be a finite nonnegative Decimal or None")
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate.candidate_id or not candidate.symbol or candidate.candidate_id in seen:
            raise ValueError("candidate identifiers must be nonempty and unique")
        seen.add(candidate.candidate_id)
        if not isinstance(candidate.score, Decimal) or not candidate.score.is_finite():
            raise ValueError("score must be a finite Decimal")
        _positive_decimal(candidate.stop_risk, "stop_risk")
    ranked = sorted(candidates, key=lambda item: (-item.score, item.symbol, item.candidate_id))
    if occupied_risk is None:
        return tuple(
            Allocation(c.candidate_id, c.symbol, Decimal(0), "UNKNOWN_RISK") for c in ranked
        )
    remaining = max(Decimal(0), equity * share - occupied_risk)
    reserved_symbols: set[str] = set()
    results = []
    for candidate in ranked:
        if candidate.symbol in reserved_symbols:
            reason = "SYMBOL_CONFLICT"
        elif candidate.stop_risk > remaining:
            reason = "NO_BUDGET"
        else:
            remaining -= candidate.stop_risk
            reserved_symbols.add(candidate.symbol)
            results.append(
                Allocation(
                    candidate.candidate_id, candidate.symbol, candidate.stop_risk, "ALLOCATED"
                )
            )
            continue
        results.append(Allocation(candidate.candidate_id, candidate.symbol, Decimal(0), reason))
    return tuple(results)
