from decimal import Decimal as D

import pytest

from risk.research_budget import Candidate, allocate_research_budget


def test_shared_budget_is_order_independent_and_accounts_for_existing_reservations():
    candidates = [
        Candidate("b", "ETH", D("1"), D("0.3")),
        Candidate("a", "BTC", D("2"), D("0.4")),
        Candidate("c", "SOL", D("0"), D("0.4")),
    ]
    result = allocate_research_budget(D("100"), D("0.3"), candidates, share=D("0.01"))
    assert result == allocate_research_budget(D("100"), D("0.3"), candidates[::-1], share=D("0.01"))
    assert [(r.candidate_id, r.allocated_risk, r.reason) for r in result] == [
        ("a", D("0.4"), "ALLOCATED"),
        ("b", D("0.3"), "ALLOCATED"),
        ("c", D("0"), "NO_BUDGET"),
    ]


def test_unknown_exposure_fails_closed_and_duplicate_symbol_does_not_allocate_twice():
    candidates = [Candidate("2", "BTC", D("1"), D("0.2")), Candidate("1", "BTC", D("1"), D("0.2"))]
    unknown = allocate_research_budget(D("100"), None, candidates, share=D("0.01"))
    assert all(r.reason == "UNKNOWN_RISK" and r.allocated_risk == 0 for r in unknown)
    known = allocate_research_budget(D("100"), D("0"), candidates, share=D("0.01"))
    assert [r.reason for r in known] == ["ALLOCATED", "SYMBOL_CONFLICT"]


def test_no_budget_when_existing_risk_meets_or_exceeds_cap():
    c = [Candidate("a", "BTC", D("0"), D("0.1"))]
    for occupied in (D("1"), D("2")):
        assert (
            allocate_research_budget(D("100"), occupied, c, share=D("0.01"))[0].reason
            == "NO_BUDGET"
        )


@pytest.mark.parametrize("share", [D("0"), D("0.011"), D("NaN"), D("Infinity")])
def test_share_must_be_positive_and_no_more_than_one_percent(share):
    with pytest.raises(ValueError):
        allocate_research_budget(D("100"), D("0"), [], share=share)


@pytest.mark.parametrize("occupied", [D("-1"), D("NaN"), D("Infinity")])
def test_invalid_occupied_risk_fails_closed(occupied):
    with pytest.raises(ValueError):
        allocate_research_budget(D("100"), occupied, [], share=D("0.01"))


def test_invalid_or_duplicate_candidates_are_rejected():
    good = Candidate("a", "BTC", D("1"), D("0.1"))
    for candidates in (
        [good, good],
        [Candidate("a", "BTC", D("NaN"), D("0.1"))],
        [Candidate("a", "BTC", D("1"), D("0"))],
    ):
        with pytest.raises(ValueError):
            allocate_research_budget(D("100"), D("0"), candidates, share=D("0.01"))
