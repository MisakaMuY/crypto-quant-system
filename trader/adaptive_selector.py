"""Per-coin quantitative profiler + rolling walk-forward adaptive strategy selector.

Implements catalog meta-strategies STR-068 (regime routing), STR-069 (online expert weighting),
STR-074 (multi-strategy combination), and STR-088 (funding/crowding overlay):
1. Profile each coin quantitatively (Kaufman ER, Lo-MacKinlay Variance Ratio, ADX,
   volatility/Squeeze percentile, volume activity, funding crowding, Chan Theory structure).
2. Run a fast, causal rolling walk-forward backtest (with taker fees + slippage) of every
   candidate strategy on THIS coin's recent history, with Bayesian shrinkage for small samples.
3. Combine Regime-Fit score + Walk-Forward empirical score to dynamically pick the Top-K
   best strategies for THIS specific coin, then aggregate their live signals via weighted voting.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import numpy as np

from strategies_v2.base import (
    MarketContext,
    StrategySignal,
    StrategyV2,
    adx_di,
    atr,
    bollinger,
    keltner,
)
from strategies_v2.chan import ChanAnalysis, analyze_chan
from strategies_v2.registry import ALL_STRATEGIES_V2, fast_strategies_v2
from validation_core.contracts import FrozenPlan


@dataclass(frozen=True)
class CoinQuantProfile:
    inst_id: str
    last_price: float
    kaufman_er: float  # 0 (pure noise) .. 1 (pure trend)
    variance_ratio: float  # >1 trending/momentum, <1 mean-reverting, ~1 random walk
    adx: float
    atr_pct: float  # ATR / close (%)
    bb_width_pct: float  # current BB width percentile over recent 100 bars (0..100)
    is_squeeze: bool
    volume_ratio: float
    funding_rate: float
    chan: ChanAnalysis
    primary_regime: str  # TREND | RANGE | SQUEEZE | CROWDED_FUNDING | TRANSITION
    summary_cn: str


@dataclass(frozen=True)
class StrategyScoreRow:
    strategy_id: str
    catalog_ref: str
    name: str
    family: str
    regime_fit: float  # 0 .. 100
    trades: int
    win_rate: float  # 0 .. 1
    expectancy_r: float  # raw avg R per trade (after costs)
    shrunk_r: float  # Bayesian-shrunk R per trade
    net_return_pct: float
    max_dd_r: float
    perf_score: float  # 0 .. 100
    composite_score: float  # 0 .. 100
    live_signal: StrategySignal
    selected: bool = False


@dataclass(frozen=True)
class CoinSelectionReport:
    profile: CoinQuantProfile
    selected_strategies: tuple[StrategyScoreRow, ...]
    all_scores: tuple[StrategyScoreRow, ...]
    consensus_side: str  # "LONG" | "SHORT" | "NO_TRADE"
    consensus_score: float  # weighted vote strength
    consensus_signal: StrategySignal | None
    consensus_reason: str


def compute_kaufman_er(close: np.ndarray, period: int = 24) -> float:
    if len(close) <= period:
        return 0.0
    change = abs(float(close[-1] - close[-1 - period]))
    volatility = float(np.sum(np.abs(np.diff(close[-1 - period :]))))
    return change / volatility if volatility > 0 else 0.0


def compute_variance_ratio(close: np.ndarray, q: int = 4, window: int = 120) -> float:
    """Lo-MacKinlay Variance Ratio VR(q) = Var(r_q) / (q * Var(r_1))."""
    seg = close[-window:] if len(close) >= window else close
    if len(seg) < q * 4:
        return 1.0
    log_p = np.log(np.maximum(seg, 1e-12))
    r1 = np.diff(log_p)
    rq = log_p[q:] - log_p[:-q]
    v1 = float(np.var(r1, ddof=1))
    vq = float(np.var(rq, ddof=1))
    if v1 <= 1e-18:
        return 1.0
    return float(np.clip(vq / (q * v1), 0.2, 3.0))


def profile_coin(ctx: MarketContext) -> CoinQuantProfile:
    """Build a multi-dimensional quantitative profile for one coin."""
    close = ctx.close
    last_px = float(close[-1]) if ctx.n else 0.0
    er = compute_kaufman_er(close, 24)
    vr = compute_variance_ratio(close, q=4, window=120)
    adx_arr, _, _ = adx_di(ctx.high, ctx.low, close, 14)
    adx_val = float(adx_arr[-1]) if ctx.n and not np.isnan(adx_arr[-1]) else 15.0
    atr_arr = atr(ctx.high, ctx.low, close, 14)
    atr_val = float(atr_arr[-1]) if ctx.n and not np.isnan(atr_arr[-1]) else 0.0
    atr_pct = (atr_val / last_px * 100.0) if last_px > 0 else 0.0

    bb_mid, bb_lo, bb_hi = bollinger(close, 20, 2.0)
    _, kc_lo, kc_hi = keltner(ctx.high, ctx.low, close, 20, 1.5)
    valid_bb = (bb_hi - bb_lo) / np.where(bb_mid > 0, bb_mid, np.nan)
    valid_vals = valid_bb[~np.isnan(valid_bb)][-100:]
    if len(valid_vals) >= 5:
        cur_w = float(valid_vals[-1])
        bb_pct = float(np.mean(valid_vals <= cur_w) * 100.0)
    else:
        bb_pct = 50.0

    is_squeeze = bool(
        ctx.n >= 25
        and not np.isnan(bb_lo[-1])
        and not np.isnan(kc_lo[-1])
        and bb_lo[-1] > kc_lo[-1]
        and bb_hi[-1] < kc_hi[-1]
    )

    vol_avg = float(np.mean(ctx.volume[-21:-1])) if ctx.n >= 22 else 0.0
    vol_ratio = float(ctx.volume[-1] / vol_avg) if vol_avg > 0 else 1.0
    chan = analyze_chan(ctx)

    # Determine dominant quantitative regime
    if abs(ctx.funding_rate) >= 0.0003:
        primary = "CROWDED_FUNDING"
        summary = f"资金费率极端拥挤({ctx.funding_rate * 100:+.4f}%)，防单边踩踏，优先费率反转/背驰类策略"
    elif is_squeeze or bb_pct <= 18.0:
        primary = "SQUEEZE"
        summary = f"低波压缩蓄势(BB宽度分位={bb_pct:.0f}%)，优先波动突破/NR7/旗形/缠论三买三卖"
    elif adx_val >= 23.0 and (er >= 0.32 or vr >= 1.10):
        primary = "TREND"
        summary = f"明确单边趋势(ADX={adx_val:.1f}, ER={er:.2f}, VR={vr:.2f})，优先趋势跟踪/回踩/动量策略"
    elif adx_val < 20.0 and vr <= 0.96 and er < 0.28:
        primary = "RANGE"
        summary = f"均值回归震荡(ADX={adx_val:.1f}, VR={vr:.2f}, ER={er:.2f})，优先布林/ZScore/VWAP/缠论一买一卖"
    else:
        primary = "TRANSITION"
        summary = f"状态切换过渡期(ADX={adx_val:.1f}, ER={er:.2f}, VR={vr:.2f})，优先结构反转/缠论二买二卖/多因子"

    return CoinQuantProfile(
        inst_id=ctx.inst_id,
        last_price=last_px,
        kaufman_er=er,
        variance_ratio=vr,
        adx=adx_val,
        atr_pct=atr_pct,
        bb_width_pct=bb_pct,
        is_squeeze=is_squeeze,
        volume_ratio=vol_ratio,
        funding_rate=ctx.funding_rate,
        chan=chan,
        primary_regime=primary,
        summary_cn=summary,
    )


def score_regime_fit(profile: CoinQuantProfile, strategy: StrategyV2) -> float:
    """Compute 0..100 regime compatibility score between coin profile and strategy."""
    meta = strategy.meta
    score = 45.0

    # Primary regime match
    if profile.primary_regime in meta.preferred_regimes:
        score += 30.0
    elif "TRANSITION" in meta.preferred_regimes:
        score += 12.0

    # Continuous quantitative feature alignment
    if meta.family == "趋势" or meta.strategy_id == "STR031_XS_MOMENTUM":
        # Rewards high ER, VR > 1, high ADX
        score += float(np.clip((profile.kaufman_er - 0.25) * 45.0, -15.0, 20.0))
        score += float(np.clip((profile.variance_ratio - 1.0) * 25.0, -12.0, 15.0))
        if profile.adx < 16.0:
            score -= 12.0
    elif meta.family == "均值回归" or meta.strategy_id == "STR032_XS_REVERSAL":
        # Rewards VR < 1, low ER, low ADX
        score += float(np.clip((1.0 - profile.variance_ratio) * 35.0, -15.0, 18.0))
        score += float(np.clip((0.30 - profile.kaufman_er) * 40.0, -15.0, 15.0))
        if profile.adx > 30.0:
            score -= 18.0
    elif meta.family == "价格行为":
        if profile.is_squeeze or profile.bb_width_pct <= 25.0:
            if meta.strategy_id in {"STR023_NR7_BREAKOUT_5M_RESEARCH", "STR026_FLAG_TRIANGLE"}:
                score += 18.0
        if profile.volume_ratio >= 1.2:
            score += 8.0
    elif meta.family == "缠论":
        ch = profile.chan
        if ch.latest_zhongshu is not None:
            score += 10.0
            if meta.strategy_id == "CHAN_003_THIRD_BS" and ch.price_vs_zs in {"ABOVE", "BELOW"}:
                score += 18.0
            elif meta.strategy_id == "CHAN_001_FIRST_BS" and ch.divergence != "NONE":
                score += 22.0
            elif meta.strategy_id == "CHAN_002_SECOND_BS" and len(ch.strokes) >= 3:
                score += 12.0
        if ch.bs_point != "NONE":
            score += 10.0
    elif meta.family == "加密衍生品":
        if meta.strategy_id == "STR082_FUNDING_REVERSAL":
            score += 25.0 if abs(profile.funding_rate) >= 0.0003 else -25.0
        elif meta.strategy_id == "STR083_DELEVERAGE_REBOUND":
            score += 15.0 if profile.atr_pct >= 0.6 else -5.0

    return float(np.clip(score, 5.0, 100.0))


def rolling_backtest_strategy(
    ctx: MarketContext,
    strategy: StrategyV2,
    *,
    lookback_bars: int = 240,
    eval_step: int = 2,
    fee_bps: float = 5.0,
    slip_bps: float = 2.0,
) -> tuple[int, float, float, float, float, float]:
    """Fast causal walk-forward simulation on THIS coin's recent bars.

    Returns (trades, win_rate, raw_expectancy_r, shrunk_r, net_return_pct, max_dd_r).
    """
    n = ctx.n
    warmup = max(strategy.meta.min_bars, 75)
    start = max(warmup, n - lookback_bars)
    if start >= n - 4:
        return 0, 0.0, 0.0, 0.0, 0.0, 0.0

    cost_rate = 2.0 * (fee_bps + slip_bps) / 10_000.0
    r_list: list[float] = []
    ret_list: list[float] = []
    idx = start
    while idx < n - 2:
        sub = ctx.slice_prefix(idx + 1)
        sig = strategy.evaluate(sub)
        if sig.side not in {"LONG", "SHORT"} or sig.stop_price <= 0 or sig.entry_price <= 0:
            idx += eval_step
            continue

        # Realistic next-bar open entry (zero look-ahead)
        entry = float(ctx.open[idx + 1])
        stop = sig.stop_price
        tp = sig.take_profit_price
        direction = 1.0 if sig.side == "LONG" else -1.0
        risk_dist = direction * (entry - stop)
        if risk_dist <= 0:
            idx += eval_step
            continue
        if tp <= 0 or direction * (tp - entry) <= 0:
            tp = entry + direction * 2.0 * risk_dist

        exit_px = entry
        end_bar = min(n - 1, idx + 1 + max(3, sig.hold_bars))
        exit_bar = end_bar
        for j in range(idx + 1, end_bar + 1):
            hi, lo = float(ctx.high[j]), float(ctx.low[j])
            # Conservative OHLC assumption: stop checked first if both hit in same bar
            if direction > 0:
                if lo <= stop:
                    exit_px = stop
                    exit_bar = j
                    break
                if hi >= tp:
                    exit_px = tp
                    exit_bar = j
                    break
            else:
                if hi >= stop:
                    exit_px = stop
                    exit_bar = j
                    break
                if lo <= tp:
                    exit_px = tp
                    exit_bar = j
                    break
        else:
            exit_px = float(ctx.close[end_bar])

        raw_ret = direction * (exit_px - entry) / entry
        net_ret = raw_ret - cost_rate
        risk_frac = risk_dist / entry
        r_mult = net_ret / risk_frac if risk_frac > 0 else 0.0
        r_list.append(float(np.clip(r_mult, -3.0, 5.0)))
        ret_list.append(net_ret)
        # Jump past trade exit so we never overlap positions on the same coin
        idx = exit_bar + 2

    trades = len(r_list)
    if trades == 0:
        return 0, 0.0, 0.0, 0.0, 0.0, 0.0

    wins = sum(1 for r in r_list if r > 0)
    win_rate = wins / trades
    exp_r = float(np.mean(r_list))
    # Bayesian shrinkage toward 0 with prior pseudo-count=4 to prevent 1-trade overfitting
    shrunk_r = (trades / (trades + 4.0)) * exp_r
    net_ret_pct = float(np.sum(ret_list) * 100.0)

    # Max drawdown in R units
    eq = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in r_list:
        eq += r
        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)

    return trades, win_rate, exp_r, shrunk_r, net_ret_pct, max_dd


def determine_dynamic_selection(
    profile: CoinQuantProfile,
    scored: list[StrategyScoreRow],
    *,
    max_k: int = 8,
) -> tuple[list[StrategyScoreRow], list[StrategyScoreRow], str]:
    """Dynamically choose how many strategies (0..max_k) qualify for this coin right now.

    Instead of a fixed K, selection adapts to:
    - Quality floor: composite_score >= 58 and not actively losing in walk-forward (shrunk_r >= -0.05)
    - Regime clarity elbow: tight focus (up to 4) in clear single-driver regimes, broader consensus
      (up to 6) in range/transition regimes, and 0 (sit out) when no strategy clears the bar.
    """
    if not scored:
        return [], [], "无候选策略"

    if profile.primary_regime == "CROWDED_FUNDING" or (
        profile.primary_regime == "TREND" and profile.kaufman_er >= 0.55
    ):
        gap = 9.0
        cap = min(max_k, 4)
        mode_note = "强单边/拥挤聚焦"
    elif profile.primary_regime == "SQUEEZE":
        gap = 11.0
        cap = min(max_k, 5)
        mode_note = "压缩突破窗口"
    else:
        gap = 12.0
        cap = min(max_k, 6)
        mode_note = "震荡/切换多策略共识"

    quality_floor = 58.0
    qualified_top = next(
        (r for r in scored if r.composite_score >= quality_floor and (r.trades == 0 or r.shrunk_r >= -0.05)),
        None,
    )
    if qualified_top is None:
        return [], list(scored), f"无达标策略(<{quality_floor:.0f}分或近期回测为负)，本币暂观望"

    cutoff = max(quality_floor, qualified_top.composite_score - gap)
    selected_rows: list[StrategyScoreRow] = []
    family_counts: dict[str, int] = {}
    final_all: list[StrategyScoreRow] = []
    for row in scored:
        passes_bar = (
            row.composite_score >= cutoff
            and (row.trades == 0 or row.shrunk_r >= -0.05)
            and len(selected_rows) < cap
            and family_counts.get(row.family, 0) < 2
        )
        if passes_bar:
            marked = StrategyScoreRow(**{**row.__dict__, "selected": True})
            selected_rows.append(marked)
            family_counts[row.family] = family_counts.get(row.family, 0) + 1
            final_all.append(marked)
        else:
            final_all.append(row)

    note = f"{mode_note}·动态选{len(selected_rows)}个(门槛>={cutoff:.0f})"
    return selected_rows, final_all, note


def _build_consensus(
    profile: CoinQuantProfile,
    selected_rows: list[StrategyScoreRow],
    final_all: list[StrategyScoreRow],
    selection_note: str = "",
) -> CoinSelectionReport:
    if not selected_rows:
        return CoinSelectionReport(
            profile=profile,
            selected_strategies=(),
            all_scores=tuple(final_all),
            consensus_side="NO_TRADE",
            consensus_score=0.0,
            consensus_signal=None,
            consensus_reason=selection_note or "当前无达标策略，暂停该币开仓",
        )

    long_vote = 0.0
    short_vote = 0.0
    long_sigs: list[tuple[float, StrategyScoreRow]] = []
    short_sigs: list[tuple[float, StrategyScoreRow]] = []

    for row in selected_rows:
        w = (row.composite_score / 100.0) * max(0.3, row.live_signal.confidence)
        if row.live_signal.side == "LONG":
            long_vote += w
            long_sigs.append((w, row))
        elif row.live_signal.side == "SHORT":
            short_vote += w
            short_sigs.append((w, row))

    net_vote = long_vote - short_vote
    prefix = f"[{selection_note}] " if selection_note else ""
    if net_vote > 0.25 and long_sigs:
        long_sigs.sort(key=lambda x: x[0], reverse=True)
        lead = long_sigs[0][1]
        names = "+".join(r.catalog_ref for _, r in long_sigs)
        return CoinSelectionReport(
            profile=profile,
            selected_strategies=tuple(selected_rows),
            all_scores=tuple(final_all),
            consensus_side="LONG",
            consensus_score=net_vote,
            consensus_signal=lead.live_signal,
            consensus_reason=f"{prefix}做多 [{names}] (主策略={lead.name}: {lead.live_signal.reason})",
        )
    if net_vote < -0.25 and short_sigs:
        short_sigs.sort(key=lambda x: x[0], reverse=True)
        lead = short_sigs[0][1]
        names = "+".join(r.catalog_ref for _, r in short_sigs)
        return CoinSelectionReport(
            profile=profile,
            selected_strategies=tuple(selected_rows),
            all_scores=tuple(final_all),
            consensus_side="SHORT",
            consensus_score=abs(net_vote),
            consensus_signal=lead.live_signal,
            consensus_reason=f"{prefix}做空 [{names}] (主策略={lead.name}: {lead.live_signal.reason})",
        )

    top_names = ", ".join(f"{r.catalog_ref}({r.composite_score:.0f})" for r in selected_rows)
    return CoinSelectionReport(
        profile=profile,
        selected_strategies=tuple(selected_rows),
        all_scores=tuple(final_all),
        consensus_side="NO_TRADE",
        consensus_score=abs(net_vote),
        consensus_signal=None,
        consensus_reason=f"{prefix}已选 [{top_names}]，当前无触发信号",
    )


def needs_immediate_rescan(
    prev_profile: CoinQuantProfile,
    cur_profile: CoinQuantProfile,
    ctx: MarketContext,
) -> str | None:
    """Detect regime/funding/volatility shifts that should trigger immediate re-selection."""
    if prev_profile.primary_regime != cur_profile.primary_regime:
        return f"状态切换({prev_profile.primary_regime}->{cur_profile.primary_regime})"
    if abs(cur_profile.funding_rate - prev_profile.funding_rate) >= 0.00025:
        return f"资金费率突变({prev_profile.funding_rate*100:+.3f}%->{cur_profile.funding_rate*100:+.3f}%)"
    if abs(cur_profile.kaufman_er - prev_profile.kaufman_er) >= 0.25:
        return f"趋势效率突变(ER {prev_profile.kaufman_er:.2f}->{cur_profile.kaufman_er:.2f})"
    if ctx.n >= 20:
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        last_rng = float(ctx.high[-1] - ctx.low[-1])
        if not np.isnan(a) and a > 0 and last_rng >= 2.2 * a:
            return f"剧烈波动突刺({last_rng/a:.1f}x ATR)"
    if cur_profile.chan.bs_point != "NONE" and cur_profile.chan.bs_point != prev_profile.chan.bs_point:
        return f"缠论新买卖点({cur_profile.chan.bs_point})"
    return None


def evaluate_selected_only(ctx: MarketContext, cached: CoinSelectionReport) -> CoinSelectionReport:
    """Fast intermediate-bar refresh: re-evaluate live signals on currently selected strategies."""
    cur_profile = profile_coin(ctx)
    updated_selected: list[StrategyScoreRow] = []
    for row in cached.selected_strategies:
        strat = ALL_STRATEGIES_V2.get(row.strategy_id)
        if strat is None:
            continue
        live_sig = strat.evaluate(ctx)
        updated_selected.append(StrategyScoreRow(**{**row.__dict__, "live_signal": live_sig}))

    sel_map = {r.strategy_id: r for r in updated_selected}
    updated_all = [sel_map.get(r.strategy_id, r) for r in cached.all_scores]
    return _build_consensus(
        cur_profile,
        updated_selected,
        updated_all,
        selection_note=f"沿用动态{len(updated_selected)}策",
    )


def select_for_coin(
    ctx: MarketContext,
    *,
    top_k: int = 0,
    lookback_bars: int = 240,
    candidates: list[StrategyV2] | None = None,
) -> CoinSelectionReport:
    """Profile one coin, walk-forward score every strategy on it, dynamically pick best ones (or fixed top_k>0)."""
    profile = profile_coin(ctx)
    pool = candidates if candidates is not None else fast_strategies_v2()

    scored: list[StrategyScoreRow] = []
    for strat in pool:
        fit = score_regime_fit(profile, strat)
        trades, wr, exp_r, shrunk_r, net_pct, max_dd = rolling_backtest_strategy(
            ctx, strat, lookback_bars=lookback_bars
        )
        # Map shrunk_r (typically -0.8 .. +0.8) into 0..100 performance score
        if trades > 0:
            perf_score = float(np.clip(50.0 + shrunk_r * 55.0 + (wr - 0.45) * 20.0 - max_dd * 2.5, 0.0, 100.0))
            composite = 0.40 * fit + 0.60 * perf_score
        else:
            perf_score = 45.0
            composite = 0.55 * fit + 0.45 * perf_score

        live_sig = strat.evaluate(ctx)
        scored.append(
            StrategyScoreRow(
                strategy_id=strat.meta.strategy_id,
                catalog_ref=strat.meta.catalog_ref,
                name=strat.meta.name,
                family=strat.meta.family,
                regime_fit=fit,
                trades=trades,
                win_rate=wr,
                expectancy_r=exp_r,
                shrunk_r=shrunk_r,
                net_return_pct=net_pct,
                max_dd_r=max_dd,
                perf_score=perf_score,
                composite_score=composite,
                live_signal=live_sig,
                selected=False,
            )
        )

    scored.sort(key=lambda r: r.composite_score, reverse=True)

    if top_k <= 0:
        selected_rows, final_all, note = determine_dynamic_selection(profile, scored, max_k=8)
    else:
        selected_rows = []
        family_counts: dict[str, int] = {}
        final_all = []
        for row in scored:
            can_pick = len(selected_rows) < top_k and (top_k < 3 or family_counts.get(row.family, 0) < 2)
            if can_pick:
                marked = StrategyScoreRow(**{**row.__dict__, "selected": True})
                selected_rows.append(marked)
                family_counts[row.family] = family_counts.get(row.family, 0) + 1
                final_all.append(marked)
            else:
                final_all.append(row)
        note = f"固定Top-{top_k}"

    return _build_consensus(profile, selected_rows, final_all, selection_note=note)


def signal_to_frozen_plan(inst_id: str, now_ms: int, sig: StrategySignal) -> FrozenPlan:
    """Convert a v2 StrategySignal into FrozenPlan for unified risk/execution pipeline."""
    entry = Decimal(f"{sig.entry_price:.8f}")
    stop = Decimal(f"{sig.stop_price:.8f}")
    risk_dist = abs(sig.entry_price - sig.stop_price)
    target_r = (
        Decimal(f"{abs(sig.take_profit_price - sig.entry_price) / risk_dist:.4f}")
        if (risk_dist > 0 and sig.take_profit_price > 0)
        else Decimal("2.0")
    )
    if target_r <= 0:
        target_r = Decimal("2.0")
    return FrozenPlan(
        case_id=f"adaptive-{inst_id}-{now_ms}",
        manifest_hash="0" * 64,
        strategy_id=sig.strategy_id,
        strategy_version="2.0.0",
        parameter_set_id="0" * 64,
        known_at_ms=now_ms,
        mode="IMMEDIATE",
        decision=sig.side,
        reason_codes=(sig.reason[:80] or "ADAPTIVE_V2",),
        valid_until_ms=now_ms + 300_000,
        hold_ms=max(3, sig.hold_bars) * 300_000,
        entry_limit=entry,
        stop_price=stop,
        stop_reference="MARK",
        target_r=target_r,
        trigger=None,
        trigger_price=None,
    )


def all_strategy_catalog() -> list[StrategyV2]:
    return list(ALL_STRATEGIES_V2.values())
