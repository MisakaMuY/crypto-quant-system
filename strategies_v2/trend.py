"""Trend-following strategies implementing catalog STR-001..003, STR-006..010."""

from __future__ import annotations

import numpy as np

from strategies_v2.base import (
    MarketContext,
    StrategyMeta,
    StrategySignal,
    ema,
    no_trade,
)

_LINREG_WIN = 40
_LINREG_X = np.arange(_LINREG_WIN, dtype=np.float64)
_LINREG_X_MEAN = float((_LINREG_WIN - 1) / 2.0)
_LINREG_XC = _LINREG_X - _LINREG_X_MEAN
_LINREG_XSS = float(np.dot(_LINREG_XC, _LINREG_XC))


class TSMOMStrategy:
    """STR-001: Volatility-normalized time-series momentum."""

    meta = StrategyMeta(
        strategy_id="STR001_TSMOM",
        catalog_ref="STR-001",
        name="时间序列动量 (TSMOM)",
        family="趋势",
        preferred_regimes=("TREND",),
        min_bars=60,
        description="波动率归一化收益处于有效动量甜区(z24∈[0.65,2.25])，顺EMA50与DI方向跟进",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        c = ctx.close
        a = ctx.atr(14)[-1]
        e20 = ctx.ema(20)[-1]
        e50_arr = ctx.ema(50)
        e50 = e50_arr[-1]
        adx_arr, pdi_arr, mdi_arr = ctx.adx_di(14)
        adx_val = adx_arr[-1]
        if (
            any(np.isnan(x) for x in (a, e20, e50, e50_arr[-8], adx_val, pdi_arr[-1], mdi_arr[-1]))
            or a <= 0
            or adx_val < 23.0
        ):
            return no_trade(self.meta.strategy_id, "FILTERED_OR_NA")
        ret_24 = (c[-1] - c[-25]) / (a * np.sqrt(24.0))
        ret_6 = (c[-1] - c[-7]) / (a * np.sqrt(6.0))
        price = float(c[-1])
        o = float(ctx.open[-1])
        # Sweet-spot momentum + EMA20/50 slope & DI alignment + avoid chasing blow-off spikes
        if (
            0.65 <= ret_24 <= 2.05
            and 0.35 <= ret_6 <= 1.40
            and price > o
            and (price - o) >= 0.25 * a
            and price > float(e20) > float(e50) > float(e50_arr[-8])
            and (price - float(e20)) <= 2.0 * a
            and pdi_arr[-1] > mdi_arr[-1] + 2.0
        ):
            sl = price - 1.85 * a
            tp = price + 3.1 * a
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                min(0.9, 0.5 + 0.15 * ret_24),
                price,
                sl,
                tp,
                24,
                f"TSMOM顺势多头 (z24={ret_24:.2f}, z6={ret_6:.2f}, ADX={adx_val:.1f})",
            )
        if (
            -2.05 <= ret_24 <= -0.65
            and -1.40 <= ret_6 <= -0.35
            and price < o
            and (o - price) >= 0.25 * a
            and price < float(e20) < float(e50) < float(e50_arr[-8])
            and (float(e20) - price) <= 2.0 * a
            and mdi_arr[-1] > pdi_arr[-1] + 2.0
        ):
            sl = price + 1.85 * a
            tp = price - 3.1 * a
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                min(0.9, 0.5 + 0.15 * abs(ret_24)),
                price,
                sl,
                tp,
                24,
                f"TSMOM顺势空头 (z24={ret_24:.2f}, z6={ret_6:.2f}, ADX={adx_val:.1f})",
            )
        return no_trade(self.meta.strategy_id, "MOMENTUM_WEAK")


class EmaCrossStrategy:
    """STR-002: Fast/Slow EMA crossover with trend slope & volume confirmation."""

    meta = StrategyMeta(
        strategy_id="STR002_EMA_CROSS",
        catalog_ref="STR-002",
        name="均线交叉趋势 (EMA 9/21/55)",
        family="趋势",
        preferred_regimes=("TREND",),
        min_bars=65,
        description="ADX>=20且EMA55同向斜率下，EMA9放量实质性上穿/下穿EMA21顺势入场",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        c = ctx.close
        e9, e21, e55 = ctx.ema(9), ctx.ema(21), ctx.ema(55)
        adx_val = ctx.adx_di(14)[0][-1]
        a = ctx.atr(14)[-1]
        if (
            any(np.isnan(x) for x in (e9[-1], e9[-2], e21[-1], e21[-2], e55[-1], e55[-10], adx_val, a))
            or a <= 0
            or adx_val < 20.0
        ):
            return no_trade(self.meta.strategy_id, "IND_NA_OR_LOW_ADX")
        vol_avg = float(np.mean(ctx.volume[-21:-1])) if ctx.n >= 22 else 0.0
        vol_ok = vol_avg <= 0 or ctx.volume[-1] >= 1.05 * vol_avg
        price = float(c[-1])
        o = float(ctx.open[-1])
        if (
            e9[-2] <= e21[-2]
            and e9[-1] > e21[-1]
            and price > float(e55[-1])
            and float(e55[-1]) >= float(e55[-10])
            and (price - o) >= 0.25 * a
            and vol_ok
        ):
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.73,
                price,
                price - 1.75 * a,
                price + 3.0 * a,
                24,
                f"EMA9上穿EMA21且顺EMA55多头 (ADX={adx_val:.1f})",
            )
        if (
            e9[-2] >= e21[-2]
            and e9[-1] < e21[-1]
            and price < float(e55[-1])
            and float(e55[-1]) <= float(e55[-10])
            and (o - price) >= 0.25 * a
            and vol_ok
        ):
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.73,
                price,
                price + 1.75 * a,
                price - 3.0 * a,
                24,
                f"EMA9下穿EMA21且顺EMA55空头 (ADX={adx_val:.1f})",
            )
        return no_trade(self.meta.strategy_id, "NO_CROSS")


class DonchianTurtleStrategy:
    """STR-003: Donchian 20-bar channel breakout (Turtle style) + ATR stop."""

    meta = StrategyMeta(
        strategy_id="STR003_DONCHIAN",
        catalog_ref="STR-003",
        name="唐奇安通道突破 (海龟20)",
        family="趋势",
        preferred_regimes=("TREND",),
        min_bars=55,
        description="仅趋势市放量有效突破20根极值通道，结合DI差、EMA20/50斜率与防追高过滤假突破",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        c = ctx.close
        a = ctx.atr(14)[-1]
        adx_arr, pdi_arr, mdi_arr = ctx.adx_di(14)
        adx_val = adx_arr[-1]
        e20 = ctx.ema(20)[-1]
        e50_arr = ctx.ema(50)
        e50 = e50_arr[-1]
        if (
            any(np.isnan(x) for x in (a, adx_val, adx_arr[-4], pdi_arr[-1], mdi_arr[-1], e20, e50, e50_arr[-10]))
            or a <= 0
            or adx_val < 22.0
            or adx_val < adx_arr[-4] - 0.5
        ):
            return no_trade(self.meta.strategy_id, "FILTERED_OR_NA")
        hi20 = float(np.max(ctx.high[-21:-1]))
        lo20 = float(np.min(ctx.low[-21:-1]))
        vol_avg = float(np.mean(ctx.volume[-21:-1]))
        vol_ratio = float(ctx.volume[-1] / vol_avg) if vol_avg > 0 else 1.0
        o = float(ctx.open[-1])
        hi = float(ctx.high[-1])
        lo = float(ctx.low[-1])
        price = float(c[-1])
        rng = max(hi - lo, 1e-12)
        body = abs(price - o)
        # Filter fakeout wicks & squeezed chop: require clear breakout margin, DI lead, volume, and non-exhausted EMA space
        if (
            price >= hi20 + 0.15 * a
            and float(c[-2]) <= hi20
            and vol_ratio >= 1.35
            and price > o
            and body >= 0.45 * a
            and (price - lo) / rng >= 0.65
            and (price - hi20) <= 1.4 * a
            and (price - float(e50)) <= 2.4 * a
            and (price - float(e20)) <= 1.5 * a
            and price > float(e50)
            and float(e20) >= float(e50) * 0.998
            and float(e50) >= float(e50_arr[-10])
            and pdi_arr[-1] > mdi_arr[-1] + 2.0
        ):
            sl = max(price - 2.8 * a, min(price - 1.80 * a, hi20 - 0.70 * a))
            tp = price + 2.1 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.78,
                price,
                sl,
                tp,
                28,
                f"趋势放量突破20根高点({hi20:.4f}), 量比={vol_ratio:.2f}, ADX={adx_val:.1f}",
            )
        if (
            price <= lo20 - 0.15 * a
            and float(c[-2]) >= lo20
            and vol_ratio >= 1.35
            and price < o
            and body >= 0.45 * a
            and (hi - price) / rng >= 0.65
            and (lo20 - price) <= 1.4 * a
            and (float(e50) - price) <= 2.4 * a
            and (float(e20) - price) <= 1.5 * a
            and price < float(e50)
            and float(e20) <= float(e50) * 1.002
            and float(e50) <= float(e50_arr[-10])
            and mdi_arr[-1] > pdi_arr[-1] + 2.0
        ):
            sl = min(price + 2.8 * a, max(price + 1.80 * a, lo20 + 0.70 * a))
            tp = price - 2.1 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.78,
                price,
                sl,
                tp,
                28,
                f"趋势放量跌破20根低点({lo20:.4f}), 量比={vol_ratio:.2f}, ADX={adx_val:.1f}",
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
        adx, pdi, mdi = ctx.adx_di(14)
        a = ctx.atr(14)[-1]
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
        preferred_regimes=("TREND",),
        min_bars=65,
        description="SuperTrend(10,2.8)方向翻转，结合ADX趋势强度、EMA50斜率与防追高过滤",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        line, direction = ctx.supertrend(period=10, mult=2.8)
        e50_arr = ctx.ema(50)
        adx_arr, pdi_arr, mdi_arr = ctx.adx_di(14)
        a = ctx.atr(14)[-1]
        if (
            any(
                np.isnan(x)
                for x in (line[-1], e50_arr[-1], e50_arr[-10], adx_arr[-1], adx_arr[-4], pdi_arr[-1], mdi_arr[-1], a)
            )
            or a <= 0
        ):
            return no_trade(self.meta.strategy_id, "IND_NA")
        # Require genuine trending conditions to eliminate range whipsaws
        if adx_arr[-1] < 22.0 or adx_arr[-1] < adx_arr[-4] - 1.5:
            return no_trade(self.meta.strategy_id, f"CHOP_SKIP (ADX={adx_arr[-1]:.1f})")
        vol_avg = float(np.mean(ctx.volume[-21:-1])) if ctx.n >= 22 else 0.0
        vol_ok = vol_avg <= 0 or float(ctx.volume[-1]) >= 1.05 * vol_avg
        bar_rng = float(ctx.high[-1] - ctx.low[-1])
        if not vol_ok or bar_rng > 2.4 * a:
            return no_trade(self.meta.strategy_id, "VOL_OR_EXHAUSTION_SKIP")
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        e50_now, e50_prev = float(e50_arr[-1]), float(e50_arr[-10])
        if (
            direction[-2] == -1
            and direction[-1] == 1
            and price > o
            and price > e50_now
            and e50_now >= e50_prev
            and pdi_arr[-1] > mdi_arr[-1]
            and (price - float(line[-1])) <= 3.2 * a
        ):
            sl = max(price - 2.8 * a, min(float(line[-1]) - 0.2 * a, price - 1.5 * a))
            tp = price + 2.2 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.76,
                price,
                sl,
                tp,
                28,
                f"SuperTrend顺势翻多 (支撑={line[-1]:.4f}, ADX={adx_arr[-1]:.1f})",
            )
        if (
            direction[-2] == 1
            and direction[-1] == -1
            and price < o
            and price < e50_now
            and e50_now <= e50_prev
            and mdi_arr[-1] > pdi_arr[-1]
            and (float(line[-1]) - price) <= 3.2 * a
        ):
            sl = min(price + 2.8 * a, max(float(line[-1]) + 0.2 * a, price + 1.5 * a))
            tp = price - 2.2 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.76,
                price,
                sl,
                tp,
                28,
                f"SuperTrend顺势翻空 (阻力={line[-1]:.4f}, ADX={adx_arr[-1]:.1f})",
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
        y = ctx.close[-_LINREG_WIN:]
        y_mean = float(np.mean(y))
        slope = float(np.dot(_LINREG_XC, y - y_mean)) / _LINREG_XSS
        intercept = y_mean - slope * _LINREG_X_MEAN
        fitted = slope * _LINREG_X + intercept
        resid = y - fitted
        ss_tot = float(np.sum((y - y_mean) ** 2))
        ss_res = float(np.sum(resid**2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
        std = float(np.std(resid))
        a = ctx.atr(14)[-1]
        adx_val = ctx.adx_di(14)[0][-1]
        e20 = ctx.ema(20)
        e50 = ctx.ema(50)
        if (
            r2 < 0.48
            or std <= 0
            or any(np.isnan(v) for v in (a, adx_val, e20[-1], e20[-8], e50[-1]))
            or a <= 0
            or adx_val < 19.0
        ):
            return no_trade(self.meta.strategy_id, f"LOW_R2_OR_CHOP ({r2:.2f})")
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        rng = max(float(ctx.high[-1] - ctx.low[-1]), 1e-12)
        z = float(resid[-1] / std)
        # Rising channel pullback holding above EMA50 with non-collapsing EMA20 & strong reversal bar
        if (
            slope > 0
            and -2.6 <= z <= -1.2
            and price > o
            and (price - o) >= 0.25 * a
            and (price - float(ctx.low[-1])) / rng >= 0.55
            and float(e20[-1]) >= float(e20[-8])
            and price >= float(e50[-1]) - 0.6 * a
        ):
            sl = price - 1.7 * a
            tp = float(fitted[-1] + 1.5 * std)
            if tp <= price + 1.4 * a:
                tp = price + 2.5 * a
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
        if (
            slope < 0
            and 1.2 <= z <= 2.6
            and price < o
            and (o - price) >= 0.25 * a
            and (float(ctx.high[-1]) - price) / rng >= 0.55
            and float(e20[-1]) <= float(e20[-8])
            and price <= float(e50[-1]) + 0.6 * a
        ):
            sl = price + 1.7 * a
            tp = float(fitted[-1] - 1.5 * std)
            if tp >= price - 1.4 * a:
                tp = price - 2.5 * a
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
        # Avoid crowded-funding reversal traps where multi-timeframe trend-chasing fails
        if abs(ctx.funding_rate) >= 0.0003:
            return no_trade(self.meta.strategy_id, "CROWDED_FUNDING_SKIP")
        # Synthesize 30m closes (every 6 bars) causally from the end
        rem = ctx.n % 6
        c30 = ctx.close[rem + 5 :: 6]
        if len(c30) < 16:
            return no_trade(self.meta.strategy_id, "HTF_WARMUP")
        htf_fast_arr = ema(c30, 5)
        htf_slow_arr = ema(c30, 15)
        htf_fast, htf_fast_prev = htf_fast_arr[-1], htf_fast_arr[-2]
        htf_slow = htf_slow_arr[-1]
        ltf_e8 = ctx.ema(8)
        ltf_e20 = ctx.ema(20)
        e50_arr = ctx.ema(50)
        e50_now, e50_prev = e50_arr[-1], e50_arr[-12]
        adx_arr, pdi_arr, mdi_arr = ctx.adx_di(14)
        adx_val = adx_arr[-1]
        a = ctx.atr(14)[-1]
        if (
            any(
                np.isnan(x)
                for x in (
                    htf_fast,
                    htf_fast_prev,
                    htf_slow,
                    ltf_e8[-1],
                    ltf_e20[-1],
                    ltf_e20[-2],
                    e50_now,
                    e50_prev,
                    adx_val,
                    pdi_arr[-1],
                    mdi_arr[-1],
                    a,
                )
            )
            or a <= 0
        ):
            return no_trade(self.meta.strategy_id, "IND_NA")
        if adx_val < 22.0 or abs(float(htf_fast - htf_slow)) < 0.65 * a:
            return no_trade(self.meta.strategy_id, "WEAK_HTF_TREND")
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        rng = max(float(ctx.high[-1] - ctx.low[-1]), 1e-12)
        # HTF bullish & advancing + LTF dipped near EMA20, EMA20>EMA50>EMA50_prev & DI dominance
        if (
            htf_fast > htf_slow
            and htf_fast > htf_fast_prev
            and ctx.low[-2] <= ltf_e20[-2] * 1.002
            and price > float(ltf_e8[-1])
            and float(ltf_e20[-1]) > float(e50_now) > float(e50_prev)
            and price > float(e50_now)
            and pdi_arr[-1] > mdi_arr[-1] + 2.0
            and price > o
            and (price - o) >= 0.25 * a
            and (price - float(ctx.low[-1])) / rng >= 0.56
            and (price - float(ltf_e20[-1])) <= 1.5 * a
        ):
            sl = min(float(ctx.low[-2]) - 0.5 * a, price - 1.75 * a)
            tp = price + 2.15 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.77,
                price,
                sl,
                tp,
                24,
                "30m强多头共振 + 5m回踩EMA20企稳",
            )
        if (
            htf_fast < htf_slow
            and htf_fast < htf_fast_prev
            and ctx.high[-2] >= ltf_e20[-2] * 0.998
            and price < float(ltf_e8[-1])
            and float(ltf_e20[-1]) < float(e50_now) < float(e50_prev)
            and price < float(e50_now)
            and mdi_arr[-1] > pdi_arr[-1] + 2.0
            and price < o
            and (o - price) >= 0.25 * a
            and (float(ctx.high[-1]) - price) / rng >= 0.56
            and (float(ltf_e20[-1]) - price) <= 1.5 * a
        ):
            sl = max(float(ctx.high[-2]) + 0.5 * a, price + 1.75 * a)
            tp = price - 2.15 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.77,
                price,
                sl,
                tp,
                24,
                "30m强空头共振 + 5m反抽EMA20受阻",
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
        description="布林带持续缩入肯特纳通道蓄势后放量向外扩张，顺EMA20/EMA50动量方向突破",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        _, bb_lo, bb_hi = ctx.bollinger(20, 2.0)
        kc_mid, kc_lo, kc_hi = ctx.keltner(20, 1.5)
        e20 = ctx.ema(20)[-1]
        e50_arr = ctx.ema(50)
        e50, e50_prev = e50_arr[-1], e50_arr[-10]
        adx_arr, pdi_arr, mdi_arr = ctx.adx_di(14)
        adx_val = adx_arr[-1]
        a = ctx.atr(14)[-1]
        if (
            any(
                np.isnan(x)
                for x in (bb_lo[-1], bb_hi[-1], kc_lo[-1], kc_hi[-1], kc_mid[-1], e20, e50, e50_prev, adx_val, pdi_arr[-1], mdi_arr[-1], a)
            )
            or a <= 0
            or adx_val < 18.0
        ):
            return no_trade(self.meta.strategy_id, "IND_NA_OR_CHOP")
        # Require >=3 compressed squeeze bars in [-8:-1] so single-bar touch does not fake fire in chop
        squeeze_cnt = sum(
            1
            for i in range(-8, -1)
            if not np.isnan(bb_lo[i]) and not np.isnan(kc_lo[i]) and bb_lo[i] > kc_lo[i] and bb_hi[i] < kc_hi[i]
        )
        now_squeezed = bb_lo[-1] > kc_lo[-1] and bb_hi[-1] < kc_hi[-1]
        vol_avg = float(np.mean(ctx.volume[-21:-1])) if ctx.n >= 22 else 0.0
        vol_ok = vol_avg <= 0 or float(ctx.volume[-1]) >= 1.30 * vol_avg
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        hi = float(ctx.high[-1])
        lo = float(ctx.low[-1])
        rng = max(hi - lo, 1e-12)
        mom = price - float(kc_mid[-1])
        if squeeze_cnt >= 3 and not now_squeezed and vol_ok:
            if (
                mom >= 0.55 * a
                and price > o
                and (price - lo) / rng >= 0.62
                and price > float(e20) >= float(e50) >= float(e50_prev)
                and pdi_arr[-1] > mdi_arr[-1]
            ):
                sl = price - 1.75 * a
                tp = price + 3.0 * a
                return StrategySignal(
                    self.meta.strategy_id,
                    "LONG",
                    0.82,
                    price,
                    sl,
                    tp,
                    24,
                    f"TTM Squeeze({squeeze_cnt}根压缩)放量向上爆发",
                )
            if (
                mom <= -0.55 * a
                and price < o
                and (hi - price) / rng >= 0.62
                and price < float(e20) <= float(e50) <= float(e50_prev)
                and mdi_arr[-1] > pdi_arr[-1]
            ):
                sl = price + 1.75 * a
                tp = price - 3.0 * a
                return StrategySignal(
                    self.meta.strategy_id,
                    "SHORT",
                    0.82,
                    price,
                    sl,
                    tp,
                    24,
                    f"TTM Squeeze({squeeze_cnt}根压缩)放量向下爆发",
                )
        return no_trade(self.meta.strategy_id, "NO_SQUEEZE_FIRE")
