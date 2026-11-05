"""Fail-closed pretrade calculations; no exchange calls or order authorization API."""

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from risk.simulation_circuit import SimulationCircuitPolicy

ZERO = Decimal(0)


@dataclass(frozen=True)
class PretradeRequest:
    equity: Decimal
    available_margin: Decimal
    entry_limit: Decimal
    stop_price: Decimal
    contract_size: Decimal
    quantity_step: Decimal
    minimum_quantity: Decimal
    minimum_notional: Decimal
    side: str
    leverage: int = 3
    margin_mode: str = "ISOLATED"
    daily_loss_fraction: Decimal | None = None
    consecutive_losses: int | None = None
    circuit_latched: bool | None = None
    occupied_stop_risk: Decimal | None = None
    remaining_nominal_budget: Decimal | None = None
    liquidation_bound: Decimal | None = None
    liquidation_leverage: int | None = None
    taker_fee: Decimal | None = None
    estimated_funding_loss_per_contract: Decimal | None = None
    exit_slippage_bps: Decimal = Decimal(2)
    maximum_holding_ms: int | None = None
    strategy_admitted: bool = False
    demo_verified: bool = False
    atomic_stop_supported: bool = False
    stop_reduce_only: bool = True
    stop_reference: str = "MARK"
    trade_permission: bool | None = None
    withdrawal_permission: bool | None = None
    research_demo_authorized: bool = False
    execution_venue: str = "OKX_DEMO"
    model_stop_supported: bool = False
    cost_basis: str = "EXCHANGE_OBSERVATION"
    entry_risk_cap: Decimal | None = None


@dataclass(frozen=True)
class PretradeDecision:
    allowed: bool
    reason: str
    quantity: Decimal = ZERO
    estimated_loss: Decimal = ZERO
    notional: Decimal = ZERO
    margin: Decimal = ZERO


def _number(value: Decimal, name: str, *, zero_allowed: bool = False) -> None:
    if (
        not isinstance(value, Decimal)
        or not value.is_finite()
        or value < 0
        or (value == 0 and not zero_allowed)
    ):
        raise ValueError(f"Invalid decimal {name}")


def assess_pretrade(
    request: PretradeRequest, *, simulation_policy: SimulationCircuitPolicy | None = None
) -> PretradeDecision:
    """All monetary inputs are supplied by verified snapshots, not UI guesses.

    available_margin and remaining_nominal_budget are separately constrained by
    the user's investment amount. A successful calculation still requires atomic
    reservation, fresh reconciliation and protected order verification by execution.
    Stops/slippage/funding estimates are not guarantees against gap losses.
    """
    r = request
    if simulation_policy is not None and (
        not isinstance(simulation_policy, SimulationCircuitPolicy)
        or simulation_policy.venue != r.execution_venue
    ):
        raise ValueError("Simulation circuit policy venue mismatch")
    if type(r.leverage) is not int or not 1 <= r.leverage <= 100:
        raise ValueError("Leverage must be 1..100")
    if r.margin_mode != "ISOLATED" or r.side not in {"LONG", "SHORT"}:
        raise ValueError("Isolated margin and explicit LONG/SHORT are required")
    for name in (
        "equity",
        "entry_limit",
        "stop_price",
        "contract_size",
        "quantity_step",
        "minimum_quantity",
        "minimum_notional",
    ):
        _number(getattr(r, name), name)
    for name in ("available_margin", "exit_slippage_bps"):
        _number(getattr(r, name), name, zero_allowed=True)
    if r.exit_slippage_bps >= 10_000:
        raise ValueError("Exit slippage must be below 100%")
    if r.daily_loss_fraction is not None:
        _number(r.daily_loss_fraction, "daily_loss_fraction", zero_allowed=True)
    if r.consecutive_losses is not None and (
        type(r.consecutive_losses) is not int or r.consecutive_losses < 0
    ):
        raise ValueError("Invalid consecutive loss count")
    if r.strategy_admitted is not True and r.research_demo_authorized is not True:
        return PretradeDecision(False, "NO_ADMITTED_STRATEGY")
    if r.demo_verified is not True:
        return PretradeDecision(False, "DEMO_NOT_VERIFIED")
    if r.execution_venue not in {"OKX_DEMO", "LOCAL_PAPER"}:
        raise ValueError("Unknown execution venue")
    if r.execution_venue == "OKX_DEMO":
        if r.withdrawal_permission is not False or r.trade_permission is not True:
            return PretradeDecision(False, "API_PERMISSIONS_UNSAFE_OR_UNKNOWN")
        if r.cost_basis != "EXCHANGE_OBSERVATION":
            return PretradeDecision(False, "EXCHANGE_COST_SNAPSHOT_REQUIRED")
    elif (
        r.research_demo_authorized is not True
        or r.model_stop_supported is not True
        or r.cost_basis != "MODEL_ASSUMPTION"
    ):
        return PretradeDecision(False, "LOCAL_PAPER_MODEL_NOT_AUTHORIZED")
    if r.daily_loss_fraction is None or r.consecutive_losses is None or r.circuit_latched is None:
        return PretradeDecision(False, "UNKNOWN_CIRCUIT_STATE")
    if type(r.circuit_latched) is not bool:
        raise ValueError("Invalid circuit latch state")
    if not (simulation_policy and simulation_policy.ignore_loss_limits) and (
        r.circuit_latched or r.daily_loss_fraction >= Decimal("0.03") or r.consecutive_losses >= 5
    ):
        return PretradeDecision(False, "CIRCUIT_BREAKER")
    if (
        (r.atomic_stop_supported is not True and r.execution_venue == "OKX_DEMO")
        or r.stop_reduce_only is not True
        or r.stop_reference != "MARK"
    ):
        return PretradeDecision(False, "EXCHANGE_STOP_NOT_VERIFIED")
    if type(r.maximum_holding_ms) is not int or r.maximum_holding_ms <= 0:
        return PretradeDecision(False, "HOLDING_CAP_REQUIRED")
    for name in (
        "occupied_stop_risk",
        "remaining_nominal_budget",
        "liquidation_bound",
        "taker_fee",
        "estimated_funding_loss_per_contract",
    ):
        if getattr(r, name) is None:
            return PretradeDecision(False, "UNKNOWN_" + name.upper())
        _number(getattr(r, name), name, zero_allowed=name not in {"liquidation_bound"})
    direction = Decimal(1) if r.side == "LONG" else Decimal(-1)
    if type(r.liquidation_leverage) is not int or r.liquidation_leverage != r.leverage:
        return PretradeDecision(False, "LIQUIDATION_LEVERAGE_MISMATCH")
    if direction * (r.entry_limit - r.stop_price) <= 0:
        return PretradeDecision(False, "STOP_WRONG_SIDE")
    if (
        direction * (r.entry_limit - r.liquidation_bound) <= 0
        or direction * (r.stop_price - r.liquidation_bound) <= 0
    ):
        return PretradeDecision(False, "STOP_BEYOND_LIQUIDATION")
    remaining = max(ZERO, r.equity * Decimal("0.01") - r.occupied_stop_risk)
    if r.entry_risk_cap is not None:
        _number(r.entry_risk_cap, "entry_risk_cap", zero_allowed=True)
        remaining = min(remaining, r.entry_risk_cap)
    if remaining == 0:
        return PretradeDecision(False, "NO_SHARED_RISK_BUDGET")
    exit_price = r.stop_price * (1 - direction * r.exit_slippage_bps / 10_000)
    loss_per_contract = (
        r.contract_size
        * (abs(r.entry_limit - exit_price) + (r.entry_limit + exit_price) * r.taker_fee)
        + r.estimated_funding_loss_per_contract
    )
    notional_per_contract = r.entry_limit * r.contract_size
    raw_quantity = min(
        remaining / loss_per_contract,
        r.available_margin
        / (
            notional_per_contract / r.leverage
            + notional_per_contract * r.taker_fee
            + r.estimated_funding_loss_per_contract
        ),
        r.remaining_nominal_budget / notional_per_contract,
    )
    quantity = (raw_quantity / r.quantity_step).to_integral_value(
        rounding=ROUND_FLOOR
    ) * r.quantity_step
    notional = quantity * notional_per_contract
    loss = quantity * loss_per_contract
    margin = notional / r.leverage
    if quantity < r.minimum_quantity or notional < r.minimum_notional:
        return PretradeDecision(False, "BELOW_EXCHANGE_MINIMUM")
    if loss > remaining or margin > r.available_margin or notional > r.remaining_nominal_budget:
        return PretradeDecision(False, "PRECISION_BUDGET_CHECK_FAILED")
    return PretradeDecision(True, "ESTIMATED_RISK_WITHIN_BUDGET", quantity, loss, notional, margin)
