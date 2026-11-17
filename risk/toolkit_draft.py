"""Conservative local sizing illustration, never an executable order or risk approval."""

from decimal import Decimal, InvalidOperation


def preview(values: dict[str, str]) -> dict[str, str]:
    try:
        fields = ("equity", "risk", "entry", "stop", "leverage", "cost_bps", "take_profit")
        v = {key: Decimal(values[key]) for key in fields}
    except (KeyError, InvalidOperation):
        raise ValueError("请填写完整的数字参数。") from None
    if any(not x.is_finite() or x <= 0 for x in v.values()):
        raise ValueError("参数必须是有限正数，不能填写NaN、无穷大或零。")
    if any(x < Decimal("1e-12") or x > Decimal("1e18") for x in v.values()):
        raise ValueError("参数超出支持的估算范围（1e-12至1e18）。")
    if not 0 < v["risk"] <= 1:
        raise ValueError("单笔风险必须大于0且不超过账户权益的1%。")
    if not 1 <= v["leverage"] <= 100:
        raise ValueError("杠杆范围为1至100倍。")
    side = values.get("side")
    if side not in {"long", "short"}:
        raise ValueError("请选择做多或做空。")
    entry, stop, tp = v["entry"], v["stop"], v["take_profit"]
    if not (stop < entry < tp if side == "long" else tp < entry < stop):
        raise ValueError("做多应止损 < 入场 < 止盈；做空应止盈 < 入场 < 止损。")
    loss = v["equity"] * v["risk"] / 100
    distance = abs(entry - stop) / entry
    cost = v["cost_bps"] / 10000
    notional = min(loss / (distance + cost), v["equity"] * v["leverage"])
    return {
        "risk_budget": f"{loss:.4f}",
        "notional_cap": f"{notional:.4f}",
        "margin_estimate": f"{notional / v['leverage']:.4f}",
        "cost_reserve": f"{notional * cost:.4f}",
        "estimated_loss": f"{notional * (distance + cost):.4f}",
        "stop_percent": f"{distance * 100:.3f}",
        "reward_risk": f"{abs(tp - entry) / abs(entry - stop):.2f}",
        "execution": "BLOCKED_PREVIEW_ONLY",
    }
