"""Unified registry of all 31 executable strategies (24 new v2 + 7 audited legacy)."""

from __future__ import annotations

from decimal import Decimal

import numpy as np

from strategies_v2.base import MarketContext, StrategyMeta, StrategySignal, StrategyV2, no_trade
from strategies_v2.chan import ChanFirstBSStrategy, ChanSecondBSStrategy, ChanThirdBSStrategy
from strategies_v2.derivatives_xs import (
    CrossSectionalMomentumStrategy,
    CrossSectionalReversalStrategy,
    DeleverageReboundStrategy,
    FundingExtremeReversalStrategy,
)
from strategies_v2.mean_reversion import (
    RangeEdgeReversalStrategy,
    RsiReversalStrategy,
    VwapReversionStrategy,
    ZScoreReversionStrategy,
)
from strategies_v2.price_action import (
    DoubleTopBottomStrategy,
    EngulfingStructStrategy,
    FlagTriangleStrategy,
    PinBarSRStrategy,
    SweepFvgStrategy,
)
from strategies_v2.trend import (
    AdxDiBreakoutStrategy,
    DonchianTurtleStrategy,
    EmaCrossStrategy,
    LinRegChannelStrategy,
    MtfResonanceStrategy,
    SqueezeBreakoutStrategy,
    SupertrendStrategy,
    TSMOMStrategy,
)
from trader.strategy_runner import STRATEGY_REGISTRY as LEGACY_REGISTRY
from trader.strategy_runner import _make_manifest, _trim_contiguous
from validation_core.contracts import Bar, digest
from validation_core.plugins import StrategyContext, clean_parameters, readonly
from validation_core.signal_plan import SignalPlan


class LegacyPluginAdapter:
    """Wraps an existing validation_strategies plugin into the unified StrategyV2 protocol."""

    def __init__(self, strategy_id: str, catalog_ref: str, family: str, preferred_regimes: tuple[str, ...]) -> None:
        entry = LEGACY_REGISTRY[strategy_id]
        self._entry = entry
        self.meta = StrategyMeta(
            strategy_id=strategy_id,
            catalog_ref=catalog_ref,
            name=entry.display_name,
            family=family,
            preferred_regimes=preferred_regimes,
            min_bars=entry.min_bars,
            timeframe=entry.timeframe,
            description=f"已审核复用的原有插件 ({strategy_id})",
        )
        cleaned = clean_parameters(entry.parameters)
        self._ro_params = readonly(cleaned)
        self._param_id = digest(cleaned)

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        bars = ctx.bars_raw if self._entry.timeframe == "5m" else ctx.bars_15m_raw
        tail_len = max(self.meta.min_bars + 10, 90)
        clean: tuple[Bar, ...]
        manifest = None
        if bars:
            if len(bars) > tail_len:
                bars = bars[-tail_len:]
            cache = ctx._get_cache()
            prep_key = ("legacy_prep", ctx.n, self._entry.timeframe, self._entry.interval_ms, tail_len)
            prep = cache.get(prep_key)
            if prep is None:
                c_bars = _trim_contiguous(bars, self._entry.interval_ms)
                try:
                    m_obj = (
                        _make_manifest(ctx.inst_id, c_bars, self._entry.interval_ms)
                        if len(c_bars) >= self.meta.min_bars
                        else None
                    )
                except Exception as exc:  # noqa: BLE001
                    return no_trade(self.meta.strategy_id, f"ERR:{str(exc)[:60]}")
                prep = cache.get_or_compute(prep_key, lambda: (c_bars, m_obj))
            clean, manifest = prep
        else:
            # Synthesize Bar tuple from arrays for fast walk-forward evaluation on 5m
            if self._entry.timeframe != "5m" or ctx.n < self.meta.min_bars:
                return no_trade(self.meta.strategy_id, "WARMUP")
            step = self._entry.interval_ms
            start_i = max(0, ctx.n - tail_len)
            built: list[Bar] = []
            for i in range(start_i, ctx.n):
                end_ms = int(ctx.ts_ms[i])
                o = Decimal(f"{ctx.open[i]:.8f}")
                h_val = Decimal(f"{ctx.high[i]:.8f}")
                l_val = Decimal(f"{ctx.low[i]:.8f}")
                c = Decimal(f"{ctx.close[i]:.8f}")
                hi = max(h_val, o, c)
                lo = min(l_val, o, c)
                if lo <= 0:
                    continue
                built.append(
                    Bar(
                        start_ms=end_ms - step,
                        end_ms=end_ms,
                        open=o,
                        high=hi,
                        low=lo,
                        close=c,
                        volume=Decimal(f"{max(0.0, float(ctx.volume[i])):.6f}"),
                        available_at_ms=end_ms,
                    )
                )
            clean = _trim_contiguous(tuple(built), self._entry.interval_ms)

        if len(clean) < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, f"WARMUP ({len(clean)}/{self.meta.min_bars})")
        try:
            if manifest is None:
                manifest = _make_manifest(ctx.inst_id, clean, self._entry.interval_ms)
            sctx = StrategyContext(
                manifest=manifest,
                parameters=self._ro_params,
                parameter_set_id=self._param_id,
                background=(),
                last_exit_at_ms=None,
            )
            plan = self._entry.plugin.analyze(clean, sctx)
        except Exception as exc:  # noqa: BLE001
            return no_trade(self.meta.strategy_id, f"ERR:{str(exc)[:60]}")

        if plan.decision not in {"LONG", "SHORT"} or plan.stop_price is None:
            return no_trade(self.meta.strategy_id, ",".join(plan.reason_codes))

        entry = float(plan.entry_limit) if plan.entry_limit is not None else float(ctx.close[-1])
        stop = float(plan.stop_price)
        direction = 1.0 if plan.decision == "LONG" else -1.0
        risk_dist = abs(entry - stop)
        if risk_dist <= 0 or direction * (entry - stop) <= 0:
            return no_trade(self.meta.strategy_id, "INVALID_STOP_SIDE")
        # V2 structural safety overlay for 5m legacy research adapters:
        # prevent ultra-narrow 0.5-ATR noise stops & counter-trend fakeouts without modifying frozen plugins
        a_val = float(ctx.atr(14)[-1]) if ctx.n >= 20 else 0.0
        _overlay_ids = {
            "STR004_TREND_PULLBACK_5M_RESEARCH",
            "STR005_BREAKOUT_PULLBACK_5M_RESEARCH",
            "STR023_NR7_BREAKOUT_5M_RESEARCH",
        }
        min_sl_atr = 1.25
        if self.meta.strategy_id in _overlay_ids and ctx.n >= 60:
            if abs(ctx.funding_rate) >= 0.0003:
                return no_trade(self.meta.strategy_id, "CROWDED_FUNDING_SKIP")
            e20_v = float(ctx.ema(20)[-1])
            e50_arr = ctx.ema(50)
            e50_v, e50_prev = float(e50_arr[-1]), float(e50_arr[-10])
            adx_arr, pdi_arr, mdi_arr = ctx.adx_di(14)
            adx_v = float(adx_arr[-1])
            pdi_v, mdi_v = float(pdi_arr[-1]), float(mdi_arr[-1])
            c_now = float(ctx.close[-1])
            o_now = float(ctx.open[-1])
            rng_now = max(float(ctx.high[-1] - ctx.low[-1]), 1e-12)
            body_atr_min = 0.35 if self.meta.strategy_id == "STR023_NR7_BREAKOUT_5M_RESEARCH" else 0.25
            min_close_pos = 0.60 if self.meta.strategy_id == "STR023_NR7_BREAKOUT_5M_RESEARCH" else 0.58
            min_adx = 21.0 if self.meta.strategy_id == "STR004_TREND_PULLBACK_5M_RESEARCH" else 18.5
            if (
                not np.isfinite(a_val)
                or a_val <= 0
                or not np.isfinite(adx_v)
                or adx_v < min_adx
                or not np.isfinite(e50_v)
                or not np.isfinite(e50_prev)
            ):
                return no_trade(self.meta.strategy_id, "TREND_OR_IND_FILTERED")
            if self.meta.strategy_id == "STR023_NR7_BREAKOUT_5M_RESEARCH" and ctx.n >= 22:
                vol_avg = float(np.mean(ctx.volume[-21:-1]))
                if vol_avg > 0 and float(ctx.volume[-1]) < 1.25 * vol_avg:
                    return no_trade(self.meta.strategy_id, "NR7_LOW_VOL")
            # Require EMA20/50 trend & slope alignment + DI bias + substantive directional close
            if direction > 0 and (
                c_now < e50_v
                or e20_v < e50_v
                or e50_v <= e50_prev
                or pdi_v <= mdi_v
                or (c_now - o_now) < body_atr_min * a_val
                or (c_now - float(ctx.low[-1])) / rng_now < min_close_pos
            ):
                return no_trade(self.meta.strategy_id, "COUNTER_TREND_OR_WICK")
            if direction < 0 and (
                c_now > e50_v
                or e20_v > e50_v
                or e50_v >= e50_prev
                or mdi_v <= pdi_v
                or (o_now - c_now) < body_atr_min * a_val
                or (float(ctx.high[-1]) - c_now) / rng_now < min_close_pos
            ):
                return no_trade(self.meta.strategy_id, "COUNTER_TREND_OR_WICK")
            min_sl_atr = 1.50 if self.meta.strategy_id == "STR023_NR7_BREAKOUT_5M_RESEARCH" else 1.45
        if np.isfinite(a_val) and a_val > 0 and risk_dist < min_sl_atr * a_val:
            risk_dist = min_sl_atr * a_val
            stop = entry - direction * risk_dist
        tp = 0.0
        if isinstance(plan, SignalPlan) and plan.absolute_target_price is not None:
            cand_tp = float(plan.absolute_target_price)
            if direction * (cand_tp - entry) <= 0 or abs(cand_tp - entry) < 1.1 * risk_dist:
                tp = entry + direction * max(1.5, float(plan.target_r or 1.6)) * risk_dist
            else:
                tp = cand_tp
        elif plan.target_r is not None:
            tp = entry + direction * max(1.2, float(plan.target_r)) * risk_dist
        hold_bars = max(3, int(plan.hold_ms // 300_000))
        if self.meta.strategy_id in _overlay_ids:
            hold_bars = max(hold_bars, 20)
        return StrategySignal(
            strategy_id=self.meta.strategy_id,
            side=plan.decision,
            confidence=0.75,
            entry_price=entry,
            stop_price=stop,
            take_profit_price=tp,
            hold_bars=hold_bars,
            reason=",".join(plan.reason_codes),
        )


def _build_all_strategies() -> dict[str, StrategyV2]:
    instances: list[StrategyV2] = [
        # ---- 1. Trend (10 strategies covering STR-001..010 + P01) ----
        TSMOMStrategy(),
        EmaCrossStrategy(),
        DonchianTurtleStrategy(),
        LegacyPluginAdapter("STR004_TREND_PULLBACK_5M_RESEARCH", "STR-004", "趋势", ("TREND",)),
        LegacyPluginAdapter("STR005_BREAKOUT_PULLBACK_5M_RESEARCH", "STR-005", "趋势", ("TREND", "SQUEEZE")),
        AdxDiBreakoutStrategy(),
        SupertrendStrategy(),
        LinRegChannelStrategy(),
        MtfResonanceStrategy(),
        SqueezeBreakoutStrategy(),
        LegacyPluginAdapter("P01_DUAL_5M", "P01", "趋势", ("TREND",)),
        # ---- 2. Mean Reversion (6 strategies covering STR-011..017) ----
        LegacyPluginAdapter("STR011_RANGE_5M_RESEARCH", "STR-011", "均值回归", ("RANGE",)),
        RsiReversalStrategy(),
        VwapReversionStrategy(),
        ZScoreReversionStrategy(),
        RangeEdgeReversalStrategy(),
        LegacyPluginAdapter("STR017_FALSE_BREAK_15M_RESEARCH", "STR-017", "均值回归", ("TRANSITION", "RANGE")),
        # ---- 3. Price Action (6 strategies covering STR-021..030) ----
        PinBarSRStrategy(),
        EngulfingStructStrategy(),
        LegacyPluginAdapter("STR023_NR7_BREAKOUT_5M_RESEARCH", "STR-023", "价格行为", ("SQUEEZE", "TRANSITION")),
        DoubleTopBottomStrategy(),
        FlagTriangleStrategy(),
        SweepFvgStrategy(),
        # ---- 4. Chan Theory / 缠论 (3 strategies: 1BS, 2BS, 3BS) ----
        ChanFirstBSStrategy(),
        ChanSecondBSStrategy(),
        ChanThirdBSStrategy(),
        # ---- 5. Cross-Sectional & Multi-Factor (3 strategies) ----
        CrossSectionalMomentumStrategy(),
        CrossSectionalReversalStrategy(),
        LegacyPluginAdapter("STR036_SHORT_HORIZON_5M_RESEARCH", "STR-036", "横截面", ("TREND", "RANGE", "TRANSITION")),
        # ---- 6. Crypto Perpetual Derivatives (2 strategies) ----
        FundingExtremeReversalStrategy(),
        DeleverageReboundStrategy(),
    ]
    return {s.meta.strategy_id: s for s in instances}


ALL_STRATEGIES_V2: dict[str, StrategyV2] = _build_all_strategies()


def fast_strategies_v2() -> list[StrategyV2]:
    """Return strategies runnable on standard <=200 bar live windows (excludes 6048-bar P01 & 15m STR017 unless provided)."""
    return [s for s in ALL_STRATEGIES_V2.values() if s.meta.timeframe == "5m" and s.meta.min_bars <= 200]
