"""Mean-reversion strategies implementing catalog STR-012, STR-013, STR-015, STR-016."""

from __future__ import annotations

import numpy as np

from strategies_v2.base import (
    MarketContext,
    StrategyMeta,
    StrategySignal,
    no_trade,
)


def _recent_squeeze(ctx: MarketContext, bars: int = 3) -> bool:
    """Return True if Bollinger Bands were compressed inside Keltner Channels in recent bars."""
    if ctx.n < 25:
        return False
    _, bb_lo, bb_hi = ctx.bollinger(20, 2.0)
    _, kc_lo, kc_hi = ctx.keltner(20, 1.5)
    for i in range(-bars, 0):
        bl, bh, kl, kh = bb_lo[i], bb_hi[i], kc_lo[i], kc_hi[i]
        if not (np.isnan(bl) or np.isnan(bh) or np.isnan(kl) or np.isnan(kh)):
            if bl > kl and bh < kh:
                return True
    return False


class RsiReversalStrategy:
    """STR-012: RSI oversold/overbought hook reversal in non-extreme trend."""

    meta = StrategyMeta(
        strategy_id="STR012_RSI_REVERSAL",
        catalog_ref="STR-012",
        name="RSI极值拐头回归",
        family="均值回归",
        preferred_regimes=("RANGE",),
        min_bars=55,
        description="低ADX震荡下RSI(14)极值触及布林外轨并强K拐头确认，杜绝趋势市接飞刀",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        r = ctx.rsi(14)
        a = ctx.atr(14)[-1]
        adx_arr = ctx.adx_di(14)[0]
        _, bb_lo, bb_hi = ctx.bollinger(20, 2.0)
        if (
            any(np.isnan(x) for x in (r[-1], r[-2], a, adx_arr[-1], adx_arr[-4], bb_lo[-2], bb_hi[-2]))
            or a <= 0
        ):
            return no_trade(self.meta.strategy_id, "IND_NA")
        # Strictly avoid trending, accelerating-ADX, or squeeze-firing markets
        if adx_arr[-1] >= 24.0 or (adx_arr[-1] - adx_arr[-4]) > 3.0 or _recent_squeeze(ctx):
            return no_trade(self.meta.strategy_id, f"TREND_OR_SQUEEZE_SKIP (ADX={adx_arr[-1]:.1f})")
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        hi = float(ctx.high[-1])
        lo = float(ctx.low[-1])
        rng = max(hi - lo, 1e-12)
        touched_lo = float(ctx.low[-2]) <= float(bb_lo[-2]) or lo <= float(bb_lo[-1])
        touched_hi = float(ctx.high[-2]) >= float(bb_hi[-2]) or hi >= float(bb_hi[-1])
        if (
            r[-2] < 26.0
            and r[-1] > r[-2] + 2.5
            and touched_lo
            and price > o
            and (price - o) >= 0.35 * a
            and (price - lo) / rng >= 0.55
        ):
            sl = min(float(np.min(ctx.low[-3:])) - 0.45 * a, price - 1.5 * a)
            tp = price + 1.8 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.73,
                price,
                sl,
                tp,
                18,
                f"布林下轨+RSI超卖强拐头 ({r[-2]:.1f}->{r[-1]:.1f})",
            )
        if (
            r[-2] > 74.0
            and r[-1] < r[-2] - 2.5
            and touched_hi
            and price < o
            and (o - price) >= 0.35 * a
            and (hi - price) / rng >= 0.55
        ):
            sl = max(float(np.max(ctx.high[-3:])) + 0.45 * a, price + 1.5 * a)
            tp = price - 1.8 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.73,
                price,
                sl,
                tp,
                18,
                f"布林上轨+RSI超买强拐头 ({r[-2]:.1f}->{r[-1]:.1f})",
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
        vw = ctx.rolling_vwap(48)
        a = ctx.atr(14)[-1]
        adx = ctx.adx_di(14)[0][-1]
        if any(np.isnan(x) for x in (vw[-1], a, adx)) or a <= 0 or adx > 22.0 or _recent_squeeze(ctx):
            return no_trade(self.meta.strategy_id, "FILTERED_OR_NA")
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        dist = (price - float(vw[-1])) / a
        if dist <= -2.2 and price > o and (price - o) >= 0.30 * a:
            sl = price - 1.55 * a
            tp = float(vw[-1])
            if tp <= price + 1.4 * a:
                tp = price + 2.1 * a
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.75,
                price,
                sl,
                tp,
                18,
                f"低于VWAP {abs(dist):.2f} ATR 强实体反弹回归",
            )
        if dist >= 2.2 and price < o and (o - price) >= 0.30 * a:
            sl = price + 1.55 * a
            tp = float(vw[-1])
            if tp >= price - 1.4 * a:
                tp = price - 2.1 * a
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.75,
                price,
                sl,
                tp,
                18,
                f"高于VWAP {dist:.2f} ATR 强实体回落回归",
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
        e30 = ctx.ema(30)
        a = ctx.atr(14)[-1]
        adx = ctx.adx_di(14)[0][-1]
        if any(np.isnan(x) for x in (e30[-1], a, adx)) or a <= 0 or adx >= 23.0 or _recent_squeeze(ctx):
            return no_trade(self.meta.strategy_id, "FILTERED_OR_NA")
        diff = ctx.close[-30:] - e30[-30:]
        if np.any(np.isnan(diff)):
            return no_trade(self.meta.strategy_id, "DIFF_NA")
        std = float(np.std(diff))
        # Avoid compressed tiny-std noise generating bogus +-2.1 Z-scores
        if std < 0.45 * a:
            return no_trade(self.meta.strategy_id, "COMPRESSED_STD")
        z_now = float(diff[-1] / std)
        z_prev = float(diff[-2] / std)
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        rng = max(float(ctx.high[-1] - ctx.low[-1]), 1e-12)
        if z_prev <= -2.1 and z_now > z_prev and price > o and (price - o) >= 0.28 * a and (price - float(ctx.low[-1])) / rng >= 0.55:
            sl = price - 1.60 * a
            tp = max(float(e30[-1]), price + 1.85 * a)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.74,
                price,
                sl,
                tp,
                16,
                f"低ADX非压缩Z-Score低位强拐头 ({z_prev:.2f}->{z_now:.2f})",
            )
        if z_prev >= 2.1 and z_now < z_prev and price < o and (o - price) >= 0.28 * a and (float(ctx.high[-1]) - price) / rng >= 0.55:
            sl = price + 1.60 * a
            tp = min(float(e30[-1]), price - 1.85 * a)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.74,
                price,
                sl,
                tp,
                16,
                f"低ADX非压缩Z-Score高位强拐头 ({z_prev:.2f}->{z_now:.2f})",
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
        adx = ctx.adx_di(14)[0][-1]
        a = ctx.atr(14)[-1]
        e50 = ctx.ema(50)
        if (
            any(np.isnan(x) for x in (adx, a, e50[-1], e50[-21]))
            or a <= 0
            or adx >= 19.0
            or _recent_squeeze(ctx)
        ):
            return no_trade(self.meta.strategy_id, "NOT_RANGE")
        # Ensure genuine horizontal box (flat EMA50, not slow trending stair-step)
        if abs(float(e50[-1] - e50[-21])) > 1.2 * a:
            return no_trade(self.meta.strategy_id, "SLOPED_BOX_SKIP")
        box_hi = float(np.max(ctx.high[-37:-1]))
        box_lo = float(np.min(ctx.low[-37:-1]))
        early_hi = float(np.max(ctx.high[-37:-15]))
        early_lo = float(np.min(ctx.low[-37:-15]))
        width = box_hi - box_lo
        if width < 2.8 * a:
            return no_trade(self.meta.strategy_id, "BOX_TOO_NARROW")
        mid = (box_hi + box_lo) / 2.0
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        hi = float(ctx.high[-1])
        lo = float(ctx.low[-1])
        rng = max(hi - lo, 1e-12)
        body = abs(price - o)
        vol_avg = float(np.mean(ctx.volume[-21:-1])) if ctx.n >= 22 else 0.0
        vol_ratio = float(ctx.volume[-1] / vol_avg) if vol_avg > 0 else 1.0
        lower_wick = min(o, price) - lo
        upper_wick = hi - max(o, price)
        # Lower edge touch + bounce (require established prior support & strong close)
        if (
            early_lo <= box_lo + 0.8 * a
            and lo <= box_lo + 0.25 * a
            and price >= box_lo + 0.45 * a
            and price > o
            and (price - lo) / rng >= 0.60
            and (vol_ratio < 2.0 or lower_wick >= body)
        ):
            sl = min(min(box_lo, lo) - 0.6 * a, price - 1.35 * a)
            tp = max(mid + 0.20 * width, price + 1.5 * (price - sl))
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.73,
                price,
                sl,
                tp,
                20,
                f"水平箱体下沿({box_lo:.4f})有效支撑反抽",
            )
        if (
            early_hi >= box_hi - 0.8 * a
            and hi >= box_hi - 0.25 * a
            and price <= box_hi - 0.45 * a
            and price < o
            and (hi - price) / rng >= 0.60
            and (vol_ratio < 2.0 or upper_wick >= body)
        ):
            sl = max(max(box_hi, hi) + 0.6 * a, price + 1.35 * a)
            tp = min(mid - 0.20 * width, price - 1.5 * (sl - price))
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.73,
                price,
                sl,
                tp,
                20,
                f"水平箱体上沿({box_hi:.4f})有效阻力回落",
            )
        return no_trade(self.meta.strategy_id, "MID_BOX")
