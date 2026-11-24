"""Validation plugin adapter for the v2 29-strategy dynamic adaptive selector (ADAPTIVE_V2_5M)."""

from __future__ import annotations

from decimal import Decimal

from strategies_v2.base import MarketContext
from trader.adaptive_selector import select_for_coin
from validation_core.contracts import Bar, digest
from validation_core.plugins import PluginSpec, StrategyContext
from validation_core.signal_plan import SignalPlan

STEP = 300_000
PARAMETERS = {
    "top_k": 0,  # 0 = dynamic adaptive count (0..8)
    "lookback_bars": 240,
    "holding_bars": 36,
    "cooldown_bars": 6,
    "minimum_cost_multiple": "2.0",
    "side_policy": "AUTO",
}


class AdaptiveV2Plugin:
    spec = PluginSpec("ADAPTIVE_V2_5M", "2.0.0", STEP, 120, True, ("IMMEDIATE",))

    def analyze(self, history: tuple[Bar, ...], context: StrategyContext) -> SignalPlan:
        p, m = context.parameters, context.manifest
        expected = dict(PARAMETERS)
        expected["side_policy"] = p.get("side_policy")
        if dict(p) != expected or p.get("side_policy") not in {"AUTO", "LONG", "SHORT"}:
            raise ValueError("Freeze the exact ADAPTIVE_V2_5M parameters")
        if len(history) < self.spec.minimum_history_bars:
            raise ValueError("Adaptive v2 warmup missing")

        def make(
            reason: str,
            side: str = "NO_TRADE",
            entry: Decimal | None = None,
            stop: Decimal | None = None,
            target: Decimal | None = None,
            target_r: Decimal | None = None,
            hold_bars: int | None = None,
        ) -> SignalPlan:
            active = side != "NO_TRADE"
            hb = hold_bars if hold_bars is not None else int(p["holding_bars"])
            tr = target_r if (active and target_r is not None) else (Decimal("2.0") if active else None)
            return SignalPlan(
                case_id=f"{m.run_id}:ADAPTIVE_V2",
                manifest_hash=digest(m),
                strategy_id=self.spec.strategy_id,
                strategy_version=self.spec.strategy_version,
                parameter_set_id=context.parameter_set_id,
                known_at_ms=m.decision_at_ms,
                mode="IMMEDIATE",
                decision=side,
                reason_codes=(reason, "ADAPTIVE_V2_29_SELECTOR"),
                valid_until_ms=m.decision_at_ms + STEP,
                hold_ms=max(3, hb) * STEP,
                entry_limit=entry,
                stop_price=stop,
                stop_reference="MARK",
                target_r=tr,
                trigger=None,
                trigger_price=None,
                absolute_target_price=target,
                minimum_target_r=str(tr) if tr is not None else "1.5",
                minimum_cost_multiple=str(p["minimum_cost_multiple"]),
                signal_exit=None,
            )

        if (
            context.last_exit_at_ms is not None
            and m.decision_at_ms - context.last_exit_at_ms < int(p["cooldown_bars"]) * STEP
        ):
            return make("COOLDOWN_ACTIVE")

        # Keep recent window bounded for fast rolling backtest
        window = history[-max(260, int(p["lookback_bars"]) + 60) :]
        ctx = MarketContext.from_bars(m.symbol, window, funding_rate=0.0)
        lookback = min(int(p["lookback_bars"]), max(80, ctx.n - 20))
        report = select_for_coin(ctx, top_k=int(p["top_k"]), lookback_bars=lookback)
        sig = report.consensus_signal
        if sig is None or sig.side not in {"LONG", "SHORT"}:
            return make("NO_CONSENSUS")
        if p["side_policy"] in {"LONG", "SHORT"} and sig.side != p["side_policy"]:
            return make("SIDE_POLICY_FILTERED")

        entry = Decimal(f"{sig.entry_price:.8f}")
        stop = Decimal(f"{sig.stop_price:.8f}")
        risk = abs(entry - stop)
        if entry <= 0 or stop <= 0 or risk <= 0:
            return make("INVALID_STOP")
        if sig.side == "LONG" and stop >= entry:
            return make("INVALID_STOP")
        if sig.side == "SHORT" and stop <= entry:
            return make("INVALID_STOP")

        target: Decimal | None = None
        target_r = Decimal("2.0")
        if sig.take_profit_price and sig.take_profit_price > 0:
            tp_dec = Decimal(f"{sig.take_profit_price:.8f}")
            valid_tp = (tp_dec > entry) if sig.side == "LONG" else (tp_dec < entry)
            if valid_tp:
                target = tp_dec
                raw_r = abs(tp_dec - entry) / risk
                target_r = max(Decimal("1.0"), min(Decimal("6.0"), raw_r.quantize(Decimal("0.01"))))

        return make(
            f"ADAPTIVE_{report.profile.primary_regime}",
            side=sig.side,
            entry=entry,
            stop=stop,
            target=target,
            target_r=target_r,
            hold_bars=sig.hold_bars,
        )
