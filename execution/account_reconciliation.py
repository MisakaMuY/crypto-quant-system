"""Flat-account risk accounting, separate from strategy-position attribution.

Only complete USDT SWAP days with verified transfers and no overnight exposure are
accepted. Wallet and position cash movements must reconcile to closed-position
P&L including fees, funding and liquidation penalties. No baseline is reset.
"""

from dataclasses import dataclass
from decimal import Decimal, localcontext

from execution.resume_diagnostics import UnclassifiedCashflow
from risk.circuit import DAY

# OKX equity is returned with fewer decimal places than its component ledger.
# Absolute USDT reconciliation tolerance; never a percentage loss allowance.
TOLERANCE = Decimal("0.00000001")


def amount(row: dict, key: str) -> Decimal:
    value = row.get(key)
    if value in (None, "") or isinstance(value, bool):
        raise ValueError("Account reconciliation incomplete")
    try:
        result = Decimal(str(value))
    except ArithmeticError:
        raise ValueError("Account reconciliation incomplete") from None
    if not result.is_finite():
        raise ValueError("Account reconciliation incomplete")
    return result


def account_settlement(row: dict, now: int) -> tuple[str, int, Decimal]:
    """Read manual cross/isolated history for circuit risk, never adopt a trade."""
    try:
        if (
            row.get("instType") != "SWAP"
            or row.get("ccy") != "USDT"
            or row.get("mgnMode") not in {"isolated", "cross"}
            or row.get("posSide") not in {"net", "long", "short"}
            or row.get("type") not in {"2", "3", "6"}
            or not isinstance(row.get("posId"), str)
            or not row["posId"]
            or not 0 <= int(row["cTime"]) <= int(row["uTime"]) <= now
            or amount(row, "closeTotalPos") <= 0
        ):
            raise ValueError("Prior account settlement unknown")
        with localcontext() as ctx:
            ctx.prec = 50
            net = sum(
                (amount(row, k) for k in ("pnl", "fee", "fundingFee", "liqPenalty")),
                Decimal(0),
            )
            # settledPnl is only applicable to cross FUTURES, never to SWAP.
            settled = row.get("settledPnl")
            if settled not in (None, "") and amount(row, "settledPnl") != 0:
                raise ValueError("Prior account settlement unknown")
            if abs(net - amount(row, "realizedPnl")) > TOLERANCE:
                raise ValueError("Prior account settlement unknown")
        return row["posId"] + ":" + str(row["uTime"]), int(row["uTime"]), net
    except (KeyError, TypeError, ArithmeticError, ValueError):
        raise ValueError("Prior account settlement unknown") from None


@dataclass(frozen=True)
class AccountReconciliation:
    equity: Decimal
    day_equity: Decimal
    day_net: Decimal
    completed: tuple[tuple[str, int, Decimal], ...]


def reconcile_flat_account(balances, bills, history, now, *, epoch_start=0):
    begin = max(now // DAY * DAY, epoch_start)
    if len(balances) != 1:
        raise ValueError("Account balance incomplete")
    details = [r for r in balances[0].get("details", []) if r.get("ccy") == "USDT"]
    if len(details) != 1:
        raise ValueError("Account balance incomplete")
    detail = details[0]
    equity = amount(detail, "eq")
    if equity <= 0 or amount(detail, "upl") != 0:
        raise ValueError("Account balance incomplete")
    cash = amount(detail, "cashBal")
    if abs(cash - equity) > TOLERANCE:
        raise ValueError("Account balance incomplete")
    unknown = [r for r in bills if r.get("type") not in {"1", "2", "5", "8", "10"}]
    if unknown:
        raise UnclassifiedCashflow(unknown)
    completed = tuple(account_settlement(r, now) for r in history)
    identities = [r[0] for r in completed]
    if len(set(identities)) != len(identities):
        raise ValueError("Account reconciliation incomplete")
    today = [r for r in history if int(r["uTime"]) >= begin]
    if any(int(r["cTime"]) < begin for r in today):
        raise ValueError("Overnight account baseline unknown")
    with localcontext() as ctx:
        ctx.prec = 50
        ids = set()
        wallet, position, external = Decimal(0), Decimal(0), Decimal(0)
        for row in bills:
            identifier = row.get("billId")
            if (
                not identifier
                or identifier in ids
                or row.get("ccy") != "USDT"
                or (row.get("type") != "1" and row.get("instType") != "SWAP")
                or not begin <= int(row["ts"]) <= now
                or row.get("type") == "8"
                and row.get("subType") not in {"173", "174"}
                or row.get("type") == "10"
                and row.get("subType") != "108"
            ):
                raise ValueError("Account reconciliation incomplete")
            ids.add(identifier)
            wallet += amount(row, "balChg")
            if row.get("type") == "1":
                change = amount(row, "balChg")
                if (
                    row.get("instType") not in (None, "")
                    or row.get("subType") not in {"11", "12"}
                    or (row["subType"] == "11" and change <= 0)
                    or (row["subType"] == "12" and change >= 0)
                    or any(
                        row.get(k) not in (None, "") and amount(row, k) != 0
                        for k in ("posBalChg", "pnl", "fee")
                    )
                ):
                    raise ValueError("External transfer fields inconsistent")
                external += change
            else:
                position += amount(row, "posBalChg")
        day_net = sum((item[2] for item in completed if item[1] >= begin), Decimal(0))
        if abs(position) > TOLERANCE or abs(wallet + position - external - day_net) > TOLERANCE:
            raise ValueError("Account cashflow settlement mismatch")
        if bills:
            newest = max(bills, key=lambda r: (int(r["ts"]), int(r["billId"])))
            oldest = min(bills, key=lambda r: (int(r["ts"]), int(r["billId"])))
            start = amount(oldest, "bal") - amount(oldest, "balChg")
            if (
                abs(amount(newest, "bal") - cash) > TOLERANCE
                or abs(start + wallet - cash) > TOLERANCE
            ):
                raise ValueError("Account cashflow settlement mismatch")
        else:
            start = cash
        adjusted_start = start + external
        if start < 0 or adjusted_start <= 0:
            raise ValueError("Account reconciliation incomplete")
    return AccountReconciliation(equity, adjusted_start, day_net, completed)
