import json
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal

import pytest

from validation_core.__main__ import demo, run_files
from validation_core.contracts import (
    Bar,
    FrozenPlan,
    RunManifest,
    SourceRef,
    canonical,
    decimal,
    digest,
    freeze_plan,
    guard_new_evaluation,
    history_prefix,
    load_frozen,
)
from validation_core.replay import FundingEvent, SimulationConfig, replay, size_position


def risk_config(**changes):
    values = {
        "sizing_mode": "RISK_BUDGET",
        "risk_fraction": "0.01",
        "gross_leverage_cap": "3",
        "exchange_leverage": "3",
    }
    values.update(changes)
    return SimulationConfig(**values)


def setup_case(**config_changes):
    config = risk_config(taker_fee="0", slippage_bps="0", funding_complete=True, **config_changes)
    sources = tuple(
        SourceRef(k, "fixture://" + k, str(i) * 64)
        for i, k in enumerate(("TRADE_OHLCV", "MARK_OHLC", "FUNDING"))
    )
    manifest = RunManifest(
        "run-1",
        0,
        7,
        "TOY",
        300_000,
        300_000,
        0,
        300_000,
        1_200_000,
        "TRAIN",
        "100",
        "test",
        digest(config),
        sources,
    )
    plan = FrozenPlan(
        "case-1",
        digest(manifest),
        "TOY",
        "1",
        "p1",
        300_000,
        "IMMEDIATE",
        "LONG",
        ("TEST",),
        900_000,
        600_000,
        "100.5",
        "99",
        "TRADE",
        "2",
        None,
        None,
    )
    bars = (
        Bar(300_000, 600_000, "100", "100.5", "99.5", "100"),
        Bar(600_000, 900_000, "100", "103", "100", "102"),
    )
    return manifest, plan, config, bars


def test_positive_target_and_preserved_identity():
    m, p, c, bars = setup_case()
    result = replay(m, p, c, bars)
    assert result.status == "CLOSED"
    assert result.net_return > 0
    assert result.plan_hash == digest(p)
    assert result.ledger[-2].cashflow == result.quantity * 2


def test_same_bar_stop_target_is_not_magically_ordered():
    m, p, c, _ = setup_case()
    result = replay(m, p, c, (Bar(300_000, 600_000, "100", "103", "98", "101"),))
    assert result.net_return < 0
    assert "PATH_UNCERTAIN_STOP_FIRST" in result.reason_codes


def test_gap_stop_uses_open_not_stop_price():
    m, p, c, bars = setup_case()
    future = bars[:1] + (Bar(600_000, 900_000, "95", "96", "94", "95"),)
    result = replay(m, p, c, future)
    assert "STOP_GAP" in result.reason_codes
    assert result.ledger[-2].price == Decimal("95")


def test_conditional_trigger_fills_on_next_open():
    m, p, c, _ = setup_case()
    p = replace(p, mode="CONDITIONAL", trigger="CLOSE_ABOVE", trigger_price="100.2")
    bars = (
        Bar(300_000, 600_000, "100", "100.5", "99.5", "100.4"),
        Bar(600_000, 900_000, "100", "103", "100", "102"),
    )
    result = replay(m, p, c, bars)
    assert result.ledger[0].known_at_ms == 600_000
    assert result.ledger[0].price == 100


def test_trigger_at_deadline_is_not_filled():
    m, p, c, bars = setup_case()
    p = replace(
        p, mode="CONDITIONAL", trigger="CLOSE_ABOVE", trigger_price="101", valid_until_ms=600_000
    )
    future = (Bar(300_000, 600_000, "100", "103", "99.5", "102"),) + bars[1:]
    result = replay(m, p, c, future)
    assert result.status == "EXPIRED"
    assert not result.ledger


def test_invalidation_precedes_same_bar_trigger():
    m, p, c, _ = setup_case()
    p = replace(p, mode="CONDITIONAL", trigger="CLOSE_ABOVE", trigger_price="101")
    result = replay(m, p, c, (Bar(300_000, 600_000, "100", "103", "98", "102"),))
    assert result.status == "CANCELLED"


def test_never_triggered_is_reported_not_deleted():
    m, p, c, bars = setup_case()
    p = replace(
        p, mode="CONDITIONAL", trigger="CLOSE_ABOVE", trigger_price="105", valid_until_ms=600_000
    )
    result = replay(m, p, c, bars)
    assert result.status == "EXPIRED" and result.quantity == 0


@pytest.mark.parametrize("funding_complete", [False, True])
@pytest.mark.parametrize("has_funding_source", [False, True])
def test_no_trade_is_frozen_even_without_future(funding_complete, has_funding_source):
    m, p, c, _ = setup_case()
    c = replace(c, funding_complete=funding_complete)
    sources = (
        m.sources if has_funding_source else tuple(s for s in m.sources if s.kind != "FUNDING")
    )
    m = replace(m, simulation_config_hash=digest(c), sources=sources)
    p = replace(
        p,
        manifest_hash=digest(m),
        decision="NO_TRADE",
        entry_limit=None,
        stop_price=None,
        target_r=None,
    )
    result = replay(m, p, c, ())
    assert result.status == "NO_TRADE" and result.cost_complete is True
    assert result.quantity == 0 and result.ledger == ()
    assert result.ending_equity == result.initial_equity == m.initial_equity
    assert result.modeled_return == result.net_return == 0
    assert result.modeled_pnl == result.net_pnl == 0
    assert result.plan_hash == digest(p)
    assert c.funding_complete is funding_complete
    assert ("FUNDING" in {source.kind for source in m.sources}) is has_funding_source
    encoded = json.loads(canonical(result))
    assert encoded["net_return"] == encoded["net_pnl"] == "0"


def test_short_mirror_accounting():
    m, p, c, _ = setup_case()
    p = replace(p, decision="SHORT", entry_limit="99.5", stop_price="101")
    result = replay(m, p, c, (Bar(300_000, 600_000, "100", "100.5", "97", "98"),))
    assert result.status == "CLOSED" and result.net_return > 0


def test_missing_next_exit_quote_is_censored():
    m, p, c, bars = setup_case()
    p = replace(p, hold_ms=300_000)
    result = replay(m, p, c, bars[:1])
    assert result.status == "CENSORED" and result.net_return is None
    result = replay(m, p, c, bars[:1] + (Bar(600_000, 900_000, "100", "101", "99.5", "100"),))
    assert "TIME_EXIT" in result.reason_codes


def test_gap_or_duplicate_bars_do_not_become_zero_return():
    m, p, c, bars = setup_case()
    result = replay(m, p, c, bars[1:])
    assert result.status == "INCOMPLETE_DATA" and result.net_return is None


def test_entry_limit_is_not_an_assumed_fill():
    m, p, c, _ = setup_case()
    result = replay(m, p, c, (Bar(300_000, 600_000, "103", "104", "102", "103"),))
    assert result.status == "REJECTED" and not result.ledger


def test_mark_trigger_is_independent_of_trade_low():
    m, p, c, bars = setup_case()
    p = replace(p, stop_reference="MARK")
    marks = (Bar(300_000, 600_000, "100", "100.2", "98", "100"),)
    result = replay(m, p, c, bars, marks)
    assert "STOP" in result.reason_codes
    assert "CROSS_PRICE_PATH_UNCERTAIN_WORST_BAR_FILL" in result.reason_codes
    assert result.ledger[-2].price == bars[0].low


def test_mark_data_missing_blocks_model():
    m, p, c, bars = setup_case()
    result = replay(m, replace(p, stop_reference="MARK"), c, bars)
    assert result.status == "INCOMPLETE_DATA" and result.net_return is None


def test_funding_sign_and_boundary_ambiguity():
    m, p, c, bars = setup_case()
    event = FundingEvent(450_000, "0.001", "100")
    result = replay(m, p, c, bars, funding=(event,))
    payment = next(x for x in result.ledger if x.kind == "FUNDING")
    assert payment.cashflow == -Decimal("0.1") * result.quantity
    ambiguous = replay(m, p, c, bars, funding=(replace(event, timestamp_ms=300_000),))
    assert ambiguous.net_return is None and not ambiguous.cost_complete
    assert "FUNDING_ORDER_UNCERTAIN" in ambiguous.reason_codes


def test_positive_funding_is_received_by_short():
    m, p, c, _ = setup_case()
    p = replace(p, decision="SHORT", entry_limit="99.5", stop_price="101")
    bars = (
        Bar(300_000, 600_000, "100", "100.5", "99.5", "100"),
        Bar(600_000, 900_000, "100", "100.5", "97", "98"),
    )
    result = replay(m, p, c, bars, funding=(FundingEvent(450_000, "0.001", "100"),))
    payment = next(x for x in result.ledger if x.kind == "FUNDING")
    assert payment.cashflow == Decimal("0.1") * result.quantity


def test_unknown_funding_coverage_is_not_full_net_profit():
    m, p, c, bars = setup_case()
    c = replace(c, funding_complete=False)
    m = replace(m, simulation_config_hash=digest(c))
    p = replace(p, manifest_hash=digest(m))
    result = replay(m, p, c, bars)
    assert result.modeled_return is not None and result.net_return is None


def test_fees_reduce_results_and_are_visible():
    m, p, c, bars = setup_case()
    c = replace(c, taker_fee="0.001")
    m = replace(m, simulation_config_hash=digest(c))
    p = replace(p, manifest_hash=digest(m))
    result = replay(m, p, c, bars)
    fees = [x.cashflow for x in result.ledger if "FEE" in x.kind]
    assert len(fees) == 2 and all(x < 0 for x in fees)


def test_cost_gate_does_not_open_negative_net_target():
    m, p, c, bars = setup_case()
    c = replace(c, taker_fee="0.01")
    m = replace(m, simulation_config_hash=digest(c))
    p = replace(p, manifest_hash=digest(m), target_r="0.001")
    result = replay(m, p, c, bars)
    assert "COST_OR_TARGET_REJECTED" in result.reason_codes
    assert not result.ledger


def test_late_final_bar_is_not_available_at_cutoff():
    m, _, _, _ = setup_case()
    late = Bar(0, 300_000, "100", "101", "99", "100", available_at_ms=300_001)
    assert history_prefix((late,), m) == ()


def test_100_equity_does_not_mean_1_dollar_notional():
    c = risk_config(taker_fee="0", slippage_bps="0", minimum_notional="100")
    q, reason = size_position(Decimal("100"), Decimal("100000"), Decimal("99500"), c)
    assert reason == "SIZED" and q == Decimal("0.002")
    assert q * 100000 == 200
    assert q * 500 == 1


def test_contract_multiplier_and_reservations_share_units():
    c = risk_config(
        contract_size="0.01",
        taker_fee="0",
        slippage_bps="0",
        minimum_notional="1",
        reserved_notional="200",
    )
    q, reason = size_position(Decimal("100"), Decimal("100000"), Decimal("99500"), c)
    assert reason == "SIZED" and q == Decimal("0.1")
    assert q * c.contract_size * 100000 == 100


def test_minimum_notional_never_rounds_up():
    c = risk_config(minimum_notional="1000")
    q, reason = size_position(Decimal("100"), Decimal("100"), Decimal("99"), c)
    assert q == 0 and reason == "MIN_NOTIONAL_SKIP"
    m, p, _, bars = setup_case()
    m = replace(m, simulation_config_hash=digest(c))
    p = replace(p, manifest_hash=digest(m))
    result = replay(m, p, c, bars)
    assert result.min_notional_skip


def test_consumed_overlap_is_regression_not_new_oos():
    m, _, _, _ = setup_case()
    with pytest.raises(ValueError, match="Consumed"):
        guard_new_evaluation(replace(m, generation=1, split="SEALED_OOS"), (m,))
    guard_new_evaluation(replace(m, generation=1, split="REGRESSION"), (m,))
    guard_new_evaluation(replace(m, symbol="OTHER", split="SEALED_OOS"), (m,))


def test_prefix_copy_cannot_see_future_bars():
    m, _, _, bars = setup_case()
    before = Bar(0, 300_000, "100", "101", "99", "100")
    prefix = history_prefix((before, *bars), m)
    assert prefix == (before,) and type(prefix) is tuple
    with pytest.raises(FrozenInstanceError):
        prefix[0].close = Decimal("200")


def test_frozen_archive_and_tampering(tmp_path):
    m, p, _, _ = setup_case()
    path = tmp_path / "frozen.json"
    freeze_plan(path, m, p)
    assert load_frozen(path) == (m, p)
    with pytest.raises(FileExistsError):
        freeze_plan(path, m, p)
    data = json.loads(path.read_text())
    data["plan"]["stop_price"] = "98"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="hash"):
        load_frozen(path)


@pytest.mark.parametrize("field", ["strength_score", "expected_return", "expected_loss"])
def test_uncalibrated_fields_are_actual_null(field):
    _, p, _, _ = setup_case()
    assert json.loads(canonical(p))[field] is None
    with pytest.raises(ValueError, match="null"):
        replace(p, **{field: "0.7"})


@pytest.mark.parametrize("value", [True, 0.1, "NaN", "Infinity"])
def test_invalid_decimal_types(value):
    with pytest.raises(ValueError):
        decimal(value)


@pytest.mark.parametrize(
    "changes",
    [
        {"risk_fraction": "0.02"},
        {"exchange_leverage": "101"},
        {"margin_mode": "CROSS"},
        {"slippage_bps": "-1"},
    ],
)
def test_risk_redline_inputs(changes):
    with pytest.raises(ValueError):
        risk_config(**changes)


def test_changed_config_cannot_silently_replay_old_plan():
    m, p, c, bars = setup_case()
    with pytest.raises(ValueError, match="settings changed"):
        replay(m, p, replace(c, slippage_bps="10"), bars)


def test_end_to_end_demo_sources_and_typed_artifacts_with_stop_audit(tmp_path):
    root = tmp_path / "demo"
    assert demo(root)["status"] == "CLOSED"
    artifacts = {p.stem for p in (root / "results").iterdir()}
    assert artifacts == {
        "RunManifest",
        "FrozenPlan",
        "ReplayResult",
        "GenerationReport",
        "StopCostAudit",
    }
    result = json.loads((root / "results/ReplayResult.json").read_text())
    assert len(result["slippage_sensitivity"]) == 3
    report = json.loads((root / "results/GenerationReport.json").read_text())
    assert report["blindness_guarantee"] is False
    (root / "trade.json").write_text("[]")
    with pytest.raises(ValueError, match="checksum"):
        run_files(
            root / "frozen.json",
            root / "config.json",
            root / "trade.json",
            root / "new-results",
            funding_path=root / "funding.json",
        )
    assert not (root / "new-results").exists()


def test_strict_input_fields():
    m, _, _, _ = setup_case()
    data = json.loads(canonical(m))
    data["unknown_field"] = True
    with pytest.raises(ValueError, match="Exact fields"):
        RunManifest.from_dict(data)


def test_no_follow_through_exits_at_next_open_not_signal_close():
    m, p, c, bars = setup_case()
    p = replace(p, stagnation_ms=300_000, stagnation_min_r="1")
    result = replay(m, p, c, bars)
    assert "NO_FOLLOW_THROUGH" in result.reason_codes
    exit_event = next(x for x in result.ledger if x.kind == "EXIT_PNL")
    assert exit_event.known_at_ms == 600_000
    assert exit_event.price == bars[1].open


def test_reaching_one_r_once_survives_later_pullback():
    m, p, c, _ = setup_case()
    p = replace(p, stagnation_ms=300_000, stagnation_min_r="1")
    bars = (
        Bar(300_000, 600_000, "100", "101", "99.5", "100"),
        Bar(600_000, 900_000, "100", "100.5", "99.5", "100"),
        Bar(900_000, 1_200_000, "100", "100.5", "99.5", "100"),
    )
    result = replay(m, p, c, bars)
    assert "NO_FOLLOW_THROUGH" not in result.reason_codes
    assert "TIME_EXIT" in result.reason_codes


def test_structure_failure_uses_frozen_threshold_and_next_open():
    m, p, c, _ = setup_case()
    p = replace(p, failure_close_price="99.8")
    bars = (
        Bar(300_000, 600_000, "100", "100.3", "99.5", "99.7"),
        Bar(600_000, 900_000, "100.4", "100.5", "100", "100.2"),
    )
    result = replay(m, p, c, bars)
    assert "STRUCTURE_FAILED" in result.reason_codes
    assert next(x for x in result.ledger if x.kind == "EXIT_PNL").price == Decimal("100.4")


def test_short_structure_failure_is_mirrored():
    m, p, c, _ = setup_case()
    p = replace(
        p, decision="SHORT", entry_limit="99.5", stop_price="101", failure_close_price="100.2"
    )
    bars = (
        Bar(300_000, 600_000, "100", "100.5", "99.7", "100.3"),
        Bar(600_000, 900_000, "100.4", "100.5", "100", "100.2"),
    )
    result = replay(m, p, c, bars)
    assert "STRUCTURE_FAILED" in result.reason_codes


def test_target_precedes_close_based_invalidation():
    m, p, c, _ = setup_case()
    p = replace(p, failure_close_price="99.8")
    result = replay(m, p, c, (Bar(300_000, 600_000, "100", "103", "99.5", "99.7"),))
    assert "TARGET" in result.reason_codes
    assert "STRUCTURE_FAILED" not in result.reason_codes


@pytest.mark.parametrize(
    "changes",
    [
        {"stagnation_ms": 300_000},
        {"stagnation_ms": 0, "stagnation_min_r": "1"},
        {"stagnation_ms": 900_000, "stagnation_min_r": "1"},
    ],
)
def test_stagnation_pair_and_duration_validation(changes):
    _, p, _, _ = setup_case()
    with pytest.raises(ValueError):
        replace(p, **changes)


def test_p01_one_hour_no_progress_is_twelve_completed_five_minute_bars():
    m, p, c, _ = setup_case()
    m = replace(m, evaluation_end_ms=18_000_000)
    p = replace(
        p,
        manifest_hash=digest(m),
        hold_ms=14_400_000,
        stagnation_ms=3_600_000,
        stagnation_min_r="1",
    )
    bars = tuple(
        Bar(i * 300_000, (i + 1) * 300_000, "100", "100.5", "99.5", "100") for i in range(1, 14)
    )
    result = replay(m, p, c, bars)
    assert "NO_FOLLOW_THROUGH" in result.reason_codes
    assert next(x for x in result.ledger if x.kind == "EXIT_PNL").known_at_ms == 3_900_000


@pytest.mark.parametrize("version", ["0.1.0", "0.2.0"])
def test_old_contract_version_is_not_silently_reinterpreted(version):
    _, p, _, _ = setup_case()
    with pytest.raises(ValueError, match="schema"):
        replace(p, schema_version=version)


def fixed_case(**changes):
    m, p, _, bars = setup_case()
    values = {"taker_fee": "0", "slippage_bps": "0", "funding_complete": True}
    values.update(changes)
    c = SimulationConfig(**values)
    m = replace(m, simulation_config_hash=digest(c))
    return m, replace(p, manifest_hash=digest(m)), c, bars


def test_default_research_is_unleveraged_capital_not_risk_budget():
    m, p, c, _ = fixed_case()
    p = replace(p, stop_price="90")
    result = replay(m, p, c, (Bar(300_000, 600_000, "100", "101", "89", "95"),))
    assert result.sizing_mode == "FIXED_CAPITAL"
    assert result.quantity == 1
    assert result.net_pnl == -10  # deliberate 10% research loss, not a 1% risk budget
    assert result.net_return == Decimal("-0.1")
    assert json.loads(canonical(c))["risk_fraction"] is None


def test_capital_includes_entry_fee_and_short_does_not_size_at_lower_limit():
    m, p, c, bars = fixed_case(taker_fee="0.001")
    result = replay(m, p, c, bars)
    entry = result.ledger[0]
    assert result.quantity * entry.price + abs(entry.cashflow) <= m.initial_equity
    m, p, c, _ = fixed_case()
    p = replace(p, decision="SHORT", entry_limit="99.5", stop_price="101")
    result = replay(m, p, c, (Bar(300_000, 600_000, "100", "100.5", "97", "98"),))
    assert result.quantity == 1


def test_capital_reservation_has_separate_units():
    m, p, c, bars = fixed_case(reserved_capital="20")
    result = replay(m, p, c, bars)
    assert result.quantity == Decimal("0.8")


@pytest.mark.parametrize(
    "changes",
    [
        {"gross_leverage_cap": "3"},
        {"exchange_leverage": "3"},
        {"risk_fraction": "0.01"},
        {"reserved_notional": "20"},
    ],
)
def test_fixed_capital_rejects_mixed_risk_or_leverage_settings(changes):
    with pytest.raises(ValueError):
        SimulationConfig(**changes)


def test_global_holding_cap_overrides_plan_without_a_hardcoded_value():
    m, p, c, bars = fixed_case(maximum_holding_ms=300_000)
    result = replay(m, p, c, bars)
    assert result.holding_cap_ms == 300_000
    assert "HOLDING_CAP" in result.reason_codes
    assert next(x for x in result.ledger if x.kind == "EXIT_PNL").known_at_ms == 600_000
    m, p, c, bars = fixed_case()
    result = replay(m, p, c, bars)
    assert result.holding_cap_ms == p.hold_ms
    assert "TARGET" in result.reason_codes


def test_global_holding_cap_must_be_positive_and_bar_aligned():
    with pytest.raises(ValueError):
        SimulationConfig(maximum_holding_ms=0)
    m, p, c, bars = fixed_case(maximum_holding_ms=100_001)
    with pytest.raises(ValueError, match="align"):
        replay(m, p, c, bars)
