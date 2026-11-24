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
    ]
    win = MainWindow(lazy_pages=False)
    assert win.stack.count() == 4
    assert win.title_bar.sidebar_toggle is win.sidebar_toggle
    assert len(win.title_bar.top_nav_buttons) == 4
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


def test_v207_dialogs_adaptive_batch_and_live_positions(tmp_path: Path) -> None:
    import json
    import math
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.dialogs import DarkModalDialog
    from app.pages.auto_trader import AutoTraderPage
    from app.pages.batch import BatchPage
    from app.quant_forecast import build_quant_forecast
    from trader.engine import EngineSnapshot
    from validation_core.contracts import RunManifest, SourceRef
    from validation_core.plugins import StrategyContext
    from validation_strategies.adaptive_v2 import PARAMETERS as ADAPTIVE_V2_PARAMS
    from validation_strategies.adaptive_v2 import AdaptiveV2Plugin

    app = QApplication.instance() or QApplication([])

    # 1. DarkModalDialog confirm / cancel
    dlg = DarkModalDialog(
        None,
        title="确认市价平仓",
        headline="确定市价平仓 BTC-USDT-SWAP 吗？",
        body="市价单将立即按当前盘口成交。",
        confirm_text="确认平仓",
        cancel_text="取消",
        tone="danger",
        danger_confirm=True,
    )
    dlg._accept_confirmed()
    assert dlg.confirmed is True
    dlg2 = DarkModalDialog(None, title="提示", headline="测试取消", body="测试内容", tone="info")
    dlg2.reject()
    assert dlg2.confirmed is False
    dlg.deleteLater()
    dlg2.deleteLater()

    # 2. AdaptiveV2Plugin + QuantForecast top_k=0 on synthetic 150-bar history
    bars = []
    start = 1_700_000_100_000 - (1_700_000_100_000 % 300_000)
    for i in range(150):
        t0 = start + i * 300_000
        t1 = t0 + 300_000
        base = 50000.0 + i * 18.0 + 240.0 * math.sin(i / 4.5)
        o = Decimal(f"{base:.2f}")
        c = Decimal(f"{base + 22.0 * math.cos(i / 3.0):.2f}")
        bars.append(
            Bar(
                start_ms=t0,
                end_ms=t1,
                open=o,
                high=max(o, c) + Decimal("35.00"),
                low=min(o, c) - Decimal("35.00"),
                close=c,
                volume=Decimal(str(200 + (i % 9) * 25)),
                available_at_ms=t1,
            )
        )

    plugin = AdaptiveV2Plugin()
    manifest = RunManifest(
        run_id="test-adaptive-v2",
        generation=1,
        seed=7,
        symbol="BTCUSDT",
        execution_interval_ms=300_000,
        analysis_interval_ms=300_000,
        front_start_ms=bars[0].start_ms,
        decision_at_ms=bars[-1].end_ms,
        evaluation_end_ms=bars[-1].end_ms + 36 * 300_000,
        split="TRAIN",
        initial_equity=Decimal("10000"),
        code_version="2.0.7",
        simulation_config_hash="0" * 64,
        sources=(SourceRef("TRADE_OHLCV", "synthetic://btc", "1" * 64),),
    )
    ctx = StrategyContext(
        manifest=manifest,
        parameters=dict(ADAPTIVE_V2_PARAMS),
        parameter_set_id="adaptive_v2_default",
        background=(),
    )
    plan = plugin.analyze(tuple(bars), ctx)
    assert plan.decision in {"LONG", "SHORT", "NO_TRADE"}

    fc_dyn = build_quant_forecast("BTC-USDT-SWAP", bars, top_k=0, in_candidate_pool=False)
    assert len(fc_dyn.expected_path) == 18
    assert fc_dyn.top_k >= 1

    # 3. BatchPage includes ADAPTIVE_V2_5M checked by default and supports presets
    bp = BatchPage()
    assert "ADAPTIVE_V2_5M" in bp.strategy_boxes
    assert bp.strategy_boxes["ADAPTIVE_V2_5M"].isChecked() is True
    bp._select_strategy_preset("all")
    assert all(cb.isChecked() for cb in bp.strategy_boxes.values())
    bp._select_strategy_preset("adaptive_only")
    assert bp.strategy_boxes["ADAPTIVE_V2_5M"].isChecked() is True
    assert all(not cb.isChecked() for sid, cb in bp.strategy_boxes.items() if sid != "ADAPTIVE_V2_5M")
    bp.close()
    bp.deleteLater()

    # 4. AutoTraderPage mode-aware strategy selection + real-time WS mark-price position update
    settings_path = tmp_path / "trader_settings.json"
    TraderSettings(selection_mode="adaptive", adaptive_top_k=0).save(settings_path)
    at = AutoTraderPage(settings_path=settings_path)
    assert at.classic_strat_box.isHidden() is True
    assert at.adaptive_info_box.isHidden() is False

    # Switch to classic mode
    idx_classic = at.cb_sel_mode.findData("classic")
    at.cb_sel_mode.setCurrentIndex(idx_classic)
    assert at.classic_strat_box.isHidden() is False
    assert at.adaptive_info_box.isHidden() is True

    # Populate a live position and feed a WebSocket mark-price tick
    pos = {
        "instId": "BTC-USDT-SWAP",
        "side": "LONG",
        "qty": Decimal("10"),
        "posSide": "net",
        "mgnMode": "isolated",
        "avgPx": Decimal("60000"),
        "markPx": Decimal("60000"),
        "liqPx": Decimal("55000"),
        "lever": Decimal("10"),
        "upl": Decimal("0"),
        "uplRatio": Decimal("0"),
        "margin": Decimal("600"),
        "ctValMult": Decimal("0.01"),
    }
    snap = EngineSnapshot(
        running=False,
        mode="demo",
        connected=True,
        pos_mode="net_mode",
        equity_usdt=Decimal("5000"),
        avail_usdt=Decimal("4400"),
        today_pnl_usdt=Decimal("0"),
        consec_losses=0,
        universe=["BTC-USDT-SWAP"],
        positions=[pos],
        open_orders=[],
        algo_orders=[],
        managed_trades=[],
        closed_trades=[],
        latest_scans={},
        updated_at="12:00:00",
    )
    at._apply_snapshot(snap)
    assert at.tbl_positions.rowCount() == 1

    # Simulate WebSocket mark-price rising to 61000 -> +100 USDT unrealized PnL
    ws_payload = json.dumps({"arg": {"channel": "mark-price", "instId": "BTC-USDT-SWAP"}, "data": [{"instId": "BTC-USDT-SWAP", "markPx": "61000"}]})
    at._on_pos_ws_message(ws_payload)
    assert "61000" in at.tbl_positions.item(0, 5).text()
    assert "+100.0000" in at.tbl_positions.item(0, 7).text()
    assert "5,100.00" in at.metric_equity[1].text()

    at._ui_timer.stop()
    at._live_poll_timer.stop()
    at.close()
    at.deleteLater()
    app.processEvents()


def test_okx_trade_1s_timeframe_and_ws_rollover(tmp_path: Path) -> None:
    import json
    import math
    import os
    import time

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from app.pages.okx_trade import OkxTradePage
    from trader.okx_client import TIMEFRAME_TO_BAR

    assert TIMEFRAME_TO_BAR["1s"] == ("1s", 1_000)
    app = QApplication.instance() or QApplication([])

    settings_path = tmp_path / "trader_settings.json"
    TraderSettings().save(settings_path)
    page = OkxTradePage(settings_path=settings_path)
    assert "1s" in page.tf_buttons
    assert page.tf_buttons["1s"].text() == "1秒"

    now_sec_ms = (int(time.time() * 1000) // 1000) * 1000
    bars = []
    for i in range(60):
        t0 = now_sec_ms - (59 - i) * 1_000
        t1 = t0 + 1_000
        base = 56200.0 + i * 0.6 + 6.0 * math.sin(i / 4.0)
        o = Decimal(f"{base:.2f}")
        c = Decimal(f"{base + 0.8 * math.cos(i / 3.0):.2f}")
        bars.append(
            Bar(
                start_ms=t0,
                end_ms=t1,
                open=o,
                high=max(o, c) + Decimal("1.20"),
                low=min(o, c) - Decimal("1.20"),
                close=c,
                volume=Decimal(str(12 + (i % 7) * 5)),
                available_at_ms=t1 if i < 59 else None,
            )
        )

    page._current_tf = "1s"
    page.tf_buttons["1s"].setChecked(True)
    page.cb_symbol.setCurrentText("BTC-USDT-SWAP")
    page.chart.set_data("BTC-USDT-SWAP", "1s", bars, funding_rate=0.0001)

    cd = page.chart._countdown_text()
    assert cd.endswith("s")

    # Same-second update stays 60 bars (in-place smooth update)
    same_ts = bars[-1].start_ms
    page._on_ws_message(
        json.dumps(
            {
                "arg": {"channel": "candle1s", "instId": "BTC-USDT-SWAP"},
                "data": [[str(same_ts), str(bars[-1].open), "56300", "56190", "56255.5", "30", "18.5", "1000", "0"]],
            }
        )
    )
    assert len(page.chart._raw_bars) == 60
    assert float(page.chart._raw_bars[-1].close) == 56255.5

    # Next-second roll adds a new 1s bar
    next_ts = same_ts + 1_000
    page._on_ws_message(
        json.dumps(
            {
                "arg": {"channel": "candle1s", "instId": "BTC-USDT-SWAP"},
                "data": [[str(next_ts), "56255.5", "56260", "56254", "56259.2", "12", "5.2", "300", "0"]],
            }
        )
    )
    assert len(page.chart._raw_bars) == 61
    assert page.chart._raw_bars[-1].start_ms == next_ts

    page.chart.resize(900, 560)
    pix = page.chart.grab()
    assert not pix.isNull()

    page._tick_timer.stop()
    page._meta_timer.stop()
    page.chart._anim_timer.stop()
    page.close()
    page.deleteLater()
    app.processEvents()


def test_v208_poll_interval_1s_and_perf_engine(tmp_path: Path, monkeypatch) -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import numpy as np
    from PySide6.QtWidgets import QApplication

    from app import perf_engine
    from app.main_window import MainWindow
    from app.pages.auto_trader import AutoTraderPage
    from strategies_v2.base import MarketContext
    from trader.adaptive_selector import select_for_coin

    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path))
    monkeypatch.setattr(perf_engine, "_CACHED_PROFILE", None)

    app = QApplication.instance() or QApplication([])

    # 1. Poll interval >= 1 second supported in config & UI
    settings_path = tmp_path / "trader_settings.json"
    TraderSettings(poll_interval_sec=1).save(settings_path)
    at = AutoTraderPage(settings_path=settings_path)
    assert at.sp_poll.minimum() == 1
    assert at.sp_poll.value() == 1
    at._ui_timer.stop()
    at._live_poll_timer.stop()
    at.close()
    at.deleteLater()

    # 2. Adaptive hardware/GPU manager leaves OS headroom across profiles
    hw = perf_engine.detect_hardware()
    assert hw.logical_cores >= 2
    assert hw.total_ram_gb > 0
    _ = perf_engine.sample_system_load(force=True)
    w_eco = perf_engine.recommended_compute_workers("eco")
    w_auto = perf_engine.recommended_compute_workers("auto")
    w_boost = perf_engine.recommended_compute_workers("boost")
    assert 1 <= w_eco <= w_auto <= w_boost < max(3, hw.logical_cores)
    assert 1 <= perf_engine.recommended_io_workers("auto") <= 6
    assert perf_engine.recommended_chart_interval_ms("eco") >= perf_engine.recommended_chart_interval_ms("boost")

    perf_engine.set_profile("boost")
    assert perf_engine.get_profile() == "boost"
    perf_engine.set_profile("auto")
    badge, tip = perf_engine.status_badge_text()
    assert "智能动态" in badge
    assert hw.gpu_name in tip

    # 3. MainWindow integrates title-bar hardware acceleration pill cleanly
    win = MainWindow(start_page="auto_trader", lazy_pages=True)
    assert hasattr(win.title_bar, "perf_btn")
    assert "⚡" in win.title_bar.perf_btn.text()
    win._perf_timer.stop()
    win.tray.exiting = True
    win.close()
    win.deleteLater()

    # 4. Parallel vs sequential select_for_coin parity check
    n = 240
    t = np.arange(n, dtype=np.float64)
    close = 100.0 + 0.04 * t + 2.5 * np.sin(t / 4.2)
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    high = np.maximum(open_, close) + 0.35
    low = np.minimum(open_, close) - 0.35
    vol = np.full(n, 800.0, dtype=np.float64)
    ts = 1_700_000_100_000 + np.arange(1, n + 1, dtype=np.int64) * 300_000
    ctx = MarketContext(
        inst_id="BTC-USDT-SWAP",
        ts_ms=ts,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=vol,
    )
    rep_seq = select_for_coin(ctx, top_k=0, parallel=False)
    rep_par = select_for_coin(ctx, top_k=0, parallel=True)
    assert [r.strategy_id for r in rep_par.selected_strategies] == [
        r.strategy_id for r in rep_seq.selected_strategies
    ]
    assert rep_par.consensus_side == rep_seq.consensus_side
    app.processEvents()


def test_v209_obsidian_themes_settings_and_conditional_form(tmp_path: Path, monkeypatch) -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication, QComboBox

    from app import theme
    from app.main_window import MainWindow
    from app.pages.auto_trader import AutoTraderPage
    from app.settings_dialog import SettingsDialog
    from app.ui_settings import UiSettings, load_ui_settings, save_ui_settings

    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path))
    app = QApplication.instance() or QApplication([])

    # 1. UiSettings roundtrip
    save_ui_settings(
        UiSettings(
            theme_id="obsidian_indigo",
            ui_scale=110,
            start_page="okx_trade",
            default_timeframe="1s",
            skip_demo_confirm=True,
            close_action="tray",
            gpu_chart_enabled=True,
        )
    )
    loaded = load_ui_settings()
    assert loaded.theme_id == "obsidian_indigo"
    assert loaded.ui_scale == 110
    assert loaded.start_page == "okx_trade"
    assert loaded.default_timeframe == "1s"
    assert loaded.skip_demo_confirm is True
    assert loaded.close_action == "tray"

    # 2. Hot-swappable 3 Obsidian themes + dark QPalette + DarkComboBoxDelegate auto-fix
    for tid in ("obsidian_pure", "obsidian_emerald", "obsidian_indigo"):
        theme.apply_theme(app, theme_id=tid, scale=100)
        assert theme.active_theme_id() == tid
        assert app.palette().color(QPalette.ColorRole.Base).lightness() < 40
        assert app.palette().color(QPalette.ColorRole.Window).lightness() < 30

    combo = QComboBox()
    combo.addItems(["市价委托", "限价委托"])
    combo.show()
    app.processEvents()
    assert isinstance(combo.itemDelegate(), theme.DarkComboBoxDelegate)
    combo.close()
    combo.deleteLater()

    # 3. AutoTraderPage hides irrelevant sizing & circuit-breaker inputs dynamically
    at = AutoTraderPage(settings_path=tmp_path / "trader_settings.json")
    at.resize(1100, 760)
    at.show()
    app.processEvents()

    idx_risk = at.cb_sizing.findData("risk_pct")
    idx_fixed = at.cb_sizing.findData("fixed_usdt")
    risk_row = getattr(at, "_row_risk_pct", at.sp_risk_pct)
    fixed_row = getattr(at, "_row_fixed_margin", at.sp_fixed_margin)
    at.cb_sizing.setCurrentIndex(idx_risk)
    assert at._order_form.isRowVisible(risk_row) is True
    assert at._order_form.isRowVisible(fixed_row) is False

    at.cb_sizing.setCurrentIndex(idx_fixed)
    assert at._order_form.isRowVisible(risk_row) is False
    assert at._order_form.isRowVisible(fixed_row) is True

    at.chk_daily_stop.setChecked(False)
    at.chk_consec_stop.setChecked(False)
    assert at.sp_daily_stop.isHidden() is True
    assert at.sp_consec_stop.isHidden() is True
    at.chk_daily_stop.setChecked(True)
    at.chk_consec_stop.setChecked(True)
    assert at.sp_daily_stop.isHidden() is False
    assert at.sp_consec_stop.isHidden() is False

    at._ui_timer.stop()
    at._live_poll_timer.stop()
    at.close()
    at.deleteLater()

    # 4. MainWindow + SettingsDialog + SVG nav icons
    win = MainWindow(start_page="auto_trader", lazy_pages=True)
    assert hasattr(win.title_bar, "settings_btn")
    assert hasattr(win.title_bar, "breadcrumb")
    assert not win.nav.item(0).icon().isNull()

    dlg = SettingsDialog(win, version_text="v2.0.9")
    assert dlg.stack.count() == 5
    dlg.cat_nav.setCurrentRow(4)
    assert dlg.user_guide.tbl_glossary.rowCount() >= 15
    dlg.user_guide.ed_glossary_search.setText("淘汰")
    assert dlg.user_guide.tbl_glossary.rowCount() >= 1
    dlg.user_guide.ed_glossary_search.setText("")
    dlg.cat_nav.setCurrentRow(0)
    dlg.theme_buttons["obsidian_pure"].click()
    assert theme.active_theme_id() == "obsidian_pure"
    dlg.theme_buttons["obsidian_emerald"].click()
    assert theme.active_theme_id() == "obsidian_emerald"
    dlg.close()
    dlg.deleteLater()

    win._perf_timer.stop()
    win.tray.exiting = True
    win.close()
    win.deleteLater()
    theme.apply_theme(app, theme_id="obsidian_emerald", scale=100)
    app.processEvents()



def test_v210_polish_themes_perf_collapse_expand_and_tables(tmp_path: Path, monkeypatch) -> None:
    import os
    from decimal import Decimal

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication, QGroupBox, QPushButton

    from app import perf_engine, theme
    from app.main_window import MainWindow
    from app.pages.auto_trader import AutoTraderPage
    from app.settings_dialog import SettingsDialog
    from trader.engine import EngineSnapshot

    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path))
    app = QApplication.instance() or QApplication([])

    # 1. 5 performance tiers monotonic workers, chart intervals & Chinese labels
    hw = perf_engine.detect_hardware()
    workers = [perf_engine.recommended_compute_workers(p) for p in ("eco", "auto", "boost", "turbo", "max")]
    assert 1 <= workers[0] <= workers[1] <= workers[2] <= workers[3] <= workers[4] <= hw.logical_cores
    assert (
        perf_engine.recommended_chart_interval_ms("eco")
        >= perf_engine.recommended_chart_interval_ms("boost")
        >= perf_engine.recommended_chart_interval_ms("turbo")
        >= perf_engine.recommended_chart_interval_ms("max")
    )
    assert len({perf_engine.profile_label(p) for p in perf_engine.VALID_PROFILES}) == 5

    # 2. Deepened 3 dark themes + 4th alabaster_light theme
    for tid in ("obsidian_pure", "obsidian_emerald", "obsidian_indigo"):
        theme.apply_theme(app, theme_id=tid, scale=100)
        assert app.palette().color(QPalette.ColorRole.Window).lightness() < 15
        assert theme.is_light_theme() is False

    theme.apply_theme(app, theme_id="alabaster_light", scale=100)
    assert theme.is_light_theme() is True
    assert app.palette().color(QPalette.ColorRole.Window).lightness() > 235
    assert app.palette().color(QPalette.ColorRole.WindowText).lightness() < 50
    assert "#TopBar QWidget {" not in theme.compile_stylesheet()

    # 3. SettingsDialog: 4 themes, 5 perf tiers, no button text clipping
    win = MainWindow(start_page="auto_trader", lazy_pages=True)
    dlg = SettingsDialog(win, version_text="v2.0.10")
    assert len(dlg.theme_buttons) == 4
    assert dlg.cb_perf_profile.count() == 5
    dlg.show()
    dlg.cat_nav.setCurrentRow(3)
    app.processEvents()
    for btn in dlg.findChildren(QPushButton):
        if any(k in btn.text() for k in ("Settings", "Runtime", "Logs")):
            assert btn.width() >= btn.fontMetrics().horizontalAdvance(btn.text())
    dlg.close()
    dlg.deleteLater()

    # 4. AutoTraderPage: collapsible left panel, 2-line SL/TP table, fingerprint caching & expand buttons
    at = AutoTraderPage(settings_path=tmp_path / "trader_settings.json")
    assert at.log_box.maximumBlockCount() == 1500
    assert at.tbl_positions.horizontalHeader().stretchLastSection() is False
    assert at.tbl_positions.horizontalHeader().resizeContentsPrecision() == 25
    assert at.tbl_positions.columnWidth(10) <= 100

    assert at.config_collapsed is False
    at.toggle_config_panel(True)
    assert at.config_collapsed is True
    assert at.left_config_container.isHidden() is True
    assert at.collapsed_cfg_strip.isHidden() is False
    at.toggle_config_panel(False)
    assert at.config_collapsed is False
    assert at.left_config_container.isHidden() is False
    assert at.collapsed_cfg_strip.isHidden() is True

    snap = EngineSnapshot(
        running=True,
        mode="demo",
        connected=True,
        pos_mode="net_mode",
        equity_usdt=Decimal("10000"),
        avail_usdt=Decimal("8000"),
        today_pnl_usdt=Decimal("0"),
        consec_losses=0,
        universe=["BTC-USDT-SWAP"],
        positions=[
            {
                "instId": "BTC-USDT-SWAP",
                "side": "SHORT",
                "posSide": "net",
                "mgnMode": "cross",
                "qty": Decimal("10"),
                "avgPx": Decimal("62000"),
                "markPx": Decimal("61800"),
                "liqPx": Decimal("75000"),
                "upl": Decimal("20"),
                "uplRatio": Decimal("0.02"),
                "lever": "50",
                "margin": Decimal("124"),
            }
        ],
        open_orders=[],
        algo_orders=[{"instId": "BTC-USDT-SWAP", "side": "buy", "tpTriggerPx": "61000", "slTriggerPx": "63000"}],
        managed_trades=[],
        closed_trades=[],
        latest_scans={},
        updated_at="12:00:00",
        error="",
    )
    at._apply_snapshot(snap)
    sl_tp_txt = at.tbl_positions.item(0, 9).text()
    assert "\n" in sl_tp_txt
    assert "止盈 61000" in sl_tp_txt and "止损 63000" in sl_tp_txt
    saved_orders_sig = at._orders_sig
    at._apply_snapshot(snap)
    assert at._orders_sig == saved_orders_sig

    # 5. Universal corner expand dialog & clean restoration (both QGroupBox and QTabWidget)
    first_grp = at.findChild(QGroupBox)
    assert first_grp is not None and hasattr(first_grp, "_expand_open")
    dlg_grp = first_grp._expand_open(block=False)
    assert dlg_grp is not None
    assert first_grp.property("_expanded_active") is True
    dlg_grp.accept()
    app.processEvents()
    assert first_grp.property("_expanded_active") is False

    dlg_tabs = at.tabs._expand_open(block=False)
    assert dlg_tabs is not None
    assert at.tabs.property("_expanded_active") is True
    dlg_tabs.accept()
    app.processEvents()
    assert at.tabs.property("_expanded_active") is False
    assert at.tabs.parentWidget() is at.main_splitter

    # 6. MainWindow sidebar min-width & edge resize suppression when maximized
    assert win.sidebar.minimumWidth() >= 200
    assert win._edges_at(QPoint(2, 100)) != Qt.Edge(0)
    monkeypatch.setattr(win, "isMaximized", lambda: True)
    assert win._edges_at(QPoint(2, 100)) == Qt.Edge(0)
    monkeypatch.undo()

    at._ui_timer.stop()
    at._live_poll_timer.stop()
    at.close()
    at.deleteLater()
    win._perf_timer.stop()
    win.tray.exiting = True
    win.close()
    win.deleteLater()
    theme.apply_theme(app, theme_id="obsidian_emerald", scale=100)
    app.processEvents()



def test_smart_exit_toggle_and_manual_controls(tmp_path: Path, monkeypatch) -> None:
    import math
    import os

    import pytest

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QGroupBox

    from app.pages.auto_trader import AutoTraderPage
    from app.pages.okx_trade import OkxTradePage
    from strategies_v2.base import MarketContext
    from trader.adaptive_exit import estimate_smart_exit_for_manual_order

    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    app = QApplication.instance() or QApplication([])

    # 1. TraderSettings roundtrip + validation for use_smart_exit & manual_sl/tp_pct
    sp_path = tmp_path / "cfg" / "trader_settings.json"
    s = TraderSettings(use_smart_exit=False, manual_sl_pct=2.0, manual_tp_pct=4.5)
    s.save(sp_path)
    loaded = TraderSettings.load(sp_path)
    assert loaded.use_smart_exit is False
    assert loaded.manual_sl_pct == 2.0
    assert loaded.manual_tp_pct == 4.5

    with pytest.raises(ValueError, match="manual_sl_pct"):
        TraderSettings(manual_sl_pct=-0.5).validate()
    with pytest.raises(ValueError, match="manual_tp_pct"):
        TraderSettings(manual_tp_pct=250.0).validate()

    # 2. size_and_check respects manual_sl_pct & manual_tp_pct when use_smart_exit=False (LONG & SHORT)
    spec = _sample_spec()
    s_manual = TraderSettings(
        leverage=5,
        sizing_mode="risk_pct",
        risk_pct=1.0,
        order_type="limit",
        use_smart_exit=False,
        manual_sl_pct=2.0,
        manual_tp_pct=4.0,
    )
    r_long = size_and_check(
        plan=_sample_plan("LONG", "60000", "59400"),
        spec=spec,
        settings=s_manual,
        equity_usdt=Decimal("10000"),
        avail_usdt=Decimal("10000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
    )
    assert r_long.allowed and r_long.order is not None
    assert r_long.order.stop_price == Decimal("58800.0")
    assert r_long.order.take_profit_price == Decimal("62400.0")

    r_short = size_and_check(
        plan=_sample_plan("SHORT", "60000", "60600"),
        spec=spec,
        settings=s_manual,
        equity_usdt=Decimal("10000"),
        avail_usdt=Decimal("10000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
    )
    assert r_short.allowed and r_short.order is not None
    assert r_short.order.stop_price == Decimal("61200.0")
    assert r_short.order.take_profit_price == Decimal("57600.0")

    # 0% manual falls back to strategy stop & target_r
    s_fallback = TraderSettings(
        leverage=5,
        sizing_mode="risk_pct",
        risk_pct=1.0,
        order_type="limit",
        use_smart_exit=False,
        manual_sl_pct=0.0,
        manual_tp_pct=0.0,
    )
    r_fb = size_and_check(
        plan=_sample_plan("LONG", "60000", "59400"),
        spec=spec,
        settings=s_fallback,
        equity_usdt=Decimal("10000"),
        avail_usdt=Decimal("10000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
    )
    assert r_fb.allowed and r_fb.order is not None
    assert r_fb.order.stop_price == Decimal("59400.0")
    assert r_fb.order.take_profit_price == Decimal("61200.0")

    # 3. estimate_smart_exit_for_manual_order produces valid SL & TP on opposite sides of entry
    bars = []
    start = 1_700_000_100_000
    for i in range(120):
        t0 = start + i * 300_000
        t1 = t0 + 300_000
        base = 60000.0 + i * 10.0 + 480.0 * math.sin(i / 4.2)
        o = Decimal(f"{base:.2f}")
        c = Decimal(f"{base + 30.0 * math.cos(i / 3.0):.2f}")
        bars.append(
            Bar(
                start_ms=t0,
                end_ms=t1,
                open=o,
                high=max(o, c) + Decimal("80.00"),
                low=min(o, c) - Decimal("80.00"),
                close=c,
                volume=Decimal("250"),
                available_at_ms=t1,
            )
        )
    ctx_ok = MarketContext.from_bars("BTC-USDT-SWAP", bars)
    assert ctx_ok.n == 120
    cal_long = estimate_smart_exit_for_manual_order(
        inst_id="BTC-USDT-SWAP",
        side="LONG",
        entry_price=Decimal("61000"),
        bars_5m=bars,
        spec=spec,
        settings=TraderSettings(),
    )
    assert cal_long.stop_price < Decimal("61000") < cal_long.take_profit_price

    cal_short = estimate_smart_exit_for_manual_order(
        inst_id="BTC-USDT-SWAP",
        side="SHORT",
        entry_price=Decimal("61000"),
        bars_5m=bars,
        spec=spec,
        settings=TraderSettings(),
    )
    assert cal_short.take_profit_price < Decimal("61000") < cal_short.stop_price

    # 4. AutoTraderPage smart/manual exit toggle, visibility, persistence & zero horizontal scroll
    TraderSettings(use_smart_exit=True, manual_sl_pct=1.5, manual_tp_pct=3.0).save(sp_path)
    at = AutoTraderPage(settings_path=sp_path)
    at.resize(1200, 760)
    at.show()
    app.processEvents()
    assert at.chk_use_smart_exit.isChecked() is True
    sl_row = getattr(at, "_row_manual_sl", at.sp_manual_sl_pct)
    tp_row = getattr(at, "_row_manual_tp", at.sp_manual_tp_pct)
    assert at._order_form.isRowVisible(sl_row) is False
    assert at._order_form.isRowVisible(tp_row) is False
    assert at.smart_exit_sub_box.isHidden() is False
    assert at.lbl_manual_exit_hint.isHidden() is True
    vw = at.left_scroll.viewport().width()
    checked_groups = [
        g
        for g in at.left_scroll.widget().findChildren(QGroupBox)
        if "合约与下单设置" in g.title() or "止盈止损与可选风控" in g.title()
    ]
    assert len(checked_groups) == 2
    assert all(g.minimumSizeHint().width() <= vw for g in checked_groups)

    at.chk_use_smart_exit.setChecked(False)
    at.sp_manual_sl_pct.setValue(2.25)
    at.sp_manual_tp_pct.setValue(4.75)
    app.processEvents()
    assert at._order_form.isRowVisible(sl_row) is True
    assert at._order_form.isRowVisible(tp_row) is True
    assert at.smart_exit_sub_box.isHidden() is True
    assert at.lbl_manual_exit_hint.isHidden() is False
    vw_manual = at.left_scroll.viewport().width()
    assert all(g.minimumSizeHint().width() <= vw_manual for g in checked_groups)
    assert at._save_settings_from_ui() is True
    reloaded = TraderSettings.load(sp_path)
    assert reloaded.use_smart_exit is False
    assert reloaded.manual_sl_pct == 2.25
    assert reloaded.manual_tp_pct == 4.75
    at._ui_timer.stop()
    at._live_poll_timer.stop()
    at.close()
    at.deleteLater()

    # 5. OkxTradePage manual order smart/manual toggle + preview
    okx = OkxTradePage(settings_path=sp_path)
    okx.resize(1200, 760)
    okx.show()
    okx.chart.set_data("BTC-USDT-SWAP", "5m", bars, funding_rate=0.0001)
    okx._cached_bars = tuple(bars)
    okx._last_price_val = float(bars[-1].close)
    assert okx.chk_smart_exit.isChecked() is False
    ed_sl_row = getattr(okx, "_row_ed_sl", okx.ed_sl)
    sl_pct_row = getattr(okx, "_row_sl_pct", okx.sp_manual_sl_pct)
    assert okx._order_form.isRowVisible(ed_sl_row) is True
    assert okx._order_form.isRowVisible(sl_pct_row) is True
    assert okx._order_form.isRowVisible(okx.lbl_smart_exit_preview) is False

    okx.chk_smart_exit.setChecked(True)
    app.processEvents()
    assert okx._order_form.isRowVisible(ed_sl_row) is False
    assert okx._order_form.isRowVisible(sl_pct_row) is False
    assert okx._order_form.isRowVisible(okx.lbl_smart_exit_preview) is True
    assert "止损 SL" in okx.lbl_smart_exit_preview.text()
    assert "止盈 TP" in okx.lbl_smart_exit_preview.text()

    okx._tick_timer.stop()
    okx._meta_timer.stop()
    okx.chart._anim_timer.stop()
    okx.close()
    okx.deleteLater()
    app.processEvents()


def test_v211_bilingual_terms_info_buttons_and_ui_refinements(tmp_path: Path, monkeypatch) -> None:
    import math
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QTabWidget

    from app import theme
    from app.dialogs import DarkModalDialog
    from app.expandable import attach_expand_button
    from app.info import InfoButton
    from app.main_window import MainWindow
    from app.pages.auto_trader import AutoTraderPage
    from app.pages.okx_trade import OkxTradePage
    from app.pages.selector_lab import SelectorLabPage
    from app.terms_cn import (
        fmt_chan_term,
        fmt_exit_reason,
        fmt_mgn_mode,
        fmt_pos_mode,
        fmt_regime,
        fmt_side,
        fmt_split,
        fmt_trade_time,
        raw_split,
    )
    from app.tray import ExitConfirmDialog
    from trader.engine import EngineSnapshot
    from trader.store import ManagedTrade

    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    app = QApplication.instance() or QApplication([])

    # 1. Central bilingual term formatters
    assert fmt_split("TRAIN") == "TRAIN (训练研究期)"
    assert fmt_split("VALIDATION") == "VALIDATION (独立验证期)"
    assert fmt_split("REGRESSION") == "REGRESSION (回归重测期)"
    assert fmt_split("FORWARD_RESEARCH") == "FORWARD_RESEARCH (前瞻观察期)"
    assert raw_split("VALIDATION (独立验证期)") == "VALIDATION"

    assert "止损触发平仓" in fmt_exit_reason("STOP_LOSS_FILLED")
    assert "手动市价平仓" in fmt_exit_reason("MANUAL_CLOSE")
    assert "持仓超时平仓" in fmt_exit_reason("EXIT_HOLD_TIMEOUT")
    assert "止盈触发平仓" in fmt_exit_reason("TAKE_PROFIT_FILLED")
    assert "行情停滞平仓" in fmt_exit_reason("EXIT_STAGNATION (R=0.10<0.3)")
    assert fmt_side("LONG") == "LONG (做多)"
    assert fmt_side("SHORT") == "SHORT (做空)"
    assert fmt_regime("TREND") == "TREND (趋势行情)"
    assert fmt_mgn_mode("isolated") == "isolated (逐仓)"
    assert fmt_pos_mode("net_mode") == "net_mode (单向持仓)"
    assert "一买" in fmt_chan_term("1B")
    assert "-" in fmt_trade_time(1_700_000_000_000, 1_700_003_600_000)

    # 2. Alabaster light theme modal confirm buttons keep crisp crimson fill (no transparent cascade)
    theme.apply_theme(app, theme_id="alabaster_light", scale=100)
    d_modal = DarkModalDialog(
        None,
        title="确认平仓",
        headline="市价平仓",
        body="确认",
        tone="danger",
        confirm_text="确认市价平仓",
        danger_confirm=True,
    )
    d_modal.show()
    d_exit = ExitConfirmDialog(None, engine_running=False)
    d_exit.show()
    app.processEvents()
    for btn in (d_modal.btn_confirm, d_exit.btn_quit):
        px = btn.grab().toImage().pixelColor(6, 6)
        assert px.red() > 140 and px.green() < 80
    d_modal.close()
    d_exit.close()

    # 3. MainWindow merged 4 pages ("data" merged into "batch"), K-line nav icon, legacy redirect works
    win_redir = MainWindow(start_page="data", lazy_pages=True)
    assert win_redir.stack.currentIndex() == 3
    win_redir.close()
    win_redir.deleteLater()

    win = MainWindow(start_page="auto_trader", lazy_pages=True)
    assert win.stack.count() == 4
    assert [win.nav.item(i).data(Qt.ItemDataRole.UserRole) for i in range(win.nav.count())] == [
        "auto_trader",
        "selector_lab",
        "okx_trade",
        "batch",
    ]
    assert win.nav.item(1).text() == "策略分析"
    assert win.nav.item(2).text() == ""
    assert not win.nav.item(2).icon().isNull()
    assert win.title_bar.top_nav_buttons[2].text() == ""
    assert not win.title_bar.top_nav_buttons[2].icon().isNull()
    assert len(win.brand_widgets) == 1

    # 4. SelectorLabPage embeds ResearchPage (Tab 2) + StrategyUpgradeHubWidget (Tab 3)
    sl = SelectorLabPage()
    assert isinstance(sl.mode_tabs, QTabWidget)
    assert sl.mode_tabs.count() == 3
    assert sl.research_page.table.rowCount() > 0
    sl.research_page.btn_open_upgrade_hub.click()
    assert sl.mode_tabs.currentWidget() is sl.upgrade_hub
    sl.close()
    sl.deleteLater()

    # 5. AutoTraderPage: InfoButtons with examples, 11-column history with timestamp, drag collapse, opaque ExpandDialog
    at = AutoTraderPage(settings_path=tmp_path / "cfg" / "trader_settings.json")
    info_btns = at.findChildren(InfoButton)
    assert len(info_btns) >= 20
    assert all("举例" in b.toolTip() for b in info_btns[:15])
    assert at.btn_collapse_cfg.isHidden() is True
    assert at.tbl_history.columnCount() == 11
    assert at.tbl_history.horizontalHeaderItem(1).text() == "时间"

    closed = ManagedTrade(
        id=42,
        mode="demo",
        inst_id="ETH-USDT-SWAP",
        side="SHORT",
        pos_side="net",
        margin_mode="cross",
        leverage=10,
        strategy_id="STR004",
        status="CLOSED",
        entry_ord_id="o1",
        qty=Decimal("10"),
        entry_price=Decimal("3000"),
        stop_price=Decimal("3030"),
        take_profit_price=Decimal("2940"),
        opened_ms=1_700_000_000_000,
        valid_until_ms=1_700_003_600_000,
        hold_ms=3_600_000,
        stagnation_ms=None,
        stagnation_min_r=None,
        signal_exit=None,
        closed_ms=1_700_001_800_000,
        exit_price=Decimal("3030"),
        exit_reason="STOP_LOSS_FILLED",
        realized_pnl=Decimal("-100"),
        fee=Decimal("-2.5"),
    )
    snap = EngineSnapshot(
        running=False,
        mode="demo",
        connected=True,
        pos_mode="net_mode",
        equity_usdt=Decimal("10000"),
        avail_usdt=Decimal("9000"),
        today_pnl_usdt=Decimal("-100"),
        consec_losses=1,
        universe=["ETH-USDT-SWAP"],
        positions=[],
        open_orders=[],
        algo_orders=[],
        managed_trades=[],
        closed_trades=[closed],
        latest_scans={},
        updated_at="19:30:00",
        error="",
    )
    at._apply_snapshot(snap)
    assert at.tbl_history.item(0, 1).text() == fmt_trade_time(closed.opened_ms, closed.closed_ms)
    assert at.tbl_history.item(0, 3).text() == "SHORT (做空)"
    assert "止损触发平仓" in at.tbl_history.item(0, 8).text()

    dlg_exp = at.tabs._expand_open(block=False)
    assert dlg_exp is not None
    assert dlg_exp.btn_close.text() == ""
    assert not dlg_exp.btn_close.icon().isNull()
    assert dlg_exp._host.objectName() == "ExpandHost"
    dlg_exp.accept()
    app.processEvents()

    # Check bottom-right expand placement on tables without header overlap
    expand_btn = attach_expand_button(at.tbl_history, title="历史成交")
    at.tbl_history.resize(600, 300)
    app.processEvents()
    assert expand_btn.y() > 40

    # 6. OkxTradePage: chart + forecast expand mode & right collapsible drawer
    okx = OkxTradePage(settings_path=tmp_path / "cfg" / "trader_settings.json")
    bars = []
    t0_base = 1_700_000_000_000
    for i in range(90):
        t0 = t0_base + i * 300_000
        px = Decimal(f"{60000 + 200 * math.sin(i / 4):.2f}")
        bars.append(Bar(t0, t0 + 300_000, px, px + Decimal("50"), px - Decimal("50"), px, Decimal("100"), t0 + 300_000))
    okx.chart.set_data("BTC-USDT-SWAP", "5m", bars)
    assert okx.order_collapsed is False
    okx.toggle_order_panel(True)
    assert okx.order_collapsed is True and okx.collapsed_order_strip.isHidden() is False
    okx.toggle_order_panel(False)
    assert okx.order_collapsed is False

    dlg_k = okx.chart._expand_open(block=False)
    assert dlg_k is not None
    assert okx.chart.parentWidget() is dlg_k._host
    assert okx._ticker_bar.parentWidget() is dlg_k._host
    dlg_k.accept()
    app.processEvents()
    assert okx.chart.parentWidget() is okx.chart_card

    at._ui_timer.stop()
    at._live_poll_timer.stop()
    at.close()
    at.deleteLater()
    okx._tick_timer.stop()
    okx._meta_timer.stop()
    okx.chart._anim_timer.stop()
    okx.close()
    okx.deleteLater()
    win._perf_timer.stop()
    win.tray.exiting = True
    win.close()
    win.deleteLater()
    theme.apply_theme(app, theme_id="obsidian_emerald", scale=100)
    app.processEvents()


def test_v212_smart_leverage_zero_flash_and_adaptive_hide(tmp_path: Path, monkeypatch) -> None:
    """Verify v2.0.12: fixed vs dynamic leverage, zero-flash K-line widget, hidden classic list, hub & guide."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))

    from PySide6.QtWidgets import QApplication, QWidget

    from app.pages.auto_trader import AutoTraderPage
    from app.pages.batch import BatchPage
    from app.pages.okx_trade import CandleChartWidget, OkxTradePage
    from app.pages.upgrade_hub import StrategyUpgradeHubWidget
    from app.user_guide import UserGuideWidget
    from trader.adaptive_leverage import compute_smart_leverage, evaluate_leverage_verdict
    from trader.evolution_hub import EvolutionHub
    from trader.generation_manager import GenerationManager
    from trader.store import ManagedTrade, TraderStore

    app = QApplication.instance() or QApplication([])

    # 1. Fixed vs Dynamic smart leverage calculations
    d_fix = compute_smart_leverage(
        max_leverage=50,
        leverage_mode="fixed",
        entry_price=60000.0,
        stop_price=58500.0,
        atr_pct=0.8,
        regime="RANGE",
        confidence=0.5,
    )
    assert d_fix.leverage == 50 and d_fix.mode == "fixed"

    d_dyn = compute_smart_leverage(
        max_leverage=100,
        leverage_mode="dynamic",
        entry_price=60000.0,
        stop_price=58500.0,  # 2.5% stop -> liq_safe_cap ~31x
        atr_pct=0.8,
        regime="RANGE",
        confidence=0.6,
    )
    assert 1 <= d_dyn.leverage <= d_dyn.liq_safe_cap < 100
    assert d_dyn.mode == "dynamic"

    # Verdict classification: avoided liquidation when max_lev would have liquidated
    assert (
        evaluate_leverage_verdict(
            leverage_mode="dynamic",
            max_leverage=100,
            used_leverage=20,
            net_r=1.5,
            trade_mae_r=-0.6,
            stop_pct=2.0,  # mae_frac = 1.2% > 0.90/100 * 0.88 = 0.792%
            liq_triggered=False,
        )
        == "LEV_AVOIDED_LIQ"
    )
    assert (
        evaluate_leverage_verdict(
            leverage_mode="fixed",
            max_leverage=100,
            used_leverage=100,
            net_r=-1.0,
            trade_mae_r=-1.0,
            stop_pct=2.0,
            liq_triggered=True,
        )
        == "LEV_FIXED_LIQ_RISK"
    )

    # 2. size_and_check honors fixed vs dynamic modes
    spec = _sample_spec()
    plan = _sample_plan("LONG", "60000", "58800")  # 2% stop
    r_dyn = size_and_check(
        plan=plan,
        spec=spec,
        settings=TraderSettings(leverage_mode="dynamic", leverage=100, check_sl_before_liq=True),
        equity_usdt=Decimal("5000"),
        avail_usdt=Decimal("5000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
        atr_pct=0.7,
        regime="TREND",
        confidence=0.7,
    )
    assert r_dyn.allowed and r_dyn.order is not None
    assert r_dyn.order.leverage_mode == "dynamic"
    assert r_dyn.order.max_leverage == 100
    assert 1 <= r_dyn.order.leverage <= 42

    r_fix = size_and_check(
        plan=plan,
        spec=spec,
        settings=TraderSettings(leverage_mode="fixed", leverage=20, check_sl_before_liq=True),
        equity_usdt=Decimal("5000"),
        avail_usdt=Decimal("5000"),
        mark_price=Decimal("60000"),
        open_position_count=0,
        symbol_has_position=False,
        atr_pct=0.7,
        regime="TREND",
        confidence=0.7,
    )
    assert r_fix.allowed and r_fix.order is not None
    assert r_fix.order.leverage == 20 and r_fix.order.leverage_mode == "fixed"

    # 3. BatchPage hides classic strategy grid when ADAPTIVE_V2_5M is checked & has leverage_mode
    bp = BatchPage(runs_dir=tmp_path / "runs", hub_dir=tmp_path / "hub")
    assert bp._classic_strat_container.isHidden() is True
    bp.strategy_boxes["ADAPTIVE_V2_5M"].setChecked(False)
    assert bp._classic_strat_container.isHidden() is False
    bp.strategy_boxes["ADAPTIVE_V2_5M"].setChecked(True)
    assert bp._classic_strat_container.isHidden() is True
    assert bp.cb_leverage_mode.currentData() == "dynamic"
    bp.cb_leverage_mode.setCurrentIndex(1)
    assert bp.cb_leverage_mode.currentData() == "fixed"
    assert "固定" in bp.lbl_leverage_field.text()
    bp.close()
    bp.deleteLater()

    # 4. AutoTraderPage round-trips leverage_mode
    settings_path = tmp_path / "cfg" / "trader_settings.json"
    TraderSettings(leverage_mode="fixed", leverage=25).save(settings_path)
    at = AutoTraderPage(settings_path=settings_path)
    assert at.cb_leverage_mode.currentData() == "fixed"
    assert at.sp_leverage.value() == 25
    assert "固定" in at.lbl_leverage_field.text()
    at.cb_leverage_mode.setCurrentIndex(0)
    assert at._read_settings_from_ui().leverage_mode == "dynamic"
    assert "上限" in at.lbl_leverage_field.text()
    at._ui_timer.stop()
    at._live_poll_timer.stop()
    at.close()
    at.deleteLater()

    # 5. OkxTradePage CandleChartWidget is native QWidget (no Win11 QOpenGLWidget desktop flash) + leverage mode UI
    assert issubclass(CandleChartWidget, QWidget)
    assert CandleChartWidget.__bases__ == (QWidget,)
    okx = OkxTradePage(settings_path=settings_path)
    assert okx.cb_lev_mode.currentData() == "dynamic"
    okx.cb_lev_mode.setCurrentIndex(1)
    assert okx.cb_lev_mode.currentData() == "fixed"
    assert "固定" in okx.lbl_lev_field.text()
    okx._tick_timer.stop()
    okx._meta_timer.stop()
    okx.chart._anim_timer.stop()
    okx.close()
    okx.deleteLater()

    # 6. EvolutionHub + StrategyUpgradeHubWidget + GenerationManager track & evolve Smart Leverage
    store = TraderStore(tmp_path / "rt" / "trader_v2.sqlite3")
    tid = store.create_trade(
        ManagedTrade(
            id=0,
            mode="demo",
            inst_id="BTC-USDT-SWAP",
            side="LONG",
            pos_side="net",
            margin_mode="isolated",
            leverage=28,
            strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
            status="OPEN",
            entry_ord_id="ord-lev-1",
            qty=Decimal("1"),
            entry_price=Decimal("60000"),
            stop_price=Decimal("58800"),
            take_profit_price=Decimal("62400"),
            opened_ms=1_700_000_000_000,
            valid_until_ms=1_700_003_600_000,
            hold_ms=3_600_000,
            stagnation_ms=None,
            stagnation_min_r=None,
            signal_exit=None,
            leverage_mode="dynamic",
            max_leverage=100,
        )
    )
    store.mark_closed(tid, exit_price=Decimal("61800"), exit_reason="TAKE_PROFIT_FILLED", realized_pnl=Decimal("18"))
    hub = EvolutionHub(tmp_path / "hub")
    hub.collect_okx_losses_from_store(store, mode="demo")
    hub.record_backtest_batch(
        {
            "batch_id": "rand-lev-test",
            "generation_id": "gen_2",
            "leverage_mode": "dynamic",
            "max_leverage": 100,
            "cases": [
                {
                    "case_id": "c1",
                    "symbol": "BTCUSDT",
                    "tier": "TIER1_MAINSTREAM",
                    "final_decision": "LONG",
                    "net_r": -1.0,
                    "trade_mae_r": -1.0,
                    "net_pnl_usdt": -5.0,
                    "leverage_mode": "dynamic",
                    "max_leverage": 100,
                    "used_leverage": 45,
                    "liq_triggered": True,
                    "leverage_verdict": "LEV_OVER_LEVERAGED",
                    "upgrade_module": "STRATEGY_LOGIC",
                },
                {
                    "case_id": "c2",
                    "symbol": "ETHUSDT",
                    "tier": "TIER1_MAINSTREAM",
                    "final_decision": "SHORT",
                    "net_r": -1.0,
                    "trade_mae_r": -1.0,
                    "net_pnl_usdt": -5.0,
                    "leverage_mode": "dynamic",
                    "max_leverage": 100,
                    "used_leverage": 42,
                    "liq_triggered": True,
                    "leverage_verdict": "LEV_OVER_LEVERAGED",
                    "upgrade_module": "STRATEGY_LOGIC",
                },
            ],
        }
    )
    diag = hub.get_converged_diagnosis()
    assert diag["smart_leverage_analysis"]["backtest_dynamic"]["trades"] == 2
    assert diag["smart_leverage_analysis"]["okx_dynamic"]["trades"] == 1
    mgr = GenerationManager(tmp_path / "cfg" / "quant_generations.json")
    evolved = hub.evolve_to_next_generation(manager=mgr)
    assert evolved.dynamic_lev_scale < 1.0
    assert evolved.dynamic_lev_liq_buffer < 0.78

    uh = StrategyUpgradeHubWidget(hub_dir=tmp_path / "hub", db_path=tmp_path / "rt" / "trader_v2.sqlite3")
    assert uh.sub_tabs.count() == 6
    assert uh.tbl_smart_lev.rowCount() >= 3
    uh.close()
    uh.deleteLater()

    # 7. UserGuideWidget includes Smart Dynamic Leverage documentation & glossary
    guide = UserGuideWidget()
    assert "智能动态杠杆" in guide.txt_workflow.toPlainText()
    guide.ed_glossary_search.setText("智能动态杠杆")
    assert guide.tbl_glossary.rowCount() >= 1
    guide.close()
    guide.deleteLater()
    app.processEvents()
