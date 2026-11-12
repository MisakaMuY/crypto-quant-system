from dataclasses import replace

import pytest

from tests.validation_core.test_research_core import setup_case
from validation_strategies.regime import RegimeSnapshot
from validation_strategies.selector import select_research_plan


def plan():
    _, p, _, _ = setup_case()
    return replace(p, strategy_id="P01_DUAL_5M", strategy_version="1.0.0")


def test_selection_is_auditable_but_never_grants_execution():
    p = plan()
    snapshot = RegimeSnapshot(p.known_at_ms, 300000, "TREND", "LONG", ("TREND_GATE",))
    result = select_research_plan(snapshot, (p,))
    assert result.selected_strategy == "P01_DUAL_5M" and result.plan_hash
    assert result.selected_version == "1.0.0" and not result.execution_admitted
    assert (
        select_research_plan(replace(snapshot, state="UNKNOWN", direction=None), (p,)).plan_hash
        is None
    )


def test_future_cutoffs_unregistered_versions_and_wrong_direction_are_excluded():
    p = plan()
    snapshot = RegimeSnapshot(p.known_at_ms, 300000, "TREND", "LONG", ("GATE",))
    for candidate, reason in (
        (replace(p, known_at_ms=p.known_at_ms + 300000), "PLAN_CUTOFF_MISMATCH"),
        (replace(p, strategy_version="unreviewed"), "UNREGISTERED_RESEARCH_VERSION"),
        (
            replace(p, decision="SHORT", entry_limit="98", stop_price="99"),
            "TREND_DIRECTION_MISMATCH",
        ),
    ):
        result = select_research_plan(snapshot, (candidate,))
        assert result.selected_strategy is None and (p.strategy_id, reason) in result.excluded


def test_no_eligible_opportunity_and_duplicate_versions_do_not_select():
    p = plan()
    snapshot = RegimeSnapshot(p.known_at_ms, 300000, "RANGE", None, ("RANGE_GATE",))
    assert select_research_plan(snapshot, (p,)).selected_strategy is None
    assert select_research_plan(snapshot, ()).reason == "NO_ELIGIBLE_PLAN"
    with pytest.raises(ValueError, match="Duplicate"):
        select_research_plan(snapshot, (p, p))


def test_priority_picks_first_registered_when_multiple_are_eligible():
    base = plan()
    snapshot = RegimeSnapshot(900_000, 300000, "TRANSITION", None, ("TRANSITION_RESEARCH_HYPOTHESIS",))
    p17 = replace(
        base,
        strategy_id="STR017_FALSE_BREAK_15M_RESEARCH",
        strategy_version="0.1.0",
        known_at_ms=900_000,
        valid_until_ms=1_200_000,
    )
    p23 = replace(
        base,
        strategy_id="STR023_NR7_BREAKOUT_5M_RESEARCH",
        strategy_version="0.1.0",
        known_at_ms=900_000,
        valid_until_ms=1_200_000,
    )
    result = select_research_plan(snapshot, (p23, p17))
    assert result.selected_strategy == "STR017_FALSE_BREAK_15M_RESEARCH"
    assert ("STR023_NR7_BREAKOUT_5M_RESEARCH", "LOWER_PRIORITY") in result.excluded


def test_any_known_candidate_is_eligible_in_every_known_regime():
    base = plan()
    for state in ("TREND", "RANGE", "TRANSITION"):
        snapshot = RegimeSnapshot(
            900_000, 300000, state, "LONG" if state == "TREND" else None, ("GATE",)
        )
        p36 = replace(
            base,
            strategy_id="STR036_SHORT_HORIZON_5M_RESEARCH",
            strategy_version="0.1.0",
            known_at_ms=900_000,
            valid_until_ms=1_200_000,
            decision="LONG",
        )
        result = select_research_plan(snapshot, (p36,))
        assert result.selected_strategy == "STR036_SHORT_HORIZON_5M_RESEARCH", state

