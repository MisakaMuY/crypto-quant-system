"""Price-action strategies implementing catalog STR-021, STR-022, STR-024, STR-026, STR-030."""

from __future__ import annotations

import numpy as np

from strategies_v2.base import MarketContext, StrategyMeta, StrategySignal, atr, ema, no_trade


class PinBarSRStrategy:
    """STR-021: PinBar long-wick rejection at local support/resistance."""

    meta = StrategyMeta(
        strategy_id="STR021_PINBAR_SR",
        catalog_ref="STR-021",
        name="关键位PinBar影线拒绝",
        family="价格行为",
        preferred_regimes=("RANGE", "TRANSITION"),
        min_bars=55,
        description="在近24根极值支撑/阻力位出现长下影/长上影PinBar(影线>=实体2.2倍)",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        o, hi, lo, c = (
            float(ctx.open[-1]),
            float(ctx.high[-1]),
            float(ctx.low[-1]),
            float(ctx.close[-1]),
        )
        rng = hi - lo
        if rng < 0.7 * a:
            return no_trade(self.meta.strategy_id, "SMALL_BAR")
        body = max(abs(c - o), 1e-12)
        lower_wick = min(o, c) - lo
        upper_wick = hi - max(o, c)
        prior_lo = float(np.min(ctx.low[-25:-1]))
        prior_hi = float(np.max(ctx.high[-25:-1]))
        if lower_wick >= 2.2 * body and upper_wick <= 0.6 * body and lo <= prior_lo + 0.35 * a:
            sl = lo - 0.3 * a
            tp = c + 2.0 * (c - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.76,
                c,
                sl,
                tp,
                20,
                f"支撑位看涨PinBar (下影/实体={lower_wick / body:.1f}x)",
            )
        if upper_wick >= 2.2 * body and lower_wick <= 0.6 * body and hi >= prior_hi - 0.35 * a:
            sl = hi + 0.3 * a
            tp = c - 2.0 * (sl - c)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.76,
                c,
                sl,
                tp,
                20,
                f"阻力位看跌PinBar (上影/实体={upper_wick / body:.1f}x)",
            )
        return no_trade(self.meta.strategy_id, "NO_PINBAR")


class EngulfingStructStrategy:
    """STR-022: Bullish/Bearish Engulfing with volume expansion."""

    meta = StrategyMeta(
        strategy_id="STR022_ENGULFING_STRUCT",
        catalog_ref="STR-022",
        name="结构位吞没形态",
        family="价格行为",
        preferred_regimes=("TRANSITION", "TREND", "RANGE"),
        min_bars=55,
        description="放量阳吞阴/阴吞阳，结合EMA20方向结构确认局部动量切换",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        e20 = ema(ctx.close, 20)[-1]
        if np.isnan(a) or np.isnan(e20) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        o1, c1 = float(ctx.open[-2]), float(ctx.close[-2])
        o2, c2, h2, l2 = float(ctx.open[-1]), float(ctx.close[-1]), float(ctx.high[-1]), float(ctx.low[-1])
        vol_avg = float(np.mean(ctx.volume[-21:-1]))
        vol_ok = vol_avg <= 0 or ctx.volume[-1] >= 1.2 * vol_avg
        # Bullish engulfing
        if c1 < o1 and c2 > o2 and o2 <= c1 and c2 >= o1 and (c2 - o2) >= 0.7 * a and vol_ok:
            sl = min(l2, float(ctx.low[-2])) - 0.3 * a
            tp = c2 + 2.0 * (c2 - sl)
            return StrategySignal(self.meta.strategy_id, "LONG", 0.74, c2, sl, tp, 20, "放量看涨吞没确认")
        if c1 > o1 and c2 < o2 and o2 >= c1 and c2 <= o1 and (o2 - c2) >= 0.7 * a and vol_ok:
            sl = max(h2, float(ctx.high[-2])) + 0.3 * a
            tp = c2 - 2.0 * (sl - c2)
            return StrategySignal(self.meta.strategy_id, "SHORT", 0.74, c2, sl, tp, 20, "放量看跌吞没确认")
        return no_trade(self.meta.strategy_id, "NO_ENGULFING")


class DoubleTopBottomStrategy:
    """STR-024: Double bottom / Double top neckline breakout."""

    meta = StrategyMeta(
        strategy_id="STR024_DOUBLE_TOP_BOTTOM",
        catalog_ref="STR-024",
        name="双底/双顶颈线突破",
        family="价格行为",
        preferred_regimes=("TRANSITION", "RANGE"),
        min_bars=65,
        description="双峰/双谷误差在0.8 ATR内，收盘有效突破颈线位确认结构反转",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        lo_seg1 = ctx.low[-45:-22]
        lo_seg2 = ctx.low[-22:-3]
        i1 = int(np.argmin(lo_seg1))
        i2 = int(np.argmin(lo_seg2))
        l1, l2 = float(lo_seg1[i1]), float(lo_seg2[i2])
        neck_hi = float(np.max(ctx.high[-45 + i1 : -22 + i2 + 1]))
        price = float(ctx.close[-1])
        prev_c = float(ctx.close[-2])
        if abs(l1 - l2) <= 0.8 * a and neck_hi - min(l1, l2) >= 1.8 * a:
            if prev_c <= neck_hi and price > neck_hi:
                sl = min(l1, l2) - 0.3 * a
                tp = price + (neck_hi - min(l1, l2))
                return StrategySignal(
                    self.meta.strategy_id,
                    "LONG",
                    0.78,
                    price,
                    sl,
                    tp,
                    28,
                    f"双底颈线突破 ({neck_hi:.4f})",
                )
        hi_seg1 = ctx.high[-45:-22]
        hi_seg2 = ctx.high[-22:-3]
        j1 = int(np.argmax(hi_seg1))
        j2 = int(np.argmax(hi_seg2))
        h1, h2 = float(hi_seg1[j1]), float(hi_seg2[j2])
        neck_lo = float(np.min(ctx.low[-45 + j1 : -22 + j2 + 1]))
        if abs(h1 - h2) <= 0.8 * a and max(h1, h2) - neck_lo >= 1.8 * a:
            if prev_c >= neck_lo and price < neck_lo:
                sl = max(h1, h2) + 0.3 * a
                tp = price - (max(h1, h2) - neck_lo)
                return StrategySignal(
                    self.meta.strategy_id,
                    "SHORT",
                    0.78,
                    price,
                    sl,
                    tp,
                    28,
                    f"双顶颈线跌破 ({neck_lo:.4f})",
                )
        return no_trade(self.meta.strategy_id, "NO_DOUBLE_PATTERN")


class FlagTriangleStrategy:
    """STR-026: Impulse move followed by tight contraction flag/triangle breakout."""

    meta = StrategyMeta(
        strategy_id="STR026_FLAG_TRIANGLE",
        catalog_ref="STR-026",
        name="旗形/三角形整理突破",
        family="价格行为",
        preferred_regimes=("TREND", "SQUEEZE"),
        min_bars=55,
        description="强势冲量后进入6~10根缩幅整理，再次放量突破整理区间延续原趋势",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        impulse = float(ctx.close[-9] - ctx.close[-21])
        cons_hi = float(np.max(ctx.high[-9:-1]))
        cons_lo = float(np.min(ctx.low[-9:-1]))
        cons_width = cons_hi - cons_lo
        price = float(ctx.close[-1])
        # Tight flag contraction <= 2.2 ATR after >= 3 ATR impulse
        if impulse >= 3.0 * a and cons_width <= 2.2 * a and price > cons_hi:
            sl = cons_lo - 0.3 * a
            tp = price + 2.2 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.79,
                price,
                sl,
                tp,
                24,
                f"看涨旗形向上突破 ({cons_hi:.4f})",
            )
        if impulse <= -3.0 * a and cons_width <= 2.2 * a and price < cons_lo:
            sl = cons_hi + 0.3 * a
            tp = price - 2.2 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.79,
                price,
                sl,
                tp,
                24,
                f"看跌旗形向下跌破 ({cons_lo:.4f})",
            )
        return no_trade(self.meta.strategy_id, "NO_FLAG")


class SweepFvgStrategy:
    """STR-030: SMC liquidity sweep + Fair Value Gap (FVG) retest."""

    meta = StrategyMeta(
        strategy_id="STR030_SWEEP_FVG",
        catalog_ref="STR-030",
        name="SMC流动性扫荡+FVG回访",
        family="价格行为",
        preferred_regimes=("TRANSITION", "TREND", "RANGE"),
        min_bars=55,
        description="扫荡前低/前高后强势反向并留下3根K线FVG缺口，价格回访缺口时顺势切入",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        price = float(ctx.close[-1])
        # Look for a recent bullish FVG (low[k] > high[k-2]) formed after sweeping 20-bar low
        prior_lo = float(np.min(ctx.low[-30:-8]))
        for k in range(-5, -1):
            gap_lo = float(ctx.high[k - 2])
            gap_hi = float(ctx.low[k])
            if gap_hi - gap_lo >= 0.25 * a:
                swept = float(np.min(ctx.low[k - 3 : k])) < prior_lo
                if swept and ctx.low[-1] <= gap_hi and price >= gap_lo and ctx.close[-1] > ctx.open[-1]:
                    sl = min(float(np.min(ctx.low[k - 3 : k])), price - 1.5 * a) - 0.2 * a
                    tp = price + 2.2 * (price - sl)
                    return StrategySignal(
                        self.meta.strategy_id,
                        "LONG",
                        0.80,
                        price,
                        sl,
                        tp,
                        24,
                        f"扫荡前低后回访看涨FVG [{gap_lo:.4f}, {gap_hi:.4f}]",
                    )
        prior_hi = float(np.max(ctx.high[-30:-8]))
        for k in range(-5, -1):
            gap_hi = float(ctx.low[k - 2])
            gap_lo = float(ctx.high[k])
            if gap_hi - gap_lo >= 0.25 * a:
                swept = float(np.max(ctx.high[k - 3 : k])) > prior_hi
                if swept and ctx.high[-1] >= gap_lo and price <= gap_hi and ctx.close[-1] < ctx.open[-1]:
                    sl = max(float(np.max(ctx.high[k - 3 : k])), price + 1.5 * a) + 0.2 * a
                    tp = price - 2.2 * (sl - price)
                    return StrategySignal(
                        self.meta.strategy_id,
                        "SHORT",
                        0.80,
                        price,
                        sl,
                        tp,
                        24,
                        f"扫荡前高后回访看跌FVG [{gap_lo:.4f}, {gap_hi:.4f}]",
                    )
        return no_trade(self.meta.strategy_id, "NO_SWEEP_FVG")
