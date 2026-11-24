"""End-to-end tests for tiered catalog optimization, random blind backtesting, OKX demo loss convergence, and Gen evolution."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from data.catalog_optimizer import (
    build_or_load_coin_catalog,
    load_coin_month_5m_bundle,
    select_pool_candidates,
)
from research.random_backtest_v2 import RandomBacktestConfig, run_random_blind_backtest
from trader.config import TraderSettings
from trader.evolution_hub import EvolutionHub
from trader.generation_manager import GenerationManager
from trader.store import ManagedTrade, TraderStore


def _write_synthetic_5m_month(
    store_dir: Path,
    symbol: str,
    month: str,
    *,
    base_px: float = 100.0,
    trend_slope: float = 0.08,
    with_funding: bool = True,
    with_mark: bool = True,
    align_month_end: bool = False,
) -> None:
    y, m = int(month[:4]), int(month[5:7])
    n = 900  # > 3 days of 5m bars
    if align_month_end:
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        month_end = datetime(ny, nm, 1, 0, 0, tzinfo=UTC)
        times = pd.date_range(end=month_end - pd.Timedelta(minutes=5), periods=n, freq="5min", tz=UTC)
        start = times[0].to_pydatetime()
    else:
        start = datetime(y, m, 1, 0, 0, tzinfo=UTC)
        times = pd.date_range(start, periods=n, freq="5min", tz=UTC)
    i = np.arange(n, dtype=np.float64)
    close = base_px + trend_slope * i + (base_px * 0.012) * np.sin(i / 5.0)
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    high = np.maximum(open_, close) + base_px * 0.004
    low = np.minimum(open_, close) - base_px * 0.004
    vol = 1000.0 + 300.0 * np.abs(np.cos(i / 4.0))

    df = pd.DataFrame(
        {
            "open_time": times,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": vol,
            "quote_volume": vol * close,
            "trades": 120,
            "taker_buy_volume": vol * 0.52,
            "taker_buy_quote_volume": vol * close * 0.52,
        }
    )
    t_dir = store_dir / "binance_um" / "trade" / symbol / "5m"
    t_dir.mkdir(parents=True, exist_ok=True)
    df.to_parquet(t_dir / f"{month}.parquet", index=False)

    if with_mark:
        m_dir = store_dir / "binance_um" / "mark" / symbol / "5m"
        m_dir.mkdir(parents=True, exist_ok=True)
        df[["open_time", "open", "high", "low", "close"]].to_parquet(m_dir / f"{month}.parquet", index=False)

    if with_funding:
        ft = pd.date_range(start, periods=9, freq="8h", tz=UTC)
        fdf = pd.DataFrame({"funding_time": ft, "funding_interval_hours": 8, "funding_rate": 0.0001})
        f_dir = store_dir / "binance_um" / "funding" / symbol
        f_dir.mkdir(parents=True, exist_ok=True)
        fdf.to_parquet(f_dir / f"{month}.parquet", index=False)


def test_catalog_tiers_and_non_perp_training_loader(tmp_path: Path) -> None:
    store = tmp_path / "store"
    for m in ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07"):
        _write_synthetic_5m_month(store, "BTCUSDT", m, base_px=60000.0, trend_slope=12.0)
        _write_synthetic_5m_month(store, "SOLUSDT", m, base_px=150.0, trend_slope=0.05)
        _write_synthetic_5m_month(store, "MYALTUSDT", m, base_px=10.0, trend_slope=0.004)
    # Non-perp / missing funding & mark training coin
    for m in ("2025-05", "2025-06"):
        _write_synthetic_5m_month(
            store,
            "NONPERPUSDT",
            m,
            base_px=5.0,
            trend_slope=0.002,
            with_funding=False,
            with_mark=False,
            align_month_end=(m == "2025-05"),
        )

    cat = build_or_load_coin_catalog(store, force_rebuild=True)
    syms = cat["symbols"]
    assert syms["BTCUSDT"]["tier"] == "TIER1_MAINSTREAM"
    assert syms["SOLUSDT"]["tier"] == "TIER1_MAINSTREAM"
    assert syms["MYALTUSDT"]["tier"] == "TIER2_ACTIVE_PERP"
    assert syms["NONPERPUSDT"]["tier"] == "TIER3_TRAINING_ONLY"
    assert syms["BTCUSDT"]["evolution_weight"] > syms["MYALTUSDT"]["evolution_weight"]
    assert syms["MYALTUSDT"]["evolution_weight"] > syms["NONPERPUSDT"]["evolution_weight"]

    # Pool filtering excludes Tier-3 in mainstream priority, includes it in ALL_WITH_NON_PERP_TRAINING
    c_main = select_pool_candidates(cat, "MAINSTREAM_PRIORITY", "2025-01", "2026-08")
    assert all(c["symbol"] != "NONPERPUSDT" for c in c_main)
    c_all = select_pool_candidates(cat, "ALL_WITH_NON_PERP_TRAINING", "2025-01", "2026-08")
    assert any(c["symbol"] == "NONPERPUSDT" for c in c_all)

    # Non-perp coin loads cleanly with zero-filled funding & prior-month warmup
    bundle = load_coin_month_5m_bundle("NONPERPUSDT", "2025-06", store, prev_month_warmup=120)
    assert len(bundle["close"]) == 900 + 120
    assert bundle["prefix_len"] == 120
    assert np.all(bundle["funding"] == 0.0)


def test_random_blind_backtest_okx_loss_convergence_and_generation_upgrade(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    store = tmp_path / "store"
    for m in ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"):
        _write_synthetic_5m_month(store, "BTCUSDT", m, base_px=60000.0, trend_slope=10.0)
        _write_synthetic_5m_month(store, "ETHUSDT", m, base_px=3000.0, trend_slope=0.9)
    _write_synthetic_5m_month(store, "NONPERPUSDT", "2026-03", base_px=4.0, trend_slope=-0.002, with_funding=False, with_mark=False)

    hub_dir = tmp_path / "rt" / "evolution_hub"
    cfg = RandomBacktestConfig(
        generation_id="gen_2",
        pool_mode="ALL_WITH_NON_PERP_TRAINING",
        coin_count=3,
        segments_per_coin=1,
        first_month="2026-01",
        last_month="2026-06",
        forward_hours=6,
        seed=12345,
        store_dir=store,
        hub_dir=hub_dir,
        record_to_hub=True,
    )
    res1 = run_random_blind_backtest(cfg)
    res2 = run_random_blind_backtest(cfg)
    assert res1["summary"]["total_cases"] == 3
    assert [c["case_id"] for c in res1["cases"]] == [c["case_id"] for c in res2["cases"]]
    assert res1["summary"]["errors"] == []

    # Populate OKX demo store with realistic losing trades + 1 PIPELINE_TEST (must be ignored)
    db_path = tmp_path / "rt" / "trader_v2.sqlite3"
    tstore = TraderStore(db_path)
    now_ms = 1_760_000_000_000
    # Loss 1: Profit giveback (+1.4R peak then closed at loss -> EXIT_AND_TRAIL)
    tid1 = tstore.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="BTC-USDT-SWAP",
            side="LONG",
            pos_side="net",
            margin_mode="isolated",
            leverage=3,
            strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
            status="OPEN",
            entry_ord_id="o1",
            qty=Decimal("1"),
            entry_price=Decimal("60000"),
            stop_price=Decimal("59500"),
            take_profit_price=Decimal("61200"),
            opened_ms=now_ms,
            valid_until_ms=now_ms + 300_000,
            hold_ms=3_600_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
            peak_price=Decimal("60750"),  # +1.5R peak
        )
    )
    tstore.mark_closed(
        tid1,
        exit_price=Decimal("59500"),
        exit_reason="STOP_LOSS_FILLED",
        realized_pnl=Decimal("-12.5"),
        fee=Decimal("-0.8"),
        closed_ms=now_ms + 900_000,
    )

    # Loss 2: Direct stop loss -> STRATEGY_LOGIC
    tid2 = tstore.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="ETH-USDT-SWAP",
            side="SHORT",
            pos_side="net",
            margin_mode="isolated",
            leverage=3,
            strategy_id="STR016_RANGE_EDGE",
            status="OPEN",
            entry_ord_id="o2",
            qty=Decimal("2"),
            entry_price=Decimal("3000"),
            stop_price=Decimal("3050"),
            take_profit_price=Decimal("2900"),
            opened_ms=now_ms + 1000,
            valid_until_ms=now_ms + 300_000,
            hold_ms=3_600_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
            peak_price=Decimal("2995"),
        )
    )
    tstore.mark_closed(
        tid2,
        exit_price=Decimal("3050"),
        exit_reason="STOP_LOSS_FILLED",
        realized_pnl=Decimal("-10.0"),
        fee=Decimal("-0.4"),
        closed_ms=now_ms + 1_200_000,
    )

    # PIPELINE_TEST trade should be ignored by EvolutionHub
    tid_test = tstore.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="SOL-USDT-SWAP",
            side="LONG",
            pos_side="net",
            margin_mode="isolated",
            leverage=3,
            strategy_id="PIPELINE_TEST",
            status="OPEN",
            entry_ord_id="o3",
            qty=Decimal("1"),
            entry_price=Decimal("100"),
            stop_price=Decimal("98"),
            take_profit_price=Decimal("102"),
            opened_ms=now_ms,
            valid_until_ms=now_ms + 60_000,
            hold_ms=60_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
        )
    )
    tstore.mark_closed(
        tid_test,
        exit_price=Decimal("99.5"),
        exit_reason="PIPELINE_TEST_OK",
        realized_pnl=Decimal("-0.5"),
        fee=Decimal("-0.1"),
    )

    # Closed profitable smart-exit trade + closed manual-exit trade (both collected in all-trades hub!)
    tid3 = tstore.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="SOL-USDT-SWAP",
            side="LONG",
            pos_side="net",
            margin_mode="isolated",
            leverage=3,
            strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
            status="OPEN",
            entry_ord_id="o_win_smart",
            qty=Decimal("5"),
            entry_price=Decimal("150"),
            stop_price=Decimal("147"),
            take_profit_price=Decimal("156"),
            opened_ms=now_ms + 2000,
            valid_until_ms=now_ms + 300_000,
            hold_ms=3_600_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
            peak_price=Decimal("155.5"),
            breakeven_armed=True,
            exit_mode="SMART_ADAPTIVE",
        )
    )
    tstore.mark_closed(
        tid3,
        exit_price=Decimal("154.5"),
        exit_reason="TRAILING_TP",
        realized_pnl=Decimal("22.5"),
        fee=Decimal("-0.3"),
        closed_ms=now_ms + 1_500_000,
    )

    tid4 = tstore.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="XRP-USDT-SWAP",
            side="LONG",
            pos_side="net",
            margin_mode="isolated",
            leverage=3,
            strategy_id="STR005_BREAKOUT_RETEST",
            status="OPEN",
            entry_ord_id="o_win_manual",
            qty=Decimal("100"),
            entry_price=Decimal("1.0"),
            stop_price=Decimal("0.985"),
            take_profit_price=Decimal("1.03"),
            opened_ms=now_ms + 3000,
            valid_until_ms=now_ms + 300_000,
            hold_ms=3_600_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
            exit_mode="MANUAL_SL1.5_TP3",
        )
    )
    tstore.mark_closed(
        tid4,
        exit_price=Decimal("1.03"),
        exit_reason="TAKE_PROFIT_FILLED",
        realized_pnl=Decimal("3.0"),
        fee=Decimal("-0.1"),
        closed_ms=now_ms + 1_800_000,
    )

    hub = EvolutionHub(hub_dir)
    collected = hub.collect_okx_losses_from_store(tstore, mode="demo")
    assert collected["total_okx_losses"] == 2
    assert collected["total_okx_trades"] == 4
    mods = {r["inst_id"]: r["upgrade_module"] for r in collected["records"]}
    assert mods["BTC-USDT-SWAP"] == "EXIT_AND_TRAIL"
    assert mods["ETH-USDT-SWAP"] == "STRATEGY_LOGIC"

    diag = hub.get_converged_diagnosis()
    assert diag["total_backtest_cases"] >= 3
    assert diag["total_okx_losses"] == 2
    assert diag["total_okx_trades"] == 4
    assert diag["smart_exit_analysis"]["okx_smart"]["trades"] >= 3
    assert diag["smart_exit_analysis"]["okx_manual"]["trades"] == 1

    # Evolve Gen-2 -> Gen-3
    mgr = GenerationManager()
    g2 = mgr.get_generation("gen_2")
    g3 = hub.evolve_to_next_generation(parent_gen_id="gen_2", manager=mgr)
    assert g3.gen_id == "gen_3"
    assert g3.number == 3
    assert g3.parent_gen_id == "gen_2"
    assert mgr.get_active_generation_id() == "gen_3"
    assert g3.breakeven_trigger_r <= g2.breakeven_trigger_r

    # Build AI summon brief
    brief_path, prompt = hub.build_ai_summon_brief(mgr)
    assert brief_path.is_file()
    brief_txt = brief_path.read_text(encoding="utf-8")
    assert "Gen-3" in brief_txt
    assert "BTC-USDT-SWAP" in brief_txt
    assert "智能止盈选择系统" in brief_txt
    assert str(brief_path) in prompt

    # Verify UI pages: BatchPage embeds DataPage, SelectorLabPage embeds 3-source StrategyUpgradeHubWidget
    from PySide6.QtWidgets import QApplication

    from app.pages.auto_trader import AutoTraderPage
    from app.pages.batch import BatchPage
    from app.pages.selector_lab import SelectorLabPage

    app = QApplication.instance() or QApplication([])
    sp_path = tmp_path / "cfg" / "trader_settings.json"
    TraderSettings(quant_generation="gen_2").save(sp_path)

    bp = BatchPage(runs_dir=tmp_path / "runs", hub_dir=hub_dir, store_dir=store, db_path=db_path)
    assert bp.cb_generation.findData("gen_3") >= 0
    assert bp.cb_generation.currentData() == "gen_3"
    assert bp.tabs.count() == 2
    assert hasattr(bp, "data_page")
    assert "&" not in bp.data_page.btn_optimize.text()
    assert "·" in bp.data_page.btn_optimize.text()
    bp.close()
    bp.deleteLater()

    sl = SelectorLabPage(hub_dir=hub_dir, db_path=db_path, settings_path=sp_path)
    assert sl.mode_tabs.count() == 3
    assert sl.upgrade_hub.tbl_okx_records.rowCount() == 4
    assert sl.upgrade_hub.tbl_smart_exit.rowCount() >= 2
    assert "4 笔" in sl.upgrade_hub.kv_src2[1].text()
    sl.research_page.btn_open_upgrade_hub.click()
    assert sl.mode_tabs.currentWidget() is sl.upgrade_hub
    sl.close()
    sl.deleteLater()

    at = AutoTraderPage(settings_path=sp_path)
    assert at.cb_generation.findData("gen_3") >= 0
    idx_g3 = at.cb_generation.findData("gen_3")
    at.cb_generation.setCurrentIndex(idx_g3)
    assert at._save_settings_from_ui() is True
    assert TraderSettings.load(sp_path).quant_generation == "gen_3"
    at._ui_timer.stop()
    at._live_poll_timer.stop()
    at.close()
    at.deleteLater()
    app.processEvents()


def test_random_backtest_smart_vs_manual_exit_toggle(tmp_path: Path, monkeypatch) -> None:
    import pytest

    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    store = tmp_path / "store"
    for m in ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"):
        _write_synthetic_5m_month(store, "BTCUSDT", m, base_px=60000.0, trend_slope=18.0)
        _write_synthetic_5m_month(store, "ETHUSDT", m, base_px=3000.0, trend_slope=1.2)
    build_or_load_coin_catalog(store, force_rebuild=True)

    hub_dir = tmp_path / "rt" / "evolution_hub"
    smart_cfg = RandomBacktestConfig(
        generation_id="gen_2",
        pool_mode="MAINSTREAM_PRIORITY",
        coin_count=2,
        segments_per_coin=3,
        first_month="2026-01",
        last_month="2026-06",
        forward_hours=8,
        seed=2026,
        enable_smart_exit=True,
        store_dir=store,
        hub_dir=hub_dir,
        record_to_hub=True,
    )
    manual_cfg = RandomBacktestConfig(
        generation_id="gen_2",
        pool_mode="MAINSTREAM_PRIORITY",
        coin_count=2,
        segments_per_coin=3,
        first_month="2026-01",
        last_month="2026-06",
        forward_hours=8,
        seed=2026,
        enable_smart_exit=False,
        manual_sl_pct=2.0,
        manual_tp_pct=4.0,
        store_dir=store,
        hub_dir=hub_dir,
        record_to_hub=True,
    )
    res_smart = run_random_blind_backtest(smart_cfg)
    res_manual = run_random_blind_backtest(manual_cfg)

    assert res_smart["enable_smart_exit"] is True
    assert res_smart["exit_mode"] == "SMART_ADAPTIVE"
    assert res_manual["enable_smart_exit"] is False
    assert res_manual["exit_mode"] == "MANUAL_SL2_TP4"
    assert [c["case_id"] for c in res_smart["cases"]] == [c["case_id"] for c in res_manual["cases"]]

    partial_cfg = RandomBacktestConfig(
        generation_id="gen_2",
        pool_mode="MAINSTREAM_PRIORITY",
        coin_count=1,
        segments_per_coin=1,
        first_month="2026-01",
        last_month="2026-06",
        forward_hours=6,
        seed=2026,
        enable_smart_exit=True,
        enable_adaptive_tp=False,
        enable_breakeven=True,
        enable_trailing_tp=True,
        store_dir=store,
        hub_dir=hub_dir,
        record_to_hub=False,
    )
    res_partial = run_random_blind_backtest(partial_cfg)
    assert res_partial["enable_smart_exit"] is True
    assert res_partial["exit_mode"] == "SMART(保本+ATR追踪)"
    assert "smart_exit_verdicts" in res_smart["summary"]
    assert "avg_mfe_capture_ratio" in res_smart["summary"]

    # EvolutionHub aggregates Source 3 Smart vs Manual A/B delta from recorded backtest batches
    hub_se = EvolutionHub(hub_dir)
    se_diag = hub_se.get_converged_diagnosis()["smart_exit_analysis"]
    if res_smart["summary"]["traded_cases"] > 0 and res_manual["summary"]["traded_cases"] > 0:
        assert se_diag["backtest_delta_r"] is not None

    manual_traded = [c for c in res_manual["cases"] if c["final_decision"] in {"LONG", "SHORT"}]
    for c in manual_traded:
        assert c["exit_reason"] not in {"BREAKEVEN_LOCK", "TRAILING_TP"}
        assert abs(c["stop_price"] - c["entry_price"]) / c["entry_price"] == pytest.approx(0.02, abs=1e-4)
        assert abs(c["tp_price"] - c["entry_price"]) / c["entry_price"] == pytest.approx(0.04, abs=1e-4)

    from PySide6.QtWidgets import QApplication

    from app.pages.batch import BatchPage

    app = QApplication.instance() or QApplication([])
    bp = BatchPage(runs_dir=tmp_path / "runs", hub_dir=hub_dir, store_dir=store)
    bp.resize(1200, 760)
    bp.show()
    app.processEvents()

    sl_row = getattr(bp, "_row_manual_sl", bp.manual_sl_pct)
    tp_row = getattr(bp, "_row_manual_tp", bp.manual_tp_pct)
    assert bp.chk_smart_exit.isChecked() is True
    assert bp.smart_exit_sub_box.isHidden() is False
    assert bp.chk_adaptive_tp.isChecked() is True
    assert bp.chk_breakeven.isChecked() is True
    assert bp.chk_trailing_tp.isChecked() is True
    assert bp._param_form.isRowVisible(sl_row) is False
    assert bp._param_form.isRowVisible(tp_row) is False
    assert bp.manual_sl_pct.isEnabled() is False

    bp.chk_smart_exit.setChecked(False)
    app.processEvents()
    assert bp.smart_exit_sub_box.isHidden() is True
    assert bp._param_form.isRowVisible(sl_row) is True
    assert bp._param_form.isRowVisible(tp_row) is True
    assert bp.manual_sl_pct.isEnabled() is True
    assert bp.manual_tp_pct.isEnabled() is True

    bp.close()
    bp.deleteLater()
    app.processEvents()


def test_smart_exit_feedback_tuning_in_generation_evolution(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    mgr = GenerationManager()
    g2 = mgr.get_generation("gen_2")

    # Case 1: Too tight trailing dominant -> should relax trail_atr_scale & trailing_trigger_r
    g_tight = mgr.create_evolved_generation(
        {
            "total_backtest_cases": 10,
            "total_okx_trades": 4,
            "total_okx_losses": 1,
            "module_breakdown": {
                "DYNAMIC_SELECTOR": {"count": 1},
                "STRATEGY_LOGIC": {"count": 1},
                "EXIT_AND_TRAIL": {"count": 4},
                "SELECTOR_THRESHOLD": {"count": 0},
            },
            "smart_exit_analysis": {
                "verdict_counts": {"SMART_TOO_TIGHT": 5, "SMART_GIVEBACK_LATE": 1, "SMART_SAVED_PROFIT": 3},
            },
            "strategy_stats": {},
        },
        parent_gen_id="gen_2",
    )
    assert g_tight.trail_atr_scale > g2.trail_atr_scale
    assert g_tight.trailing_trigger_r > g2.trailing_trigger_r

    # Case 2: Late giveback dominant -> should tighten breakeven_trigger_r & trail_atr_scale
    g_late = mgr.create_evolved_generation(
        {
            "total_backtest_cases": 10,
            "total_okx_trades": 4,
            "total_okx_losses": 3,
            "module_breakdown": {
                "DYNAMIC_SELECTOR": {"count": 1},
                "STRATEGY_LOGIC": {"count": 1},
                "EXIT_AND_TRAIL": {"count": 5},
                "SELECTOR_THRESHOLD": {"count": 0},
            },
            "smart_exit_analysis": {
                "verdict_counts": {"SMART_TOO_TIGHT": 1, "SMART_GIVEBACK_LATE": 5, "SMART_SAVED_PROFIT": 2},
            },
            "forecast_analysis": {
                "directional_cases": 10,
                "directional_accuracy": 0.35,
                "amplitude_ratio": 1.60,
            },
            "strategy_stats": {},
        },
        parent_gen_id="gen_2",
    )
    assert g_late.breakeven_trigger_r < g2.breakeven_trigger_r
    assert g_late.trail_atr_scale < g2.trail_atr_scale
    # Behavior forecast parameters also calibrated when direction accuracy is low & actual moves exceed predicted
    assert g_late.forecast_bias_threshold > g2.forecast_bias_threshold
    assert g_late.forecast_band_scale > g2.forecast_band_scale
    assert g_late.forecast_drift_scale > g2.forecast_drift_scale

    # Verify build_quant_forecast picks up active evolved generation and exposes generation tag
    from app.quant_forecast import build_quant_forecast
    from validation_core.contracts import Bar

    bars = []
    t0 = 1_700_000_000_000
    for i in range(90):
        px = Decimal(f"{60000 + i * 25:.2f}")
        bars.append(Bar(t0 + i * 300_000, t0 + (i + 1) * 300_000, px, px + Decimal("60"), px - Decimal("40"), px + Decimal("15"), Decimal("100"), t0 + (i + 1) * 300_000))
    fc = build_quant_forecast("BTC-USDT-SWAP", bars, generation=g_late)
    assert fc.generation_id == g_late.gen_id
    assert f"Gen-{g_late.number}" in fc.summary_line


def test_one_click_upgrade_and_antigravity_bridge(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtWidgets import QApplication

    from app.pages.upgrade_hub import StrategyUpgradeHubWidget
    from app.ui_settings import UiSettings, load_ui_settings, save_ui_settings

    assert load_ui_settings().upgrade_antigravity_window == "量策技术升级"
    save_ui_settings(UiSettings(upgrade_antigravity_window="量策技术升级"))
    assert load_ui_settings().upgrade_antigravity_window == "量策技术升级"

    db_path = tmp_path / "rt" / "trader_v2.sqlite3"
    tstore = TraderStore(db_path)
    now_ms = 1_760_000_000_000
    tid = tstore.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="BTC-USDT-SWAP",
            side="LONG",
            pos_side="net",
            margin_mode="isolated",
            leverage=4,
            strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
            status="OPEN",
            entry_ord_id="o_oc_1",
            qty=Decimal("1"),
            entry_price=Decimal("60000"),
            stop_price=Decimal("59400"),
            take_profit_price=Decimal("61200"),
            opened_ms=now_ms,
            valid_until_ms=now_ms + 300_000,
            hold_ms=3_600_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
            peak_price=Decimal("60900"),
            exit_mode="SMART_ADAPTIVE",
        )
    )
    tstore.mark_closed(
        tid,
        exit_price=Decimal("59400"),
        exit_reason="STOP_LOSS_FILLED",
        realized_pnl=Decimal("-15.0"),
        fee=Decimal("-0.5"),
        closed_ms=now_ms + 600_000,
    )

    app = QApplication.instance() or QApplication([])
    hub_dir = tmp_path / "rt" / "evolution_hub"
    w = StrategyUpgradeHubWidget(hub_dir=hub_dir, db_path=db_path)
    evolved_ids: list[str] = []
    w.generation_evolved.connect(evolved_ids.append)

    res = w.one_click_collect_evolve_and_summon()
    assert res["status"] == "offscreen"
    assert res["evolved"] is True
    assert res["generation_id"] == "gen_3"
    assert res["target_window"] == "量策技术升级"
    assert Path(res["brief_path"]).is_file()
    assert "量策技术升级" in res["prompt"]
    assert evolved_ids == ["gen_3"]
    assert "Gen-3" in w.lbl_upgrade_status.text()

    # Clicking again with ZERO new samples MUST NOT mint gen_4 (anti-duplicate guard)
    from trader.evolution_hub import NoNewSamplesError

    res_dup = w.one_click_collect_evolve_and_summon()
    assert res_dup["evolved"] is False
    assert res_dup["reason_code"] == "NO_NEW_DATA"
    assert res_dup["generation_id"] == "gen_3"
    assert evolved_ids == ["gen_3"]
    assert len(GenerationManager().list_generations()) == 3
    try:
        EvolutionHub(hub_dir).evolve_to_next_generation()
        raise AssertionError("Expected NoNewSamplesError on duplicate evolution")
    except NoNewSamplesError:
        pass

    # Adding 1 genuinely NEW closed OKX trade unlocks gen_3 -> gen_4
    tid2 = tstore.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="ETH-USDT-SWAP",
            side="SHORT",
            pos_side="net",
            margin_mode="isolated",
            leverage=3,
            strategy_id="STR005_BREAKOUT_RETEST",
            status="OPEN",
            entry_ord_id="o_oc_2",
            qty=Decimal("2"),
            entry_price=Decimal("3000"),
            stop_price=Decimal("3060"),
            take_profit_price=Decimal("2880"),
            opened_ms=now_ms + 700_000,
            valid_until_ms=now_ms + 1_000_000,
            hold_ms=3_600_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
            peak_price=Decimal("2910"),
            exit_mode="SMART_ADAPTIVE",
        )
    )
    tstore.mark_closed(
        tid2,
        exit_price=Decimal("2920"),
        exit_reason="TRAILING_TP",
        realized_pnl=Decimal("16.0"),
        fee=Decimal("-0.3"),
        closed_ms=now_ms + 1_200_000,
    )
    res_new = w.one_click_collect_evolve_and_summon()
    assert res_new["evolved"] is True
    assert res_new["generation_id"] == "gen_4"
    assert evolved_ids == ["gen_3", "gen_4"]

    # Force a duplicate generation and verify prune_duplicate_generations cleans it up
    EvolutionHub(hub_dir).evolve_to_next_generation(force=True)
    assert len(GenerationManager().list_generations()) == 5
    removed = GenerationManager().prune_duplicate_generations()
    assert removed == ["gen_5"]
    assert GenerationManager().get_active_generation_id() == "gen_4"

    w.close()
    w.deleteLater()
    app.processEvents()


def test_iteration_history_workspace_clear_and_status_checkmarks(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtWidgets import QApplication

    from app.pages.auto_trader import AutoTraderPage
    from app.pages.batch import BatchPage
    from app.pages.selector_lab import SelectorLabPage
    from trader.config import TraderSettings
    from trader.engine import EngineSnapshot

    hub_dir = tmp_path / "rt" / "evolution_hub"
    db_path = tmp_path / "rt" / "trader_v2.sqlite3"
    sp_path = tmp_path / "cfg" / "trader_settings.json"
    TraderSettings(quant_generation="gen_2").save(sp_path)

    hub = EvolutionHub(hub_dir)
    b1 = {
        "batch_id": "rand-hist-batch-1",
        "created_at_utc": "2026-11-22 08:00:00 UTC",
        "generation_id": "gen_2",
        "leverage_mode": "dynamic",
        "max_leverage": 10,
        "summary": {
            "coins_sampled": 2,
            "total_cases": 2,
            "traded_cases": 2,
            "win_rate": 0.5,
            "avg_r": 0.15,
            "mainstream_avg_r": 0.15,
            "smart_exit_verdicts": {"SMART_SAVED_PROFIT": 1},
            "leverage_mode": "dynamic",
            "max_leverage": 10,
            "avg_used_leverage": 5.0,
            "liq_count": 0,
        },
        "module_counts": {"MATCHED": 1, "STRATEGY_LOGIC": 1},
        "cases": [
            {
                "case_id": "c1",
                "symbol": "BTCUSDT",
                "tier": "TIER1_MAINSTREAM",
                "tier_cn": "主力主流",
                "cut_time_utc": "2026-05-01 00:00",
                "regime_at_t": "TREND",
                "predicted_direction": "LONG",
                "predicted_change_pct": 1.2,
                "final_decision": "LONG",
                "lead_strategy_id": "STR004_TREND_PULLBACK_5M_RESEARCH",
                "dynamic_switches": 1,
                "trade_mfe_r": 1.4,
                "trade_mae_r": -0.3,
                "net_r": 1.1,
                "net_pnl_usdt": 11.0,
                "actual_change_pct": 1.5,
                "exit_reason": "TRAILING_TP",
                "upgrade_module": "MATCHED",
                "diagnosis_cn": "锁定盈利",
                "exit_mode": "SMART_ADAPTIVE",
                "smart_exit_verdict": "SMART_SAVED_PROFIT",
                "leverage_mode": "dynamic",
                "max_leverage": 10,
                "used_leverage": 6,
                "leverage_verdict": "LEV_EFFICIENT_WIN",
            },
            {
                "case_id": "c2",
                "symbol": "ETHUSDT",
                "tier": "TIER1_MAINSTREAM",
                "tier_cn": "主力主流",
                "cut_time_utc": "2026-05-02 00:00",
                "regime_at_t": "RANGE",
                "predicted_direction": "SHORT",
                "predicted_change_pct": -0.8,
                "final_decision": "SHORT",
                "lead_strategy_id": "STR016_RANGE_EDGE",
                "dynamic_switches": 0,
                "trade_mfe_r": 0.2,
                "trade_mae_r": -1.0,
                "net_r": -0.8,
                "net_pnl_usdt": -8.0,
                "actual_change_pct": 1.0,
                "exit_reason": "STOP_LOSS",
                "upgrade_module": "STRATEGY_LOGIC",
                "diagnosis_cn": "逆势止损",
                "exit_mode": "SMART_ADAPTIVE",
                "smart_exit_verdict": "SMART_DIRECT_SL",
                "leverage_mode": "dynamic",
                "max_leverage": 10,
                "used_leverage": 4,
                "leverage_verdict": "LEV_CONTROLLED_LOSS",
            },
        ],
    }
    hub.record_backtest_batch(b1)

    tstore = TraderStore(db_path)
    now_ms = 1_760_100_000_000
    tid1 = tstore.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="BTC-USDT-SWAP",
            side="LONG",
            pos_side="net",
            margin_mode="isolated",
            leverage=5,
            strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
            status="OPEN",
            entry_ord_id="o_h_1",
            qty=Decimal("1"),
            entry_price=Decimal("60000"),
            stop_price=Decimal("59400"),
            take_profit_price=Decimal("61200"),
            opened_ms=now_ms,
            valid_until_ms=now_ms + 300_000,
            hold_ms=3_600_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
            exit_mode="SMART_ADAPTIVE",
        )
    )
    tstore.mark_closed(
        tid1,
        exit_price=Decimal("59400"),
        exit_reason="STOP_LOSS_FILLED",
        realized_pnl=Decimal("-10.0"),
        fee=Decimal("-0.3"),
        closed_ms=now_ms + 300_000,
    )
    hub.collect_okx_losses_from_store(tstore, mode="demo")

    app = QApplication.instance() or QApplication([])
    sl = SelectorLabPage(hub_dir=hub_dir, db_path=db_path, settings_path=sp_path)
    uh = sl.upgrade_hub
    bp = BatchPage(runs_dir=tmp_path / "runs", hub_dir=hub_dir, store_dir=tmp_path / "store", db_path=db_path)

    # 1. Pure-text tab titles (no emoji symbols) & 6 sub-tabs + KPI 4/hist tiles
    forbidden_emojis = tuple("📋🎯📉⚖️⚡📚🧬📊📦🚀🧭")
    assert uh.sub_tabs.count() == 6
    for i in range(uh.sub_tabs.count()):
        assert not any(ch in uh.sub_tabs.tabText(i) for ch in forbidden_emojis)
    for i in range(sl.mode_tabs.count()):
        assert not any(ch in sl.mode_tabs.tabText(i) for ch in forbidden_emojis)
    for i in range(bp.tabs.count()):
        assert not any(ch in bp.tabs.tabText(i) for ch in forbidden_emojis)
    assert hasattr(uh, "kv_src4")
    assert hasattr(uh, "kv_hist")

    # Before upgrade: collected & pending upgrade (blue checkmarks)
    assert uh.tbl_backtest_cases.rowCount() == 2
    assert "✓ 已收集(待升级)" in uh.tbl_backtest_cases.item(0, 0).text()
    assert uh.tbl_okx_records.rowCount() == 1
    assert "✓ 已收集(待升级)" in uh.tbl_okx_records.item(0, 0).text()
    assert "✓ 已收集(待升级)" in bp.summary.text()
    assert "✓ 已收集(待升级)" in bp.table.item(0, 11).text()
    c_before = uh.tbl_backtest_cases.item(0, 0).foreground().color().name()

    # 2. Evolve -> writes evolution_history.json, flips checkmarks green ✓ 已升级(Gen-3), keeps workspace populated until refresh
    res_up = uh.one_click_collect_evolve_and_summon()
    assert res_up["evolved"] is True
    assert res_up["generation_id"] == "gen_3"
    hist = hub.load_evolution_history()
    assert len(hist) == 1
    assert hist[0]["new_gen_id"] == "gen_3"
    assert hist[0]["new_backtest_batches"] == 1
    assert hist[0]["new_backtest_cases"] == 2
    assert hist[0]["new_okx_trades"] == 1
    assert hist[0]["archived_at_local"]
    assert len(hist[0]["strategy_board_snapshot"]) >= 2

    assert uh.tbl_iter_history.rowCount() == 1
    assert "Gen-3" in uh.tbl_iter_history.item(0, 0).text()
    assert "✓ 已升级(Gen-3)" in uh.tbl_backtest_cases.item(0, 0).text()
    assert "✓ 已升级(Gen-3)" in uh.tbl_okx_records.item(0, 0).text()
    c_after = uh.tbl_backtest_cases.item(0, 0).foreground().color().name()
    assert c_before != c_after

    # BatchPage reflects green UPGRADED status after reload
    bp.reload_batches()
    assert "✓ 已升级(Gen-3)" in bp.lbl_batch_upgrade_status.text()
    assert "✓ 已升级(Gen-3)" in bp.summary.text()
    assert "✓ 已升级(Gen-3)" in bp.table.item(0, 11).text()

    # AutoTraderPage.tbl_history preserves 11 columns AND embeds green ✓ 已升级(Gen-3) alongside 止损触发平仓
    at = AutoTraderPage(settings_path=sp_path)
    assert at.tbl_history.columnCount() == 11
    closed_row = tstore.recent_closed_trades("demo", limit=10)[0]
    snap = EngineSnapshot(
        running=False,
        mode="demo",
        connected=True,
        pos_mode="net_mode",
        equity_usdt=Decimal("10000"),
        avail_usdt=Decimal("9000"),
        today_pnl_usdt=Decimal("-10"),
        consec_losses=1,
        universe=["BTC-USDT-SWAP"],
        positions=[],
        open_orders=[],
        algo_orders=[],
        managed_trades=[],
        closed_trades=[closed_row],
        latest_scans={},
        updated_at="15:30:00",
        error="",
    )
    at._apply_snapshot(snap)
    col8_txt = at.tbl_history.item(0, 8).text()
    assert "止损触发平仓" in col8_txt
    assert "✓ 已升级(Gen-3)" in col8_txt
    at._ui_timer.stop()
    at._live_poll_timer.stop()
    at.close()
    at.deleteLater()

    # 3. Click 「刷新工作区」 -> empties active workspace tables, preserves 「收集迭代历史」 & cumulative scoreboard snapshots!
    clr = uh.refresh_and_clear_workspace()
    assert clr["cleared_batches"] == 1
    assert clr["cleared_okx"] == 1
    assert uh.tbl_backtest_cases.rowCount() == 0
    assert uh.tbl_okx_records.rowCount() == 0
    assert uh.tbl_strat_board.rowCount() == 0
    assert uh.tbl_iter_history.rowCount() == 1

    # Switch scoreboard scope to cumulative or archived Gen-3 snapshot -> history strategies appear cleanly
    idx_cum = uh.cb_board_scope.findData("cumulative")
    assert idx_cum >= 0
    uh.cb_board_scope.setCurrentIndex(idx_cum)
    assert uh.tbl_strat_board.rowCount() >= 2

    idx_snap = uh.cb_board_scope.findData(f"hist:{hist[0]['history_id']}")
    assert idx_snap >= 0
    uh.cb_board_scope.setCurrentIndex(idx_snap)
    assert uh.tbl_strat_board.rowCount() >= 2
    assert "✓ 已按Gen-3" in uh.tbl_strat_board.item(0, 7).text()

    # Switch workspace scope back, add 1 brand-new batch -> ONLY new batch appears as ✓ 已收集(待升级), evolve Gen-4 records round 2!
    uh.cb_board_scope.setCurrentIndex(0)
    b2 = dict(b1, batch_id="rand-hist-batch-2", created_at_utc="2026-11-22 09:00:00 UTC", cases=b1["cases"][:1])
    hub.record_backtest_batch(b2)
    uh.refresh_all()
    assert uh.tbl_backtest_cases.rowCount() == 1
    assert "✓ 已收集(待升级)" in uh.tbl_backtest_cases.item(0, 0).text()

    res_up2 = uh.one_click_collect_evolve_and_summon()
    assert res_up2["evolved"] is True
    assert res_up2["generation_id"] == "gen_4"
    hist2 = hub.load_evolution_history()
    assert len(hist2) == 2
    assert hist2[0]["new_gen_id"] == "gen_4"
    assert hist2[0]["new_backtest_batches"] == 1
    assert hist2[0]["new_backtest_cases"] == 1
    assert hist2[0]["total_backtest_batches"] == 2
    assert hist2[0]["total_backtest_cases"] == 3
    assert "✓ 已升级(Gen-4)" in uh.tbl_backtest_cases.item(0, 0).text()

    # Verify ensure_history_backfilled synthesizes archive when evolution_history.json is absent on legacy gen_3+
    hub.history_path.unlink()
    backfilled = hub.ensure_history_backfilled()
    assert len(backfilled) >= 1

    bp.close()
    bp.deleteLater()
    sl.close()
    sl.deleteLater()
    app.processEvents()
