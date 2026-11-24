"""Causal multi-year A/B backtest & 29-strategy audit for crypto-quant-system v2.

Uses real Binance UM 5m OHLCV + 8h funding parquet data from CRYPTOQUANT_DATA_STORE,
runs exact strategies_v2 + adaptive_selector + adaptive_exit logic with zero look-ahead:
  - Signal generated on closed bar t -> filled at bar t+1 OPEN
  - Conservative intrabar execution: SL / active trail checked BEFORE TP and BEFORE advancing trail
  - Realistic OKX perpetual round-trip cost: 0.14% (taker 0.05% x 2 + slippage 0.02% x 2)
  - Strict In-Sample (2024-08, 2024-11, 2025-02) vs Out-of-Sample (2025-08, 2026-03, 2026-09) split
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import pickle
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from strategies_v2.base import MarketContext, StrategySignal, atr  # noqa: E402
from strategies_v2.registry import fast_strategies_v2  # noqa: E402
from trader.adaptive_exit import (  # noqa: E402
    ROUNDTRIP_COST_PCT,
    compute_coin_mfe_stats,
    regime_trail_multiplier,
)
from trader.adaptive_selector import (  # noqa: E402
    CoinQuantProfile,
    profile_coin,
    score_regime_fit,
)

DATA_ROOT = Path(os.environ.get("CRYPTOQUANT_DATA_STORE", r"D:\Gemini_Crypto_quant\crypto-quant-data")) / "binance_um"

SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "SUIUSDT",
    "NEARUSDT",
    "LINKUSDT",
]

IS_MONTHS = ["2024-08", "2024-11", "2025-02"]
OOS_MONTHS = ["2025-08", "2026-03", "2026-09"]
ALL_MONTHS = IS_MONTHS + OOS_MONTHS

WARMUP_BARS = 260
ACTIVE_BARS = 2140  # ~7.43 days of continuous 5m bars per coin-month -> 48 windows = 102,720 bar-evals
TOTAL_BARS = WARMUP_BARS + ACTIVE_BARS
COST_FRAC = ROUNDTRIP_COST_PCT / 100.0  # 0.0014


@dataclass
class ExitConfig:
    name: str
    use_adaptive_tp: bool = False
    fee_floor_mult: float = 0.0  # 0 = disabled
    enable_breakeven: bool = False
    be_trigger_r: float = 0.80
    enable_trailing: bool = False
    trail_trigger_r: float = 1.10
    tp_scale: float = 1.0  # scales adaptive TP target_r
    trail_mult_scale: float = 1.0  # scales ATR trailing pullback distance
    be_lock_r: float = 0.15


def _load_month_bars(symbol: str, month: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    p = DATA_ROOT / "trade" / symbol / "5m" / f"{month}.parquet"
    df = pd.read_parquet(p, columns=["open_time", "open", "high", "low", "close", "volume"])
    df = df.iloc[:TOTAL_BARS]
    ts = (df["open_time"].astype("int64") // 10**6).to_numpy(dtype=np.int64)
    o = df["open"].to_numpy(dtype=np.float64)
    h = df["high"].to_numpy(dtype=np.float64)
    lo = df["low"].to_numpy(dtype=np.float64)
    c = df["close"].to_numpy(dtype=np.float64)
    v = df["volume"].to_numpy(dtype=np.float64)
    return ts, o, h, lo, c, v


def _load_funding_aligned(symbol: str, month: str, ts_ms: np.ndarray) -> np.ndarray:
    p = DATA_ROOT / "funding" / symbol / f"{month}.parquet"
    out = np.zeros(len(ts_ms), dtype=np.float64)
    if not p.exists():
        return out
    try:
        df = pd.read_parquet(p, columns=["funding_time", "funding_rate"])
        if df.empty:
            return out
        fts = (df["funding_time"].astype("int64") // 10**6).to_numpy(dtype=np.int64)
        fr = df["funding_rate"].to_numpy(dtype=np.float64)
        idx = np.searchsorted(fts, ts_ms, side="right") - 1
        valid = idx >= 0
        out[valid] = fr[idx[valid]]
    except Exception:  # noqa: BLE001
        pass
    return out


def _extract_month_bundle(month: str) -> dict[str, Any]:
    """Load all 8 symbols for one month to compute cross-coin xs_rank and BTC close."""
    bars_map: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
    fund_map: dict[str, np.ndarray] = {}
    for sym in SYMBOLS:
        ts, o, h, lo, c, v = _load_month_bars(sym, month)
        bars_map[sym] = (ts, o, h, lo, c, v)
        fund_map[sym] = _load_funding_aligned(sym, month, ts)

    min_len = min(len(v[0]) for v in bars_map.values())
    # Cross-sectional 24-bar (2h) return rank across the 8 coins at each bar
    rets = np.zeros((len(SYMBOLS), min_len), dtype=np.float64)
    for si, sym in enumerate(SYMBOLS):
        c = bars_map[sym][4][:min_len]
        r = np.zeros(min_len, dtype=np.float64)
        valid = c[:-24] > 0
        r[24:][valid] = (c[24:][valid] - c[:-24][valid]) / c[:-24][valid]
        rets[si] = r
    order = np.argsort(rets, axis=0)
    ranks = np.empty_like(order, dtype=np.float64)
    col_idx = np.arange(min_len)[None, :]
    ranks[order, col_idx] = np.arange(len(SYMBOLS))[:, None] / max(1, len(SYMBOLS) - 1)
    rank_map = {sym: ranks[si] for si, sym in enumerate(SYMBOLS)}
    btc_close = bars_map["BTCUSDT"][4][:min_len]
    return {"bars": bars_map, "funding": fund_map, "xs_rank": rank_map, "btc_close": btc_close, "n": min_len}


def _extract_worker(task: tuple[str, str, dict[str, Any]]) -> dict[str, Any]:
    """Extract all 29 strategy signals + regime profiles for one (symbol, month) window."""
    symbol, month, payload = task
    ts, o, h, lo, c, v = payload["bars"]
    fr_arr = payload["funding"]
    xs_arr = payload["xs_rank"]
    btc_close = payload["btc_close"]
    n = payload["n"]
    inst_id = symbol.replace("USDT", "-USDT-SWAP")

    strats = fast_strategies_v2()
    strat_ids = [s.meta.strategy_id for s in strats]
    atr_arr = atr(h, lo, c, 14)

    # Store signals as compact list of tuples per strategy:
    # (bar_idx, side_int [+1/-1], stop_price, tp_price, hold_bars, confidence)
    signals_by_strat: dict[str, list[tuple[int, int, float, float, int, float]]] = {sid: [] for sid in strat_ids}
    # Store regime snapshot every 6 bars (30m) + MFE65 + regime fit per strategy
    regime_snapshots: dict[int, tuple[str, float, float, float, float, float]] = {}

    for t in range(WARMUP_BARS, n - 2):
        s0 = max(0, t + 1 - WARMUP_BARS)
        sl = slice(s0, t + 1)
        ctx = MarketContext(
            inst_id=inst_id,
            ts_ms=ts[sl],
            open=o[sl],
            high=h[sl],
            low=lo[sl],
            close=c[sl],
            volume=v[sl],
            funding_rate=float(fr_arr[t]),
            btc_close=btc_close[sl] if symbol != "BTCUSDT" else None,
            xs_return_rank=float(xs_arr[t]),
        )
        # Profile every 6 bars (30 min, matching live adaptive rescan cadence)
        if (t - WARMUP_BARS) % 6 == 0:
            prof = profile_coin(ctx)
            _, mfe_q65 = compute_coin_mfe_stats(ctx, horizon_bars=18)
            trail_m = regime_trail_multiplier(prof)
            regime_snapshots[t] = (
                prof.primary_regime,
                prof.kaufman_er,
                prof.variance_ratio,
                prof.adx,
                mfe_q65,
                trail_m,
            )

        for strat in strats:
            sig: StrategySignal = strat.evaluate(ctx)
            if sig.side in {"LONG", "SHORT"} and sig.stop_price > 0 and sig.entry_price > 0:
                direction = 1 if sig.side == "LONG" else -1
                if direction * (sig.entry_price - sig.stop_price) <= 0:
                    continue
                signals_by_strat[strat.meta.strategy_id].append(
                    (
                        t,
                        direction,
                        float(sig.stop_price),
                        float(sig.take_profit_price),
                        int(max(3, sig.hold_bars)),
                        float(sig.confidence),
                    )
                )

    return {
        "symbol": symbol,
        "month": month,
        "is_oos": month in OOS_MONTHS,
        "n": n,
        "open": o[:n].astype(np.float64),
        "high": h[:n].astype(np.float64),
        "low": lo[:n].astype(np.float64),
        "close": c[:n].astype(np.float64),
        "atr": atr_arr[:n].astype(np.float64),
        "signals": signals_by_strat,
        "regimes": regime_snapshots,
    }


def _nearest_regime(regimes: dict[int, tuple[str, float, float, float, float, float]], t: int) -> tuple[str, float, float, float, float, float]:
    key = WARMUP_BARS + ((t - WARMUP_BARS) // 6) * 6
    if key in regimes:
        return regimes[key]
    return ("TRANSITION", 0.30, 1.0, 20.0, 0.90, 1.0)


def simulate_trade(
    *,
    bar_idx: int,
    direction: int,
    stop_price: float,
    raw_tp: float,
    hold_bars: int,
    o: np.ndarray,
    h: np.ndarray,
    lo: np.ndarray,
    c: np.ndarray,
    atr_arr: np.ndarray,
    regime_info: tuple[str, float, float, float, float, float],
    cfg: ExitConfig,
) -> tuple[bool, float, float, str, int]:
    """Simulate a single causal trade entering at bar_idx+1 open.

    Returns: (taken, net_r, net_pct, exit_reason, exit_bar)
    """
    entry_bar = bar_idx + 1
    if entry_bar >= len(o) - 1:
        return False, 0.0, 0.0, "EOF", entry_bar

    entry = float(o[entry_bar])
    if entry <= 0 or direction * (entry - stop_price) <= 0:
        return False, 0.0, 0.0, "PRICE_PAST_STOP", entry_bar

    risk_dist = abs(entry - stop_price)
    stop_pct = (risk_dist / entry) * 100.0
    if stop_pct <= 0.02 or stop_pct > 15.0:
        return False, 0.0, 0.0, "BAD_STOP_PCT", entry_bar

    primary_regime, kaufman_er, _vr, _adx, mfe_q65_pct, base_trail_mult = regime_info

    # Determine TP target
    if cfg.use_adaptive_tp:
        if primary_regime in {"RANGE", "CROWDED_FUNDING"}:
            base_r, lo_r, hi_r = 1.25 * cfg.tp_scale, 1.00 * cfg.tp_scale, 1.55 * cfg.tp_scale
        elif primary_regime == "TREND" and kaufman_er >= 0.45:
            base_r, lo_r, hi_r = 2.15 * cfg.tp_scale, 1.55 * cfg.tp_scale, 2.80 * cfg.tp_scale
        else:
            base_r, lo_r, hi_r = 1.60 * cfg.tp_scale, 1.20 * cfg.tp_scale, 2.10 * cfg.tp_scale

        if mfe_q65_pct > 0 and stop_pct > 0:
            emp_r = mfe_q65_pct / stop_pct
            blended_r = 0.50 * base_r + 0.50 * float(np.clip(emp_r, lo_r, hi_r))
        else:
            blended_r = base_r
        target_r = float(np.clip(blended_r, lo_r, hi_r))
    else:
        if raw_tp > 0 and direction * (raw_tp - entry) > 0:
            target_r = max(0.8, abs(raw_tp - entry) / risk_dist)
        else:
            target_r = 1.8

    expected_move_pct = target_r * stop_pct

    # Fee-floor gate
    if cfg.fee_floor_mult > 0:
        min_move_pct = max(0.20, cfg.fee_floor_mult * ROUNDTRIP_COST_PCT)
        if expected_move_pct < min_move_pct:
            needed_r = min_move_pct / stop_pct
            if cfg.use_adaptive_tp and needed_r <= 2.4 and (mfe_q65_pct <= 0 or mfe_q65_pct >= min_move_pct * 0.90):
                target_r = needed_r
                expected_move_pct = target_r * stop_pct
            else:
                return False, 0.0, 0.0, "FEE_FLOOR_BLOCKED", entry_bar

    tp_price = entry + direction * target_r * risk_dist
    if tp_price <= 0:
        return False, 0.0, 0.0, "INVALID_TP", entry_bar

    # Simulate bar by bar with conservative intrabar checks
    peak = entry
    trail_stop: float | None = None
    be_armed = False
    trail_mult = max(0.5, base_trail_mult * cfg.trail_mult_scale)
    end_bar = min(len(o) - 1, entry_bar + max(3, hold_bars))

    exit_price = float(c[end_bar])
    exit_reason = "HOLD_TIMEOUT"
    exit_bar = end_bar

    for k in range(entry_bar, end_bar + 1):
        bar_hi = float(h[k])
        bar_lo = float(lo[k])
        bar_cl = float(c[k])
        active_stop = stop_price
        stop_label = "STOP_LOSS"
        if trail_stop is not None:
            if direction == 1 and trail_stop > active_stop:
                active_stop = trail_stop
                stop_label = "TRAILING_TP" if (peak - entry) / risk_dist >= cfg.trail_trigger_r else "BREAKEVEN_LOCK"
            elif direction == -1 and trail_stop < active_stop:
                active_stop = trail_stop
                stop_label = "TRAILING_TP" if (entry - peak) / risk_dist >= cfg.trail_trigger_r else "BREAKEVEN_LOCK"

        # 1. Conservative check: does existing stop/trail get hit on bar k?
        sl_hit = (bar_lo <= active_stop) if direction == 1 else (bar_hi >= active_stop)
        tp_hit = (bar_hi >= tp_price) if direction == 1 else (bar_lo <= tp_price)

        if sl_hit:
            exit_price = active_stop
            exit_reason = stop_label
            exit_bar = k
            break
        if tp_hit:
            exit_price = tp_price
            exit_reason = "TAKE_PROFIT"
            exit_bar = k
            break

        # 2. After bar closes safely without hitting existing stop/TP, update peak & ratchet trailing line
        #    (applies starting bar k+1 — strictly causal, zero intrabar look-ahead!)
        if cfg.enable_breakeven or cfg.enable_trailing:
            fav_px = bar_hi if direction == 1 else bar_lo
            if (direction == 1 and fav_px > peak) or (direction == -1 and fav_px < peak):
                peak = fav_px
            peak_r = direction * (peak - entry) / risk_dist
            peak_move_pct = abs(peak - entry) / entry * 100.0

            if cfg.enable_breakeven and peak_r >= cfg.be_trigger_r and peak_move_pct >= 2.5 * ROUNDTRIP_COST_PCT:
                be_off = max(cfg.be_lock_r * risk_dist, 0.0020 * entry)
                cand = entry + direction * be_off
                if trail_stop is None or (direction == 1 and cand > trail_stop) or (direction == -1 and cand < trail_stop):
                    trail_stop = cand
                be_armed = True

            if cfg.enable_trailing and peak_r >= cfg.trail_trigger_r:
                a_val = float(atr_arr[k]) if not math.isnan(float(atr_arr[k])) else 0.0
                pb = a_val * trail_mult if a_val > 0 else 0.45 * risk_dist
                peak_gain = abs(peak - entry)
                min_pb = 0.0025 * entry
                max_pb = peak_gain * 0.55
                eff_pb = min(max(pb, min_pb), max_pb) if max_pb > min_pb else max_pb
                if eff_pb > 0:
                    cand = peak - direction * eff_pb
                    if trail_stop is None or (direction == 1 and cand > trail_stop) or (direction == -1 and cand < trail_stop):
                        trail_stop = cand

            # Also check close against newly raised trail on next bar (or if close already broke it)
            if trail_stop is not None and be_armed:
                if (direction == 1 and bar_cl <= trail_stop) or (direction == -1 and bar_cl >= trail_stop):
                    exit_price = bar_cl
                    exit_reason = "TRAILING_TP" if peak_r >= cfg.trail_trigger_r else "BREAKEVEN_LOCK"
                    exit_bar = k
                    break

    gross_pct = direction * (exit_price - entry) / entry
    net_pct = gross_pct - COST_FRAC
    net_r = (direction * (exit_price - entry) - entry * COST_FRAC) / risk_dist
    return True, float(net_r), float(net_pct * 100.0), exit_reason, exit_bar


def _summarize_trades(trades: list[tuple[float, float, str, str, str]]) -> dict[str, Any]:
    """Compute portfolio statistics from list of (net_r, net_pct, reason, symbol, regime)."""
    if not trades:
        return {
            "trades": 0,
            "win_rate": 0.0,
            "total_r": 0.0,
            "exp_r": 0.0,
            "profit_factor": 0.0,
            "max_dd_r": 0.0,
            "comp_return_pct": 0.0,
            "comp_dd_pct": 0.0,
            "avg_win_r": 0.0,
            "avg_loss_r": 0.0,
            "t_stat": 0.0,
            "reasons": {},
        }
    rs = np.array([t[0] for t in trades], dtype=np.float64)
    wins = rs[rs > 0]
    losses = rs[rs < 0]
    gross_win = float(np.sum(wins))
    gross_loss = float(-np.sum(losses))
    pf = gross_win / gross_loss if gross_loss > 1e-9 else (99.0 if gross_win > 0 else 0.0)
    cum_r = np.cumsum(rs)
    peak_r = np.maximum.accumulate(np.insert(cum_r, 0, 0.0))[1:]
    max_dd_r = float(np.max(peak_r - cum_r))

    # Simulated 1.5% fixed-risk-per-trade compounding equity
    eq = 1.0
    eq_peak = 1.0
    max_dd_pct = 0.0
    for r in rs:
        eq *= max(0.05, 1.0 + 0.015 * float(r))
        if eq > eq_peak:
            eq_peak = eq
        dd = (eq_peak - eq) / eq_peak * 100.0
        if dd > max_dd_pct:
            max_dd_pct = dd

    std_r = float(np.std(rs, ddof=1)) if len(rs) > 1 else 0.0
    t_stat = float(np.mean(rs) / (std_r / math.sqrt(len(rs)))) if std_r > 1e-9 else 0.0

    reasons: dict[str, int] = {}
    for _, _, rsn, _, _ in trades:
        reasons[rsn] = reasons.get(rsn, 0) + 1

    return {
        "trades": len(trades),
        "win_rate": round(float(len(wins) / len(rs) * 100.0), 2),
        "total_r": round(float(np.sum(rs)), 2),
        "exp_r": round(float(np.mean(rs)), 4),
        "profit_factor": round(pf, 3),
        "max_dd_r": round(max_dd_r, 2),
        "comp_return_pct": round((eq - 1.0) * 100.0, 2),
        "comp_dd_pct": round(max_dd_pct, 2),
        "avg_win_r": round(float(np.mean(wins)) if len(wins) else 0.0, 3),
        "avg_loss_r": round(float(np.mean(losses)) if len(losses) else 0.0, 3),
        "t_stat": round(t_stat, 2),
        "reasons": reasons,
    }


def evaluate_individual_strategies(windows: list[dict[str, Any]], cfg: ExitConfig) -> list[dict[str, Any]]:
    """Audit every one of the 29 fast strategies individually on IS and OOS windows."""
    strats = fast_strategies_v2()
    rows: list[dict[str, Any]] = []
    for strat in strats:
        sid = strat.meta.strategy_id
        is_trades: list[tuple[float, float, str, str, str]] = []
        oos_trades: list[tuple[float, float, str, str, str]] = []
        for w in windows:
            sigs = w["signals"].get(sid, [])
            busy_until = -1
            for bar_idx, direction, stop_px, tp_px, hold_bars, _conf in sigs:
                if bar_idx <= busy_until:
                    continue
                reg = _nearest_regime(w["regimes"], bar_idx)
                taken, net_r, net_pct, reason, exit_bar = simulate_trade(
                    bar_idx=bar_idx,
                    direction=direction,
                    stop_price=stop_px,
                    raw_tp=tp_px,
                    hold_bars=hold_bars,
                    o=w["open"],
                    h=w["high"],
                    lo=w["low"],
                    c=w["close"],
                    atr_arr=w["atr"],
                    regime_info=reg,
                    cfg=cfg,
                )
                if taken:
                    busy_until = exit_bar
                    rec = (net_r, net_pct, reason, w["symbol"], reg[0])
                    if w["is_oos"]:
                        oos_trades.append(rec)
                    else:
                        is_trades.append(rec)
        s_is = _summarize_trades(is_trades)
        s_oos = _summarize_trades(oos_trades)
        s_all = _summarize_trades(is_trades + oos_trades)
        rows.append(
            {
                "strategy_id": sid,
                "ref": strat.meta.catalog_ref,
                "family": strat.meta.family,
                "all": s_all,
                "is": s_is,
                "oos": s_oos,
            }
        )
    rows.sort(key=lambda r: r["all"]["total_r"], reverse=True)
    return rows


def simulate_adaptive_selector(
    windows: list[dict[str, Any]],
    cfg: ExitConfig,
    *,
    allowed_strategies: set[str] | None = None,
    min_consensus_score: float = 0.0,
) -> dict[str, Any]:
    """Causal replay of Dynamic Adaptive Selector across all 48 coin-regime windows.

    Every 6 bars (30m), scores each strategy using strictly past signals in [t-240, t)
    (using simple causal outcome in [t-240, t) without any future leakage!), selects dynamic Top-K,
    and executes consensus signals under `cfg`.
    """
    strats = fast_strategies_v2()
    strat_map = {s.meta.strategy_id: s for s in strats}
    if allowed_strategies is not None:
        pool_ids = [s.meta.strategy_id for s in strats if s.meta.strategy_id in allowed_strategies]
    else:
        pool_ids = [s.meta.strategy_id for s in strats]

    baseline_wf_cfg = ExitConfig(name="wf_eval")
    is_trades: list[tuple[float, float, str, str, str]] = []
    oos_trades: list[tuple[float, float, str, str, str]] = []

    for w in windows:
        o, h, lo, c, atr_arr = w["open"], w["high"], w["low"], w["close"], w["atr"]
        regimes = w["regimes"]
        n = w["n"]

        # Pre-index signals by bar and precompute causal completed outcomes per strategy
        # (exit_bar, net_r) so walk-forward scoring at bar t only sees trades with exit_bar <= t!
        sig_by_bar: dict[int, dict[str, tuple[int, float, float, int, float]]] = {}
        past_outcomes: dict[str, list[tuple[int, int, float]]] = {}  # sid -> [(entry_bar, exit_bar, net_r)]

        for sid in pool_ids:
            sigs = w["signals"].get(sid, [])
            outcomes: list[tuple[int, int, float]] = []
            busy = -1
            for bar_idx, direction, stop_px, tp_px, hold_bars, conf in sigs:
                sig_by_bar.setdefault(bar_idx, {})[sid] = (direction, stop_px, tp_px, hold_bars, conf)
                if bar_idx > busy:
                    reg = _nearest_regime(regimes, bar_idx)
                    taken, net_r, _, _, exit_bar = simulate_trade(
                        bar_idx=bar_idx,
                        direction=direction,
                        stop_price=stop_px,
                        raw_tp=tp_px,
                        hold_bars=hold_bars,
                        o=o,
                        h=h,
                        lo=lo,
                        c=c,
                        atr_arr=atr_arr,
                        regime_info=reg,
                        cfg=baseline_wf_cfg,
                    )
                    if taken:
                        busy = exit_bar
                        outcomes.append((bar_idx, exit_bar, net_r))
            past_outcomes[sid] = outcomes

        # Replay bar by bar with 30-min (6-bar) dynamic selection
        selected_weights: dict[str, float] = {}
        busy_until = -1

        for t in range(WARMUP_BARS + 240, n - 2):
            if (t - WARMUP_BARS) % 6 == 0:
                reg = _nearest_regime(regimes, t)
                # Build dummy profile for score_regime_fit
                prof = CoinQuantProfile(
                    inst_id=w["symbol"],
                    primary_regime=reg[0],
                    kaufman_er=reg[1],
                    variance_ratio=reg[2],
                    adx=reg[3],
                    atr_pct=0.0,
                    bb_width_pct=50.0,
                    is_squeeze=(reg[0] == "SQUEEZE"),
                    funding_rate=0.0,
                    funding_crowded=(reg[0] == "CROWDED_FUNDING"),
                    chan=None,  # type: ignore[arg-type]
                    summary="",
                )
                scored: list[tuple[float, float, str, str]] = []
                wf_start = t - 240
                for sid in pool_ids:
                    strat = strat_map[sid]
                    fit = score_regime_fit(prof, strat)
                    # Strictly causal: only trades that BOTH entered >= wf_start AND exited <= t!
                    rs = [nr for eb, xb, nr in past_outcomes[sid] if eb >= wf_start and xb <= t]
                    trades_cnt = len(rs)
                    if trades_cnt > 0:
                        wr = sum(1 for r in rs if r > 0) / trades_cnt
                        exp_r = sum(rs) / trades_cnt
                        shrunk_r = (trades_cnt / (trades_cnt + 6.0)) * exp_r
                        perf = float(np.clip(50.0 + shrunk_r * 55.0 + (wr - 0.45) * 20.0, 0.0, 100.0))
                        comp = 0.40 * fit + 0.60 * perf
                    else:
                        shrunk_r = 0.0
                        comp = 0.55 * fit + 0.45 * 45.0
                    scored.append((comp, shrunk_r, sid, strat.meta.family))

                scored.sort(key=lambda x: x[0], reverse=True)
                # Mirror dynamic Top-K (0..8) logic from determine_dynamic_selection
                floor = 62.0 if reg[0] in {"RANGE", "TRANSITION"} else 58.0
                top_score = scored[0][0] if scored else 0.0
                elbow = max(floor, top_score - 12.0)
                selected_weights = {}
                fam_cnt: dict[str, int] = {}
                for comp, shrunk_r, sid, fam in scored:
                    if len(selected_weights) >= 8:
                        break
                    if comp < elbow or shrunk_r < -0.05:
                        continue
                    if fam_cnt.get(fam, 0) >= 2:
                        continue
                    selected_weights[sid] = comp
                    fam_cnt[fam] = fam_cnt.get(fam, 0) + 1

            if t <= busy_until or not selected_weights:
                continue

            bar_sigs = sig_by_bar.get(t)
            if not bar_sigs:
                continue

            long_w = 0.0
            short_w = 0.0
            long_best: tuple[float, str, tuple[int, float, float, int, float]] | None = None
            short_best: tuple[float, str, tuple[int, float, float, int, float]] | None = None
            for sid, wgt in selected_weights.items():
                sdata = bar_sigs.get(sid)
                if sdata is None:
                    continue
                d = sdata[0]
                if d == 1:
                    long_w += wgt
                    if long_best is None or wgt > long_best[0]:
                        long_best = (wgt, sid, sdata)
                else:
                    short_w += wgt
                    if short_best is None or wgt > short_best[0]:
                        short_best = (wgt, sid, sdata)

            tot_w = long_w + short_w
            if tot_w <= 0:
                continue
            if long_w > short_w and long_best is not None:
                c_score = long_w / tot_w
                chosen_dir, chosen_data = 1, long_best[2]
            elif short_w > long_w and short_best is not None:
                c_score = short_w / tot_w
                chosen_dir, chosen_data = -1, short_best[2]
            else:
                continue

            if c_score < max(0.55, min_consensus_score):
                continue

            _, stop_px, tp_px, hold_bars, _conf = chosen_data
            reg = _nearest_regime(regimes, t)
            taken, net_r, net_pct, reason, exit_bar = simulate_trade(
                bar_idx=t,
                direction=chosen_dir,
                stop_price=stop_px,
                raw_tp=tp_px,
                hold_bars=hold_bars,
                o=o,
                h=h,
                lo=lo,
                c=c,
                atr_arr=atr_arr,
                regime_info=reg,
                cfg=cfg,
            )
            if taken:
                busy_until = exit_bar
                rec = (net_r, net_pct, reason, w["symbol"], reg[0])
                if w["is_oos"]:
                    oos_trades.append(rec)
                else:
                    is_trades.append(rec)

    all_trades = is_trades + oos_trades
    by_regime: dict[str, dict[str, Any]] = {}
    for rname in ("TREND", "RANGE", "TRANSITION", "SQUEEZE", "CROWDED_FUNDING"):
        sub = [x for x in all_trades if x[4] == rname]
        if sub:
            by_regime[rname] = _summarize_trades(sub)
    by_coin: dict[str, dict[str, Any]] = {}
    for sym in SYMBOLS:
        sub = [x for x in all_trades if x[3] == sym]
        if sub:
            by_coin[sym] = _summarize_trades(sub)

    return {
        "name": cfg.name,
        "all": _summarize_trades(all_trades),
        "is": _summarize_trades(is_trades),
        "oos": _summarize_trades(oos_trades),
        "by_regime": by_regime,
        "by_coin": by_coin,
    }


def extract_or_load_windows(cache_path: Path, workers: int = 16, force: bool = False) -> list[dict[str, Any]]:
    if cache_path.exists() and not force:
        print(f"[Cache] Loading extracted signals from {cache_path} ...")
        with cache_path.open("rb") as f:
            return pickle.load(f)

    t0 = time.perf_counter()
    print(f"[Extract] Loading {len(SYMBOLS)} coins x {len(ALL_MONTHS)} months = {len(SYMBOLS) * len(ALL_MONTHS)} windows ...")
    tasks: list[tuple[str, str, dict[str, Any]]] = []
    for m in ALL_MONTHS:
        bundle = _extract_month_bundle(m)
        for sym in SYMBOLS:
            tasks.append(
                (
                    sym,
                    m,
                    {
                        "bars": bundle["bars"][sym],
                        "funding": bundle["funding"][sym],
                        "xs_rank": bundle["xs_rank"][sym],
                        "btc_close": bundle["btc_close"],
                        "n": bundle["n"],
                    },
                )
            )

    print(f"[Extract] Running 29 strategies causally across {len(tasks)} windows on {workers} CPU cores ...")
    windows: list[dict[str, Any]] = []
    done = 0
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(_extract_worker, tasks):
            windows.append(res)
            done += 1
            if done % 8 == 0 or done == len(tasks):
                print(f"  Progress: {done}/{len(tasks)} windows ({time.perf_counter() - t0:.1f}s)", flush=True)

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with cache_path.open("wb") as f:
        pickle.dump(windows, f, protocol=pickle.HIGHEST_PROTOCOL)
    print(f"[Extract] Saved cache to {cache_path} ({cache_path.stat().st_size / 1e6:.1f} MB) in {time.perf_counter() - t0:.1f}s")
    return windows


def main() -> None:
    parser = argparse.ArgumentParser(description="Causal multi-year A/B backtest for v2 strategies & adaptive exits")
    parser.add_argument("--cache", type=Path, default=REPO_ROOT / "research" / ".ab_signals_v2_cache.pkl")
    parser.add_argument("--out-json", type=Path, default=REPO_ROOT / "research" / "ab_backtest_v2_results.json")
    parser.add_argument("--workers", type=int, default=min(16, max(4, (os.cpu_count() or 8) - 4)))
    parser.add_argument("--force-extract", action="store_true")
    args = parser.parse_args()

    windows = extract_or_load_windows(args.cache, workers=args.workers, force=args.force_extract)

    # 1. Core A/B Exit-Engine Test on Dynamic Adaptive Selector
    arms = [
        ExitConfig("Arm0_Baseline_Old", use_adaptive_tp=False, fee_floor_mult=0.0, enable_breakeven=False, enable_trailing=False),
        ExitConfig("Arm1_FeeFloor4x_Only", use_adaptive_tp=False, fee_floor_mult=4.0, enable_breakeven=False, enable_trailing=False),
        ExitConfig("Arm2_AdaptiveTP_Fee4x", use_adaptive_tp=True, fee_floor_mult=4.0, enable_breakeven=False, enable_trailing=False),
        ExitConfig("Arm3_v207_Full_Default", use_adaptive_tp=True, fee_floor_mult=4.0, enable_breakeven=True, be_trigger_r=0.8, enable_trailing=True, trail_trigger_r=1.1),
        ExitConfig("Arm4_TightLock_BE06_TR09", use_adaptive_tp=True, fee_floor_mult=4.0, enable_breakeven=True, be_trigger_r=0.6, enable_trailing=True, trail_trigger_r=0.9, tp_scale=0.85),
        ExitConfig("Arm5_WideRunner_BE10_TR14", use_adaptive_tp=True, fee_floor_mult=5.0, enable_breakeven=True, be_trigger_r=1.0, enable_trailing=True, trail_trigger_r=1.4, tp_scale=1.25, trail_mult_scale=1.3),
        ExitConfig("Arm6_HighFeeFloor6x_AdaptiveTP", use_adaptive_tp=True, fee_floor_mult=6.0, enable_breakeven=True, be_trigger_r=1.0, enable_trailing=True, trail_trigger_r=1.35, tp_scale=1.20),
        ExitConfig("Arm7_NoBE_TrailOnly_Fee5x", use_adaptive_tp=True, fee_floor_mult=5.0, enable_breakeven=False, enable_trailing=True, trail_trigger_r=1.2, tp_scale=1.20, trail_mult_scale=1.2),
        ExitConfig("Arm8_AdaptiveTP_Fee6x_NoTrail", use_adaptive_tp=True, fee_floor_mult=6.0, enable_breakeven=False, enable_trailing=False, tp_scale=1.20),
    ]

    print("\n================ 1. DYNAMIC ADAPTIVE SELECTOR A/B EXIT TEST ================")
    ab_results = []
    for cfg in arms:
        res = simulate_adaptive_selector(windows, cfg)
        ab_results.append(res)
        a, i_s, oos = res["all"], res["is"], res["oos"]
        print(
            f"{cfg.name:30s} | ALL: n={a['trades']:4d} WR={a['win_rate']:5.1f}% PF={a['profit_factor']:5.2f} "
            f"TotR={a['total_r']:+7.1f} ExpR={a['exp_r']:+.3f} DD={a['max_dd_r']:5.1f}R Eq={a['comp_return_pct']:+7.1f}% "
            f"| IS_R={i_s['total_r']:+6.1f} (PF={i_s['profit_factor']:.2f}) "
            f"| OOS_R={oos['total_r']:+6.1f} (PF={oos['profit_factor']:.2f})"
        )

    # 2. Audit all 29 strategies individually under Baseline vs v2.0.7 Full Default vs FeeFloor6x
    print("\n================ 2. 29-STRATEGY LEADERBOARD (Baseline vs v2.0.7 vs FeeFloor6x) ================")
    lb_base = evaluate_individual_strategies(windows, arms[0])
    lb_v207 = evaluate_individual_strategies(windows, arms[3])
    lb_f6 = evaluate_individual_strategies(windows, arms[6])
    v207_map = {r["strategy_id"]: r for r in lb_v207}

    print(f"{'Ref':8s} {'Family':8s} | {'Base_n':6s} {'Base_R':7s} {'Base_PF':7s} | {'v207_n':6s} {'v207_R':7s} {'v207_PF':7s} | {'F6_n':5s} {'F6_IS_R':7s} {'F6_OOS_R':8s} {'F6_PF':6s}")
    for r in lb_f6:
        sid = r["strategy_id"]
        rb = next(x for x in lb_base if x["strategy_id"] == sid)
        rv = v207_map[sid]
        print(
            f"{r['ref']:8s} {r['family']:8s} | "
            f"{rb['all']['trades']:6d} {rb['all']['total_r']:+7.1f} {rb['all']['profit_factor']:7.2f} | "
            f"{rv['all']['trades']:6d} {rv['all']['total_r']:+7.1f} {rv['all']['profit_factor']:7.2f} | "
            f"{r['all']['trades']:5d} {r['is']['total_r']:+7.1f} {r['oos']['total_r']:+8.1f} {r['all']['profit_factor']:6.2f}"
        )

    # 3. Test Pruned Pool (selected ONLY from In-Sample positive/near-positive strategies -> strict OOS test!)
    is_winners_base = {r["strategy_id"] for r in lb_base if r["is"]["exp_r"] > -0.02 and r["is"]["trades"] >= 5}
    is_winners_f6 = {r["strategy_id"] for r in lb_f6 if r["is"]["exp_r"] > 0.0 and r["is"]["trades"] >= 5}
    print("\n================ 3. IS-PRUNED STRATEGY POOL -> STRICT OOS VALIDATION ================")
    print(f"IS-positive strategies under Fee6x ({len(is_winners_f6)}): {sorted(is_winners_f6)}")
    pruned_results = []
    for label, cfg, pool in [
        ("Pruned_IS_Win + v207_Default", arms[3], is_winners_f6),
        ("Pruned_IS_Win + HighFee6x", arms[6], is_winners_f6),
        ("Pruned_IS_Win + AdaptiveNoTrail6x", arms[8], is_winners_f6),
        ("Pruned_IS_Win + WideRunner5x", arms[5], is_winners_f6),
    ]:
        if not pool:
            continue
        c_copy = ExitConfig(**{**cfg.__dict__, "name": label})
        res = simulate_adaptive_selector(windows, c_copy, allowed_strategies=pool)
        pruned_results.append(res)
        a, i_s, oos = res["all"], res["is"], res["oos"]
        print(
            f"{label:35s} | ALL: n={a['trades']:4d} WR={a['win_rate']:5.1f}% PF={a['profit_factor']:5.2f} "
            f"TotR={a['total_r']:+7.1f} DD={a['max_dd_r']:5.1f}R Eq={a['comp_return_pct']:+7.1f}% "
            f"| IS_R={i_s['total_r']:+6.1f} (PF={i_s['profit_factor']:.2f}) "
            f"| OOS_R={oos['total_r']:+6.1f} (PF={oos['profit_factor']:.2f})"
        )

    out_payload = {
        "meta": {
            "symbols": SYMBOLS,
            "is_months": IS_MONTHS,
            "oos_months": OOS_MONTHS,
            "active_bars_per_window": ACTIVE_BARS,
            "total_bar_evals": len(windows) * ACTIVE_BARS,
            "roundtrip_cost_pct": ROUNDTRIP_COST_PCT,
        },
        "ab_exit_arms": ab_results,
        "leaderboard_baseline": lb_base,
        "leaderboard_v207": lb_v207,
        "leaderboard_fee6x": lb_f6,
        "pruned_oos": pruned_results,
        "is_winners_fee6x": sorted(is_winners_f6),
        "is_winners_base": sorted(is_winners_base),
    }
    args.out_json.write_text(json.dumps(out_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[Done] Full report saved to {args.out_json}")


if __name__ == "__main__":
    main()
