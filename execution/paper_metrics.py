"""Display-only paper P&L from confirmed model quotes, never a risk permit."""

from decimal import Decimal

ZERO = Decimal(0)


def paper_metrics(brokers, now_ms: int) -> dict:
    cash = initial = realized = unrealized = reserves = ZERO
    marked = True
    quote_times = []
    for broker in brokers:
        account = broker.account()
        cash += Decimal(account["cash"])
        initial += Decimal(account["initial_equity"])
        realized += sum((Decimal(p["modeled_net_pnl"]) for p in broker.closed()), ZERO)
        p = account["position"]
        if not p:
            continue
        quote = getattr(broker, "last_quote", None)
        if (
            not quote
            or quote["symbol"] != p["symbol"]
            or not 0 <= now_ms - quote["at_ms"] <= 10_000
        ):
            marked = False
            continue
        quote_times.append(quote["at_ms"])
        mark = quote["mark"]
        qty = Decimal(p["quantity"]) * Decimal(p["contract_size"])
        gross = (mark - Decimal(p["entry_price"])) * qty * (1 if p["side"] == "LONG" else -1)
        costs = mark * qty * Decimal(p["fee_rate"])
        costs += (
            Decimal(p["quantity"])
            * Decimal(p["funding_reserve_per_contract"])
            * (Decimal(max(0, now_ms - p["opened_at_ms"])) / p["holding_ms"])
        )
        # Entry fees have already left cash; don't deduct them a second time in equity.
        unrealized += gross - costs
        reserves += Decimal(p["entry_price"]) * qty / p["leverage"]
    equity = cash + unrealized if marked else None
    return {
        "basis": "LOCAL_MODEL_MARK_NET_OF_ESTIMATED_EXIT_AND_FUNDING",
        "observed_at_ms": min(quote_times) if quote_times else now_ms,
        "cash": str(cash),
        "available_capital": str(max(ZERO, cash - reserves)),
        "realized_net_pnl": str(realized),
        "unrealized_net_pnl": str(unrealized) if marked else None,
        "equity": str(equity) if equity is not None else None,
        "total_net_pnl": str(equity - initial) if equity is not None else None,
        "fresh": marked,
        "actual_exchange_pnl": None,
    }
