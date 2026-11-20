"""Visible S1 inventory; idea cards and running implementations are distinct."""

import sqlite3
import time
from datetime import UTC, datetime

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from research.baseline import ROOT, load_baseline, strategy_rows
from research.collector import Collector, spawn_collector
from research.collector import collect_all_observations as observations

REQUEST_GROUPS = ("ITERATION_REVIEW", "ENGINEERING_HELP")
REQUEST_GROUP_LABELS = {"ITERATION_REVIEW": "量策复盘", "ENGINEERING_HELP": "工程排查"}


def request_group_key(row: dict) -> str:
    """Unknown categories stay visible instead of being dropped from the list."""
    category = row.get("category")
    return category if category in REQUEST_GROUPS else "ENGINEERING_HELP"


def request_groups(rows: list[dict]) -> list[dict]:
    """Group the request list by 用途; newest-first order inside a group is preserved."""
    groups = []
    for category in REQUEST_GROUPS:
        members = [row for row in rows if request_group_key(row) == category]
        if members:
            groups.append(
                {
                    "category": category,
                    "label": REQUEST_GROUP_LABELS[category],
                    "pending": sum(1 for row in members if row.get("state") == "PENDING"),
                    "rows": members,
                }
            )
    return groups


class ResearchPage(QWidget):
    def __init__(self):
        super().__init__()
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        self.scroll_area.setWidget(content)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.scroll_area)
        layout.setContentsMargins(48, 32, 48, 32)
        title = QLabel("量策策略与技术库")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.workflow = QLabel(
            "回验完成 → 数据/成本/策略现象分类 → 合并本地模拟反馈 → 冻结改进假设 → "
            "TRAIN研究与旧窗口REGRESSION → 独立验证 → 证据约束发布 → 新开仓使用新版本。\n"
            "当前已实现自动复盘与待办队列；尚未实现无人复核的参数优化和自动晋级。"
        )
        self.workflow.setWordWrap(True)
        layout.addWidget(self.workflow)
        self.collector = Collector()
        self.threshold = QSpinBox()
        self.threshold.setRange(10, 1000)
        self.threshold.setValue(self.collector.settings()["threshold"])
        self.threshold.setSuffix(" 条新增证据后请求复盘")
        self.collect_button = QPushButton("开始收集迭代资料")
        self.collect_button.clicked.connect(self.start_collection)
        self.pause_collect_button = QPushButton("暂停收集")
        self.pause_collect_button.clicked.connect(lambda: self.collector.update(enabled=False))
        self.help_button = QPushButton("请求 DeepSeek 排查问题")
        self.help_button.setToolTip("提交界面、数据或服务异常的排查请求，不直接升级模型。")
        self.help_button.clicked.connect(self.request_help)
        self.upgrade_button = QPushButton("请求 Codex 升级量策（先复盘）")
        self.upgrade_button.setToolTip(
            "现在提交迭代复盘请求，不必等满门槛；由Codex核验证据、冻结改进假设并验证。"
            "提交请求不代表已收到、已升级或准入；已有相同待办时不会重复创建。"
        )
        self.upgrade_button.clicked.connect(self.request_upgrade)
        self.threshold.editingFinished.connect(self.save_threshold)
        self.copy_button = QPushButton("复制待处理请求")
        self.copy_button.clicked.connect(self.copy_requests)
        controls = QHBoxLayout()
        for widget in (
            self.threshold,
            self.collect_button,
            self.pause_collect_button,
            self.copy_button,
        ):
            controls.addWidget(widget)
        layout.addLayout(controls)
        requests = QHBoxLayout()
        requests.addWidget(self.help_button)
        requests.addWidget(self.upgrade_button)
        integrated = QPushButton("查看已整合清单")
        integrated.clicked.connect(self.show_integrated)
        requests.addWidget(integrated)
        layout.addLayout(requests)
        self.contact_note = QLabel(
            "点击按钮会把请求登记到本机队列，工程排查交DeepSeek，量策复盘交Codex；启动协作时处理，不设置定时任务。"
            "这不是即时通话；本机文件和任务可用时才能处理。"
            "下面显示真实提交与处理状态，提交不代表已经升级或开启交易。"
        )
        self.contact_note.setWordWrap(True)
        layout.addWidget(self.contact_note)
        self.request_receipt = QLabel("尚未在本窗口提交请求。")
        self.request_receipt.setWordWrap(True)
        layout.addWidget(self.request_receipt)
        self.request_table = QTableWidget(0, 5)
        self.request_table.setHorizontalHeaderLabels(
            ["提交时间（UTC）", "用途", "问题", "处理状态", "请求编号"]
        )
        self.request_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.request_table.setMinimumHeight(180)
        self.request_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.request_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.request_table)
        self.collection_label = QLabel()
        self.collection_label.setWordWrap(True)
        layout.addWidget(self.collection_label)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["编号", "策略/技术", "类别", "用途", "适用范围", "版本", "实现与证据状态"]
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellClicked.connect(self.show_strategy_details)
        self.library_split = QSplitter(Qt.Orientation.Vertical)
        self.library_split.setChildrenCollapsible(False)
        self.library_split.setHandleWidth(8)
        self.library_split.setMinimumHeight(460)
        self.table.setMinimumHeight(220)
        self.library_split.addWidget(self.table)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(130)
        self.details.setPlaceholderText("点选上方条目，查看所需数据、失败风险和验证要求。")
        self.library_split.addWidget(self.details)
        self.library_split.setSizes([300, 160])
        layout.addWidget(self.library_split, 1)
        self.note = QLabel(
            "S1 是统一研究基线，不是把90种方法一起下单。实际研究运行只调用明确登记的插件；"
            "参数规则不等于训练出的预测模型。数据或费用不完整时禁止晋级，正式准入目前为空。"
        )
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        open_button = QPushButton("查看 S1 说明与证据目录")
        open_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(ROOT / "docs/research/S1")))
        )
        layout.addWidget(open_button)
        self.reload()
        self._collection_timer = QTimer(self)
        self._collection_timer.timeout.connect(self.refresh_collection)
        self._collection_timer.start(5000)
        self.refresh_collection()

    def start_collection(self):
        from execution.service import latest_history_path

        try:
            state = self.collector.status()
            current = observations(paper_path=latest_history_path())
            self.collector.start(current, threshold=self.threshold.value())
            if not state["enabled"] or time.time_ns() // 1_000_000 - state["heartbeat_ms"] > 90_000:
                spawn_collector()
            self.refresh_collection()
        except RuntimeError:
            self.collection_label.setText(
                "后台收集任务未能启动或仍在退出；记录已保留，请稍后重试。"
            )
        except (OSError, ValueError, KeyError):
            self.collection_label.setText(
                "部分输入无法核验，未把它算作已收集；请复制问题请求供检查。"
            )

    def request_help(self):
        self.submit_request("USER_REQUESTED_ENGINEERING_REVIEW", "ENGINEERING_HELP")

    def request_upgrade(self):
        self.submit_request("USER_REQUESTED_ITERATION_REVIEW", "ITERATION_REVIEW")

    def submit_request(self, reason, category):
        try:
            request = self.collector.request_review(reason, category=category)
            owner = "DeepSeek" if category == "ENGINEERING_HELP" else "Codex"
            self.request_receipt.setText(
                f"请求已登记，编号 {request['id']}。等待{owner}检查；"
                "重复点击同一待处理事项不会产生多个请求。可复制待处理请求发到当前聊天以便立即处理。"
            )
        except (OSError, ValueError, sqlite3.Error):
            self.request_receipt.setText(
                "本次请求未能登记，请复制问题发到当前聊天；不能视为已提交。"
            )
        self.refresh_collection()

    def show_integrated(self):
        try:
            load_baseline()
            self.details.setPlainText(
                (ROOT / "docs/research/S1/IntegrationStatus.md").read_text(encoding="utf-8")
            )
        except (OSError, ValueError, KeyError):
            self.details.setPlainText("整合清单核验失败，请勿据此判断已部署或准入。")

    def save_threshold(self):
        self.collector.update(threshold=self.threshold.value())
        self.refresh_collection()

    def copy_requests(self):
        requests = self.collector.status()["pending_requests"]
        text = (
            "请按 AGENTS.md 检查量策 S1 收集队列，处理待复盘和工程问题；"
            "核验原证据，禁止按数量直接晋级。队列目录：" + str(self.collector.folder)
        )
        if requests:
            text += "\n请求编号：" + ", ".join(r["id"] for r in requests)
        QApplication.clipboard().setText(text)

    def refresh_collection(self):
        state = self.collector.status()
        fresh = 0 <= time.time_ns() // 1_000_000 - state["heartbeat_ms"] < 90_000
        running = state["enabled"] and fresh
        self.collection_label.setText(
            ("收集中" if running else "等待收集服务" if state["enabled"] else "未开始/已暂停")
            + f"；资料共 {state['total_records']} 条；"
            + f"新增可复盘 {state['since_last_review']} / {state['threshold']} 条；"
            + f"待处理请求 {len(state['pending_requests'])} 条。"
            + "旧资料作为背景，不重复计数；普通空仓扫描不凑数量。达到门槛后请求复盘，不自动改模型。"
            + (
                "已有联系配置；工程排查由DeepSeek在启动协作时处理，以下方数据库状态为准。"
                if (self.collector.folder / "CodexConnection.json").is_file()
                else "自动联系尚未配置，可复制请求发到当前聊天。"
            )
        )
        rows = self.collector.request_rows()
        groups = request_groups(rows)
        self.request_table.clearSpans()
        self.request_table.setRowCount(sum(len(group["rows"]) + 1 for group in groups))
        labels = {"PENDING": "待Codex处理", "REVIEWED": "已处理（不代表已升级）"}
        index = 0
        for group in groups:
            header = QTableWidgetItem(
                f"{group['label']} · 待处理 {group['pending']} 条 / 共 {len(group['rows'])} 条"
            )
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            header.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            font = header.font()
            font.setBold(True)
            header.setFont(font)
            self.request_table.setItem(index, 0, header)
            self.request_table.setSpan(index, 0, 1, 5)
            index += 1
            for row in group["rows"]:
                reason = row.get("reason", "")
                problem = (
                    "用户提交的量策升级复盘"
                    if reason == "USER_REQUESTED_ITERATION_REVIEW"
                    else "用户提交的问题排查"
                    if reason == "USER_REQUESTED_ENGINEERING_REVIEW"
                    else "新增证据达到复盘门槛"
                    if reason == "NEW_EVIDENCE_THRESHOLD_REACHED"
                    else "收集服务心跳异常"
                    if reason.startswith("COLLECTOR_HEARTBEAT_STALE:")
                    else "模拟服务心跳异常"
                    if reason.startswith("PAPER_HEARTBEAT_STALE:")
                    else "其他工程或研究请求"
                )
                values = (
                    datetime.fromtimestamp(row["requested_at_ms"] / 1000, UTC).strftime(
                        "%m-%d %H:%M:%S"
                    ),
                    REQUEST_GROUP_LABELS[request_group_key(row)],
                    problem,
                    labels.get(row["state"], "状态待核验"),
                    row["id"][:12],
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 4:
                        item.setToolTip(row["id"])
                    self.request_table.setItem(index, column, item)
                index += 1

    def reload(self):
        try:
            baseline, rows = load_baseline(), strategy_rows()
            self.summary.setText(
                f"量策 {baseline['baseline_id']} · 工程版 {baseline['version']} · 研究体系第"
                f"{baseline['research_generation']}代。知识卡片90张（加密80/未来股票10）；"
                f"已实现插件{len(baseline['research_plugins'])}个，其中专用实验候选"
                f"{sum(bool(p.get('experimental')) for p in baseline['research_plugins'])}个。"
                "具体资格和关联方法见“查看已整合清单”；有代码不代表已通过收益验证。"
            )
            self.table.setRowCount(len(rows))
            self._strategy_rows = rows
            for i, row in enumerate(rows):
                for j, key in enumerate(
                    ("id", "name", "family", "role", "scope_label", "version", "state")
                ):
                    item = QTableWidgetItem(row[key])
                    item.setToolTip(row["details"])
                    self.table.setItem(i, j, item)
        except (OSError, ValueError, KeyError):
            self._strategy_rows = []
            self.details.clear()
            self.table.setRowCount(0)
            self.summary.setText(
                "S1 资料核验未通过，不能据此宣称模型已升级。请检查版本及文件变化。"
            )

    def show_strategy_details(self, row, column):
        if 0 <= row < len(self._strategy_rows):
            self.details.setPlainText(self._strategy_rows[row]["details"])
