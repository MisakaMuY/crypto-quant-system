"""Crypto derivatives & cross-sectional strategies (STR-031, STR-032, STR-082, STR-083)."""

from __future__ import annotations

import numpy as np

from strategies_v2.base import MarketContext, StrategyMeta, StrategySignal, atr, ema, no_trade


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
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        e20 = ema(ctx.close, 20)[-1]
        if np.isnan(a) or np.isnan(e20) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        own_ret = float((ctx.close[-1] - ctx.close[-25]) / ctx.close[-25])
        rel_vs_btc = 0.0
        if ctx.btc_close is not None and len(ctx.btc_close) >= 25 and ctx.btc_close[-25] > 0:
            btc_ret = float((ctx.btc_close[-1] - ctx.btc_close[-25]) / ctx.btc_close[-25])
            rel_vs_btc = own_ret - btc_ret
        rank = (
            ctx.xs_return_rank
            if ctx.xs_return_rank is not None
            else (0.85 if rel_vs_btc > 0.01 else 0.15 if rel_vs_btc < -0.01 else 0.5)
        )
        price = float(ctx.close[-1])
        if rank >= 0.75 and own_ret > 0.008 and price > e20 and ctx.close[-1] > ctx.open[-1]:
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.76,
                price,
                price - 1.5 * a,
                price + 2.6 * a,
                24,
                f"横截面领涨 (rank={rank:.2f}, ret={own_ret * 100:.2f}%)",
            )
        if rank <= 0.25 and own_ret < -0.008 and price < e20 and ctx.close[-1] < ctx.open[-1]:
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.76,
                price,
                price + 1.5 * a,
                price - 2.6 * a,
                24,
                f"横截面领跌 (rank={rank:.2f}, ret={own_ret * 100:.2f}%)",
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
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        ret_12 = float((ctx.close[-2] - ctx.close[-14]) / ctx.close[-14])
        rel = ret_12
        if ctx.btc_close is not None and len(ctx.btc_close) >= 14 and ctx.btc_close[-14] > 0:
            btc_r = float((ctx.btc_close[-2] - ctx.btc_close[-14]) / ctx.btc_close[-14])
            rel = ret_12 - btc_r
        price = float(ctx.close[-1])
        if rel <= -0.025 and ctx.close[-1] > ctx.open[-1] and ctx.close[-1] > ctx.close[-2]:
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.72,
                price,
                price - 1.4 * a,
                price + 2.2 * a,
                16,
                f"相对超跌反抽 (rel={rel * 100:.2f}%)",
            )
        if rel >= 0.025 and ctx.close[-1] < ctx.open[-1] and ctx.close[-1] < ctx.close[-2]:
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.72,
                price,
                price + 1.4 * a,
                price - 2.2 * a,
                16,
                f"相对超涨回落 (rel={rel * 100:.2f}%)",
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
        description="资金费率极端拥挤(|FR|>=0.03%)且价格跌破/站上短期EMA9时反向狙击踩踏",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        fr = ctx.funding_rate
        if abs(fr) < 0.0003:  # 0.03% per 8h funding period
            return no_trade(self.meta.strategy_id, f"FR_NORMAL ({fr * 100:.4f}%)")
        e9 = ema(ctx.close, 9)
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-1]
        if np.isnan(e9[-1]) or np.isnan(e9[-2]) or np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "IND_NA")
        price = float(ctx.close[-1])
        # Crowded longs (positive funding) + price breaks below EMA9 -> short squeeze down
        if fr >= 0.0003 and ctx.close[-2] >= e9[-2] and price < e9[-1]:
            return StrategySignal(
                self.meta.strategy_id,
                "SHORT",
                0.80,
                price,
                price + 1.4 * a,
                price - 2.5 * a,
                24,
                f"多头极度拥挤(FR={fr * 100:+.4f}%)且跌破EMA9",
            )
        # Crowded shorts (negative funding) + price reclaims EMA9 -> short squeeze up
        if fr <= -0.0003 and ctx.close[-2] <= e9[-2] and price > e9[-1]:
            return StrategySignal(
                self.meta.strategy_id,
                "LONG",
                0.80,
                price,
                price - 1.4 * a,
                price + 2.5 * a,
                24,
                f"空头极度拥挤(FR={fr * 100:+.4f}%)且站上EMA9",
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
        description="放量(>=2.5倍均量)且单根振幅>=2.5 ATR的爆仓插针后，下一根企稳反向切入",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        a = atr(ctx.high, ctx.low, ctx.close, 14)[-2]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        vol_avg = float(np.mean(ctx.volume[-22:-2]))
        if vol_avg <= 0:
            return no_trade(self.meta.strategy_id, "VOL_NA")
        prev_vol_ratio = float(ctx.volume[-2] / vol_avg)
        prev_body = float(ctx.close[-2] - ctx.open[-2])
        prev_rng = float(ctx.high[-2] - ctx.low[-2])
        price = float(ctx.close[-1])
        # Flush down bar followed by stabilizing green bar holding above flush low
        if (
            prev_vol_ratio >= 2.5
            and prev_rng >= 2.5 * a
            and prev_body < -1.2 * a
            and ctx.close[-1] > ctx.open[-1]
            and ctx.low[-1] >= ctx.low[-2]
        ):
            sl = float(ctx.low[-2]) - 0.3 * a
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
            and ctx.close[-1] < ctx.open[-1]
            and ctx.high[-1] <= ctx.high[-2]
        ):
            sl = float(ctx.high[-2]) + 0.3 * a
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
