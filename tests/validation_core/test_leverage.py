"""Isolated leveraged research model: liquidation bound, R multiples and red-line ranges."""

from dataclasses import asdict, replace
from decimal import Decimal

import pytest

from tests.validation_core.test_research_core import risk_config, setup_case
from validation_core.contracts import Bar, digest
from validation_core.generation import r_statistics
from validation_core.replay import SimulationConfig, liquidation_price, replay

D = Decimal


def test_liquidation_price_isolated_long_and_short():
    c = risk_config()  # 3x, maintenance 0.5%
    assert liquidation_price(D("100"), D("1"), c) == D("100") * (1 - D(1) / 3) / D("0.995")
    assert liquidation_price(D("100"), D("-1"), c) == D("100") * (1 + D(1) / 3) / D("1.005")
    assert 66 < liquidation_price(D("100"), D("1"), c) < 68


def test_filled_position_reports_exposure_and_r_multiple():
    m, p, c, bars = setup_case()
    result = replay(m, p, c, bars)
    assert result.status == "CLOSED" and "TARGET" in result.reason_codes
    assert result.notional == result.quantity * 100
    assert result.margin == result.notional / 3
    assert result.effective_leverage == result.notional / 100 <= 3
    assert result.risk_amount == result.quantity * 1  # |entry 100 - stop 99|
    assert result.r_multiple == 2  # target 2R, zero costs in this fixture
    assert result.net_r_multiple == 2  # fixture declares complete funding coverage


def test_net_r_is_null_when_net_cost_is_unknown():
    m, p, c, bars = setup_case()
    c = replace(c, funding_complete=False)
    m = replace(m, simulation_config_hash=digest(c))
    p = replace(p, manifest_hash=digest(m))
    result = replay(m, p, c, bars)
    assert result.r_multiple == 2 and result.net_r_multiple is None and result.net_return is None


def test_stop_beyond_liquidation_is_rejected_before_reading_future():
    m, p, c, _ = setup_case(gross_leverage_cap="5", exchange_leverage="5", minimum_notional="1")
    p = replace(p, stop_price="80")  # 5x long at the 100.5 limit liquidates near 80.8
    result = replay(m, p, c, ())  # no future bars needed: decided from the frozen plan alone
    assert result.status == "REJECTED" and "STOP_BEYOND_LIQUIDATION" in result.reason_codes
    assert result.quantity == 0 and result.ledger == () and result.margin is None
    assert result.cost_complete and result.net_return == 0  # nothing opened, known zero


def test_100x_allowed_but_a_one_percent_stop_is_beyond_liquidation():
    m, p, c, _ = setup_case(
        gross_leverage_cap="100", exchange_leverage="100", minimum_notional="1"
    )  # 100x long liquidates ~0.5% below the 100.5 limit, the 99 stop is 1.5% away
    result = replay(m, p, c, ())
    assert result.status == "REJECTED" and "STOP_BEYOND_LIQUIDATION" in result.reason_codes


def test_short_stop_beyond_liquidation_is_mirrored():
    m, p, c, _ = setup_case(gross_leverage_cap="5", exchange_leverage="5", minimum_notional="1")
    p = replace(p, decision="SHORT", entry_limit="99.5", stop_price="120")  # liq ~ 118.8
    assert "STOP_BEYOND_LIQUIDATION" in replay(m, p, c, ()).reason_codes
    p = replace(p, stop_price="118")
    assert "STOP_BEYOND_LIQUIDATION" not in replay(m, p, c, ()).reason_codes


def test_gap_through_liquidation_loses_posted_margin_not_more():
    m, p, c, bars = setup_case()
    crash = bars[:1] + (Bar(600_000, 900_000, "60", "61", "59", "60"),)  # opens below ~67
    result = replay(m, p, c, crash)
    assert result.status == "CLOSED" and "LIQUIDATED" in result.reason_codes
    assert "LIQUIDATION_FEE_NOT_MODELED" in result.reason_codes
    exit_pnl = next(e for e in result.ledger if e.kind == "EXIT_PNL")
    assert exit_pnl.cashflow == -result.margin
    assert result.modeled_pnl == -result.margin  # zero fees in fixture
    assert result.r_multiple < -1  # worse than the stop, by design of a gap


def test_gap_above_liquidation_is_an_ordinary_stop_gap():
    m, p, c, bars = setup_case()
    gap = bars[:1] + (Bar(600_000, 900_000, "95", "96", "94", "95"),)
    result = replay(m, p, c, gap)
    assert "STOP_GAP" in result.reason_codes and "LIQUIDATED" not in result.reason_codes


@pytest.mark.parametrize("risk", ["0.001", "0.005", "0.01"])
def test_risk_per_trade_allowed_range(risk):
    assert risk_config(risk_fraction=risk).risk_fraction == D(risk)


@pytest.mark.parametrize(
    "changes",
    [
        {"risk_fraction": "0.0009"},  # below 0.1%
        {"risk_fraction": "0.0101"},  # above the 1% red line
        {"maintenance_margin_rate": "0"},
        {"maintenance_margin_rate": "0.34"},  # >= initial margin at 3x
        {"gross_leverage_cap": "100.5", "exchange_leverage": "100.5"},
    ],
)
def test_leverage_and_risk_red_lines(changes):
    with pytest.raises(ValueError):
        risk_config(**changes)


def _row(r, status="CLOSED", reasons=(), leverage="2"):
    return {"status": status, "r_multiple": r, "reason_codes": list(reasons),
            "effective_leverage": leverage}  # fmt: skip


def test_r_statistics_from_modeled_trades_only():
    rows = [_row("2"), _row("-1"), _row("-1"), _row("1.5"), _row("-33", reasons=["LIQUIDATED"])]
    rows += [_row(None, status=s, leverage=None) for s in ("NO_TRADE", "ERROR")]
    s = r_statistics(rows)
    assert s["trades"] == 5 and s["basis"].startswith("MODELED")
    assert D(s["win_rate"]) == D("0.4")
    assert D(s["mean_r"]) == (D(2) - 1 - 1 + D("1.5") - 33) / 5
    assert D(s["median_r"]) == -1
    assert D(s["average_win_r"]) == D("1.75") and D(s["average_loss_r"]) == D(-35) / 3
    assert s["liquidations"] == 1 and s["longest_losing_streak_in_job_order"] == 2
    assert s["worst_r"] == "-33" and s["max_effective_leverage"] == "2"
    assert r_statistics([_row(None, status="EXPIRED", leverage=None)]) == {"trades": 0}


def test_leveraged_batch_reports_r_statistics(tmp_path):
    from tests.validation_core.test_generation import save, specification
    from tests.validation_core.test_local_data import MemoryData
    from validation_core.generation import load_previous, run_generation

    api = MemoryData()
    spec = specification(api)
    spec["config"] = asdict(risk_config())
    run_generation(save(tmp_path / "spec.json", spec), tmp_path / "out", data_api=api)
    _, report = load_previous(tmp_path / "out")
    closed = [r for r in report["rows"] if r["status"] == "CLOSED"]
    assert closed and all(r["r_multiple"] is not None for r in closed)
    assert D(closed[0]["effective_leverage"]) <= 3
    assert report["summary"]["modeled_r"]["trades"] == len(closed)
    assert report["summary"]["ranking_allowed"] is False
    assert {g["sizing_mode"] for g in report["groups"]} == {"RISK_BUDGET"}
    assert all(r["net_r_multiple"] is None for r in closed)  # funding unpriced in the bridge


def _pool(tmp_path):
    path = tmp_path / "pool.csv"
    path.write_text(
        "month,symbol,rank,quote_volume\n2024-01,AUSDT,1,9\n2024-01,BUSDT,2,8\n"
        "2024-02,AUSDT,1,9\n2024-02,CUSDT,2,7\n2024-12,DUSDT,1,5\n",
        encoding="utf-8",
    )
    return path


def test_pool_candidates_are_point_in_time_and_stay_inside_the_month(tmp_path):
    from validation_core.generation import pool_candidates

    day, hour = 86_400_000, 3_600_000
    args = (_pool(tmp_path), "2024-01", "2024-02", "TRAIN", 21 * day, 6 * hour, 2, 7)
    found = pool_candidates(*args)
    assert found == pool_candidates(*args)  # seeded and reproducible
    assert {c["symbol"] for c in found} == {"AUSDT", "BUSDT", "CUSDT"}  # DUSDT out of range
    jan, feb, mar = 1704067200000, 1706745600000, 1709251200000
    for c in found:
        start, end = (jan, feb) if c["decision_at_ms"] < feb else (feb, mar)
        assert start <= c["decision_at_ms"] and c["evaluation_end_ms"] <= end
        assert c["decision_at_ms"] % 300_000 == 0
        assert c["front_start_ms"] == c["decision_at_ms"] - 21 * day
    # CUSDT only joined the pool in February, so it cannot appear in January.
    assert all(c["decision_at_ms"] >= feb for c in found if c["symbol"] == "CUSDT")
    assert len(found) == 4 * 2


@pytest.mark.parametrize(
    "changes",
    [{"split": "SEALED_OOS"}, {"history_ms": 29 * 86_400_000}, {"per_symbol_month": 0},
     {"evaluation_ms": 1}, {"first_month": "2030-01", "last_month": "2030-02"}],
)  # fmt: skip
def test_pool_candidates_reject_unsafe_requests(tmp_path, changes):
    from validation_core.generation import pool_candidates

    values = {"pool_csv": _pool(tmp_path), "first_month": "2024-01", "last_month": "2024-02",
              "split": "TRAIN", "history_ms": 21 * 86_400_000, "evaluation_ms": 6 * 3_600_000,
              "per_symbol_month": 1, "seed": 7}  # fmt: skip
    with pytest.raises(ValueError):
        pool_candidates(**{**values, **changes})


def test_default_core_config_is_still_unleveraged():
    c = SimulationConfig()
    assert c.sizing_mode == "FIXED_CAPITAL" and c.exchange_leverage == 1
