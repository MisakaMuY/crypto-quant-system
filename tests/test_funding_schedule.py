import pytest

from risk.funding_schedule import HOUR, settlement_budget


def source(now, first=8 * HOUR, following=16 * HOUR):
    return {
        "ts": str(now),
        "fundingTime": str(first),
        "nextFundingTime": str(following),
        "method": "current_period",
    }


@pytest.mark.parametrize(
    "now,hold,count",
    [
        (5 * HOUR + 10 * 60000, 15 * 60000, 0),
        (5 * HOUR + 50 * 60000, 15 * 60000, 1),
        (5 * HOUR, 15 * 60000, 1),
        (5 * HOUR + 45 * 60000, 15 * 60000, 1),
        (5 * HOUR + 1, 4 * HOUR, 4),
    ],
)
def test_known_schedule_reserves_all_hour_boundaries_even_when_announced_is_eight_hours(
    now, hold, count
):
    result = settlement_budget(source(now), now, hold)
    assert result["count"] == count and result["basis"] == "VERIFIED_UTC_HOURLY_WORST_CASE"


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"fundingTime": "bad"},
        {"fundingTime": True},
        {"fundingTime": str(8 * HOUR + 1)},
        {"nextFundingTime": str(8 * HOUR)},
        {"method": "unknown"},
        {"ts": str(4 * HOUR)},
        {"fundingTime": str(4 * HOUR)},
        {"nextFundingTime": str(8 * HOUR + 60000)},
    ],
)
def test_unverified_or_stale_schedule_keeps_original_conservative_reserve(change):
    now = 5 * HOUR + 10 * 60000
    data = source(now)
    if not change:
        data = {}
    else:
        data.update(change)
    assert settlement_budget(data, now, 15 * 60000) == {
        "count": 2,
        "basis": "UNKNOWN_SCHEDULE_CONSERVATIVE_FALLBACK",
    }


def test_invalid_holding_or_observation_is_not_silently_treated_as_zero():
    for now, holding in [(1, 0), (1, -1), (True, 100), (-1, 100)]:
        with pytest.raises(ValueError):
            settlement_budget({}, now, holding)


def test_entry_permit_delay_is_reserved_near_a_funding_boundary():
    now = 5 * HOUR + 44 * 60000 + 55000
    assert settlement_budget(source(now), now, 15 * 60000)["count"] == 1
