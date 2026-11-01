from dataclasses import replace
from decimal import Decimal as D

import pytest

from risk.pretrade import PretradeRequest, assess_pretrade


def request():
    return PretradeRequest(
        equity=D("1000"),
        available_margin=D("1000"),
        entry_limit=D("100"),
        stop_price=D("99"),
        contract_size=D("1"),
        quantity_step=D(".001"),
        minimum_quantity=D(".001"),
        minimum_notional=D("5"),
        side="LONG",
        occupied_stop_risk=D("3"),
        remaining_nominal_budget=D("3000"),
        liquidation_bound=D("70"),
        liquidation_leverage=3,
        taker_fee=D(".0005"),
        estimated_funding_loss_per_contract=D(".01"),
        maximum_holding_ms=3600000,
        strategy_admitted=True,
        demo_verified=True,
        atomic_stop_supported=True,
        trade_permission=True,
        withdrawal_permission=False,
        daily_loss_fraction=D("0"),
        consecutive_losses=0,
        circuit_latched=False,
    )


def test_quantity_is_derived_from_shared_stop_risk_including_costs():
    r = request()
    out = assess_pretrade(r)
    assert out.allowed and D(0) < out.estimated_loss <= D("7")
    assert out.quantity < D("7") and out.quantity % r.quantity_step == 0
    wider = assess_pretrade(replace(r, stop_price=D("98")))
    assert wider.allowed and wider.quantity < out.quantity


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"strategy_admitted": False}, "NO_ADMITTED_STRATEGY"),
        ({"strategy_admitted": "true"}, "NO_ADMITTED_STRATEGY"),
        ({"demo_verified": False}, "DEMO_NOT_VERIFIED"),
        ({"withdrawal_permission": True}, "API_PERMISSIONS_UNSAFE_OR_UNKNOWN"),
        ({"withdrawal_permission": None}, "API_PERMISSIONS_UNSAFE_OR_UNKNOWN"),
        ({"trade_permission": False}, "API_PERMISSIONS_UNSAFE_OR_UNKNOWN"),
        ({"daily_loss_fraction": D(".03")}, "CIRCUIT_BREAKER"),
        ({"consecutive_losses": 5}, "CIRCUIT_BREAKER"),
        ({"consecutive_losses": None}, "UNKNOWN_CIRCUIT_STATE"),
        ({"circuit_latched": True}, "CIRCUIT_BREAKER"),
        ({"circuit_latched": None}, "UNKNOWN_CIRCUIT_STATE"),
        ({"atomic_stop_supported": False}, "EXCHANGE_STOP_NOT_VERIFIED"),
        ({"stop_reduce_only": False}, "EXCHANGE_STOP_NOT_VERIFIED"),
        ({"stop_reference": "TRADE"}, "EXCHANGE_STOP_NOT_VERIFIED"),
        ({"maximum_holding_ms": None}, "HOLDING_CAP_REQUIRED"),
        ({"occupied_stop_risk": None}, "UNKNOWN_OCCUPIED_STOP_RISK"),
        (
            {"estimated_funding_loss_per_contract": None},
            "UNKNOWN_ESTIMATED_FUNDING_LOSS_PER_CONTRACT",
        ),
        ({"occupied_stop_risk": D("10")}, "NO_SHARED_RISK_BUDGET"),
        ({"liquidation_bound": D("99.5")}, "STOP_BEYOND_LIQUIDATION"),
        ({"liquidation_leverage": 100}, "LIQUIDATION_LEVERAGE_MISMATCH"),
    ],
)
def test_missing_or_unsafe_red_line_inputs_do_not_allocate(changes, reason):
    out = assess_pretrade(replace(request(), **changes))
    assert not out.allowed and out.reason == reason and out.quantity == 0


def test_margin_and_nominal_limits_respect_the_separate_investment_budget():
    out = assess_pretrade(replace(request(), available_margin=D("10")))
    assert out.allowed and out.margin <= 10 and out.notional <= 30
    out = assess_pretrade(replace(request(), remaining_nominal_budget=D("20")))
    assert out.allowed and out.notional <= 20


@pytest.mark.parametrize(
    "changes",
    [
        {"leverage": 101},
        {"leverage": True},
        {"margin_mode": "CROSS"},
        {"equity": D("NaN")},
        {"taker_fee": D("-.01")},
    ],
)
def test_invalid_configuration_raises_before_execution(changes):
    with pytest.raises(ValueError):
        assess_pretrade(replace(request(), **changes))


def test_short_stops_and_exchange_minima_are_checked_symmetrically():
    r = replace(request(), side="SHORT", stop_price=D("101"), liquidation_bound=D("130"))
    assert assess_pretrade(r).allowed
    assert not assess_pretrade(replace(r, liquidation_bound=D("100.5"))).allowed
    assert (
        assess_pretrade(replace(request(), available_margin=D(".1"))).reason
        == "BELOW_EXCHANGE_MINIMUM"
    )
