"""Tests for short-term alignment, pool UI cleanup, Settings maximize, and Brand Audit Center."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

from research.random_backtest_v2 import RandomBacktestConfig
from strategies_v2.base import StrategySignal
from trader.adaptive_selector import signal_to_frozen_plan
from trader.config import TraderSettings
from trader.evolution_hub import EvolutionHub
from trader.store import ManagedTrade, TraderStore
from trader.system_audit import (
    build_audit_ai_brief,
    ensure_baseline_adjustments,
    load_adjustment_history,
    record_adjustment_entry,
    run_system_health_audit,
)


def test_short_term_defaults_and_stagnation_plan() -> None:
    cfg_t = TraderSettings()
    assert cfg_t.adaptive_lookback_bars == 144
    assert cfg_t.adaptive_rescan_min == 15

    bt_default = RandomBacktestConfig()
    assert bt_default.forward_hours == 4.0
    assert bt_default.forward_bars == 48

    bt_half = RandomBacktestConfig(forward_hours=0.5)
    assert bt_half.forward_bars == 6

    sig = StrategySignal(
        strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
        side="LONG",
        confidence=0.82,
        entry_price=60000.0,
        stop_price=59400.0,
        take_profit_price=61200.0,
        hold_bars=18,
        reason="short-term pullback",
    )
    plan = signal_to_frozen_plan("BTC-USDT-SWAP", 1_760_000_000_000, sig)
    assert plan.hold_ms == 18 * 300_000
    assert plan.stagnation_ms == 9 * 300_000
    assert plan.stagnation_min_r == Decimal("0.25")


def test_system_health_audit_and_adjustment_history(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    db_path = tmp_path / "rt" / "trader_v2.sqlite3"
    hub_dir = tmp_path / "rt" / "evolution_hub"
    sp_path = tmp_path / "cfg" / "trader_settings.json"
    TraderSettings().save(sp_path)

    store = TraderStore(db_path)
    base_ms = 1_760_100_000_000

    def _add_closed(idx: int, dur_min: int, pnl: float, reason: str) -> None:
        tid = store.create_trade(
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
                entry_ord_id=f"ord_{idx}",
                qty=Decimal("1"),
                entry_price=Decimal("60000"),
                stop_price=Decimal("59400"),
                take_profit_price=Decimal("61200"),
                opened_ms=base_ms + idx * 1000,
                valid_until_ms=base_ms + idx * 1000 + 300_000,
                hold_ms=5_400_000,
                stagnation_ms=2_700_000,
                stagnation_min_r=Decimal("0.25"),
                signal_exit=None,
            )
        )
        store.mark_closed(
            tid,
            exit_price=Decimal("60300" if pnl > 0 else "59400"),
            exit_reason=reason,
            realized_pnl=Decimal(str(pnl)),
            fee=Decimal("-25"),
            closed_ms=base_ms + idx * 1000 + dur_min * 60_000,
        )

    for i in range(6):
        _add_closed(i, 10, -120.0, "STOP_LOSS_FILLED")
    for i in range(10, 14):
        _add_closed(i, 42, 350.0, "TAKE_PROFIT_FILLED")
    for i in range(20, 26):
        _add_closed(i, 85, -260.0, "EXIT_HOLD_TIMEOUT")

    hub = EvolutionHub(hub_dir)
    hub.record_backtest_batch(
        {
            "batch_id": "rand-audit-1",
            "generation_id": "gen_2",
            "summary": {"coins_sampled": 2, "total_cases": 20, "traded_cases": 6, "win_rate": 0.33, "avg_r": -0.25, "mainstream_avg_r": -0.3},
            "module_counts": {"DYNAMIC_SELECTOR": 10, "MATCHED": 8, "STRATEGY_LOGIC": 2},
            "cases": [
                {"case_id": f"c{k}", "symbol": "BTCUSDT", "tier": "TIER1_MAINSTREAM", "final_decision": "LONG" if k < 6 else "NO_TRADE", "net_r": -0.25 if k < 6 else 0.0, "upgrade_module": "DYNAMIC_SELECTOR" if k < 10 else "MATCHED"}
                for k in range(20)
            ],
        }
    )

    audit = run_system_health_audit(hub_dir=hub_dir, db_path=db_path, settings_path=sp_path)
    assert audit["okx_total_trades"] == 16
    assert audit["health_score"] < 100
    assert audit["high_count"] >= 2
    buckets = {b["label"]: b for b in audit["duration_buckets"]}
    assert buckets["<15分钟"]["count"] == 6
    assert buckets["30~60分钟"]["count"] == 4
    assert buckets["60~120分钟"]["count"] == 6

    seeded = ensure_baseline_adjustments(hub_dir=hub_dir, db_path=db_path, settings_path=sp_path)
    assert any(e["entry_id"] == "milestone_v2_0_17_short_term" for e in seeded)
    record_adjustment_entry(kind="手动", title="自定义回测参数测试", changes_summary="改为4小时验证", audit=audit, hub_dir=hub_dir)
    assert len(load_adjustment_history(hub_dir)) >= 2

    brief_path, prompt = build_audit_ai_brief(audit, hub_dir=hub_dir)
    assert brief_path.is_file()
    assert "健康评分" in brief_path.read_text(encoding="utf-8")
    assert str(brief_path) in prompt


def test_ui_short_term_controls_maximize_and_brand_double_click(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtCore import QEvent, QPoint, QSize, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    from app.main_window import MainWindow
    from app.pages.batch import BatchPage
    from app.pages.selector_lab import SelectorLabPage
    from app.settings_dialog import SettingsDialog
    from app.startup_animation import StartupRevealOverlay
    from app.system_audit import SystemAuditDialog
    from app.ui_settings import UiSettings, load_ui_settings, save_ui_settings
    from app.user_guide import GLOSSARY_ITEMS, MODULES_GUIDE_TEXT, WORKFLOW_GUIDE_TEXT

    app = QApplication.instance() or QApplication([])

    # Guide has zero residual scale emoji & documents auto backtest + 1U/100U
    assert "⚖️" not in WORKFLOW_GUIDE_TEXT
    assert "⚖️" not in MODULES_GUIDE_TEXT
    assert all("⚖️" not in t for row in GLOSSARY_ITEMS for t in row)
    assert "自动历史回溯" in WORKFLOW_GUIDE_TEXT

    # UiSettings persists startup_animation_enabled roundtrip
    save_ui_settings(UiSettings(startup_animation_enabled=False))
    assert load_ui_settings().startup_animation_enabled is False
    save_ui_settings(UiSettings(startup_animation_enabled=True))
    assert load_ui_settings().startup_animation_enabled is True

    # BatchPage: removed visible v1 compat controls, raised risk_pct cap, auto-fill & quality gate warnings
    bp = BatchPage(runs_dir=tmp_path / "runs", hub_dir=tmp_path / "rt" / "evolution_hub")
    assert bp.scan_hours.value() == 4.0
    assert bp.scan_hours.minimum() == 0.5
    assert bp.scan_hours.maximum() == 24.0
    assert bp.risk_pct.value() == 2.0
    assert bp.risk_pct.maximum() == 25.0
    assert bp.table.columnCount() == 13
    assert bp._legacy_compat_box.isHidden() is True
    assert bp.chk_record_evolution.isChecked() is True
    assert bp.lbl_quality_warn.isHidden() is True

    bp.scan_hours.setValue(0.5)
    app.processEvents()
    assert bp.lbl_quality_warn.isHidden() is False
    assert "隔离" in bp.lbl_quality_warn.text()

    assert bp.cb_trading_mode.count() == 5
    assert bp.cb_trading_mode.currentData() == "AUTO_MIXED"
    idx_swing = bp.cb_trading_mode.findData("SWING_TREND")
    assert idx_swing >= 0
    bp.cb_trading_mode.setCurrentIndex(idx_swing)
    assert bp.scan_hours.value() == 10.0
    bp.cb_trading_mode.setCurrentIndex(0)

    auto_p = bp.apply_auto_random_params()
    assert 2.0 <= auto_p["forward_hours"] <= 16.0
    assert 1.0 <= auto_p["risk_pct"] <= 5.0
    assert auto_p["leverage_mode"] == "dynamic"
    assert bp.chk_record_evolution.isChecked() is True
    assert bp.lbl_quality_warn.isHidden() is True
    bp.close()
    bp.deleteLater()

    # SelectorLabPage: mode selector, stop button, 144 bars default lookback
    sl = SelectorLabPage(hub_dir=tmp_path / "rt" / "evolution_hub", db_path=tmp_path / "rt" / "trader_v2.sqlite3")
    assert sl.sp_lookback.value() == 144
    assert sl.btn_stop.isEnabled() is False
    sl.cb_trading_mode.setCurrentIndex(sl.cb_trading_mode.findData("SHORT_SCALP"))
    assert sl.sp_lookback.value() == 96
    sl.cb_trading_mode.setCurrentIndex(sl.cb_trading_mode.findData("SWING_TREND"))
    assert sl.sp_lookback.value() == 240
    sl.stop_analysis()
    assert "已手动停止" in sl.lbl_consensus.text()
    sl.close()
    sl.deleteLater()

    # AutoTraderPage: trading_mode persists with lookback/rescan while keeping user's custom risk_pct & leverage
    from app.pages.auto_trader import AutoTraderPage

    sp_at = tmp_path / "cfg" / "trader_settings.json"
    TraderSettings(risk_pct=10.5, leverage=100).save(sp_at)
    at = AutoTraderPage(settings_path=sp_at)
    at.cb_trading_mode.setCurrentIndex(at.cb_trading_mode.findData("SHORT_SCALP"))
    assert at._save_settings_from_ui() is True
    reloaded = TraderSettings.load(sp_at)
    assert reloaded.trading_mode == "SHORT_SCALP"
    assert reloaded.adaptive_lookback_bars == 96
    assert reloaded.adaptive_rescan_min == 10
    assert reloaded.risk_pct == 10.5
    assert reloaded.leverage == 100
    at.close()
    at.deleteLater()

    # SettingsDialog: maximize/restore toggle
    sd = SettingsDialog()
    assert hasattr(sd, "btn_max")
    assert sd.isMaximized() is False
    sd.toggle_maximize()
    app.processEvents()
    assert sd.isMaximized() is True
    assert sd.btn_max.text() == "❐"
    sd.toggle_maximize()
    app.processEvents()
    assert sd.isMaximized() is False
    sd.close()
    sd.deleteLater()

    # SystemAuditDialog: 2 pure-text tabs, scrollable findings & non-clipped tables + Antigravity summon
    aud_dlg = SystemAuditDialog(
        hub_dir=tmp_path / "rt" / "evolution_hub",
        db_path=tmp_path / "rt" / "trader_v2.sqlite3",
        settings_path=tmp_path / "cfg" / "trader_settings.json",
    )
    assert aud_dlg.audit_tabs.count() == 2
    assert aud_dlg.audit_tabs.tabText(0) == "最近整体运行体检与漏洞审计"
    assert aud_dlg.audit_tabs.tabText(1) == "综合调整历史记录"
    assert hasattr(aud_dlg, "aud_scroll")
    assert aud_dlg.tbl_findings.minimumHeight() >= 200
    assert aud_dlg.tbl_duration_buckets.minimumHeight() >= 200
    assert aud_dlg.tbl_duration_buckets.rowCount() == 5
    assert aud_dlg.tbl_adj_history.rowCount() >= 1
    aud_dlg.save_audit_snapshot()
    assert aud_dlg.tbl_adj_history.rowCount() >= 2
    res_aud = aud_dlg.summon_antigravity_audit()
    assert Path(res_aud["brief_path"]).is_file()
    aud_dlg.close()
    aud_dlg.deleteLater()

    # MainWindow: enlarged 56x56 sidebar logo, hidden < > arrows, morph expand/collapse, draggable nav order
    from app.startup_animation import TOTAL_DURATION_MS

    assert TOTAL_DURATION_MS == 3350.0
    win = MainWindow(start_page="auto_trader", lazy_pages=True)
    assert len(win.brand_widgets) == 1
    assert win.sidebar_logo.width() >= 56
    assert win.title_bar.btn_back.isVisibleTo(win.title_bar) is False
    assert win.title_bar.btn_fwd.isVisibleTo(win.title_bar) is False
    assert win.title_bar.brand_ico.isVisibleTo(win.title_bar) is False

    win.sidebar_toggle.click()
    assert win.sidebar_collapsed is True
    assert win.title_bar.brand_ico.isVisibleTo(win.title_bar) is True
    win.title_bar.brand_ico.clicked.emit()
    assert win.sidebar_collapsed is False
    assert win.title_bar.brand_ico.isVisibleTo(win.title_bar) is False

    new_order = ["batch", "okx_trade", "selector_lab", "auto_trader"]
    win.apply_nav_order(new_order, persist=True)
    assert [b.page_key for b in win.title_bar.top_nav_buttons] == new_order
    assert [str(win.nav.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(win.nav.count())] == new_order
    assert load_ui_settings().nav_order == new_order
    win.apply_nav_order(["auto_trader", "selector_lab", "okx_trade", "batch"], persist=True)

    frames = [
        StartupRevealOverlay.render_frame_to_image(ms, QSize(900, 600), owner=win)
        for ms in (150.0, 900.0, 1750.0, 2450.0, 3050.0, 3350.0)
    ]
    assert all(not f.isNull() and f.width() == 900 for f in frames)
    # Center starts solid pure white (#FFFFFF) in phases 1..4 and becomes transparent at wavefront end
    assert frames[0].pixelColor(450, 300).alpha() == 255
    assert frames[2].pixelColor(450, 300).alpha() == 255
    assert frames[4].pixelColor(80, 80).alpha() == 0
    assert frames[5].pixelColor(800, 520).alpha() == 0

    clicks: list[QPoint] = []
    win.sidebar_logo.double_clicked.connect(clicks.append)
    win.title_bar.brand_ico.double_clicked.connect(clicks.append)
    for w in (win.sidebar_logo, win.title_bar.brand_ico):
        ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonDblClick,
            QPoint(5, 5),
            QPoint(5, 5),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        w.mouseDoubleClickEvent(ev)
    assert len(clicks) == 2
    menu = win.open_brand_audit_menu(exec_menu=False)
    labels = [a.text() for a in menu.actions() if not a.isSeparator()]
    assert any("漏洞审计" in s for s in labels)
    assert any("综合调整历史" in s for s in labels)
    assert any("Antigravity" in s for s in labels)
    assert any("重播启动动画" in s for s in labels)
    res_main_aud = win.launch_system_audit_in_antigravity()
    assert Path(res_main_aud["brief_path"]).is_file()
    if hasattr(win, "tray") and win.tray is not None:
        win.tray.exiting = True
    win.close()
    win.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_backtest_quality_gate_attribution_and_delta_evolution(tmp_path: Path, monkeypatch) -> None:
    """Verify pollution quarantine, regime-matched attribution, batch mgmt, and zero double-counting evolution."""
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))

    from research.random_backtest_v2 import (
        _diagnose_case,
        _evaluate_smart_exit_verdict,
        evaluate_batch_quality,
        generate_auto_backtest_params,
    )
    from trader.generation_manager import GenerationManager

    # 1. Quality gate checks
    ok_std, flag_std, _ = evaluate_batch_quality(RandomBacktestConfig(forward_hours=4.0, leverage_mode="dynamic", leverage=50))
    assert ok_std is True and flag_std == "VALID"

    ok_short, flag_short, _ = evaluate_batch_quality(RandomBacktestConfig(forward_hours=0.5))
    assert ok_short is False and flag_short == "EXPERIMENTAL_SHORT_WINDOW"

    ok_fixed, flag_fixed, _ = evaluate_batch_quality(RandomBacktestConfig(forward_hours=4.0, leverage_mode="fixed", leverage=100))
    assert ok_fixed is False and flag_fixed == "EXPERIMENTAL_FIXED_HIGH_LEV"

    ok_manual_exp, flag_mexp, _ = evaluate_batch_quality(RandomBacktestConfig(forward_hours=4.0, evolution_eligible=False))
    assert ok_manual_exp is False and flag_mexp == "EXPERIMENTAL_MANUAL_EXCLUDED"

    # 2. Diagnosis fixes: no false DYNAMIC_SELECTOR when regime unchanged; WINDOW_END small loss is MATCHED
    _, disc_logic, mod_logic, _ = _diagnose_case(
        decision="LONG",
        predicted_dir="偏多",
        regime_at_t="TREND",
        actual_regime_post="TREND",
        actual_chg=-0.6,
        actual_up=0.2,
        actual_dn=0.8,
        atr_pct_at_t=0.5,
        net_r=-0.9,
        net_pnl_usdt=-1.8,
        trade_mfe_r=0.1,
        dynamic_switches=0,
        initial_strategies=["STR004"],
        lead_strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
        lead_strategy_name="Trend Pullback",
        exit_reason="STOP_LOSS",
    )
    assert disc_logic == "FALSE_SIGNAL_STOP" and mod_logic == "STRATEGY_LOGIC"

    _, disc_we, mod_we, _ = _diagnose_case(
        decision="SHORT",
        predicted_dir="偏空",
        regime_at_t="RANGE",
        actual_regime_post="RANGE",
        actual_chg=0.1,
        actual_up=0.3,
        actual_dn=0.2,
        atr_pct_at_t=0.4,
        net_r=-0.12,
        net_pnl_usdt=-0.24,
        trade_mfe_r=0.2,
        dynamic_switches=0,
        initial_strategies=["STR015"],
        lead_strategy_id="STR015_ZSCORE_REVERSION",
        lead_strategy_name="ZScore",
        exit_reason="WINDOW_END",
    )
    assert disc_we == "WINDOW_CUTOFF" and mod_we == "MATCHED"
    _, se_we = _evaluate_smart_exit_verdict(
        enable_smart_exit=True,
        pos_side="SHORT",
        exit_reason="WINDOW_END",
        net_r=-0.12,
        trade_mfe_r=0.2,
        target_r_planned=2.0,
        breakeven_trigger_r=1.0,
        entry_px=100.0,
        risk_dist=1.0,
        exit_bar=10,
        end_idx=10,
        h=[100.0] * 12,
        lo=[99.0] * 12,
    )
    assert se_we == "WINDOW_CUTOFF"

    # 3. Auto random params across all 4 modes + AUTO_MIXED stay strictly valid and non-polluting
    import random

    from trader.trading_modes import TRADING_MODE_IDS, apply_mode_to_generation, apply_mode_to_hold_bars

    for m_id in TRADING_MODE_IDS:
        p = generate_auto_backtest_params(rng=random.Random(11), mode_id=m_id)
        assert p["trading_mode"] == m_id
        q_ok, q_flag, _ = evaluate_batch_quality(
            RandomBacktestConfig(
                trading_mode=p["trading_mode"],
                forward_hours=p["forward_hours"],
                risk_pct=p["risk_pct"],
                leverage_mode=p["leverage_mode"],
                leverage=p["leverage"],
                evolution_eligible=True,
            )
        )
        assert q_ok is True and q_flag == "VALID"

    mixed_rng = random.Random(42)
    drawn_modes = {
        generate_auto_backtest_params(rng=mixed_rng, mode_id="AUTO_MIXED")["trading_mode"]
        for _ in range(30)
    }
    assert len(drawn_modes) >= 2
    assert drawn_modes <= set(TRADING_MODE_IDS)

    auto_p = generate_auto_backtest_params()
    assert 2.0 <= auto_p["forward_hours"] <= 16.0
    assert 1.0 <= auto_p["risk_pct"] <= 5.0
    assert auto_p["leverage_mode"] == "dynamic"
    assert auto_p["auto_randomized"] is True

    hold_s, stag_s = apply_mode_to_hold_bars(18, "SHORT_SCALP")
    assert 6 <= hold_s <= 14 and stag_s <= 6
    plan_s = signal_to_frozen_plan(
        "BTC-USDT-SWAP",
        1_760_000_000_000,
        StrategySignal(
            strategy_id="STR004_TREND_PULLBACK_5M_RESEARCH",
            side="LONG",
            confidence=0.82,
            entry_price=60000.0,
            stop_price=59400.0,
            take_profit_price=61200.0,
            hold_bars=18,
            reason="scalp mode check",
        ),
        trading_mode="SHORT_SCALP",
    )
    assert plan_s.hold_ms <= 14 * 300_000
    assert plan_s.stagnation_ms <= 6 * 300_000

    base_g = GenerationManager().get_generation("gen_3")
    scalp_g = apply_mode_to_generation(base_g, "SHORT_SCALP")
    swing_g = apply_mode_to_generation(base_g, "SWING_TREND")
    assert scalp_g.tp_scale_trend < swing_g.tp_scale_trend
    assert scalp_g.breakeven_trigger_r < swing_g.breakeven_trigger_r

    # 4. EvolutionHub ignores experimental batches & evolves incrementally without double-counting
    hub = EvolutionHub(tmp_path / "rt" / "evolution_hub")
    exp_batch = {
        "batch_id": "rand-exp-halfhour",
        "created_at_utc": "2026-11-22 10:00:00 UTC",
        "generation_id": "gen_2",
        "forward_hours": 0.5,
        "risk_pct": 2.0,
        "evolution_eligible": False,
        "quality_flag": "EXPERIMENTAL_SHORT_WINDOW",
        "quality_reason_cn": "0.5h 截断对照",
        "summary": {"total_cases": 1, "traded_cases": 1, "win_rate": 0.0, "avg_r": -0.8},
        "cases": [
            {
                "case_id": "exp_1",
                "symbol": "BTCUSDT",
                "tier": "TIER1_MAINSTREAM",
                "final_decision": "LONG",
                "lead_strategy_id": "STR004_TREND_PULLBACK_5M_RESEARCH",
                "net_r": -0.8,
                "upgrade_module": "STRATEGY_LOGIC",
            }
        ],
    }
    hub.record_backtest_batch(exp_batch)
    st_exp, _ = hub.batch_status("rand-exp-halfhour")
    assert st_exp == "EXPERIMENTAL"
    rd_exp = hub.check_upgrade_readiness()
    assert rd_exp["can_evolve"] is False and rd_exp["excluded_experimental_batches"] == 1

    # Restore eligibility -> delete -> re-add clean batch 1 and evolve Gen-3 -> add batch 2 and evolve Gen-4
    assert hub.set_batch_evolution_eligible("rand-exp-halfhour", True) is True
    assert hub.check_upgrade_readiness()["can_evolve"] is True
    assert hub.delete_batch("rand-exp-halfhour") is True
    assert hub.check_upgrade_readiness()["can_evolve"] is False

    bad_batch = {
        "batch_id": "rand-valid-1",
        "created_at_utc": "2026-11-22 10:05:00 UTC",
        "generation_id": "gen_2",
        "evolution_eligible": True,
        "summary": {"total_cases": 4, "traded_cases": 4, "win_rate": 0.0, "avg_r": -0.5},
        "cases": [
            {
                "case_id": f"v1_{i}",
                "symbol": "BTCUSDT",
                "tier": "TIER1_MAINSTREAM",
                "final_decision": "LONG",
                "lead_strategy_id": "STR004_TREND_PULLBACK_5M_RESEARCH",
                "net_r": -0.35,
                "upgrade_module": "STRATEGY_LOGIC",
                "unit_1u_end": 0.65,
            }
            for i in range(4)
        ],
    }
    hub.record_backtest_batch(bad_batch)
    mgr = GenerationManager()
    g3 = hub.evolve_to_next_generation(parent_gen_id="gen_2", manager=mgr)
    assert g3.strategy_weights["STR004_TREND_PULLBACK_5M_RESEARCH"] < 1.0
    w_after_g3 = g3.strategy_weights["STR004_TREND_PULLBACK_5M_RESEARCH"]

    # Second batch ONLY contains winning STR009 trades -> incremental delta evolution must NOT double-penalize STR004!
    good_batch = {
        "batch_id": "rand-valid-2",
        "created_at_utc": "2026-11-22 10:15:00 UTC",
        "generation_id": "gen_3",
        "evolution_eligible": True,
        "summary": {"total_cases": 3, "traded_cases": 3, "win_rate": 1.0, "avg_r": 1.0},
        "cases": [
            {
                "case_id": f"v2_{i}",
                "symbol": "ETHUSDT",
                "tier": "TIER1_MAINSTREAM",
                "final_decision": "LONG",
                "lead_strategy_id": "STR009_MTF_RESONANCE",
                "net_r": 1.0,
                "upgrade_module": "MATCHED",
                "unit_1u_end": 2.0,
            }
            for i in range(3)
        ],
    }
    hub.record_backtest_batch(good_batch)
    g4 = hub.evolve_to_next_generation(parent_gen_id="gen_3", manager=mgr)
    assert g4.strategy_weights["STR009_MTF_RESONANCE"] > 1.0
    assert g4.strategy_weights["STR004_TREND_PULLBACK_5M_RESEARCH"] == w_after_g3
    assert g4.source_summary["delta_backtest_cases"] == 3
    assert g4.source_summary["backtest_cases"] == 7
