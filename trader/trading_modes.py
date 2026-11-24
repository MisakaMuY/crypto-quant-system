"""Unified trading rhythm & holding-cycle mode definitions across live, selector, and backtest."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

AUTO_MIXED_MODE_ID = "AUTO_MIXED"
DEFAULT_TRADING_MODE_ID = "STANDARD_INTRADAY"


@dataclass(frozen=True)
class TradingModeSpec:
    """Empirical trading rhythm preset governing rescan cadence, hold/stagnation caps, exit sensitivity, and backtest bounds."""

    mode_id: str
    label: str
    short_label: str
    lookback_bars: int
    rescan_min: int
    hold_bars_scale: float
    hold_bars_min: int
    hold_bars_max: int
    stagnation_bars_cap: int
    tp_scale_mult: float
    breakeven_trigger_mult: float
    trailing_trigger_mult: float
    trail_atr_scale_mult: float
    min_fee_multiple_floor: float
    quality_floor_delta: float
    forecast_horizon_bars: int
    min_valid_forward_bars: int
    default_forward_hours: float
    auto_forward_hours: tuple[float, ...]
    auto_coin_range: tuple[int, int]
    auto_seg_range: tuple[int, int]
    auto_risk_choices: tuple[float, ...]
    auto_lev_choices: tuple[int, ...]
    auto_pool_choices: tuple[tuple[str, float], ...]
    auto_weight: float
    summary_cn: str


TRADING_MODES: dict[str, TradingModeSpec] = {
    "SHORT_SCALP": TradingModeSpec(
        mode_id="SHORT_SCALP",
        label="短线快周转 (20~60m · 多仓快落袋)",
        short_label="短线快周转",
        lookback_bars=96,
        rescan_min=10,
        hold_bars_scale=0.65,
        hold_bars_min=6,
        hold_bars_max=14,
        stagnation_bars_cap=6,
        tp_scale_mult=0.86,
        breakeven_trigger_mult=0.85,
        trailing_trigger_mult=0.88,
        trail_atr_scale_mult=0.90,
        min_fee_multiple_floor=4.2,
        quality_floor_delta=0.0,
        forecast_horizon_bars=12,
        min_valid_forward_bars=24,
        default_forward_hours=2.5,
        auto_forward_hours=(2.0, 2.5, 3.0, 3.5),
        auto_coin_range=(14, 24),
        auto_seg_range=(3, 5),
        auto_risk_choices=(1.5, 2.0, 2.5, 3.0, 4.0),
        auto_lev_choices=(20, 30, 50, 75, 100),
        auto_pool_choices=(("MAINSTREAM_PRIORITY", 0.65), ("MAINSTREAM_ONLY", 0.25), ("ACTIVE_PERPS", 0.10)),
        auto_weight=0.40,
        summary_cn=(
            "聚焦实盘高胜率 20~60 分钟黄金波段：8h(96根)回看、10m重扫、30m停滞快撤、提早保本锁盈与平仓后立即重评快切。"
        ),
    ),
    "STANDARD_INTRADAY": TradingModeSpec(
        mode_id="STANDARD_INTRADAY",
        label="标准日内短波 (1~4h · 攻守平衡)",
        short_label="标准日内",
        lookback_bars=144,
        rescan_min=15,
        hold_bars_scale=1.0,
        hold_bars_min=3,
        hold_bars_max=36,
        stagnation_bars_cap=9,
        tp_scale_mult=1.0,
        breakeven_trigger_mult=1.0,
        trailing_trigger_mult=1.0,
        trail_atr_scale_mult=1.0,
        min_fee_multiple_floor=4.0,
        quality_floor_delta=0.0,
        forecast_horizon_bars=18,
        min_valid_forward_bars=24,
        default_forward_hours=4.0,
        auto_forward_hours=(3.5, 4.0, 4.5, 5.0, 6.0),
        auto_coin_range=(12, 22),
        auto_seg_range=(2, 4),
        auto_risk_choices=(1.5, 2.0, 2.5, 3.0, 4.0, 5.0),
        auto_lev_choices=(20, 30, 50, 75, 100),
        auto_pool_choices=(("MAINSTREAM_PRIORITY", 0.70), ("MAINSTREAM_ONLY", 0.20), ("ACTIVE_PERPS", 0.10)),
        auto_weight=0.35,
        summary_cn=(
            "系统基准日内短波节奏：12h(144根)实证、15m重扫、45m停滞清仓，兼顾短线周转效率与趋势延伸空间。"
        ),
    ),
    "SWING_TREND": TradingModeSpec(
        mode_id="SWING_TREND",
        label="趋势波段持仓 (4~12h · 吃足主升浪)",
        short_label="趋势波段",
        lookback_bars=240,
        rescan_min=30,
        hold_bars_scale=1.60,
        hold_bars_min=12,
        hold_bars_max=48,
        stagnation_bars_cap=15,
        tp_scale_mult=1.22,
        breakeven_trigger_mult=1.12,
        trailing_trigger_mult=1.15,
        trail_atr_scale_mult=1.15,
        min_fee_multiple_floor=4.5,
        quality_floor_delta=0.0,
        forecast_horizon_bars=24,
        min_valid_forward_bars=48,
        default_forward_hours=10.0,
        auto_forward_hours=(8.0, 10.0, 12.0, 16.0),
        auto_coin_range=(10, 18),
        auto_seg_range=(2, 3),
        auto_risk_choices=(1.0, 1.5, 2.0, 2.5, 3.0, 3.5),
        auto_lev_choices=(10, 20, 30, 50),
        auto_pool_choices=(("MAINSTREAM_PRIORITY", 0.75), ("MAINSTREAM_ONLY", 0.25)),
        auto_weight=0.15,
        summary_cn=(
            "面向大级别突破主升/主跌浪：20h(240根)滚动实证、30m重扫、75m宽容停滞与放宽 ATR 追踪回撤，完整验证需 ≥4.0h 窗口。"
        ),
    ),
    "DEFENSIVE_MAIN": TradingModeSpec(
        mode_id="DEFENSIVE_MAIN",
        label="主流稳健低回撤 (纯主流 · 严控回撤)",
        short_label="主流稳健",
        lookback_bars=192,
        rescan_min=20,
        hold_bars_scale=1.0,
        hold_bars_min=3,
        hold_bars_max=36,
        stagnation_bars_cap=9,
        tp_scale_mult=0.95,
        breakeven_trigger_mult=0.90,
        trailing_trigger_mult=0.95,
        trail_atr_scale_mult=0.95,
        min_fee_multiple_floor=4.8,
        quality_floor_delta=3.0,
        forecast_horizon_bars=18,
        min_valid_forward_bars=24,
        default_forward_hours=4.0,
        auto_forward_hours=(3.0, 4.0, 5.0, 6.0),
        auto_coin_range=(10, 18),
        auto_seg_range=(2, 4),
        auto_risk_choices=(1.0, 1.5, 2.0, 2.5),
        auto_lev_choices=(10, 15, 20, 30),
        auto_pool_choices=(("MAINSTREAM_ONLY", 1.0),),
        auto_weight=0.10,
        summary_cn=(
            "专注纯 Tier-1 核心主流币并抬高手续费门槛(4.8x)与择策准入分(+3分)，早保本、低杠杆、严控回撤。"
        ),
    ),
}

TRADING_MODE_IDS: tuple[str, ...] = tuple(TRADING_MODES.keys())

LIVE_MODE_OPTIONS: tuple[tuple[str, str], ...] = tuple((m.mode_id, m.label) for m in TRADING_MODES.values())

BACKTEST_MODE_OPTIONS: tuple[tuple[str, str], ...] = (
    (AUTO_MIXED_MODE_ID, "全模式智能随机轮换 (最充分验证 · 推荐)"),
    *LIVE_MODE_OPTIONS,
)


def normalize_trading_mode(mode_id: str | None, *, allow_auto: bool = False) -> str:
    raw = str(mode_id or "").strip().upper()
    if allow_auto and raw == AUTO_MIXED_MODE_ID:
        return AUTO_MIXED_MODE_ID
    if raw in TRADING_MODES:
        return raw
    return DEFAULT_TRADING_MODE_ID


def get_trading_mode(mode_id: str | None) -> TradingModeSpec:
    norm = normalize_trading_mode(mode_id, allow_auto=False)
    return TRADING_MODES[norm]


def apply_mode_to_generation(gen: Any, mode_id: str | None) -> Any:
    """Return a copy of QuantGenerationSpec scaled to the requested trading mode."""
    mode = get_trading_mode(mode_id)
    if (
        mode.mode_id == DEFAULT_TRADING_MODE_ID
        and mode.tp_scale_mult == 1.0
        and mode.breakeven_trigger_mult == 1.0
        and mode.trailing_trigger_mult == 1.0
        and mode.trail_atr_scale_mult == 1.0
        and mode.quality_floor_delta == 0.0
    ):
        return gen

    rescan_bars = max(2, mode.rescan_min // 5)
    if mode.mode_id == "SHORT_SCALP":
        eff_rescan = max(2, min(int(gen.rescan_interval_bars), rescan_bars))
    else:
        eff_rescan = max(int(gen.rescan_interval_bars), rescan_bars)

    return replace(
        gen,
        tp_scale_range=round(max(0.65, min(1.80, float(gen.tp_scale_range) * mode.tp_scale_mult)), 3),
        tp_scale_trend=round(max(0.75, min(1.90, float(gen.tp_scale_trend) * mode.tp_scale_mult)), 3),
        breakeven_trigger_r=round(max(0.45, min(1.40, float(gen.breakeven_trigger_r) * mode.breakeven_trigger_mult)), 3),
        trailing_trigger_r=round(max(0.70, min(1.85, float(gen.trailing_trigger_r) * mode.trailing_trigger_mult)), 3),
        trail_atr_scale=round(max(0.60, min(1.75, float(gen.trail_atr_scale) * mode.trail_atr_scale_mult)), 3),
        min_fee_multiple=round(max(float(gen.min_fee_multiple), mode.min_fee_multiple_floor), 2),
        quality_floor=round(max(45.0, min(85.0, float(gen.quality_floor) + mode.quality_floor_delta)), 1),
        rescan_interval_bars=eff_rescan,
    )


def apply_mode_to_hold_bars(raw_hold_bars: int, mode_id: str | None) -> tuple[int, int]:
    """Compute (hold_bars, stagnation_bars) adjusted for the selected trading rhythm mode."""
    base_hold = max(3, int(raw_hold_bars))
    mode = get_trading_mode(mode_id)
    if mode.mode_id == "SHORT_SCALP":
        hold_b = max(mode.hold_bars_min, min(mode.hold_bars_max, int(round(base_hold * mode.hold_bars_scale))))
        stag_b = min(max(5, hold_b // 2), mode.stagnation_bars_cap)
        return hold_b, stag_b
    if mode.mode_id == "SWING_TREND":
        hold_b = max(mode.hold_bars_min, min(mode.hold_bars_max, int(round(base_hold * mode.hold_bars_scale))))
        stag_b = min(max(9, hold_b // 2), mode.stagnation_bars_cap)
        return hold_b, stag_b
    hold_b = base_hold
    stag_b = min(max(6, hold_b // 2), mode.stagnation_bars_cap)
    return hold_b, stag_b
