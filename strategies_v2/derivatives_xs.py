"""Crypto derivatives & cross-sectional strategies (STR-031, STR-032, STR-082, STR-083)."""

from __future__ import annotations

import numpy as np

from strategies_v2.base import MarketContext, StrategyMeta, StrategySignal, no_trade


class CrossSectionalMomentumStrategy:
    """STR-031: Cross-sectional relative strength leader/laggard continuation."""

    meta = StrategyMeta(
        strategy_id="STR031_XS_MOMENTUM",
        catalog_ref="STR-031",
        name="横截面强势动量轮动",
        family="横截面",
        preferred_regimes=("TREND",),
        min_bars=55,
        description="币池相对强度排名前25%且跑赢BTC时顺势做多，后25%且弱于BTC时顺势做空",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        a = ctx.atr(14)[-1]
        e20_arr = ctx.ema(20)
        e50_arr = ctx.ema(50)
        e20, e50 = e20_arr[-1], e50_arr[-1]
        adx_arr, pdi_arr, mdi_arr = ctx.adx_di(14)
        adx_val = adx_arr[-1]
        if (
            any(np.isnan(x) for x in (a, e20, e50, e50_arr[-8], adx_val, pdi_arr[-1], mdi_arr[-1]))
            or a <= 0
            or adx_val < 23.0
        ):
            return no_trade(self.meta.strategy_id, "IND_NA_OR_CHOP")
        own_ret = float((ctx.close[-1] - ctx.close[-25]) / ctx.close[-25])
        own_ret6 = float((ctx.close[-1] - ctx.close[-7]) / ctx.close[-7])
        rel_vs_btc = 0.0
        rel6_vs_btc = 0.0
        has_btc = ctx.btc_close is not None and len(ctx.btc_close) >= 25 and ctx.btc_close[-25] > 0 and ctx.btc_close[-7] > 0
        if has_btc:
            btc_ret = float((ctx.btc_close[-1] - ctx.btc_close[-25]) / ctx.btc_close[-25])
            btc_ret6 = float((ctx.btc_close[-1] - ctx.btc_close[-7]) / ctx.btc_close[-7])
            rel_vs_btc = own_ret - btc_ret
            rel6_vs_btc = own_ret6 - btc_ret6
        rank = (
            ctx.xs_return_rank
            if ctx.xs_return_rank is not None
            else (0.85 if rel_vs_btc > 0.015 else 0.15 if rel_vs_btc < -0.015 else 0.5)
        )
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        rng = max(float(ctx.high[-1] - ctx.low[-1]), 1e-12)
        vol_avg = float(np.mean(ctx.volume[-21:-1])) if ctx.n >= 22 else 0.0
        vol_ok = vol_avg <= 0 or float(ctx.volume[-1]) >= 1.05 * vol_avg
        # Require EMA20/50 slope + DI dominance + recent 6-bar continuation and avoid blown exhaustion spikes
        if (
            rank >= 0.75
            and 0.012 <= own_ret <= 0.048
            and own_ret6 > 0.0
            and (not has_btc or rel6_vs_btc > -0.002)
            and price > float(e20) > float(e50) > float(e50_arr[-8])
            and pdi_arr[-1] > mdi_arr[-1] + 2.0
            and (price - float(e20)) <= 1.8 * a
            and (price - o) >= 0.28 * a
            and (price - float(ctx.low[-1])) / rng >= 0.58
            and vol_ok
        ):
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.76,
                price,
                price - 1.85 * a,
                price + 3.0 * a,
                24,
                f"横截面领涨确认 (rank={rank:.2f}, ret={own_ret * 100:.2f}%, ADX={adx_val:.1f})",
            )
        if (
            rank <= 0.25
            and -0.048 <= own_ret <= -0.012
            and own_ret6 < 0.0
            and (not has_btc or rel6_vs_btc < 0.002)
            and price < float(e20) < float(e50) < float(e50_arr[-8])
            and mdi_arr[-1] > pdi_arr[-1] + 2.0
            and (float(e20) - price) <= 1.8 * a
            and (o - price) >= 0.28 * a
            and (float(ctx.high[-1]) - price) / rng >= 0.58
            and vol_ok
        ):
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.76,
                price,
                price + 1.85 * a,
                price - 3.0 * a,
                24,
                f"横截面领跌确认 (rank={rank:.2f}, ret={own_ret * 100:.2f}%, ADX={adx_val:.1f})",
            )
        return no_trade(self.meta.strategy_id, "XS_MID")


class CrossSectionalReversalStrategy:
    """STR-032: Cross-sectional short-term overreaction snapback."""

    meta = StrategyMeta(
        strategy_id="STR032_XS_REVERSAL",
        catalog_ref="STR-032",
        name="横截面短期超跌/超涨反转",
        family="横截面",
        preferred_regimes=("RANGE", "TRANSITION"),
        min_bars=55,
        description="相对大盘短时极端超跌(<-2.5%)或超涨(>+2.5%)后出现企稳K线，博弈相对回归",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        a = ctx.atr(14)[-1]
        adx_val = ctx.adx_di(14)[0][-1]
        if np.isnan(a) or np.isnan(adx_val) or a <= 0 or adx_val >= 22.0:
            return no_trade(self.meta.strategy_id, "TREND_OR_ATR_NA")
        ret_12 = float((ctx.close[-2] - ctx.close[-14]) / ctx.close[-14])
        rel = ret_12
        if ctx.btc_close is not None and len(ctx.btc_close) >= 14 and ctx.btc_close[-14] > 0:
            btc_r = float((ctx.btc_close[-2] - ctx.btc_close[-14]) / ctx.btc_close[-14])
            rel = ret_12 - btc_r
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        rng = max(float(ctx.high[-1] - ctx.low[-1]), 1e-12)
        if (
            rel <= -0.025
            and price > o
            and (price - o) >= 0.35 * a
            and (price - float(ctx.low[-1])) / rng >= 0.58
            and price > float(ctx.close[-2])
        ):
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.72,
                price,
                price - 1.70 * a,
                price + 2.5 * a,
                16,
                f"低ADX下相对超跌反抽 (rel={rel * 100:.2f}%)",
            )
        if (
            rel >= 0.025
            and price < o
            and (o - price) >= 0.35 * a
            and (float(ctx.high[-1]) - price) / rng >= 0.58
            and price < float(ctx.close[-2])
        ):
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.72,
                price,
                price + 1.70 * a,
                price - 2.5 * a,
                16,
                f"低ADX下相对超涨回落 (rel={rel * 100:.2f}%)",
            )
        return no_trade(self.meta.strategy_id, "NO_XS_EXTREME")


class FundingExtremeReversalStrategy:
    """STR-082: Crowded perpetual funding rate + momentum structure turn."""

    meta = StrategyMeta(
        strategy_id="STR082_FUNDING_REVERSAL",
        catalog_ref="STR-082",
        name="极端资金费率结构反转",
        family="加密衍生品",
        preferred_regimes=("CROWDED_FUNDING", "RANGE", "TRANSITION"),
        min_bars=55,
        description="资金费率极端拥挤(|FR|>=0.04%或配合RSI极值)且强实体跌破/站上EMA9与前K极值确认反转",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        fr = ctx.funding_rate
        if abs(fr) < 0.0003:  # 0.03% minimum per 8h funding period
            return no_trade(self.meta.strategy_id, f"FR_NORMAL ({fr * 100:.4f}%)")
        e9 = ctx.ema(9)
        e20 = ctx.ema(20)
        rsi_arr = ctx.rsi(14)
        adx_arr, pdi_arr, mdi_arr = ctx.adx_di(14)
        a = ctx.atr(14)[-1]
        if (
            any(np.isnan(x) for x in (e9[-1], e9[-2], e20[-1], rsi_arr[-2], adx_arr[-1], pdi_arr[-1], mdi_arr[-1], a))
            or a <= 0
        ):
            return no_trade(self.meta.strategy_id, "IND_NA")
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        rng = max(float(ctx.high[-1] - ctx.low[-1]), 1e-12)
        prev_rsi = float(rsi_arr[-2])
        # Require either deeper crowding (>=0.04%) or RSI exhaustion alongside 0.03%+ funding, plus real bar break
        if (
            fr >= 0.0003
            and (fr >= 0.0004 or prev_rsi >= 64.0)
            and ctx.close[-2] >= e9[-2]
            and price < float(e9[-1]) - 0.15 * a
            and price < float(ctx.low[-2])
            and price < o
            and (o - price) >= 0.30 * a
            and (float(ctx.high[-1]) - price) / rng >= 0.58
            and not (adx_arr[-1] > 32.0 and pdi_arr[-1] > mdi_arr[-1] + 8.0)
        ):
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.80,
                price,
                price + 1.85 * a,
                price - 2.9 * a,
                24,
                f"多头极度拥挤(FR={fr * 100:+.4f}%, RSI={prev_rsi:.1f})跌破EMA9与前低",
            )
        if (
            fr <= -0.0003
            and (fr <= -0.0004 or prev_rsi <= 36.0)
            and ctx.close[-2] <= e9[-2]
            and price > float(e9[-1]) + 0.15 * a
            and price > float(ctx.high[-2])
            and price > o
            and (price - o) >= 0.30 * a
            and (price - float(ctx.low[-1])) / rng >= 0.58
            and not (adx_arr[-1] > 32.0 and mdi_arr[-1] > pdi_arr[-1] + 8.0)
        ):
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.80,
                price,
                price - 1.85 * a,
                price + 2.9 * a,
                24,
                f"空头极度拥挤(FR={fr * 100:+.4f}%, RSI={prev_rsi:.1f})站上EMA9与前高",
            )
        return no_trade(self.meta.strategy_id, "WAIT_STRUCTURE_TURN")


class DeleverageReboundStrategy:
    """STR-083: Post-liquidation flush volume spike stabilization rebound."""

    meta = StrategyMeta(
        strategy_id="STR083_DELEVERAGE_REBOUND",
        catalog_ref="STR-083",
        name="去杠杆急跌/急涨企稳反抽",
        family="加密衍生品",
        preferred_regimes=("TRANSITION", "RANGE"),
        min_bars=55,
        description="非强趋势压缩起爆期下，放量(>=2.5倍均量)且单根振幅>=2.5 ATR爆仓插针后企稳强实体反抽",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        a = ctx.atr(14)[-2]
        adx_val = ctx.adx_di(14)[0][-1]
        if np.isnan(a) or np.isnan(adx_val) or a <= 0 or adx_val >= 30.0:
            return no_trade(self.meta.strategy_id, "ATR_OR_TREND_SKIP")
        vol_avg = float(np.mean(ctx.volume[-22:-2]))
        if vol_avg <= 0:
            return no_trade(self.meta.strategy_id, "VOL_NA")
        prev_vol_ratio = float(ctx.volume[-2] / vol_avg)
        prev_body = float(ctx.close[-2] - ctx.open[-2])
        prev_rng = float(ctx.high[-2] - ctx.low[-2])
        price = float(ctx.close[-1])
        o = float(ctx.open[-1])
        # Flush down bar followed by stabilizing green bar holding above flush low
        if (
            prev_vol_ratio >= 2.5
            and prev_rng >= 2.5 * a
            and prev_body < -1.2 * a
            and price > o
            and (price - o) >= 0.35 * a
            and ctx.low[-1] >= ctx.low[-2]
        ):
            sl = min(float(ctx.low[-2]) - 0.35 * a, price - 1.55 * a)
            tp = price + 2.0 * (price - sl)
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.78,
                price,
                sl,
                tp,
                18,
                f"爆仓急跌放量({prev_vol_ratio:.1f}x)后企稳反抽",
            )
        if (
            prev_vol_ratio >= 2.5
            and prev_rng >= 2.5 * a
            and prev_body > 1.2 * a
            and price < o
            and (o - price) >= 0.35 * a
            and ctx.high[-1] <= ctx.high[-2]
        ):
            sl = max(float(ctx.high[-2]) + 0.35 * a, price + 1.55 * a)
            tp = price - 2.0 * (sl - price)
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.78,
                price,
                sl,
                tp,
                18,
                f"逼空急涨放量({prev_vol_ratio:.1f}x)后受阻回落",
            )
        return no_trade(self.meta.strategy_id, "NO_FLUSH")
