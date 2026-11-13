"""Local paper trading controls and persisted audit view; no exchange orders."""

import json
import os
import sqlite3
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import QProcess, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.amount_input import AmountInput
from app.entry_status import entry_permission_text
from app.info import explained
from app.table_zoom import table_zoom
from app.trade_overview import TradeOverview
from exchange.okx import ENV_FILE
from execution.history import DemoHistory
from execution.research_report import demo_research_report
from execution.runtime_store import RuntimeStore
from execution.service import latest_history_path, spawn_service
from risk.margin_mode import require_supported_margin
from validation_core.contracts import canonical

DEFAULT_HISTORY = Path(
    os.environ.get(
        "CRYPTOQUANT_LOCAL_HISTORY",
        Path(__file__).resolve().parents[2] / "config" / "demo_history.local.sqlite3",
    )
)


class AutoTradingPage(QWidget):
    mode_changed = Signal(str)

    def __init__(self, history_path: Path = DEFAULT_HISTORY, *, env_path: Path = ENV_FILE) -> None:
        super().__init__()
        self.history_path = history_path
        self._follow_service = history_path == DEFAULT_HISTORY
        self.env_path = env_path
        self._check_process = None
        self._service_pid = None
        self._launch_requested_ms = None
        self._resume_process = None
        title = QLabel("模拟自动交易")
        title.setObjectName("PageTitle")
        self.status = QLabel(
            "本地研究模拟：只读取公开行情，不连接欧易自动下单。尚无通过验证的策略。"
        )
        self.status.setWordWrap(True)
        self.amount = AmountInput()
        self.amount.setDecimals(2)
        self.amount.setRange(1, 1_000_000)
        self.amount.setValue(100)
        self.amount.setSuffix(" USDT")
        self.leverage = QSpinBox()
        self.leverage.setRange(1, 100)
        self.leverage.setValue(3)
        self.leverage.setSuffix(" 倍")
        form = QFormLayout()
        self.universe_mode = QComboBox()
        self.universe_mode.addItem("普通模式 · S1-NORMAL-01 · 最多50币", "NORMAL")
        self.universe_mode.addItem("主流币模式 · S1-MAINSTREAM-01 · 最多10币", "MAINSTREAM")
        form.addRow(
            "选币模式",
            explained(
                self.universe_mode,
                "普通与主流币模式",
                "两种模式暂用同一组策略。主流币模式只保留满足资格且过去30个完整UTC日成交额靠前的最多10个加密永续合约；不保证更稳定或更赚钱。模式编号会随交易历史保留。",
            ),
        )
        self.margin_mode = QComboBox()
        self.margin_mode.addItem("逐仓 · 默认", "isolated")
        self.margin_mode.addItem("全仓 · 研发中，暂不可启动", "cross")
        self.margin_mode.currentIndexChanged.connect(self._margin_changed)
        self.allocation_mode = QComboBox()
        self.allocation_mode.addItem("原有单仓模式", 1)
        for count in range(2, 6):
            self.allocation_mode.addItem(f"自动分配总投入 · 最多 {count} 仓", count)
        self.allocation_mode.setCurrentIndex(4)
        form.addRow(
            "资金分配",
            explained(
                self.allocation_mode,
                "资金分配",
                "单仓只持有一个合约；自动分配最多2–5仓。所有仓位共用总投入和账户1%估算止损风险预算。不会为了凑满仓位强行交易。",
            ),
        )
        form.addRow(
            "总投入上限（所有仓位共用）",
            explained(
                self.amount,
                "总投入上限",
                "所有仓位共同使用的资金上限，不是每仓各用这一笔。五仓模式每仓最多占用1/5，实际数量由止损和费用继续缩小，未用额度保持闲置。",
            ),
        )
        form.addRow(
            "逐仓杠杆",
            explained(
                self.leverage,
                "逐仓杠杆",
                "默认3倍，允许1–100倍。杠杆越高，强平距离越近；止损必须在强平之前，否则拒绝开仓。选择高杠杆不代表必须用满仓位。",
            ),
        )
        self.amount_notice = QLabel("金额超出输入上限时，确认输入后自动采用最高允许值。")
        self.amount_notice.setWordWrap(True)
        form.addRow(self.amount_notice)
        self.amount.capped.connect(self._amount_capped)
        self.amount.editingFinished.connect(self._commit_amount)
        self.amount.lineEdit().textEdited.connect(self._settings_edited)
        form.addRow(
            "保证金模式",
            explained(
                self.margin_mode,
                "逐仓与全仓",
                "逐仓把每仓保证金分开；全仓会让账户共同承担仓位风险。全仓选项已列入研发，但账户级强平与连带风险模型尚未验收，选中后不能启动。默认逐仓不变。",
            ),
        )
        self.circuit_mode = QComboBox()
        self.circuit_mode.addItem("正常熔断（默认）", False)
        self.circuit_mode.addItem("忽略熔断 · 仅模拟测试", True)
        form.addRow(
            "熔断测试选项",
            explained(
                self.circuit_mode,
                "模拟盘熔断测试开关",
                "选中后，本次模拟会话不因日亏达到3%或连续亏损5单而停止开新仓。"
                "实际亏损和旧熔断记录仍保留；单笔风险、逐仓、杠杆、强平检查、止损及数据要求继续执行。"
                "实盘不可用。修改用于下次启动，不自动解除手动暂停。",
            ),
        )
        self.balance_label = QLabel("本地虚拟账户：等待读取账本。")
        self.pnl_label = QLabel("实时模型盈亏：等待后台报价；不代表欧易实际收益。")
        self.pnl_label.setWordWrap(True)
        form.addRow("账户余额", self.balance_label)
        form.addRow("盈亏", self.pnl_label)
        self._editing_settings = False
        self._syncing_settings = False
        self.edit_settings_button = QPushButton("编辑下次启动设置")
        self.edit_settings_button.clicked.connect(self.edit_next_settings)
        self.cancel_settings_button = QPushButton("取消修改")
        self.cancel_settings_button.setEnabled(False)
        self.cancel_settings_button.clicked.connect(self.cancel_next_settings)
        settings_buttons = QHBoxLayout()
        settings_buttons.addWidget(self.edit_settings_button)
        settings_buttons.addWidget(self.cancel_settings_button)
        form.addRow("参数修改", settings_buttons)
        self.settings_note = QLabel("未运行时可直接编辑；运行中的修改仅用于下次启动。")
        self.settings_note.setWordWrap(True)
        form.addRow(self.settings_note)
        self.running_settings = QLabel("后台实际设置：等待状态更新。")
        self.running_settings.setWordWrap(True)
        form.addRow(self.running_settings)
        self.resume_result_label = QLabel("恢复检查：尚未发起；失败时会在此显示具体原因。")
        self.resume_result_label.setWordWrap(True)
        form.addRow(self.resume_result_label)
        for control in self.setting_controls():
            control.setObjectName("TradeSetting")
            control.setMinimumHeight(control.fontMetrics().height() + 14)
            control.setStyleSheet(
                "#TradeSetting {border:1px solid #666; border-radius:5px; padding:3px 8px;}"
            )
            signal = (
                control.valueChanged
                if hasattr(control, "valueChanged")
                else control.currentIndexChanged
            )
            signal.connect(self._settings_edited)
        self.allocation_help = QLabel(
            "五仓模式：每仓最多使用总投入的1/5；全部仓位共用账户1%止损风险预算。没有合格机会就空仓，不要求用满。"
        )
        self.allocation_help.setWordWrap(True)
        self.model_label = QLabel("模型版本：等待后台核对；每个仓位保留开仓时的策略版本。")
        self.model_label.setWordWrap(True)
        self.start_button = QPushButton("开始模拟运行")
        self.start_button.setEnabled(True)
        self.start_button.clicked.connect(self.start_service)
        self.stop_button = QPushButton("停止运行（已有仓位全部结束后停止）")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_service)
        self.resume_button = QPushButton("人工复核后恢复")
        self.resume_button.clicked.connect(self.resume_service)
        self.export_button = QPushButton("导出研究模拟反馈")
        self.export_button.clicked.connect(self.export_feedback)
        self.runtime_status = QLabel(
            "本地虚拟账户起始为 1000 USDT；成交、止损和费用均为模型模拟。记录样式待你指定。"
        )
        self.runtime_status.setWordWrap(True)
        self.candidates = QTableWidget(0, 5)
        self.candidates.setHorizontalHeaderLabels(["合约", "行情状态", "策略", "决定", "原因"])
        self.candidates.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.candidates.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.candidates.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.positions = QTableWidget(0, 7)
        self.positions.setHorizontalHeaderLabels(
            ["当前持仓", "方向", "策略版本", "入场价", "止损价", "逐仓保证金", "开仓时间（UTC）"]
        )
        self.positions.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.positions.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.check_button = QPushButton("检查公开行情连接")
        self.check_button.clicked.connect(self.check_connection)
        self.refresh_button = QPushButton("刷新历史")
        self.refresh_button.clicked.connect(self.refresh_history)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["时间（UTC）", "交易对", "事件", "状态", "原因", "订单"]
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        self.content_layout = layout
        self.scroll_area.setWidget(content)
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.addWidget(self.scroll_area)
        layout.setContentsMargins(48, 32, 48, 32)
        layout.addWidget(title)
        self.overview = TradeOverview()
        layout.addWidget(self.overview)
        layout.addWidget(self.status)
        layout.addLayout(form)
        self.details_button = QPushButton("查看运行详情、策略版本与规则 ▾")
        self.details_button.setCheckable(True)
        layout.addWidget(self.details_button)
        self.details_panel = QWidget()
        self.details_layout = QVBoxLayout(self.details_panel)
        self.details_layout.setContentsMargins(12, 8, 12, 8)
        for label in (self.settings_note, self.running_settings, self.resume_result_label):
            form.takeRow(label)
            self.details_layout.addWidget(label)
        for label in (self.allocation_help, self.model_label):
            self.details_layout.addWidget(label)
        form.setRowVisible(self.balance_label, False)
        form.setRowVisible(self.pnl_label, False)
        self.details_panel.hide()
        self.details_button.toggled.connect(self.details_panel.setVisible)
        layout.addWidget(self.details_panel)
        controls = QHBoxLayout()
        for button in (self.start_button, self.stop_button, self.resume_button, self.export_button):
            controls.addWidget(button)
        layout.addLayout(controls)
        layout.addWidget(self.runtime_status)
        self._zoom_dialogs = {}
        self.reads = QHBoxLayout()
        self.reads.addWidget(self.check_button)
        self.reads.addWidget(self.refresh_button)
        layout.addLayout(self.reads)
        self.data_split = QSplitter(Qt.Orientation.Vertical)
        self.data_split.setChildrenCollapsible(False)
        self.data_split.setHandleWidth(8)
        self.data_split.setMinimumHeight(660)
        self.table_panels = {}
        for key, heading, table, explanation in (
            (
                "positions",
                "程序跟踪的持仓",
                self.positions,
                "只显示程序账本跟踪的仓位，不代表交易所没有其他手动仓位。",
            ),
            (
                "candidates",
                "候选合约与策略判断",
                self.candidates,
                "当前扫描和量策检查，不是成交记录；具体未通过条件在原因列。",
            ),
            (
                "history",
                "运行事件记录（含未交易的判断）",
                self.table,
                "LIVE_RESEARCH_PLAN是研究判断；READY是控制器状态，不表示买入。"
                "订单列为空表示本事件无关联订单。UTC加8小时为北京时间。",
            ),
        ):
            panel = QWidget()
            panel.setMinimumHeight(170)
            panel_layout = QVBoxLayout(panel)
            panel_layout.setContentsMargins(0, 4, 0, 4)
            panel_layout.addLayout(self.table_heading(key, heading, table, explanation))
            table.setMinimumHeight(110)
            table.setVerticalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
            panel_layout.addWidget(table, 1)
            self.data_split.addWidget(panel)
            self.table_panels[key] = panel
        self.data_split.setSizes([180, 250, 230])
        layout.addWidget(self.data_split)
        self.refresh_history()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.poll_service)
        self._timer.start(2000)
        self.poll_service()

    def session_path(self):
        return latest_history_path()

    def _amount_capped(self, limit):
        self.amount_notice.setText(f"金额超出上限，已自动改为 {limit:.2f} USDT。")

    def _commit_amount(self):
        limit = self.amount_limit()
        if limit is not None and self.amount.value() > limit:
            self.amount.setValue(limit)
            self._amount_capped(limit)

    def amount_limit(self):
        return self.amount.maximum()

    def setting_controls(self):
        return (
            self.amount,
            self.leverage,
            self.allocation_mode,
            self.margin_mode,
            self.universe_mode,
            self.circuit_mode,
        )

    def _settings_edited(self, *_args):
        if not self._syncing_settings:
            self.edit_next_settings()

    def table_heading(self, key, title, source, explanation):
        row = QHBoxLayout()
        row.addWidget(QLabel(title), 1)
        button = QPushButton("放大查看")
        button.clicked.connect(lambda: self.expand_table(key, title, source, explanation))
        row.addWidget(button)
        return row

    def expand_table(self, key, title, source, explanation):
        if key not in self._zoom_dialogs:
            self._zoom_dialogs[key] = table_zoom(self, source, title, explanation)
        dialog = self._zoom_dialogs[key]
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def edit_next_settings(self):
        self._editing_settings = True
        self.cancel_settings_button.setEnabled(True)
        for control in self.setting_controls():
            control.setEnabled(control is not self.allocation_mode or control.count() > 1)
        self.settings_note.setText(
            "正在编辑下次启动设置，尚未应用到后台。要生效，请先停止当前服务；"
            "程序持仓结束后重新启动。恢复开仓只恢复当前服务，不应用这些草稿。"
        )

    def cancel_next_settings(self):
        self._editing_settings = False
        self.cancel_settings_button.setEnabled(False)
        self.poll_service()

    def start_service(self) -> None:
        if not self._margin_supported():
            return
        self.amount.interpretText()
        self._commit_amount()
        self._follow_service = True
        try:
            self._service_pid = spawn_service(
                self.env_path,
                Decimal(str(self.amount.value())),
                self.leverage.value(),
                max_positions=self.allocation_mode.currentData(),
                universe_mode=self.universe_mode.currentData(),
                **(
                    {"ignore_simulation_circuit": True}
                    if self.circuit_mode.currentData() is True
                    else {}
                ),
            )
            self._editing_settings = False
            self.cancel_settings_button.setEnabled(False)
            self.start_button.setEnabled(False)
            self._launch_requested_ms = time.time_ns() // 1_000_000
            self.runtime_status.setText("正在启动本地虚拟盘，核对虚拟账本和公开行情。")
        except Exception:
            self.runtime_status.setText("模拟运行未能启动，请检查本机设置。")

    def _margin_supported(self) -> bool:
        try:
            require_supported_margin(self.margin_mode.currentData())
            return True
        except ValueError:
            self.start_button.setEnabled(False)
            self.status.setText("全仓已纳入研发；账户级强平与风险模型尚未验收，当前不能启动。")
            return False

    def _margin_changed(self):
        if hasattr(self, "start_button"):
            self.start_button.setEnabled(
                self._margin_supported() and not self.stop_button.isEnabled()
            )
            if self.margin_mode.currentData() == "isolated":
                self.status.setText("已选择逐仓；仍需通过策略、资金、止损与熔断检查。")

    def resume_service(self) -> None:
        from app.resume_check import start_resume_check

        start_resume_check(self, ["-m", "execution", "resume"])

    def export_feedback(self) -> None:
        path = self.session_path()
        if path is None:
            self.runtime_status.setText("尚无研究模拟记录可以导出。")
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "导出研究模拟反馈", "研究模拟反馈.json", "JSON (*.json)"
        )
        if not name:
            return
        try:
            if "local-paper" in path.parts:
                from execution.paper import paper_feedback

                report = paper_feedback(RuntimeStore(path))
            else:
                report = demo_research_report(DemoHistory(path))
            with Path(name).open("x", encoding="utf-8") as stream:
                stream.write(canonical(report) + "\n")
            self.runtime_status.setText("研究模拟反馈已导出，可用于后续回溯研究。")
        except (OSError, ValueError, sqlite3.Error):
            self.runtime_status.setText("导出未完成，请选择一个新的文件名，避免覆盖旧报告。")

    def stop_service(self) -> None:
        path = self.session_path()
        if path is None:
            return
        history = DemoHistory(path)
        if history.snapshot()[0] in {
            "OPEN",
            "ENTRY_PENDING",
            "EXIT_PENDING",
            "RECONCILE",
            "HALTED_WITH_EXPOSURE",
        }:
            RuntimeStore(path).control(stop=True)
            self.runtime_status.setText("已暂停新开仓，已有仓位继续管理；确认空仓后停止运行。")
            return
        RuntimeStore(path).control(stop=True)
        self.runtime_status.setText("已请求停止行情观察，正在等待当前查询结束。")

    def poll_service(self) -> None:
        if not self._follow_service:
            return
        path = self.session_path()
        if path is None:
            self._show_missing_startup()
            return
        try:
            snapshot = RuntimeStore(path).snapshot()
            if snapshot is None:
                self._show_missing_startup()
                return
            self.history_path = path
            self._summary_snapshot = snapshot
            models = snapshot.get("model_deployment", {})
            if models:
                self.model_label.setText(
                    "新开仓模型："
                    + "；".join(
                        entry.get("display_name", name) + " / " + entry["version"]
                        for name, entry in models.items()
                    )
                    + "。已有仓位沿用开仓时冻结版本。"
                )
            status = snapshot["status"]
            scan = snapshot.get("scan")
            if scan and snapshot.get("model_deployment") and "decision_at_ms" in scan:
                from execution.live_engine import deployed_plugins
                from execution.live_plans import annotate_analysis

                bindings = {
                    name: binding
                    for name, binding in deployed_plugins().items()
                    if name in snapshot["model_deployment"]
                }
                if bindings and all(
                    snapshot["model_deployment"].get(name, {}).get("version")
                    == factory.spec.strategy_version
                    for name, (factory, _parameters, _regime) in bindings.items()
                ):
                    annotate_analysis(
                        scan,
                        bindings,
                        final=status
                        in {
                            "LOCAL_PAPER_RUNNING",
                            "RESEARCH_DEMO_RUNNING",
                            "OBSERVING_NO_ORDERS",
                            "LOCAL_PAPER_ONE_SCAN_FINISHED",
                            "ONE_CYCLE_FINISHED",
                        },
                    )
            active = (
                status
                in {
                    "STARTING",
                    "SCANNING",
                    "OBSERVING_NO_ORDERS",
                    "RESEARCH_DEMO_RUNNING",
                    "MANAGING_WITH_ERRORS",
                    "LOCAL_PAPER_STARTING",
                    "LOCAL_PAPER_SCANNING",
                    "LOCAL_PAPER_RUNNING",
                    "LOCAL_PAPER_MANAGING",
                }
                and 0 <= time.time_ns() // 1_000_000 - snapshot["heartbeat_ms"] < 60_000
            )
            self.start_button.setEnabled(not active and self._margin_supported())
            self.stop_button.setEnabled(active)
            for control in self.setting_controls():
                control.setEnabled(control is not self.allocation_mode or control.count() > 1)
            runtime_version = (snapshot.get("runtime_baseline") or {}).get(
                "version", "旧记录未标明"
            )
            self.running_settings.setText(
                f"后台实际设置：版本 {runtime_version}；"
                f"总投入 {snapshot.get('investment', '未知')} USDT；"
                f"杠杆 {snapshot.get('leverage', '未知')} 倍；"
                f"最多 {snapshot.get('max_positions', 1)} 仓；"
                + (
                    "主流币模式。"
                    if snapshot.get("universe_mode") == "MAINSTREAM"
                    else "普通模式。"
                )
                + (
                    "熔断：忽略日亏/连亏（仅模拟测试）。"
                    if snapshot.get("ignore_simulation_circuit") is True
                    else "熔断：正常。"
                )
                + (
                    "当前服务正在运行。"
                    if active
                    else "服务已停止；以上为最后运行设置。"
                    if status in {"STOPPED_FLAT_OBSERVER", "LOCAL_PAPER_STOPPED"}
                    else "后台心跳已过期或本轮已结束；以上为最后记录。"
                )
                + "行情来源："
                + {
                    "OKX_DEMO_PUBLIC_V1": "欧易模拟行情。",
                    "OKX_PRODUCTION_PUBLIC_V1": "欧易生产环境公开行情。",
                }.get((snapshot.get("market_data_source") or {}).get("id"), "旧记录未标明。")
            )
            if not self._editing_settings:
                self.settings_note.setText(
                    "可直接输入或选择，修改自动成为本窗口的下次启动草稿，不改变后台当前设置。"
                )
            if active and not self._editing_settings:
                with QSignalBlocker(self.universe_mode):
                    self.universe_mode.setCurrentIndex(
                        self.universe_mode.findData(snapshot.get("universe_mode", "NORMAL"))
                    )
            pnl = snapshot.get("pnl")
            if pnl is not None and snapshot.get("venue") == "LOCAL_PAPER":
                self.balance_label.setText(
                    f"虚拟现金 {Decimal(pnl['cash']):.4f} USDT；"
                    f"未占用保证金资金 {Decimal(pnl['available_capital']):.4f} USDT"
                )

                def value(key):
                    return f"{Decimal(pnl[key]):+.4f}" if pnl.get(key) is not None else "未知"

                self.pnl_label.setText(
                    f"模型总盈亏 {value('total_net_pnl')} USDT；"
                    f"已平净盈亏 {value('realized_net_pnl')}；"
                    f"持仓浮动估算 {value('unrealized_net_pnl')}。"
                    + (
                        "报价已过期，等待更新。"
                        if not pnl.get("fresh")
                        else "含估算平仓费和资金费。"
                    )
                )
                from app.financial import paint_label

                paint_label(self.pnl_label, pnl.get("total_net_pnl") if pnl.get("fresh") else None)
            if active and not self._editing_settings:
                with (
                    QSignalBlocker(self.amount),
                    QSignalBlocker(self.leverage),
                    QSignalBlocker(self.allocation_mode),
                    QSignalBlocker(self.circuit_mode),
                ):
                    self.amount.setValue(float(snapshot.get("investment", self.amount.value())))
                    self.leverage.setValue(snapshot.get("leverage", self.leverage.value()))
                    self.allocation_mode.setCurrentIndex(
                        self.allocation_mode.findData(snapshot.get("max_positions", 1))
                    )
                    self.circuit_mode.setCurrentIndex(
                        self.circuit_mode.findData(snapshot.get("ignore_simulation_circuit", False))
                    )
            labels = {
                "LOCAL_PAPER_STARTING": "本地模拟正在启动",
                "LOCAL_PAPER_SCANNING": "正在扫描合约和本地模拟信号",
                "LOCAL_PAPER_RUNNING": "本地研究模拟运行中，未向欧易下单",
                "LOCAL_PAPER_MANAGING": "正在管理本地虚拟持仓",
                "LOCAL_PAPER_STOPPED": "本地模拟已停止",
                "LOCAL_PAPER_ONE_SCAN_FINISHED": "已完成一轮本地模拟观察",
                "LOCAL_PAPER_DATA_UNKNOWN": "公开行情暂时未知，本地模拟暂停新开仓",
                "STARTING": "正在启动",
                "SCANNING": "正在扫描合约和已收盘行情",
                "OBSERVING_NO_ORDERS": "模拟观察运行中，未提交订单",
                "ONE_SCAN_FINISHED_NO_ORDERS": "已完成一轮模拟观察，未提交订单",
                "STOPPED_FLAT_OBSERVER": "模拟观察已停止",
                "OBSERVATION_FAILED_NO_ORDERS": "本轮行情查询未完成，未提交订单",
                "RESEARCH_DEMO_RUNNING": "研究模拟运行中，正式准入状态独立保留",
                "MANAGING_WITH_ERRORS": "部分查询异常，暂停新开仓并继续管理已有仓位",
                "ONE_CYCLE_FINISHED": "已完成一轮研究模拟",
            }
            progress = snapshot.get("progress", {})
            held = (
                snapshot.get("positions")
                or snapshot.get("virtual_positions")
                or ([snapshot["virtual_position"]] if snapshot.get("virtual_position") else [])
            )
            self.positions.setRowCount(len(held))
            held_text = (
                f"持仓 {len(held)} / {snapshot.get('max_positions', 1)}" if held else "当前空仓"
            )
            for index, p in enumerate(held):
                margin = (
                    Decimal(p["quantity"])
                    * Decimal(p["entry_price"])
                    * Decimal(p["contract_size"])
                    / p["leverage"]
                )
                values = (
                    p["symbol"],
                    "做多" if p["side"] == "LONG" else "做空",
                    p["strategy_id"] + " / " + p["strategy_version"],
                    p["entry_price"],
                    p["stop"],
                    f"{margin:.4f} USDT",
                    datetime.fromtimestamp(p["opened_at_ms"] / 1000, UTC).strftime(
                        "%m-%d %H:%M:%S"
                    ),
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    self.positions.setItem(index, column, item)
            reasons = {
                "NO_ADMITTED_STRATEGY": "没有通过准入的策略",
                "ACCOUNT_MODE_NOT_SUPPORTED": "模拟账户仍非合约模式",
                "EXECUTION_INTEGRATION_NOT_ACCEPTED": "交易执行链路尚未验收",
                "USER_PAUSED_NEW_ENTRIES": (
                    "新开仓已暂停（用户操作或服务重启）；恢复前自动核对账户，正常交易无需逐笔确认"
                ),
                "CIRCUIT_BREAKER": "已触发熔断，暂停新开仓",
                "PLAN_EVALUATION_REQUIRED": "等待策略检查",
                "WAIT_STRATEGY_BAR_CLOSE": "等待该策略周期K线收盘，再判断入场",
                "NO_STRATEGY_FOR_REGIME": "当前行情暂无匹配研究策略",
                "ANALYSIS_DEFERRED_EXECUTION_STATE": (
                    "本轮评估未完成，需核对执行状态；不是无信号结论"
                ),
                "CLOSED_HISTORY_UNKNOWN": "已收盘行情不完整，保持空仓",
                "PORTFOLIO_POSITION_LIMIT": "已达持仓上限，等待已有仓位退出",
                "ALREADY_HOLDING_CONTRACT": "已有该合约持仓，不重复开仓",
                "FROZEN_CONDITIONAL_PLAN_ARMED": "条件计划已准备，等待价格触发",
            }
            self.runtime_status.setText(
                (
                    "状态更新已中断，以下为最后记录，请核对后台"
                    if not active
                    and status
                    in {
                        "STARTING",
                        "SCANNING",
                        "OBSERVING_NO_ORDERS",
                        "RESEARCH_DEMO_RUNNING",
                        "MANAGING_WITH_ERRORS",
                        "LOCAL_PAPER_STARTING",
                        "LOCAL_PAPER_RUNNING",
                        "LOCAL_PAPER_SCANNING",
                        "LOCAL_PAPER_MANAGING",
                    }
                    else labels.get(status, "运行状态待核对")
                )
                + (
                    f"（{progress.get('checked', 0)}/{progress.get('total', 0)}）"
                    if progress and status in {"LOCAL_PAPER_SCANNING", "SCANNING"}
                    else ""
                )
                + "。"
                + entry_permission_text(snapshot, active=active, reasons=reasons)
                + (
                    f" 虚拟现金 {Decimal(snapshot['virtual_cash']):.4f} USDT；"
                    f"{held_text}；"
                    f"已平仓 {snapshot.get('local_closed_positions', 0)} 笔。"
                    if "virtual_cash" in snapshot
                    else ""
                )
                + (
                    f" 总投入上限 {snapshot['investment']} USDT，"
                    f"已预留 {Decimal(snapshot.get('occupied_capital', '0')):.4f} USDT，"
                    "合计止损风险预留 "
                    f"{Decimal(snapshot.get('occupied_stop_risk', '0')):.4f} USDT。"
                    if snapshot.get("max_positions", 1) > 1
                    else ""
                )
            )

            analysis = (snapshot.get("scan") or {}).get("analysis_progress")
            if analysis:
                self.runtime_status.setText(
                    self.runtime_status.text()
                    + f" 策略检查状态 {analysis['completed']}/{analysis['total']}。"
                )
            rows = (snapshot.get("scan") or {}).get("rows", [])
            self.candidates.setRowCount(len(rows))
            regime_names = {
                "TREND": "趋势",
                "RANGE": "震荡",
                "TRANSITION": "过渡",
                "UNKNOWN": "未知",
            }
            for index, row in enumerate(rows):
                reason = row["reason"]
                if reason.startswith("RESEARCH_SIGNAL:"):
                    from app.validation.results import CODE_NOTES

                    detail = "、".join(
                        CODE_NOTES.get(c, c) for c in reason.split(":", 1)[1].split(",")
                    )
                    reason_text = (
                        "策略条件尚未满足，保持空仓"
                        if row.get("decision") == "NO_TRADE"
                        else "出现研究信号，仍需通过成交和风控检查"
                    )
                    reason_text += "：" + detail
                elif reason.startswith("REGIME_UNKNOWN:"):
                    reason_text = "行情状态无法确认，保持空仓"
                elif reason.startswith("DATA:"):
                    reason_text = "策略所需历史数据不完整，保持空仓"
                elif reason.startswith("EXECUTION_BLOCKED:"):
                    from app.validation.results import CODE_NOTES

                    code = reason.split(":", 1)[1]
                    reason_text = "已有方向信号，本次未开仓：" + CODE_NOTES.get(code, code)
                else:
                    reason_text = reasons.get(reason, "数据或策略条件不满足")
                decision_text = {
                    "LONG": "研究做多信号",
                    "SHORT": "研究做空信号",
                    "NO_TRADE": "空仓观察",
                    "WAIT_TRIGGER": "等待触发",
                }.get(row.get("decision"), "等待条件")
                if (
                    reason == "PLAN_EVALUATION_REQUIRED"
                    or row.get("analysis_status") == "ANALYZING"
                ):
                    decision_text = "分析中"
                if row.get("analysis_status") == "DEFERRED":
                    decision_text = "本轮未评估"
                elif row.get("analysis_status") == "WAIT_BAR_CLOSE":
                    decision_text = "等待收盘"
                elif row.get("analysis_status") == "INPUT_OR_ANALYSIS_ERROR":
                    decision_text = "分析未完成"
                if row.get("next_decision_at_ms"):
                    reason_text += (
                        "（UTC "
                        + datetime.fromtimestamp(row["next_decision_at_ms"] / 1000, UTC).strftime(
                            "%H:%M"
                        )
                        + "）"
                    )
                values = (
                    row["instrument"],
                    regime_names.get(row["regime"], "未知"),
                    row.get("selected_strategy") or "等待合格研究信号",
                    decision_text,
                    reason_text,
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    diagnostics = row.get("signal_diagnostics")
                    item.setToolTip(
                        reason + "\n因子观察：" + str(diagnostics)
                        if column == 4 and diagnostics
                        else reason
                        if column == 4
                        else value
                    )
                    if column == 2 and row.get("strategy_checks"):
                        item.setToolTip("本轮已核对模型：" + str(row["strategy_checks"]))
                    self.candidates.setItem(index, column, item)
            self.mode_changed.emit(
                getattr(self, "venue_label", "本地研究模拟 · 无交易接口")
                if active and snapshot.get("execution_enabled")
                else "模拟观察运行中 · 未下单"
                if active
                else "模拟模式 · 未运行"
            )
            self.refresh_history()
        except (OSError, ValueError, sqlite3.Error, KeyError):
            self.runtime_status.setText("本机运行状态暂时无法读取，自动下单保持停用。")
        finally:
            self.refresh_overview()

    def refresh_overview(self):
        if not hasattr(self, "overview"):
            return
        self.overview.update_view(
            getattr(self, "_summary_snapshot", {}),
            active=self.stop_button.isEnabled(),
            balance=self.balance_label.text(),
            pnl=self.pnl_label.text(),
            resume=self.resume_result_label.text(),
        )
        self.overview.values[1].setStyleSheet(self.pnl_label.styleSheet())
        if hasattr(self, "runtime_status"):
            self.runtime_status.setVisible(True)
            if self.runtime_status.parentWidget() is not self.details_panel:
                self.content_layout.removeWidget(self.runtime_status)
                self.details_layout.addWidget(self.runtime_status)

    def _show_missing_startup(self):
        if (
            self._launch_requested_ms is not None
            and time.time_ns() // 1_000_000 - self._launch_requested_ms > 60_000
        ):
            self.runtime_status.setText(
                "启动超过1分钟仍未收到后台记录，请检查启动日志；尚未确认运行成功。"
            )

    def check_connection(self) -> None:
        if self._check_process is not None:
            return
        self.check_button.setEnabled(False)
        self.status.setText("正在检查公开行情连接，不读取账户凭证。")
        process = QProcess(self)
        self._check_process = process
        process.setWorkingDirectory(str(Path(__file__).resolve().parents[2]))
        process.setProgram(sys.executable)
        process.setArguments(["-m", "execution", "public-check"])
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
            if result.get("kind") == "PUBLIC_MARKET_CHECK":
                self.status.setText(
                    "公开行情连接正常。本地模拟不向欧易发送订单。"
                    if result.get("ok") is True
                    else "公开行情暂时不可用，本地模拟等待行情恢复。"
                )
                return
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
            rows = DemoHistory(self.history_path).events(limit=200)
            for path in sorted((self.history_path.parent / "contracts").glob("*/history.sqlite3")):
                rows.extend(DemoHistory(path).events(limit=200))
            rows = sorted(rows, key=lambda row: (row["known_at_ms"], row["event_id"]))[-200:]
        except (sqlite3.Error, ValueError, OSError):
            self.start_button.setEnabled(False)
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
