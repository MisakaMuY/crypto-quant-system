"""Closed-position cost accounting. Missing fields yield unknown net, never zero."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Settlement:
    position_id: str
    complete: bool
    gross_pnl: Decimal | None
    trading_fee: Decimal | None
    funding_fee: Decimal | None
    net_pnl: Decimal | None
    reason: str
    average_entry_price: Decimal | None = None
    average_exit_price: Decimal | None = None
    quantity: Decimal | None = None


def closed_position_settlement(
    row: dict, *, instrument: str, quantity: Decimal, opened_after_ms: int, closed_before_ms: int
) -> Settlement:
    identity = row.get("posId") if isinstance(row.get("posId"), str) else ""
    unknown = Settlement(identity, False, None, None, None, None, "SETTLEMENT_UNKNOWN")
    try:
        if (
            not identity
            or row.get("ccy") != "USDT"
            or row.get("instId") != instrument
            or row.get("mgnMode") != "isolated"
            or row.get("posSide") != "net"
            or Decimal(str(row["closeTotalPos"])) != quantity
            or not opened_after_ms <= int(row["cTime"]) <= int(row["uTime"]) <= closed_before_ms
        ):
            return unknown
        numbers = {}
        for name in ("pnl", "fee", "fundingFee", "liqPenalty", "settledPnl", "realizedPnl"):
            # Official contract: settledPnl applies only to cross FUTURES.
            # For an explicitly isolated SWAP, blank is not-applicable, not an
            # unknown funding/fee amount. Other missing components still block.
            if (
                name == "settledPnl"
                and row.get(name) in (None, "")
                and row.get("instType") == "SWAP"
            ):
                numbers[name] = Decimal(0)
                continue
            if row.get(name) in (None, "") or isinstance(row[name], bool):
                return unknown
            numbers[name] = Decimal(str(row[name]))
            if not numbers[name].is_finite():
                return unknown
        net = sum(numbers[k] for k in ("pnl", "fee", "fundingFee", "liqPenalty", "settledPnl"))
        if net != numbers["realizedPnl"]:
            return unknown
        prices = tuple(Decimal(str(row[name])) for name in ("openAvgPx", "closeAvgPx"))
        if any(not price.is_finite() or price <= 0 for price in prices):
            return unknown
        return Settlement(
            identity,
            True,
            numbers["pnl"],
            numbers["fee"],
            numbers["fundingFee"],
            net,
            "CLOSED_POSITION_COMPONENTS_RECONCILED",
            prices[0],
            prices[1],
            quantity,
        )
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return unknown
