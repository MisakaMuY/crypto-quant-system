"""Trend-following strategies implementing catalog STR-001..003, STR-006..010."""

from __future__ import annotations

import numpy as np

from strategies_v2.base import (
    MarketContext,
    StrategyMeta,
    StrategySignal,
    adx_di,
    atr,
    bollinger,
    ema,
    keltner,
    no_trade,
    supertrend,
)


class TSMOMStrategy:
    """STR-001: Volatility-normalized time-series momentum."""

    meta = StrategyMeta(
        strategy_id="STR001_TSMOM",
        catalog_ref="STR-001",
        name="时间序列动量 (TSMOM)",
        family="趋势",
        preferred_regimes=("TREND",),
        min_bars=60,
        description="过去N根波动率归一化收益突破阈值，顺势跟进",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        c = ctx.close
        a = atr(ctx.high, ctx.low, c, 14)[-1]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        ret_24 = (c[-1] - c[-25]) / (a * np.sqrt(24.0))
        ret_6 = (c[-1] - c[-7]) / (a * np.sqrt(6.0))
        adx_val = adx_di(ctx.high, ctx.low, c, 14)[0][-1]
        if np.isnan(adx_val) or adx_val < 20.0:
            return no_trade(self.meta.strategy_id, "LOW_ADX")
        price = float(c[-1])
        if ret_24 > 0.65 and ret_6 > 0.35:
            sl = price - 1.5 * a
            tp = price + 2.5 * a
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                min(0.9, 0.5 + 0.15 * ret_24),
                price,
                sl,
                tp,
                24,
                f"TSMOM多头 (z24={ret_24:.2f}, z6={ret_6:.2f}, ADX={adx_val:.1f})",
            )
        if ret_24 < -0.65 and ret_6 < -0.35:
            sl = price + 1.5 * a
            tp = price - 2.5 * a
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                min(0.9, 0.5 + 0.15 * abs(ret_24)),
                price,
                sl,
                tp,
                24,
                f"TSMOM空头 (z24={ret_24:.2f}, z6={ret_6:.2f}, ADX={adx_val:.1f})",
            )
        return no_trade(self.meta.strategy_id, "MOMENTUM_WEAK")


class EmaCrossStrategy:
    """STR-002: Fast/Slow EMA crossover with trend slope & volume confirmation."""

    meta = StrategyMeta(
        strategy_id="STR002_EMA_CROSS",
        catalog_ref="STR-002",
        name="均线交叉趋势 (EMA 9/21/55)",
        family="趋势",
        preferred_regimes=("TREND", "TRANSITION"),
        min_bars=65,
        description="EMA9上穿/下穿EMA21，顺EMA55大方向且成交量放大",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        c = ctx.close
        e9, e21, e55 = ema(c, 9), ema(c, 21), ema(c, 55)
        a = atr(ctx.high, ctx.low, c, 14)[-1]
        if any(np.isnan(x) for x in (e9[-1], e9[-2], e21[-1], e21[-2], e55[-1], a)) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        vol_avg = float(np.mean(ctx.volume[-21:-1])) if ctx.n >= 22 else 0.0
        vol_ok = vol_avg <= 0 or ctx.volume[-1] >= 0.9 * vol_avg
        price = float(c[-1])
        if e9[-2] <= e21[-2] and e9[-1] > e21[-1] and price > e55[-1] and vol_ok:
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.72,
                price,
                price - 1.5 * a,
                price + 2.7 * a,
                24,
                "EMA9上穿EMA21且站上EMA55",
            )
        if e9[-2] >= e21[-2] and e9[-1] < e21[-1] and price < e55[-1] and vol_ok:
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.72,
                price,
                price + 1.5 * a,
                price - 2.7 * a,
                24,
                "EMA9下穿EMA21且跌破EMA55",
            )
        return no_trade(self.meta.strategy_id, "NO_CROSS")


class DonchianTurtleStrategy:
    """STR-003: Donchian 20-bar channel breakout (Turtle style) + ATR stop."""

    meta = StrategyMeta(
        strategy_id="STR003_DONCHIAN",
        catalog_ref="STR-003",
        name="唐奇安通道突破 (海龟20)",
        family="趋势",
        preferred_regimes=("TREND", "SQUEEZE"),
        min_bars=55,
        description="收盘突破过去20根最高/最低价，伴随量能确认与ATR止损",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        c = ctx.close
        a = atr(ctx.high, ctx.low, c, 14)[-1]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        hi20 = float(np.max(ctx.high[-21:-1]))
        lo20 = float(np.min(ctx.low[-21:-1]))
        vol_avg = float(np.mean(ctx.volume[-21:-1]))
        vol_ratio = float(ctx.volume[-1] / vol_avg) if vol_avg > 0 else 1.0
        price = float(c[-1])
        if price > hi20 and float(c[-2]) <= hi20 and vol_ratio >= 1.1:
            sl = max(price - 1.8 * a, float(np.min(ctx.low[-10:])))
            if sl >= price:
                sl = price - 1.5 * a
            tp = price + 2.2 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.78,
                price,
                sl,
                tp,
                30,
                f"向上突破20根高点({hi20:.4f}), 量比={vol_ratio:.2f}",
            )
        if price < lo20 and float(c[-2]) >= lo20 and vol_ratio >= 1.1:
            sl = min(price + 1.8 * a, float(np.max(ctx.high[-10:])))
            if sl <= price:
                sl = price + 1.5 * a
            tp = price - 2.2 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.78,
                price,
                sl,
                tp,
                30,
                f"向下跌破20根低点({lo20:.4f}), 量比={vol_ratio:.2f}",
            )
        return no_trade(self.meta.strategy_id, "INSIDE_CHANNEL")


class AdxDiBreakoutStrategy:
    """STR-006: ADX rising + DI+/DI- directional dominance."""

    meta = StrategyMeta(
        strategy_id="STR006_ADX_DI",
        catalog_ref="STR-006",
        name="ADX与方向指标过滤 (DI+/DI-)",
        family="趋势",
        preferred_regimes=("TREND", "TRANSITION"),
        min_bars=55,
        description="ADX抬头突破22且+DI/-DI出现明确多空交叉主导",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        adx, pdi, mdi = adx_di(ctx.high, ctx.low, ctx.close, 14)
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if any(np.isnan(x) for x in (adx[-1], adx[-3], pdi[-1], pdi[-2], mdi[-1], mdi[-2], a)) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        price = float(ctx.close[-1])
        adx_rising = adx[-1] >= 22.0 and adx[-1] > adx[-3]
        if adx_rising and pdi[-2] <= mdi[-2] and pdi[-1] > mdi[-1] + 2.0:
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.74,
                price,
                price - 1.5 * a,
                price + 2.7 * a,
                24,
                f"ADX抬头({adx[-1]:.1f}) +DI上穿-DI",
            )
        if adx_rising and mdi[-2] <= pdi[-2] and mdi[-1] > pdi[-1] + 2.0:
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.74,
                price,
                price + 1.5 * a,
                price - 2.7 * a,
                24,
                f"ADX抬头({adx[-1]:.1f}) -DI上穿+DI",
            )
        return no_trade(self.meta.strategy_id, "NO_DI_SIGNAL")


class SupertrendStrategy:
    """STR-007: SuperTrend adaptive volatility flip."""

    meta = StrategyMeta(
        strategy_id="STR007_SUPERTREND",
        catalog_ref="STR-007",
        name="超级趋势跟踪 (SuperTrend)",
        family="趋势",
        preferred_regimes=("TREND", "TRANSITION"),
        min_bars=55,
        description="SuperTrend(10,3)方向翻转，顺EMA50大趋势切入",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        line, direction = supertrend(ctx.high, ctx.low, ctx.close, period=10, mult=2.8)
        e50 = ema(ctx.close, 50)[-1]
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if np.isnan(line[-1]) or np.isnan(e50) or np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        price = float(ctx.close[-1])
        if direction[-2] == -1 and direction[-1] == 1 and price >= e50 * 0.995:
            sl = min(float(line[-1]), price - 1.2 * a)
            tp = price + 2.2 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.76,
                price,
                sl,
                tp,
                28,
                f"SuperTrend翻多 (支撑线={line[-1]:.4f})",
            )
        if direction[-2] == 1 and direction[-1] == -1 and price <= e50 * 1.005:
            sl = max(float(line[-1]), price + 1.2 * a)
            tp = price - 2.2 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.76,
                price,
                sl,
                tp,
                28,
                f"SuperTrend翻空 (阻力线={line[-1]:.4f})",
            )
        return no_trade(self.meta.strategy_id, "NO_FLIP")


class LinRegChannelStrategy:
    """STR-008: Linear regression channel trend continuation pullback."""

    meta = StrategyMeta(
        strategy_id="STR008_LINREG_TREND",
        catalog_ref="STR-008",
        name="线性回归通道顺势",
        family="趋势",
        preferred_regimes=("TREND",),
        min_bars=60,
        description="40根线性回归斜率显著(R²>0.45)，回踩通道下沿/上沿顺势接回",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        win = 40
        y = ctx.close[-win:]
        x = np.arange(win, dtype=np.float64)
        slope, intercept = np.polyfit(x, y, 1)
        fitted = slope * x + intercept
        resid = y - fitted
        ss_tot = float(np.sum((y - np.mean(y)) ** 2))
        ss_res = float(np.sum(resid**2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
        std = float(np.std(resid))
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if r2 < 0.45 or std <= 0 or np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, f"LOW_R2 ({r2:.2f})")
        price = float(ctx.close[-1])
        z = float(resid[-1] / std)
        # Rising channel pullback to lower half + bullish bar
        if slope > 0 and z <= -1.2 and ctx.close[-1] > ctx.open[-1]:
            sl = price - 1.5 * a
            tp = float(fitted[-1] + 1.5 * std)
            if tp <= price + a:
                tp = price + 2.2 * a
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.75,
                price,
                sl,
                tp,
                24,
                f"上升回归通道回踩 (R²={r2:.2f}, z={z:.2f})",
            )
        if slope < 0 and z >= 1.2 and ctx.close[-1] < ctx.open[-1]:
            sl = price + 1.5 * a
            tp = float(fitted[-1] - 1.5 * std)
            if tp >= price - a:
                tp = price - 2.2 * a
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.75,
                price,
                sl,
                tp,
                24,
                f"下降回归通道反抽 (R²={r2:.2f}, z={z:.2f})",
            )
        return no_trade(self.meta.strategy_id, "NOT_AT_CHANNEL_EDGE")


class MtfResonanceStrategy:
    """STR-009: Multi-timeframe trend resonance (synthetic 15m/30m bias + 5m pullback)."""

    meta = StrategyMeta(
        strategy_id="STR009_MTF_RESONANCE",
        catalog_ref="STR-009",
        name="多周期趋势共振 (30m定向+5m入场)",
        family="趋势",
        preferred_regimes=("TREND",),
        min_bars=120,
        description="由5m合成30m大周期EMA判断主方向，5m回踩EMA20拐头顺势入场",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        # Synthesize 30m closes (every 6 bars) causally from the end
        rem = ctx.n % 6
        c30 = ctx.close[rem + 5 :: 6]
        if len(c30) < 16:
            return no_trade(self.meta.strategy_id, "HTF_WARMUP")
        htf_fast = ema(c30, 5)[-1]
        htf_slow = ema(c30, 15)[-1]
        ltf_e8 = ema(ctx.close, 8)
        ltf_e20 = ema(ctx.close, 20)
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if any(np.isnan(x) for x in (htf_fast, htf_slow, ltf_e8[-1], ltf_e20[-1], a)) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        price = float(ctx.close[-1])
        # HTF bullish + LTF dipped near EMA20 and reclaimed EMA8
        if (
            htf_fast > htf_slow
            and ctx.low[-2] <= ltf_e20[-2] * 1.002
            and price > ltf_e8[-1]
            and ctx.close[-1] > ctx.open[-1]
        ):
            sl = min(float(ctx.low[-2]) - 0.5 * a, price - 1.3 * a)
            tp = price + 2.2 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.77,
                price,
                sl,
                tp,
                24,
                "30m多头共振 + 5m回踩EMA20企稳",
            )
        if (
            htf_fast < htf_slow
            and ctx.high[-2] >= ltf_e20[-2] * 0.998
            and price < ltf_e8[-1]
            and ctx.close[-1] < ctx.open[-1]
        ):
            sl = max(float(ctx.high[-2]) + 0.5 * a, price + 1.3 * a)
            tp = price - 2.2 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.77,
                price,
                sl,
                tp,
                24,
                "30m空头共振 + 5m反抽EMA20受阻",
            )
        return no_trade(self.meta.strategy_id, "NO_RESONANCE")


class SqueezeBreakoutStrategy:
    """STR-010: TTM Squeeze (Bollinger inside Keltner) volatility expansion breakout."""

    meta = StrategyMeta(
        strategy_id="STR010_SQUEEZE_BREAKOUT",
        catalog_ref="STR-010",
        name="波动压缩爆发 (TTM Squeeze)",
        family="趋势",
        preferred_regimes=("SQUEEZE", "TRANSITION"),
        min_bars=60,
        description="布林带缩入肯特纳通道蓄势后首次向外扩张，按动量方向突破",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        _, bb_lo, bb_hi = bollinger(ctx.close, 20, 2.0)
        kc_mid, kc_lo, kc_hi = keltner(ctx.high, ctx.low, ctx.close, 20, 1.5)
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if any(np.isnan(x) for x in (bb_lo[-1], bb_hi[-1], kc_lo[-1], kc_hi[-1], kc_mid[-1], a)) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        # Check if squeezed in recent 6 bars and now firing out
        was_squeezed = any(
            (bb_lo[i] > kc_lo[i] and bb_hi[i] < kc_hi[i])
            for i in range(-7, -1)
            if not np.isnan(bb_lo[i]) and not np.isnan(kc_lo[i])
        )
        now_squeezed = bb_lo[-1] > kc_lo[-1] and bb_hi[-1] < kc_hi[-1]
        price = float(ctx.close[-1])
        mom = price - float(kc_mid[-1])
        if was_squeezed and not now_squeezed:
            if mom > 0.3 * a and ctx.close[-1] > ctx.open[-1]:
                sl = price - 1.5 * a
                tp = price + 2.8 * a
                return StrategySignal(
                    self.meta.strategy_id,
                    "LONG",
                    0.82,
                    price,
                    sl,
                    tp,
                    24,
                    "TTM Squeeze向上释放波动",
                )
            if mom < -0.3 * a and ctx.close[-1] < ctx.open[-1]:
                sl = price + 1.5 * a
                tp = price - 2.8 * a
                return StrategySignal(
                    self.meta.strategy_id,
                    "SHORT",
                    0.82,
                    price,
                    sl,
                    tp,
                    24,
                    "TTM Squeeze向下释放波动",
                )
        return no_trade(self.meta.strategy_id, "NO_SQUEEZE_FIRE")
