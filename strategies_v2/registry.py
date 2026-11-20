"""Unified registry of all 31 executable strategies (24 new v2 + 7 audited legacy)."""

from __future__ import annotations

from decimal import Decimal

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
        if not bars:
            # Synthesize Bar tuple from arrays for fast walk-forward evaluation on 5m
            if self._entry.timeframe != "5m" or ctx.n < self.meta.min_bars:
                return no_trade(self.meta.strategy_id, "WARMUP")
            step = self._entry.interval_ms
            start_i = max(0, ctx.n - max(self.meta.min_bars + 10, 90))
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
            bars = tuple(built)

        clean = _trim_contiguous(bars, self._entry.interval_ms)
        if len(clean) < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, f"WARMUP ({len(clean)}/{self.meta.min_bars})")
        try:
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
        tp = 0.0
        if isinstance(plan, SignalPlan) and plan.absolute_target_price is not None:
            tp = float(plan.absolute_target_price)
        elif plan.target_r is not None:
            direction = 1.0 if plan.decision == "LONG" else -1.0
            tp = entry + direction * float(plan.target_r) * abs(entry - stop)
        hold_bars = max(3, int(plan.hold_ms // 300_000))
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
