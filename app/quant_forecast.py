"""Local quantitative behavior forecasting engine powered by adaptive Top-K strategies."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from strategies_v2.base import MarketContext, atr, bollinger, ema
from trader.adaptive_selector import CoinSelectionReport, select_for_coin
from validation_core.contracts import Bar


@dataclass(frozen=True)
class QuantForecast:
    inst_id: str
    in_candidate_pool: bool
    top_k: int
    direction: str  # "偏多 ↑" | "偏空 ↓" | "震荡 →"
    bias_score: float  # -1.0 .. +1.0
    confidence: float  # 0 .. 100
    horizon_bars: int
    anchor_price: float
    expected_path: tuple[float, ...]
    upper_band: tuple[float, ...]
    lower_band: tuple[float, ...]
    target_price: float
    expected_change_pct: float
    selected_names: tuple[str, ...]
    strategy_votes: tuple[str, ...]
    summary_line: str
    report: CoinSelectionReport


def build_quant_forecast(
    inst_id: str,
    bars: tuple[Bar, ...] | list[Bar],
    *,
    funding_rate: float = 0.0,
    top_k: int = 3,
    in_candidate_pool: bool = False,
    preselected_ids: tuple[str, ...] | None = None,
    horizon_bars: int = 18,
) -> QuantForecast:
    """Compute a local multi-bar quantitative behavior forecast from selected Top-K strategies."""
    if len(bars) < 35:
        raise ValueError("K线数量不足，至少需要 35 根 K 线才能生成量化行为预测")

    ctx = MarketContext.from_bars(inst_id, tuple(bars), funding_rate=funding_rate)
    lookback = min(220, max(90, ctx.n - 20))
    report = select_for_coin(ctx, top_k=max(1, min(8, top_k)), lookback_bars=lookback)

    # If candidate coin already has dynamically chosen strategy IDs in engine cache, align with them
    selected_rows = list(report.selected_strategies)
    if in_candidate_pool and preselected_ids:
        score_map = {r.strategy_id: r for r in report.all_scores}
        matched = [score_map[sid] for sid in preselected_ids if sid in score_map]
        if matched:
            selected_rows = matched[: max(1, top_k)]

    close = ctx.close
    anchor = float(close[-1])
    atr_arr = atr(ctx.high, ctx.low, close, 14)
    atr_val = float(atr_arr[-1]) if np.isfinite(atr_arr[-1]) and atr_arr[-1] > 0 else max(anchor * 0.003, 1e-6)
    ema7 = ema(close, 7)
    ema25 = ema(close, 25)
    bb_mid, _, _ = bollinger(close, 20, 2.0)

    # ---- 1. Aggregate strategy signal votes ----
    long_w = 0.0
    short_w = 0.0
    total_w = 0.0
    tp_targets: list[tuple[float, float]] = []
    votes_txt: list[str] = []

    for row in selected_rows:
        w = max(10.0, float(row.composite_score))
        total_w += w
        sig = row.live_signal
        if sig.side == "LONG":
            long_w += w * max(0.35, float(sig.confidence))
            votes_txt.append(f"{row.name}:多")
            if sig.take_profit_price and sig.take_profit_price > anchor:
                tp_targets.append((float(sig.take_profit_price), w))
        elif sig.side == "SHORT":
            short_w += w * max(0.35, float(sig.confidence))
            votes_txt.append(f"{row.name}:空")
            if sig.take_profit_price and 0 < sig.take_profit_price < anchor:
                tp_targets.append((float(sig.take_profit_price), w))

    sig_bias = ((long_w - short_w) / total_w) if total_w > 0 else 0.0

    # ---- 2. Quantitative regime & structure drift ----
    prof = report.profile
    mom_raw = (float(ema7[-1]) - float(ema25[-1])) / max(atr_val, 1e-9) if (np.isfinite(ema7[-1]) and np.isfinite(ema25[-1])) else 0.0
    mom_bias = math.tanh(mom_raw * 0.35)

    chan_bias = 0.0
    if prof.chan is not None:
        if prof.chan.bs_point in {"1B", "2B", "3B"}:
            chan_bias += 0.55
        elif prof.chan.bs_point in {"1S", "2S", "3S"}:
            chan_bias -= 0.55
        if prof.chan.divergence == "BULL_DIV":
            chan_bias += 0.30
        elif prof.chan.divergence == "BEAR_DIV":
            chan_bias -= 0.30
        chan_bias += 0.15 * float(prof.chan.latest_stroke_dir)

    mr_bias = 0.0
    if np.isfinite(bb_mid[-1]):
        dist_mid = (float(bb_mid[-1]) - anchor) / max(atr_val, 1e-9)
        if prof.primary_regime == "RANGE" or prof.variance_ratio < 0.92:
            mr_bias = math.tanh(dist_mid * 0.45)

    fund_bias = 0.0
    if abs(funding_rate) >= 0.0003:
        fund_bias = -math.tanh((funding_rate / 0.0008) * 0.5)

    # Combine strategy consensus (highest weight when active) + quant structure
    if abs(sig_bias) >= 0.18:
        bias = 0.62 * math.tanh(sig_bias * 1.4) + 0.18 * mom_bias + 0.12 * chan_bias + 0.08 * mr_bias
    else:
        bias = 0.36 * mom_bias + 0.28 * chan_bias + 0.26 * mr_bias + 0.10 * fund_bias
    bias = max(-1.0, min(1.0, bias))

    # Confidence combines regime clarity, strategy agreement, and empirical score
    avg_comp = float(np.mean([r.composite_score for r in selected_rows])) if selected_rows else 50.0
    agreement = abs(sig_bias) if abs(sig_bias) > 0 else abs(bias) * 0.65
    confidence = float(np.clip(38.0 + avg_comp * 0.35 + agreement * 32.0, 28.0, 92.0))

    if bias >= 0.16:
        direction = "偏多 ↑"
    elif bias <= -0.16:
        direction = "偏空 ↓"
    else:
        direction = "震荡 →"

    # ---- 3. Build multi-bar projected trajectory + ATR uncertainty cone ----
    # Target displacement in ATR units over horizon_bars
    base_atr_move = bias * (1.55 + 1.15 * min(1.0, prof.adx / 35.0)) * math.sqrt(horizon_bars / 6.0)
    raw_target = anchor + base_atr_move * atr_val

    # Blend with explicit strategy take-profit targets if consensus agrees
    if tp_targets and abs(sig_bias) >= 0.18:
        w_sum = sum(w for _, w in tp_targets)
        avg_tp = sum(px * w for px, w in tp_targets) / w_sum
        raw_target = 0.55 * raw_target + 0.45 * avg_tp

    max_dev = 3.2 * math.sqrt(horizon_bars / 4.0) * atr_val
    target = max(anchor * 0.5, min(anchor * 1.6, anchor + max(-max_dev, min(max_dev, raw_target - anchor))))

    # Subtle realistic wave component (mean-reversion oscillation in RANGE, smooth concave trend in TREND)
    osc_amp = atr_val * (0.28 if prof.primary_regime == "RANGE" else 0.14)
    phase_sign = 1.0 if bias >= 0 else -1.0

    exp_pts: list[float] = []
    up_pts: list[float] = []
    lo_pts: list[float] = []

    for step in range(1, horizon_bars + 1):
        frac = step / horizon_bars
        # Smooth ease-out curve + slight realistic pullback wave
        eased = 1.0 - (1.0 - frac) ** 1.35
        wave = math.sin(frac * math.pi * 2.0) * osc_amp * (1.0 - 0.45 * frac) * (-phase_sign)
        val = max(1e-9, anchor + (target - anchor) * eased + wave)
        cone = atr_val * math.sqrt(step) * 0.85
        exp_pts.append(val)
        up_pts.append(val + cone)
        lo_pts.append(max(1e-9, val - cone))

    final_target = exp_pts[-1]
    chg_pct = ((final_target - anchor) / anchor * 100.0) if anchor > 0 else 0.0
    sel_names = tuple(r.name for r in selected_rows)
    pool_tag = f"候选币·同步Top-{len(sel_names)}" if in_candidate_pool else f"现场择策·Top-{len(sel_names)}"
    summary = f"{pool_tag} | {direction} {chg_pct:+.2f}% (置信 {confidence:.0f}%) | {', '.join(sel_names[:3])}"

    return QuantForecast(
        inst_id=inst_id,
        in_candidate_pool=in_candidate_pool,
        top_k=len(sel_names),
        direction=direction,
        bias_score=bias,
        confidence=confidence,
        horizon_bars=horizon_bars,
        anchor_price=anchor,
        expected_path=tuple(exp_pts),
        upper_band=tuple(up_pts),
        lower_band=tuple(lo_pts),
        target_price=final_target,
        expected_change_pct=chg_pct,
        selected_names=sel_names,
        strategy_votes=tuple(votes_txt),
        summary_line=summary,
        report=report,
    )
