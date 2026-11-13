"""Concise presentation of existing observations; no execution authority."""

from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QVBoxLayout

NAMES = {
    "P01_DUAL_5M": "趋势突破",
    "STR004_TREND_PULLBACK_5M_RESEARCH": "趋势回踩",
    "STR005_BREAKOUT_PULLBACK_5M_RESEARCH": "突破回踩",
    "STR011_RANGE_5M_RESEARCH": "区间回归",
    "STR017_FALSE_BREAK_15M_RESEARCH": "假突破反转",
    "STR023_NR7_BREAKOUT_5M_RESEARCH": "NR7突破",
    "STR036_SHORT_HORIZON_5M_RESEARCH": "多因子",
}


class TradeOverview(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("Card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        self.state = QLabel("尚未运行")
        self.state.setObjectName("CardTitle")
        self.reason = QLabel("启动后在这里显示开仓许可与具体阻塞。")
        self.reason.setWordWrap(True)
        layout.addWidget(self.state)
        layout.addWidget(self.reason)
        grid = QGridLayout()
        self.values = []
        for index, title in enumerate(("当前资金", "盈亏", "运行参数")):
            label = QLabel(title)
            label.setObjectName("PageDesc")
            value = QLabel("—")
            value.setWordWrap(True)
            grid.addWidget(label, 0, index)
            grid.addWidget(value, 1, index)
            grid.setColumnStretch(index, 1)
            self.values.append(value)
        layout.addLayout(grid)
        self.models = QLabel("策略：等待运行记录")
        self.models.setWordWrap(True)
        self.models.setObjectName("PageDesc")
        layout.addWidget(self.models)

    def update_view(self, snapshot, *, active, balance, pnl, resume):
        if not active:
            state, reason = "未运行 / 状态已过期", "当前记录不代表后台正在运行。"
        elif snapshot.get("stop_requested"):
            state, reason = "正在停止", "停止新开仓，已有仓位继续按原规则管理。"
        elif snapshot.get("pause_requested"):
            state, reason = "开仓已暂停", "已有仓位继续管理；需先通过恢复检查。"
        elif snapshot.get("controller_state") == "HALTED_WITH_EXPOSURE":
            state, reason = (
                "持仓/订单核对异常",
                "后台仍运行，但存在未确认的仓位或退出订单；当前不能继续开仓。",
            )
        elif snapshot.get("controller_state") == "HALTED":
            state, reason = "交易已暂停", "后台仍运行，交易状态需核对；服务运行不等于交易已恢复。"
        elif snapshot.get("controller_state") in {"ENTRY_PENDING", "EXIT_PENDING", "RECONCILE"}:
            state, reason = "订单核对中", "正在确认原订单状态；不会重复发送同一笔交易。"
        elif snapshot.get("blockers"):
            state, reason = (
                "存在开仓阻塞",
                "、".join(
                    {
                        "USER_PAUSED_NEW_ENTRIES": "新开仓暂停",
                        "ACCOUNT_MODE_NOT_SUPPORTED": "账户模式不兼容",
                        "NO_ADMITTED_STRATEGY": "没有已接入的策略",
                    }.get(code, code)
                    for code in snapshot["blockers"]
                ),
            )
        else:
            state, reason = "运行中", "正在分析行情；是否开仓以信号和执行检查为准。"
        if active and snapshot.get("pause_requested") and "尚未分类" in resume:
            reason = "账户流水分类未完成，恢复检查未通过。"
        self.state.setText(state)
        self.state.setStyleSheet(
            "color: "
            + ("#45d6b8" if state == "运行中" else "#f1c078" if active else "#a2aec1")
            + ";"
        )
        self.reason.setText(reason)
        self.reason.setToolTip(resume)
        for label, text in zip(self.values[:2], (balance, pnl), strict=True):
            short = text.split("；")[0].split("。页面")[0]
            if "尚未读取" in text or "未读取" in text:
                short = "未读取"
            label.setText(short)
            label.setToolTip(text)
        self.values[2].setText(
            f"{snapshot.get('investment', '—')} USDT · "
            f"{snapshot.get('leverage', '—')}倍 · "
            f"最多{snapshot.get('max_positions', '—')}仓"
        )
        names = [NAMES.get(name, name) for name in snapshot.get("model_deployment", {})]
        self.models.setText("策略：" + " · ".join(names) if names else "策略：等待运行记录")
