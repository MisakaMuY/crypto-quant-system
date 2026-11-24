"""Causal random blind backtesting & discrepancy attribution engine for quant system v2.

Workflow per sampled case:
1. Sample N distinct coins from the tiered catalog (prioritizing mainstream Tier-1 by default,
   while optionally including Tier-2 active perps and Tier-3 non-perp/training coins).
2. For each coin, sample K random available months and random cut points T.
3. Strictly hide all data after T, run the selected quant generation (profile + dynamic
   29-strategy selector + forecast + adaptive exit/breakeven/trailing) step-by-step after T.
4. Compare predicted/simulated execution against real ground-truth movement after T, diagnose
   which layer needs evolution (DYNAMIC_SELECTOR / STRATEGY_LOGIC / EXIT_AND_TRAIL /
   SELECTOR_THRESHOLD), and persist compact batch summaries into EvolutionHub.
"""

from __future__ import annotations

import math
import os
import random
from collections import Counter, defaultdict
from collections.abc import Callable
from concurrent.futures import as_completed
from concurrent.futures.process import BrokenProcessPool
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np

from app.quant_forecast import build_quant_forecast
from data.catalog_optimizer import (
    TIER_LABELS_CN,
    TIER_WEIGHTS,
    build_or_load_coin_catalog,
    load_coin_month_5m_bundle,
    select_pool_candidates,
)
from strategies_v2.base import MarketContext, StrategySignal, atr
from trader.adaptive_exit import (
    ROUNDTRIP_COST_PCT,
    calibrate_adaptive_exit,
    evaluate_trailing_protection,
    regime_trail_multiplier,
)
from trader.adaptive_leverage import (
    compute_smart_leverage,
    evaluate_leverage_verdict,
    normalize_leverage_mode,
)
from trader.adaptive_selector import (
    CoinSelectionReport,
    evaluate_selected_only,
    needs_immediate_rescan,
    profile_coin,
    select_for_coin,
    signal_to_frozen_plan,
)
from trader.compute_pool import get_process_pool, multiprocessing_enabled, reset_process_pool
from trader.config import TraderSettings
from trader.evolution_hub import EvolutionHub
from trader.generation_manager import GenerationManager, QuantGenerationSpec
from trader.risk import InstrumentSpec
from trader.trading_modes import (
    AUTO_MIXED_MODE_ID,
    DEFAULT_TRADING_MODE_ID,
    TRADING_MODES,
    apply_mode_to_generation,
    apply_mode_to_hold_bars,
    get_trading_mode,
    normalize_trading_mode,
)

COST_FRAC = ROUNDTRIP_COST_PCT / 100.0  # 0.0014


@dataclass(frozen=True)
class RandomBacktestConfig:
    generation_id: str = "gen_2"
    trading_mode: str = DEFAULT_TRADING_MODE_ID
    pool_mode: str = "MAINSTREAM_PRIORITY"
    coin_count: int = 12
    segments_per_coin: int = 2
    first_month: str = "2024-01"
    last_month: str = "2026-09"
    warmup_bars: int = 260
    forward_hours: float = 4.0
    forward_minutes: int | None = None
    risk_pct: float = 2.0
    initial_capital_usdt: float = 100.0
    leverage_mode: str = "dynamic"  # "dynamic" (智能动态杠杆·不超过上限) | "fixed" (固定杠杆)
    leverage: int = 3
    seed: int = 7
    enable_dynamic_switch: bool = True
    enable_smart_exit: bool = True
    enable_adaptive_tp: bool = True
    enable_breakeven: bool = True
    enable_trailing_tp: bool = True
    manual_sl_pct: float = 1.5
    manual_tp_pct: float = 3.0
    store_dir: Path | None = None
    hub_dir: Path | None = None
    record_to_hub: bool = True
    auto_randomized: bool = False
    evolution_eligible: bool | None = None

    @property
    def effective_forward_hours(self) -> float:
        if self.forward_minutes is not None:
            return round(max(30, int(self.forward_minutes)) / 60.0, 2)
        return round(float(self.forward_hours), 2)

    @property
    def forward_bars(self) -> int:
        mins = (
            int(self.forward_minutes)
            if self.forward_minutes is not None
            else int(round(float(self.forward_hours) * 60))
        )
        return max(6, mins // 5)


def evaluate_batch_quality(cfg: RandomBacktestConfig) -> tuple[bool, str, str]:
    """Classify whether a batch is suitable for strategy evolution vs isolated as an A/B stress experiment."""
    mode_spec = get_trading_mode(cfg.trading_mode)
    if cfg.evolution_eligible is False:
        return (
            False,
            "EXPERIMENTAL_MANUAL_EXCLUDED",
            "已勾选「仅实验对照」：本批只展示结果，不会计入策略升级统计",
        )
    if cfg.forward_bars < mode_spec.min_valid_forward_bars:
        min_h = mode_spec.min_valid_forward_bars / 12.0
        return (
            False,
            "EXPERIMENTAL_SHORT_WINDOW",
            f"「{mode_spec.short_label}」验证时长仅 {cfg.effective_forward_hours:g}h（<{min_h:g}h，持仓极易被窗口提前截断），已自动隔离防污染升级",
        )
    if normalize_leverage_mode(cfg.leverage_mode) == "fixed" and int(cfg.leverage) >= 50:
        return (
            False,
            "EXPERIMENTAL_FIXED_HIGH_LEV",
            f"固定高倍杠杆对照（{int(cfg.leverage)}x ≥ 50x，容易人为放大强平噪音），已自动隔离防污染升级",
        )
    return (True, "VALID", f"参数落在「{mode_spec.short_label}」标准有效区间，允许计入策略升级样本库")


def generate_auto_backtest_params(
    store_dir: Path | None = None,
    rng: random.Random | None = None,
    mode_id: str | None = AUTO_MIXED_MODE_ID,
) -> dict[str, Any]:
    """Sample diverse, anti-pollution randomized parameters within the chosen trading mode's safe bounds."""
    r = rng or random.SystemRandom()
    req_mode = normalize_trading_mode(mode_id, allow_auto=True)
    if req_mode == AUTO_MIXED_MODE_ID:
        specs = list(TRADING_MODES.values())
        chosen_mode = r.choices(specs, weights=[m.auto_weight for m in specs], k=1)[0]
    else:
        chosen_mode = get_trading_mode(req_mode)

    pool_choices = [p for p, _ in chosen_mode.auto_pool_choices]
    pool_weights = [w for _, w in chosen_mode.auto_pool_choices]
    pool_mode = r.choices(pool_choices, weights=pool_weights, k=1)[0]

    avail_months: list[str] = []
    avail_count = 0
    try:
        catalog = build_or_load_coin_catalog(store_dir)
        pool_cands = select_pool_candidates(catalog, pool_mode, "2020-01", "2099-12")
        if not pool_cands:
            pool_mode = "MAINSTREAM_PRIORITY"
            pool_cands = select_pool_candidates(catalog, pool_mode, "2020-01", "2099-12")
        avail_count = len(pool_cands)
        month_set = {m for c in pool_cands for m in (c.get("valid_months") or [])}
        avail_months = sorted(month_set)
    except Exception:  # noqa: BLE001
        avail_months = []

    if len(avail_months) >= 2:
        n_m = len(avail_months)
        span = min(n_m, r.randint(min(4, n_m), min(18, n_m)))
        start_idx = r.randint(0, max(0, n_m - span))
        first_month = avail_months[start_idx]
        last_month = avail_months[start_idx + span - 1]
    elif len(avail_months) == 1:
        first_month = last_month = avail_months[0]
    else:
        first_month, last_month = "2024-01", "2026-09"

    lo_c, hi_c = chosen_mode.auto_coin_range
    max_coins = min(hi_c, avail_count) if avail_count > 0 else hi_c
    min_coins = min(lo_c, max_coins) if avail_count > 0 else lo_c
    coin_count = r.randint(max(1, min_coins), max(1, max_coins))
    lo_s, hi_s = chosen_mode.auto_seg_range
    segments_per_coin = r.randint(lo_s, hi_s)
    forward_hours = float(r.choice(chosen_mode.auto_forward_hours))
    risk_pct = float(r.choice(chosen_mode.auto_risk_choices))
    leverage_mode = "dynamic"
    leverage = int(r.choice(chosen_mode.auto_lev_choices))
    seed = r.randint(1, 1_999_999_999)

    return {
        "trading_mode": chosen_mode.mode_id,
        "trading_mode_label": chosen_mode.short_label,
        "auto_mode_source": req_mode,
        "pool_mode": pool_mode,
        "first_month": first_month,
        "last_month": last_month,
        "coin_count": coin_count,
        "segments_per_coin": segments_per_coin,
        "forward_hours": forward_hours,
        "risk_pct": risk_pct,
        "leverage_mode": leverage_mode,
        "leverage": leverage,
        "enable_dynamic_switch": True,
        "enable_smart_exit": True,
        "enable_adaptive_tp": True,
        "enable_breakeven": True,
        "enable_trailing_tp": True,
        "seed": seed,
        "auto_randomized": True,
        "evolution_eligible": True,
    }


@dataclass(frozen=True)
class RandomBlindCaseResult:
    case_id: str
    symbol: str
    tier: str
    tier_cn: str
    evolution_weight: float
    has_okx_perp: bool
    month: str
    cut_time_utc: str
    cut_ts_ms: int
    regime_at_t: str
    predicted_direction: str
    predicted_confidence: float
    predicted_change_pct: float
    initial_strategies: list[str]
    lead_strategy_id: str
    lead_strategy_name: str
    dynamic_switches: int
    switch_trace: list[str]
    final_decision: str
    entry_price: float
    stop_price: float
    tp_price: float
    exit_price: float
    exit_reason: str
    actual_change_pct: float
    actual_max_up_pct: float
    actual_max_down_pct: float
    actual_regime_post: str
    trade_mfe_r: float
    trade_mae_r: float
    net_r: float
    net_pnl_usdt: float
    net_return_pct: float
    direction_correct: bool
    discrepancy_code: str
    upgrade_module: str
    diagnosis_cn: str
    unit_1u_end: float = 1.0
    enable_smart_exit: bool = True
    exit_mode: str = "SMART_ADAPTIVE"
    target_r_planned: float = 0.0
    breakeven_triggered: bool = False
    trailing_triggered: bool = False
    mfe_capture_ratio: float = 0.0
    smart_exit_verdict: str = "NO_TRADE"
    leverage_mode: str = "dynamic"
    max_leverage: int = 3
    used_leverage: int = 3
    liq_triggered: bool = False
    leverage_verdict: str = "NO_TRADE"
    leverage_reason_cn: str = ""


def _format_exit_mode(cfg: RandomBacktestConfig) -> str:
    if not cfg.enable_smart_exit:
        return f"MANUAL_SL{cfg.manual_sl_pct:g}_TP{cfg.manual_tp_pct:g}"
    if cfg.enable_adaptive_tp and cfg.enable_breakeven and cfg.enable_trailing_tp:
        return "SMART_ADAPTIVE"
    parts = [
        lbl
        for on, lbl in (
            (cfg.enable_adaptive_tp, "自适应TP"),
            (cfg.enable_breakeven, "保本"),
            (cfg.enable_trailing_tp, "ATR追踪"),
        )
        if on
    ]
    return f"SMART({'+'.join(parts) if parts else '纯策略'})"


def _evaluate_smart_exit_verdict(
    *,
    enable_smart_exit: bool,
    pos_side: str,
    exit_reason: str,
    net_r: float,
    trade_mfe_r: float,
    target_r_planned: float,
    breakeven_trigger_r: float,
    entry_px: float,
    risk_dist: float,
    exit_bar: int,
    end_idx: int,
    h: Any,
    lo: Any,
) -> tuple[float, str]:
    """Evaluate post-exit counterfactual smart-exit verdict and MFE capture ratio."""
    if pos_side not in {"LONG", "SHORT"} or entry_px <= 0 or risk_dist <= 0:
        return 0.0, "NO_TRADE"

    mfe_capture = round(max(-1.0, min(1.5, net_r / trade_mfe_r)), 3) if trade_mfe_r > 0.1 else 0.0
    if not enable_smart_exit:
        return mfe_capture, "MANUAL_EXIT"

    post_best_r = net_r
    if exit_bar < end_idx:
        dir_f = 1.0 if pos_side == "LONG" else -1.0
        post_hi = h[exit_bar + 1 : end_idx + 1]
        post_lo = lo[exit_bar + 1 : end_idx + 1]
        post_fav = dir_f * ((post_hi if dir_f > 0 else post_lo) - entry_px) / risk_dist
        if len(post_fav):
            post_best_r = max(net_r, float(post_fav.max()))

    reason_u = (exit_reason or "").upper()
    if reason_u in {"TRAILING_TP", "BREAKEVEN_LOCK"} or reason_u.startswith("ADAPTIVE_FLIP"):
        if post_best_r >= max(net_r + 0.65, target_r_planned * 0.95) and net_r < trade_mfe_r * 0.65:
            return mfe_capture, "SMART_TOO_TIGHT"
        return mfe_capture, "SMART_SAVED_PROFIT"
    if reason_u == "TAKE_PROFIT":
        return mfe_capture, "SMART_TP_HIT"
    if trade_mfe_r >= max(0.75, breakeven_trigger_r) and net_r <= 0.05:
        return mfe_capture, "SMART_GIVEBACK_LATE"
    if net_r >= 0.25:
        return mfe_capture, "SMART_SAVED_PROFIT"
    if reason_u == "WINDOW_END":
        return mfe_capture, "WINDOW_CUTOFF"
    return mfe_capture, "SMART_DIRECT_SL"


def _make_generic_spec(symbol: str, ref_price: float) -> InstrumentSpec:
    # Choose realistic tick precision proportional to coin price
    if ref_price >= 1000:
        tick = Decimal("0.1")
    elif ref_price >= 10:
        tick = Decimal("0.001")
    elif ref_price >= 0.5:
        tick = Decimal("0.0001")
    else:
        tick = Decimal("0.000001")
    return InstrumentSpec(
        inst_id=symbol,
        ct_val=Decimal("1"),
        ct_mult=Decimal("1"),
        lot_sz=Decimal("0.001"),
        min_sz=Decimal("0.001"),
        tick_sz=tick,
    )


def _sample_coins(
    candidates: list[dict[str, Any]],
    pool_mode: str,
    coin_count: int,
    rng: random.Random,
) -> list[dict[str, Any]]:
    if not candidates:
        return []
    target = min(coin_count, len(candidates))

    if pool_mode == "MAINSTREAM_PRIORITY":
        t1 = [c for c in candidates if c.get("tier") == "TIER1_MAINSTREAM"]
        t2 = [c for c in candidates if c.get("tier") == "TIER2_ACTIVE_PERP"]
        rng.shuffle(t1)
        rng.shuffle(t2)
        n_t1 = min(len(t1), max(1, int(round(target * 0.80)))) if t2 else min(len(t1), target)
        picked = t1[:n_t1]
        rem = target - len(picked)
        if rem > 0 and t2:
            picked.extend(t2[: min(len(t2), rem)])
            rem = target - len(picked)
        if rem > 0 and len(t1) > n_t1:
            picked.extend(t1[n_t1 : n_t1 + rem])
        return picked

    shuffled = list(candidates)
    rng.shuffle(shuffled)
    return shuffled[:target]


def _compute_ground_truth(
    close_arr: np.ndarray,
    high_arr: np.ndarray,
    low_arr: np.ndarray,
    open_arr: np.ndarray,
    vol_arr: np.ndarray,
    ts_arr: np.ndarray,
    fr_arr: np.ndarray,
    symbol: str,
    cut_idx: int,
    end_idx: int,
) -> tuple[float, float, float, str, float]:
    c0 = float(close_arr[cut_idx])
    c_end = float(close_arr[end_idx])
    post_hi = float(np.max(high_arr[cut_idx + 1 : end_idx + 1]))
    post_lo = float(np.min(low_arr[cut_idx + 1 : end_idx + 1]))
    actual_chg = ((c_end - c0) / c0 * 100.0) if c0 > 0 else 0.0
    actual_up = max(0.0, (post_hi - c0) / c0 * 100.0) if c0 > 0 else 0.0
    actual_dn = max(0.0, (c0 - post_lo) / c0 * 100.0) if c0 > 0 else 0.0

    # Post-T regime snapshot (strictly for post-mortem diagnosis, never seen during replay)
    post_slice = slice(max(0, cut_idx - 20), end_idx + 1)
    post_ctx = MarketContext(
        inst_id=symbol,
        ts_ms=ts_arr[post_slice],
        open=open_arr[post_slice],
        high=high_arr[post_slice],
        low=low_arr[post_slice],
        close=close_arr[post_slice],
        volume=vol_arr[post_slice],
        funding_rate=float(fr_arr[end_idx]),
    )
    post_prof = profile_coin(post_ctx)
    atr_arr = atr(high_arr[: cut_idx + 1], low_arr[: cut_idx + 1], close_arr[: cut_idx + 1], 14)
    atr_pct = (float(atr_arr[-1]) / c0 * 100.0) if (c0 > 0 and not np.isnan(atr_arr[-1])) else 0.5
    return actual_chg, actual_up, actual_dn, post_prof.primary_regime, atr_pct


def _diagnose_case(
    *,
    decision: str,
    predicted_dir: str,
    regime_at_t: str,
    actual_regime_post: str,
    actual_chg: float,
    actual_up: float,
    actual_dn: float,
    atr_pct_at_t: float,
    net_r: float,
    net_pnl_usdt: float,
    trade_mfe_r: float,
    dynamic_switches: int,
    initial_strategies: list[str],
    lead_strategy_id: str,
    lead_strategy_name: str,
    forecast_chg: float | None = None,
    exit_reason: str = "",
) -> tuple[bool, str, str, str]:
    fc_chg = float(forecast_chg) if forecast_chg is not None else actual_chg
    pred_sign = 1 if ("多" in predicted_dir or decision == "LONG") else (-1 if ("空" in predicted_dir or decision == "SHORT") else 0)
    act_sign = 1 if fc_chg > 0.15 else (-1 if fc_chg < -0.15 else 0)
    dir_ok = (pred_sign == act_sign) or (pred_sign == 0 and abs(fc_chg) < 1.2)

    if decision in {"LONG", "SHORT"}:
        if net_r > 0:
            return (
                True,
                "PROFIT_MATCHED",
                "MATCHED",
                f"预测与真实走势吻合，{lead_strategy_name or lead_strategy_id} 盈利 {net_r:+.2f}R ({net_pnl_usdt:+.2f}U)",
            )
        if exit_reason == "WINDOW_END" and abs(net_r) < 0.35 and trade_mfe_r < 0.75:
            return (
                dir_ok,
                "WINDOW_CUTOFF",
                "MATCHED",
                f"测试窗口截止时仓位尚未走完周期({net_r:+.2f}R)，不归咎策略或择策失效",
            )
        if trade_mfe_r >= 0.75:
            return (
                dir_ok,
                "PROFIT_GIVEBACK",
                "EXIT_AND_TRAIL",
                f"方向正确且盘中曾浮盈 +{trade_mfe_r:.2f}R，未及时保本/追踪锁利导致回吐亏 {net_r:+.2f}R",
            )
        if regime_at_t != actual_regime_post:
            return (
                False,
                "REGIME_SHIFT_LAG",
                "DYNAMIC_SELECTOR",
                f"T后状态由 {regime_at_t} 切为 {actual_regime_post}，动态择策切换偏慢或错配({lead_strategy_name})",
            )
        return (
            False,
            "FALSE_SIGNAL_STOP",
            "STRATEGY_LOGIC",
            f"子策略 {lead_strategy_id} ({lead_strategy_name}) 在 {regime_at_t} 下发出假信号，入场即承压(MFE仅+{trade_mfe_r:.2f}R)",
        )

    # NO_TRADE case: check if a clean directional move was missed
    clean_threshold = max(1.8, 3.0 * atr_pct_at_t)
    dominant = max(actual_up, actual_dn)
    adverse = max(0.25, min(actual_up, actual_dn))
    is_clean_move = abs(actual_chg) >= clean_threshold and (dominant / adverse) >= 2.0
    if is_clean_move:
        if not initial_strategies:
            return (
                False,
                "MISSED_CLEAN_TREND",
                "SELECTOR_THRESHOLD",
                f"真实走出单边行情({actual_chg:+.2f}%)，但择策质量门槛过严导致观望漏单",
            )
        return (
            False,
            "MISSED_CONSENSUS_LAG",
            "DYNAMIC_SELECTOR",
            f"真实走出单边({actual_chg:+.2f}%)，已选策略分歧/动态响应慢未触发入场共识",
        )

    return (
        True,
        "AVOIDED_CHOP",
        "MATCHED",
        f"T后震荡无序(变动{actual_chg:+.2f}%)，系统保持空仓正确避险",
    )


def _simulate_blind_case(
    task: dict[str, Any],
    cfg: RandomBacktestConfig,
    gen: QuantGenerationSpec,
    btc_cache: dict[str, dict[str, Any]] | None = None,
    cancel_event: Any = None,
) -> RandomBlindCaseResult:
    symbol: str = task["symbol"]
    month: str = task["month"]
    tier: str = task["tier"]
    tier_cn: str = TIER_LABELS_CN.get(tier, tier)
    weight: float = float(task.get("evolution_weight", TIER_WEIGHTS.get(tier, 0.5)))
    has_okx_perp: bool = bool(task.get("has_okx_perp", True))

    bundle = load_coin_month_5m_bundle(symbol, month, cfg.store_dir, prev_month_warmup=cfg.warmup_bars + 20)
    ts_all: np.ndarray = bundle["ts_ms"]
    o_all: np.ndarray = bundle["open"]
    h_all: np.ndarray = bundle["high"]
    l_all: np.ndarray = bundle["low"]
    c_all: np.ndarray = bundle["close"]
    v_all: np.ndarray = bundle["volume"]
    fr_all: np.ndarray = bundle["funding"]
    prefix_len: int = int(bundle["prefix_len"])

    fwd = cfg.forward_bars
    warmup = cfg.warmup_bars
    min_cut = max(warmup, prefix_len)
    max_cut = len(ts_all) - fwd - 3
    if max_cut <= min_cut:
        min_cut = warmup
    cut_idx = int(task["cut_frac"] * max(0, max_cut - min_cut)) + min_cut
    cut_idx = max(warmup, min(cut_idx, len(ts_all) - fwd - 2))

    # Extract causal slice [s0 .. cut_idx + fwd + 1]
    s0 = max(0, cut_idx - warmup)
    e0 = min(len(ts_all), cut_idx + fwd + 2)
    ts = ts_all[s0:e0]
    o = o_all[s0:e0]
    h = h_all[s0:e0]
    lo = l_all[s0:e0]
    c = c_all[s0:e0]
    v = v_all[s0:e0]
    fr = fr_all[s0:e0]
    t_cut = cut_idx - s0
    end_idx = min(len(c) - 2, t_cut + fwd)

    # Align BTC close causally if symbol != BTCUSDT (best-effort)
    btc_aligned: np.ndarray | None = None
    if symbol != "BTCUSDT":
        try:
            btc_b = (
                btc_cache.get(month)
                if (btc_cache is not None and month in btc_cache)
                else load_coin_month_5m_bundle("BTCUSDT", month, cfg.store_dir, prev_month_warmup=cfg.warmup_bars + 20)
            )
            if btc_b is not None:
                btc_ts = btc_b["ts_ms"]
                btc_cl = btc_b["close"]
                if len(btc_ts) > 0:
                    pos = np.searchsorted(btc_ts, ts)
                    clipped = np.minimum(pos, len(btc_ts) - 1)
                    matched = (pos < len(btc_ts)) & (btc_ts[clipped] == ts)
                    if np.all(matched):
                        cand = btc_cl[clipped]
                        if np.all(np.isfinite(cand)):
                            btc_aligned = cand
        except Exception:  # noqa: BLE001
            btc_aligned = None

    def _ctx_up_to(bar_idx: int) -> MarketContext:
        w0 = max(0, bar_idx + 1 - max(260, warmup))
        sl = slice(w0, bar_idx + 1)
        return MarketContext(
            inst_id=symbol,
            ts_ms=ts[sl],
            open=o[sl],
            high=h[sl],
            low=lo[sl],
            close=c[sl],
            volume=v[sl],
            funding_rate=float(fr[bar_idx]),
            btc_close=btc_aligned[sl] if btc_aligned is not None else None,
        )

    # 1. At-T prediction (strictly knowing only <= t_cut)
    mode_spec = get_trading_mode(cfg.trading_mode)
    eff_gen = apply_mode_to_generation(gen, cfg.trading_mode)
    ctx_t = _ctx_up_to(t_cut)
    fc_horizon = min(mode_spec.forecast_horizon_bars, fwd)
    forecast = build_quant_forecast(
        symbol,
        (),
        funding_rate=float(fr[t_cut]),
        top_k=0,
        horizon_bars=fc_horizon,
        generation=eff_gen,
        ctx_override=ctx_t,
    )
    report: CoinSelectionReport = forecast.report
    regime_at_t = report.profile.primary_regime
    init_strats = [r.catalog_ref for r in report.selected_strategies]
    init_ids = [r.strategy_id for r in report.selected_strategies]

    use_adaptive_tp = cfg.enable_smart_exit and cfg.enable_adaptive_tp
    use_be = cfg.enable_smart_exit and cfg.enable_breakeven
    use_trail = cfg.enable_smart_exit and cfg.enable_trailing_tp

    sim_settings = TraderSettings(
        mode="demo",
        trading_mode=mode_spec.mode_id,
        leverage_mode=normalize_leverage_mode(cfg.leverage_mode),
        leverage=cfg.leverage,
        order_type="market",
        sizing_mode="risk_pct",
        risk_pct=cfg.risk_pct,
        use_smart_exit=cfg.enable_smart_exit,
        manual_sl_pct=cfg.manual_sl_pct,
        manual_tp_pct=cfg.manual_tp_pct,
        enable_adaptive_exit=use_adaptive_tp,
        min_fee_multiple=eff_gen.min_fee_multiple,
        enable_breakeven=use_be,
        breakeven_trigger_r=eff_gen.breakeven_trigger_r,
        enable_trailing_tp=use_trail,
        trailing_trigger_r=eff_gen.trailing_trigger_r,
    )
    spec = _make_generic_spec(symbol, float(c[t_cut]))

    # 2. Causal bar-by-bar progression after T (simulating dynamic switching + 1st real trade)
    dynamic_switches = 0
    switch_trace: list[str] = [f"T:{regime_at_t}({','.join(init_strats[:3]) or '观望'})"]
    last_rescan_k = t_cut
    # Align scheduled rescan rhythm with selected trading mode cadence while bounding multi-day horizons
    sched_cadence = max(2, min(int(eff_gen.rescan_interval_bars), max(2, mode_spec.rescan_min // 5)), fwd // 18)

    in_pos = False
    pos_side = "NO_TRADE"
    entry_px = 0.0
    stop_px = 0.0
    tp_px = 0.0
    risk_dist = 0.0
    trail_mult = 1.0
    entry_bar_k = t_cut
    hold_end_k = end_idx
    stagnation_bars = 9
    lead_id = report.consensus_signal.strategy_id if report.consensus_signal else ""
    lead_name = next((r.name for r in report.selected_strategies if r.strategy_id == lead_id), lead_id)

    peak_px = 0.0
    trail_stop: float | None = None
    be_armed = False
    trailing_triggered = False
    target_r_planned = 0.0
    exit_bar = end_idx
    trade_mfe_r = 0.0
    trade_mae_r = 0.0
    exit_px = 0.0
    exit_reason = "NO_TRADE"
    trade_done = False
    lev_mode_norm = normalize_leverage_mode(cfg.leverage_mode)
    used_leverage = int(cfg.leverage)
    leverage_reason_cn = ""
    liq_triggered = False
    liq_price = 0.0

    def _try_open_from_report(rep: CoinSelectionReport, dec_idx: int) -> None:
        nonlocal in_pos, pos_side, entry_px, stop_px, tp_px, risk_dist, trail_mult
        nonlocal entry_bar_k, hold_end_k, stagnation_bars, lead_id, lead_name, peak_px, trail_stop, be_armed
        nonlocal trailing_triggered, target_r_planned
        nonlocal used_leverage, leverage_reason_cn, liq_price
        sig: StrategySignal | None = rep.consensus_signal
        if sig is None or sig.side not in {"LONG", "SHORT"}:
            return
        if dec_idx + 1 > end_idx:
            return
        open_next = float(o[dec_idx + 1])
        if open_next <= 0:
            return
        dir_f = 1.0 if sig.side == "LONG" else -1.0

        if cfg.enable_smart_exit:
            if sig.stop_price <= 0:
                return
            # Keep stop distance reasonable and strictly valid relative to next bar open
            if dir_f * (open_next - sig.stop_price) <= 0:
                return
            stop_pct = abs(open_next - sig.stop_price) / open_next * 100.0
            if stop_pct < 0.05 or stop_pct > 12.0:
                return

            if use_adaptive_tp:
                plan = signal_to_frozen_plan(symbol, int(ts[dec_idx]), sig, trading_mode=cfg.trading_mode)
                ctx_dec = _ctx_up_to(dec_idx)
                cal = calibrate_adaptive_exit(
                    plan=plan,
                    profile=rep.profile,
                    ctx=ctx_dec,
                    spec=spec,
                    settings=sim_settings,
                    mark_price=Decimal(f"{open_next:.8f}"),
                    generation=eff_gen,
                )
                if not cal.fee_floor_ok:
                    return
                cal_stop_px = float(cal.stop_price)
                cal_tp_px = float(cal.take_profit_price)
                cal_trail_mult = cal.trail_atr_mult
            else:
                cal_stop_px = float(sig.stop_price)
                r_dist = abs(open_next - cal_stop_px)
                eff_r = max(0.8, float(sig.target_r or 1.5))
                cal_tp_px = open_next + dir_f * eff_r * r_dist
                if cal_tp_px <= 0:
                    return
                cal_trail_mult = max(0.5, regime_trail_multiplier(rep.profile) * float(eff_gen.trail_atr_scale))
        else:
            if cfg.manual_sl_pct > 0:
                cal_stop_px = open_next * (1.0 - dir_f * (cfg.manual_sl_pct / 100.0))
            else:
                if sig.stop_price <= 0 or dir_f * (open_next - sig.stop_price) <= 0:
                    return
                stop_pct = abs(open_next - sig.stop_price) / open_next * 100.0
                if stop_pct < 0.05 or stop_pct > 12.0:
                    return
                cal_stop_px = float(sig.stop_price)

            if cal_stop_px <= 0 or dir_f * (open_next - cal_stop_px) <= 0:
                return
            r_dist = abs(open_next - cal_stop_px)
            if cfg.manual_tp_pct > 0:
                cal_tp_px = open_next * (1.0 + dir_f * (cfg.manual_tp_pct / 100.0))
            else:
                eff_r = max(0.8, float(sig.target_r or 1.5))
                cal_tp_px = open_next + dir_f * eff_r * r_dist
            if cal_tp_px <= 0:
                return
            cal_trail_mult = 1.0

        lev_dec = compute_smart_leverage(
            max_leverage=cfg.leverage,
            leverage_mode=lev_mode_norm,
            entry_price=open_next,
            stop_price=cal_stop_px,
            atr_pct=float(rep.profile.atr_pct),
            regime=rep.profile.primary_regime,
            confidence=float(sig.confidence),
            tier=tier,
            margin_mode="isolated",
            generation=eff_gen,
        )
        used_leverage = lev_dec.leverage
        leverage_reason_cn = lev_dec.reason_cn
        liq_dist = open_next * (0.90 / max(1, used_leverage))
        liq_price = open_next - dir_f * liq_dist

        in_pos = True
        pos_side = sig.side
        entry_px = open_next
        stop_px = cal_stop_px
        tp_px = cal_tp_px
        risk_dist = abs(entry_px - stop_px)
        target_r_planned = round(abs(tp_px - entry_px) / risk_dist, 3) if risk_dist > 0 else 0.0
        trail_mult = cal_trail_mult
        hold_b, stagnation_bars = apply_mode_to_hold_bars(sig.hold_bars, cfg.trading_mode)
        entry_bar_k = dec_idx + 1
        hold_end_k = entry_bar_k + hold_b
        lead_id = sig.strategy_id
        lead_name = next((r.name for r in rep.selected_strategies if r.strategy_id == lead_id), lead_id)
        peak_px = entry_px
        trail_stop = None
        be_armed = False
        trailing_triggered = False

    # Check if T itself triggers an immediate entry on T+1 open
    _try_open_from_report(report, t_cut)

    atr_full = atr(h, lo, c, 14)

    for k in range(t_cut + 1, end_idx + 1):
        # A. Manage active position on bar k (strictly conservative intrabar SL before TP before trail advance)
        if in_pos:
            bar_hi = float(h[k])
            bar_lo = float(lo[k])
            bar_cl = float(c[k])
            dir_f = 1.0 if pos_side == "LONG" else -1.0

            fav_bar_r = dir_f * ((bar_hi if dir_f > 0 else bar_lo) - entry_px) / risk_dist
            adv_bar_r = dir_f * ((bar_lo if dir_f > 0 else bar_hi) - entry_px) / risk_dist
            trade_mfe_r = max(trade_mfe_r, fav_bar_r)
            trade_mae_r = min(trade_mae_r, adv_bar_r)

            active_stop = stop_px
            stop_lbl = "STOP_LOSS"
            if trail_stop is not None:
                if (dir_f > 0 and trail_stop > active_stop) or (dir_f < 0 and trail_stop < active_stop):
                    active_stop = trail_stop
                    peak_r_now = dir_f * (peak_px - entry_px) / risk_dist
                    stop_lbl = "TRAILING_TP" if peak_r_now >= eff_gen.trailing_trigger_r else "BREAKEVEN_LOCK"

            # Check if isolated liquidation triggers BEFORE active stop (e.g. high fixed leverage)
            liq_before_sl = False
            if liq_price > 0:
                if dir_f > 0 and liq_price > active_stop and bar_lo <= liq_price:
                    liq_before_sl = True
                elif dir_f < 0 and liq_price < active_stop and bar_hi >= liq_price:
                    liq_before_sl = True
            if liq_before_sl:
                exit_px = liq_price
                exit_reason = "LIQUIDATED"
                liq_triggered = True
                in_pos = False
                trade_done = True
                exit_bar = k
                break

            sl_hit = (bar_lo <= active_stop) if dir_f > 0 else (bar_hi >= active_stop)
            tp_hit = (bar_hi >= tp_px) if dir_f > 0 else (bar_lo <= tp_px)
            if sl_hit:
                exit_px = active_stop
                exit_reason = stop_lbl
                if stop_lbl == "TRAILING_TP":
                    trailing_triggered = True
                in_pos = False
                trade_done = True
                exit_bar = k
                break
            if tp_hit:
                exit_px = tp_px
                exit_reason = "TAKE_PROFIT"
                in_pos = False
                trade_done = True
                exit_bar = k
                break

            if k >= hold_end_k:
                exit_px = bar_cl
                exit_reason = "HOLD_TIMEOUT"
                in_pos = False
                trade_done = True
                exit_bar = k
                break

            if cfg.enable_smart_exit and risk_dist > 0 and (k - entry_bar_k) >= stagnation_bars:
                cur_r = dir_f * (bar_cl - entry_px) / risk_dist
                if trade_mfe_r < 0.45 and cur_r < 0.25:
                    exit_px = bar_cl
                    exit_reason = "STAGNATION_EXIT"
                    in_pos = False
                    trade_done = True
                    exit_bar = k
                    break

            if use_be or use_trail:
                # Advance breakeven / trailing stop AFTER bar k closes safely (applies bar k+1)
                a_val = float(atr_full[k]) if not math.isnan(float(atr_full[k])) else 0.0
                td = evaluate_trailing_protection(
                    side=pos_side,
                    entry_price=Decimal(f"{entry_px:.8f}"),
                    stop_price=Decimal(f"{stop_px:.8f}"),
                    mark_price=Decimal(f"{(bar_hi if dir_f > 0 else bar_lo):.8f}"),
                    peak_price=Decimal(f"{peak_px:.8f}"),
                    current_trail_stop=Decimal(f"{trail_stop:.8f}") if trail_stop is not None else None,
                    breakeven_armed=be_armed,
                    atr_val=a_val,
                    trail_atr_mult=trail_mult,
                    settings=sim_settings,
                    generation=eff_gen,
                )
                peak_px = float(td.peak_price)
                trail_stop = float(td.trail_stop_price) if td.trail_stop_price is not None else None
                be_armed = td.breakeven_armed
                if trail_stop is not None and td.peak_r >= eff_gen.trailing_trigger_r:
                    trailing_triggered = True

                if trail_stop is not None and be_armed:
                    if (dir_f > 0 and bar_cl <= trail_stop) or (dir_f < 0 and bar_cl >= trail_stop):
                        exit_px = bar_cl
                        exit_reason = "TRAILING_TP" if td.peak_r >= eff_gen.trailing_trigger_r else "BREAKEVEN_LOCK"
                        if exit_reason == "TRAILING_TP":
                            trailing_triggered = True
                        in_pos = False
                        trade_done = True
                        exit_bar = k
                        break

        # B. Causal strategy re-evaluation on closed bar k (seeing ONLY <= k)
        if k >= end_idx or trade_done:
            continue
        if cancel_event is not None and cancel_event.is_set():
            break

        ctx_k = _ctx_up_to(k)
        if cfg.enable_dynamic_switch:
            due = (not in_pos) and ((k - last_rescan_k) >= sched_cadence)
            shift_reason = None
            if not due and (k - t_cut) % 3 == 0:
                cur_prof = profile_coin(ctx_k)
                shift_reason = needs_immediate_rescan(
                    report.profile,
                    cur_prof,
                    ctx_k,
                    volatility_spike_atr_mult=eff_gen.volatility_spike_atr_mult,
                )
            if due or shift_reason:
                new_rep = select_for_coin(
                    ctx_k,
                    top_k=0,
                    lookback_bars=min(mode_spec.lookback_bars, ctx_k.n - 20),
                    parallel=False,
                    generation=eff_gen,
                )
                new_ids = [r.strategy_id for r in new_rep.selected_strategies]
                if new_ids != init_ids and new_ids != [r.strategy_id for r in report.selected_strategies]:
                    dynamic_switches += 1
                    tag = shift_reason or "定时重选"
                    new_refs = ",".join(r.catalog_ref for r in new_rep.selected_strategies[:3]) or "观望"
                    if len(switch_trace) < 5:
                        switch_trace.append(f"+{(k - t_cut) * 5}m[{tag}->{new_refs}]")
                report = new_rep
                last_rescan_k = k
            else:
                report = evaluate_selected_only(ctx_k, report, consensus_threshold=eff_gen.consensus_threshold)
        else:
            report = evaluate_selected_only(ctx_k, report, consensus_threshold=eff_gen.consensus_threshold)

        # Dynamic opposite consensus flip exit
        if in_pos and report.consensus_side in {"LONG", "SHORT"} and report.consensus_side != pos_side and report.consensus_score >= 0.70:
            exit_px = float(o[k + 1]) if k + 1 <= end_idx else float(c[k])
            exit_reason = f"ADAPTIVE_FLIP({report.consensus_side})"
            in_pos = False
            trade_done = True
            exit_bar = k
            break

        if not in_pos and not trade_done:
            _try_open_from_report(report, k)

    if in_pos and not trade_done:
        exit_px = float(c[end_idx])
        exit_reason = "WINDOW_END"
        trade_done = True
        exit_bar = end_idx

    # 3. Compute trade PnL & R (model equity, risk_pct per trade, isolated leverage cap)
    base_cap = max(1.0, float(cfg.initial_capital_usdt))
    net_r = 0.0
    net_ret_pct = 0.0
    net_pnl_usdt = 0.0
    unit_1u_end = 1.0
    if pos_side in {"LONG", "SHORT"} and entry_px > 0 and risk_dist > 0 and exit_px > 0:
        dir_f = 1.0 if pos_side == "LONG" else -1.0
        gross_pct = dir_f * (exit_px - entry_px) / entry_px
        net_ret_pct = (gross_pct - COST_FRAC) * 100.0
        net_r = (dir_f * (exit_px - entry_px) - entry_px * COST_FRAC) / risk_dist
        unit_1u_end = round(max(0.0, 1.0 + net_r), 3)
        # Account PnL respects isolated leverage cap: notional <= base_cap * used_leverage
        stop_frac = risk_dist / entry_px
        raw_notional = (base_cap * (cfg.risk_pct / 100.0)) / max(stop_frac + 0.001, 1e-6)
        capped_notional = min(raw_notional, base_cap * max(1, used_leverage))
        if liq_triggered:
            margin_used = capped_notional / max(1, used_leverage)
            net_pnl_usdt = -margin_used
        else:
            net_pnl_usdt = capped_notional * (gross_pct - COST_FRAC)
        if not lead_name:
            lead_name = lead_id
    else:
        pos_side = "NO_TRADE"
        if report.selected_strategies:
            lead_id = report.selected_strategies[0].strategy_id
            lead_name = report.selected_strategies[0].name

    # 4. Ground truth & 4-module discrepancy attribution (score forecast at matching horizon)
    actual_chg, actual_up, actual_dn, actual_post_reg, atr_pct_t = _compute_ground_truth(
        c, h, lo, o, v, ts, fr, symbol, t_cut, end_idx
    )
    fc_end_idx = min(end_idx, t_cut + fc_horizon)
    c_cut = float(c[t_cut])
    fc_actual_chg = ((float(c[fc_end_idx]) - c_cut) / c_cut * 100.0) if c_cut > 0 else actual_chg
    dir_ok, disc_code, mod, diag_cn = _diagnose_case(
        decision=pos_side,
        predicted_dir=forecast.direction,
        regime_at_t=regime_at_t,
        actual_regime_post=actual_post_reg,
        actual_chg=actual_chg,
        actual_up=actual_up,
        actual_dn=actual_dn,
        atr_pct_at_t=atr_pct_t,
        net_r=net_r,
        net_pnl_usdt=net_pnl_usdt,
        trade_mfe_r=trade_mfe_r,
        dynamic_switches=dynamic_switches,
        initial_strategies=init_strats,
        lead_strategy_id=lead_id,
        lead_strategy_name=lead_name,
        forecast_chg=fc_actual_chg,
        exit_reason=exit_reason,
    )

    cut_ts_ms = int(ts[t_cut])
    cut_utc = datetime.fromtimestamp(cut_ts_ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")
    mfe_capture_ratio, smart_exit_verdict = _evaluate_smart_exit_verdict(
        enable_smart_exit=cfg.enable_smart_exit,
        pos_side=pos_side,
        exit_reason=exit_reason,
        net_r=net_r,
        trade_mfe_r=trade_mfe_r,
        target_r_planned=target_r_planned,
        breakeven_trigger_r=eff_gen.breakeven_trigger_r,
        entry_px=entry_px,
        risk_dist=risk_dist,
        exit_bar=exit_bar,
        end_idx=end_idx,
        h=h,
        lo=lo,
    )
    lev_verdict = (
        evaluate_leverage_verdict(
            leverage_mode=lev_mode_norm,
            max_leverage=cfg.leverage,
            used_leverage=used_leverage,
            net_r=net_r,
            trade_mae_r=trade_mae_r,
            stop_pct=(risk_dist / entry_px * 100.0) if (entry_px > 0 and risk_dist > 0) else 0.0,
            liq_triggered=liq_triggered,
        )
        if pos_side in {"LONG", "SHORT"}
        else "NO_TRADE"
    )
    return RandomBlindCaseResult(
        case_id=f"{symbol}:{month}:{cut_ts_ms}",
        symbol=symbol,
        tier=tier,
        tier_cn=tier_cn,
        evolution_weight=weight,
        has_okx_perp=has_okx_perp,
        month=month,
        cut_time_utc=cut_utc,
        cut_ts_ms=cut_ts_ms,
        regime_at_t=regime_at_t,
        predicted_direction=forecast.direction,
        predicted_confidence=round(forecast.confidence, 1),
        predicted_change_pct=round(forecast.expected_change_pct, 2),
        initial_strategies=init_strats,
        lead_strategy_id=lead_id,
        lead_strategy_name=lead_name,
        dynamic_switches=dynamic_switches,
        switch_trace=switch_trace,
        final_decision=pos_side,
        entry_price=round(entry_px, 6),
        stop_price=round(stop_px, 6),
        tp_price=round(tp_px, 6),
        exit_price=round(exit_px, 6),
        exit_reason=exit_reason,
        actual_change_pct=round(actual_chg, 2),
        actual_max_up_pct=round(actual_up, 2),
        actual_max_down_pct=round(actual_dn, 2),
        actual_regime_post=actual_post_reg,
        trade_mfe_r=round(trade_mfe_r, 2),
        trade_mae_r=round(trade_mae_r, 2),
        net_r=round(net_r, 3),
        net_pnl_usdt=round(net_pnl_usdt, 2),
        net_return_pct=round(net_ret_pct, 2),
        direction_correct=dir_ok,
        discrepancy_code=disc_code,
        upgrade_module=mod,
        diagnosis_cn=diag_cn,
        unit_1u_end=unit_1u_end,
        enable_smart_exit=cfg.enable_smart_exit,
        exit_mode=_format_exit_mode(cfg),
        target_r_planned=target_r_planned,
        breakeven_triggered=be_armed,
        trailing_triggered=trailing_triggered,
        mfe_capture_ratio=mfe_capture_ratio,
        smart_exit_verdict=smart_exit_verdict,
        leverage_mode=lev_mode_norm,
        max_leverage=int(cfg.leverage),
        used_leverage=int(used_leverage),
        liq_triggered=liq_triggered,
        leverage_verdict=lev_verdict,
        leverage_reason_cn=leverage_reason_cn,
    )


def _run_blind_case_worker(
    payload: tuple[dict[str, Any], RandomBacktestConfig, QuantGenerationSpec],
) -> RandomBlindCaseResult:
    task, cfg, gen = payload
    return _simulate_blind_case(task, cfg, gen, btc_cache=None, cancel_event=None)


def run_random_blind_backtest(
    cfg: RandomBacktestConfig,
    on_progress: Callable[[int, int, str], None] | None = None,
    cancel_event: Any = None,
) -> dict[str, Any]:
    """Execute randomized blind backtest batch and record compact results into EvolutionHub."""
    rng = random.Random(cfg.seed)
    gen = GenerationManager().get_generation(cfg.generation_id)
    catalog = build_or_load_coin_catalog(cfg.store_dir)
    candidates = select_pool_candidates(catalog, cfg.pool_mode, cfg.first_month, cfg.last_month)
    if not candidates:
        raise ValueError(f"在 {cfg.first_month}~{cfg.last_month} ({cfg.pool_mode}) 区间内没有可用币种")

    picked_coins = _sample_coins(candidates, cfg.pool_mode, cfg.coin_count, rng)
    tasks: list[dict[str, Any]] = []
    for coin in picked_coins:
        months = list(coin["valid_months"])
        for _ in range(cfg.segments_per_coin):
            m = rng.choice(months)
            tasks.append(
                {
                    "symbol": coin["symbol"],
                    "tier": coin["tier"],
                    "evolution_weight": coin["evolution_weight"],
                    "has_okx_perp": coin["has_okx_perp"],
                    "month": m,
                    "cut_frac": rng.uniform(0.05, 0.90),
                }
            )

    total = len(tasks)
    try:
        from app.perf_engine import recommended_process_workers

        cfg_workers = recommended_process_workers()
    except Exception:  # noqa: BLE001
        cfg_workers = max(1, min(8, (os.cpu_count() or 4) // 2))
    mp_workers = min(total, max(1, cfg_workers))
    use_mp = total >= 4 and mp_workers > 1 and multiprocessing_enabled()

    if on_progress:
        mode_tag = f"多进程并行盲测 · {mp_workers}进程" if use_mp else "单进程盲测"
        on_progress(
            0,
            total,
            f"已锁定 {len(picked_coins)} 个随机币种共 {total} 个切点 (Seed={cfg.seed}, {gen.display_title()}, {mode_tag})",
        )

    results: list[RandomBlindCaseResult] = []
    errors: list[str] = []

    if use_mp:
        indexed_tasks = list(enumerate(tasks))
        completed_indices: set[int] = set()
        try:
            pool = get_process_pool(mp_workers)
            fut_map = {
                pool.submit(_run_blind_case_worker, (t, cfg, gen)): (idx, t)
                for idx, t in indexed_tasks
            }
            done = 0
            for fut in as_completed(fut_map):
                idx, t = fut_map[fut]
                if cancel_event is not None and cancel_event.is_set():
                    for f in fut_map:
                        f.cancel()
                    break
                try:
                    res = fut.result()
                    results.append(res)
                    completed_indices.add(idx)
                except BrokenProcessPool:
                    raise
                except Exception as exc:  # noqa: BLE001
                    completed_indices.add(idx)
                    errors.append(f"{t['symbol']} {t['month']}: {exc}")
                done += 1
                if on_progress:
                    on_progress(done, total, f"多进程盲测 ({done}/{total}) {t['symbol']} {t['month']}")
        except (BrokenProcessPool, OSError, RuntimeError):
            reset_process_pool()
            leftover = [(idx, t) for idx, t in indexed_tasks if idx not in completed_indices]
            done = len(completed_indices)
            for _idx, t in leftover:
                if cancel_event is not None and cancel_event.is_set():
                    break
                done += 1
                try:
                    results.append(_simulate_blind_case(t, cfg, gen, None, cancel_event))
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{t['symbol']} {t['month']}: {exc}")
                if on_progress:
                    on_progress(done, total, f"盲测回退 ({done}/{total}) {t['symbol']} {t['month']}")
    else:
        for idx, t in enumerate(tasks, 1):
            if cancel_event is not None and cancel_event.is_set():
                break
            try:
                results.append(_simulate_blind_case(t, cfg, gen, None, cancel_event))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{t['symbol']} {t['month']}: {exc}")
            if on_progress:
                on_progress(idx, total, f"盲测 ({idx}/{total}) {t['symbol']} {t['month']}")

    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("用户已取消随机盲测")

    results.sort(key=lambda r: (r.tier, r.symbol, r.cut_ts_ms))

    # Summarize results (both trade-level and coin-mean level)
    traded = [r for r in results if r.final_decision in {"LONG", "SHORT"}]
    mainstream_traded = [r for r in traded if r.tier == "TIER1_MAINSTREAM"]
    per_coin_r: dict[str, list[float]] = defaultdict(list)
    for r in traded:
        per_coin_r[r.symbol].append(r.net_r)

    win_rate = sum(1 for r in traded if r.net_r > 0) / len(traded) if traded else 0.0
    avg_r = sum(r.net_r for r in traded) / len(traded) if traded else 0.0
    coin_mean_r = (
        sum(sum(vs) / len(vs) for vs in per_coin_r.values()) / len(per_coin_r) if per_coin_r else 0.0
    )
    mainstream_avg_r = (
        sum(r.net_r for r in mainstream_traded) / len(mainstream_traded) if mainstream_traded else 0.0
    )
    total_pnl_usdt = sum(r.net_pnl_usdt for r in traded)
    dir_acc = sum(1 for r in results if r.direction_correct) / len(results) if results else 0.0

    mod_counts = Counter(r.upgrade_module for r in results)
    strat_acc: dict[str, dict[str, Any]] = {}
    for r in traded:
        sid = r.lead_strategy_id or "UNKNOWN"
        st = strat_acc.setdefault(sid, {"trades": 0, "wins": 0, "r_sum": 0.0, "pnl_sum": 0.0})
        st["trades"] += 1
        st["wins"] += 1 if r.net_r > 0 else 0
        st["r_sum"] += r.net_r
        st["pnl_sum"] += r.net_pnl_usdt

    exit_mode = _format_exit_mode(cfg)
    lev_mode_norm = normalize_leverage_mode(cfg.leverage_mode)
    verdict_counts = dict(Counter(r.smart_exit_verdict for r in results if r.smart_exit_verdict != "NO_TRADE"))
    lev_verdict_counts = dict(Counter(r.leverage_verdict for r in results if r.leverage_verdict != "NO_TRADE"))
    avg_used_lev = round(sum(r.used_leverage for r in traded) / len(traded), 2) if traded else float(cfg.leverage)
    liq_count = sum(1 for r in traded if r.liq_triggered)
    mfe_valid = [r.mfe_capture_ratio for r in traded if r.trade_mfe_r > 0.1]
    avg_mfe_capture = round(sum(mfe_valid) / len(mfe_valid), 3) if mfe_valid else 0.0

    # Intuitive dual capital ledger: (1) chronological base equity simulation (100U), (2) 1U per-cutpoint accounting
    start_eq = max(1.0, float(cfg.initial_capital_usdt))
    eq = start_eq
    peak_eq = eq
    max_dd_pct = 0.0
    gp = 0.0
    gl = 0.0
    for r in sorted(traded, key=lambda x: x.cut_ts_ms):
        eq += r.net_pnl_usdt
        if r.net_pnl_usdt >= 0:
            gp += r.net_pnl_usdt
        else:
            gl += abs(r.net_pnl_usdt)
        if eq > peak_eq:
            peak_eq = eq
        if peak_eq > 0:
            max_dd_pct = max(max_dd_pct, (peak_eq - eq) / peak_eq * 100.0)
    end_eq = round(eq, 2)
    ret_pct = round((end_eq - start_eq) / start_eq * 100.0, 2)
    profit_factor = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)

    unit_1u_all_start = len(results)
    unit_1u_all_end = round(sum(r.unit_1u_end for r in results), 2)
    unit_1u_all_delta = round(unit_1u_all_end - unit_1u_all_start, 2)
    unit_1u_traded_start = len(traded)
    unit_1u_traded_end = round(sum(r.unit_1u_end for r in traded), 2)
    unit_1u_per_trade_avg = round(unit_1u_traded_end / len(traded), 3) if traded else 1.0

    mode_spec = get_trading_mode(cfg.trading_mode)
    eligible, quality_flag, quality_reason_cn = evaluate_batch_quality(cfg)
    params_snapshot = {
        "trading_mode": mode_spec.mode_id,
        "trading_mode_label": mode_spec.short_label,
        "pool_mode": cfg.pool_mode,
        "first_month": cfg.first_month,
        "last_month": cfg.last_month,
        "coin_count": int(cfg.coin_count),
        "segments_per_coin": int(cfg.segments_per_coin),
        "forward_hours": float(cfg.effective_forward_hours),
        "risk_pct": float(cfg.risk_pct),
        "initial_capital_usdt": round(start_eq, 2),
        "leverage_mode": lev_mode_norm,
        "leverage": int(cfg.leverage),
        "enable_dynamic_switch": bool(cfg.enable_dynamic_switch),
        "enable_smart_exit": bool(cfg.enable_smart_exit),
        "enable_adaptive_tp": bool(cfg.enable_adaptive_tp),
        "enable_breakeven": bool(cfg.enable_breakeven),
        "enable_trailing_tp": bool(cfg.enable_trailing_tp),
        "manual_sl_pct": float(cfg.manual_sl_pct),
        "manual_tp_pct": float(cfg.manual_tp_pct),
        "seed": int(cfg.seed),
        "auto_randomized": bool(cfg.auto_randomized),
    }

    now_utc = datetime.now(UTC)
    batch_id = f"rand-{gen.gen_id}-s{cfg.seed}-{now_utc:%Y%m%d%H%M%S}-{now_utc.microsecond:06d}"
    payload = {
        "batch_id": batch_id,
        "created_at_utc": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "generation_id": gen.gen_id,
        "generation_label": gen.display_title(),
        "trading_mode": mode_spec.mode_id,
        "trading_mode_label": mode_spec.short_label,
        "pool_mode": cfg.pool_mode,
        "forward_hours": float(cfg.effective_forward_hours),
        "risk_pct": float(cfg.risk_pct),
        "auto_randomized": bool(cfg.auto_randomized),
        "evolution_eligible": bool(eligible),
        "quality_flag": quality_flag,
        "quality_reason_cn": quality_reason_cn,
        "params_snapshot": params_snapshot,
        "seed": cfg.seed,
        "enable_smart_exit": cfg.enable_smart_exit,
        "exit_mode": exit_mode,
        "leverage_mode": lev_mode_norm,
        "max_leverage": int(cfg.leverage),
        "config": asdict(cfg) | {"store_dir": str(cfg.store_dir or ""), "hub_dir": str(cfg.hub_dir or "")},
        "summary": {
            "trading_mode": mode_spec.mode_id,
            "trading_mode_label": mode_spec.short_label,
            "coins_sampled": len(picked_coins),
            "total_cases": len(results),
            "traded_cases": len(traded),
            "no_trade_cases": len(results) - len(traded),
            "win_rate": round(win_rate, 4),
            "avg_r": round(avg_r, 4),
            "coin_mean_r": round(coin_mean_r, 4),
            "mainstream_traded": len(mainstream_traded),
            "mainstream_avg_r": round(mainstream_avg_r, 4),
            "total_pnl_usdt": round(total_pnl_usdt, 2),
            "start_equity_usdt": round(start_eq, 2),
            "end_equity_usdt": end_eq,
            "total_return_pct": ret_pct,
            "max_drawdown_pct": round(max_dd_pct, 2),
            "profit_factor": profit_factor,
            "unit_1u_all_start": unit_1u_all_start,
            "unit_1u_all_end": unit_1u_all_end,
            "unit_1u_all_delta": unit_1u_all_delta,
            "unit_1u_traded_start": unit_1u_traded_start,
            "unit_1u_traded_end": unit_1u_traded_end,
            "unit_1u_per_trade_avg": unit_1u_per_trade_avg,
            "forward_hours": float(cfg.effective_forward_hours),
            "risk_pct": float(cfg.risk_pct),
            "auto_randomized": bool(cfg.auto_randomized),
            "evolution_eligible": bool(eligible),
            "quality_flag": quality_flag,
            "quality_reason_cn": quality_reason_cn,
            "direction_accuracy": round(dir_acc, 4),
            "avg_dynamic_switches": round(sum(r.dynamic_switches for r in results) / len(results), 2) if results else 0.0,
            "avg_mfe_capture_ratio": avg_mfe_capture,
            "smart_exit_verdicts": verdict_counts,
            "leverage_mode": lev_mode_norm,
            "max_leverage": int(cfg.leverage),
            "avg_used_leverage": avg_used_lev,
            "liq_count": liq_count,
            "leverage_verdicts": lev_verdict_counts,
            "errors": errors,
        },
        "module_counts": dict(mod_counts),
        "strategy_breakdown": {
            k: {
                "trades": v["trades"],
                "win_rate": round(v["wins"] / v["trades"], 4),
                "avg_r": round(v["r_sum"] / v["trades"], 4),
                "pnl_usdt": round(v["pnl_sum"], 2),
            }
            for k, v in strat_acc.items()
        },
        "cases": [asdict(r) for r in results],
    }

    if cfg.record_to_hub:
        EvolutionHub(cfg.hub_dir).record_backtest_batch(payload)
    return payload
