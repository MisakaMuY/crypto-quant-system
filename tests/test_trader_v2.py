"""Unit & smoke tests for v2 trader engine and overhauled desktop UI."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from trader.config import TraderSettings
from trader.risk import InstrumentSpec, size_and_check
from trader.store import ManagedTrade, TraderStore
from trader.strategy_runner import STRATEGY_REGISTRY, evaluate_symbol
from validation_core.contracts import Bar, FrozenPlan


def _sample_spec() -> InstrumentSpec:
    return InstrumentSpec(
        inst_id="BTC-USDT-SWAP",
        ct_val=Decimal("0.01"),
        ct_mult=Decimal("1"),
        lot_sz=Decimal("0.01"),
        min_sz=Decimal("0.01"),
        tick_sz=Decimal("0.1"),
    )


def _sample_plan(side: str = "LONG", entry: str = "60000", stop: str = "59400") -> FrozenPlan:
    return FrozenPlan(
        case_id="c1",
        manifest_hash="0" * 64,
        strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
        strategy_version="0.1.0",
        parameter_set_id="0" * 64,
        known_at_ms=300_000,
        mode="IMMEDIATE",
        decision=side,
        reason_codes=("TEST",),
        valid_until_ms=600_000,
        hold_ms=3_600_000,
        entry_limit=Decimal(entry),
        stop_price=Decimal(stop),
        stop_reference="MARK",
        target_r=Decimal("2.0"),
        trigger=None,
        trigger_price=None,
    )


def test_settings_roundtrip(tmp_path: Path) -> None:
    p = tmp_path / "settings.json"
    s = TraderSettings(margin_mode="cross", leverage=10, sizing_mode="fixed_usdt", fixed_margin_usdt=50.0)
    s.save(p)
    loaded = TraderSettings.load(p)
    assert loaded.margin_mode == "cross"
    assert loaded.leverage == 10
    assert loaded.sizing_mode == "fixed_usdt"
    assert loaded.fixed_margin_usdt == 50.0


def test_risk_sizing_risk_pct_and_fixed_usdt() -> None:
    spec = _sample_spec()
    plan = _sample_plan("LONG", "60000", "59400")

    # Risk 1% of 10,000 USDT = 100 USDT; stop distance = 600 + 60 fee = 660 * 0.01 = 6.6/ct -> ~15.15 cts
    s1 = TraderSettings(leverage=5, sizing_mode="risk_pct", risk_pct=1.0, order_type="limit")
    r1 = size_and_check(
        plan=plan,
        spec=spec,
        settings=s1,
        equity_usdt=Decimal("10000"),
        avail_usdt=Decimal("10000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
    )
    assert r1.allowed and r1.order is not None
    assert r1.order.qty >= Decimal("10")
    assert r1.order.stop_price == Decimal("59400.0")
    assert r1.order.take_profit_price == Decimal("61200.0")

    # Fixed margin 100 USDT at 3x = 300 USDT notional -> 300 / 600 = 0.50 contracts
    s2 = TraderSettings(leverage=3, sizing_mode="fixed_usdt", fixed_margin_usdt=100.0, order_type="market")
    r2 = size_and_check(
        plan=plan,
        spec=spec,
        settings=s2,
        equity_usdt=Decimal("1000"),
        avail_usdt=Decimal("1000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
    )
    assert r2.allowed and r2.order is not None
    assert r2.order.qty == Decimal("0.50")


def test_adaptive_exit_and_trailing_protection(tmp_path: Path) -> None:
    import numpy as np

    from strategies_v2.base import MarketContext
    from strategies_v2.chan import ChanAnalysis
    from trader.adaptive_exit import calibrate_adaptive_exit, evaluate_trailing_protection
    from trader.adaptive_selector import CoinQuantProfile

    spec = _sample_spec()
    settings = TraderSettings(
        enable_adaptive_exit=True,
        min_fee_multiple=4.0,
        enable_breakeven=True,
        breakeven_trigger_r=0.8,
        enable_trailing_tp=True,
        trailing_trigger_r=1.1,
    )
    # Build synthetic 120-bar wave (~1.5% swings)
    n = 120
    t = np.arange(n, dtype=np.float64)
    close = 60000.0 + 500.0 * np.sin(t / 4.0)
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    high = np.maximum(open_, close) + 120.0
    low = np.minimum(open_, close) - 120.0
    ctx = MarketContext(
        inst_id="BTC-USDT-SWAP",
        ts_ms=np.arange(1, n + 1, dtype=np.int64) * 300_000,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=np.full(n, 100.0),
    )
    empty_chan = ChanAnalysis(0, (), (), (), 0, None, "NONE", "NONE", "NONE", "")
    range_prof = CoinQuantProfile(
        "BTC-USDT-SWAP", 60000.0, 0.18, 0.78, 16.0, 0.4, 40.0, False, 1.0, 0.0, empty_chan, "RANGE", ""
    )
    trend_prof = CoinQuantProfile(
        "BTC-USDT-SWAP", 60000.0, 0.70, 1.25, 34.0, 0.4, 70.0, False, 1.0, 0.0, empty_chan, "TREND", ""
    )

    plan_normal = _sample_plan("LONG", "60000", "59400")  # 1.0% stop
    cal_range = calibrate_adaptive_exit(
        plan=plan_normal, profile=range_prof, ctx=ctx, spec=spec, settings=settings, mark_price=Decimal("60000")
    )
    cal_trend = calibrate_adaptive_exit(
        plan=plan_normal, profile=trend_prof, ctx=ctx, spec=spec, settings=settings, mark_price=Decimal("60000")
    )
    assert cal_range.fee_floor_ok and cal_trend.fee_floor_ok
    assert cal_range.target_r < cal_trend.target_r  # Range tightens TP vs Trend
    assert cal_range.trail_atr_mult < cal_trend.trail_atr_mult

    # Tiny 0.05% stop fails fee-floor check (expected gain too narrow vs OKX taker fee)
    plan_tiny = _sample_plan("LONG", "60000", "59970")
    cal_tiny = calibrate_adaptive_exit(
        plan=plan_tiny, profile=range_prof, ctx=ctx, spec=spec, settings=settings, mark_price=Decimal("60000")
    )
    assert not cal_tiny.fee_floor_ok
    assert "FEE_FLOOR_TOO_NARROW" in cal_tiny.reason

    # Breakeven + Trailing lifecycle on LONG (entry=60000, stop=59400 -> 1R=600)
    # 1. Hit +0.9R (60540) -> breakeven arms above entry+fee (~60120)
    td1 = evaluate_trailing_protection(
        side="LONG",
        entry_price=Decimal("60000"),
        stop_price=Decimal("59400"),
        mark_price=Decimal("60540"),
        peak_price=Decimal("60000"),
        current_trail_stop=None,
        breakeven_armed=False,
        atr_val=250.0,
        trail_atr_mult=0.8,
        settings=settings,
    )
    assert td1.breakeven_armed and td1.newly_armed_breakeven
    assert td1.trail_stop_price is not None and td1.trail_stop_price > Decimal("60000")
    assert not td1.should_close

    # 2. Surge to +1.6R (60960) -> trailing line ratchets higher (~60760)
    td2 = evaluate_trailing_protection(
        side="LONG",
        entry_price=Decimal("60000"),
        stop_price=Decimal("59400"),
        mark_price=Decimal("60960"),
        peak_price=td1.peak_price,
        current_trail_stop=td1.trail_stop_price,
        breakeven_armed=td1.breakeven_armed,
        atr_val=250.0,
        trail_atr_mult=0.8,
        settings=settings,
    )
    assert td2.trail_stop_price is not None and td2.trail_stop_price > td1.trail_stop_price
    assert not td2.should_close

    # 3. Pull back below trailing line (60700) -> triggers EXIT_TRAILING_TP locking +1.17R profit!
    td3 = evaluate_trailing_protection(
        side="LONG",
        entry_price=Decimal("60000"),
        stop_price=Decimal("59400"),
        mark_price=Decimal("60700"),
        peak_price=td2.peak_price,
        current_trail_stop=td2.trail_stop_price,
        breakeven_armed=td2.breakeven_armed,
        atr_val=250.0,
        trail_atr_mult=0.8,
        settings=settings,
    )
    assert td3.should_close
    assert "EXIT_TRAILING_TP" in td3.close_reason

    # SQLite trailing state persistence roundtrip
    store = TraderStore(tmp_path / "trail.sqlite3")
    tid = store.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="BTC-USDT-SWAP",
            side="LONG",
            pos_side="net",
            margin_mode="isolated",
            leverage=10,
            strategy_id="TEST",
            status="OPEN",
            entry_ord_id="o1",
            qty=Decimal("1"),
            entry_price=Decimal("60000"),
            stop_price=Decimal("59400"),
            take_profit_price=Decimal("61000"),
            opened_ms=1000,
            valid_until_ms=5000,
            hold_ms=60_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
            peak_price=Decimal("60000"),
            trail_stop_price=None,
            breakeven_armed=False,
            trail_atr_mult=0.8,
        )
    )
    store.update_trailing_state(
        tid, peak_price=Decimal("60960"), trail_stop_price=Decimal("60760"), breakeven_armed=True
    )
    reloaded = store.active_trades("demo")[0]
    assert reloaded.peak_price == Decimal("60960")
    assert reloaded.trail_stop_price == Decimal("60760")
    assert reloaded.breakeven_armed is True
    assert reloaded.trail_atr_mult == 0.8


def test_auto_leverage_scaling_for_wide_stop() -> None:
    spec = _sample_spec()
    # 8% wide stop at 100x would exceed isolated liquidation (0.9%) -> auto steps down to 10x
    plan = _sample_plan("LONG", "60000", "55200")
    s_auto = TraderSettings(leverage=100, check_sl_before_liq=True, auto_adjust_leverage=True)
    r_auto = size_and_check(
        plan=plan,
        spec=spec,
        settings=s_auto,
        equity_usdt=Decimal("5000"),
        avail_usdt=Decimal("5000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
    )
    assert r_auto.allowed and r_auto.order is not None
    assert r_auto.order.leverage == 10
    assert r_auto.order.leverage_adjusted_from == 100

    # When auto_adjust_leverage=False, still blocks cleanly
    s_strict = TraderSettings(leverage=100, check_sl_before_liq=True, auto_adjust_leverage=False)
    r_strict = size_and_check(
        plan=plan,
        spec=spec,
        settings=s_strict,
        equity_usdt=Decimal("5000"),
        avail_usdt=Decimal("5000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
    )
    assert not r_strict.allowed
    assert "STOP_BEYOND_APPROX_LIQ" in r_strict.reason


def test_optional_circuit_toggles() -> None:
    spec = _sample_spec()
    plan = _sample_plan()

    # Off by default -> allowed even with 10% daily loss & 8 consecutive losses
    s_off = TraderSettings(daily_loss_stop_enabled=False, consec_loss_stop_enabled=False)
    r_off = size_and_check(
        plan=plan,
        spec=spec,
        settings=s_off,
        equity_usdt=Decimal("5000"),
        avail_usdt=Decimal("5000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
        daily_loss_pct=Decimal("10"),
        consec_losses=8,
    )
    assert r_off.allowed

    # Enabled -> blocks cleanly with clear reason
    s_on = TraderSettings(daily_loss_stop_enabled=True, daily_loss_limit_pct=3.0)
    r_on = size_and_check(
        plan=plan,
        spec=spec,
        settings=s_on,
        equity_usdt=Decimal("5000"),
        avail_usdt=Decimal("5000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
        daily_loss_pct=Decimal("3.5"),
        consec_losses=0,
    )
    assert not r_on.allowed
    assert "DAILY_LOSS_STOP" in r_on.reason


def test_store_lifecycle_and_csv(tmp_path: Path) -> None:
    store = TraderStore(tmp_path / "test.sqlite3")
    tid = store.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="ETH-USDT-SWAP",
            side="LONG",
            pos_side="net",
            margin_mode="isolated",
            leverage=3,
            strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
            status="PENDING_ENTRY",
            entry_ord_id="ord123",
            qty=Decimal("1"),
            entry_price=Decimal("2000"),
            stop_price=Decimal("1960"),
            take_profit_price=Decimal("2080"),
            opened_ms=1000,
            valid_until_ms=5000,
            hold_ms=60_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
        )
    )
    assert len(store.active_trades("demo")) == 1
    store.mark_open(tid, Decimal("2001"), Decimal("1"), 2000)
    store.mark_closed(
        tid,
        exit_price=Decimal("2050"),
        exit_reason="TAKE_PROFIT",
        realized_pnl=Decimal("4.9"),
        fee=Decimal("-0.1"),
    )
    assert len(store.active_trades("demo")) == 0
    closed = store.recent_closed_trades("demo")
    assert len(closed) == 1
    assert closed[0].realized_pnl == Decimal("4.9")
    assert (tmp_path / "trades.csv").exists()


def test_strategy_runner_synthetic_bars() -> None:
    assert len(STRATEGY_REGISTRY) == 7
    bars = []
    start = 1_700_000_100_000 - (1_700_000_100_000 % 300_000)
    price = Decimal("100")
    for i in range(100):
        t0 = start + i * 300_000
        t1 = t0 + 300_000
        o = price
        c = price + Decimal("0.2")
        bars.append(
            Bar(
                start_ms=t0,
                end_ms=t1,
                open=o,
                high=c + Decimal("0.1"),
                low=o - Decimal("0.1"),
                close=c,
                volume=Decimal("500"),
                available_at_ms=t1,
            )
        )
        price = c
    outcome = evaluate_symbol(
        inst_id="BTC-USDT-SWAP",
        bars_5m=tuple(bars),
        enabled_strategies=[
            "STR004_TREND_PULLBACK_5M_RESEARCH",
            "STR023_NR7_BREAKOUT_5M_RESEARCH",
            "STR036_SHORT_HORIZON_5M_RESEARCH",
        ],
    )
    assert outcome.regime in {"TREND", "RANGE", "TRANSITION"}
    assert len(outcome.per_strategy) == 3


def test_chan_theory_and_adaptive_selector() -> None:
    import numpy as np

    from strategies_v2.base import MarketContext
    from strategies_v2.chan import analyze_chan
    from strategies_v2.registry import ALL_STRATEGIES_V2, fast_strategies_v2
    from trader.adaptive_selector import select_for_coin

    assert len(ALL_STRATEGIES_V2) == 31
    assert len(fast_strategies_v2()) == 29

    # Build a synthetic multi-swing 260-bar series (trend + oscillation waves -> produces fractals, strokes, hub)
    n = 260
    t = np.arange(n, dtype=np.float64)
    close = 100.0 + 0.05 * t + 3.0 * np.sin(t / 4.5) + 0.8 * np.cos(t / 2.3)
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    high = np.maximum(open_, close) + 0.4
    low = np.minimum(open_, close) - 0.4
    vol = np.full(n, 1000.0, dtype=np.float64)
    ts = (1_700_000_100_000 - (1_700_000_100_000 % 300_000)) + np.arange(1, n + 1, dtype=np.int64) * 300_000

    ctx = MarketContext(
        inst_id="SOL-USDT-SWAP",
        ts_ms=ts,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=vol,
        funding_rate=0.0001,
    )
    ch = analyze_chan(ctx)
    assert len(ch.fractals) >= 4
    assert len(ch.strokes) >= 3
    assert ch.latest_zhongshu is not None

    report = select_for_coin(ctx, top_k=3, lookback_bars=140)
    assert len(report.selected_strategies) == 3
    assert len(report.all_scores) == 29
    assert report.profile.primary_regime in {"TREND", "RANGE", "SQUEEZE", "CROWDED_FUNDING", "TRANSITION"}
    assert report.consensus_side in {"LONG", "SHORT", "NO_TRADE"}

    # Dynamic Top-K (top_k=0) adapts count cleanly to 0..8 and supports fast intermediate refresh
    from trader.adaptive_selector import evaluate_selected_only, needs_immediate_rescan

    dyn_report = select_for_coin(ctx, top_k=0, lookback_bars=140)
    assert 0 <= len(dyn_report.selected_strategies) <= 8
    fast_report = evaluate_selected_only(ctx, dyn_report)
    assert len(fast_report.selected_strategies) == len(dyn_report.selected_strategies)
    # Regime shift triggers immediate rescan
    shifted = dyn_report.profile.__class__(**{**dyn_report.profile.__dict__, "primary_regime": "CROWDED_FUNDING"})
    if dyn_report.profile.primary_regime != "CROWDED_FUNDING":
        assert needs_immediate_rescan(dyn_report.profile, shifted, ctx) is not None


def test_v2_main_window_smoke() -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.main_window import MainWindow
    from app.pages import PAGES

    app = QApplication.instance() or QApplication([])
    assert [p.key for p in PAGES] == [
        "auto_trader",
        "selector_lab",
        "okx_trade",
        "batch",
        "research",
        "data",
    ]
    win = MainWindow(lazy_pages=False)
    assert win.stack.count() == 6
    assert win.title_bar.sidebar_toggle is win.sidebar_toggle
    assert len(win.title_bar.top_nav_buttons) == 6
    # Collapse & expand sidebar completely (no dead strip)
    win.sidebar_toggle.click()
    assert win.sidebar_collapsed and win.sidebar.isHidden() and win.nav.isHidden()
    win.sidebar_toggle.click()
    assert not win.sidebar_collapsed and not win.sidebar.isHidden()
    # Top bar quick navigation + back/forward history
    win.title_bar.top_nav_buttons[2].click()
    assert win.stack.currentIndex() == 2
    assert win.title_bar.btn_back.isEnabled()
    win.navigate_back()
    assert win.stack.currentIndex() == 0
    assert win.title_bar.btn_fwd.isEnabled()
    win.navigate_forward()
    assert win.stack.currentIndex() == 2
    win.close()
    app.processEvents()


def test_auto_trader_button_status_labels(tmp_path: Path, monkeypatch) -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.pages.auto_trader import AutoTraderPage

    app = QApplication.instance() or QApplication([])
    settings_path = tmp_path / "trader_settings.json"

    # 1. Unsaved initial state -> shows "保存并应用设置"
    page = AutoTraderPage(settings_path=settings_path)
    assert page.btn_save.text() == "保存并应用设置"
    assert page.btn_save.property("saved") == "false"
    assert page.btn_start.text() == "▶ 启动自动交易"
    assert page.btn_start.isEnabled()
    assert page.btn_start.property("state") == "idle"
    assert not page.btn_stop.isEnabled()

    # 2. Save settings -> shows "✓ 已设置好"
    assert page._save_settings_from_ui() is True
    assert settings_path.exists()
    assert page.btn_save.text() == "✓ 已设置好"
    assert page.btn_save.property("saved") == "true"

    # 3. Modify any setting -> reverts to "保存并应用设置"
    original_leverage = page.sp_leverage.value()
    page.sp_leverage.setValue(original_leverage + 2)
    assert page.btn_save.text() == "保存并应用设置"
    assert page.btn_save.property("saved") == "false"

    # 4. Revert back to saved value -> back to "✓ 已设置好"
    page.sp_leverage.setValue(original_leverage)
    assert page.btn_save.text() == "✓ 已设置好"
    assert page.btn_save.property("saved") == "true"

    # 5. Modify and save -> "✓ 已设置好"
    page.sp_leverage.setValue(original_leverage + 3)
    assert page.btn_save.text() == "保存并应用设置"
    assert page._save_settings_from_ui() is True
    assert page.btn_save.text() == "✓ 已设置好"

    # 6. Start / Running / Stop button transitions
    running_state = {"value": False}
    monkeypatch.setattr(type(page.engine), "running", property(lambda self: running_state["value"]))

    page._starting = True
    page._sync_running_buttons()
    assert page.btn_start.text() == "启动中..."
    assert not page.btn_start.isEnabled()
    assert page.btn_start.property("state") == "starting"

    running_state["value"] = True
    page._sync_running_buttons()
    assert page.btn_start.text() == "✓ 已启动"
    assert not page.btn_start.isEnabled()
    assert page.btn_start.property("state") == "running"
    assert page.btn_stop.isEnabled()

    running_state["value"] = False
    page._sync_running_buttons()
    assert page.btn_start.text() == "▶ 启动自动交易"
    assert page.btn_start.isEnabled()
    assert page.btn_start.property("state") == "idle"
    assert not page.btn_stop.isEnabled()

    page._ui_timer.stop()
    page.close()
    page.deleteLater()

    # 7. Reloading existing saved settings -> starts as "✓ 已设置好"
    page2 = AutoTraderPage(settings_path=settings_path)
    page2.resize(1200, 760)
    page2.show()
    app.processEvents()
    assert page2.btn_save.text() == "✓ 已设置好"
    assert page2.btn_save.property("saved") == "true"
    assert page2.left_scroll.horizontalScrollBar().maximum() == 0
    page2._ui_timer.stop()
    page2.close()
    page2.deleteLater()
    app.processEvents()


def test_auto_trader_sl_tp_labels_and_pnl(tmp_path: Path) -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.pages.auto_trader import AutoTraderPage
    from trader.engine import EngineSnapshot

    app = QApplication.instance() or QApplication([])
    page = AutoTraderPage(settings_path=tmp_path / "settings.json")

    snap = EngineSnapshot(
        running=True,
        mode="demo",
        connected=True,
        pos_mode="net_mode",
        equity_usdt=Decimal("10000"),
        avail_usdt=Decimal("8000"),
        today_pnl_usdt=Decimal("12.5"),
        consec_losses=0,
        universe=["BTC-USDT-SWAP"],
        positions=[
            {
                "instId": "BTC-USDT-SWAP",
                "side": "SHORT",
                "posSide": "net",
                "mgnMode": "cross",
                "qty": Decimal("20.94"),
                "avgPx": Decimal("62000"),
                "markPx": Decimal("61800"),
                "liqPx": Decimal("75000"),
                "upl": Decimal("41.88"),
                "uplRatio": Decimal("0.05"),
                "lever": "100",
                "margin": Decimal("130"),
                "ctValMult": Decimal("0.01"),
                "cTime": 0,
            }
        ],
        open_orders=[],
        algo_orders=[
            {
                "instId": "BTC-USDT-SWAP",
                "side": "buy",
                "slTriggerPx": "62490.34",
                "tpTriggerPx": "61525.92",
                "sz": "20.94",
                "state": "live",
                "algoId": "4116102418742550528",
            }
        ],
        managed_trades=[],
        closed_trades=[],
        latest_scans={},
        updated_at="2026-11-20 19:00:00 UTC",
    )
    page._apply_snapshot(snap)

    assert page.tbl_algos.rowCount() == 1
    assert "止盈+止损" in page.tbl_algos.item(0, 1).text()
    assert "平空(buy)" in page.tbl_algos.item(0, 1).text()

    sl_cell = page.tbl_algos.item(0, 2).text()
    tp_cell = page.tbl_algos.item(0, 3).text()
    assert sl_cell.startswith("止损 62490.34")
    assert "-102.68U" in sl_cell
    assert "-0.79%" in sl_cell
    assert tp_cell.startswith("止盈 61525.92")
    assert "+99.27U" in tp_cell
    assert "+0.76%" in tp_cell

    pos_sl_tp = page.tbl_positions.item(0, 9).text()
    assert "止盈 61525.92" in pos_sl_tp
    assert "止损 62490.34" in pos_sl_tp

    page._ui_timer.stop()
    page.close()
    page.deleteLater()
    app.processEvents()


def test_okx_trade_live_chart_and_indicators() -> None:
    import math
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.pages.okx_trade import MAIN_INDICATORS, SUB_INDICATORS, OkxTradePage

    app = QApplication.instance() or QApplication([])
    page = OkxTradePage()

    for key, _, _ in MAIN_INDICATORS:
        assert key in page.main_ind_checks
    for key, _, _ in SUB_INDICATORS:
        assert key in page.sub_ind_checks
    assert page.chk_realtime.isChecked()

    bars = []
    start = 1_700_000_100_000
    for i in range(120):
        t0 = start + i * 300_000
        t1 = t0 + 300_000
        base = 60000.0 + i * 12.0 + 400.0 * math.sin(i / 5.0)
        o = Decimal(f"{base:.2f}")
        c = Decimal(f"{base + 35.0 * math.cos(i / 3.0):.2f}")
        hi = max(o, c) + Decimal("45.00")
        lo = min(o, c) - Decimal("45.00")
        bars.append(
            Bar(
                start_ms=t0,
                end_ms=t1,
                open=o,
                high=hi,
                low=lo,
                close=c,
                volume=Decimal(str(100 + (i % 17) * 25)),
                available_at_ms=t1 if i < 119 else None,
            )
        )

    page.chart.set_data(
        "BTC-USDT-SWAP",
        "5m",
        bars,
        funding_rate=0.0001,
        last_price=float(bars[-1].close),
        mark_price=float(bars[-1].close),
        position_lines=[
            {"label": "空仓均价", "price": float(bars[-1].close) + 100, "color": "#38bdf8"},
            {"label": "止盈 TP", "price": float(bars[-1].close) - 250, "color": "#3bd198"},
            {"label": "止损 SL", "price": float(bars[-1].close) + 300, "color": "#f06565"},
        ],
    )
    page._update_quant_strip()
    assert page.chart.indicators is not None
    assert "ATR(14):" in page.q_atr.text()
    assert "RSI(14):" in page.q_rsi.text()

    # Enable EVERY indicator and render via offscreen QPainter to verify zero rendering errors
    for chk in page.main_ind_checks.values():
        chk.setChecked(True)
    for chk in page.sub_ind_checks.values():
        chk.setChecked(True)
    page.chart.resize(960, 620)
    pix = page.chart.grab()
    assert not pix.isNull()

    page.close()
    page.deleteLater()
    app.processEvents()


def test_research_page_v2_executable_library(tmp_path: Path) -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.pages.research import ResearchPage
    from strategies_v2.registry import ALL_STRATEGIES_V2

    app = QApplication.instance() or QApplication([])
    settings_path = tmp_path / "trader_settings.json"
    TraderSettings(selection_mode="adaptive", adaptive_top_k=4).save(settings_path)

    page = ResearchPage(settings_path=settings_path)
    assert page.table.rowCount() == len(ALL_STRATEGIES_V2)
    assert "Top-4" in page.kv_mode[1].text()
    assert "策略编号" in page.details.toPlainText()

    # Filter by Chan Theory category
    idx = page.cb_family.findData("缠论")
    assert idx > 0
    page.cb_family.setCurrentIndex(idx)
    assert page.table.rowCount() == 3

    page.close()
    page.deleteLater()
    app.processEvents()


def test_exit_confirm_dialog_choices() -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.tray import ExitConfirmDialog

    app = QApplication.instance() or QApplication([])
    dlg_idle = ExitConfirmDialog(engine_running=False)
    assert dlg_idle.choice == ExitConfirmDialog.ACTION_CANCEL
    dlg_idle.btn_tray.click()
    assert dlg_idle.choice == ExitConfirmDialog.ACTION_TRAY

    dlg_run = ExitConfirmDialog(engine_running=True)
    dlg_run.btn_quit.click()
    assert dlg_run.choice == ExitConfirmDialog.ACTION_QUIT
    dlg_idle.deleteLater()
    dlg_run.deleteLater()
    app.processEvents()


def test_quant_forecast_and_live_tick_rendering(tmp_path: Path) -> None:
    import math
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.observations import ConnectionIndicator
    from app.pages.auto_trader import AutoTraderPage
    from app.pages.okx_trade import OkxTradePage
    from app.quant_forecast import build_quant_forecast

    app = QApplication.instance() or QApplication([])

    # 1. Build 140 realistic bars and verify QuantForecast math + chart rendering
    bars = []
    start = 1_700_000_100_000
    for i in range(140):
        t0 = start + i * 300_000
        t1 = t0 + 300_000
        base = 60000.0 + i * 14.0 + 350.0 * math.sin(i / 5.5)
        o = Decimal(f"{base:.2f}")
        c = Decimal(f"{base + 25.0 * math.cos(i / 3.0):.2f}")
        hi = max(o, c) + Decimal("40.00")
        lo = min(o, c) - Decimal("40.00")
        bars.append(
            Bar(
                start_ms=t0,
                end_ms=t1,
                open=o,
                high=hi,
                low=lo,
                close=c,
                volume=Decimal(str(120 + (i % 13) * 20)),
                available_at_ms=t1 if i < 139 else None,
            )
        )

    fc = build_quant_forecast("BTC-USDT-SWAP", bars, funding_rate=0.0001, top_k=4, in_candidate_pool=True)
    assert fc.in_candidate_pool is True
    assert fc.top_k == 4
    assert len(fc.expected_path) == 18
    assert len(fc.upper_band) == 18
    assert len(fc.lower_band) == 18
    assert all(lo <= ex <= hi for lo, ex, hi in zip(fc.lower_band, fc.expected_path, fc.upper_band, strict=True))

    # 2. OkxTradePage: candidate vs non-candidate Top-K controls + live tick + forecast painting
    settings_path = tmp_path / "trader_settings.json"
    TraderSettings(fixed_symbols=["BTC-USDT-SWAP"], adaptive_top_k=5).save(settings_path)
    trade_page = OkxTradePage(settings_path=settings_path)
    trade_page.cb_symbol.setCurrentText("BTC-USDT-SWAP")
    trade_page._sync_forecast_candidate_controls()
    assert not trade_page.sp_forecast_k.isEnabled()
    assert trade_page.sp_forecast_k.value() == 5

    trade_page.cb_symbol.setCurrentText("DOGE-USDT-SWAP")
    trade_page._sync_forecast_candidate_controls()
    assert trade_page.sp_forecast_k.isEnabled()

    trade_page.chart.set_data("BTC-USDT-SWAP", "5m", bars, funding_rate=0.0001)
    trade_page.chart.apply_live_tick(float(bars[-1].close) + 18.5, funding_rate=0.0001)
    trade_page.chart.set_forecast(fc, enabled=True)
    trade_page.chart.resize(980, 620)
    pix = trade_page.chart.grab()
    assert not pix.isNull()
    trade_page.close()
    trade_page.deleteLater()

    # 3. AutoTraderPage: scan loading spinner & progress overlay when running with 0 rows
    at_page = AutoTraderPage(settings_path=settings_path)
    at_page._starting = True
    at_page._on_scan_progress(3, 12, "评估策略 (3/12) SOL-USDT-SWAP")
    assert at_page.scan_stack.currentIndex() == 1
    assert at_page.scan_big_spinner.is_spinning()
    assert at_page.scan_bar.value() == 3
    at_page._ui_timer.stop()
    at_page.close()
    at_page.deleteLater()

    # 4. ConnectionIndicator: manual refresh button & spinner present
    ind = ConnectionIndicator()
    assert ind.btn_refresh.text() == "↻"
    ind.timer.stop()
    ind.close()
    ind.deleteLater()
    app.processEvents()
