"""Demo trading entry and persisted audit view; execution remains disabled."""

import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QProcess, Signal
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

from exchange.okx import ENV_FILE
from execution.history import DemoHistory

DEFAULT_HISTORY = Path(__file__).resolve().parents[2] / "config" / "demo_history.local.sqlite3"


class AutoTradingPage(QWidget):
    mode_changed = Signal(str)

    def __init__(self, history_path: Path = DEFAULT_HISTORY, *, env_path: Path = ENV_FILE) -> None:
        super().__init__()
        self.history_path = history_path
        self.env_path = env_path
        self._check_process = None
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
        self.check_button = QPushButton("检查模拟账户连接")
        self.check_button.clicked.connect(self.check_connection)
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
        layout.addWidget(self.check_button)
        layout.addWidget(self.refresh_button)
        layout.addWidget(self.table)
        self.refresh_history()

    def check_connection(self) -> None:
        if self._check_process is not None:
            return
        self.check_button.setEnabled(False)
        self.status.setText("正在检查欧易模拟账户，只查询账户状态。")
        process = QProcess(self)
        self._check_process = process
        process.setWorkingDirectory(str(Path(__file__).resolve().parents[2]))
        process.setProgram(sys.executable)
        process.setArguments(["-m", "execution", "check", "--env-file", str(self.env_path)])
        process.finished.connect(self._connection_finished)
        process.errorOccurred.connect(self._connection_failed)
        process.start()

    def _connection_failed(self, _error=None) -> None:
        self.status.setText("模拟账户检查未完成。自动交易保持停用，请检查本机连接设置。")
        self.check_button.setEnabled(True)
        self.mode_changed.emit("模拟模式 · 账户状态未确认")
        if (
            self._check_process is not None
            and self._check_process.state() == QProcess.ProcessState.NotRunning
        ):
            self._check_process.deleteLater()
            self._check_process = None

    def _connection_finished(self, _exit_code=0, _exit_status=None) -> None:
        process = self._check_process
        if process is None:
            return
        try:
            result = json.loads(bytes(process.readAllStandardOutput()).decode("utf-8"))
            if (
                result.get("kind") != "DEMO_READ_ONLY_CHECK"
                or result.get("execution_enabled") is not False
            ):
                raise ValueError("Unexpected connection report")
            self._show_connection(result)
        except (ValueError, UnicodeError, TypeError, AttributeError):
            self._connection_failed()
        finally:
            if self._check_process is process:
                process.deleteLater()
                self._check_process = None
            self.check_button.setEnabled(True)

    def _show_connection(self, result: dict) -> None:
        self.start_button.setEnabled(False)
        if result.get("connected") is True:
            self.history_path = Path(result["history_path"])
            if result.get("positions_open") is False and result.get("orders_open") is False:
                account_text = "账户已确认空仓，未发现待成交订单。"
            else:
                account_text = "账户有持仓或挂单，需要核对，暂不能开始自动交易。"
            self.status.setText(
                "已连接欧易模拟账户，仅查询状态。" + account_text + "尚无通过验证的策略。"
            )
            self.mode_changed.emit("模拟账户已连接 · 自动交易停用")
            self.refresh_history()
        else:
            hints = {
                "DEMO_CREDENTIALS_MISSING": "尚未配置完整的模拟账户凭证。",
                "LIVE_TRADING_FORBIDDEN": "检测到实盘开关，请先关闭后检查模拟账户。",
                "API_PERMISSIONS_UNSAFE_OR_UNKNOWN": (
                    "账户权限不符合要求，请使用只含读取和交易权限的模拟凭证。"
                ),
                "ACCOUNT_MODE_NOT_SUPPORTED": "需要合约模式及单向持仓，当前账户设置尚不符合要求。",
            }
            message = hints.get(
                result.get("reason"), "模拟账户状态未确认，请检查网络和模拟账户设置。"
            )
            self.status.setText(message + "自动交易保持停用。")
            self.mode_changed.emit("模拟模式 · 账户状态未确认")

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
