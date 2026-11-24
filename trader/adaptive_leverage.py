"""Smart dynamic vs fixed leverage selector & post-trade leverage efficiency evaluator.

Supports two user-selectable modes:
- ``fixed``: strictly applies the user-specified leverage (1..100x) with no automatic scaling.
- ``dynamic``: treats the user-specified leverage as the upper ceiling (1..max_leverage)
  and dynamically chooses an appropriate leverage based on:
    1. Stop-loss / approximate isolated liquidation safety cap;
    2. Live 5m ATR% volatility scaling;
    3. Market regime (TREND / SQUEEZE / RANGE / TRANSITION / CROWDED_FUNDING);
    4. Signal/consensus confidence & coin liquidity tier (Tier-1 / Tier-2 / Tier-3);
    5. Generation-level evolutionary tuning (dynamic_lev_scale & dynamic_lev_liq_buffer).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

VALID_LEVERAGE_MODES = ("dynamic", "fixed")

SMART_LEVERAGE_VERDICT_LABELS: dict[str, str] = {
    "LEV_AVOIDED_LIQ": "动态降杠杆避开强平",
    "LEV_EFFICIENT_WIN": "动态杠杆高效获利",
    "LEV_TOO_CONSERVATIVE": "动态杠杆偏保守",
    "LEV_OVER_LEVERAGED": "高杠杆强平/濒临爆仓",
    "LEV_FIXED_SAFE": "固定杠杆正常对照",
    "LEV_FIXED_LIQ_RISK": "固定杠杆触发/濒临强平",
    "LEV_CONTROLLED_LOSS": "动态杠杆可控止损",
    "NO_TRADE": "未触发入场",
}

_REGIME_LEV_FACTORS: dict[str, float] = {
    "TREND": 1.08,
    "SQUEEZE": 0.82,
    "RANGE": 0.80,
    "TRANSITION": 0.68,
    "CROWDED_FUNDING": 0.50,
}

_TIER_LEV_FACTORS: dict[str, float] = {
    "TIER1_MAINSTREAM": 1.00,
    "TIER2_ACTIVE_PERP": 0.78,
    "TIER3_NON_PERP": 0.60,
}


@dataclass(frozen=True)
class LeverageDecision:
    leverage: int
    max_leverage: int
    mode: str  # "dynamic" | "fixed"
    liq_safe_cap: int
    vol_factor: float
    regime_factor: float
    conf_factor: float
    tier_factor: float
    gen_scale: float
    stop_pct: float
    atr_pct: float
    regime: str
    reason_cn: str


def normalize_leverage_mode(mode: str | None) -> str:
    m = str(mode or "dynamic").strip().lower()
    return m if m in VALID_LEVERAGE_MODES else "dynamic"


def format_leverage_mode_cn(mode: str | None) -> str:
    return "固定杠杆" if normalize_leverage_mode(mode) == "fixed" else "智能动态杠杆"


def compute_smart_leverage(
    *,
    max_leverage: int,
    leverage_mode: str = "dynamic",
    entry_price: float = 0.0,
    stop_price: float | None = None,
    atr_pct: float = 0.45,
    regime: str = "TRANSITION",
    confidence: float = 0.60,
    tier: str = "TIER1_MAINSTREAM",
    margin_mode: str = "isolated",
    generation: Any = None,
) -> LeverageDecision:
    """Compute effective leverage for fixed or smart dynamic mode."""
    max_lev = max(1, min(100, int(max_leverage)))
    mode = normalize_leverage_mode(leverage_mode)
    regime_u = str(regime or "TRANSITION").upper().split()[0]
    atr_val = max(0.05, float(atr_pct or 0.45))
    conf_val = max(0.0, min(1.0, float(confidence if confidence is not None else 0.60)))

    gen_scale = float(getattr(generation, "dynamic_lev_scale", 1.0) or 1.0)
    gen_scale = max(0.55, min(1.35, gen_scale))
    liq_buf = float(getattr(generation, "dynamic_lev_liq_buffer", 0.78) or 0.78)
    liq_buf = max(0.55, min(0.88, liq_buf))

    stop_frac = 0.0
    if entry_price > 0 and stop_price is not None and stop_price > 0:
        stop_frac = abs(entry_price - stop_price) / entry_price
    stop_pct = stop_frac * 100.0

    # Approximate isolated liquidation safe ceiling including regime-aware wick shock guards
    if stop_frac > 1e-6:
        # Cross margin has extra account buffer, but we still respect safe leverage cap
        eff_buf = min(0.84, liq_buf + 0.05) if str(margin_mode).lower() == "cross" else liq_buf
        high_wick_regime = regime_u in {"CROWDED_FUNDING", "SQUEEZE"}
        sl_shock_mult = 2.55 if high_wick_regime else 1.70
        atr_shock_mult = 2.95 if high_wick_regime else 2.20
        worst_case_stop = max(stop_frac * sl_shock_mult, (atr_val / 100.0) * atr_shock_mult)
        liq_safe_cap = max(1, min(100, int(eff_buf / worst_case_stop)))
    else:
        # Without an explicit stop price, infer a conservative stop envelope from ~2.5x ATR
        est_stop_frac = max(0.005, (atr_val / 100.0) * 2.5)
        liq_safe_cap = max(1, min(100, int(liq_buf / est_stop_frac)))

    if mode == "fixed":
        reason = f"固定杠杆 {max_lev}x（严格按设定倍数执行）"
        return LeverageDecision(
            leverage=max_lev,
            max_leverage=max_lev,
            mode="fixed",
            liq_safe_cap=liq_safe_cap,
            vol_factor=1.0,
            regime_factor=1.0,
            conf_factor=1.0,
            tier_factor=1.0,
            gen_scale=1.0,
            stop_pct=round(stop_pct, 3),
            atr_pct=round(atr_val, 3),
            regime=regime_u,
            reason_cn=reason,
        )

    # Dynamic multi-factor scaling within [1, min(max_lev, liq_safe_cap)]
    vol_factor = max(0.32, min(1.04, 0.39 / max(atr_val, 0.22)))
    regime_factor = _REGIME_LEV_FACTORS.get(regime_u, 0.75)
    conf_factor = 0.74 + 0.34 * conf_val
    tier_factor = _TIER_LEV_FACTORS.get(str(tier or "TIER1_MAINSTREAM").upper(), 0.78)
    # Damp leverage further on abnormally wide stops (>2.0%) typical of illiquid altcoin spikes
    stop_damp = min(1.0, 2.0 / stop_pct) if stop_pct > 2.0 else 1.0

    combined = vol_factor * regime_factor * conf_factor * tier_factor * stop_damp * gen_scale
    raw_target = int(round(max_lev * combined))
    hard_cap = min(max_lev, liq_safe_cap)
    chosen = max(1, min(hard_cap, raw_target))

    cap_note = f"强平安全≤{liq_safe_cap}x" if stop_frac > 1e-6 else f"波幅安全≤{liq_safe_cap}x"
    reason = (
        f"智能动态 {chosen}x (上限{max_lev}x · {cap_note} · "
        f"ATR {atr_val:.2f}% · {regime_u} · 置信{conf_val:.0%})"
    )
    return LeverageDecision(
        leverage=chosen,
        max_leverage=max_lev,
        mode="dynamic",
        liq_safe_cap=liq_safe_cap,
        vol_factor=round(vol_factor, 3),
        regime_factor=round(regime_factor, 3),
        conf_factor=round(conf_factor, 3),
        tier_factor=round(tier_factor, 3),
        gen_scale=round(gen_scale, 3),
        stop_pct=round(stop_pct, 3),
        atr_pct=round(atr_val, 3),
        regime=regime_u,
        reason_cn=reason,
    )


def evaluate_leverage_verdict(
    *,
    leverage_mode: str,
    max_leverage: int,
    used_leverage: int,
    net_r: float,
    trade_mae_r: float,
    stop_pct: float,
    liq_triggered: bool = False,
) -> str:
    """Classify post-trade leverage efficiency / safety for EvolutionHub analytics."""
    mode = normalize_leverage_mode(leverage_mode)
    used_lev = max(1, int(used_leverage or 1))
    max_lev = max(used_lev, int(max_leverage or used_lev))
    mae_frac = abs(min(0.0, float(trade_mae_r or 0.0))) * max(0.0, float(stop_pct or 0.0)) / 100.0
    liq_dist_used = 0.90 / used_lev
    liq_dist_max = 0.90 / max_lev

    if mode == "fixed":
        if liq_triggered or (mae_frac >= liq_dist_used * 0.78 and liq_dist_used > 0):
            return "LEV_FIXED_LIQ_RISK"
        return "LEV_FIXED_SAFE"

    # Dynamic mode verdicts
    if liq_triggered or (mae_frac >= liq_dist_used * 0.80 and liq_dist_used > 0):
        return "LEV_OVER_LEVERAGED"

    # Check if dynamic down-scaling genuinely saved the position from liquidation at max_lev
    if used_lev < max_lev and mae_frac >= liq_dist_max * 0.88:
        return "LEV_AVOIDED_LIQ"

    # Check if dynamic leverage was overly conservative on a clean low-drawdown winner
    safe_cap_est = max(1, min(max_lev, int(0.80 / max(stop_pct / 100.0, 0.005)))) if stop_pct > 0 else max_lev
    if net_r >= 1.0 and abs(min(0.0, float(trade_mae_r or 0.0))) <= 0.35 and used_lev < safe_cap_est * 0.52 and max_lev >= 6:
        return "LEV_TOO_CONSERVATIVE"

    if net_r > 0:
        return "LEV_EFFICIENT_WIN"
    return "LEV_CONTROLLED_LOSS"
