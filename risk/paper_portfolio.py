"""Shared local-model capital and stop-risk accounting; no exchange access."""

from dataclasses import dataclass
from decimal import Decimal

from risk.okx_snapshot import number

ZERO = Decimal(0)


@dataclass(frozen=True)
class Allocation:
    investment: Decimal
    occupied_capital: Decimal
    occupied_stop_risk: Decimal
    entry_risk_cap: Decimal


def occupied_budgets(positions: list[dict]) -> tuple[Decimal, Decimal]:
    capital, risk = ZERO, ZERO
    for position in positions:
        qty = number(position["quantity"], positive=True)
        entry = number(position["entry_price"], positive=True)
        stop = number(position["stop"], positive=True)
        contract = number(position["contract_size"], positive=True)
        fee = number(position["fee_rate"])
        funding = number(position["funding_reserve_per_contract"])
        leverage = position["leverage"]
        if type(leverage) is not int or not 1 <= leverage <= 100:
            raise ValueError("Unknown portfolio leverage")
        direction = Decimal(1) if position["side"] == "LONG" else Decimal(-1)
        if position["side"] not in {"LONG", "SHORT"}:
            raise ValueError("Unknown portfolio direction")
        exit_price = stop * (1 - direction * Decimal(".0002"))
        capital += qty * (entry * contract / leverage + entry * contract * fee + funding)
        risk += qty * (contract * (abs(entry - exit_price) + (entry + exit_price) * fee) + funding)
    return capital, risk


def allocate(
    *,
    total: Decimal,
    equity: Decimal,
    cash: Decimal,
    positions: list[dict],
    max_positions: int,
    symbol: str,
) -> Allocation:
    number(total, positive=True)
    number(equity, positive=True)
    number(cash, signed=True)
    if type(max_positions) is not int or not 1 <= max_positions <= 5:
        raise ValueError("Portfolio position limit must be 1..5")
    capital, risk = occupied_budgets(positions)
    if len(positions) >= max_positions or any(p["symbol"] == symbol for p in positions):
        return Allocation(ZERO, capital, risk, ZERO)
    # Equal caps reserve room for later independent signals. No unvalidated
    # confidence score or profitability ranking can increase an allocation.
    investment = max(ZERO, min(total / max_positions, total - capital, cash - capital))
    entry_risk = max(
        ZERO, min(equity * Decimal(".01") / max_positions, equity * Decimal(".01") - risk)
    )
    return Allocation(investment, capital, risk, entry_risk)
