"""Explicit, immutable research extension; legacy P01 plan hashes stay unchanged."""

from dataclasses import dataclass
from decimal import Decimal

from validation_core.contracts import Bar, FrozenPlan, checked_keys, decimal


@dataclass(frozen=True)
class SignalPlan(FrozenPlan):
    absolute_target_price: Decimal | None = None
    minimum_target_r: Decimal = Decimal("1.2")
    minimum_cost_multiple: Decimal = Decimal("3")
    signal_exit: str | None = None
    entry_cancel_price: Decimal | None = None
    rule_schema_version: str = "0.4.0"

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.rule_schema_version != "0.4.0" or self.signal_exit not in {
            None,
            "ADX30_BB20_OUTSIDE",
            "MULTIFACTOR_DIRECTION_FLIP",
        }:
            raise ValueError("Unknown signal plan extension")
        for name in (
            "absolute_target_price",
            "minimum_target_r",
            "minimum_cost_multiple",
            "entry_cancel_price",
        ):
            value = getattr(self, name)
            if value is None and name in {"minimum_target_r", "minimum_cost_multiple"}:
                raise ValueError("Signal reward and cost gates are required")
            if value is not None:
                value = decimal(value)
                if value <= 0:
                    raise ValueError("Signal plan prices and limits must be positive")
                object.__setattr__(self, name, value)
        if self.decision != "NO_TRADE" and self.absolute_target_price is not None:
            direction = 1 if self.decision == "LONG" else -1
            if direction * (self.absolute_target_price - self.entry_limit) <= 0:
                raise ValueError("Absolute target is not on the profit side")

    @classmethod
    def from_dict(cls, data):
        checked_keys(cls, data)
        return cls(**data)


def bands(history: tuple[Bar, ...]) -> tuple[Decimal, Decimal, Decimal]:
    if len(history) < 20:
        raise ValueError("Bollinger warmup is missing")
    mean = sum(b.close for b in history[-20:]) / 20
    variance = sum((b.close - mean) ** 2 for b in history[-20:]) / 20
    width = 2 * variance.sqrt()
    return mean, mean - width, mean + width


def exit_signal_met(plan: SignalPlan, history: tuple[Bar, ...]) -> bool:
    if plan.signal_exit is None:
        return False
    if plan.signal_exit == "MULTIFACTOR_DIRECTION_FLIP":
        from validation_strategies.multifactor import factor_observations

        factors = factor_observations(history)
        if factors is None:
            raise ValueError("Multifactor exit inputs unavailable")
        direction = 1 if plan.decision == "LONG" else -1
        return direction * factors["score"] <= 0
    from validation_strategies.p01 import atr_adx

    _, adx = atr_adx(history)
    if not adx or adx[-1] is None:
        raise ValueError("ADX exit warmup is missing")
    _, lower, upper = bands(history)
    return adx[-1] >= 30 and (
        history[-1].close < lower if plan.decision == "LONG" else history[-1].close > upper
    )
