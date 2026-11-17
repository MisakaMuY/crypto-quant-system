"""Official-core workspace with the existing controlled demo automation workflow."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QStandardPaths, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.toolkit_service import (
    CAPABILITIES,
    OFFICIAL_URL,
    OPERATIONS,
    local_status,
    prompt_for,
    query_account,
    query_market,
)
from exchange.okx import ENV_FILE
from risk.toolkit_draft import preview

STYLE = """
#Kit, #Kit QWidget { background: #202123; color: #ececec; font-size: 14px; }
#Kit #KitSide { background: #171819; border-right: 1px solid #343638; }
#Kit #KitSide QLabel, #Kit #KitSide QListWidget { background: transparent; }
#Kit QLabel#Hero { font-size: 30px; font-weight: 600; }
#Kit QLabel#KitHeading { font-size: 23px; font-weight: 600; }
#Kit QLabel#KitMuted { color: #a7aaae; }
#Kit QLabel#KitBadge { background: #234438; color: #a3e7c9; border-radius: 12px;
    padding: 7px 14px; font-size: 12px; }
#Kit QFrame#KitCard { background: #292b2d; border: 1px solid #3a3c3f; border-radius: 14px; }
#Kit QFrame#KitCard QLabel { background: transparent; }
#Kit QPushButton { background: #303235; border: 1px solid #45484b; border-radius: 9px;
    padding: 10px 16px; text-align: left; }
#Kit QPushButton:hover { background: #3b3e41; border-color: #72767b; }
#Kit QPushButton#KitPrimary { background: #e5e8e6; color: #1a211e; font-weight: 600; }
#Kit QPushButton:disabled { color: #85888c; background: #26282a; border-color: #393b3e; }
#Kit QListWidget { border: none; outline: none; background: transparent; }
#Kit QListWidget::item { padding: 13px 14px; margin: 3px 0; border-radius: 9px; color: #b5b8bb; }
#Kit QListWidget::item:selected { background: #303235; color: white; }
#Kit QListWidget::item:hover { background: #292b2d; }
#Kit QLineEdit, #Kit QComboBox, #Kit QPlainTextEdit { background: #252729;
    border: 1px solid #45484b; border-radius: 8px; padding: 8px;
    selection-background-color: #397962; }
#Kit QComboBox::drop-down { border: none; width: 24px; }
#Kit QTableWidget { border: 1px solid #414447; background: #252729;
    gridline-color: #3a3c3e; border-radius: 8px; alternate-background-color: #2a2c2f; }
#Kit QHeaderView::section { background: #303235; color: #b8bdc0; padding: 9px; border: none; }
#Kit QScrollArea { border: none; background: transparent; }
#Kit QSplitter::handle { background: #393c3f; width: 6px; }
"""


def label(text: str, name: str = "", wrap: bool = True) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    widget.setObjectName(name)
    return widget


def button(text: str, callback: Callable, primary: bool = False) -> QPushButton:
    widget = QPushButton(text)
    if primary:
        widget.setObjectName("KitPrimary")
    widget.clicked.connect(callback)
    return widget


def card(title: str, text: str) -> tuple[QFrame, QVBoxLayout]:
    box = QFrame()
    box.setObjectName("KitCard")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(22, 20, 22, 20)
    layout.setSpacing(12)
    layout.addWidget(label(title, "CardTitle"))
    layout.addWidget(label(text, "KitMuted"))
    return box, layout


class _Signals(QObject):
    finished = Signal(int, object)
    failed = Signal(int, str)


class _Task(QRunnable):
    def __init__(self, token: int, fn: Callable, signals: _Signals):
        super().__init__()
        self.token, self.fn, self.signals = token, fn, signals

    def run(self):
        try:
            self.signals.finished.emit(self.token, self.fn())
        except Exception:  # noqa: BLE001 — never render raw private API exceptions
            self.signals.failed.emit(self.token, "查询未完成。请检查本地配置、网络或代理后重试。")


class CandleChart(QWidget):
    """Render actual returned OHLCV only. An empty chart is never fabricated."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self.setMinimumHeight(220)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = self.rect().adjusted(12, 18, -85, -25)
        painter.setPen(QPen(QColor("#3b3d40"), 1))
        for i in range(5):
            y = bounds.top() + bounds.height() * i / 4
            painter.drawLine(bounds.left(), int(y), bounds.right(), int(y))
        if not self.rows:
            painter.setPen(QColor("#a7aaae"))
            painter.drawText(
                bounds, Qt.AlignmentFlag.AlignCenter, "读取行情后显示真实K线 · 15分钟 / 最近48根"
            )
            return
        low = min(float(r[3]) for r in self.rows)
        high = max(float(r[2]) for r in self.rows)
        span = max(high - low, 1e-9)

        def y(price):
            return int(bounds.bottom() - (float(price) - low) / span * bounds.height())

        width = bounds.width() / len(self.rows)
        for i, row in enumerate(self.rows):
            _, opened, hi, lo, closed, *_ = row
            x = int(bounds.left() + (i + 0.5) * width)
            color = QColor("#6bcba5" if closed >= opened else "#ec858a")
            painter.setPen(QPen(color, 1))
            painter.drawLine(x, y(hi), x, y(lo))
            painter.fillRect(
                x - max(1, int(width * 0.27)),
                min(y(opened), y(closed)),
                max(2, int(width * 0.54)),
                max(2, abs(y(opened) - y(closed))),
                color,
            )
        painter.setPen(QColor("#adb2b7"))
        painter.drawText(bounds.right() + 10, bounds.top() + 10, f"{high:,.2f}")
        painter.drawText(bounds.right() + 10, bounds.bottom(), f"{low:,.2f}")


class ToolkitPage(QWidget):
    mode_changed = Signal(str)

    def __init__(self, *, env_path: Path = ENV_FILE, start_auto: bool = False):
        super().__init__()
        self.setObjectName("Kit")
        # Offscreen Qt may not enumerate system fallback fonts. Resolve the system
        # font directory through Qt rather than an environment-specific path.
        if "Microsoft YaHei UI" not in QFontDatabase.families():
            for folder in QStandardPaths.standardLocations(
                QStandardPaths.StandardLocation.FontsLocation
            ):
                font_file = Path(folder) / "msyh.ttc"
                if font_file.is_file():
                    QFontDatabase.addApplicationFont(str(font_file))
        self.setFont(QFont("Microsoft YaHei UI", 10))
        self.setStyleSheet(STYLE)
        self.env_path = env_path
        self.automation = None
        self._generation = 0
        self._pending = None
        self._signals = _Signals(self)
        self._signals.finished.connect(self._received)
        self._signals.failed.connect(self._failed)
        self._busy = False
        self.nav = QListWidget()
        self.nav.addItems(
            [
                "自动交易",
                "概览",
                "市场行情",
                "订单草稿",
                "账户与订单",
                "机器人与策略",
                "Skills与连接",
            ]
        )
        self.stack = QStackedWidget()
        self.mode = QComboBox()
        self.mode.addItem("模拟盘 · DEMO", "demo")
        self.mode.addItem("实盘 · LIVE / 只读", "live")
        self.mode.setMinimumWidth(225)
        self.badge = label("模拟环境 · 官方接口", "KitBadge")
        self.status = label("就绪 · 未发起账户或行情查询", "KitMuted")
        self.query_buttons = []
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        side = QFrame()
        side.setObjectName("KitSide")
        side.setMinimumWidth(200)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(18, 28, 18, 24)
        side_layout.addWidget(label("OKX  /  自动交易工作台", "CardTitle"))
        side_layout.addWidget(label("AGENT TRADE KIT", "KitMuted"))
        side_layout.addSpacing(30)
        side_layout.addWidget(self.nav, 1)
        side_layout.addWidget(label("官方接口 · 策略自动运行\n模拟交易与实盘资金分开", "KitMuted"))
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(30, 24, 30, 18)
        top = QHBoxLayout()
        top.addWidget(label("官方接口交易中心", "KitHeading"))
        top.addStretch()
        top.addWidget(self.badge)
        top.addSpacing(12)
        top.addWidget(self.mode)
        body_layout.addLayout(top)
        body_layout.addSpacing(12)
        body_layout.addWidget(self.stack, 1)
        body_layout.addWidget(self.status)
        split = QSplitter()
        split.addWidget(side)
        split.addWidget(body)
        split.setSizes([220, 1120])
        root.addWidget(split)
        for factory in (
            self._automatic,
            self._overview,
            self._market,
            self._trade,
            self._account,
            self._bots,
            self._connection,
        ):
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 12, 4, 16)
            layout.setSpacing(20)
            factory(layout)
            if factory != self._automatic:
                layout.addStretch()
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
        self.nav.currentRowChanged.connect(self._select_section)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.nav.setCurrentRow(0 if start_auto else 1)

    def _automatic(self, layout):
        self.automation_layout = layout
        layout.addWidget(label("策略自动交易", "KitHeading"))
        layout.addWidget(
            label(
                "OKX 官方 core 1.5.1 · USDT永续 · 使用本地API配置\n"
                "读取账户 → 设置预算和策略范围 → 启动 → 查看成交、保护、退出与费用。",
                "KitMuted",
            )
        )
        self.automation_placeholder = label("选择“自动交易”打开控制台；不会自动发单。", "KitMuted")
        layout.addWidget(self.automation_placeholder)

    def _select_section(self, index):
        self.stack.setCurrentIndex(index)
        if index == 0 and self.automation is None:
            from app.pages.okx_trading import OkxTradingPage

            controller = OkxTradingPage(env_path=self.env_path)
            controller.toolkit_button.hide()  # The controller is already inside this workspace.
            controller.exchange_mode.hide()  # One authoritative environment selector above.
            if hasattr(controller, "content_layout"):
                controller.exchange_mode.parentWidget().hide()
                controller.content_layout.itemAt(0).widget().hide()
                controller.content_layout.setContentsMargins(8, 8, 8, 8)
            controller.mode_changed.connect(self.mode_changed.emit)
            controller.exchange_mode.currentIndexChanged.connect(self._controller_mode_changed)
            self.automation = controller
            controller.exchange_mode.setCurrentIndex(self.mode.currentIndex())
            self.automation_placeholder.hide()
            self.automation_layout.insertWidget(2, controller, 1)
            # The controller owns its scroll area; avoid nested scrolling here.
            self.stack.widget(0).takeWidget()
            holder = QWidget()
            outer = QVBoxLayout(holder)
            outer.setContentsMargins(0, 0, 0, 0)
            page = self.automation_layout.parentWidget()
            outer.addWidget(page)
            old = self.stack.widget(0)
            self.stack.removeWidget(old)
            self.stack.insertWidget(0, holder)
            self.stack.setCurrentIndex(0)
            old.deleteLater()

    def _controller_mode_changed(self):
        self.mode.setCurrentIndex(self.automation.exchange_mode.currentIndex())

    def _overview(self, layout):
        layout.addWidget(label("把官方能力，放进你的交易流程。", "Hero"))
        layout.addWidget(
            label(
                "查询市场、核对账户、规划交易。每一步都清楚地知道：\n"
                "现在用的是什么环境，哪些数据已读取，哪些操作仍是草稿。",
                "KitMuted",
            )
        )
        grid = QGridLayout()
        for i, (title, text, action, target) in enumerate(
            [
                (
                    "01  观察市场",
                    "永续行情、15分钟K线与资金费。只显示真实返回的数据。",
                    "打开行情 →",
                    2,
                ),
                (
                    "02  策略自动运行",
                    "连接已保存的模拟账户，设置投入、杠杆与策略范围，查看信号和成交。",
                    "打开自动交易 →",
                    0,
                ),
                (
                    "03  核对账户",
                    "模拟盘及独立实盘只读账户；资金、持仓、挂单与成交。",
                    "查看账户 →",
                    4,
                ),
                (
                    "04  浏览自动化",
                    "了解官方网格、DCA与定投。先整理方案，再核验适用范围。",
                    "查看机器人 →",
                    5,
                ),
            ]
        ):
            box, content = card(title, text)
            content.addWidget(
                button(action, lambda checked=False, n=target: self.nav.setCurrentRow(n))
            )
            grid.addWidget(box, i // 2, i % 2)
        layout.addLayout(grid)
        box, content = card(
            "官方接口与策略自动运行",
            "行情、账户和订单经固定官方core；策略、保护、订单归属和费用账本保留。"
            "自动交易在第一个栏目操作，订单草稿仅供计算，不会接管手工仓位。",
        )
        content.addWidget(
            label(
                "模拟盘可进入正常自动交易流程 · 实盘当前独立只读，尚未通过自动执行准入", "KitMuted"
            )
        )
        layout.addWidget(box)

    def _market(self, layout):
        layout.addWidget(label("市场行情", "KitHeading"))
        row = QHBoxLayout()
        self.symbol = QComboBox()
        for symbol in ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"):
            self.symbol.addItem(symbol)
        row.addWidget(self.symbol)
        read = button("读取公开行情", self._read_market, True)
        self.query_buttons.append(read)
        row.addWidget(read)
        row.addStretch()
        layout.addLayout(row)
        self.market_summary = label("最新价格  —    24小时变化  —    资金费率  —", "CardTitle")
        layout.addWidget(self.market_summary)
        self.chart = CandleChart()
        layout.addWidget(self.chart)
        self.market_stamp = label("尚未查询 · 公开市场数据不代表模拟成交价格", "KitMuted")
        layout.addWidget(self.market_stamp)
        self.market_detail = QPlainTextEdit()
        self.market_detail.setReadOnly(True)
        self.market_detail.setMaximumHeight(145)
        layout.addWidget(self.market_detail)

    def _trade(self, layout):
        layout.addWidget(label("交易工作台", "KitHeading"))
        layout.addWidget(
            label(
                "USDT永续 · 逐仓 · 本地草稿\n"
                "先用止损距离反推名义仓位上限，费用是自填假设，结果不构成下单批准。",
                "KitMuted",
            )
        )
        split = QSplitter()
        form_box, form_layout = card("订单参数", "金额单位统一为USDT；合约张数须由交易所规格换算。")
        form = QFormLayout()
        form.setVerticalSpacing(6)
        self.trade_symbol = QComboBox()
        self.trade_symbol.addItems(["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"])
        self.side = QComboBox()
        self.side.addItem("做多 / BUY", "long")
        self.side.addItem("做空 / SELL", "short")
        self.order_type = QComboBox()
        self.order_type.addItems(["限价单 · 价格待交易所核验", "市价单 · 参考价仅用于估算"])
        form.addRow("交易合约", self.trade_symbol)
        form.addRow("方向", self.side)
        form.addRow("订单类型", self.order_type)
        self.inputs = {}
        for key, title, placeholder in [
            ("equity", "账户权益", "自行填写，不会当作已读取的账户余额"),
            ("risk", "风险比例 %", "0.5"),
            ("leverage", "逐仓杠杆", "3"),
            ("entry", "入场参考价", "填写价格"),
            ("stop", "保护止损价", "必须填写"),
            ("take_profit", "止盈价", "必须填写"),
            ("cost_bps", "总成本预留 bps", "含双边手续费、滑点和资金费假设"),
        ]:
            edit = QLineEdit()
            edit.setMaxLength(32)
            edit.setMaximumHeight(34)
            edit.setPlaceholderText(placeholder)
            if key in {"risk", "leverage"}:
                edit.setText(placeholder)
            self.inputs[key] = edit
            form.addRow(title, edit)
        self.hold = QComboBox()
        self.hold.addItems(["最长持仓 30分钟", "最长持仓 1小时", "最长持仓 4小时"])
        form.addRow("离场时限", self.hold)
        for combo in (self.trade_symbol, self.side, self.order_type, self.hold):
            combo.setMaximumHeight(34)
        form_layout.addLayout(form)
        form_layout.addWidget(button("计算并生成草稿", self._preview, True))
        review, review_layout = card("交易检查单", "尚未生成草稿 · 未发送任何订单")
        self.trade_review = QPlainTextEdit()
        self.trade_review.setReadOnly(True)
        self.trade_review.setMinimumHeight(310)
        self.trade_review.setPlainText(
            "填写左侧参数后生成风险与费用摘要。\n\n"
            "仍须独立核验：\n• 合约面值、精度与最小量\n"
            "• 止损先于强平及缓冲\n• 交易所端reduce-only保护\n"
            "• 当日亏损、连续亏损和已有暴露\n• 最长持仓退出与订单幂等"
        )
        review_layout.addWidget(self.trade_review)
        self.submit = button("提交订单 · 尚未接通执行风控", lambda: None)
        self.submit.setEnabled(False)
        review_layout.addWidget(self.submit)
        review_layout.addWidget(button("复制交易草稿给Codex", self._copy_draft))
        split.addWidget(form_box)
        split.addWidget(review)
        split.setSizes([510, 510])
        layout.addWidget(split)
        for edit in self.inputs.values():
            edit.textChanged.connect(self._invalidate_draft)
        for combo in (self.trade_symbol, self.side, self.order_type, self.hold):
            combo.currentIndexChanged.connect(self._invalidate_draft)
        self._draft = None

    def _account(self, layout):
        layout.addWidget(label("账户与订单", "KitHeading"))
        layout.addWidget(
            label(
                "只在点击查询后读取所选环境。实盘使用独立只读凭证；"
                "切换环境会清空旧结果。订单表是账户范围，不代表本程序归属。",
                "KitMuted",
            )
        )
        row = QHBoxLayout()
        self.operation = QComboBox()
        for key, (title, _) in OPERATIONS.items():
            self.operation.addItem(title, key)
        row.addWidget(self.operation)
        read = button("查询所选账户", self._read_account, True)
        self.query_buttons.append(read)
        row.addWidget(read)
        row.addStretch()
        layout.addLayout(row)
        self.account_summary = label("尚未查询 · 不把未读取的数据显示为零余额", "CardTitle")
        layout.addWidget(self.account_summary)
        self.account_table = QTableWidget()
        self.account_table.setMinimumHeight(300)
        self.account_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.account_table.setAlternatingRowColors(True)
        self.account_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.account_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.account_table)
        self.account_stamp = label("没有账户查询记录", "KitMuted")
        layout.addWidget(self.account_stamp)
        box, _ = card(
            "订单操作边界",
            "官方提供撤单、改单、平仓和保护单管理。"
            "本工作台目前仅展示查询结果，不提供可执行的订单管理按钮。"
            "避免在未核验订单归属时干预原自动交易服务。",
        )
        layout.addWidget(box)

    def _bots(self, layout):
        layout.addWidget(label("机器人与策略", "KitHeading"))
        layout.addWidget(
            label(
                "官方机器人运行在欧易服务器上。各产品和地区的模拟盘支持情况需单独核验。"
                "下方为能力目录与方案整理，不创建或启动机器人。",
                "KitMuted",
            )
        )
        grid = QGridLayout()
        for i, (title, detail) in enumerate(
            [
                (
                    "网格 / GRID",
                    "现货与合约网格、价格上下界、网格数量、运行收益、止盈止损与停止方式。",
                ),
                ("DCA / 马丁", "现货与合约DCA、首单与安全单、加仓间距及资金需求。加仓会放大敞口。"),
                ("智能组合", "多资产权重、自动再平衡、投资额及组合持仓。当前项目聚焦USDT永续。"),
                ("定期买入", "按周期买入指定资产，设定币种权重与单期金额。属于官方能力，未部署。"),
            ]
        ):
            box, content = card(title, detail)
            content.addWidget(label("官方支持 · 本应用未接通创建", "KitMuted"))
            content.addWidget(
                button(
                    "整理研究问题",
                    lambda checked=False, t=title: self._copy_topic(
                        f"说明{t}的参数、资金风险及模拟盘支持范围，整理研究方案"
                    ),
                )
            )
            grid.addWidget(box, i // 2, i % 2)
        layout.addLayout(grid)
        box, content = card(
            "交给Codex进一步研究",
            "这里生成任务描述并复制到剪贴板，"
            "不会在应用中假装已经接入聊天模型，也不会自动调用任何交易工具。",
        )
        self.topic = QLineEdit()
        self.topic.setPlaceholderText("例如：比较网格与突破策略各自适用的市场环境")
        self.topic.setMaxLength(1200)
        content.addWidget(self.topic)
        content.addWidget(button("复制研究任务", lambda: self._copy_topic(self.topic.text())))
        layout.addWidget(box)

    def _connection(self, layout):
        layout.addWidget(label("Skills与连接", "KitHeading"))
        self.install_label = label("本机工具状态尚未检查；安装不等于账户已连接。", "CardTitle")
        layout.addWidget(self.install_label)
        read = button("检查本机安装", lambda: self._start(local_status, self._show_local))
        self.query_buttons.append(read)
        layout.addWidget(read)
        self.skills_table = QTableWidget(0, 4)
        self.skills_table.setHorizontalHeaderLabels(
            ["功能", "官方Skill", "官方能力", "应用接入状态"]
        )
        self.skills_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.skills_table.setMinimumHeight(390)
        self.skills_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.skills_table.horizontalHeader().setStretchLastSection(True)
        for i, row in enumerate(CAPABILITIES):
            self.skills_table.insertRow(i)
            for j, value in enumerate(row):
                self.skills_table.setItem(i, j, QTableWidgetItem(value))
        layout.addWidget(self.skills_table)
        box, content = card(
            "账户配置 · 只保存在本地.env",
            "不会读取或展示密钥原文。"
            "工具安装和账户授权是两个独立步骤。实盘查询不会借用模拟盘密钥。",
        )
        content.addWidget(label(f"当前凭证文件：{self.env_path}", "KitMuted"))
        content.addWidget(
            label(
                "模拟盘：OKX_API_KEY / OKX_API_SECRET / OKX_API_PASSPHRASE\n"
                "实盘只读：OKX_LIVE_READ_API_KEY / OKX_LIVE_READ_API_SECRET / "
                "OKX_LIVE_READ_API_PASSPHRASE\n"
                "实盘密钥仅开读取权限；本界面无实盘执行路径。"
                "如仅配置了~/.okx/.env，请按项目变量名在本地手动配置，应用不自动复制密钥。",
                "KitMuted",
            )
        )
        content.addWidget(
            button("打开OKX官方仓库", lambda: QDesktopServices.openUrl(QUrl(OFFICIAL_URL)))
        )
        layout.addWidget(box)

    def _mode_changed(self):
        if self.automation is not None:
            controller = self.automation
            if controller._check_process is not None or controller._resume_process is not None:
                self.mode.blockSignals(True)
                self.mode.setCurrentIndex(controller.exchange_mode.currentIndex())
                self.mode.blockSignals(False)
                self.status.setText("账户核验尚未结束，请完成后再切换环境。")
                return
            controller.exchange_mode.setCurrentIndex(self.mode.currentIndex())
        self._generation += 1
        self._draft = None
        self.trade_review.setPlainText("环境已切换。请重新检查参数并生成该环境的交易草稿。")
        self.account_table.setRowCount(0)
        self.account_summary.setText("环境已切换 · 尚未查询该账户")
        self.account_stamp.setText("旧环境查询结果已清除")
        self.badge.setText(
            "模拟环境 · 官方接口"
            if self.mode.currentData() == "demo"
            else "真实资金账户 · 仅查询 / 草稿"
        )
        self.badge.setStyleSheet(
            "color: #f2c78d; background: #493a27; border-radius: 12px; padding: 7px 14px;"
            if self.mode.currentData() == "live"
            else ""
        )
        self.status.setText("环境已切换；旧请求即使返回也不会写入新环境结果。")

    def _start(self, fn, callback):
        if self._busy:
            return
        self._busy = True
        self._pending = (self._generation, callback)
        for widget in self.query_buttons:
            widget.setEnabled(False)
        self.status.setText("正在读取，请稍候… 界面可继续操作；不会发送交易请求。")
        QThreadPool.globalInstance().start(_Task(self._generation, fn, self._signals))

    def _done(self):
        self._busy = False
        for widget in self.query_buttons:
            widget.setEnabled(True)

    def _received(self, token, result):
        self._done()
        if token != self._generation:
            return
        self._pending[1](result)
        self.status.setText("查询结束 · " + datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"))

    def _failed(self, token, message):
        self._done()
        if token == self._generation:
            self.status.setText(message)

    def _read_market(self):
        symbol = self.symbol.currentText()
        self._start(lambda: query_market(symbol), self._show_market)

    def _show_market(self, report):
        def number(value, suffix=""):
            return "—" if value is None else f"{float(value):,.4f}{suffix}"

        funding = report.get("funding")
        self.market_summary.setText(
            f"{report['symbol']}   {number(report.get('last'))} USDT\n"
            f"24h变化 {number(report.get('change'), '%')}   "
            f"资金费率 {number(None if funding is None else funding * 100, '%')}"
        )
        self.chart.rows = report.get("candles", [])
        self.chart.update()
        self.market_stamp.setText(
            "来源：OKX / ccxt · " + report["observed"] + " · 末根K线可能尚未收盘"
        )
        self.market_detail.setPlainText(
            f"24h最高：{report.get('high')}\n24h最低：{report.get('low')}\n"
            "公开行情与账户模式独立。手动刷新，无自动交易触发。"
        )

    def _read_account(self):
        operation, mode = self.operation.currentData(), self.mode.currentData()
        self.account_table.setRowCount(0)
        self.account_summary.setText("正在查询所选账户；旧结果已清除…")
        self._start(
            lambda: query_account(operation, mode, self.env_path),
            lambda report: self._show_account(report, operation),
        )

    def _show_account(self, report, operation):
        if not report.get("connected"):
            self.account_summary.setText("账户未连接或读取失败 · 不表示余额为零")
            self.account_stamp.setText("状态：" + report.get("reason", "UNKNOWN"))
            return
        self.account_summary.setText(
            f"账户权益 {report.get('equity_usdt', '—')} USDT   /   "
            f"可用 {report.get('available_usdt', '—')} USDT"
        )
        rows = report.get("positions", []) if operation == "positions" else report.get("rows", [])
        if operation == "balance":
            rows = [
                {
                    "资产": "USDT",
                    "权益": report.get("equity_usdt"),
                    "可用": report.get("available_usdt"),
                    "未实现盈亏": report.get("unrealized_pnl_usdt"),
                }
            ]
        keys = list(dict.fromkeys(key for row in rows for key in row))
        self.account_table.setColumnCount(len(keys))
        names = {
            "instId": "合约",
            "ordId": "订单ID",
            "side": "买卖",
            "posSide": "持仓方向",
            "ordType": "订单类型",
            "px": "价格",
            "sz": "数量/张",
            "state": "状态",
            "fillPx": "成交价",
            "fillSz": "成交量/张",
            "fee": "手续费",
            "feeCcy": "费用币种",
            "ts": "时间戳UTC(ms)",
            "instrument": "合约",
            "signed_contracts": "持仓/张",
            "position_side": "持仓方向",
            "mark_price": "标记价",
            "unrealized_pnl_usdt": "浮盈亏USDT",
            "return_percent": "持仓收益率%",
            "ownership": "程序归属未核验",
        }
        self.account_table.setHorizontalHeaderLabels([names.get(key, key) for key in keys])
        self.account_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, key in enumerate(keys):
                value = row.get(key)
                self.account_table.setItem(
                    i, j, QTableWidgetItem("—" if value is None else str(value))
                )
        self.account_stamp.setText(
            f"{report['mode'].upper()} · {len(rows)}条 · 查询完成于 "
            + datetime.now(UTC).strftime("%H:%M:%S UTC")
            + " · 首页快照，不是完整历史；不推断程序归属"
        )

    def _show_local(self, report):
        self.install_label.setText(
            f"OKX CLI  {report['version']}   /   检测到 {len(report['skills'])} 个独立官方Skill"
        )

    def _invalidate_draft(self):
        self._draft = None
        self.trade_review.setPlainText("参数已变化。请重新生成草稿，旧计算结果已作废。")

    def _preview(self):
        self._draft = None
        values = {key: edit.text().strip() for key, edit in self.inputs.items()}
        values["side"] = self.side.currentData()
        try:
            result = preview(values)
        except ValueError as error:
            self.trade_review.setPlainText(str(error))
            return
        self._draft = {
            "mode": self.mode.currentData(),
            "instrument": self.trade_symbol.currentText(),
            "order_type": self.order_type.currentText(),
            "holding_limit": self.hold.currentText(),
            "inputs": values,
            "estimate": result,
            "trade_authorization": False,
        }
        self.trade_review.setPlainText(
            f"{self.mode.currentText()} · {self.trade_symbol.currentText()}\n"
            f"{self.side.currentText()} · 逐仓\n\n"
            f"风险预算上限：{result['risk_budget']} USDT\n"
            f"名义仓位估算上限：{result['notional_cap']} USDT\n"
            f"保证金估算：{result['margin_estimate']} USDT\n"
            f"成本预留：{result['cost_reserve']} USDT\n"
            f"估算止损损失（含成本）：{result['estimated_loss']} USDT\n"
            f"止损距离：{result['stop_percent']}%\n毛价格盈亏比：{result['reward_risk']}\n\n"
            "以上按自填权益和成本估算，不是交易所报价或最大亏损保证。\n\n"
            "未通过执行检查：合约面值/最小量、精度、强平缓冲、已有暴露、"
            "熔断、reduce-only保护、时限退出及幂等。\n\n"
            "草稿不能提交。实盘尚未取得执行准入。"
        )

    def _copy_draft(self):
        if self._draft is None:
            self.status.setText("请先生成当前参数的有效草稿。")
            return
        QGuiApplication.clipboard().setText(
            "请核对下面的交易草稿，不执行交易：\n"
            + json.dumps(self._draft, ensure_ascii=False, indent=2)
        )
        self.status.setText("草稿已复制。粘贴到Codex继续核对；未发送任何订单。")

    def _copy_topic(self, topic):
        if not topic.strip():
            self.status.setText("请先填写研究问题。")
            return
        QGuiApplication.clipboard().setText(prompt_for(topic.strip(), self.mode.currentData()))
        self.status.setText("任务描述已复制，请粘贴到Codex。应用没有启动聊天或交易任务。")


class ToolkitDialog(QDialog):
    def __init__(self, parent=None, *, env_path: Path = ENV_FILE):
        super().__init__(parent)
        self.setWindowTitle("OKX 官方工具工作台")
        self.resize(1380, 900)
        self.setMinimumSize(1050, 700)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.page = ToolkitPage(env_path=env_path)
        layout.addWidget(self.page)
