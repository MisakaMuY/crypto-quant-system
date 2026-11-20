"""Mean-reversion strategies implementing catalog STR-012, STR-013, STR-015, STR-016."""

from __future__ import annotations

import numpy as np

from strategies_v2.base import (
    MarketContext,
    StrategyMeta,
    StrategySignal,
    adx_di,
    atr,
    ema,
    no_trade,
    rolling_vwap,
    rsi,
)


class RsiReversalStrategy:
    """STR-012: RSI oversold/overbought hook reversal in non-extreme trend."""

    meta = StrategyMeta(
        strategy_id="STR012_RSI_REVERSAL",
        catalog_ref="STR-012",
        name="RSI极值拐头回归",
        family="均值回归",
        preferred_regimes=("RANGE", "TRANSITION"),
        min_bars=55,
        description="RSI(14)进入<28/>72极值后拐头确认，震荡市高胜率反抽",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        r = rsi(ctx.close, 14)
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        adx = adx_di(ctx.high, ctx.low, ctx.close, 14)[0][-1]
        if any(np.isnan(x) for x in (r[-1], r[-2], a, adx)) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        if adx > 32.0:
            return no_trade(self.meta.strategy_id, f"STRONG_TREND_SKIP (ADX={adx:.1f})")
        price = float(ctx.close[-1])
        if r[-2] < 28.0 and r[-1] > r[-2] + 2.0 and ctx.close[-1] > ctx.open[-1]:
            sl = min(float(ctx.low[-2]) - 0.4 * a, price - 1.3 * a)
            tp = price + 1.8 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.72,
                price,
                sl,
                tp,
                18,
                f"RSI超卖回升 ({r[-2]:.1f}->{r[-1]:.1f})",
            )
        if r[-2] > 72.0 and r[-1] < r[-2] - 2.0 and ctx.close[-1] < ctx.open[-1]:
            sl = max(float(ctx.high[-2]) + 0.4 * a, price + 1.3 * a)
            tp = price - 1.8 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.72,
                price,
                sl,
                tp,
                18,
                f"RSI超买回落 ({r[-2]:.1f}->{r[-1]:.1f})",
            )
        return no_trade(self.meta.strategy_id, "RSI_NEUTRAL")


class VwapReversionStrategy:
    """STR-013: Intraday rolling VWAP extreme deviation mean reversion."""

    meta = StrategyMeta(
        strategy_id="STR013_VWAP_REVERSION",
        catalog_ref="STR-013",
        name="日内VWAP偏离回归",
        family="均值回归",
        preferred_regimes=("RANGE",),
        min_bars=65,
        description="价格偏离48根滚动VWAP超过2.2倍ATR并出现反转K线，目标回归VWAP",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        vw = rolling_vwap(ctx.high, ctx.low, ctx.close, ctx.volume, 48)
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        adx = adx_di(ctx.high, ctx.low, ctx.close, 14)[0][-1]
        if any(np.isnan(x) for x in (vw[-1], a, adx)) or a <= 0 or adx > 28.0:
            return no_trade(self.meta.strategy_id, "FILTERED_OR_NA")
        price = float(ctx.close[-1])
        dist = (price - float(vw[-1])) / a
        if dist <= -2.2 and ctx.close[-1] > ctx.open[-1]:
            sl = price - 1.3 * a
            tp = float(vw[-1])
            if tp <= price + a:
                tp = price + 1.8 * a
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.75,
                price,
                sl,
                tp,
                18,
                f"低于VWAP {abs(dist):.2f} ATR 反弹回归",
            )
        if dist >= 2.2 and ctx.close[-1] < ctx.open[-1]:
            sl = price + 1.3 * a
            tp = float(vw[-1])
            if tp >= price - a:
                tp = price - 1.8 * a
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.75,
                price,
                sl,
                tp,
                18,
                f"高于VWAP {dist:.2f} ATR 回落回归",
            )
        return no_trade(self.meta.strategy_id, "NEAR_VWAP")


class ZScoreReversionStrategy:
    """STR-015: Detrended single-asset Z-Score statistical reversion."""

    meta = StrategyMeta(
        strategy_id="STR015_ZSCORE_REVERSION",
        catalog_ref="STR-015",
        name="统计Z-Score偏离回归",
        family="均值回归",
        preferred_regimes=("RANGE",),
        min_bars=65,
        description="价格相对EMA30残差Z分数超过±2.2且动量减速，博弈均值回复",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        e30 = ema(ctx.close, 30)
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if np.isnan(e30[-1]) or np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        diff = ctx.close[-30:] - e30[-30:]
        if np.any(np.isnan(diff)):
            return no_trade(self.meta.strategy_id, "DIFF_NA")
        std = float(np.std(diff))
        if std <= 0:
            return no_trade(self.meta.strategy_id, "ZERO_STD")
        z_now = float(diff[-1] / std)
        z_prev = float(diff[-2] / std)
        price = float(ctx.close[-1])
        if z_prev <= -2.1 and z_now > z_prev:
            sl = price - 1.3 * a
            tp = max(float(e30[-1]), price + 1.6 * a)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.74,
                price,
                sl,
                tp,
                16,
                f"Z-Score低位拐头 ({z_prev:.2f}->{z_now:.2f})",
            )
        if z_prev >= 2.1 and z_now < z_prev:
            sl = price + 1.3 * a
            tp = min(float(e30[-1]), price - 1.6 * a)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.74,
                price,
                sl,
                tp,
                16,
                f"Z-Score高位拐头 ({z_prev:.2f}->{z_now:.2f})",
            )
        return no_trade(self.meta.strategy_id, f"Z_NORMAL ({z_now:.2f})")


class RangeEdgeReversalStrategy:
    """STR-016: Bounded consolidation box edge rejection."""

    meta = StrategyMeta(
        strategy_id="STR016_RANGE_EDGE",
        catalog_ref="STR-016",
        name="震荡箱体边缘反转",
        family="均值回归",
        preferred_regimes=("RANGE",),
        min_bars=65,
        description="低ADX箱体中价格触及36根区间上下沿并收回，目标箱体中轴/对侧",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        adx = adx_di(ctx.high, ctx.low, ctx.close, 14)[0][-1]
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if np.isnan(adx) or np.isnan(a) or a <= 0 or adx >= 22.0:
            return no_trade(self.meta.strategy_id, "NOT_RANGE")
        box_hi = float(np.max(ctx.high[-37:-1]))
        box_lo = float(np.min(ctx.low[-37:-1]))
        width = box_hi - box_lo
        if width < 2.5 * a:
            return no_trade(self.meta.strategy_id, "BOX_TOO_NARROW")
        mid = (box_hi + box_lo) / 2.0
        price = float(ctx.close[-1])
        # Lower edge touch + bounce
        if ctx.low[-1] <= box_lo + 0.25 * a and price > box_lo + 0.35 * a and ctx.close[-1] > ctx.open[-1]:
            sl = box_lo - 0.6 * a
            tp = mid + 0.25 * width
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.73,
                price,
                sl,
                tp,
                20,
                f"箱体下沿({box_lo:.4f})支撑反抽",
            )
        if ctx.high[-1] >= box_hi - 0.25 * a and price < box_hi - 0.35 * a and ctx.close[-1] < ctx.open[-1]:
            sl = box_hi + 0.6 * a
            tp = mid - 0.25 * width
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.73,
                price,
                sl,
                tp,
                20,
                f"箱体上沿({box_hi:.4f})阻力回落",
            )
        return no_trade(self.meta.strategy_id, "MID_BOX")
