"""Compare frozen targets with conservative fresh cost reserves, not forecasts."""

from decimal import Decimal


def cost_observation_allowed(reason, venue, config):
    """Explicit research policy; never waive loss sizing or missing cost data."""
    return (
        reason == "FROZEN_TARGET_BELOW_COST_RESERVE"
        and venue in {"OKX_DEMO", "LOCAL_PAPER"}
        and config.get("enabled") is True
        and venue in config.get("venues", [])
    )


def reward_rejection(plan, risk):
    multiple = getattr(plan, "minimum_cost_multiple", None)
    if multiple is None:
        return None
    direction = Decimal(1) if plan.decision == "LONG" else Decimal(-1)
    distance = abs(risk.entry_limit - risk.stop_price)
    target = getattr(plan, "absolute_target_price", None)
    if target is None:
        target = risk.entry_limit + direction * plan.target_r * distance
    reward = direction * (target - risk.entry_limit) * risk.contract_size
    if distance == 0 or reward < plan.minimum_target_r * distance * risk.contract_size:
        return "FROZEN_TARGET_RISK_RATIO_NOT_MET"
    reserve = (
        (risk.entry_limit + target) * risk.contract_size * risk.taker_fee
        + 2 * risk.entry_limit * risk.contract_size * risk.exit_slippage_bps / 10000
        + risk.estimated_funding_loss_per_contract
    )
    return "FROZEN_TARGET_BELOW_COST_RESERVE" if reward < multiple * reserve else None
