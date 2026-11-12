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
