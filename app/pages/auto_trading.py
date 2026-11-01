"""Demo trading entry and persisted audit view; execution remains disabled."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from execution.history import DemoHistory

DEFAULT_HISTORY = Path(__file__).resolve().parents[2] / "config" / "demo_history.local.sqlite3"


class AutoTradingPage(QWidget):
    def __init__(self, history_path: Path = DEFAULT_HISTORY) -> None:
        super().__init__()
        self.history_path = history_path
        title = QLabel("模拟自动交易")
        title.setObjectName("PageTitle")
        self.status = QLabel("尚无通过验证的策略，暂不能开始交易。当前未连接模拟盘。")
        self.status.setWordWrap(True)
        self.amount = QDoubleSpinBox()
        self.amount.setDecimals(2)
        self.amount.setRange(1, 1_000_000)
        self.amount.setValue(100)
        self.amount.setSuffix(" USDT")
        self.leverage = QSpinBox()
        self.leverage.setRange(1, 100)
        self.leverage.setValue(3)
        self.leverage.setSuffix(" 倍")
        form = QFormLayout()
        form.addRow("投入金额", self.amount)
        form.addRow("逐仓杠杆", self.leverage)
        self.start_button = QPushButton("开始模拟自动交易")
        self.start_button.setEnabled(False)
        self.refresh_button = QPushButton("刷新历史")
        self.refresh_button.clicked.connect(self.refresh_history)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["时间（UTC）", "交易对", "事件", "状态", "原因", "订单"]
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 32, 48, 32)
        layout.addWidget(title)
        layout.addWidget(self.status)
        layout.addLayout(form)
        layout.addWidget(self.start_button)
        layout.addWidget(self.refresh_button)
        layout.addWidget(self.table)
        self.refresh_history()

    def refresh_history(self) -> None:
        self.table.setRowCount(0)
        if not self.history_path.is_file():
            return
        try:
            rows = DemoHistory(self.history_path).events()
        except (sqlite3.Error, ValueError, OSError):
            self.status.setText("交易历史暂时无法读取，请检查本机记录。自动交易保持停用。")
            return
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            when = datetime.fromtimestamp(row["known_at_ms"] / 1000, UTC).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            values = (
                when,
                row["symbol"] or "—",
                row["event"],
                row["to_state"],
                row["reason"],
                ", ".join(row["order_ids"]) or "—",
            )
            for column, value in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(value))
