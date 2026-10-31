"""P01 v1.1 H1: one closed confirmation bar, then next-bar entry.

The breakout's channel, stop and failure levels remain frozen. Confirmation needs
only to close outside that channel; it does not require a second volume spike.
"""

from dataclasses import replace
from decimal import Decimal

from validation_core.contracts import FrozenPlan, decimal, digest
from validation_core.plugins import PluginSpec, StrategyContext
from validation_strategies.p01 import atr_adx
from validation_strategies.p01_dual import STEP, P01DualPlugin, validate_parameters


class P01ConfirmPlugin:
    spec = PluginSpec("P01_DUAL_CONFIRM_5M", "1.1.0", STEP, 21 * 288 + 1, True, ("IMMEDIATE",))

    def analyze(self, history, context: StrategyContext) -> FrozenPlan:
        p, m = context.parameters, context.manifest
        validate_parameters(p)
        if p["mode"] != "IMMEDIATE":
            raise ValueError("H1 supports IMMEDIATE or batch SCAN, not CONDITIONAL")
        if len(history) < self.spec.minimum_history_bars:
            raise ValueError("H1 requires 21 days plus one closed confirmation bar")
        current, breakout = history[-1], history[-2]
        if current.end_ms != m.decision_at_ms or breakout.end_ms != current.start_ms:
            raise ValueError("H1 requires contiguous closed bars ending at decision time")
        prior_manifest = replace(m, decision_at_ms=breakout.end_ms)
        prior_context = replace(context, manifest=prior_manifest, last_exit_at_ms=None)
        base = P01DualPlugin().analyze(history[:-1], prior_context)
        plan = replace(
            base,
            case_id=f"{m.run_id}:P01_H1",
            manifest_hash=digest(m),
            strategy_id=self.spec.strategy_id,
            strategy_version=self.spec.strategy_version,
            known_at_ms=m.decision_at_ms,
            valid_until_ms=m.decision_at_ms + p["entry_deadline_ms"],
        )
        if m.evaluation_end_ms < plan.valid_until_ms + p["hold_ms"]:
            raise ValueError("H1 needs the full post-confirmation entry and holding horizon")

        def no_trade(reason):
            return replace(
                plan,
                decision="NO_TRADE",
                reason_codes=(reason,),
                entry_limit=None,
                stop_price=None,
                target_r=None,
                failure_close_price=None,
                stagnation_ms=None,
                stagnation_min_r=None,
            )

        if context.last_exit_at_ms is not None and (
            m.decision_at_ms - context.last_exit_at_ms < p["cooldown_ms"]
        ):
            return no_trade("COOLDOWN_ACTIVE")
        if base.decision == "NO_TRADE":
            return plan
        direction = Decimal(1) if base.decision == "LONG" else Decimal(-1)
        boundary = (
            max(x.high for x in history[-22:-2])
            if base.decision == "LONG"
            else min(x.low for x in history[-22:-2])
        )
        if direction * (current.close - boundary) <= 0:
            return no_trade("H1_CONFIRMATION_FAILED")
        a = atr_adx(history[:-1])[0][-2]  # ATR frozen before the breakout bar
        entry = current.close + direction * decimal(p["entry_limit_buffer_atr"]) * a
        if entry <= 0 or direction * (entry - base.stop_price) <= 0:
            return no_trade("INVALID_PRICE_LEVEL")
        return replace(plan, entry_limit=entry, reason_codes=("H1_ONE_BAR_CONFIRMED",))
