"""User-configured position sizing & pre-trade checks. No hidden hard blocks."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Any

from trader.adaptive_leverage import compute_smart_leverage, normalize_leverage_mode
from trader.config import TraderSettings
from validation_core.contracts import FrozenPlan
from validation_core.signal_plan import SignalPlan

ZERO = Decimal("0")


@dataclass(frozen=True)
class InstrumentSpec:
    inst_id: str
    ct_val: Decimal  # contract size in base currency (e.g. 0.01 BTC)
    ct_mult: Decimal  # contract multiplier (usually 1)
    lot_sz: Decimal  # quantity step in contracts
    min_sz: Decimal  # minimum contracts
    tick_sz: Decimal  # price tick

    @property
    def unit_size(self) -> Decimal:
        return self.ct_val * self.ct_mult

    def round_qty(self, raw_qty: Decimal) -> Decimal:
        if raw_qty <= 0:
            return ZERO
        return (raw_qty / self.lot_sz).to_integral_value(rounding=ROUND_FLOOR) * self.lot_sz

    def round_price(self, price: Decimal) -> Decimal:
        return (price / self.tick_sz).to_integral_value(rounding=ROUND_HALF_UP) * self.tick_sz


@dataclass(frozen=True)
class SizedOrder:
    inst_id: str
    side: str  # "LONG" | "SHORT"
    qty: Decimal  # in OKX contracts (sz)
    entry_price: Decimal
    stop_price: Decimal | None
    take_profit_price: Decimal | None
    notional_usdt: Decimal
    margin_usdt: Decimal
    estimated_risk_usdt: Decimal
    leverage: int = 3
    leverage_adjusted_from: int | None = None
    leverage_mode: str = "dynamic"
    max_leverage: int = 3
    leverage_reason: str = ""


@dataclass(frozen=True)
class RiskResult:
    allowed: bool
    reason: str
    order: SizedOrder | None = None


def compute_take_profit(
    plan: FrozenPlan, entry_price: Decimal, stop_price: Decimal, spec: InstrumentSpec
) -> Decimal | None:
    risk_dist = abs(entry_price - stop_price)
    if risk_dist <= 0:
        return None
    direction = Decimal("1") if plan.decision == "LONG" else Decimal("-1")
    if isinstance(plan, SignalPlan) and plan.absolute_target_price is not None:
        abs_tp = spec.round_price(plan.absolute_target_price)
        fav = direction * (abs_tp - entry_price)
        if fav >= Decimal("0.8") * risk_dist:
            return abs_tp
    if plan.target_r is None:
        return None
    eff_r = max(Decimal("0.8"), plan.target_r)
    tp = entry_price + direction * eff_r * risk_dist
    if tp <= 0:
        return None
    return spec.round_price(tp)


def size_and_check(
    *,
    plan: FrozenPlan,
    spec: InstrumentSpec,
    settings: TraderSettings,
    equity_usdt: Decimal,
    avail_usdt: Decimal,
    mark_price: Decimal,
    open_position_count: int,
    symbol_has_position: bool,
    daily_loss_pct: Decimal = ZERO,
    consec_losses: int = 0,
    atr_pct: float | None = None,
    regime: str = "TRANSITION",
    confidence: float = 0.60,
    tier: str = "TIER1_MAINSTREAM",
    generation: Any = None,
) -> RiskResult:
    """Size a strategy plan according to user settings and run only user-enabled checks."""
    if plan.decision not in {"LONG", "SHORT"}:
        return RiskResult(False, "NO_TRADE_SIGNAL")

    if open_position_count >= settings.max_positions:
        return RiskResult(False, f"MAX_POSITIONS_REACHED ({open_position_count}/{settings.max_positions})")

    if settings.one_position_per_symbol and symbol_has_position:
        return RiskResult(False, "SYMBOL_ALREADY_OPEN")

    if settings.daily_loss_stop_enabled and daily_loss_pct >= Decimal(str(settings.daily_loss_limit_pct)):
        return RiskResult(
            False,
            f"DAILY_LOSS_STOP ({daily_loss_pct:.2f}% >= {settings.daily_loss_limit_pct}%)",
        )

    if settings.consec_loss_stop_enabled and consec_losses >= settings.consec_loss_limit:
        return RiskResult(
            False,
            f"CONSEC_LOSS_STOP ({consec_losses} >= {settings.consec_loss_limit})",
        )

    if equity_usdt <= 0 or avail_usdt <= 0:
        return RiskResult(False, "INSUFFICIENT_BALANCE")

    entry_raw = mark_price if settings.order_type == "market" else (plan.entry_limit or mark_price)
    entry_price = spec.round_price(entry_raw)
    direction = Decimal("1") if plan.decision == "LONG" else Decimal("-1")

    if not settings.use_smart_exit and settings.manual_sl_pct > 0:
        sl_raw = entry_price * (Decimal("1") - direction * Decimal(str(settings.manual_sl_pct)) / Decimal("100"))
        stop_price = spec.round_price(sl_raw) if sl_raw > 0 else None
    else:
        stop_price = spec.round_price(plan.stop_price) if plan.stop_price is not None else None

    # Validate stop-loss side relative to actual entry price
    if stop_price is not None and direction * (entry_price - stop_price) <= 0:
        # If market price drifted past the strategy's stop, skip this stale signal
        return RiskResult(
            False,
            f"PRICE_PAST_STOP (entry={entry_price}, stop={stop_price}, side={plan.decision})",
        )

    max_lev = int(settings.leverage)
    lev_mode = normalize_leverage_mode(getattr(settings, "leverage_mode", "dynamic"))
    effective_lev = max_lev
    leverage_adjusted_from: int | None = None
    leverage_reason = f"固定杠杆 {max_lev}x" if lev_mode == "fixed" else f"智能动态杠杆上限 {max_lev}x"

    # Multi-factor smart dynamic leverage when market context (ATR / regime) is supplied
    if lev_mode == "dynamic" and settings.auto_adjust_leverage and atr_pct is not None:
        ldec = compute_smart_leverage(
            max_leverage=max_lev,
            leverage_mode="dynamic",
            entry_price=float(entry_price),
            stop_price=float(stop_price) if stop_price is not None else None,
            atr_pct=float(atr_pct),
            regime=regime,
            confidence=confidence,
            tier=tier,
            margin_mode=settings.margin_mode,
            generation=generation,
        )
        effective_lev = ldec.leverage
        if effective_lev != max_lev:
            leverage_adjusted_from = max_lev
        leverage_reason = ldec.reason_cn

    lev = Decimal(str(effective_lev))

    # Optional sanity check: isolated stop must trigger before approximate liquidation
    if settings.check_sl_before_liq and settings.attach_sl and stop_price is not None:
        # Conservative approx isolated liq distance ~ 0.9 / leverage
        max_stop_frac = Decimal("0.9") / lev
        stop_frac = abs(entry_price - stop_price) / entry_price
        if stop_frac >= max_stop_frac:
            if lev_mode == "dynamic" and settings.auto_adjust_leverage and stop_frac < Decimal("0.85"):
                safe_lev = max(1, min(effective_lev, int(Decimal("0.85") / stop_frac)))
                if safe_lev < effective_lev:
                    leverage_adjusted_from = max_lev
                    effective_lev = safe_lev
                    lev = Decimal(str(effective_lev))
                    leverage_reason = f"智能动态 {effective_lev}x (上限{max_lev}x · 止损{stop_frac * 100:.2f}%强平安全适配)"
            if stop_frac >= Decimal("0.9") / lev:
                mode_tag = "固定杠杆" if lev_mode == "fixed" else "动态杠杆"
                return RiskResult(
                    False,
                    f"STOP_BEYOND_APPROX_LIQ ({mode_tag} {effective_lev}x, stop={stop_frac * 100:.2f}%)",
                )

    notional_per_contract = entry_price * spec.unit_size
    if notional_per_contract <= 0:
        return RiskResult(False, "INVALID_CONTRACT_NOTIONAL")

    # Leave a small 5% buffer on available margin for fees & slippage
    usable_margin = avail_usdt * Decimal("0.95")
    max_qty_by_margin = (usable_margin * lev) / notional_per_contract

    if settings.sizing_mode == "risk_pct":
        if stop_price is None:
            return RiskResult(False, "RISK_PCT_REQUIRES_STOP_PRICE")
        risk_budget = equity_usdt * Decimal(str(settings.risk_pct)) / Decimal("100")
        fee_buffer = entry_price * Decimal("0.001")  # ~0.05% x 2 taker fee estimate
        loss_per_contract = (abs(entry_price - stop_price) + fee_buffer) * spec.unit_size
        if loss_per_contract <= 0:
            return RiskResult(False, "INVALID_STOP_DISTANCE")
        raw_qty = min(risk_budget / loss_per_contract, max_qty_by_margin)
    else:
        target_margin = min(Decimal(str(settings.fixed_margin_usdt)), usable_margin)
        raw_qty = (target_margin * lev) / notional_per_contract

    if settings.max_order_notional_usdt > 0:
        cap_qty = Decimal(str(settings.max_order_notional_usdt)) / notional_per_contract
        raw_qty = min(raw_qty, cap_qty)

    qty = spec.round_qty(raw_qty)
    if qty < spec.min_sz:
        return RiskResult(
            False,
            f"BELOW_MIN_SIZE (qty={qty} < min={spec.min_sz}, notional/ct={notional_per_contract:.2f})",
        )

    notional = qty * notional_per_contract
    margin = notional / lev
    est_risk = qty * abs(entry_price - stop_price) * spec.unit_size if stop_price is not None else margin

    if not settings.attach_tp:
        tp_price = None
    elif not settings.use_smart_exit and settings.manual_tp_pct > 0:
        tp_raw = entry_price * (Decimal("1") + direction * Decimal(str(settings.manual_tp_pct)) / Decimal("100"))
        tp_price = spec.round_price(tp_raw) if tp_raw > 0 else None
    elif stop_price is not None:
        tp_price = compute_take_profit(plan, entry_price, stop_price, spec)
    else:
        tp_price = None
    final_sl = stop_price if settings.attach_sl else None

    reason_msg = (
        f"OK ({leverage_reason})"
        if leverage_adjusted_from is not None
        else "OK"
    )
    return RiskResult(
        True,
        reason_msg,
        SizedOrder(
            inst_id=spec.inst_id,
            side=plan.decision,
            qty=qty,
            entry_price=entry_price,
            stop_price=final_sl,
            take_profit_price=tp_price,
            notional_usdt=notional,
            margin_usdt=margin,
            estimated_risk_usdt=est_risk,
            leverage=effective_lev,
            leverage_adjusted_from=leverage_adjusted_from,
            leverage_mode=lev_mode,
            max_leverage=max_lev,
            leverage_reason=leverage_reason,
        ),
    )
