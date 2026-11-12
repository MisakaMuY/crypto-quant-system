"""读取一次运行的 JSON 产物（合同 v0.3 + LocalDataReceipt），整理成界面要显示的摘要。"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

RESULT_FILES = ("RunManifest.json", "FrozenPlan.json", "ReplayResult.json", "LocalDataReceipt.json")


@dataclass(frozen=True)
class Scenario:
    slippage_bps: str
    status: str
    modeled_return: str | None
    net_return: str | None


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    path: Path
    symbol: str
    decision_at: datetime
    split: str
    generation: int
    strategy: str
    decision: str
    plan_reasons: list[str]
    status: str
    replay_reasons: list[str]
    initial_equity: str
    modeled_return: str | None
    net_return: str | None
    modeled_pnl: str | None
    net_pnl: str | None
    cost_complete: bool
    ledger_events: int
    scenarios: list[Scenario] = field(default_factory=list)
    requested_bars: dict = field(default_factory=dict)
    present_bars: dict = field(default_factory=dict)
    limitations: list[str] = field(default_factory=list)
    # 杠杆研究模型（v0.4 起）；旧运行没有这些字段，读出来是 None
    sizing_mode: str | None = None
    notional: str | None = None
    margin: str | None = None
    effective_leverage: str | None = None
    liquidation_price: str | None = None
    risk_amount: str | None = None
    r_multiple: str | None = None


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_summary(run_dir: Path) -> RunSummary | None:
    """结果不完整（例如运行失败）时返回 None。"""
    results = run_dir / "results"
    if not all((results / name).exists() for name in RESULT_FILES):
        return None
    manifest = _read(results / "RunManifest.json")
    plan = _read(results / "FrozenPlan.json")
    replay = _read(results / "ReplayResult.json")
    quality = _read(results / "LocalDataReceipt.json").get("quality", {})
    return RunSummary(
        run_id=manifest["run_id"],
        path=run_dir,
        symbol=manifest["symbol"],
        decision_at=datetime.fromtimestamp(manifest["decision_at_ms"] / 1000, UTC),
        split=manifest["split"],
        generation=manifest["generation"],
        strategy=f"{plan['strategy_id']} v{plan['strategy_version']}",
        decision=plan["decision"],
        plan_reasons=list(plan["reason_codes"]),
        status=replay["status"],
        replay_reasons=list(replay["reason_codes"]),
        initial_equity=replay["initial_equity"],
        modeled_return=replay["modeled_return"],
        net_return=replay["net_return"],
        modeled_pnl=replay["modeled_pnl"],
        net_pnl=replay["net_pnl"],
        cost_complete=bool(replay["cost_complete"]),
        ledger_events=len(replay["ledger"]),
        scenarios=[
            Scenario(s["slippage_bps"], s["status"], s["modeled_return"], s["net_return"])
            for s in replay["slippage_sensitivity"]
        ],
        requested_bars=quality.get("requested_bars", {}),
        present_bars=quality.get("present_bars", {}),
        limitations=list(quality.get("limitations", [])),
        **{
            key: replay.get(key)
            for key in (
                "sizing_mode",
                "notional",
                "margin",
                "effective_leverage",
                "liquidation_price",
                "risk_amount",
                "r_multiple",
            )
        },  # fmt: skip
    )


def list_runs(root: Path) -> list[Path]:
    """有完整结果的运行目录，最新的在前。"""
    if not root.exists():
        return []
    runs = [p for p in root.iterdir() if (p / "results" / "ReplayResult.json").exists()]
    return sorted(runs, key=lambda p: (p / "results" / "ReplayResult.json").stat().st_mtime,
                  reverse=True)  # fmt: skip


# 常见代码的中文说明；没收录的代码原样显示，不猜含义
CODE_NOTES = {
    "NO_TRADE": "不交易",
    "TREND_GATE_NOT_PASSED": "趋势过滤未通过",
    "OHLC_MODEL_NOT_LIVE_EXECUTION": "按 K 线模型估算，不等于实盘成交",
    "HISTORICAL_BAR_AVAILABILITY_ASSUMED_AT_CLOSE": "假设 K 线收盘即可知，未测真实延迟",
    "UPSTREAM_FLOAT64_PRECISION_NOT_RECOVERABLE": "上游数据为 float64，原始精度无法恢复",
    "RAW_ARCHIVE_PROVENANCE_NOT_EXPOSED_BY_DATA_API": "数据接口未提供原始文件来源证明",
    "FUNDING_COVERAGE_UNCONFIRMED": "资金费覆盖范围未确认",
    "FUNDING_SETTLEMENT_MARK_UNAVAILABLE": "缺少资金费结算价",
    "EXCHANGE_RULES_UNVERIFIED_CONFIG_IS_RESEARCH_ASSUMPTION": "交易规则未核实，配置只是研究假设",
    "NO_STRATEGY_ADMISSION": "不构成策略准入",
    "TARGET_VENUE_DIFFERS_FROM_HISTORICAL_DATA": "目标交易所（欧易）与历史数据来源（币安）不同",
    "FEE_VENUE_UNVERIFIED": "手续费来源未核实",
    "STOP_BEYOND_LIQUIDATION": "止损在强平价之外，按风控红线不开仓",
    "LIQUIDATED": "跳空穿过强平价，逐仓保证金亏完",
    "LIQUIDATION_FEE_NOT_MODELED": "强平手续费未单独建模",
    "STOP": "止损",
    "STOP_GAP": "跳空越过止损，按开盘价成交",
    "TARGET": "达到目标（2R）",
    "TIME_EXIT": "到达最长持有时间",
    "STRUCTURE_FAILED": "结构失效离场",
    "NO_FOLLOW_THROUGH": "长时间没有走出 1R，离场",
    "ENTRY_EXPIRED": "截止时间前没有入场",
    "INVALIDATED_BEFORE_TRIGGER": "触发前已失效",
    "MIN_NOTIONAL_SKIP": "仓位低于最小下单金额",
    # 策略在判断时刻给出的理由
    "RELATIVE_VOLUME_NOT_CONFIRMED": "成交量未达到本批冻结阈值",
    "BAND_REENTRY_NOT_CONFIRMED": "尚未出现布林带越界后的回归确认",
    "REPARAMETERIZED_5M_HYPOTHESIS": "5分钟均值回归研究模型",
    "FIXED_WEIGHT_RESEARCH_HYPOTHESIS": "固定权重多因子研究模型",
    "MULTIFACTOR_DIRECTION_CONFIRMED": "趋势与短期动量同向，组合条件已满足",
    "MULTIFACTOR_DIRECTION_NOT_CONFIRMED": "趋势与短期动量尚未同向，或组合分数不足",
    "MULTIFACTOR_ACTIVITY_NOT_CONFIRMED": "当前成交活跃度不足，或成交量基线缺失",
    "MULTIFACTOR_VOLATILITY_OUTSIDE_RESEARCH_RANGE": "当前波动超出模型研究区间",
    "MULTIFACTOR_REWARD_BELOW_MODELED_COST": "冻结目标空间不足以覆盖模型费用预留",
    "MULTIFACTOR_ATR_UNAVAILABLE": "计算波动尺度所需数据不足",
    "FROZEN_TARGET_BELOW_COST_RESERVE": "目标空间不足以覆盖当前手续费、滑点与资金费预留",
    "FROZEN_TARGET_RISK_RATIO_NOT_MET": "冻结目标未达到模型要求的风险收益比",
    "ENTRY_NOT_FILLED": "入场订单未成交，尚未形成持仓",
    "FROZEN_CONDITIONAL_PLAN_ARMED": "条件计划已准备，等待价格触发",
    "RVOL_BASELINE_UNAVAILABLE": "成交量基准数据不全",
    "ATR_UNAVAILABLE": "波动率数据不足",
    "BREAKOUT_NOT_CONFIRMED": "价格没有突破通道",
    "BREAKOUT_OVEREXTENDED": "突破得太远或这根 K 线太长，不追",
    "CONDITION_ALREADY_PASSED_AT_T": "判断时价格已经越过触发价，不追",
    "SETUP_TOO_FAR_FROM_TRIGGER": "离触发价太远",
    "SIDE_POLICY_NOT_PASSED": "方向不在允许范围内",
    "COOLDOWN_ACTIVE": "刚平仓，冷却中",
    "INVALID_PRICE_LEVEL": "价格水平无效",
    "CHANNEL_VOLUME_BREAKOUT": "放量突破通道",
    "FROZEN_CHANNEL_BREAKOUT_SETUP": "定好突破触发价，等待触发",
    "SCAN_NO_SIGNAL": "盯盘期间一直没出现信号",
    # 回放中的结果
    "HOLDING_CAP": "到达最长持有时间",
    "ENTRY_LIMIT_EXCEEDED": "开盘价超过入场限价，不追",
    "ENTRY_BEYOND_STOP": "开盘已越过止损，不开仓",
    "ENTRY_REFERENCE_BEYOND_STOP": "标记价格已越过止损，不开仓",
    "COST_OR_TARGET_REJECTED": "目标太近，扣掉成本不划算",
    "MIN_QUANTITY_SKIP": "仓位低于最小数量",
    "DATA_GAP_OR_ORDER_ERROR": "行情数据有缺口",
    "MARK_BAR_MISSING": "标记价格数据缺失",
    "MARK_SOURCE_MISSING": "没有标记价格数据",
    "INSUFFICIENT_FUTURE_OR_EXIT_QUOTE": "后续行情不够，结果未定",
    "PATH_UNCERTAIN_STOP_FIRST": "同一根 K 线里止损和目标都碰到，保守算止损",
    "FUNDING_ORDER_UNCERTAIN": "资金费时点和进出场重叠，顺序不确定",
}


def position_text(s: "RunSummary") -> str:
    """开仓时的名义仓位、保证金、实际杠杆和强平价；没开仓就如实说没开仓。"""
    if s.notional is None:
        return "未开仓"
    lev = Decimal(s.effective_leverage)
    return (
        f"名义 {Decimal(s.notional):.2f} USDT · 保证金 {Decimal(s.margin):.2f} USDT · "
        f"实际杠杆 {lev:.2f} 倍 · 强平价 {Decimal(s.liquidation_price):.6g}"
    )


def r_text(s: "RunSummary") -> str:
    """R 倍数 = 模型盈亏 / 开仓时的止损风险；未平仓或未开仓不计算。"""
    if s.r_multiple is None:
        return "不计算（未完成一笔交易）"
    return f"{Decimal(s.r_multiple):+.2f} R（1R = {Decimal(s.risk_amount):.2f} USDT）"


def explain(code: str) -> str:
    note = CODE_NOTES.get(code)
    return f"{note}（{code}）" if note else code


def bar_counts(s: RunSummary) -> str:
    """历史对应 requested.history；成交价 / 标记价格的评估流都对应 requested.future。"""
    names = {
        "history": ("历史", "history"),
        "trade": ("成交价", "future"),
        "mark": ("标记价格", "future"),
    }
    parts = []
    for key, present in s.present_bars.items():
        label, req_key = names.get(key, (key, key))
        parts.append(f"{label} {s.requested_bars.get(req_key, '?')} / {present}")
    return "；".join(parts)


# 这些状态下收益为 null 是因为评估窗口数据不够，而不是成本问题
DATA_SHORT_STATUSES = ("CENSORED", "INCOMPLETE_DATA")
NULL_GENERIC = "不计算（见回放状态与说明）"


def null_note(status: str, cost_complete: bool | None = None) -> str:
    """null 的显示文案：按回放状态说明原因；判断不了就指向回放说明，不猜。"""
    if status in DATA_SHORT_STATUSES:
        return "不计算（数据不足或截尾）"
    if cost_complete is False:
        return "不计算（成本不完整）"
    return NULL_GENERIC


def fmt_ratio(value: str | None, null: str = NULL_GENERIC) -> str:
    """比例转百分数；null 明确显示"不计算"，绝不显示成 0。"""
    if value is None:
        return null
    return f"{Decimal(value) * 100:.2f}%"


def fmt_usdt(value: str | None, null: str = NULL_GENERIC) -> str:
    if value is None:
        return null
    return f"{Decimal(value):+.4f} USDT"
