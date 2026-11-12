from dataclasses import replace
from decimal import Decimal

import pytest

from tests.validation_core.test_liquidation_boundary import marked_case
from tests.validation_core.test_research_core import setup_case
from validation_core.contracts import Bar, digest
from validation_core.replay import replay
from validation_core.stop_audit import stop_cost_audit


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("kind", ["TRADE_STOP", "MARK_WORST", "GAP"])
def test_stop_components_reconcile_to_modeled_r(side, kind):
    manifest, plan, config = marked_case(side)
    config = replace(config, taker_fee="0.0005", slippage_bps="2", funding_complete=False)
    manifest = replace(manifest, simulation_config_hash=digest(config))
    plan = replace(
        plan,
        manifest_hash=digest(manifest),
        stop_reference="TRADE" if kind == "TRADE_STOP" else "MARK",
    )
    first = Bar(300_000, 600_000, "100", "100.2", "99.8", "100")
    if kind == "GAP":
        price = "98" if side == "LONG" else "102"
        second = Bar(600_000, 900_000, price, price, price, price)
        mark = second
    else:
        second = Bar(600_000, 900_000, "100", "101.6", "98.4", "100")
        mark = Bar(600_000, 900_000, "100", "101.2", "98.8", "100")
    result = replay(manifest, plan, config, (first, second), (first, mark))
    audit = stop_cost_audit(plan, config, result)
    assert audit["status"] == "DECOMPOSED" and audit["net_r"] is None
    components = audit["components"]
    assert abs(sum(components.values()) - result.r_multiple) < Decimal("1e-24")
    assert abs(components["unallocated_residual_r"]) < Decimal("1e-24")
    assert components["fees_r"] < 0 and components["configured_exit_slippage_r"] < 0
    assert (components["worst_bar_model_adjustment_r"] < 0) == (kind == "MARK_WORST")
    assert (components["gap_or_trade_mark_basis_r"] < 0) == (kind == "GAP")


def test_non_stop_is_not_relabelled_as_stop_cost():
    manifest, plan, config, bars = setup_case()
    result = replay(manifest, plan, config, bars)
    audit = stop_cost_audit(plan, config, result)
    assert audit["status"] == "NOT_A_RESOLVED_STOP" and "components" not in audit


def test_unresolved_liquidation_path_has_no_fabricated_decomposition():
    manifest, plan, config = marked_case("LONG")
    trade = Bar(300_000, 600_000, "100", "100.2", "99.8", "100")
    mark = Bar(300_000, 600_000, "100", "100", "60", "100")
    result = replay(manifest, plan, config, (trade,), (mark,))
    assert result.status == "INCOMPLETE_DATA"
    assert stop_cost_audit(plan, config, result)["status"] == "NOT_A_RESOLVED_STOP"
