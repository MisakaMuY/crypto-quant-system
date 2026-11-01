"""Arithmetic decomposition of modeled stop R, never a real-slippage estimate."""

from decimal import Decimal

from validation_core.contracts import digest


def stop_cost_audit(plan, config, result):
    audit = {
        "version": "0.1.0",
        "plan_hash": digest(plan),
        "basis": "MODELED_LEDGER_NOT_OBSERVED_EXECUTION",
        "status": "NOT_A_RESOLVED_STOP",
        "net_r": result.net_r_multiple,
        "cost_complete": result.cost_complete,
        "limitations": [
            "OHLC_CANNOT_SEPARATE_REAL_GAP_FROM_TRADE_MARK_BASIS",
            "WORST_BAR_ADJUSTMENT_IS_A_MODEL_ASSUMPTION_NOT_REAL_SLIPPAGE",
            "ENTRY_SLIPPAGE_IS_INCLUDED_IN_ACTUAL_ENTRY_RISK_DENOMINATOR",
        ],
    }
    if result.status != "CLOSED" or not {"STOP", "STOP_GAP"}.intersection(result.reason_codes):
        return audit
    exits = [x for x in result.ledger if x.kind == "EXIT_PNL"]
    if len(exits) != 1 or not result.risk_amount or result.r_multiple is None:
        return audit
    direction = Decimal(1) if plan.decision == "LONG" else Decimal(-1)
    scale = direction * result.quantity * config.contract_size / result.risk_amount
    exit_price = exits[0].price
    pre_slip = exit_price / (1 - direction * config.slippage_bps / 10_000)
    adjustment = scale * (pre_slip - plan.stop_price)
    gap = adjustment if "STOP_GAP" in result.reason_codes else Decimal(0)
    worst = (
        adjustment
        if "CROSS_PRICE_PATH_UNCERTAIN_WORST_BAR_FILL" in result.reason_codes
        else Decimal(0)
    )
    fees = (
        sum((x.cashflow for x in result.ledger if x.kind in {"ENTRY_FEE", "EXIT_FEE"}), Decimal(0))
        / result.risk_amount
    )
    funding = (
        sum((x.cashflow for x in result.ledger if x.kind == "FUNDING"), Decimal(0))
        / result.risk_amount
    )
    components = {
        "theoretical_stop_r": Decimal(-1),
        "gap_or_trade_mark_basis_r": gap,
        "worst_bar_model_adjustment_r": worst,
        "configured_exit_slippage_r": scale * (exit_price - pre_slip),
        "fees_r": fees,
        "priced_funding_r": funding,
    }
    components["unallocated_residual_r"] = result.r_multiple - sum(components.values())
    audit.update(status="DECOMPOSED", modeled_r=result.r_multiple, components=components)
    return audit
