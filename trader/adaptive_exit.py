"""Per-coin adaptive TP/SL calibration, fee-floor gate, breakeven lock, and ATR trailing take-profit."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import numpy as np

from strategies_v2.base import MarketContext, atr
from trader.adaptive_selector import CoinQuantProfile
from trader.config import TraderSettings
from trader.risk import InstrumentSpec
from validation_core.contracts import FrozenPlan

# Conservative OKX perpetual market round-trip cost: taker 0.05% x 2 + slippage 0.02% x 2 = 0.14%
ROUNDTRIP_COST_PCT = 0.14


@dataclass(frozen=True)
class AdaptiveExitPlan:
    stop_price: Decimal
    take_profit_price: Decimal
    target_r: Decimal
    fee_floor_ok: bool
    expected_move_pct: float
    mfe_q65_pct: float
    trail_atr_mult: float
    reason: str


@dataclass(frozen=True)
class TrailingDecision:
    peak_price: Decimal
    trail_stop_price: Decimal | None
    breakeven_armed: bool
    newly_armed_breakeven: bool
    newly_raised_trail: bool
    should_close: bool
    close_reason: str
    current_r: float
    peak_r: float


def compute_coin_mfe_stats(ctx: MarketContext, horizon_bars: int = 18) -> tuple[float, float]:
    """Compute empirical (median, 65th-percentile) forward max excursion (%) over recent swings."""
    n = ctx.n
    if n < horizon_bars + 20:
        return 0.0, 0.0
    start = max(0, n - 220)
    close = ctx.close[start:]
    high = ctx.high[start:]
    low = ctx.low[start:]
    m = len(close)
    excursions: list[float] = []
    # Sample every 3 bars for speed (<1ms)
    for i in range(0, m - horizon_bars, 3):
        c0 = float(close[i])
        if c0 <= 0:
            continue
        up_move = (float(np.max(high[i + 1 : i + 1 + horizon_bars])) - c0) / c0 * 100.0
        dn_move = (c0 - float(np.min(low[i + 1 : i + 1 + horizon_bars]))) / c0 * 100.0
        # Take the dominant directional excursion for each window
        excursions.append(max(up_move, dn_move))
    if not excursions:
        return 0.0, 0.0
    arr = np.array(excursions, dtype=np.float64)
    return float(np.percentile(arr, 50)), float(np.percentile(arr, 65))


def regime_trail_multiplier(profile: CoinQuantProfile) -> float:
    """Return adaptive ATR trailing pullback multiplier for this coin's regime."""
    if profile.primary_regime in {"RANGE", "CROWDED_FUNDING"}:
        return 0.80  # Tighter profit lock in mean-reverting / crowded coins
    if profile.primary_regime == "TREND" and profile.kaufman_er >= 0.45:
        return 1.30  # Give strong trends room to breathe
    return 1.00


def calibrate_adaptive_exit(
    *,
    plan: FrozenPlan,
    profile: CoinQuantProfile,
    ctx: MarketContext,
    spec: InstrumentSpec,
    settings: TraderSettings,
    mark_price: Decimal,
) -> AdaptiveExitPlan:
    """Calibrate per-coin take-profit R and enforce round-trip fee floor."""
    entry_raw = mark_price if settings.order_type == "market" else (plan.entry_limit or mark_price)
    entry = spec.round_price(entry_raw)
    stop = spec.round_price(plan.stop_price) if plan.stop_price is not None else entry
    risk_dist = abs(entry - stop)
    direction = Decimal("1") if plan.decision == "LONG" else Decimal("-1")

    trail_mult = regime_trail_multiplier(profile)
    _, mfe_q65_pct = compute_coin_mfe_stats(ctx, horizon_bars=18)

    if entry <= 0 or risk_dist <= 0:
        return AdaptiveExitPlan(
            stop_price=stop,
            take_profit_price=entry,
            target_r=Decimal("1.5"),
            fee_floor_ok=False,
            expected_move_pct=0.0,
            mfe_q65_pct=mfe_q65_pct,
            trail_atr_mult=trail_mult,
            reason="INVALID_RISK_DIST",
        )

    stop_pct = float(risk_dist / entry) * 100.0

    # Base target R from coin's quantitative regime
    if profile.primary_regime in {"RANGE", "CROWDED_FUNDING"}:
        base_r, lo_r, hi_r = 1.25, 1.05, 1.55
    elif profile.primary_regime == "TREND" and profile.kaufman_er >= 0.45:
        base_r, lo_r, hi_r = 2.15, 1.65, 2.60
    else:
        base_r, lo_r, hi_r = 1.60, 1.25, 2.00

    # Blend with coin's empirical 65th-percentile MFE so TP matches realistic swing size
    if mfe_q65_pct > 0 and stop_pct > 0:
        empirical_r = mfe_q65_pct / stop_pct
        blended_r = 0.50 * base_r + 0.50 * float(np.clip(empirical_r, lo_r, hi_r))
    else:
        blended_r = base_r

    target_r_f = float(np.clip(blended_r, lo_r, hi_r))
    expected_move_pct = target_r_f * stop_pct
    min_move_pct = max(0.20, float(settings.min_fee_multiple) * ROUNDTRIP_COST_PCT)

    fee_ok = expected_move_pct >= min_move_pct
    if not fee_ok and stop_pct > 0:
        needed_r = min_move_pct / stop_pct
        # Only stretch TP to clear the fee floor if the coin empirically moves that far and R <= 2.4
        if needed_r <= 2.4 and (mfe_q65_pct <= 0 or mfe_q65_pct >= min_move_pct * 0.90):
            target_r_f = needed_r
            expected_move_pct = target_r_f * stop_pct
            fee_ok = True

    target_r = Decimal(f"{target_r_f:.2f}")
    tp_raw = entry + direction * target_r * risk_dist
    tp = spec.round_price(tp_raw) if tp_raw > 0 else entry
    fee_mult_actual = expected_move_pct / ROUNDTRIP_COST_PCT

    if not fee_ok:
        reason = (
            f"FEE_FLOOR_TOO_NARROW (预期盈利{expected_move_pct:.2f}% < "
            f"门槛{min_move_pct:.2f}%, 仅{fee_mult_actual:.1f}x成本, MFE65={mfe_q65_pct:.2f}%)"
        )
    else:
        reason = (
            f"{profile.primary_regime}自适应TP={target_r}R "
            f"(预期{expected_move_pct:.2f}%, {fee_mult_actual:.1f}x成本, MFE65={mfe_q65_pct:.2f}%, 追踪={trail_mult}ATR)"
        )

    return AdaptiveExitPlan(
        stop_price=stop,
        take_profit_price=tp,
        target_r=target_r,
        fee_floor_ok=fee_ok,
        expected_move_pct=expected_move_pct,
        mfe_q65_pct=mfe_q65_pct,
        trail_atr_mult=trail_mult,
        reason=reason,
    )


def evaluate_trailing_protection(
    *,
    side: str,
    entry_price: Decimal,
    stop_price: Decimal | None,
    mark_price: Decimal,
    peak_price: Decimal | None,
    current_trail_stop: Decimal | None,
    breakeven_armed: bool,
    atr_val: float,
    trail_atr_mult: float,
    settings: TraderSettings,
) -> TrailingDecision:
    """Update peak price, breakeven floor, and adaptive ATR trailing take-profit line."""
    is_long = side.upper() == "LONG"
    direction = Decimal("1") if is_long else Decimal("-1")

    # Initialize or update peak price seen in trade's favor
    if peak_price is None or peak_price <= 0:
        new_peak = mark_price
    elif is_long:
        new_peak = max(peak_price, mark_price)
    else:
        new_peak = min(peak_price, mark_price)

    if stop_price is None or entry_price <= 0:
        return TrailingDecision(new_peak, current_trail_stop, breakeven_armed, False, False, False, "", 0.0, 0.0)

    risk_dist = abs(entry_price - stop_price)
    if risk_dist <= 0:
        return TrailingDecision(new_peak, current_trail_stop, breakeven_armed, False, False, False, "", 0.0, 0.0)

    cur_r = float(direction * (mark_price - entry_price) / risk_dist)
    peak_r = float(direction * (new_peak - entry_price) / risk_dist)
    peak_move_pct = float(abs(new_peak - entry_price) / entry_price) * 100.0

    new_trail = current_trail_stop
    new_be = breakeven_armed
    newly_armed_be = False
    newly_raised_trail = False

    def _ratchet(candidate: Decimal) -> None:
        nonlocal new_trail, newly_raised_trail
        if new_trail is None:
            new_trail = candidate
            newly_raised_trail = True
        elif is_long and candidate > new_trail:
            new_trail = candidate
            newly_raised_trail = True
        elif not is_long and candidate < new_trail:
            new_trail = candidate
            newly_raised_trail = True

    # 1. Breakeven Lock (移动保本): arm once peak >= trigger_r AND covers >= 2.5x round-trip cost
    if (
        settings.enable_breakeven
        and peak_r >= float(settings.breakeven_trigger_r)
        and peak_move_pct >= 2.5 * ROUNDTRIP_COST_PCT
    ):
        # Lock entry + max(0.15R, 0.20% fee buffer) so closed PnL is strictly positive after fees
        be_offset = max(Decimal("0.15") * risk_dist, Decimal("0.0020") * entry_price)
        be_floor = entry_price + direction * be_offset
        _ratchet(be_floor)
        if not new_be:
            new_be = True
            newly_armed_be = True

    # 2. Adaptive ATR Trailing Take-Profit (追踪锁利): ratchet behind peak once peak >= trailing_trigger_r
    if settings.enable_trailing_tp and peak_r >= float(settings.trailing_trigger_r):
        # Pullback distance = max(trail_atr_mult * ATR, 0.35 * risk_dist) capped at 55% of current peak gain
        atr_dec = Decimal(f"{max(0.0, atr_val):.8f}")
        mult_dec = Decimal(f"{max(0.5, trail_atr_mult):.2f}")
        pullback = atr_dec * mult_dec if atr_dec > 0 else Decimal("0.45") * risk_dist
        peak_gain = abs(new_peak - entry_price)
        # Never trail tighter than 0.25% (avoid noise wick-out) and never give back > 55% of peak profit
        min_pullback = Decimal("0.0025") * entry_price
        max_pullback = peak_gain * Decimal("0.55")
        effective_pullback = (
            min(max(pullback, min_pullback), max_pullback) if max_pullback > min_pullback else max_pullback
        )
        if effective_pullback > 0:
            trail_line = new_peak - direction * effective_pullback
            # Ensure trailing line stays strictly profitable (above entry + fee buffer)
            min_profit_floor = entry_price + direction * (Decimal("0.0020") * entry_price)
            if (is_long and trail_line > min_profit_floor) or (not is_long and trail_line < min_profit_floor):
                _ratchet(trail_line)

    # 3. Check if mark_price crossed the active protection line
    should_close = False
    close_reason = ""
    if new_trail is not None:
        hit = (mark_price <= new_trail) if is_long else (mark_price >= new_trail)
        if hit:
            should_close = True
            if settings.enable_trailing_tp and peak_r >= float(settings.trailing_trigger_r):
                close_reason = f"EXIT_TRAILING_TP (峰+{peak_r:.2f}R → 锁利{cur_r:+.2f}R)"
            else:
                close_reason = f"EXIT_BREAKEVEN_LOCK (峰+{peak_r:.2f}R → 保本{cur_r:+.2f}R)"

    return TrailingDecision(
        peak_price=new_peak,
        trail_stop_price=new_trail,
        breakeven_armed=new_be,
        newly_armed_breakeven=newly_armed_be,
        newly_raised_trail=newly_raised_trail,
        should_close=should_close,
        close_reason=close_reason,
        current_r=cur_r,
        peak_r=peak_r,
    )


def latest_atr_from_bars(ctx: MarketContext) -> float:
    if ctx.n < 16:
        return 0.0
    val = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
    return 0.0 if np.isnan(val) else float(val)
