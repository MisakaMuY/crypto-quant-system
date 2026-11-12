"""Whitelisted resume diagnostics; arbitrary exception text never leaves the process."""

from collections import Counter
from decimal import Decimal


class DailyLossLimit(ValueError):
    def __init__(self, fraction: Decimal):
        super().__init__("Daily loss limit still exceeded")
        self.fraction = str(fraction)


class UnclassifiedCashflow(ValueError):
    def __init__(self, rows):
        super().__init__("Unclassified account cashflow")
        self.bill_types = dict(
            Counter(
                r["type"]
                for r in rows
                if isinstance(r.get("type"), str) and r["type"].isdigit() and len(r["type"]) <= 4
            )
        )


CHECKS = {
    "Execution journal busy": (
        "EXECUTION_JOURNAL_BUSY",
        "后台正在核对或管理订单，执行账本暂被占用，本次未执行恢复检查",
        "等待当前操作结束后再检查；不要反复启动服务或并发恢复",
    ),
    "RESUME_CHECK_FAILED": (
        "RESUME_CHECK_FAILED",
        "检查程序返回了未分类异常，尚不能判断是哪项恢复条件失败",
        "提交此检查结果供排查，不要重复点击恢复",
    ),
    "RESUME_PROCESS_START_FAILED": (
        "RESUME_PROCESS_START_FAILED",
        "恢复检查程序未能启动，尚未执行账户检查",
        "检查桌面程序的Python启动路径和运行目录",
    ),
    "RESUME_PROCESS_EXITED": (
        "RESUME_PROCESS_EXITED",
        "检查进程异常结束，没有返回有效结果",
        "核对进程退出记录；恢复结果未知，以后台实时状态为准",
    ),
    "RESUME_PROCESS_TIMEOUT": (
        "RESUME_PROCESS_TIMEOUT",
        "检查超过等待时限，恢复结果未确认",
        "核对后台状态并请求排查，不自动重试恢复",
    ),
    "RESUME_REPORT_INVALID": (
        "RESUME_REPORT_INVALID",
        "检查进程返回的数据格式不正确，无法读取具体条件",
        "提交结果传输问题供排查，不把它当成策略不交易",
    ),
    "DEMO_SESSION_MISSING": (
        "DEMO_SESSION_MISSING",
        "尚无可核验的欧易模拟会话",
        "读取所选模拟账户，再检查启动条件",
    ),
    "Account reconciliation incomplete": (
        "ACCOUNT_RECONCILIATION_INCOMPLETE",
        "账户账单或结算字段缺失、重复或范围不一致",
        "补齐原始记录后重新核对，不把余额变化直接当成盈亏",
    ),
    "Account cashflow settlement mismatch": (
        "ACCOUNT_CASHFLOW_MISMATCH",
        "钱包及逐仓保证金流水与完整平仓盈亏尚未对齐",
        "核对保证金、手续费、资金费和强平罚金；若账户仍在变动请重试",
    ),
    "Overnight account baseline unknown": (
        "OVERNIGHT_BASELINE_UNKNOWN",
        "存在跨越日初的历史仓位，尚缺日初权益估值证据",
        "补齐日初估值；不能把整笔跨日盈亏直接当成本日盈亏",
    ),
    "Account position history incomplete": (
        "POSITION_HISTORY_INCOMPLETE",
        "账户历史仓位分页覆盖不完整",
        "补齐分页后重新核对连续亏损和日内风险",
    ),
    "Verified daily baseline changed; external cashflow review required": (
        "DAILY_BASELINE_CHANGED",
        "当日权益基线与已有记录不一致",
        "核对外部资金流与旧基线，保留原记录，不能直接覆盖",
    ),
    "Manual resume requires confirmed flat account": (
        "ACCOUNT_NOT_CONFIRMED_FLAT",
        "交易所账户尚未确认同时无持仓、无挂单",
        "读取账户持仓和挂单核对；不会自动处理你要求保留的手动仓位",
    ),
    "Attempted order unresolved": (
        "ORDER_UNRESOLVED",
        "此前尝试提交的订单状态仍未核清",
        "先核对该订单的成交、撤销和剩余数量",
    ),
    "Daily loss limit still exceeded": (
        "DAILY_LOSS_LIMIT",
        "当日亏损仍达到或超过3%，或亏损数据未知",
        "保留熔断，先核对当日权益基线与完整账单",
    ),
    "Fresh verified daily baseline required": (
        "DAILY_BASELINE_UNVERIFIED",
        "缺少当日有效且已核验的权益基线",
        "先核验当日权益与资金流，不能直接重置基线",
    ),
    "Daily bills coverage incomplete": (
        "DAILY_BILLS_INCOMPLETE",
        "当日账单覆盖不完整",
        "补齐分页账单与费用记录后再核对",
    ),
    "Account balance incomplete": (
        "BALANCE_INCOMPLETE",
        "账户余额或权益数据不完整",
        "重新读取所选模拟账户的余额与权益",
    ),
    "Unclassified account cashflow": (
        "CASHFLOW_UNCLASSIFIED",
        "存在尚未分类的账户资金流",
        "核对充值、划转、费用与结算分类",
    ),
    "Prior account settlement unknown": (
        "SETTLEMENT_UNKNOWN",
        "此前账户结算结果尚未核清",
        "补齐结算和费用记录，保留暂停",
    ),
    "Paper position still open": (
        "PAPER_POSITION_OPEN",
        "本地模拟仍有未结束仓位",
        "等待程序按原规则管理结束，不强行平仓",
    ),
    "Paper portfolio still has exposure": (
        "PAPER_POSITION_OPEN",
        "本地模拟组合仍有未结束仓位",
        "等待程序按原规则管理结束，不强行平仓",
    ),
    "Circuit has not been initialized": (
        "CIRCUIT_UNINITIALIZED",
        "熔断检查尚未建立有效记录",
        "先核验账户权益、费用与当日风险记录",
    ),
    "Local paper session required; OKX execution disabled": (
        "LOCAL_SESSION_MISSING",
        "没有可恢复的本地模拟会话",
        "先确认本地模拟服务和历史记录",
    ),
    "ACCOUNT_MODE_NOT_SUPPORTED": (
        "ACCOUNT_MODE_NOT_SUPPORTED",
        "模拟账户模式不符合执行要求",
        "核对是否为合约模式和单向持仓",
    ),
    "EXCHANGE_READ_UNKNOWN": (
        "EXCHANGE_READ_UNKNOWN",
        "交易所读取失败或超时，检查未完成",
        "稍后重新读取账户，不据此认定账户为空",
    ),
}


def resume_failure(error: Exception) -> dict:
    match = CHECKS.get(str(error))
    if match:
        code, message, action = match
    else:
        code = "RESUME_CHECK_FAILED"
        message = "恢复检查发生未分类异常，具体条件尚未核实"
        action = "保留暂停并请求排查；不能据此判断是亏损、持仓还是账户模式问题"
    report = {
        "ok": False,
        "reason": code,
        "message": message,
        "action": action,
        "error_type": type(error).__name__,
    }
    if isinstance(error, UnclassifiedCashflow):
        report["unclassified_bill_types"] = error.bill_types
    if isinstance(error, DailyLossLimit):
        report["daily_loss_fraction"] = error.fraction
    return report


def resume_message(report: dict) -> str:
    if report.get("ok") is True:
        mode = (
            "本次模拟测试忽略日亏/连亏熔断；"
            if report.get("ignore_simulation_circuit") is True
            else ""
        )
        if report.get("preflight_only") is True:
            return (
                mode
                + "启动条件只读检查通过；未解除暂停、未启动交易。可点击开始按钮重新启动并复核。"
            )
        return mode + "恢复检查通过，已请求允许新开仓；最终许可看下方实时状态。"
    matches = {row[0]: row[1:] for row in CHECKS.values()}
    message, action = matches.get(
        report.get("reason"),
        (
            "恢复检查未完成，未取得可核验的具体原因",
            "保留暂停并请求排查，不猜测失败条件",
        ),
    )
    types = report.get("unclassified_bill_types", {})
    labels = {"1": "资金划转账单", "5": "强平类账单", "10": "透支追偿账单"}
    details = (
        "；".join(
            f"{labels[code]} {count} 条"
            for code, count in types.items()
            if code in labels and type(count) is int and 0 < count <= 5000
        )
        if isinstance(types, dict)
        else ""
    )
    if report.get("reason") == "DAILY_LOSS_LIMIT":
        try:
            fraction = Decimal(report.get("daily_loss_fraction", "NaN"))
            if fraction.is_finite() and 0 <= fraction <= 1:
                details = f"已核验当日亏损 {fraction * 100:.4f}%，熔断线 3%"
        except (ArithmeticError, TypeError, ValueError):
            pass
    return (
        f"恢复未通过：{message}。"
        + (f"其中：{details}。" if details else "")
        + f"下一步：{action}。"
    )
