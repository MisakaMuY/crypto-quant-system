"""UTC-hour worst-case funding count; unknown metadata retains the old reserve."""

HOUR = 3_600_000


def settlement_budget(funding: dict, now_ms: int, holding_ms: int) -> dict:
    if type(now_ms) is not int or now_ms < 0 or type(holding_ms) is not int or holding_ms <= 0:
        raise ValueError("Explicit observation and positive holding duration required")
    fallback = holding_ms // HOUR + 2
    try:
        raw = [funding.get(k) for k in ("ts", "fundingTime", "nextFundingTime")]
        if any(isinstance(v, bool) or not str(v).isdigit() for v in raw):
            raise ValueError()
        observed, first, following = map(int, raw)
        if (
            not 0 <= now_ms - observed <= 60_000
            or not now_ms <= first <= now_ms + 8 * HOUR
            or first % HOUR
            or following % HOUR
            or following - first not in {HOUR, 2 * HOUR, 4 * HOUR, 6 * HOUR, 8 * HOUR}
            or funding.get("method") != "current_period"
        ):
            raise ValueError()
    except (ValueError, TypeError):
        return {"count": fallback, "basis": "UNKNOWN_SCHEDULE_CONSERVATIVE_FALLBACK"}
    # Announced 8h intervals may change. Reserve EVERY UTC-hour boundary,
    # including uncertain endpoints, rather than extrapolating an 8h forecast.
    earliest_hour = (now_ms + HOUR - 1) // HOUR
    # Entry risk permits live for at most 10s; include that delay in the exit
    # horizon so a near-boundary quote cannot erase a possible settlement.
    count = max(0, (now_ms + holding_ms + 10_000) // HOUR - earliest_hour + 1)
    return {
        "count": count,
        "basis": "VERIFIED_UTC_HOURLY_WORST_CASE",
        "observed_at_ms": observed,
        "funding_time_ms": first,
        "next_funding_time_ms": following,
        "holding_ms": holding_ms,
    }
