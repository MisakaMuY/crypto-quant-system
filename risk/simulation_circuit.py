"""Explicit simulation-only loss-limit policy; observations are never rewritten."""

from dataclasses import dataclass
from decimal import Decimal

from risk.circuit import CircuitState


@dataclass(frozen=True)
class SimulationCircuitPolicy:
    venue: str
    ignore_loss_limits: bool = False

    def __post_init__(self):
        if self.venue not in {"OKX_DEMO", "LOCAL_PAPER"}:
            raise ValueError("Circuit test mode is simulation-only")
        if type(self.ignore_loss_limits) is not bool:
            raise ValueError("Explicit simulation circuit boolean required")

    def blocks(self, state: CircuitState) -> bool:
        if state.daily_loss_fraction is None:
            return True
        return not self.ignore_loss_limits and (
            state.latched
            or state.daily_loss_fraction >= Decimal(".03")
            or state.consecutive_losses >= 5
        )


def from_snapshot(snapshot: dict | None, venue: str) -> SimulationCircuitPolicy:
    return SimulationCircuitPolicy(venue, (snapshot or {}).get("ignore_simulation_circuit", False))
