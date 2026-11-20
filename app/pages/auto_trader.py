"""OKX-App-aligned automated trading workbench (v2 default landing page)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from trader.config import DEFAULT_SETTINGS_PATH, TraderSettings
from trader.engine import AutoTradingEngine, EngineSnapshot, available_strategies
from trader.okx_client import DEFAULT_ENV_PATH

DARK_STYLE = """
#AutoTrader { background: #1c1d20; color: #eceeef; font-size: 13px; }
#AutoTrader QWidget { color: #eceeef; font-size: 13px; }
#AutoTrader QLabel, #AutoTrader QCheckBox { background: transparent; }
#AutoTrader QGroupBox {
    background: #24262a; border: 1px solid #35383e; border-radius: 10px;
    margin-top: 12px; padding: 14px 12px 10px 12px; font-weight: 600; color: #d6dae0;
}
#AutoTrader QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; background: #24262a; }
#AutoTrader QFrame#TopBar {
    background: #24262a; border: 1px solid #35383e; border-radius: 10px;
}
#AutoTrader QFrame#TopBar QWidget { background: transparent; }
#AutoTrader QLabel#MetricVal { font-size: 16px; font-weight: 700; color: #ffffff; }
#AutoTrader QLabel#MetricKey { font-size: 11px; color: #9aa0a8; }
#AutoTrader QLabel#BadgeDemo {
    background: #1f4033; color: #7ee2b8; border-radius: 8px; padding: 5px 10px; font-weight: 600;
}
#AutoTrader QLabel#BadgeLive {
    background: #5c2626; color: #ffb3b3; border-radius: 8px; padding: 5px 10px; font-weight: 700;
}
#AutoTrader QPushButton {
    background: #30333a; color: #eceeef; border: 1px solid #454952; border-radius: 8px;
    padding: 7px 14px; font-weight: 600;
}
#AutoTrader QPushButton:hover { background: #3b3f47; border-color: #6b717e; }
#AutoTrader QPushButton:disabled { background: #26282c; color: #757a82; border-color: #35383e; }
#AutoTrader QPushButton#StartBtn { background: #1d8f68; border-color: #25a87b; color: #ffffff; }
#AutoTrader QPushButton#StartBtn:hover { background: #23a478; }
#AutoTrader QPushButton#StartBtn[state="starting"],
#AutoTrader QPushButton#StartBtn[state="starting"]:disabled {
    background: #1b5e47; border-color: #257a5d; color: #c7f0df;
}
#AutoTrader QPushButton#StartBtn[state="running"],
#AutoTrader QPushButton#StartBtn[state="running"]:disabled {
    background: #194d3a; border-color: #2db884; color: #7ee2b8;
}
#AutoTrader QPushButton#SaveBtn[saved="true"] {
    background: #1f4033; border-color: #2db884; color: #7ee2b8;
}
#AutoTrader QPushButton#SaveBtn[saved="true"]:hover {
    background: #244d3d; border-color: #3bd198;
}
#AutoTrader QPushButton#StopBtn { background: #b83b3b; border-color: #d14b4b; color: #ffffff; }
#AutoTrader QPushButton#StopBtn:hover { background: #cc4444; }
#AutoTrader QPushButton#DangerSmall {
    background: #5a2626; border: 1px solid #8a3a3a; color: #ffcccc; padding: 0px 10px; border-radius: 6px;
}
#AutoTrader QPushButton#DangerSmall:hover {
    background: #733030; border-color: #a84747;
}
#AutoTrader QLineEdit, #AutoTrader QComboBox, #AutoTrader QSpinBox, #AutoTrader QDoubleSpinBox {
    background: #191a1d; color: #eceeef; border: 1px solid #40444d; border-radius: 6px; padding: 5px 8px;
}
#AutoTrader QTabWidget::pane { border: 1px solid #35383e; border-radius: 8px; background: #24262a; }
#AutoTrader QTabBar::tab {
    background: #24262a; color: #9ea4ad; padding: 9px 16px; border-top-left-radius: 8px;
    border-top-right-radius: 8px; margin-right: 3px; border: 1px solid #35383e;
}
#AutoTrader QTabBar::tab:selected { background: #30333a; color: #ffffff; font-weight: 600; }
#AutoTrader QTableWidget {
    background: #1e2024; color: #eceeef; border: none; gridline-color: #2f3238;
    alternate-background-color: #23262b;
}
#AutoTrader QHeaderView::section {
    background: #2b2e34; color: #b9bec7; padding: 7px; border: none; font-weight: 600;
}
#AutoTrader QPlainTextEdit {
    background: #151619; color: #d0d6df; border: none; font-family: Consolas, monospace; font-size: 12px;
}
#AutoTrader QScrollArea { border: none; background: transparent; }
"""


class _Bridge(QObject):
    log_received = Signal(str)
    snapshot_received = Signal(object)
    action_done = Signal(str, object)
    action_failed = Signal(str, str)


class _Worker(QRunnable):
    def __init__(self, tag: str, fn, bridge: _Bridge) -> None:
        super().__init__()
        self.tag = tag
        self.fn = fn
        self.bridge = bridge

    def run(self) -> None:
        try:
            res = self.fn()
            self.bridge.action_done.emit(self.tag, res)
        except Exception as exc:  # noqa: BLE001
            self.bridge.action_failed.emit(self.tag, str(exc))


class AutoTraderPage(QWidget):
    mode_changed = Signal(str)

    def __init__(
        self,
        env_path: Path = DEFAULT_ENV_PATH,
        settings_path: Path = DEFAULT_SETTINGS_PATH,
    ) -> None:
        super().__init__()
        self.setObjectName("AutoTrader")
        self.setStyleSheet(DARK_STYLE)
        self.env_path = env_path
        self.settings_path = settings_path
        self._settings_saved = self.settings_path.exists()
        self._loading_settings = False
        self._applied_ui_snapshot: TraderSettings | None = None
        self._starting = False
        self._stopping = False
        self.settings = TraderSettings.load(self.settings_path)

        self._bridge = _Bridge()
        self._bridge.log_received.connect(self._append_log)
        self._bridge.snapshot_received.connect(self._apply_snapshot)
        self._bridge.action_done.connect(self._on_action_done)
        self._bridge.action_failed.connect(self._on_action_failed)

        self.engine = AutoTradingEngine(
            self.settings,
            env_path=self.env_path,
            on_log=self._bridge.log_received.emit,
            on_snapshot=self._bridge.snapshot_received.emit,
        )

        self._build_ui()
        self._connect_settings_dirty_signals()
        self._load_settings_into_ui()

        # Periodic light UI refresh when engine is idle (only updates when user clicks refresh or running)
        self._ui_timer = QTimer(self)
        self._ui_timer.timeout.connect(self._sync_running_buttons)
        self._ui_timer.start(1000)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # ---- Top Account & Control Bar ----
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(16, 12, 16, 12)
        top_layout.setSpacing(16)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("模拟盘 (OKX Demo)", "demo")
        self.mode_combo.addItem("实盘 (OKX Live)", "live")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_combo_changed)
        top_layout.addWidget(self.mode_combo)

        self.mode_badge = QLabel("模拟盘 · 未运行")
        self.mode_badge.setObjectName("BadgeDemo")
        top_layout.addWidget(self.mode_badge)

        self.metric_equity = self._metric_widget("账户权益 (USDT)", "—")
        self.metric_avail = self._metric_widget("可用保证金", "—")
        self.metric_pnl = self._metric_widget("今日已实现盈亏", "—")
        self.metric_pos = self._metric_widget("持仓 / 模式", "—")
        for w, _ in (self.metric_equity, self.metric_avail, self.metric_pnl, self.metric_pos):
            top_layout.addWidget(w)

        top_layout.addStretch(1)

        self.btn_refresh = QPushButton("刷新账户")
        self.btn_refresh.clicked.connect(self._refresh_account)
        top_layout.addWidget(self.btn_refresh)

        self.btn_test = QPushButton("管道自测")
        self.btn_test.setToolTip("仅模拟盘：市价开最小单+附带止盈止损，确认后自动平仓")
        self.btn_test.clicked.connect(self._run_pipeline_test)
        top_layout.addWidget(self.btn_test)

        self.btn_start = QPushButton("▶ 启动自动交易")
        self.btn_start.setObjectName("StartBtn")
        self.btn_start.clicked.connect(self._start_engine)
        top_layout.addWidget(self.btn_start)

        self.btn_stop = QPushButton("⏹ 停止")
        self.btn_stop.setObjectName("StopBtn")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_engine)
        top_layout.addWidget(self.btn_stop)

        root.addWidget(top_bar)

        # ---- Main Split: Left Config Panel | Right Live Tabs ----
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)
        splitter.setChildrenCollapsible(False)

        self.left_scroll = QScrollArea()
        self.left_scroll.setWidgetResizable(True)
        self.left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.left_scroll.setMinimumWidth(395)
        self.left_scroll.setMaximumWidth(500)
        self.left_scroll.setWidget(self._build_settings_panel())
        splitter.addWidget(self.left_scroll)

        splitter.addWidget(self._build_monitor_tabs())
        splitter.setSizes([415, 885])
        root.addWidget(splitter, 1)

    def _metric_widget(self, title: str, initial: str) -> tuple[QWidget, QLabel]:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(2)
        k = QLabel(title)
        k.setObjectName("MetricKey")
        v = QLabel(initial)
        v.setObjectName("MetricVal")
        lay.addWidget(k)
        lay.addWidget(v)
        return box, v

    def _build_settings_panel(self) -> QWidget:
        panel = QWidget()
        panel.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 6, 8)
        lay.setSpacing(10)

        # Group 1: OKX Contract & Order Settings
        g_order = QGroupBox("合约与下单设置（与欧易 App 对齐）")
        f1 = QFormLayout(g_order)
        f1.setSpacing(8)
        f1.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.cb_margin = QComboBox()
        self.cb_margin.addItem("逐仓 (Isolated)", "isolated")
        self.cb_margin.addItem("全仓 (Cross)", "cross")
        f1.addRow("保证金模式", self.cb_margin)

        self.sp_leverage = QSpinBox()
        self.sp_leverage.setRange(1, 100)
        self.sp_leverage.setSuffix(" x")
        f1.addRow("杠杆倍数", self.sp_leverage)

        self.cb_order_type = QComboBox()
        self.cb_order_type.addItem("市价委托 (Market)", "market")
        self.cb_order_type.addItem("限价委托 (Limit)", "limit")
        f1.addRow("入场方式", self.cb_order_type)

        self.cb_sizing = QComboBox()
        self.cb_sizing.addItem("按权益风险比例 (%)", "risk_pct")
        self.cb_sizing.addItem("固定保证金 (USDT)", "fixed_usdt")
        f1.addRow("仓位计算", self.cb_sizing)

        self.sp_risk_pct = QDoubleSpinBox()
        self.sp_risk_pct.setRange(0.1, 100.0)
        self.sp_risk_pct.setSingleStep(0.5)
        self.sp_risk_pct.setSuffix(" %")
        f1.addRow("单笔风险比例", self.sp_risk_pct)

        self.sp_fixed_margin = QDoubleSpinBox()
        self.sp_fixed_margin.setRange(1.0, 100000.0)
        self.sp_fixed_margin.setSingleStep(10.0)
        self.sp_fixed_margin.setSuffix(" USDT")
        f1.addRow("单笔固定保证金", self.sp_fixed_margin)

        self.sp_max_pos = QSpinBox()
        self.sp_max_pos.setRange(1, 20)
        f1.addRow("最大同时持仓数", self.sp_max_pos)
        lay.addWidget(g_order)

        # Group 2: Protection & Risk Toggles (all user-selectable)
        g_risk = QGroupBox("止盈止损与可选风控")
        v2 = QVBoxLayout(g_risk)
        v2.setSpacing(7)
        self.chk_sl = QCheckBox("开仓自动挂交易所端止损 (Mark Price)")
        self.chk_tp = QCheckBox("开仓自动挂交易所端止盈 (按策略 target_r)")
        self.chk_sl_liq = QCheckBox("止损必须在强平价之前")
        self.chk_auto_lev = QCheckBox("止损较宽时自动降杠杆适配（避免强平拒单）")
        self.chk_hold = QCheckBox("达到策略最长持仓时间自动平仓")
        self.chk_stag = QCheckBox("持仓停滞未走出空间自动平仓")
        self.chk_sig_exit = QCheckBox("策略出现反向/离场信号自动平仓")
        self.chk_one_per_sym = QCheckBox("同一合约只保留 1 个仓位")
        for c in (
            self.chk_sl,
            self.chk_tp,
            self.chk_sl_liq,
            self.chk_auto_lev,
            self.chk_hold,
            self.chk_stag,
            self.chk_sig_exit,
            self.chk_one_per_sym,
        ):
            v2.addWidget(c)

        row_day = QHBoxLayout()
        self.chk_daily_stop = QCheckBox("启用日亏停机")
        self.sp_daily_stop = QDoubleSpinBox()
        self.sp_daily_stop.setRange(0.5, 100.0)
        self.sp_daily_stop.setSuffix(" %")
        self.sp_daily_stop.setFixedWidth(120)
        row_day.addWidget(self.chk_daily_stop)
        row_day.addStretch(1)
        row_day.addWidget(self.sp_daily_stop)
        v2.addLayout(row_day)

        row_consec = QHBoxLayout()
        self.chk_consec_stop = QCheckBox("启用连亏停机")
        self.sp_consec_stop = QSpinBox()
        self.sp_consec_stop.setRange(1, 50)
        self.sp_consec_stop.setSuffix(" 单")
        self.sp_consec_stop.setFixedWidth(120)
        row_consec.addWidget(self.chk_consec_stop)
        row_consec.addStretch(1)
        row_consec.addWidget(self.sp_consec_stop)
        v2.addLayout(row_consec)
        lay.addWidget(g_risk)

        # Group 3: Universe & Strategies
        g_strat = QGroupBox("交易币池与策略选择")
        v3 = QVBoxLayout(g_strat)
        v3.setSpacing(7)
        f3 = QFormLayout()
        f3.setSpacing(8)
        f3.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.cb_sel_mode = QComboBox()
        self.cb_sel_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_sel_mode.setMinimumContentsLength(10)
        self.cb_sel_mode.addItem("智能择策（29策略滚动自动选Top-K）", "adaptive")
        self.cb_sel_mode.addItem("经典手动勾选（仅用下方勾选）", "classic")
        self.cb_sel_mode.setToolTip("智能择策：单币量化画像 + 29策略滚动实证自动选 Top-K；经典模式：仅运行下方手动勾选的策略")
        f3.addRow("择策模式", self.cb_sel_mode)

        self.sp_top_k = QSpinBox()
        self.sp_top_k.setRange(0, 8)
        self.sp_top_k.setSpecialValueText("自动动态 (0~8个)")
        self.sp_top_k.setSuffix(" 个/币")
        self.sp_top_k.setToolTip(
            "0=自动动态：每30分钟或在行情状态切换/剧烈波动/止损平仓时自动重扫29策略，按达标质量动态选0~8个策略；"
            "也可手动设为1~8固定数量"
        )
        f3.addRow("智能择策策略数", self.sp_top_k)

        self.ed_fixed_symbols = QLineEdit()
        self.ed_fixed_symbols.setPlaceholderText("BTC-USDT-SWAP, ETH-USDT-SWAP")
        f3.addRow("固定币种", self.ed_fixed_symbols)

        self.sp_top_n = QSpinBox()
        self.sp_top_n.setRange(0, 30)
        self.sp_top_n.setSuffix(" 个")
        f3.addRow("成交额自动前N", self.sp_top_n)

        self.sp_poll = QSpinBox()
        self.sp_poll.setRange(5, 300)
        self.sp_poll.setSuffix(" 秒")
        f3.addRow("轮询间隔", self.sp_poll)
        v3.addLayout(f3)

        self.chk_regime = QCheckBox("启用行情状态自动路由（趋势/震荡/过渡）")
        v3.addWidget(self.chk_regime)

        self.strategy_checks: dict[str, QCheckBox] = {}
        for sid, label in available_strategies():
            chk = QCheckBox(label)
            self.strategy_checks[sid] = chk
            v3.addWidget(chk)
        lay.addWidget(g_strat)

        self.btn_save = QPushButton("保存并应用设置")
        self.btn_save.setObjectName("SaveBtn")
        self.btn_save.clicked.connect(self._save_settings_from_ui)
        lay.addWidget(self.btn_save)
        lay.addStretch(1)
        return panel

    def _build_monitor_tabs(self) -> QTabWidget:
        tabs = QTabWidget()

        # Tab 1: Live Positions
        self.tbl_positions = self._make_table(
            [
                "合约",
                "方向",
                "杠杆/模式",
                "张数",
                "开仓均价",
                "标记价",
                "强平价",
                "未实现盈亏",
                "收益率",
                "止盈 / 止损",
                "操作",
            ]
        )
        tabs.addTab(self.tbl_positions, "当前持仓 (0)")

        # Tab 2: Open Orders & SL/TP Algos
        w_orders = QWidget()
        lo = QVBoxLayout(w_orders)
        lo.addWidget(QLabel("普通委托挂单"))
        self.tbl_orders = self._make_table(["合约", "方向", "类型", "委托价", "数量", "状态", "委托ID", "操作"])
        lo.addWidget(self.tbl_orders)
        lo.addWidget(QLabel("交易所端止盈 / 止损条件单"))
        self.tbl_algos = self._make_table(
            ["合约", "类型 / 方向", "止损 (SL)", "止盈 (TP)", "数量", "状态", "条件单ID", "操作"]
        )
        lo.addWidget(self.tbl_algos)
        tabs.addTab(w_orders, "委托与止盈止损 (0)")

        # Tab 3: Live Strategy Scan (with dynamic auto-adjustment status & manual rescan trigger)
        w_scan = QWidget()
        ls = QVBoxLayout(w_scan)
        bar_s = QHBoxLayout()
        self.lbl_scan_summary = QLabel(
            "扫描发现行情/回测/费率变化时会自动修改各币入选策略（每30分钟定时重扫 + 异动即时重选）"
        )
        self.lbl_scan_summary.setWordWrap(True)
        bar_s.addWidget(self.lbl_scan_summary, 1)
        self.btn_rescan = QPushButton("🔄 立即动态重扫全币池")
        self.btn_rescan.setToolTip("立即对所有监控币种重跑29策略滚动实证并自动更新各币入选策略")
        self.btn_rescan.clicked.connect(self._force_rescan_clicked)
        bar_s.addWidget(self.btn_rescan)
        ls.addLayout(bar_s)
        self.tbl_scans = self._make_table(
            ["合约", "行情状态", "结论", "当前入选策略", "动态调整状态", "说明/原因", "更新时间"]
        )
        ls.addWidget(self.tbl_scans)
        tabs.addTab(w_scan, "实时策略扫描")

        # Tab 4: Closed Trades History
        w_hist = QWidget()
        lh = QVBoxLayout(w_hist)
        bar_h = QHBoxLayout()
        bar_h.addWidget(QLabel("已完成交易记录（SQLite 持久化，自动同步 trades.csv）"))
        bar_h.addStretch(1)
        btn_csv = QPushButton("打开 trades.csv 目录")
        btn_csv.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.engine.store.db_path.parent)))
        )
        bar_h.addWidget(btn_csv)
        lh.addLayout(bar_h)
        self.tbl_history = self._make_table(
            [
                "ID",
                "合约",
                "方向",
                "策略",
                "张数",
                "入场价",
                "平仓价",
                "离场原因",
                "已实现盈亏",
                "手续费",
            ]
        )
        lh.addWidget(self.tbl_history)
        tabs.addTab(w_hist, "历史成交")

        # Tab 5: Live Log
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        tabs.addTab(self.log_box, "运行日志")

        self.tabs = tabs
        return tabs

    def _make_table(self, headers: list[str]) -> QTableWidget:
        tbl = QTableWidget(0, len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setAlternatingRowColors(True)
        tbl.verticalHeader().setVisible(False)
        tbl.verticalHeader().setDefaultSectionSize(36)
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        tbl.horizontalHeader().setStretchLastSection(True)
        return tbl

    # ---------- Settings Sync ----------

    def _connect_settings_dirty_signals(self) -> None:
        for cb in (self.cb_margin, self.cb_order_type, self.cb_sizing, self.cb_sel_mode):
            cb.currentIndexChanged.connect(self._on_settings_edited)
        for sp in (
            self.sp_leverage,
            self.sp_risk_pct,
            self.sp_fixed_margin,
            self.sp_max_pos,
            self.sp_daily_stop,
            self.sp_consec_stop,
            self.sp_top_k,
            self.sp_top_n,
            self.sp_poll,
        ):
            sp.valueChanged.connect(self._on_settings_edited)
        self.ed_fixed_symbols.textChanged.connect(self._on_settings_edited)
        for chk in (
            self.chk_sl,
            self.chk_tp,
            self.chk_sl_liq,
            self.chk_auto_lev,
            self.chk_hold,
            self.chk_stag,
            self.chk_sig_exit,
            self.chk_one_per_sym,
            self.chk_daily_stop,
            self.chk_consec_stop,
            self.chk_regime,
            *self.strategy_checks.values(),
        ):
            chk.toggled.connect(self._on_settings_edited)

    @staticmethod
    def _set_widget_prop(widget: QWidget, name: str, value: str) -> None:
        if widget.property(name) != value:
            widget.setProperty(name, value)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()

    def _on_settings_edited(self, *_args: object) -> None:
        if self._loading_settings:
            return
        self._sync_save_button()

    def _sync_save_button(self) -> None:
        is_saved = (
            self._settings_saved
            and self._applied_ui_snapshot is not None
            and self._read_settings_from_ui() == self._applied_ui_snapshot
        )
        self.btn_save.setText("✓ 已设置好" if is_saved else "保存并应用设置")
        self._set_widget_prop(self.btn_save, "saved", "true" if is_saved else "false")

    def _load_settings_into_ui(self) -> None:
        s = self.settings
        self._loading_settings = True
        try:
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(0 if s.mode == "demo" else 1)
            self.mode_combo.blockSignals(False)
            self.cb_margin.setCurrentIndex(0 if s.margin_mode == "isolated" else 1)
            self.sp_leverage.setValue(s.leverage)
            self.cb_order_type.setCurrentIndex(0 if s.order_type == "market" else 1)
            self.cb_sizing.setCurrentIndex(0 if s.sizing_mode == "risk_pct" else 1)
            self.sp_risk_pct.setValue(s.risk_pct)
            self.sp_fixed_margin.setValue(s.fixed_margin_usdt)
            self.sp_max_pos.setValue(s.max_positions)
            self.chk_sl.setChecked(s.attach_sl)
            self.chk_tp.setChecked(s.attach_tp)
            self.chk_sl_liq.setChecked(s.check_sl_before_liq)
            self.chk_auto_lev.setChecked(s.auto_adjust_leverage)
            self.chk_hold.setChecked(s.enable_hold_timeout)
            self.chk_stag.setChecked(s.enable_stagnation_exit)
            self.chk_sig_exit.setChecked(s.enable_signal_exit)
            self.chk_one_per_sym.setChecked(s.one_position_per_symbol)
            self.chk_daily_stop.setChecked(s.daily_loss_stop_enabled)
            self.sp_daily_stop.setValue(s.daily_loss_limit_pct)
            self.chk_consec_stop.setChecked(s.consec_loss_stop_enabled)
            self.sp_consec_stop.setValue(s.consec_loss_limit)
            self.cb_sel_mode.setCurrentIndex(0 if s.selection_mode == "adaptive" else 1)
            self.sp_top_k.setValue(s.adaptive_top_k)
            self.ed_fixed_symbols.setText(", ".join(s.fixed_symbols))
            self.sp_top_n.setValue(s.top_volume_n)
            self.sp_poll.setValue(s.poll_interval_sec)
            self.chk_regime.setChecked(s.use_regime_routing)
            for sid, chk in self.strategy_checks.items():
                chk.setChecked(sid in s.enabled_strategies)
        finally:
            self._loading_settings = False
        self._applied_ui_snapshot = self._read_settings_from_ui()
        self._sync_save_button()
        self._sync_running_buttons()

    def _read_settings_from_ui(self) -> TraderSettings:
        fixed = [x.strip().upper() for x in self.ed_fixed_symbols.text().replace("，", ",").split(",") if x.strip()]
        enabled = [sid for sid, chk in self.strategy_checks.items() if chk.isChecked()]
        return TraderSettings(
            mode=self.mode_combo.currentData(),
            margin_mode=self.cb_margin.currentData(),
            leverage=self.sp_leverage.value(),
            order_type=self.cb_order_type.currentData(),
            sizing_mode=self.cb_sizing.currentData(),
            risk_pct=self.sp_risk_pct.value(),
            fixed_margin_usdt=self.sp_fixed_margin.value(),
            max_positions=self.sp_max_pos.value(),
            attach_sl=self.chk_sl.isChecked(),
            attach_tp=self.chk_tp.isChecked(),
            check_sl_before_liq=self.chk_sl_liq.isChecked(),
            auto_adjust_leverage=self.chk_auto_lev.isChecked(),
            enable_hold_timeout=self.chk_hold.isChecked(),
            enable_stagnation_exit=self.chk_stag.isChecked(),
            enable_signal_exit=self.chk_sig_exit.isChecked(),
            one_position_per_symbol=self.chk_one_per_sym.isChecked(),
            daily_loss_stop_enabled=self.chk_daily_stop.isChecked(),
            daily_loss_limit_pct=self.sp_daily_stop.value(),
            consec_loss_stop_enabled=self.chk_consec_stop.isChecked(),
            consec_loss_limit=self.sp_consec_stop.value(),
            selection_mode=self.cb_sel_mode.currentData(),
            adaptive_top_k=self.sp_top_k.value(),
            fixed_symbols=fixed or ["BTC-USDT-SWAP", "ETH-USDT-SWAP"],
            top_volume_n=self.sp_top_n.value(),
            enabled_strategies=enabled,
            use_regime_routing=self.chk_regime.isChecked(),
            poll_interval_sec=self.sp_poll.value(),
        )

    def _save_settings_from_ui(self) -> bool:
        try:
            new_settings = self._read_settings_from_ui()
            if not new_settings.enabled_strategies:
                QMessageBox.warning(self, "设置提示", "请至少勾选 1 个策略。")
                return False
            new_settings.save(self.settings_path)
            self.settings = new_settings
            self.engine.update_settings(new_settings)
            self._settings_saved = True
            self._applied_ui_snapshot = new_settings
            self._sync_save_button()
            self._append_log("设置已保存并应用。")
            self._update_mode_badge()
            return True
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "设置错误", str(exc))
            return False

    def _on_mode_combo_changed(self) -> None:
        target = self.mode_combo.currentData()
        if target == "live":
            reply = QMessageBox.warning(
                self,
                "切换至实盘确认",
                "你正在切换到【欧易实盘】模式。\n启动自动交易或手动下单将动用真实资金！\n\n确认切换到实盘吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.mode_combo.blockSignals(True)
                self.mode_combo.setCurrentIndex(0)
                self.mode_combo.blockSignals(False)
                self._sync_save_button()
                return
        if self.engine.running:
            self.engine.stop()
        self._save_settings_from_ui()
        self._sync_running_buttons()

    def _update_mode_badge(self) -> None:
        is_live = self.settings.mode == "live"
        running_str = "运行中" if self.engine.running else "已停止"
        text = ("实盘 LIVE · " if is_live else "模拟盘 DEMO · ") + running_str
        self.mode_badge.setText(text)
        target_name = "BadgeLive" if is_live else "BadgeDemo"
        if self.mode_badge.objectName() != target_name:
            self.mode_badge.setObjectName(target_name)
            self.mode_badge.style().unpolish(self.mode_badge)
            self.mode_badge.style().polish(self.mode_badge)
        self.btn_test.setEnabled(not is_live and not self.engine.running)
        self.mode_changed.emit(text)

    # ---------- Actions ----------

    def _run_bg(self, tag: str, fn) -> None:
        QThreadPool.globalInstance().start(_Worker(tag, fn, self._bridge))

    def _refresh_account(self) -> None:
        self.btn_refresh.setEnabled(False)
        self._run_bg("refresh", self.engine.refresh_snapshot)

    def _start_engine(self) -> None:
        if not self._save_settings_from_ui():
            return
        if self.settings.mode == "live":
            reply = QMessageBox.warning(
                self,
                "实盘自动交易最终确认",
                f"确认以【实盘真实资金】启动自动交易？\n杠杆: {self.settings.leverage}x ({self.settings.margin_mode})",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._starting = True
        self._sync_running_buttons()
        self._run_bg("start", self.engine.start)

    def _stop_engine(self) -> None:
        self._stopping = True
        self._sync_running_buttons()
        self._run_bg("stop", self.engine.stop)

    def _run_pipeline_test(self) -> None:
        if self.settings.mode != "demo":
            QMessageBox.information(self, "提示", "管道自测仅限模拟盘模式。")
            return
        self.btn_test.setEnabled(False)
        self._append_log("正在启动模拟盘管道自测（开仓 + 附带SL/TP + 平仓）...")
        self._run_bg("test", lambda: self.engine.run_test_roundtrip("SOL-USDT-SWAP"))

    def _close_position_clicked(self, inst_id: str, pos_side: str, mgn_mode: str) -> None:
        reply = QMessageBox.question(
            self,
            "确认市价平仓",
            f"确定市价平仓 {inst_id} ({mgn_mode}/{pos_side}) 吗？",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._run_bg(
            "manual_close",
            lambda: (
                self.engine.manual_close(inst_id, pos_side, mgn_mode),
                self.engine.refresh_snapshot(),
            )[1],
        )

    def _cancel_order_clicked(self, inst_id: str, ord_id: str) -> None:
        self._run_bg(
            "cancel_order",
            lambda: (
                self.engine.manual_cancel_order(inst_id, ord_id),
                self.engine.refresh_snapshot(),
            )[1],
        )

    def _cancel_algo_clicked(self, inst_id: str, algo_id: str) -> None:
        self._run_bg(
            "cancel_algo",
            lambda: (
                self.engine.manual_cancel_algo(inst_id, algo_id),
                self.engine.refresh_snapshot(),
            )[1],
        )

    def _force_rescan_clicked(self) -> None:
        self.engine.force_rescan_all()
        if not self.engine.running:
            self.btn_rescan.setEnabled(False)
            self._append_log("自动交易未启动，正在执行一次手动全币池动态重扫与策略调整…")
            self._run_bg("rescan", self.engine.run_one_cycle)

    # ---------- Signal Handlers ----------

    def _on_action_done(self, tag: str, result: object) -> None:
        if tag == "start":
            self._starting = False
        elif tag == "stop":
            self._stopping = False
        self.btn_refresh.setEnabled(True)
        self.btn_rescan.setEnabled(True)
        self._sync_running_buttons()
        if isinstance(result, EngineSnapshot):
            self._apply_snapshot(result)
        elif tag == "test":
            self._refresh_account()

    def _on_action_failed(self, tag: str, err: str) -> None:
        if tag == "start":
            self._starting = False
        elif tag == "stop":
            self._stopping = False
        self.btn_refresh.setEnabled(True)
        self.btn_rescan.setEnabled(True)
        self._sync_running_buttons()
        self._append_log(f"[{tag} 失败] {err}")
        if tag in {"start", "manual_close", "test"}:
            QMessageBox.warning(self, "操作失败", err)

    def _sync_running_buttons(self) -> None:
        running = self.engine.running
        if running:
            self._starting = False
        else:
            self._stopping = False

        if running:
            self.btn_start.setText("✓ 已启动")
            self.btn_start.setEnabled(False)
            self._set_widget_prop(self.btn_start, "state", "running")
        elif self._starting:
            self.btn_start.setText("启动中...")
            self.btn_start.setEnabled(False)
            self._set_widget_prop(self.btn_start, "state", "starting")
        else:
            self.btn_start.setText("▶ 启动自动交易")
            self.btn_start.setEnabled(True)
            self._set_widget_prop(self.btn_start, "state", "idle")

        if self._stopping:
            self.btn_stop.setText("停止中...")
            self.btn_stop.setEnabled(False)
        else:
            self.btn_stop.setText("⏹ 停止")
            self.btn_stop.setEnabled(running)

        self.mode_combo.setEnabled(not running and not self._starting)
        self._update_mode_badge()

    def _append_log(self, line: str) -> None:
        self.log_box.appendPlainText(line)

    @staticmethod
    def _wrap_action_btn(btn: QPushButton) -> QWidget:
        btn.setFixedHeight(26)
        btn.setMinimumWidth(68)
        btn.setMaximumWidth(92)
        wrap = QWidget()
        wrap.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(6, 0, 6, 0)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(btn)
        return wrap

    @staticmethod
    def _format_sl_tp_text(
        kind: str,
        trigger_px_str: str,
        *,
        is_long_pos: bool,
        ref_px: Decimal | None,
        qty: Decimal | None,
        ct_val_mult: Decimal | None,
    ) -> str:
        raw = (trigger_px_str or "").strip()
        if not raw:
            return "未设置"
        label = "止盈" if kind == "TP" else "止损"
        try:
            trig = Decimal(raw)
        except Exception:  # noqa: BLE001
            return f"{label} {raw}"
        if ref_px is not None and ref_px > 0:
            diff = (trig - ref_px) if is_long_pos else (ref_px - trig)
            pct = diff / ref_px * Decimal("100")
            if qty is not None and qty > 0 and ct_val_mult is not None and ct_val_mult > 0:
                est_usdt = diff * qty * ct_val_mult
                return f"{label} {raw} (预计 {est_usdt:+.2f}U / {pct:+.2f}%)"
            return f"{label} {raw} ({pct:+.2f}%)"
        return f"{label} {raw}"

    def _apply_snapshot(self, snap: EngineSnapshot) -> None:
        self._sync_running_buttons()
        if not snap.connected:
            self.metric_equity[1].setText("未连接")
            self.metric_avail[1].setText(snap.error[:36] if snap.error else "—")
            return

        self.metric_equity[1].setText(f"{snap.equity_usdt:,.2f}")
        self.metric_avail[1].setText(f"{snap.avail_usdt:,.2f}")
        pnl_sign = "+" if snap.today_pnl_usdt > 0 else ""
        self.metric_pnl[1].setText(f"{pnl_sign}{snap.today_pnl_usdt:.2f} USDT")
        self.metric_pos[1].setText(f"{len(snap.positions)} 仓 · {snap.pos_mode}")

        # Build lookup maps so Positions & Algo Orders cross-reference exact SL/TP & estimated USDT PnL
        pos_by_inst: dict[str, list[dict]] = {}
        for p in snap.positions:
            pos_by_inst.setdefault(p["instId"], []).append(p)
        algo_by_inst: dict[str, list[dict]] = {}
        for a in snap.algo_orders:
            algo_by_inst.setdefault(str(a.get("instId", "")), []).append(a)
        managed_by_inst = {t.inst_id: t for t in snap.managed_trades}

        def _match_pos_for_algo(algo: dict) -> dict | None:
            cands = pos_by_inst.get(str(algo.get("instId", "")), [])
            if not cands:
                return None
            if len(cands) == 1:
                return cands[0]
            a_side = str(algo.get("side", "")).lower()
            expect_pos_side = "SHORT" if a_side == "buy" else "LONG"
            for c in cands:
                if c["side"] == expect_pos_side:
                    return c
            return cands[0]

        # 1. Positions Table
        self.tabs.setTabText(0, f"当前持仓 ({len(snap.positions)})")
        self.tbl_positions.setRowCount(len(snap.positions))
        for r, p in enumerate(snap.positions):
            upl = p["upl"]
            upl_pct = p["uplRatio"] * Decimal("100")
            ref_px = p["avgPx"] if p["avgPx"] > 0 else p["markPx"]
            ct_mult = p.get("ctValMult", Decimal("0"))
            is_long = p["side"] == "LONG"

            # Find attached TP/SL for this position
            tp_str, sl_str = "", ""
            for a in algo_by_inst.get(p["instId"], []):
                a_side = str(a.get("side", "")).lower()
                if (is_long and a_side == "buy") or (not is_long and a_side == "sell"):
                    continue
                if a.get("tpTriggerPx") and not tp_str:
                    tp_str = str(a.get("tpTriggerPx"))
                if a.get("slTriggerPx") and not sl_str:
                    sl_str = str(a.get("slTriggerPx"))
            if not tp_str and not sl_str and p["instId"] in managed_by_inst:
                mt = managed_by_inst[p["instId"]]
                if mt.take_profit_price is not None:
                    tp_str = str(mt.take_profit_price)
                if mt.stop_price is not None:
                    sl_str = str(mt.stop_price)

            sl_tp_parts: list[str] = []
            if tp_str:
                sl_tp_parts.append(
                    self._format_sl_tp_text(
                        "TP", tp_str, is_long_pos=is_long, ref_px=ref_px, qty=p["qty"], ct_val_mult=ct_mult
                    )
                )
            if sl_str:
                sl_tp_parts.append(
                    self._format_sl_tp_text(
                        "SL", sl_str, is_long_pos=is_long, ref_px=ref_px, qty=p["qty"], ct_val_mult=ct_mult
                    )
                )
            sl_tp_summary = " | ".join(sl_tp_parts) if sl_tp_parts else "未设置"

            vals = [
                p["instId"],
                p["side"],
                f"{p['lever']}x {p['mgnMode']}",
                str(p["qty"]),
                f"{p['avgPx']:.4f}",
                f"{p['markPx']:.4f}",
                f"{p['liqPx']:.4f}" if p["liqPx"] > 0 else "—",
                f"{upl:+.4f}",
                f"{upl_pct:+.2f}%",
                sl_tp_summary,
            ]
            for c, txt in enumerate(vals):
                item = QTableWidgetItem(txt)
                if c == 1:
                    item.setForeground(QColor("#3bd198" if p["side"] == "LONG" else "#f06565"))
                elif c in (7, 8):
                    item.setForeground(QColor("#3bd198" if upl >= 0 else "#f06565"))
                elif c == 9:
                    item.setForeground(QColor("#d6dae0" if sl_tp_parts else "#f0b44c"))
                self.tbl_positions.setItem(r, c, item)
            btn_close = QPushButton("市价平仓")
            btn_close.setObjectName("DangerSmall")
            btn_close.clicked.connect(
                lambda checked=False, i=p["instId"], ps=p["posSide"], mm=p["mgnMode"]: self._close_position_clicked(
                    i, ps, mm
                )
            )
            self.tbl_positions.setCellWidget(r, 10, self._wrap_action_btn(btn_close))

        # 2. Open Orders & Algos
        self.tabs.setTabText(1, f"委托与止盈止损 ({len(snap.open_orders) + len(snap.algo_orders)})")
        self.tbl_orders.setRowCount(len(snap.open_orders))
        for r, o in enumerate(snap.open_orders):
            vals = [
                o.get("instId", ""),
                o.get("side", ""),
                o.get("ordType", ""),
                o.get("px", "") or "市价",
                o.get("sz", ""),
                o.get("state", ""),
                o.get("ordId", ""),
            ]
            for c, txt in enumerate(vals):
                self.tbl_orders.setItem(r, c, QTableWidgetItem(str(txt)))
            inst_val = str(o.get("instId", ""))
            ord_val = str(o.get("ordId", ""))
            btn_cxl = QPushButton("撤单")
            btn_cxl.setObjectName("DangerSmall")
            btn_cxl.clicked.connect(lambda checked=False, i=inst_val, oid=ord_val: self._cancel_order_clicked(i, oid))
            self.tbl_orders.setCellWidget(r, 7, self._wrap_action_btn(btn_cxl))

        self.tbl_algos.setRowCount(len(snap.algo_orders))
        for r, a in enumerate(snap.algo_orders):
            ainst_val = str(a.get("instId", ""))
            a_side = str(a.get("side", "")).lower()
            raw_sl = str(a.get("slTriggerPx", "") or "").strip()
            raw_tp = str(a.get("tpTriggerPx", "") or "").strip()
            sz_str = str(a.get("sz", "") or "").strip()

            if raw_sl and raw_tp:
                kind_tag = "止盈+止损"
            elif raw_tp:
                kind_tag = "止盈单"
            elif raw_sl:
                kind_tag = "止损单"
            else:
                kind_tag = str(a.get("ordType", "条件单"))
            side_tag = "平空(buy)" if a_side == "buy" else ("平多(sell)" if a_side == "sell" else a_side)

            pos = _match_pos_for_algo(a)
            is_long_pos = (pos["side"] == "LONG") if pos else (a_side == "sell")
            ref_px = (pos["avgPx"] if pos["avgPx"] > 0 else pos["markPx"]) if pos else None
            ct_mult = pos.get("ctValMult", Decimal("0")) if pos else None
            try:
                qty_dec = Decimal(sz_str) if sz_str else (pos["qty"] if pos else None)
            except Exception:  # noqa: BLE001
                qty_dec = pos["qty"] if pos else None

            sl_text = self._format_sl_tp_text(
                "SL", raw_sl, is_long_pos=is_long_pos, ref_px=ref_px, qty=qty_dec, ct_val_mult=ct_mult
            )
            tp_text = self._format_sl_tp_text(
                "TP", raw_tp, is_long_pos=is_long_pos, ref_px=ref_px, qty=qty_dec, ct_val_mult=ct_mult
            )

            vals = [
                ainst_val,
                f"{kind_tag} · {side_tag}",
                sl_text,
                tp_text,
                sz_str or "全部",
                str(a.get("state", "")),
                str(a.get("algoId", "")),
            ]
            for c, txt in enumerate(vals):
                item = QTableWidgetItem(txt)
                if c == 2:
                    item.setForeground(QColor("#f06565" if raw_sl else "#7f8691"))
                elif c == 3:
                    item.setForeground(QColor("#3bd198" if raw_tp else "#7f8691"))
                self.tbl_algos.setItem(r, c, item)
            algo_val = str(a.get("algoId", ""))
            btn_acxl = QPushButton("撤单")
            btn_acxl.setObjectName("DangerSmall")
            btn_acxl.clicked.connect(lambda checked=False, i=ainst_val, aid=algo_val: self._cancel_algo_clicked(i, aid))
            self.tbl_algos.setCellWidget(r, 7, self._wrap_action_btn(btn_acxl))

        # 3. Scans Table
        scans = list(snap.latest_scans.values())
        adjusted_cnt = sum(1 for sc in scans if str(sc.get("adjustment", "")).startswith("🔄"))
        self.lbl_scan_summary.setText(
            f"已扫描 {len(scans)} 个币种 · 本轮自动调整策略：{adjusted_cnt} 个 · "
            f"最后更新：{snap.updated_at}（鼠标悬停单元格可查看完整内容）"
        )
        self.tbl_scans.setRowCount(len(scans))
        for r, sc in enumerate(scans):
            adj_text = str(sc.get("adjustment") or "手动/经典模式")
            vals = [
                sc["inst_id"],
                sc["regime"],
                sc["decision"],
                sc["strategy_id"],
                adj_text,
                sc["reason"],
                sc["ts"],
            ]
            for c, txt in enumerate(vals):
                s_txt = str(txt)
                item = QTableWidgetItem(s_txt)
                item.setToolTip(s_txt)
                if c == 2 and s_txt in {"LONG", "SHORT"}:
                    item.setForeground(QColor("#3bd198" if s_txt == "LONG" else "#f06565"))
                elif c == 4:
                    if s_txt.startswith("🔄"):
                        item.setForeground(QColor("#5bc0ff"))
                    elif "暂观望" in s_txt:
                        item.setForeground(QColor("#f0b44c"))
                self.tbl_scans.setItem(r, c, item)

        # 4. Closed History Table
        self.tbl_history.setRowCount(len(snap.closed_trades))
        for r, t in enumerate(snap.closed_trades):
            vals = [
                str(t.id),
                t.inst_id,
                t.side,
                t.strategy_id,
                str(t.qty),
                f"{t.entry_price:.4f}",
                f"{t.exit_price:.4f}" if t.exit_price is not None else "—",
                t.exit_reason,
                f"{t.realized_pnl:+.4f}",
                f"{t.fee:.4f}",
            ]
            for c, txt in enumerate(vals):
                item = QTableWidgetItem(txt)
                if c == 8:
                    item.setForeground(QColor("#3bd198" if t.realized_pnl >= 0 else "#f06565"))
                self.tbl_history.setItem(r, c, item)
