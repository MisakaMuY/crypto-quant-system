from dataclasses import replace
from decimal import Decimal

import pytest

from tests.validation_core.test_research_core import setup_case
from validation_core.contracts import Bar, digest
from validation_core.replay import SimulationConfig, replay


def marked_case(side):
    m, p, _, _ = setup_case()
    c = SimulationConfig(
        sizing_mode="RISK_BUDGET",
        risk_fraction="0.01",
        gross_leverage_cap="3",
        exchange_leverage="3",
        taker_fee="0",
        slippage_bps="0",
        funding_complete=True,
    )
    m = replace(m, simulation_config_hash=digest(c))
    p = replace(
        p,
        manifest_hash=digest(m),
        decision=side,
        stop_reference="MARK",
        entry_limit="100.5" if side == "LONG" else "99.5",
        stop_price="99" if side == "LONG" else "101",
    )
    return m, p, c


@pytest.mark.parametrize("side,mark", [("LONG", "60"), ("SHORT", "140")])
def test_mark_gap_past_liquidation_cannot_be_reported_as_profitable_stop(side, mark):
    m, p, c = marked_case(side)
    trade = (
        Bar(300_000, 600_000, "100", "100.2", "99.8", "100"),
        Bar(600_000, 900_000, "100", "100.2", "99.8", "100"),
    )
    marks = (trade[0], Bar(600_000, 900_000, mark, mark, mark, mark))
    result = replay(m, p, c, trade, marks)
    assert result.status == "INCOMPLETE_DATA"
    assert "MARK_LIQUIDATION_PATH_UNCERTAIN" in result.reason_codes
    assert result.net_return is None and result.modeled_return is None


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_intrabar_mark_liquidation_and_stop_order_is_unknown(side):
    m, p, c = marked_case(side)
    trade = (Bar(300_000, 600_000, "100", "100.2", "99.8", "100"),)
    mark = (
        Bar(
            300_000,
            600_000,
            "100",
            "140" if side == "SHORT" else "100.2",
            "60" if side == "LONG" else "99.8",
            "100",
        ),
    )
    result = replay(m, p, c, trade, mark)
    assert result.status == "INCOMPLETE_DATA"
    assert result.net_return is None


def test_short_actual_fill_notional_respects_equity_leverage_cap():
    m, p, c = marked_case("SHORT")
    p = replace(p, entry_limit="99", stop_price="99.1")
    bar = Bar(300_000, 600_000, "99.09", "99.095", "98", "98.5")
    result = replay(m, p, c, (bar,), (bar,))
    assert result.quantity > 0
    assert result.notional <= m.initial_equity * c.gross_leverage_cap
    assert result.notional == result.quantity * c.contract_size * Decimal("99.09")


def test_pending_exit_does_not_skip_liquidation_check_at_next_open():
    m, p, c = marked_case("LONG")
    p = replace(p, failure_close_price="99.9")
    first = Bar(300_000, 600_000, "100", "100.2", "99.8", "99.85")
    trade = (first, Bar(600_000, 900_000, "100", "100.2", "99.8", "100"))
    mark = (first, Bar(600_000, 900_000, "60", "60", "60", "60"))
    result = replay(m, p, c, trade, mark)
    assert result.status == "INCOMPLETE_DATA"
    assert "MARK_LIQUIDATION_PATH_UNCERTAIN" in result.reason_codes
    assert result.net_return is None


def test_liquidation_cost_cannot_be_claimed_complete_when_fee_is_not_modeled():
    m, p, c = marked_case("LONG")
    trade = (
        Bar(300_000, 600_000, "100", "100.1", "99.9", "100"),
        Bar(600_000, 900_000, "60", "60", "60", "60"),
    )
    # A divergent mark feeds an ordinary stop; liquidation fill is still unverified.
    mark = (trade[0], Bar(600_000, 900_000, "98.9", "98.9", "98.9", "98.9"))
    result = replay(m, p, c, trade, mark)
    assert "LIQUIDATION_FEE_NOT_MODELED" in result.reason_codes
    assert result.net_return is None and not result.cost_complete
