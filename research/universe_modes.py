"""Two research tracks sharing strategies but freezing different eligible universes."""

from decimal import Decimal

from validation_core.contracts import digest

MODES = {"NORMAL": (50, "S1-NORMAL-01"), "MAINSTREAM": (10, "S1-MAINSTREAM-01")}


def select_universe(universe: dict, mode: str) -> dict:
    if mode not in MODES:
        raise ValueError("Unknown universe research mode")
    count, track = MODES[mode]
    rows = list(universe["eligible"])
    # Mainstream means the highest-turnover qualified crypto swaps, not a
    # profit/stability label. Preserve the already frozen 30-day/60-day policy.
    if mode == "MAINSTREAM":
        rows = [r for r in rows if r["instrument"] != "XAU-USDT-SWAP"]
    rows.sort(key=lambda r: (-Decimal(r["turnover_30d_usdt"]), r["instrument"]))
    selected = rows[:count]
    return {
        **universe,
        "eligible": selected,
        "research_track": track,
        "universe_mode": mode,
        "parent_universe_hash": digest(universe),
        "mode_policy": "QUALIFIED_PREVIOUS_30_COMPLETE_UTC_DAYS_TURNOVER_TOP_" + str(count),
        "excluded": [
            *universe.get("excluded", []),
            *[
                {"instrument": row["instrument"], "reason": "OUTSIDE_SELECTED_RESEARCH_TRACK"}
                for row in universe["eligible"]
                if row not in selected
            ],
        ],
    }
