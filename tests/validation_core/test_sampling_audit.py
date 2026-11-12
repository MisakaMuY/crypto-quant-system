from dataclasses import asdict

import pytest

from validation_core.contracts import FORWARD_RESEARCH_START_MS
from validation_core.costs import DEFAULT_COST_PROFILE
from validation_core.generation import (
    pool_candidates,
    sample_generation,
    sampling_audit,
    validate_spec,
)
from validation_core.replay import SimulationConfig


def test_frozen_draw_changes_coin_and_time_with_seed_but_is_reproducible(tmp_path):
    pool = tmp_path / "pool.csv"
    pool.write_text(
        "month,symbol\n"
        + "".join(
            f"{year}-{month:02d},COIN{n}USDT\n"
            for year in (2021, 2022, 2023, 2024)
            for month in (1, 7)
            for n in range(30)
        )
    )

    def draw(seed):
        candidates = pool_candidates(
            pool, "2021-01", "2024-12", "TRAIN", 21 * 86400000, 6 * 3600000, 2, seed
        )
        spec = sample_generation(
            candidates,
            10,
            seed,
            1,
            "fixture",
            asdict(SimulationConfig()),
            asdict(DEFAULT_COST_PROFILE),
            "fixture://pool",
            windows_per_symbol=2,
        )
        return candidates, spec, sampling_audit(candidates, spec)

    first = draw(7)
    assert first == draw(7)
    second = draw(8)
    assert first[2]["selected_windows"] != second[2]["selected_windows"]
    assert {x["symbol"] for x in first[1]["jobs"]} != {x["symbol"] for x in second[1]["jobs"]}
    audit = first[2]
    assert audit["selected"]["distinct_symbols"] == 10
    assert audit["selected"]["windows"] == 20  # paired modes are not independent samples
    assert len(audit["selected"]["by_month_utc"]) > 1
    assert len(audit["selected"]["by_hour_utc"]) > 1
    assert audit["outcomes_or_prices_used_for_sampling"] is False


def test_forward_research_sampling_and_manifest_refuse_sealed_history(tmp_path):
    pool = tmp_path / "pool.csv"
    pool.write_text("month,symbol\n2026-09,BTCUSDT\n2026-10,BTCUSDT\n")
    candidates = pool_candidates(
        pool, "2026-09", "2026-10", "FORWARD_RESEARCH", 21 * 86400000, 6 * 3600000, 4, 12
    )
    assert len(candidates) == 4
    assert all(c["front_start_ms"] >= FORWARD_RESEARCH_START_MS for c in candidates)
    spec = sample_generation(
        candidates,
        1,
        12,
        1,
        "fixture",
        asdict(SimulationConfig()),
        asdict(DEFAULT_COST_PROFILE),
        "fixture://pool",
    )
    validate_spec(spec)
    spec["jobs"][0]["front_start_ms"] = FORWARD_RESEARCH_START_MS - 300000
    with pytest.raises(ValueError, match="sealed"):
        validate_spec(spec)
