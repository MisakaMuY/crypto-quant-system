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
    assert page2.btn_save.text() == "✓ 已设置好"
    assert page2.btn_save.property("saved") == "true"
    page2._ui_timer.stop()
    page2.close()
    page2.deleteLater()
    app.processEvents()
