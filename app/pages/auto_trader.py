"""OKX-App-aligned automated trading workbench (v2 default landing page)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices
from PySide6.QtNetwork import QNetworkProxy
from PySide6.QtWebSockets import QWebSocket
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
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.dialogs import ask_confirm, show_notice
from app.expandable import attach_expand_button, install_splitter_drag_collapse
from app.info import explained
from app.spinner import SpinnerWidget
from app.terms_cn import (
    fmt_exit_reason,
    fmt_mgn_mode,
    fmt_ord_state,
    fmt_ord_type,
    fmt_pos_mode,
    fmt_regime,
    fmt_side,
    fmt_trade_time,
)
from app.theme import get_theme_tokens, is_light_theme
from app.ui_settings import load_ui_settings
from trader.config import DEFAULT_SETTINGS_PATH, TraderSettings
from trader.engine import AutoTradingEngine, EngineSnapshot, available_strategies
from trader.evolution_hub import EvolutionHub
from trader.generation_manager import GenerationManager
from trader.okx_client import DEFAULT_ENV_PATH, load_env, resolve_proxy
from trader.trading_modes import (
    DEFAULT_TRADING_MODE_ID,
    LIVE_MODE_OPTIONS,
    get_trading_mode,
    normalize_trading_mode,
)

DARK_STYLE = ""


class _Bridge(QObject):
    log_received = Signal(str)
    snapshot_received = Signal(object)
    scan_progress = Signal(int, int, str)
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
            try:
                self.bridge.action_done.emit(self.tag, res)
            except RuntimeError:
                pass
        except Exception as exc:  # noqa: BLE001
            try:
                self.bridge.action_failed.emit(self.tag, str(exc))
            except RuntimeError:
                pass


class AutoTraderPage(QWidget):
    mode_changed = Signal(str)

    def __init__(
        self,
        env_path: Path = DEFAULT_ENV_PATH,
        settings_path: Path = DEFAULT_SETTINGS_PATH,
    ) -> None:
        super().__init__()
        self.setObjectName("AutoTrader")
        self.env_path = env_path
        self.settings_path = settings_path
        self._settings_saved = self.settings_path.exists()
        self._loading_settings = False
        self._applied_ui_snapshot: TraderSettings | None = None
        self._starting = False
        self._stopping = False
        self._live_refresh_busy = False
        self._live_loaded_once = False
        self._pos_ws: QWebSocket | None = None
        self._pos_ws_syms: tuple[str, ...] = ()
        self._pos_ws_mode: str = ""
        self._live_positions: list[dict] = []
        self._pos_row_keys: list[tuple[str, str, str, str]] = []
        self._base_equity: Decimal = Decimal("0")
        self._base_upl_sum: Decimal = Decimal("0")
        self._flashed_cells: list[tuple[int, int]] = []
        self.config_collapsed: bool = False
        self._saved_split_sizes: list[int] = [445, 855]
        self._orders_sig: object = None
        self._algos_sig: object = None
        self._scans_sig: object = None
        self._history_sig: object = None
        self._last_closed_trades: list = []
        self._gen_file_mtime: float | None = None
        self._last_snapshot_ts: float = 0.0
        self._last_mode_badge_key: tuple[str, bool] | None = None
        self.settings = TraderSettings.load(self.settings_path)

        self._bridge = _Bridge()
        self._bridge.log_received.connect(self._append_log)
        self._bridge.snapshot_received.connect(self._apply_snapshot)
        self._bridge.scan_progress.connect(self._on_scan_progress)
        self._bridge.action_done.connect(self._on_action_done)
        self._bridge.action_failed.connect(self._on_action_failed)

        self.engine = AutoTradingEngine(
            self.settings,
            env_path=self.env_path,
            on_log=self._bridge.log_received.emit,
            on_snapshot=self._bridge.snapshot_received.emit,
            on_scan_progress=self._bridge.scan_progress.emit,
        )

        self._build_ui()
        self._connect_settings_dirty_signals()
        self._load_settings_into_ui()

        self._ui_timer = QTimer(self)
        self._ui_timer.timeout.connect(self._sync_running_buttons)
        self._ui_timer.start(1000)

        # Continuous live account/positions/orders dynamic refresh (every 2.5s while visible)
        self._live_poll_timer = QTimer(self)
        self._live_poll_timer.setInterval(2500)
        self._live_poll_timer.timeout.connect(self._poll_live_account)

        self._flash_clear_timer = QTimer(self)
        self._flash_clear_timer.setSingleShot(True)
        self._flash_clear_timer.timeout.connect(self._clear_cell_flashes)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        mgr = GenerationManager()
        try:
            mtime = mgr.path.stat().st_mtime if mgr.path.is_file() else None
        except OSError:
            mtime = None
        if mtime != self._gen_file_mtime or self.cb_generation.count() == 0:
            self._reload_generations(preserve_current=True)
            if self._last_closed_trades:
                self._history_sig = None
                self._render_history_table(self._last_closed_trades)
        if not self._live_loaded_once:
            self._live_loaded_once = True
            QTimer.singleShot(250, self._poll_live_account)
        if not self._live_poll_timer.isActive():
            self._live_poll_timer.start()
        self._sync_pos_ws()

    def hideEvent(self, event) -> None:
        self._live_poll_timer.stop()
        self._close_pos_ws()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._ui_timer.stop()
        self._live_poll_timer.stop()
        self._close_pos_ws()
        super().closeEvent(event)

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

        self.lbl_live_dot = QLabel("● 实时动态")
        self.lbl_live_dot.setStyleSheet("color: #3bd198; font-size: 11.5px; font-weight: 600;")
        self.lbl_live_dot.setToolTip("持仓标记价通过本机 WebSocket 毫秒级实时刷新，账户/委托每 2.5 秒自动同步")
        top_layout.addWidget(self.lbl_live_dot)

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

        # ---- Main Split: Collapsible Left Config Panel | Right Live Tabs ----
        work_row = QHBoxLayout()
        work_row.setContentsMargins(0, 0, 0, 0)
        work_row.setSpacing(6)

        self.collapsed_cfg_strip = QFrame()
        self.collapsed_cfg_strip.setObjectName("CollapsedConfigStrip")
        self.collapsed_cfg_strip.setFixedWidth(34)
        strip_lay = QVBoxLayout(self.collapsed_cfg_strip)
        strip_lay.setContentsMargins(2, 8, 2, 8)
        strip_lay.setSpacing(4)
        self.btn_expand_cfg = QToolButton()
        self.btn_expand_cfg.setObjectName("CollapsedConfigExpandBtn")
        self.btn_expand_cfg.setText("▶\n展\n开\n配\n置")
        self.btn_expand_cfg.setToolTip("点击或向右拖出可展开左侧启动前参数配置")
        self.btn_expand_cfg.clicked.connect(lambda: self.toggle_config_panel(False))
        strip_lay.addWidget(self.btn_expand_cfg)
        strip_lay.addStretch(1)
        self.collapsed_cfg_strip.setVisible(False)
        work_row.addWidget(self.collapsed_cfg_strip)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)
        splitter.setChildrenCollapsible(False)
        self.main_splitter = splitter

        self.left_config_container = QWidget()
        self.left_config_container.setMinimumWidth(445)
        self.left_config_container.setMaximumWidth(560)
        lcfg_lay = QVBoxLayout(self.left_config_container)
        lcfg_lay.setContentsMargins(0, 0, 0, 0)
        lcfg_lay.setSpacing(6)

        cfg_hdr = QFrame()
        cfg_hdr.setObjectName("ConfigHeaderBar")
        chl = QHBoxLayout(cfg_hdr)
        chl.setContentsMargins(10, 6, 8, 6)
        chl.setSpacing(6)
        lbl_cfg = QLabel("启动前参数配置")
        lbl_cfg.setStyleSheet("font-weight: 700; font-size: 12.5px;")
        chl.addWidget(lbl_cfg)
        self.lbl_cfg_state = QLabel("✓ 已保存")
        self.lbl_cfg_state.setObjectName("ConfigStateBadge")
        chl.addWidget(self.lbl_cfg_state)
        chl.addStretch(1)
        lbl_drag_hint = QLabel("向左拖边界可收起")
        lbl_drag_hint.setObjectName("CardBody")
        lbl_drag_hint.setStyleSheet("font-size: 11px;")
        chl.addWidget(lbl_drag_hint)
        self.btn_collapse_cfg = QToolButton()
        self.btn_collapse_cfg.setObjectName("ConfigCollapseBtn")
        self.btn_collapse_cfg.setText("◀ 收起")
        self.btn_collapse_cfg.clicked.connect(lambda: self.toggle_config_panel(True))
        self.btn_collapse_cfg.setVisible(False)
        lcfg_lay.addWidget(cfg_hdr)

        self.left_scroll = QScrollArea()
        self.left_scroll.setWidgetResizable(True)
        self.left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.left_scroll.setMinimumWidth(445)
        self.left_scroll.setMaximumWidth(560)
        self.left_scroll.setWidget(self._build_settings_panel())
        lcfg_lay.addWidget(self.left_scroll, 1)

        splitter.addWidget(self.left_config_container)
        splitter.addWidget(self._build_monitor_tabs())
        splitter.setSizes([475, 835])
        install_splitter_drag_collapse(
            splitter,
            side="left",
            threshold_px=395,
            on_collapse=lambda: self.toggle_config_panel(True),
            collapsed_strip=self.collapsed_cfg_strip,
            on_expand=lambda: self.toggle_config_panel(False),
        )
        work_row.addWidget(splitter, 1)
        root.addLayout(work_row, 1)

    def toggle_config_panel(self, collapsed: bool | None = None) -> None:
        """Collapse or expand the pre-launch left configuration drawer at any time."""
        target = (not self.config_collapsed) if collapsed is None else bool(collapsed)
        if target and not self.config_collapsed:
            sizes = self.main_splitter.sizes()
            if sizes and sizes[0] > 0:
                self._saved_split_sizes = sizes
        self.config_collapsed = target
        self.left_config_container.setVisible(not target)
        self.collapsed_cfg_strip.setVisible(target)
        if not target and self._saved_split_sizes:
            self.main_splitter.setSizes(self._saved_split_sizes)

    def _metric_widget(self, title: str, initial: str) -> tuple[QWidget, QLabel]:
        box = QWidget()
        box.setObjectName("MetricBox")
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
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 6, 8)
        lay.setSpacing(10)

        # Group 1: OKX Contract & Order Settings
        g_order = QGroupBox("合约与下单设置（与欧易 App 对齐）")
        f1 = QFormLayout(g_order)
        self._order_form = f1
        f1.setSpacing(8)
        f1.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.cb_margin = QComboBox()
        self.cb_margin.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_margin.addItem("逐仓 (Isolated)", "isolated")
        self.cb_margin.addItem("全仓 (Cross)", "cross")
        f1.addRow(
            "保证金模式",
            explained(
                self.cb_margin,
                "保证金模式：逐仓 vs 全仓",
                "逐仓 (Isolated) 将每笔持仓的风险隔离在该仓位保证金内；全仓 (Cross) 共享账户全部可用保证金。\n"
                "举例：账户有 1000U，开单投入 100U 逐仓，若触发爆仓最多亏这 100U，不会波及剩余 900U。",
            ),
        )

        self.cb_leverage_mode = QComboBox()
        self.cb_leverage_mode.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_leverage_mode.addItem("智能动态杠杆 (不超过上限·自动调整)", "dynamic")
        self.cb_leverage_mode.addItem("固定杠杆 (严格按设定倍数执行)", "fixed")
        f1.addRow(
            "杠杆模式",
            explained(
                self.cb_leverage_mode,
                "智能动态杠杆 vs 固定杠杆",
                "• 智能动态杠杆：下方倍数作为「最高上限」，开仓时根据止损距离/强平安全线、ATR 波动率、行情状态与信号置信度自动在 1x~上限间智能调整；\n"
                "• 固定杠杆：严格按下方设定倍数开单，不做任何自动降杠杆调整。\n"
                "举例：设 100x 上限时，智能动态模式遇到 2.4% 宽止损会自动调至约 35x 确保止损先于爆仓，固定模式则始终按 100x 下单。",
            ),
        )

        self.lbl_leverage_field = QLabel("最高杠杆上限")
        self.sp_leverage = QSpinBox()
        self.sp_leverage.setRange(1, 100)
        self.sp_leverage.setSuffix(" x")
        f1.addRow(
            self.lbl_leverage_field,
            explained(
                self.sp_leverage,
                "杠杆倍数 / 最高上限",
                "智能动态模式下表示允许使用的最高杠杆上限（系统会综合强平距离、ATR 波动与行情状态智能选择 ≤ 上限的倍数）；\n"
                "固定模式下表示严格按该倍数开仓。\n"
                "举例：100U 保证金开 10x 杠杆，名义仓位为 1000U；行情反向波动约 9%~10% 即接近强平。",
            ),
        )

        self.cb_order_type = QComboBox()
        self.cb_order_type.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_order_type.addItem("市价委托 (Market)", "market")
        self.cb_order_type.addItem("限价委托 (Limit)", "limit")
        f1.addRow(
            "入场方式",
            explained(
                self.cb_order_type,
                "入场委托方式",
                "市价委托 (Market) 立即按盘口最优价成交，确保不错过信号；限价委托 (Limit) 挂指定价格等待撮合。\n"
                "举例：突破策略触发时用市价委托可 100% 成交；限价若未成交会在超时后自动撤单。",
            ),
        )

        self.cb_sizing = QComboBox()
        self.cb_sizing.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_sizing.addItem("按权益风险比例 (%)", "risk_pct")
        self.cb_sizing.addItem("固定保证金 (USDT)", "fixed_usdt")
        f1.addRow(
            "仓位计算",
            explained(
                self.cb_sizing,
                "仓位大小计算方式",
                "「按权益风险比例」根据止损距离反推张数，确保每笔打损都只亏固定百分比；「固定保证金」每次固定投入设定 USDT。\n"
                "举例：账户 10000U，选 1% 风险比例且某单止损距 2%，则系统开 5000U 名义仓位，打损正好亏 100U (1%)。",
            ),
        )

        self.sp_risk_pct = QDoubleSpinBox()
        self.sp_risk_pct.setRange(0.1, 100.0)
        self.sp_risk_pct.setSingleStep(0.5)
        self.sp_risk_pct.setSuffix(" %")
        self._row_risk_pct = explained(
            self.sp_risk_pct,
            "单笔风险比例 (%)",
            "允许单笔交易触及初始止损时承担的账户权益百分比。\n"
            "举例：账户 10,000U 设 1.0%，无论该币止损宽度是 0.8% 还是 3%，打止损时亏损都严格控制在约 100U。",
        )
        f1.addRow("单笔风险比例", self._row_risk_pct)

        self.sp_fixed_margin = QDoubleSpinBox()
        self.sp_fixed_margin.setRange(1.0, 100000.0)
        self.sp_fixed_margin.setSingleStep(10.0)
        self.sp_fixed_margin.setSuffix(" USDT")
        self._row_fixed_margin = explained(
            self.sp_fixed_margin,
            "单笔固定保证金 (USDT)",
            "选择「固定保证金」模式时，每次开仓占用的保证金金额。\n"
            "举例：设为 100 USDT 且杠杆 10x，则每笔开约 1000 USDT 名义价值的合约。",
        )
        f1.addRow("单笔固定保证金", self._row_fixed_margin)

        self.sp_max_pos = QSpinBox()
        self.sp_max_pos.setRange(1, 20)
        f1.addRow(
            "最大同时持仓数",
            explained(
                self.sp_max_pos,
                "最大同时持仓数",
                "同一时间在账户上最多持有的合约仓位总数，用于分散风险与控制总保证金占用。\n"
                "举例：设为 4 时，若当前已有 4 个持仓，新策略信号会排队等待直到有仓位平仓释放额度。",
            ),
        )

        self.chk_use_smart_exit = QCheckBox("启用智能止盈止损（关闭则手动设置）")
        f1.addRow(
            "止盈止损模式",
            explained(
                self.chk_use_smart_exit,
                "智能止盈止损 vs 手动固定比例",
                "勾选=使用单币自适应止盈 + 手续费安全门槛 + 移动保本 + ATR 追踪止盈；取消勾选=严格按下方手动百分比挂单。\n"
                "举例：关闭智能模式并设止损 1.5%、止盈 3.0%，开多 100U 价格时固定挂 98.5U 止损与 103.0U 止盈。",
            ),
        )

        self.sp_manual_sl_pct = QDoubleSpinBox()
        self.sp_manual_sl_pct.setRange(0.0, 50.0)
        self.sp_manual_sl_pct.setDecimals(2)
        self.sp_manual_sl_pct.setSingleStep(0.25)
        self.sp_manual_sl_pct.setSuffix(" %")
        self.sp_manual_sl_pct.setSpecialValueText("沿用策略止损")
        self._row_manual_sl = explained(
            self.sp_manual_sl_pct,
            "手动止损幅度 (%)",
            "关闭智能止盈止损后生效的固定价格止损距离；0 表示仍沿用策略原始结构止损。\n"
            "举例：开多均价 2000U、手动止损 2.0%，则止损挂在 2000 × (1 - 2%) = 1960U。",
        )
        f1.addRow("手动止损幅度", self._row_manual_sl)

        self.sp_manual_tp_pct = QDoubleSpinBox()
        self.sp_manual_tp_pct.setRange(0.0, 200.0)
        self.sp_manual_tp_pct.setDecimals(2)
        self.sp_manual_tp_pct.setSingleStep(0.50)
        self.sp_manual_tp_pct.setSuffix(" %")
        self.sp_manual_tp_pct.setSpecialValueText("沿用策略止盈")
        self._row_manual_tp = explained(
            self.sp_manual_tp_pct,
            "手动止盈幅度 (%)",
            "关闭智能止盈止损后生效的固定价格止盈目标。\n"
            "举例：开空均价 2000U、手动止盈 4.0%，则止盈挂在 2000 × (1 - 4%) = 1920U。",
        )
        f1.addRow("手动止盈幅度", self._row_manual_tp)

        attach_expand_button(g_order, title="合约与下单设置")
        lay.addWidget(g_order)

        # Group 2: Protection & Risk Toggles (all user-selectable)
        g_risk = QGroupBox("止盈止损与可选风控")
        v2 = QVBoxLayout(g_risk)
        v2.setSpacing(6)
        self.chk_sl = QCheckBox("开仓自动挂交易所端止损 (Mark Price)")
        self.chk_tp = QCheckBox("开仓自动挂交易所端止盈 (按策略 target_r)")
        self.chk_adaptive_exit = QCheckBox("单币自适应止盈 + 手续费门槛（震荡快落袋/趋势留空间）")
        self.chk_breakeven = QCheckBox("浮盈达 +0.8R 自动移动保本（锁死不再由盈转亏）")
        self.chk_trailing_tp = QCheckBox("浮盈达 +1.1R 启动自适应追踪止盈（回撤即锁利换仓）")
        self.chk_sl_liq = QCheckBox("止损必须在强平价之前")
        self.chk_auto_lev = QCheckBox("止损较宽时自动降杠杆适配（避免强平拒单）")
        self.chk_hold = QCheckBox("达到策略最长持仓时间自动平仓")
        self.chk_stag = QCheckBox("持仓停滞未走出空间自动平仓")
        self.chk_sig_exit = QCheckBox("策略出现反向/离场信号自动平仓")
        self.chk_one_per_sym = QCheckBox("同一合约只保留 1 个仓位")

        v2.addWidget(
            explained(
                self.chk_sl,
                "交易所端止损 (Mark Price 标记价)",
                "开仓成功后立即向欧易提交条件止损单，以「标记价格」触发以防插针误扫。\n"
                "举例：BTC 60,000U 开多且止损 59,400U (-600U=1R)，即使软件意外关闭，欧易服务器仍会帮你止损。",
            )
        )
        v2.addWidget(
            explained(
                self.chk_tp,
                "交易所端止盈 (按策略 target_r)",
                "按策略设定的盈亏比倍数 (target_r) 在交易所预埋止盈条件单。\n"
                "举例：初始风险 1R = 600U，若策略 target_r=2.5，则自动在 +1500U 处 (61,500U) 预埋止盈单。",
            )
        )

        self.smart_exit_sub_box = QWidget()
        smart_sub_lay = QVBoxLayout(self.smart_exit_sub_box)
        smart_sub_lay.setContentsMargins(0, 0, 0, 0)
        smart_sub_lay.setSpacing(6)
        smart_sub_lay.addWidget(
            explained(
                self.chk_adaptive_exit,
                "单币自适应止盈 + 手续费门槛",
                "根据当前行情状态调整止盈与最小利润门槛：震荡市缩窄止盈加快落袋，同时保证预计毛利 ≥ 4 倍双边手续费。\n"
                "举例：双边手续费约 0.1%，若预期波动仅有 0.15% 则过滤不开单，避免赚了方向却亏手续费。",
            )
        )
        smart_sub_lay.addWidget(
            explained(
                self.chk_breakeven,
                "浮盈达 +0.8R 自动移动保本",
                "当持仓最大浮盈达到初始风险的 0.8 倍 (+0.8R) 后，系统自动将止损单上移至「开仓均价 + 手续费保护位 (+0.15R)」。\n"
                "举例：止损幅度 1% (=1R)，价格上涨 +0.8% 后即使突然跳水，也会在 +0.15% 处保本微赚离场，绝不转亏。",
            )
        )
        smart_sub_lay.addWidget(
            explained(
                self.chk_trailing_tp,
                "浮盈达 +1.1R 启动自适应追踪止盈",
                "浮盈超过 +1.1R 后启动 ATR 动态回撤追踪线，随价格创新高不断抬高止盈保护位，一旦利润显著回吐立即平仓锁利。\n"
                "举例：某单曾涨至 +2.4R，此后回撤跌破追踪保护线 (+1.7R) 时自动平仓，稳稳锁住 +1.7R 并腾出仓位。",
            )
        )
        v2.addWidget(self.smart_exit_sub_box)

        self.lbl_manual_exit_hint = QLabel(
            "当前已关闭智能止盈止损，按上方「合约与下单设置」中的手动止损/止盈幅度执行。"
        )
        self.lbl_manual_exit_hint.setObjectName("CardBody")
        self.lbl_manual_exit_hint.setWordWrap(True)
        v2.addWidget(self.lbl_manual_exit_hint)

        risk_items = (
            (
                self.chk_sl_liq,
                "止损必须在强平价之前",
                "开仓前校验预设止损价是否早于预估强平价；若止损位置已晚于爆仓线则拒绝开仓。\n"
                "举例：某高杠杆仓位强平价在 97U，而策略止损设在 95U，开启后系统会拦下该危险单。",
            ),
            (
                self.chk_auto_lev,
                "止损较宽时自动降杠杆适配",
                "当策略结构止损距离较宽导致原设定杠杆可能提前爆仓时，自动临时降低该单杠杆使强平价退到止损之外。\n"
                "举例：设为 20x 但策略止损距达 6%，系统自动降至约 10x 保证止损先于强平触发，不被交易所拒单。",
            ),
            (
                self.chk_hold,
                "达到策略最长持仓时间自动平仓",
                "若持仓时间超过策略设计周期仍未打止盈或止损，超时自动平仓 EXIT_HOLD_TIMEOUT，防止资金长期死锁。\n"
                "举例：短线策略最长持仓 4 小时，超时后即便只微盈/微亏 +0.2% 也会自动平仓释放保证金。",
            ),
            (
                self.chk_stag,
                "持仓停滞未走出空间自动平仓",
                "持仓一段时间后价格一直在入场价附近横盘不动（未能走出最小有利位移 R），判定信号失效并主动离场 EXIT_STAGNATION。\n"
                "举例：进场 90 分钟后浮盈始终在 -0.1R~+0.2R 之间徘徊，直接平仓换更强机会。",
            ),
            (
                self.chk_sig_exit,
                "策略出现反向/离场信号自动平仓",
                "轮询扫描发现原策略发出明确离场信号，或智能择策共识已反转为相反方向时，立即提前平仓避免硬扛反转。\n"
                "举例：原本持有 BTC 多单，突然行情切换且智能择策转为 SHORT (做空)，系统立即平多再考虑顺势做空。",
            ),
            (
                self.chk_one_per_sym,
                "同一合约只保留 1 个仓位",
                "同一交易对已有未平仓位或挂单时，不再重复同方向/同币开第二单，防止单一币种风险叠加。\n"
                "举例：账户上已经持有 ETH-USDT-SWAP 多单，后续其他策略再出 ETH 信号将跳过不开新仓。",
            ),
        )
        for chk, title_i, exp_i in risk_items:
            v2.addWidget(explained(chk, title_i, exp_i))

        row_day = QHBoxLayout()
        self.chk_daily_stop = QCheckBox("启用日亏停机")
        self.sp_daily_stop = QDoubleSpinBox()
        self.sp_daily_stop.setRange(0.5, 100.0)
        self.sp_daily_stop.setSuffix(" %")
        self.sp_daily_stop.setFixedWidth(120)
        row_day.addWidget(
            explained(
                self.chk_daily_stop,
                "日亏停机保护 (%)",
                "当今日已实现亏损达到账户权益指定百分比时，自动停止开新仓防止情绪化连续失血。\n"
                "举例：账户 10,000U 设日亏 5%，今日累计亏损达 -500U 后，当日剩余时间只平不新开。",
            )
        )
        row_day.addStretch(1)
        row_day.addWidget(self.sp_daily_stop)
        v2.addLayout(row_day)

        row_consec = QHBoxLayout()
        self.chk_consec_stop = QCheckBox("启用连亏停机")
        self.sp_consec_stop = QSpinBox()
        self.sp_consec_stop.setRange(1, 50)
        self.sp_consec_stop.setSuffix(" 单")
        self.sp_consec_stop.setFixedWidth(120)
        row_consec.addWidget(
            explained(
                self.chk_consec_stop,
                "连续亏损次数熔断",
                "当连续 N 笔交易均以亏损平仓时触发熔断停机，提示策略可能不适应当前极端行情。\n"
                "举例：设为 4 单，若最近连续 4 笔全部触发止损，则自动停机等待你切换代数或调整参数。",
            )
        )
        row_consec.addStretch(1)
        row_consec.addWidget(self.sp_consec_stop)
        v2.addLayout(row_consec)
        attach_expand_button(g_risk, title="止盈止损与可选风控")
        lay.addWidget(g_risk)

        # Group 3: Universe & Strategies
        g_strat = QGroupBox("交易币池与策略选择")
        v3 = QVBoxLayout(g_strat)
        v3.setSpacing(7)
        f3 = QFormLayout()
        f3.setSpacing(8)
        f3.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.cb_generation = QComboBox()
        self.cb_generation.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_generation.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_generation.setMinimumContentsLength(6)
        self.cb_generation.setMinimumWidth(0)
        self.btn_refresh_gen = QPushButton("刷新")
        self.btn_refresh_gen.setFixedWidth(52)
        self.btn_refresh_gen.setToolTip("重新读取最新升级的量策代数列表")
        self.btn_refresh_gen.clicked.connect(lambda: self._reload_generations(preserve_current=False))
        gen_row = QWidget()
        gen_lay = QHBoxLayout(gen_row)
        gen_lay.setContentsMargins(0, 0, 0, 0)
        gen_lay.setSpacing(6)
        gen_lay.addWidget(self.cb_generation, 1)
        gen_lay.addWidget(self.btn_refresh_gen)
        f3.addRow(
            "量策代数",
            explained(
                gen_row,
                "量策进化代数版本",
                "切换不同代数的量策参数集（如 Gen-1 基线、Gen-2 保本锁利、或在「历史回测」升级的 Gen-3/Gen-4）。\n"
                "举例：在「历史回测」点「升级并生成新一代量策」生成 Gen-3 后，点此「刷新」并选中 Gen-3 即可实盘/模拟应用。",
            ),
        )

        self.cb_trading_mode = QComboBox()
        self.cb_trading_mode.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_trading_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cb_trading_mode.setMinimumContentsLength(6)
        self.cb_trading_mode.setMinimumWidth(0)
        for m_id, m_lbl in LIVE_MODE_OPTIONS:
            self.cb_trading_mode.addItem(m_lbl, m_id)
        f3.addRow(
            "交易模式",
            explained(
                self.cb_trading_mode,
                "自动交易持仓与扫盘节奏模式",
                "• 短线快周转 (20~60m)：8h(96根)实证、10m重扫、30m停滞快撤、提早保本/追踪并平仓后立即重选开新机会；\n"
                "• 标准日内 (1~4h)：12h(144根)实证、15m重扫、45m停滞清仓，平衡周转与盈亏比；\n"
                "• 趋势波段 (4~12h)：20h(240根)实证、30m重扫、75m停滞与宽追踪，拿足主升浪；\n"
                "• 主流稳健：16h(192根)实证、20m重扫，抬高准入分与手续费安全门槛。",
            ),
        )
        self.lbl_trading_mode_note = QLabel(get_trading_mode(DEFAULT_TRADING_MODE_ID).summary_cn)
        self.lbl_trading_mode_note.setObjectName("CardBody")
        self.lbl_trading_mode_note.setWordWrap(True)
        f3.addRow("", self.lbl_trading_mode_note)

        self.cb_sel_mode = QComboBox()
        self.cb_sel_mode.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_sel_mode.addItem("智能择策 (29策自动选Top-K)", "adaptive")
        self.cb_sel_mode.addItem("经典手动勾选 (仅用下方勾选)", "classic")
        f3.addRow(
            "择策模式",
            explained(
                self.cb_sel_mode,
                "智能择策 vs 经典手动模式",
                "智能择策：对每个币种实时计算特征画像 + 近 240 根 K 线滚动实证，自动选出 Top-K 最适配策略；经典模式：只运行下方你手动打勾的策略。\n"
                "举例：BTC 处于单边趋势时智能择策会自动重用趋势突破策略，而同时震荡的山寨币会自动启用均值回归策略。",
            ),
        )

        self.sp_top_k = QSpinBox()
        self.sp_top_k.setRange(0, 8)
        self.sp_top_k.setSpecialValueText("自动动态 (0~8个)")
        self.sp_top_k.setSuffix(" 个/币")
        f3.addRow(
            "智能择策策略数",
            explained(
                self.sp_top_k,
                "每币入选策略数量 (Top-K)",
                "0 = 自动动态（按达标质量动态挑 0~8 个，无好机会可挑 0 个直接观望）；1~8 = 每个币固定取评分最高的 K 个策略投票。\n"
                "举例：设为 0 时，若遇剧烈插针无明确方向，该币入选 0 策自动空仓；设为 3 时，每币固定由前 3 名策略加权表决。",
            ),
        )

        self.ed_fixed_symbols = QLineEdit()
        self.ed_fixed_symbols.setPlaceholderText("BTC-USDT-SWAP, ETH-USDT-SWAP")
        f3.addRow(
            "固定币种",
            explained(
                self.ed_fixed_symbols,
                "固定监控永续合约池",
                "无论市场成交额如何变化，每轮必扫描的 OKX 永续合约列表（用英文逗号分隔）。\n"
                "举例：填入 BTC-USDT-SWAP, ETH-USDT-SWAP，哪怕某天山寨币成交额更高，BTC 和 ETH 也一定会参与策略扫描。",
            ),
        )

        self.sp_top_n = QSpinBox()
        self.sp_top_n.setRange(0, 30)
        self.sp_top_n.setSuffix(" 个")
        f3.addRow(
            "成交额自动前N",
            explained(
                self.sp_top_n,
                "自动按 24h 成交额补充前 N 币种",
                "在固定币种之外，自动从欧易全市场拉取 24 小时成交额排名前 N 的高流动性永续合约加入监控池。\n"
                "举例：固定币种 2 个 + 成交额前 N 设为 5，则总计最多扫 7 个最活跃主流币；设为 0 则只做上面填写的固定币种。",
            ),
        )

        self.sp_poll = QSpinBox()
        self.sp_poll.setRange(1, 300)
        self.sp_poll.setSuffix(" 秒")
        f3.addRow(
            "轮询间隔",
            explained(
                self.sp_poll,
                "行情与风控巡检周期 (秒)",
                "机器人每隔多少秒检查一次最新 K 线、浮盈移动保本、追踪止盈与出场条件；推荐 2~5 秒，1 秒为极速模式。\n"
                "举例：设为 3 秒，当持仓浮盈刚突破 +0.8R 时，最多 3 秒内就会自动把止损上移锁住保本。",
            ),
        )
        v3.addLayout(f3)

        # Adaptive mode summary card (shown when selection_mode == "adaptive")
        self.adaptive_info_box = QFrame()
        self.adaptive_info_box.setObjectName("AdaptiveCard")
        al = QVBoxLayout(self.adaptive_info_box)
        al.setContentsMargins(10, 9, 10, 9)
        al.setSpacing(4)
        lbl_at = QLabel("● 智能自选已接管（29 策略动态择优）")
        lbl_at.setObjectName("AdaptiveTitle")
        lbl_ab = QLabel(
            "覆盖 6 大类：趋势(10) · 均值回归(5) · 价格行为(6) · 缠论(3) · 横截面(3) · 衍生品(2)\n"
            "系统会按各币量化画像与近 144 根 5m K 线（12小时短线）滚动实证自动挑出最优策略组合，并内置停滞主动平仓。"
        )
        lbl_ab.setWordWrap(True)
        lbl_ab.setObjectName("AdaptiveBody")
        self.lbl_adaptive_body = lbl_ab
        al.addWidget(lbl_at)
        al.addWidget(lbl_ab)
        v3.addWidget(self.adaptive_info_box)

        # Classic manual strategy checkboxes (ONLY shown when selection_mode == "classic")
        self.classic_strat_box = QWidget()
        cl = QVBoxLayout(self.classic_strat_box)
        cl.setContentsMargins(0, 2, 0, 0)
        cl.setSpacing(6)
        self.chk_regime = QCheckBox("启用行情状态自动路由（趋势/震荡/过渡）")
        cl.addWidget(self.chk_regime)

        self.strategy_checks: dict[str, QCheckBox] = {}
        for sid, label in available_strategies():
            chk = QCheckBox(label)
            self.strategy_checks[sid] = chk
            cl.addWidget(chk)
        v3.addWidget(self.classic_strat_box)
        attach_expand_button(g_strat, title="交易币池与策略选择")
        lay.addWidget(g_strat)

        self.btn_save = QPushButton("保存并应用设置")
        self.btn_save.setObjectName("SaveBtn")
        self.btn_save.clicked.connect(self._save_settings_from_ui)
        lay.addWidget(self.btn_save)
        lay.addStretch(1)
        return panel

    def _build_monitor_tabs(self) -> QTabWidget:
        tabs = QTabWidget()
        tabs.setMinimumWidth(520)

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
        self.tbl_positions.setWordWrap(True)
        self.tbl_positions.verticalHeader().setDefaultSectionSize(48)
        hp = self.tbl_positions.horizontalHeader()
        hp.setStretchLastSection(False)
        hp.setMinimumSectionSize(52)
        for col_i in range(9):
            hp.setSectionResizeMode(col_i, QHeaderView.ResizeMode.ResizeToContents)
        hp.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)
        hp.setSectionResizeMode(10, QHeaderView.ResizeMode.Fixed)
        self.tbl_positions.setColumnWidth(10, 96)
        tabs.addTab(self.tbl_positions, "当前持仓 (0)")

        # Tab 2: Open Orders & SL/TP Algos
        w_orders = QWidget()
        lo = QVBoxLayout(w_orders)
        hdr_o = QHBoxLayout()
        hdr_o.setContentsMargins(0, 0, 0, 0)
        hdr_o.addWidget(QLabel("普通委托挂单"))
        hdr_o.addStretch(1)
        lo.addLayout(hdr_o)
        self.tbl_orders = self._make_table(["合约", "方向", "类型", "委托价", "数量", "状态", "委托ID", "操作"])
        ho = self.tbl_orders.horizontalHeader()
        ho.setStretchLastSection(False)
        for col_i in range(6):
            ho.setSectionResizeMode(col_i, QHeaderView.ResizeMode.ResizeToContents)
        ho.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        ho.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.tbl_orders.setColumnWidth(7, 84)
        attach_expand_button(self.tbl_orders, title="普通委托挂单", host_button_in=hdr_o)
        lo.addWidget(self.tbl_orders)

        hdr_a = QHBoxLayout()
        hdr_a.setContentsMargins(0, 0, 0, 0)
        hdr_a.addWidget(QLabel("交易所端止盈 / 止损条件单"))
        hdr_a.addStretch(1)
        lo.addLayout(hdr_a)
        self.tbl_algos = self._make_table(
            ["合约", "类型 / 方向", "止损 (SL)", "止盈 (TP)", "数量", "状态", "条件单ID", "操作"]
        )
        self.tbl_algos.setWordWrap(True)
        self.tbl_algos.verticalHeader().setDefaultSectionSize(44)
        ha = self.tbl_algos.horizontalHeader()
        ha.setStretchLastSection(False)
        for col_i in (0, 1, 4, 5, 6):
            ha.setSectionResizeMode(col_i, QHeaderView.ResizeMode.ResizeToContents)
        ha.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        ha.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        ha.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.tbl_algos.setColumnWidth(7, 84)
        attach_expand_button(self.tbl_algos, title="交易所端止盈/止损条件单", host_button_in=hdr_a)
        lo.addWidget(self.tbl_algos)
        tabs.addTab(w_orders, "委托与止盈止损 (0)")

        # Tab 3: Live Strategy Scan (with animated loading overlay & bottom progress bar)
        w_scan = QWidget()
        ls = QVBoxLayout(w_scan)
        ls.setSpacing(8)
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

        self.scan_stack = QStackedWidget()
        self.tbl_scans = self._make_table(
            ["合约", "行情状态", "结论", "当前入选策略", "动态调整状态", "说明/原因", "更新时间"]
        )
        self.tbl_scans.setWordWrap(True)
        self.tbl_scans.verticalHeader().setDefaultSectionSize(44)
        hs = self.tbl_scans.horizontalHeader()
        hs.setStretchLastSection(False)
        for col_i in (0, 1, 2, 4, 6):
            hs.setSectionResizeMode(col_i, QHeaderView.ResizeMode.ResizeToContents)
        hs.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.tbl_scans.setColumnWidth(3, 210)
        hs.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.scan_stack.addWidget(self.tbl_scans)

        # Centered animated loading view shown when running before first scan completes
        loading_page = QWidget()
        lp_lay = QVBoxLayout(loading_page)
        lp_lay.addStretch(1)
        card = QFrame()
        card.setObjectName("ScanLoadingCard")
        card.setFixedWidth(400)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(24, 22, 24, 22)
        cl.setSpacing(12)
        cl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.scan_big_spinner = SpinnerWidget(card, size=34, color="#45d6b8", line_width=3.2)
        cl.addWidget(self.scan_big_spinner, 0, Qt.AlignmentFlag.AlignCenter)
        self.lbl_scan_loading = QLabel("自动交易已启动，正在扫描合约池并评估 29 策略...")
        self.lbl_scan_loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_scan_loading.setWordWrap(True)
        self.lbl_scan_loading.setObjectName("ScanLoadingText")
        cl.addWidget(self.lbl_scan_loading)
        self.scan_big_progress = QProgressBar()
        self.scan_big_progress.setObjectName("ScanProgress")
        self.scan_big_progress.setTextVisible(False)
        self.scan_big_progress.setRange(0, 0)  # indeterminate until first progress arrives
        self.scan_big_progress.setFixedWidth(320)
        cl.addWidget(self.scan_big_progress, 0, Qt.AlignmentFlag.AlignCenter)
        lp_lay.addWidget(card, 0, Qt.AlignmentFlag.AlignCenter)
        lp_lay.addStretch(1)
        self.scan_stack.addWidget(loading_page)
        ls.addWidget(self.scan_stack, 1)

        # Bottom live scan progress footer (visible whenever engine is running)
        self.scan_footer = QFrame()
        self.scan_footer.setObjectName("ScanFooter")
        sf = QHBoxLayout(self.scan_footer)
        sf.setContentsMargins(12, 7, 12, 7)
        sf.setSpacing(10)
        self.scan_mini_spinner = SpinnerWidget(self.scan_footer, size=16, color="#45d6b8", line_width=2.2)
        sf.addWidget(self.scan_mini_spinner)
        self.lbl_scan_progress = QLabel("准备开始实时策略扫描...")
        self.lbl_scan_progress.setObjectName("ScanProgressText")
        sf.addWidget(self.lbl_scan_progress, 1)
        self.scan_bar = QProgressBar()
        self.scan_bar.setObjectName("ScanProgress")
        self.scan_bar.setTextVisible(False)
        self.scan_bar.setFixedWidth(180)
        self.scan_bar.setRange(0, 0)
        sf.addWidget(self.scan_bar)
        self.scan_footer.setVisible(False)
        ls.addWidget(self.scan_footer)

        tabs.addTab(w_scan, "实时策略扫描")

        # Tab 4: Closed Trades History
        w_hist = QWidget()
        lh = QVBoxLayout(w_hist)
        bar_h = QHBoxLayout()
        bar_h.addWidget(QLabel("已完成交易记录（SQLite 持久化，自动同步 trades.csv）"))
        bar_h.addStretch(1)
        self.btn_collect_losses = QPushButton("📥 采集交易与智能止盈记录到升级中心")
        self.btn_collect_losses.setToolTip(
            "收集模拟盘/实盘全部已平仓与智能止盈/亏损回吐记录到「策略升级数据采集中心」，与回测差异联合升级量策"
        )
        self.btn_collect_losses.clicked.connect(self._collect_losses_to_hub)
        bar_h.addWidget(self.btn_collect_losses)
        btn_csv = QPushButton("打开 trades.csv 目录")
        btn_csv.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.engine.store.db_path.parent)))
        )
        bar_h.addWidget(btn_csv)
        lh.addLayout(bar_h)
        self.tbl_history = self._make_table(
            [
                "ID",
                "时间",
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
        hh = self.tbl_history.horizontalHeader()
        hh.setStretchLastSection(False)
        for col_i in (0, 1, 2, 3, 4, 5, 6, 7, 9, 10):
            hh.setSectionResizeMode(col_i, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        lh.addWidget(self.tbl_history)
        tabs.addTab(w_hist, "历史成交")

        # Tab 5: Live Log
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(1500)
        tabs.addTab(self.log_box, "运行日志")

        attach_expand_button(tabs, title="自动交易实时监控区")
        self.tabs = tabs
        return tabs

    def _make_table(self, headers: list[str]) -> QTableWidget:
        tbl = QTableWidget(0, len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setAlternatingRowColors(True)
        tbl.verticalHeader().setVisible(False)
        tbl.verticalHeader().setDefaultSectionSize(36)
        hdr = tbl.horizontalHeader()
        hdr.setResizeContentsPrecision(25)
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hdr.setStretchLastSection(True)
        return tbl

    # ---------- Settings Sync ----------

    def _connect_settings_dirty_signals(self) -> None:
        for cb in (
            self.cb_margin,
            self.cb_leverage_mode,
            self.cb_order_type,
            self.cb_sizing,
            self.cb_generation,
            self.cb_trading_mode,
            self.cb_sel_mode,
        ):
            cb.currentIndexChanged.connect(self._on_settings_edited)
        for sp in (
            self.sp_leverage,
            self.sp_risk_pct,
            self.sp_fixed_margin,
            self.sp_max_pos,
            self.sp_manual_sl_pct,
            self.sp_manual_tp_pct,
            self.sp_daily_stop,
            self.sp_consec_stop,
            self.sp_top_k,
            self.sp_top_n,
            self.sp_poll,
        ):
            sp.valueChanged.connect(self._on_settings_edited)
        self.ed_fixed_symbols.textChanged.connect(self._on_settings_edited)
        for chk in (
            self.chk_use_smart_exit,
            self.chk_sl,
            self.chk_tp,
            self.chk_adaptive_exit,
            self.chk_breakeven,
            self.chk_trailing_tp,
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
        self._sync_selection_mode_ui()
        self._sync_trading_mode_note()
        self._sync_save_button()

    def _sync_trading_mode_note(self) -> None:
        if not hasattr(self, "cb_trading_mode"):
            return
        mode_id = normalize_trading_mode(self.cb_trading_mode.currentData(), allow_auto=False)
        ms = get_trading_mode(mode_id)
        if hasattr(self, "lbl_trading_mode_note"):
            self.lbl_trading_mode_note.setText(ms.summary_cn)
        if hasattr(self, "lbl_adaptive_body"):
            hours = ms.lookback_bars * 5 / 60.0
            stag_m = ms.stagnation_bars_cap * 5
            self.lbl_adaptive_body.setText(
                f"覆盖 6 大类：趋势(10) · 均值回归(5) · 价格行为(6) · 缠论(3) · 横截面(3) · 衍生品(2)\n"
                f"当前「{ms.short_label}」按近 {ms.lookback_bars} 根 5m K 线（{hours:g}小时）滚动实证 · "
                f"每 {ms.rescan_min} 分钟动态重扫 · 最长 {stag_m} 分钟停滞主动平仓。"
            )

    def _sync_selection_mode_ui(self) -> None:
        is_adaptive = self.cb_sel_mode.currentData() == "adaptive"
        self.adaptive_info_box.setVisible(is_adaptive)
        self.classic_strat_box.setVisible(not is_adaptive)
        self.sp_top_k.setEnabled(is_adaptive)
        is_dyn_lev = self.cb_leverage_mode.currentData() == "dynamic"
        self.lbl_leverage_field.setText("最高杠杆上限" if is_dyn_lev else "固定杠杆倍数")
        self.chk_auto_lev.setEnabled(is_dyn_lev)
        is_risk = self.cb_sizing.currentData() == "risk_pct"
        self._order_form.setRowVisible(self._row_risk_pct, is_risk)
        self._order_form.setRowVisible(self._row_fixed_margin, not is_risk)
        self.sp_risk_pct.setEnabled(is_risk)
        self.sp_fixed_margin.setEnabled(not is_risk)
        use_smart = self.chk_use_smart_exit.isChecked()
        self._order_form.setRowVisible(self._row_manual_sl, not use_smart)
        self._order_form.setRowVisible(self._row_manual_tp, not use_smart)
        self.sp_manual_sl_pct.setEnabled(not use_smart)
        self.sp_manual_tp_pct.setEnabled(not use_smart)
        self.smart_exit_sub_box.setVisible(use_smart)
        self.lbl_manual_exit_hint.setVisible(not use_smart)
        self.sp_daily_stop.setVisible(self.chk_daily_stop.isChecked())
        self.sp_consec_stop.setVisible(self.chk_consec_stop.isChecked())

    def _sync_save_button(self) -> None:
        is_saved = (
            self._settings_saved
            and self._applied_ui_snapshot is not None
            and self._read_settings_from_ui() == self._applied_ui_snapshot
        )
        self.btn_save.setText("✓ 已设置好" if is_saved else "保存并应用设置")
        self._set_widget_prop(self.btn_save, "saved", "true" if is_saved else "false")
        if hasattr(self, "lbl_cfg_state"):
            self.lbl_cfg_state.setText("✓ 已保存" if is_saved else "● 待保存")
            self._set_widget_prop(self.lbl_cfg_state, "saved", "true" if is_saved else "false")

    def _reload_generations(self, *, preserve_current: bool = True, select_gen_id: str | None = None) -> None:
        mgr = GenerationManager()
        try:
            self._gen_file_mtime = mgr.path.stat().st_mtime if mgr.path.is_file() else None
        except OSError:
            self._gen_file_mtime = None
        gens = mgr.list_generations()
        cur_data = self.cb_generation.currentData() if preserve_current else None
        target_id = select_gen_id or cur_data or self.settings.quant_generation or mgr.get_active_generation_id()
        if not any(g.gen_id == target_id for g in gens):
            target_id = mgr.get_active_generation_id()
        prev_loading = self._loading_settings
        self._loading_settings = True
        try:
            self.cb_generation.blockSignals(True)
            self.cb_generation.clear()
            for g in gens:
                self.cb_generation.addItem(f"Gen-{g.number} · {g.label}", g.gen_id)
                row_idx = self.cb_generation.count() - 1
                self.cb_generation.setItemData(row_idx, f"{g.display_title()}\n{g.notes}", Qt.ItemDataRole.ToolTipRole)
            idx = self.cb_generation.findData(target_id)
            if idx >= 0:
                self.cb_generation.setCurrentIndex(idx)
            self.cb_generation.blockSignals(False)
        finally:
            self._loading_settings = prev_loading
        if select_gen_id and any(g.gen_id == select_gen_id for g in gens):
            self.settings = replace(self.settings, quant_generation=select_gen_id)
            self.settings.save(self.settings_path)
            self.engine.update_settings(self.settings)
            self._sync_save_button_state()
            self._append_log(f"[全域升级] 自动交易已自动同步切换至最新量策代数：{select_gen_id}")

    def _collect_losses_to_hub(self) -> None:
        res = EvolutionHub().collect_okx_losses_from_store(
            self.engine.store,
            mode=self.settings.mode,
            live_positions=self._live_positions,
        )
        total_trades = int(res.get("total_okx_trades", 0) or 0)
        total_losses = int(res.get("total_okx_losses", 0) or 0)
        self._history_sig = None
        closed_now = self._last_closed_trades or self.engine.store.recent_closed_trades(self.settings.mode, limit=200)
        self._render_history_table(closed_now)
        self._append_log(
            f"[升级汇合] 已从欧易({self.settings.mode})收集 {res['collected_count']} 笔交易/智能止盈记录"
            f"（累计平仓 {total_trades} 笔，含亏损 {total_losses} 笔）。"
        )
        show_notice(
            self,
            title="欧易交易与智能止盈记录已汇合",
            headline=f"已同步至策略升级数据采集中心（累计 {total_trades} 笔 / 亏损 {total_losses} 笔）",
            body=(
                f"本次从欧易 {self.settings.mode.upper()} 扫描入库 {res['collected_count']} 笔交易与智能止盈结果。\n"
                "可前往「策略分析 → 策略升级数据采集中心」查看四源汇合诊断（含智能止盈与动态杠杆分析）并一键升级新一代量策。"
            ),
            tone="info",
        )

    def _load_settings_into_ui(self) -> None:
        s = self.settings
        self._loading_settings = True
        try:
            self._reload_generations(preserve_current=False)
            g_idx = self.cb_generation.findData(s.quant_generation)
            if g_idx >= 0:
                self.cb_generation.setCurrentIndex(g_idx)
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(0 if s.mode == "demo" else 1)
            self.mode_combo.blockSignals(False)
            self.cb_margin.setCurrentIndex(0 if s.margin_mode == "isolated" else 1)
            self.cb_leverage_mode.setCurrentIndex(0 if s.leverage_mode == "dynamic" else 1)
            self.sp_leverage.setValue(s.leverage)
            self.cb_order_type.setCurrentIndex(0 if s.order_type == "market" else 1)
            self.cb_sizing.setCurrentIndex(0 if s.sizing_mode == "risk_pct" else 1)
            self.sp_risk_pct.setValue(s.risk_pct)
            self.sp_fixed_margin.setValue(s.fixed_margin_usdt)
            self.sp_max_pos.setValue(s.max_positions)
            self.chk_use_smart_exit.setChecked(s.use_smart_exit)
            self.sp_manual_sl_pct.setValue(s.manual_sl_pct)
            self.sp_manual_tp_pct.setValue(s.manual_tp_pct)
            self.chk_sl.setChecked(s.attach_sl)
            self.chk_tp.setChecked(s.attach_tp)
            self.chk_adaptive_exit.setChecked(s.enable_adaptive_exit)
            self.chk_breakeven.setChecked(s.enable_breakeven)
            self.chk_trailing_tp.setChecked(s.enable_trailing_tp)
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
            tm_idx = self.cb_trading_mode.findData(normalize_trading_mode(s.trading_mode, allow_auto=False))
            if tm_idx >= 0:
                self.cb_trading_mode.setCurrentIndex(tm_idx)
            self.sp_top_k.setValue(s.adaptive_top_k)
            self.ed_fixed_symbols.setText(", ".join(s.fixed_symbols))
            self.sp_top_n.setValue(s.top_volume_n)
            self.sp_poll.setValue(s.poll_interval_sec)
            self.chk_regime.setChecked(s.use_regime_routing)
            for sid, chk in self.strategy_checks.items():
                chk.setChecked(sid in s.enabled_strategies)
        finally:
            self._loading_settings = False
        self._sync_selection_mode_ui()
        self._sync_trading_mode_note()
        self._applied_ui_snapshot = self._read_settings_from_ui()
        self._sync_save_button()
        self._sync_running_buttons()

    def _read_settings_from_ui(self) -> TraderSettings:
        fixed = [x.strip().upper() for x in self.ed_fixed_symbols.text().replace("，", ",").split(",") if x.strip()]
        enabled = [sid for sid, chk in self.strategy_checks.items() if chk.isChecked()]
        mode_id = normalize_trading_mode(self.cb_trading_mode.currentData(), allow_auto=False)
        mode_spec = get_trading_mode(mode_id)
        return TraderSettings(
            mode=self.mode_combo.currentData(),
            margin_mode=self.cb_margin.currentData(),
            leverage_mode=self.cb_leverage_mode.currentData(),
            leverage=self.sp_leverage.value(),
            order_type=self.cb_order_type.currentData(),
            sizing_mode=self.cb_sizing.currentData(),
            risk_pct=self.sp_risk_pct.value(),
            fixed_margin_usdt=self.sp_fixed_margin.value(),
            max_positions=self.sp_max_pos.value(),
            use_smart_exit=self.chk_use_smart_exit.isChecked(),
            manual_sl_pct=float(self.sp_manual_sl_pct.value()),
            manual_tp_pct=float(self.sp_manual_tp_pct.value()),
            attach_sl=self.chk_sl.isChecked(),
            attach_tp=self.chk_tp.isChecked(),
            enable_adaptive_exit=self.chk_adaptive_exit.isChecked(),
            enable_breakeven=self.chk_breakeven.isChecked(),
            enable_trailing_tp=self.chk_trailing_tp.isChecked(),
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
            quant_generation=str(self.cb_generation.currentData() or self.settings.quant_generation or "gen_2"),
            trading_mode=mode_id,
            adaptive_lookback_bars=mode_spec.lookback_bars,
            adaptive_rescan_min=mode_spec.rescan_min,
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
            if new_settings.selection_mode == "classic" and not new_settings.enabled_strategies:
                show_notice(
                    self,
                    title="设置提示",
                    headline="至少需要勾选 1 个策略",
                    body="当前处于「经典手动勾选」模式，请至少勾选 1 个策略后再保存。",
                    tone="warn",
                )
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
            show_notice(self, title="设置错误", headline="参数校验未通过", body=str(exc), tone="danger")
            return False

    def _on_mode_combo_changed(self) -> None:
        target = self.mode_combo.currentData()
        if target == "live":
            confirmed = ask_confirm(
                self,
                title="切换至实盘确认",
                headline="确定切换到【欧易实盘】模式吗？",
                body="启动自动交易或手动下单将动用真实账户资金。\n请先确认实盘 API Key 与风控参数设置无误。",
                tone="danger",
                confirm_text="确认切换到实盘",
                cancel_text="保持模拟盘",
                danger_confirm=True,
            )
            if not confirmed:
                self.mode_combo.blockSignals(True)
                self.mode_combo.setCurrentIndex(0)
                self.mode_combo.blockSignals(False)
                self._sync_save_button()
                return
        if self.engine.running:
            self.engine.stop()
        self._save_settings_from_ui()
        self._sync_running_buttons()
        self._close_pos_ws()
        self._poll_live_account()

    def _update_mode_badge(self) -> None:
        is_live = self.settings.mode == "live"
        running_str = "运行中" if self.engine.running else "已停止"
        text = ("实盘 LIVE · " if is_live else "模拟盘 DEMO · ") + running_str
        key = (text, is_live)
        if self._last_mode_badge_key == key:
            return
        self._last_mode_badge_key = key
        self.mode_badge.setText(text)
        target_name = "BadgeLive" if is_live else "BadgeDemo"
        if self.mode_badge.objectName() != target_name:
            self.mode_badge.setObjectName(target_name)
            self.mode_badge.style().unpolish(self.mode_badge)
            self.mode_badge.style().polish(self.mode_badge)
        self.btn_test.setEnabled(not is_live and not self.engine.running)
        self.mode_changed.emit(text)

    # ---------- Live Dynamic Account & WebSocket Mark-Price Streaming ----------

    def _poll_live_account(self) -> None:
        if not self.isVisible() or self._live_refresh_busy:
            return
        import time as _t

        if self.engine.running and (_t.monotonic() - self._last_snapshot_ts) < 2.2:
            return
        self._live_refresh_busy = True
        self._run_bg("live_poll", self.engine.refresh_live_account_fast)

    def _close_pos_ws(self) -> None:
        self._pos_ws_syms = ()
        self._pos_ws_mode = ""
        if self._pos_ws is not None:
            try:
                self._pos_ws.abort()
                self._pos_ws.deleteLater()
            except Exception:  # noqa: BLE001
                pass
            self._pos_ws = None

    def _sync_pos_ws(self) -> None:
        if not self.isVisible():
            self._close_pos_ws()
            return
        syms = tuple(sorted({p["instId"] for p in self._live_positions if p.get("instId")}))
        mode = self.settings.mode
        if not syms:
            self._close_pos_ws()
            return
        if self._pos_ws is not None and self._pos_ws_syms == syms and self._pos_ws_mode == mode:
            return
        self._close_pos_ws()
        self._pos_ws_syms = syms
        self._pos_ws_mode = mode

        ws = QWebSocket()
        proxy_url = resolve_proxy(load_env(self.env_path))
        if proxy_url:
            parsed = urlparse(proxy_url)
            if parsed.hostname and parsed.port:
                ptype = (
                    QNetworkProxy.ProxyType.Socks5Proxy
                    if parsed.scheme.startswith("socks")
                    else QNetworkProxy.ProxyType.HttpProxy
                )
                ws.setProxy(QNetworkProxy(ptype, parsed.hostname, parsed.port))
        ws.connected.connect(self._on_pos_ws_connected)
        ws.textMessageReceived.connect(self._on_pos_ws_message)
        self._pos_ws = ws
        url = (
            "wss://wspap.okx.com:8443/ws/v5/public?brokerId=9999"
            if mode == "demo"
            else "wss://ws.okx.com:8443/ws/v5/public"
        )
        ws.open(QUrl(url))

    def _on_pos_ws_connected(self) -> None:
        if self._pos_ws is None or not self._pos_ws_syms:
            return
        args = [{"channel": "mark-price", "instId": sym} for sym in self._pos_ws_syms]
        self._pos_ws.sendTextMessage(json.dumps({"op": "subscribe", "args": args}))

    def _on_pos_ws_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except Exception:  # noqa: BLE001
            return
        data = msg.get("data")
        if not data or not isinstance(data[0], dict):
            return
        row_data = data[0]
        inst_id = str(row_data.get("instId", ""))
        mark_str = row_data.get("markPx")
        if not inst_id or not mark_str:
            return
        try:
            mark_px = Decimal(str(mark_str))
        except Exception:  # noqa: BLE001
            return
        if mark_px <= 0:
            return

        updated_any = False
        new_upl_sum = Decimal("0")
        for r, p in enumerate(self._live_positions):
            if r >= self.tbl_positions.rowCount():
                break
            if p["instId"] == inst_id:
                old_mark = p["markPx"]
                old_upl = p["upl"]
                p["markPx"] = mark_px
                ct_mult = p.get("ctValMult", Decimal("0"))
                avg_px = p["avgPx"]
                if ct_mult > 0 and avg_px > 0 and p["qty"] > 0:
                    diff = (mark_px - avg_px) if p["side"] == "LONG" else (avg_px - mark_px)
                    upl = diff * p["qty"] * ct_mult
                    p["upl"] = upl
                    if p.get("margin", Decimal("0")) > 0:
                        p["uplRatio"] = upl / p["margin"]
                upl_now = p["upl"]
                upl_pct = p["uplRatio"] * Decimal("100")

                # Update mark price, UPL, and ROE cells in-place with subtle live flash
                mark_item = self.tbl_positions.item(r, 5)
                upl_item = self.tbl_positions.item(r, 7)
                roe_item = self.tbl_positions.item(r, 8)
                if mark_item is not None:
                    mark_item.setText(f"{mark_px:.4f}")
                if upl_item is not None:
                    upl_item.setText(f"{upl_now:+.4f}")
                    upl_item.setForeground(QColor("#3bd198" if upl_now >= 0 else "#f06565"))
                if roe_item is not None:
                    roe_item.setText(f"{upl_pct:+.2f}%")
                    roe_item.setForeground(QColor("#3bd198" if upl_now >= 0 else "#f06565"))

                if mark_px != old_mark:
                    up_pnl = upl_now >= old_upl
                    flash_bg = QBrush(QColor(59, 209, 152, 42) if up_pnl else QColor(240, 101, 101, 42))
                    for col_i in (5, 7, 8):
                        it = self.tbl_positions.item(r, col_i)
                        if it is not None:
                            it.setBackground(flash_bg)
                            self._flashed_cells.append((r, col_i))
                    self._flash_clear_timer.start(280)
                updated_any = True
            new_upl_sum += p["upl"]

        if updated_any:
            live_eq = self._base_equity + (new_upl_sum - self._base_upl_sum)
            self.metric_equity[1].setText(f"{live_eq:,.2f}")
            self.lbl_live_dot.setText(f"● 实时推送 {datetime.now().strftime('%H:%M:%S')}")

    def _clear_cell_flashes(self) -> None:
        clear_brush = QBrush()
        for r, c in self._flashed_cells:
            if r < self.tbl_positions.rowCount():
                it = self.tbl_positions.item(r, c)
                if it is not None:
                    it.setBackground(clear_brush)
        self._flashed_cells.clear()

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
            confirmed = ask_confirm(
                self,
                title="实盘自动交易最终确认",
                headline="确定以【实盘真实资金】启动自动交易？",
                body=(
                    f"杠杆设置：{self.settings.leverage}x（{'逐仓' if self.settings.margin_mode == 'isolated' else '全仓'}）\n"
                    f"最大同时持仓：{self.settings.max_positions} 个\n"
                    "请再次确认止盈止损与仓位参数无误。"
                ),
                tone="danger",
                confirm_text="确认启动实盘",
                cancel_text="取消",
                danger_confirm=True,
            )
            if not confirmed:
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
            show_notice(self, title="提示", headline="仅限模拟盘使用", body="管道自测仅限模拟盘模式运行。", tone="info")
            return
        self.btn_test.setEnabled(False)
        self._append_log("正在启动模拟盘管道自测（开仓 + 附带SL/TP + 平仓）...")
        self._run_bg("test", lambda: self.engine.run_test_roundtrip("SOL-USDT-SWAP"))

    def _close_position_clicked(self, inst_id: str, pos_side: str, mgn_mode: str) -> None:
        mgn_cn = "逐仓" if mgn_mode == "isolated" else ("全仓" if mgn_mode == "cross" else mgn_mode)
        side_cn = {"long": "多仓", "short": "空仓", "net": "单向持仓"}.get(pos_side, pos_side)
        skip_demo = self.settings.mode == "demo" and load_ui_settings().skip_demo_confirm
        if not skip_demo:
            confirmed = ask_confirm(
                self,
                title="确认市价平仓",
                headline=f"确定立即市价平仓 {inst_id}？",
                body=(
                    f"合约标的：{inst_id}\n"
                    f"持仓模式：{mgn_cn} · {side_cn} ({mgn_mode}/{pos_side})\n"
                    "确认后将按当前市场最优价格立即全部平仓。"
                ),
                tone="danger",
                confirm_text="确认市价平仓",
                cancel_text="取消",
                danger_confirm=True,
            )
            if not confirmed:
                return
        self._run_bg(
            "manual_close",
            lambda: (
                self.engine.manual_close(inst_id, pos_side, mgn_mode),
                self.engine.refresh_live_account_fast(),
            )[1],
        )

    def _cancel_order_clicked(self, inst_id: str, ord_id: str) -> None:
        self._run_bg(
            "cancel_order",
            lambda: (
                self.engine.manual_cancel_order(inst_id, ord_id),
                self.engine.refresh_live_account_fast(),
            )[1],
        )

    def _cancel_algo_clicked(self, inst_id: str, algo_id: str) -> None:
        self._run_bg(
            "cancel_algo",
            lambda: (
                self.engine.manual_cancel_algo(inst_id, algo_id),
                self.engine.refresh_live_account_fast(),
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
        elif tag == "live_poll":
            self._live_refresh_busy = False
        if tag != "live_poll":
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
        elif tag == "live_poll":
            self._live_refresh_busy = False
            return
        self.btn_refresh.setEnabled(True)
        self.btn_rescan.setEnabled(True)
        self._sync_running_buttons()
        self._append_log(f"[{tag} 失败] {err}")
        if tag in {"start", "manual_close", "test"}:
            show_notice(self, title="操作失败", headline="请求未能完成", body=err, tone="danger")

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
        self._sync_scan_loading_ui()

    def _sync_scan_loading_ui(self) -> None:
        active = self.engine.running or self._starting or not self.btn_rescan.isEnabled()
        has_rows = self.tbl_scans.rowCount() > 0
        if active and not has_rows:
            self.scan_stack.setCurrentIndex(1)
            self.scan_big_spinner.start()
        else:
            self.scan_stack.setCurrentIndex(0)
            self.scan_big_spinner.stop(hide=False)

        self.scan_footer.setVisible(active)
        if active:
            self.scan_mini_spinner.start()
        else:
            self.scan_mini_spinner.stop(hide=False)

    def _on_scan_progress(self, done: int, total: int, message: str) -> None:
        self.lbl_scan_loading.setText(message)
        self.lbl_scan_progress.setText(message)
        if total > 0:
            self.scan_big_progress.setRange(0, total)
            self.scan_big_progress.setValue(min(done, total))
            self.scan_bar.setRange(0, total)
            self.scan_bar.setValue(min(done, total))
        else:
            self.scan_big_progress.setRange(0, 0)
            self.scan_bar.setRange(0, 0)
        self._sync_scan_loading_ui()

    def _append_log(self, line: str) -> None:
        self.log_box.appendPlainText(line)

    @staticmethod
    def _wrap_action_btn(btn: QPushButton) -> QWidget:
        if len(btn.text().strip()) <= 2:
            btn.setFixedSize(56, 24)
        else:
            btn.setFixedSize(76, 24)
        wrap = QWidget()
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(4, 2, 4, 2)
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
        import time as _t

        self._last_snapshot_ts = _t.monotonic()
        self._sync_running_buttons()
        if not snap.connected:
            self.metric_equity[1].setText("未连接")
            self.metric_avail[1].setText(snap.error[:36] if snap.error else "—")
            return

        self.metric_equity[1].setText(f"{snap.equity_usdt:,.2f}")
        self.metric_avail[1].setText(f"{snap.avail_usdt:,.2f}")
        pnl_sign = "+" if snap.today_pnl_usdt > 0 else ""
        self.metric_pnl[1].setText(f"{pnl_sign}{snap.today_pnl_usdt:.2f} USDT")
        self.metric_pos[1].setText(f"{len(snap.positions)} 仓 · {fmt_pos_mode(snap.pos_mode)}")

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

        # 1. Positions Table (zero-flicker in-place updates + live WebSocket mark-price sync)
        self._live_positions = [dict(p) for p in snap.positions]
        self._base_equity = snap.equity_usdt
        self._base_upl_sum = sum((p["upl"] for p in self._live_positions), Decimal("0"))
        self.lbl_live_dot.setText(f"● 实时动态 {datetime.now().strftime('%H:%M:%S')}")

        self.tabs.setTabText(0, f"当前持仓 ({len(snap.positions)})")
        new_keys = [(p["instId"], p["side"], p["posSide"], p["mgnMode"]) for p in snap.positions]
        same_layout = new_keys == self._pos_row_keys and self.tbl_positions.rowCount() == len(snap.positions)
        self._pos_row_keys = new_keys

        self.tbl_positions.setUpdatesEnabled(False)
        try:
            if not same_layout:
                self.tbl_positions.setRowCount(len(snap.positions))
            for r, p in enumerate(snap.positions):
                upl = p["upl"]
                upl_pct = p["uplRatio"] * Decimal("100")
                ref_px = p["avgPx"] if p["avgPx"] > 0 else p["markPx"]
                ct_mult = p.get("ctValMult", Decimal("0"))
                is_long = p["side"] == "LONG"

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
                sl_tp_summary = "\n".join(sl_tp_parts) if sl_tp_parts else "未设置"

                vals = [
                    p["instId"],
                    fmt_side(p["side"]),
                    f"{p['lever']}x {fmt_mgn_mode(p['mgnMode'])}",
                    str(p["qty"]),
                    f"{p['avgPx']:.4f}",
                    f"{p['markPx']:.4f}",
                    f"{p['liqPx']:.4f}" if p["liqPx"] > 0 else "—",
                    f"{upl:+.4f}",
                    f"{upl_pct:+.2f}%",
                    sl_tp_summary,
                ]
                theme_text = get_theme_tokens()["text"]
                for c, txt in enumerate(vals):
                    item = self.tbl_positions.item(r, c) if same_layout else None
                    if item is None:
                        item = QTableWidgetItem(txt)
                        self.tbl_positions.setItem(r, c, item)
                    else:
                        item.setText(txt)
                    item.setToolTip(txt)
                    if c == 1:
                        item.setForeground(QColor("#3bd198" if p["side"] == "LONG" else "#f06565"))
                    elif c in (7, 8):
                        item.setForeground(QColor("#3bd198" if upl >= 0 else "#f06565"))
                    elif c == 9:
                        item.setForeground(QColor(theme_text if sl_tp_parts else "#f0b44c"))
                if not same_layout or self.tbl_positions.cellWidget(r, 10) is None:
                    btn_close = QPushButton("市价平仓")
                    btn_close.setObjectName("DangerSmall")
                    btn_close.clicked.connect(
                        lambda checked=False, i=p["instId"], ps=p["posSide"], mm=p["mgnMode"]: (
                            self._close_position_clicked(i, ps, mm)
                        )
                    )
                    self.tbl_positions.setCellWidget(r, 10, self._wrap_action_btn(btn_close))
        finally:
            self.tbl_positions.setUpdatesEnabled(True)
            self.tbl_positions.updateGeometries()
        self._sync_pos_ws()

        # 2. Open Orders & Algos (skip unchanged rebuilds)
        self.tabs.setTabText(1, f"委托与止盈止损 ({len(snap.open_orders) + len(snap.algo_orders)})")
        orders_sig = tuple(
            (str(o.get("instId", "")), str(o.get("ordId", "")), str(o.get("state", "")), str(o.get("px", "")), str(o.get("sz", "")))
            for o in snap.open_orders
        )
        if orders_sig != self._orders_sig:
            self._orders_sig = orders_sig
            self.tbl_orders.setUpdatesEnabled(False)
            try:
                self.tbl_orders.setRowCount(len(snap.open_orders))
                for r, o in enumerate(snap.open_orders):
                    vals = [
                        o.get("instId", ""),
                        fmt_side(str(o.get("side", ""))),
                        fmt_ord_type(str(o.get("ordType", ""))),
                        o.get("px", "") or "市价",
                        o.get("sz", ""),
                        fmt_ord_state(str(o.get("state", ""))),
                        o.get("ordId", ""),
                    ]
                    for c, txt in enumerate(vals):
                        s_txt = str(txt)
                        it = QTableWidgetItem(s_txt)
                        it.setToolTip(s_txt)
                        self.tbl_orders.setItem(r, c, it)
                    inst_val = str(o.get("instId", ""))
                    ord_val = str(o.get("ordId", ""))
                    btn_cxl = QPushButton("撤单")
                    btn_cxl.setObjectName("DangerSmall")
                    btn_cxl.clicked.connect(lambda checked=False, i=inst_val, oid=ord_val: self._cancel_order_clicked(i, oid))
                    self.tbl_orders.setCellWidget(r, 7, self._wrap_action_btn(btn_cxl))
            finally:
                self.tbl_orders.setUpdatesEnabled(True)
                self.tbl_orders.updateGeometries()

        pos_sizing_sig = tuple((p["instId"], str(p["qty"]), str(p["avgPx"])) for p in snap.positions)
        algos_sig = (
            tuple(
                (
                    str(a.get("instId", "")),
                    str(a.get("algoId", "")),
                    str(a.get("state", "")),
                    str(a.get("slTriggerPx", "")),
                    str(a.get("tpTriggerPx", "")),
                    str(a.get("sz", "")),
                )
                for a in snap.algo_orders
            ),
            pos_sizing_sig,
        )
        if algos_sig != self._algos_sig:
            self._algos_sig = algos_sig
            self.tbl_algos.setUpdatesEnabled(False)
            try:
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
                        kind_tag = fmt_ord_type(str(a.get("ordType", "条件单")))
                    side_tag = "平空(buy) 买入" if a_side == "buy" else ("平多(sell) 卖出" if a_side == "sell" else fmt_side(a_side))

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
                        fmt_ord_state(str(a.get("state", ""))),
                        str(a.get("algoId", "")),
                    ]
                    for c, txt in enumerate(vals):
                        item = QTableWidgetItem(txt)
                        item.setToolTip(txt)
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
            finally:
                self.tbl_algos.setUpdatesEnabled(True)
                self.tbl_algos.updateGeometries()

        # 3. Scans Table
        scans = list(snap.latest_scans.values())
        adjusted_cnt = sum(1 for sc in scans if str(sc.get("adjustment", "")).startswith("🔄"))
        self.lbl_scan_summary.setText(
            f"已扫描 {len(scans)} 个币种 · 本轮自动调整策略：{adjusted_cnt} 个 · "
            f"最后更新：{snap.updated_at}（鼠标悬停单元格可查看完整内容）"
        )
        scans_sig = tuple(
            (
                str(sc.get("inst_id", "")),
                str(sc.get("regime", "")),
                str(sc.get("decision", "")),
                str(sc.get("strategy_id", "")),
                str(sc.get("adjustment", "")),
                str(sc.get("reason", "")),
                str(sc.get("ts", "")),
            )
            for sc in scans
        )
        if scans_sig != self._scans_sig:
            self._scans_sig = scans_sig
            self.tbl_scans.setUpdatesEnabled(False)
            try:
                self.tbl_scans.setRowCount(len(scans))
                for r, sc in enumerate(scans):
                    adj_text = str(sc.get("adjustment") or "手动/经典模式")
                    raw_dec = str(sc.get("decision", ""))
                    vals = [
                        sc["inst_id"],
                        fmt_regime(str(sc["regime"])),
                        fmt_side(raw_dec),
                        sc["strategy_id"],
                        adj_text,
                        sc["reason"],
                        sc["ts"],
                    ]
                    for c, txt in enumerate(vals):
                        s_txt = str(txt)
                        item = QTableWidgetItem(s_txt)
                        item.setToolTip(s_txt)
                        if c == 2 and raw_dec in {"LONG", "SHORT"}:
                            item.setForeground(QColor("#3bd198" if raw_dec == "LONG" else "#f06565"))
                        elif c == 4:
                            if s_txt.startswith("🔄"):
                                item.setForeground(QColor("#5bc0ff"))
                            elif "暂观望" in s_txt:
                                item.setForeground(QColor("#f0b44c"))
                        self.tbl_scans.setItem(r, c, item)
            finally:
                self.tbl_scans.setUpdatesEnabled(True)
        self._sync_scan_loading_ui()

        # 4. Closed History Table (with local timestamp + bilingual exit reasons + upgrade checkmarks, 11 cols)
        self._last_closed_trades = list(snap.closed_trades)
        self._render_history_table(snap.closed_trades)

    def _render_history_table(self, closed_trades: list) -> None:
        hub = EvolutionHub()
        try:
            status_map = hub.get_item_upgrade_status()
        except Exception:  # noqa: BLE001
            status_map = {"batches": {}, "okx": {}, "collected_batches": set(), "collected_okx": set()}

        status_sig = (len(status_map.get("okx", {})), len(status_map.get("collected_okx", set())))
        history_sig = (
            tuple(
                (t.id, t.opened_ms, t.closed_ms, t.exit_reason, str(t.realized_pnl), str(t.exit_price))
                for t in closed_trades
            ),
            status_sig,
        )
        if history_sig == self._history_sig:
            return
        self._history_sig = history_sig

        light = is_light_theme()
        green_c = QColor("#059669" if light else "#3bd198")
        red_c = QColor("#dc2626" if light else "#f06565")
        blue_c = QColor("#2563eb" if light else "#38bdf8")

        self.tbl_history.setUpdatesEnabled(False)
        try:
            self.tbl_history.setRowCount(len(closed_trades))
            for r, t in enumerate(closed_trades):
                open_str = fmt_trade_time(t.opened_ms, None)
                close_str = fmt_trade_time(None, t.closed_ms)
                time_disp = fmt_trade_time(t.opened_ms, t.closed_ms)
                time_tip = f"开仓时间：{open_str}\n平仓时间：{close_str}"

                base_reason = fmt_exit_reason(t.exit_reason)
                t_mode = str(getattr(t, "mode", None) or self.settings.mode)
                case_key = f"{t_mode}:closed:{t.id}"
                st_state, st_badge = hub.okx_status(case_key, status_map)
                reason_disp = f"{base_reason} · {st_badge}" if st_state in {"UPGRADED", "COLLECTED"} else base_reason

                vals = [
                    str(t.id),
                    time_disp,
                    t.inst_id,
                    fmt_side(t.side),
                    t.strategy_id,
                    str(t.qty),
                    f"{t.entry_price:.4f}",
                    f"{t.exit_price:.4f}" if t.exit_price is not None else "—",
                    reason_disp,
                    f"{t.realized_pnl:+.4f}",
                    f"{t.fee:.4f}",
                ]
                for c, txt in enumerate(vals):
                    item = QTableWidgetItem(txt)
                    item.setToolTip(time_tip if c == 1 else txt)
                    if c == 3 and t.side in {"LONG", "SHORT"}:
                        item.setForeground(green_c if t.side == "LONG" else red_c)
                    elif c == 8 and st_state in {"UPGRADED", "COLLECTED"}:
                        item.setForeground(green_c if st_state == "UPGRADED" else blue_c)
                    elif c == 9:
                        item.setForeground(green_c if t.realized_pnl >= 0 else red_c)
                    self.tbl_history.setItem(r, c, item)
        finally:
            self.tbl_history.setUpdatesEnabled(True)
