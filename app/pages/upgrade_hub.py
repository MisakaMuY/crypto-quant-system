"""策略升级数据采集中心：统一汇合四大数据源、采集/升级状态标识、收集迭代历史与工作区刷新。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.antigravity_bridge import launch_or_focus_antigravity
from app.dialogs import ask_confirm, show_notice
from app.expandable import attach_expand_button
from app.terms_cn import fmt_exit_reason, fmt_mode, fmt_regime, fmt_side, fmt_upgrade_module
from app.theme import is_light_theme
from app.ui_settings import load_ui_settings
from trader.adaptive_leverage import SMART_LEVERAGE_VERDICT_LABELS
from trader.evolution_hub import SMART_EXIT_VERDICT_LABELS, EvolutionHub
from trader.generation_manager import GenerationManager
from trader.store import TraderStore
from trader.trading_modes import get_trading_mode


def _metric_tile(title: str, initial: str) -> tuple[QWidget, QLabel]:
    box = QWidget()
    box.setObjectName("MetricBox")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(2, 0, 2, 0)
    lay.setSpacing(2)
    k = QLabel(title)
    k.setObjectName("MetricKey")
    v = QLabel(initial)
    v.setObjectName("MetricVal")
    lay.addWidget(k)
    lay.addWidget(v)
    return box, v


def _make_readonly_table(headers: list[str]) -> QTableWidget:
    tbl = QTableWidget(0, len(headers))
    tbl.setHorizontalHeaderLabels(headers)
    tbl.verticalHeader().setVisible(False)
    tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    tbl.setAlternatingRowColors(True)
    tbl.horizontalHeader().setResizeContentsPrecision(25)
    tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    tbl.horizontalHeader().setStretchLastSection(True)
    return tbl


def _muted_label(text: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("Muted")
    lbl.setWordWrap(True)
    return lbl


def _tone_hex(kind: str) -> str:
    light = is_light_theme()
    if kind == "green":
        return "#059669" if light else "#3bd198"
    if kind == "blue":
        return "#2563eb" if light else "#38bdf8"
    if kind == "red":
        return "#dc2626" if light else "#f06565"
    if kind == "amber":
        return "#b45309" if light else "#f3c168"
    return "#64748b" if light else "#8c96a6"


def _status_color(state: str) -> QColor:
    if state == "UPGRADED":
        return QColor(_tone_hex("green"))
    if state == "COLLECTED":
        return QColor(_tone_hex("blue"))
    if state == "EXPERIMENTAL":
        return QColor(_tone_hex("amber"))
    return QColor(_tone_hex("muted"))


class StrategyUpgradeHubWidget(QWidget):
    """四源合一策略升级数据采集中心，可嵌入「策略分析 / 策略研究」页面。"""

    generation_evolved = Signal(str)

    def __init__(
        self,
        *,
        hub_dir: Path | None = None,
        db_path: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._hub_dir = hub_dir
        self._db_path = db_path
        self._hub_mtime_sig: tuple[float | None, ...] = ()
        self._status_map: dict[str, Any] = {}
        self._ws_diag_cache: dict[str, Any] = {}
        self._all_diag_cache: dict[str, Any] = {}
        self._history_cache: list[dict[str, Any]] = []
        self._readiness_cache: dict[str, Any] = {}
        self._build_ui()
        self.refresh_all()

    def _hub_files_sig(self) -> tuple[float | None, ...]:
        def _mt(p: Path) -> float | None:
            try:
                return p.stat().st_mtime if p.is_file() else None
            except OSError:
                return None

        hub = EvolutionHub(self._hub_dir)
        mgr = GenerationManager()
        return (
            _mt(mgr.path),
            _mt(hub.batches_path),
            _mt(hub.okx_losses_path),
            _mt(hub.okx_trades_path),
            _mt(hub.history_path),
            _mt(hub.workspace_state_path),
        )

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        sig = self._hub_files_sig()
        if sig != self._hub_mtime_sig:
            self.refresh_all()

    # ---------- UI Construction ----------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
        root.setSpacing(10)

        desc = _muted_label(
            "策略升级数据采集中心：统一汇总【来源1 · 随机盲测回溯验证】、【来源2 · 欧易实盘/模拟盘交易记录（盈利与亏损）】、"
            "【来源3 · 智能止盈选择系统分析】以及【来源4 · 智能动态杠杆选择系统分析】，支持已收集/已升级绿蓝勾标记、一键升级与迭代历史永久归档。"
        )
        root.addWidget(desc)

        # Top KPI & Actions Bar (Row 1: 6 KPIs; Row 2: Status + Actions)
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_lay = QVBoxLayout(top_bar)
        top_lay.setContentsMargins(14, 10, 14, 10)
        top_lay.setSpacing(8)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(16)
        self.kv_gen = _metric_tile("当前量策代数", "—")
        self.kv_src1 = _metric_tile("来源1 · 回溯验证", "0 批 / 0 例")
        self.kv_src2 = _metric_tile("来源2 · 实盘/模拟盘", "0 笔")
        self.kv_src3 = _metric_tile("来源3 · 智能止盈", "—")
        self.kv_src4 = _metric_tile("来源4 · 智能动态杠杆", "—")
        self.kv_hist = _metric_tile("收集迭代历史", "0 轮")
        for box, _ in (self.kv_gen, self.kv_src1, self.kv_src2, self.kv_src3, self.kv_src4, self.kv_hist):
            kpi_row.addWidget(box)
        kpi_row.addStretch(1)
        top_lay.addLayout(kpi_row)

        act_row = QHBoxLayout()
        act_row.setSpacing(10)
        target_win = load_ui_settings().upgrade_antigravity_window
        self.lbl_upgrade_status = _muted_label(
            f"专属升级窗口：「{target_win}」· 点击右侧按钮可一键采集升级并唤起 Antigravity；点击「刷新工作区」可将已升级样本归档清空。"
        )
        act_row.addWidget(self.lbl_upgrade_status, 1)

        self.btn_refresh_workspace = QPushButton("刷新工作区")
        self.btn_refresh_workspace.setObjectName("SecondaryButton")
        self.btn_refresh_workspace.setToolTip(
            "刷新并将已升级处理的回溯批次与欧易记录从当前工作区清空，仅保留未升级的新样本；\n"
            "所有已升级样本与指标均永久累积保存在「收集迭代历史」中。"
        )
        self.btn_refresh_workspace.clicked.connect(self.refresh_and_clear_workspace)
        act_row.addWidget(self.btn_refresh_workspace)

        self.btn_one_click_upgrade = QPushButton("一键采集升级 · 启动 Antigravity")
        self.btn_one_click_upgrade.setStyleSheet(
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1d4ed8, stop:1 #7c3aed); "
            "color: #ffffff; border: 1px solid #8b5cf6; "
            "border-radius: 8px; padding: 8px 16px; font-weight: 700;"
        )
        self.btn_one_click_upgrade.setToolTip(
            "一键串联完成：\n"
            "1) 自动全量采集欧易实盘/模拟盘 + 随机盲测 + 智能止盈 + 智能动态杠杆；\n"
            "2) 立即生成本地参数升级版 Gen-(N+1) 并同步至自动交易/行为预测/单币择策/历史回测，同时归档入「收集迭代历史」；\n"
            "3) 生成最新四源诊断简报并复制升级指令，自动唤起 Antigravity 专属窗口进行代码级深度升级。"
        )
        self.btn_one_click_upgrade.clicked.connect(self.one_click_collect_evolve_and_summon)
        # Keep attribute aliases for backward compatibility
        self.btn_evolve = self.btn_one_click_upgrade
        self.btn_summon_ai = self.btn_one_click_upgrade
        act_row.addWidget(self.btn_one_click_upgrade)

        btn_dir = QPushButton("目录")
        btn_dir.setObjectName("SecondaryButton")
        btn_dir.setToolTip("打开汇合数据存储目录")
        btn_dir.clicked.connect(self._open_hub_dir)
        act_row.addWidget(btn_dir)

        btn_guide = QPushButton("说明与名词")
        btn_guide.setObjectName("SecondaryButton")
        btn_guide.setToolTip("打开设置中心「使用说明与名词解释大全」（查看迭代历史、刷新工作区、绿/蓝勾含义等详细说明）")
        btn_guide.clicked.connect(self._open_user_guide)
        act_row.addWidget(btn_guide)
        top_lay.addLayout(act_row)

        root.addWidget(top_bar)

        # Internal 6 Pure-Text Sub-Tabs (no graphic emojis in tab titles)
        self.sub_tabs = QTabWidget()

        # --- Sub-tab 1: Four-source converged summary + Strategy scoreboard ---
        w_diag = QWidget()
        ld = QVBoxLayout(w_diag)
        ld.setContentsMargins(12, 12, 12, 12)
        ld.setSpacing(10)

        self.hub_summary_box = QPlainTextEdit()
        self.hub_summary_box.setReadOnly(True)
        self.hub_summary_box.setMinimumHeight(185)
        attach_expand_button(self.hub_summary_box, title="四源汇合进化诊断总结")
        ld.addWidget(self.hub_summary_box)

        board_bar = QHBoxLayout()
        board_bar.setSpacing(10)
        board_bar.addWidget(QLabel("子策略功过榜（主力主流币优先加权 · 联合回溯与欧易实盘/模拟盘评估）"))
        self.cb_board_scope = QComboBox()
        self.cb_board_scope.addItem("当前工作区功过榜", "workspace")
        self.cb_board_scope.addItem("历史累计功过榜（全部迭代）", "cumulative")
        self.cb_board_scope.currentIndexChanged.connect(self._render_selected_strategy_board)
        board_bar.addWidget(self.cb_board_scope)
        board_bar.addStretch(1)
        self.lbl_board_info = _muted_label("")
        board_bar.addWidget(self.lbl_board_info)
        ld.addLayout(board_bar)

        self.tbl_strat_board = _make_readonly_table(
            ["策略 ID", "总样本数", "主力币样本", "欧易亏损数", "胜率", "加权均 R", "进化方向建议", "处理状态"]
        )
        attach_expand_button(self.tbl_strat_board, title="子策略功过榜", corner_inset=(12, 4))
        ld.addWidget(self.tbl_strat_board, 1)
        self.sub_tabs.addTab(w_diag, "四源汇合诊断与策略功过榜")

        # --- Sub-tab 2: Source 1 Blind Backtest Case Repository ---
        w_bt = QWidget()
        lbt = QVBoxLayout(w_bt)
        lbt.setContentsMargins(12, 12, 12, 12)
        lbt.setSpacing(8)

        bt_bar = QHBoxLayout()
        bt_bar.setSpacing(8)
        bt_bar.addWidget(_muted_label("显示范围"), 0)
        self.cb_bt_scope = QComboBox()
        self.cb_bt_scope.addItem("当前工作区（未清空）", "workspace")
        self.cb_bt_scope.addItem("全部历史回溯（含已归档）", "all")
        self.cb_bt_scope.currentIndexChanged.connect(self._on_bt_scope_changed)
        bt_bar.addWidget(self.cb_bt_scope)

        bt_bar.addWidget(_muted_label("回测批次"), 0)
        self.cb_bt_batch = QComboBox()
        self.cb_bt_batch.addItem("全部批次", "all")
        self.cb_bt_batch.currentIndexChanged.connect(self._refresh_backtest_table)
        bt_bar.addWidget(self.cb_bt_batch, 1)

        bt_bar.addWidget(_muted_label("筛选"), 0)
        self.cb_bt_filter = QComboBox()
        self.cb_bt_filter.addItem("全部案例", "all")
        self.cb_bt_filter.addItem("仅成交案例", "traded")
        self.cb_bt_filter.addItem("仅亏损与待改进案例", "issues")
        self.cb_bt_filter.addItem("仅主力核心币 (Tier-1)", "mainstream")
        self.cb_bt_filter.currentIndexChanged.connect(self._refresh_backtest_table)
        bt_bar.addWidget(self.cb_bt_filter)

        self.lbl_bt_count = _muted_label("0 条样本")
        bt_bar.addWidget(self.lbl_bt_count)
        lbt.addLayout(bt_bar)

        self.tbl_backtest_cases = _make_readonly_table(
            [
                "升级状态",
                "批次 / 代数",
                "币种 (分级)",
                "切点 T (UTC)",
                "T 预测方向",
                "主策略 (切次)",
                "模拟操作",
                "止盈模式与评价",
                "杠杆模式与评价",
                "T 后真实走势",
                "峰值 MFE",
                "净 R",
                "归因与诊断",
            ]
        )
        attach_expand_button(self.tbl_backtest_cases, title="回溯验证案例库", corner_inset=(12, 4))
        lbt.addWidget(self.tbl_backtest_cases, 1)
        self.sub_tabs.addTab(w_bt, "回溯验证案例库")

        # --- Sub-tab 3: Source 2 OKX Trade & Loss Repository ---
        w_okx = QWidget()
        lo = QVBoxLayout(w_okx)
        lo.setContentsMargins(12, 12, 12, 12)
        lo.setSpacing(8)

        okx_bar = QHBoxLayout()
        okx_bar.setSpacing(8)
        okx_bar.addWidget(_muted_label("显示范围"), 0)
        self.cb_okx_view_scope = QComboBox()
        self.cb_okx_view_scope.addItem("当前工作区（未清空）", "workspace")
        self.cb_okx_view_scope.addItem("全部历史记录（含已归档）", "all")
        self.cb_okx_view_scope.currentIndexChanged.connect(self._refresh_okx_table)
        okx_bar.addWidget(self.cb_okx_view_scope)

        okx_bar.addWidget(_muted_label("交易模式"), 0)
        self.cb_okx_mode = QComboBox()
        self.cb_okx_mode.addItem("全部模式", "all")
        self.cb_okx_mode.addItem("欧易模拟盘 (demo)", "demo")
        self.cb_okx_mode.addItem("欧易实盘 (live)", "live")
        self.cb_okx_mode.currentIndexChanged.connect(self._refresh_okx_table)
        okx_bar.addWidget(self.cb_okx_mode)

        okx_bar.addWidget(_muted_label("筛选"), 0)
        self.cb_okx_scope = QComboBox()
        self.cb_okx_scope.addItem("全部已平仓记录（盈+亏）", "all")
        self.cb_okx_scope.addItem("仅亏损与回吐案例", "loss")
        self.cb_okx_scope.currentIndexChanged.connect(self._refresh_okx_table)
        okx_bar.addWidget(self.cb_okx_scope)

        btn_scan_okx = QPushButton("立即扫描数据库采集")
        btn_scan_okx.setObjectName("PrimaryButton")
        btn_scan_okx.clicked.connect(self.collect_okx_records)
        okx_bar.addWidget(btn_scan_okx)
        okx_bar.addStretch(1)
        self.lbl_okx_count = _muted_label("0 笔记录")
        okx_bar.addWidget(self.lbl_okx_count)
        lo.addLayout(okx_bar)

        self.tbl_okx_records = _make_readonly_table(
            ["升级状态", "模式", "ID", "合约", "分级", "方向", "策略", "止盈模式", "入场→平仓价", "峰值浮盈", "已实现盈亏", "归因/评价", "原因诊断"]
        )
        # Keep alias for callers referencing tbl_okx_losses
        self.tbl_okx_losses = self.tbl_okx_records
        attach_expand_button(self.tbl_okx_records, title="实盘/模拟盘交易与亏损案例库", corner_inset=(12, 4))
        lo.addWidget(self.tbl_okx_records, 1)
        self.sub_tabs.addTab(w_okx, "实盘/模拟盘交易与亏损案例库")

        # --- Sub-tab 4: Source 3 Smart Exit System Analysis ---
        w_se = QWidget()
        lse = QVBoxLayout(w_se)
        lse.setContentsMargins(12, 12, 12, 12)
        lse.setSpacing(10)

        self.smart_exit_summary = QPlainTextEdit()
        self.smart_exit_summary.setReadOnly(True)
        self.smart_exit_summary.setMinimumHeight(155)
        attach_expand_button(self.smart_exit_summary, title="智能止盈选择系统分析报告")
        lse.addWidget(self.smart_exit_summary)

        se_bar = QHBoxLayout()
        se_bar.addWidget(QLabel("智能止盈选择系统 · 回溯与实盘/模拟盘逐笔样本评估"))
        se_bar.addStretch(1)
        self.lbl_se_count = _muted_label("0 条样本")
        se_bar.addWidget(self.lbl_se_count)
        lse.addLayout(se_bar)

        self.tbl_smart_exit = _make_readonly_table(
            ["来源", "币种/合约", "止盈模式", "离场方式", "智能止盈评价", "峰值 MFE", "已实现 R", "MFE 捕获率", "净盈亏(U)", "时间"]
        )
        attach_expand_button(self.tbl_smart_exit, title="智能止盈逐笔评估样本", corner_inset=(12, 4))
        lse.addWidget(self.tbl_smart_exit, 1)
        self.sub_tabs.addTab(w_se, "智能止盈选择系统专项分析")

        # --- Sub-tab 5: Source 4 Smart Dynamic Leverage System Analysis ---
        w_slev = QWidget()
        lsl = QVBoxLayout(w_slev)
        lsl.setContentsMargins(12, 12, 12, 12)
        lsl.setSpacing(10)

        self.smart_lev_summary = QPlainTextEdit()
        self.smart_lev_summary.setReadOnly(True)
        self.smart_lev_summary.setMinimumHeight(150)
        attach_expand_button(self.smart_lev_summary, title="智能动态杠杆系统分析报告")
        lsl.addWidget(self.smart_lev_summary)

        slev_bar = QHBoxLayout()
        slev_bar.addWidget(QLabel("智能动态杠杆 vs 固定杠杆 · 回溯与实盘/模拟盘逐笔样本评估"))
        slev_bar.addStretch(1)
        self.lbl_slev_count = _muted_label("0 条样本")
        slev_bar.addWidget(self.lbl_slev_count)
        lsl.addLayout(slev_bar)

        self.tbl_smart_lev = _make_readonly_table(
            ["来源", "币种/合约", "杠杆模式", "上限→实际杠杆", "杠杆评价", "最大逆向 MAE", "已实现 R", "净盈亏(U)", "说明/时间"]
        )
        attach_expand_button(self.tbl_smart_lev, title="智能动态杠杆逐笔评估样本", corner_inset=(12, 4))
        lsl.addWidget(self.tbl_smart_lev, 1)
        self.sub_tabs.addTab(w_slev, "智能动态杠杆专项分析")

        # --- Sub-tab 6: Iteration Upgrade & Collection History ---
        w_hist = QWidget()
        lh = QVBoxLayout(w_hist)
        lh.setContentsMargins(12, 12, 12, 12)
        lh.setSpacing(8)

        hist_bar = QHBoxLayout()
        hist_bar.setSpacing(10)
        self.lbl_iter_totals = QLabel("尚无已归档迭代记录，点击右上角「一键采集升级」后自动沉淀至此。")
        self.lbl_iter_totals.setWordWrap(True)
        hist_bar.addWidget(self.lbl_iter_totals, 1)
        self.btn_jump_hist_board = QPushButton("在功过榜查看选中轮次快照")
        self.btn_jump_hist_board.setObjectName("SecondaryButton")
        self.btn_jump_hist_board.clicked.connect(self._jump_to_selected_history_board)
        hist_bar.addWidget(self.btn_jump_hist_board)
        lh.addLayout(hist_bar)

        self.tbl_iter_history = _make_readonly_table(
            [
                "迭代代数",
                "归档时间",
                "本轮新增回溯",
                "本轮新增欧易",
                "累计总样本",
                "回溯胜率 / 均R",
                "欧易胜率 / 盈亏",
                "智能止盈统计",
                "智能杠杆统计",
                "核心调整摘要",
            ]
        )
        self.tbl_iter_history.currentCellChanged.connect(self._on_iter_history_selected)
        attach_expand_button(self.tbl_iter_history, title="收集迭代历史", corner_inset=(12, 4))
        lh.addWidget(self.tbl_iter_history, 1)

        self.iter_history_detail = QPlainTextEdit()
        self.iter_history_detail.setReadOnly(True)
        self.iter_history_detail.setMaximumHeight(130)
        self.iter_history_detail.setPlaceholderText("点击上方任意一轮升级归档记录，可查看完整时间、新增与累计样本统计、策略调权名单及参数变更详情。")
        attach_expand_button(self.iter_history_detail, title="迭代历史详情")
        lh.addWidget(self.iter_history_detail)
        self.sub_tabs.addTab(w_hist, "收集迭代历史")

        root.addWidget(self.sub_tabs, 1)

    # ---------- Refresh & Render ----------

    def refresh_all(self) -> None:
        mgr = GenerationManager()
        active_gen = mgr.get_generation()
        self.kv_gen[1].setText(f"Gen-{active_gen.number}")

        hub = EvolutionHub(self._hub_dir)
        history = hub.ensure_history_backfilled(mgr)
        status_map = hub.get_item_upgrade_status(mgr)
        ws_state = hub.load_workspace_state()
        ws_diag = hub.get_converged_diagnosis(workspace_only=True, eligible_only=True)
        all_diag = hub.get_converged_diagnosis(workspace_only=False, eligible_only=True)
        readiness = hub.check_upgrade_readiness(manager=mgr)

        self._history_cache = history
        self._status_map = status_map
        self._ws_diag_cache = ws_diag
        self._all_diag_cache = all_diag
        self._readiness_cache = readiness

        has_cleared = bool(ws_state["cleared_batch_ids"] or ws_state["cleared_okx_keys"])
        se = ws_diag["smart_exit_analysis"]
        sl = ws_diag.get("smart_leverage_analysis", {})
        bt_s = se["backtest_smart"]
        okx_s = se["okx_smart"]
        bt_ld = sl.get("backtest_dynamic", {"trades": 0, "avg_used_leverage": 0.0, "liq_count": 0})
        bt_lf = sl.get("backtest_fixed", {"trades": 0, "avg_used_leverage": 0.0, "liq_count": 0})
        okx_ld = sl.get("okx_dynamic", {"trades": 0, "avg_used_leverage": 0.0, "total_pnl_usdt": 0.0})
        verdicts = se.get("verdict_counts", {})
        saved_n = int(verdicts.get("SMART_SAVED_PROFIT", 0) or 0) + int(verdicts.get("SMART_TP_HIT", 0) or 0)

        all_verdicts = all_diag["smart_exit_analysis"].get("verdict_counts", {})
        all_saved_n = int(all_verdicts.get("SMART_SAVED_PROFIT", 0) or 0) + int(all_verdicts.get("SMART_TP_HIT", 0) or 0)
        all_sl = all_diag.get("smart_leverage_analysis", {})
        all_dyn_n = int(all_sl.get("backtest_dynamic", {}).get("trades", 0) or 0) + int(
            all_sl.get("okx_dynamic", {}).get("trades", 0) or 0
        )

        # Top KPI Tiles (4 sources + History)
        if has_cleared:
            self.kv_src1[1].setText(
                f"待升 {ws_diag['total_batches']}批/{ws_diag['total_backtest_cases']}例 · 累{all_diag['total_backtest_cases']}例"
            )
            self.kv_src2[1].setText(
                f"待升 {ws_diag['total_okx_trades']} 笔 · 累{all_diag['total_okx_trades']}笔(亏{all_diag['total_okx_losses']})"
            )
        else:
            self.kv_src1[1].setText(f"{ws_diag['total_batches']} 批 / {ws_diag['total_backtest_cases']} 例")
            self.kv_src2[1].setText(f"{ws_diag['total_okx_trades']} 笔 (亏 {ws_diag['total_okx_losses']})")

        se_avg = f"{bt_s['avg_r']:+.2f}R" if bt_s["trades"] > 0 else "—"
        if has_cleared and bt_s["trades"] == 0 and okx_s["trades"] == 0:
            self.kv_src3[1].setText(f"待新样本 · 累锁盈 {all_saved_n} 笔")
        else:
            self.kv_src3[1].setText(f"回溯 {se_avg} | 锁盈 {saved_n} 笔")

        ws_dyn_n = int(bt_ld.get("trades", 0) or 0) + int(okx_ld.get("trades", 0) or 0)
        if ws_dyn_n > 0:
            avg_l = (
                float(bt_ld.get("avg_used_leverage", 0.0) or 0.0)
                if int(bt_ld.get("trades", 0) or 0) > 0
                else float(okx_ld.get("avg_used_leverage", 0.0) or 0.0)
            )
            self.kv_src4[1].setText(f"动态 {ws_dyn_n} 笔 (均{avg_l:.1f}x / 强平{int(bt_ld.get('liq_count', 0) or 0)})")
        elif has_cleared:
            self.kv_src4[1].setText(f"待新样本 · 累动态 {all_dyn_n} 笔")
        else:
            self.kv_src4[1].setText("0 笔 (待采样)")

        if history:
            latest_h = history[0]
            self.kv_hist[1].setText(
                f"已归档 {len(history)} 轮 ({latest_h.get('total_backtest_cases', 0)}例/{latest_h.get('total_okx_trades', 0)}笔)"
            )
        else:
            self.kv_hist[1].setText("0 轮")

        # Main converged summary box (workspace view + archive note)
        mods = ws_diag["module_breakdown"]
        fc = ws_diag.get("forecast_analysis", {})
        lines = [
            f"当前激活量策：{active_gen.display_title()} | 准入≥{active_gen.quality_floor:.0f}分 · 费率≥{active_gen.min_fee_multiple:.1f}x · 保本+{active_gen.breakeven_trigger_r:.2f}R · 追踪+{active_gen.trailing_trigger_r:.2f}R · 动态杠杆系数 {getattr(active_gen, 'dynamic_lev_scale', 1.0):.2f}x · 行为预测(共识权{active_gen.forecast_signal_weight:.2f}/幅度{active_gen.forecast_drift_scale:.2f}x/云带{active_gen.forecast_band_scale:.2f}x)",
        ]
        if ws_diag["total_backtest_cases"] == 0 and ws_diag["total_okx_trades"] == 0 and history:
            lines.extend(
                [
                    f"【当前工作区已刷新清空】所有已升级样本均已永久沉淀至「收集迭代历史」（累计归档 {len(history)} 轮 · 最新 {history[0].get('new_gen_label')} @ {history[0].get('archived_at_local')}）。",
                    f"【历史累计总览】累计盲测 {all_diag['total_batches']} 批 / {all_diag['total_backtest_cases']} 例 | 累计欧易 {all_diag['total_okx_trades']} 笔（亏损 {all_diag['total_okx_losses']} 笔）| 累计智能锁盈 {all_saved_n} 笔 | 累计动态杠杆 {all_dyn_n} 笔。",
                    "运行新一轮「历史回测 → 随机抽样盲测」或产生新的「欧易模拟/实盘平仓」后，新增样本会自动显示在当前工作区等待下一轮升级。",
                ]
            )
        else:
            exp_n = int(ws_diag.get("excluded_experimental_batches", 0) or 0)
            exp_tag = f"（已自动隔离 {exp_n} 批仅实验对照）" if exp_n > 0 else ""
            lines.extend(
                [
                    f"【来源1 · 随机盲测】{ws_diag['total_batches']} 批（{ws_diag['total_backtest_cases']} 切点 / 成交 {ws_diag['traded_backtest_cases']} 笔）| 胜率 {ws_diag['backtest_win_rate']:.1%} | 均R {ws_diag['backtest_avg_r']:+.3f}R | 主力均R {ws_diag['mainstream_avg_r']:+.3f}R | 行为预测方向准确度 {fc.get('direction_accuracy', 0.0):.1%}{exp_tag}",
                    *(
                        [
                            "  ↳ 盲测模式覆盖："
                            + " | ".join(
                                f"{m['label']} {m['batches']}批/{m['traded']}笔({m['avg_r']:+.2f}R)"
                                for m in (ws_diag.get("mode_breakdown") or {}).values()
                            )
                        ]
                        if (ws_diag.get("mode_breakdown") or {})
                        else []
                    ),
                    f"【来源2 · 实盘/模拟盘】已平仓 {ws_diag['total_okx_trades']} 笔 | 胜率 {ws_diag['okx_win_rate']:.1%} | 净盈亏 {ws_diag['okx_total_pnl_usdt']:+.2f} USDT | 亏损/回吐样本 {ws_diag['total_okx_losses']} 笔",
                    f"【来源3 · 智能止盈系统】回溯智能 {bt_s['trades']} 笔({bt_s['avg_r']:+.3f}R, MFE捕获{bt_s['avg_mfe_capture']:.0%}) vs 手动 {se['backtest_manual']['trades']} 笔({se['backtest_manual']['avg_r']:+.3f}R) | 欧易智能 {okx_s['trades']} 笔({okx_s['total_pnl_usdt']:+.2f}U)",
                    f"【来源4 · 智能动态杠杆】回溯动态 {bt_ld['trades']} 笔(均{bt_ld['avg_used_leverage']:.1f}x/强平{bt_ld['liq_count']}) vs 固定 {bt_lf['trades']} 笔(均{bt_lf['avg_used_leverage']:.1f}x/强平{bt_lf['liq_count']}) | 欧易动态 {okx_ld['trades']} 笔(均{okx_ld['avg_used_leverage']:.1f}x, {okx_ld['total_pnl_usdt']:+.2f}U)",
                    "",
                    "【四大模块待改进优先级分布（主力币优先加权）】",
                ]
            )
            for k in ("DYNAMIC_SELECTOR", "STRATEGY_LOGIC", "EXIT_AND_TRAIL", "SELECTOR_THRESHOLD", "MATCHED"):
                m = mods[k]
                lines.append(f"  · {m['label']}：{m['count']} 例（问题占比 {m['issue_share_pct']:.1f}%）")
            lines.append("")
            lines.append("【系统进化诊断建议】")
            for tip in ws_diag["suggestions"]:
                lines.append(f"  • {tip}")
            if history:
                lines.append("")
                lines.append(
                    f"【迭代归档进度】历史共归档 {len(history)} 轮 | "
                    + (
                        "本工作区样本均已按当前最新代数处理，可点击「刷新工作区」清空已升级视图。"
                        if readiness.get("reason_code") == "NO_NEW_DATA"
                        else f"检测到新样本待升级，建议点击右上角升级至 Gen-{readiness.get('next_gen_number', active_gen.number + 1)}。"
                    )
                )
        self.hub_summary_box.setPlainText("\n".join(lines))

        self._rebuild_board_scope_combo()
        self._render_selected_strategy_board()
        self._rebuild_bt_batch_combo()
        self._refresh_backtest_table()
        self._refresh_okx_table()
        self._fill_smart_exit_tab(se, has_cleared=has_cleared, all_saved_n=all_saved_n)
        self._fill_smart_leverage_tab(sl, has_cleared=has_cleared, all_dyn_n=all_dyn_n)
        self._refresh_iter_history_tab()
        self._sync_upgrade_readiness_ui(hub, readiness=readiness)
        self._hub_mtime_sig = self._hub_files_sig()

    def _sync_upgrade_readiness_ui(
        self,
        hub: EvolutionHub | None = None,
        *,
        readiness: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        h = hub or EvolutionHub(self._hub_dir)
        rd = readiness or h.check_upgrade_readiness()
        target_win = load_ui_settings().upgrade_antigravity_window
        if rd["can_evolve"]:
            nxt = rd["next_gen_number"]
            self.btn_one_click_upgrade.setText(f"采集并升级至 Gen-{nxt} · 启动 Antigravity")
            self.lbl_upgrade_status.setStyleSheet(f"color: {_tone_hex('blue')}; font-weight: 600;")
            self.lbl_upgrade_status.setText(
                f"{rd['message_cn']} | 专属窗口：「{target_win}」（升级后将自动归档入「收集迭代历史」）"
            )
        elif rd["reason_code"] == "NO_NEW_DATA":
            cur_num = rd["active_gen_number"]
            self.btn_one_click_upgrade.setText("采集最新数据 · 唤起 Antigravity（当前已最新）")
            self.lbl_upgrade_status.setStyleSheet(f"color: {_tone_hex('amber')};")
            self.lbl_upgrade_status.setText(
                f"防重复升级已启用：当前样本已处理并归档为 Gen-{cur_num}；点击「刷新工作区」可清空已升级视图，后续运行新盲测/成交后再升 Gen-{rd['next_gen_number']}。"
            )
        else:
            self.btn_one_click_upgrade.setText("一键采集升级 · 启动 Antigravity")
            self.lbl_upgrade_status.setStyleSheet("")
            self.lbl_upgrade_status.setText(f"专属升级窗口：「{target_win}」· {rd['message_cn']}")
        return rd

    # ---------- Strategy Scoreboard + Snapshot History Switcher ----------

    def _rebuild_board_scope_combo(self) -> None:
        if not hasattr(self, "cb_board_scope"):
            return
        prev_data = self.cb_board_scope.currentData()
        self.cb_board_scope.blockSignals(True)
        try:
            self.cb_board_scope.clear()
            self.cb_board_scope.addItem("当前工作区功过榜", "workspace")
            self.cb_board_scope.addItem("历史累计功过榜（全部迭代）", "cumulative")
            for h in self._history_cache:
                hid = str(h.get("history_id") or "")
                ts_short = str(h.get("archived_at_local") or "")[:16]
                lbl = (
                    f"历史快照 · Gen-{h.get('new_gen_number')} ({ts_short}) · "
                    f"{h.get('total_backtest_cases', 0)}盲测/{h.get('total_okx_trades', 0)}欧易"
                )
                self.cb_board_scope.addItem(lbl, f"hist:{hid}")
            if prev_data:
                idx = self.cb_board_scope.findData(prev_data)
                if idx >= 0:
                    self.cb_board_scope.setCurrentIndex(idx)
        finally:
            self.cb_board_scope.blockSignals(False)

    def _render_selected_strategy_board(self) -> None:
        scope = str(self.cb_board_scope.currentData() or "workspace") if hasattr(self, "cb_board_scope") else "workspace"
        mgr = GenerationManager()
        active_gen = mgr.get_generation()
        rd = self._readiness_cache or {}
        is_synced_to_active = rd.get("reason_code") == "NO_NEW_DATA" and active_gen.number >= 3

        if scope == "cumulative":
            strats = list(self._all_diag_cache.get("sorted_strategies") or [])
            if is_synced_to_active:
                status_mode = f"gen:{active_gen.number}"
                gen_ref = active_gen
            else:
                status_mode = "mixed"
                gen_ref = active_gen
            info_txt = f"累计共 {len(strats)} 条策略统计"
        elif scope.startswith("hist:"):
            hid = scope[5:]
            entry = next((h for h in self._history_cache if str(h.get("history_id")) == hid), None)
            if entry is not None:
                strats = list(entry.get("strategy_board_snapshot") or [])
                g_num = int(entry.get("new_gen_number", active_gen.number) or active_gen.number)
                gen_ref = mgr.get_generation(str(entry.get("new_gen_id") or ""))
                status_mode = f"gen:{g_num}"
                info_txt = f"快照时间：{entry.get('archived_at_local', '')} · 共 {len(strats)} 策"
            else:
                strats = []
                gen_ref = active_gen
                status_mode = "gen:0"
                info_txt = "快照不存在"
        else:
            strats = list(self._ws_diag_cache.get("sorted_strategies") or [])
            if is_synced_to_active:
                status_mode = f"gen:{active_gen.number}"
                gen_ref = active_gen
            else:
                status_mode = "pending"
                gen_ref = active_gen
            info_txt = f"当前工作区 {len(strats)} 策" + ("（已清空，可切上方历史查看）" if not strats and self._history_cache else "")

        if hasattr(self, "lbl_board_info"):
            self.lbl_board_info.setText(info_txt)
        self._fill_strategy_board(strats, status_mode=status_mode, gen_ref=gen_ref)

    def _fill_strategy_board(
        self,
        strats: list[dict[str, Any]],
        *,
        status_mode: str = "pending",
        gen_ref: Any | None = None,
    ) -> None:
        green_c = QColor(_tone_hex("green"))
        red_c = QColor(_tone_hex("red"))
        amber_c = QColor(_tone_hex("amber"))
        blue_c = QColor(_tone_hex("blue"))

        self.tbl_strat_board.setUpdatesEnabled(False)
        try:
            self.tbl_strat_board.setRowCount(len(strats))
            for r, st in enumerate(strats):
                sid = str(st["strategy_id"])
                wr_avg = float(st["weighted_avg_r"])
                wr = float(st.get("win_rate", 0.5) or 0.0)
                eff_n = float(st.get("weighted_trades", st.get("trades", 0)) or 0.0)
                if eff_n >= 4.5 and wr_avg <= -0.45 and wr < 0.28:
                    adv = "建议本代暂停 (待AI重构)"
                    adv_tip = (
                        "【绝不删除策略源码】因加权样本≥4.5、胜率<28%且加权均R≤-0.45R，\n"
                        "一键升级时会在新代数中暂时屏蔽该策略止血；\n"
                        "可唤起 Antigravity 重构该策略的入场/止损代码后恢复启用。"
                    )
                elif st["trades"] >= 4 and wr_avg < -0.35:
                    adv = "建议大幅降权 (-28%)"
                    adv_tip = (
                        "【保留策略继续使用】不暂停该策略，升级新一代时将其择策权重乘以 0.72（下调28%），\n"
                        "平时减少出场，仅在某币种当前行情与它极度契合时才入选。"
                    )
                elif st["trades"] >= 2 and (wr_avg < -0.15 or wr < 0.34):
                    adv = "建议降权 (-28%)"
                    adv_tip = "【保留策略继续使用】升级新一代时将其择策评分权重下调 28%（乘以 0.72）。"
                elif st["trades"] >= 2 and wr_avg > 0.14 and wr >= 0.45:
                    adv = "建议提权优先 (+18%)"
                    adv_tip = "高贡献策略：升级新一代时将其择策评分权重上调 18%（乘以 1.18），优先采用。"
                else:
                    adv = "保持观察"
                    adv_tip = "样本尚少或表现平稳，升级新一代时保持当前权重不变。"

                if status_mode.startswith("gen:"):
                    gnum = status_mode.split(":", 1)[1]
                    if gen_ref is not None and sid in getattr(gen_ref, "disabled_strategies", []):
                        proc_txt = f"✓ 已按Gen-{gnum}暂停"
                    elif gen_ref is not None and float(getattr(gen_ref, "strategy_weights", {}).get(sid, 1.0)) > 1.01:
                        proc_txt = f"✓ 已按Gen-{gnum}提权"
                    elif gen_ref is not None and float(getattr(gen_ref, "strategy_weights", {}).get(sid, 1.0)) < 0.99:
                        proc_txt = f"✓ 已按Gen-{gnum}降权"
                    else:
                        proc_txt = f"✓ 已按Gen-{gnum}评估"
                    proc_color = green_c
                elif status_mode == "mixed":
                    proc_txt = "✓ 含待升级新样本"
                    proc_color = blue_c
                else:
                    proc_txt = "✓ 已收集(待升级)"
                    proc_color = blue_c

                vals = [
                    sid,
                    str(st["trades"]),
                    str(st["mainstream_trades"]),
                    str(st["okx_loss_count"]),
                    f"{st['win_rate']:.0%}",
                    f"{wr_avg:+.3f}R",
                    adv,
                    proc_txt,
                ]
                for col, txt in enumerate(vals):
                    it = QTableWidgetItem(txt)
                    it.setToolTip(adv_tip if col == 6 else txt)
                    if col == 5:
                        it.setForeground(green_c if wr_avg >= 0 else red_c)
                    elif col == 6 and "提权" in adv:
                        it.setForeground(green_c)
                    elif col == 6 and "暂停" in adv:
                        it.setForeground(red_c)
                    elif col == 6 and "降权" in adv:
                        it.setForeground(amber_c)
                    elif col == 7:
                        it.setForeground(proc_color)
                    self.tbl_strat_board.setItem(r, col, it)
        finally:
            self.tbl_strat_board.setUpdatesEnabled(True)

    # ---------- Backtest Cases Repository Tab ----------

    def _on_bt_scope_changed(self) -> None:
        self._rebuild_bt_batch_combo()
        self._refresh_backtest_table()

    def _rebuild_bt_batch_combo(self) -> None:
        if not hasattr(self, "cb_bt_batch"):
            return
        hub = EvolutionHub(self._hub_dir)
        scope = str(self.cb_bt_scope.currentData() or "workspace")
        cleared_b = set(self._status_map.get("cleared_batches", set()))
        batches = hub.load_batches()
        if scope == "workspace":
            batches = [b for b in batches if str(b.get("batch_id") or "") not in cleared_b]

        prev_bid = self.cb_bt_batch.currentData()
        self.cb_bt_batch.blockSignals(True)
        try:
            self.cb_bt_batch.clear()
            self.cb_bt_batch.addItem(f"全部批次 ({len(batches)} 批)", "all")
            for idx_b, b in enumerate(batches, 1):
                bid = str(b.get("batch_id") or "")
                _, badge = hub.batch_status(bid, self._status_map)
                s = b.get("summary", {})
                ps = b.get("params_snapshot") or {}
                auto_tag = "自动" if (b.get("auto_randomized") or ps.get("auto_randomized")) else "手动"
                mode_tag = str(
                    b.get("trading_mode_label")
                    or ps.get("trading_mode_label")
                    or get_trading_mode(b.get("trading_mode") or ps.get("trading_mode")).short_label
                )
                fwd_h = b.get("forward_hours") or ps.get("forward_hours")
                risk_p = b.get("risk_pct") or ps.get("risk_pct")
                end_eq = s.get("end_equity_usdt")
                meta_parts = [f"[{auto_tag}·{mode_tag}]"]
                if fwd_h:
                    meta_parts.append(f"T后{fwd_h:g}h")
                if risk_p:
                    meta_parts.append(f"风险{risk_p:g}%")
                if isinstance(end_eq, (int, float)):
                    meta_parts.append(f"100U→{end_eq:.1f}U")
                lbl = (
                    f"[{badge}] {' '.join(meta_parts)} {bid} · {b.get('generation_id')} · "
                    f"{s.get('total_cases', len(b.get('cases', [])))}例"
                )
                self.cb_bt_batch.addItem(lbl, bid)
                tip = (
                    f"批次 {bid} | 状态：{badge}\n"
                    f"参数：{' '.join(meta_parts)} | 区间 {ps.get('first_month', '—')}~{ps.get('last_month', '—')} | "
                    f"1U均变 {s.get('unit_1u_per_trade_avg', '—')} | 质量说明：{b.get('quality_reason_cn', '标准有效样本')}"
                )
                self.cb_bt_batch.setItemData(idx_b, tip, Qt.ItemDataRole.ToolTipRole)
            if prev_bid:
                idx = self.cb_bt_batch.findData(prev_bid)
                if idx >= 0:
                    self.cb_bt_batch.setCurrentIndex(idx)
        finally:
            self.cb_bt_batch.blockSignals(False)

    def _refresh_backtest_table(self) -> None:
        if not hasattr(self, "tbl_backtest_cases"):
            return
        hub = EvolutionHub(self._hub_dir)
        sm = self._status_map or hub.get_item_upgrade_status()
        cleared_b = set(sm.get("cleared_batches", set()))
        scope = str(self.cb_bt_scope.currentData() or "workspace")
        batch_f = str(self.cb_bt_batch.currentData() or "all")
        filt = str(self.cb_bt_filter.currentData() or "all")

        batches = hub.load_batches()
        if scope == "workspace":
            batches = [b for b in batches if str(b.get("batch_id") or "") not in cleared_b]
        if batch_f != "all":
            batches = [b for b in batches if str(b.get("batch_id") or "") == batch_f]

        rows: list[tuple[str, str, str, str, dict[str, Any]]] = []
        up_batch_n = 0
        pend_batch_n = 0
        for b in batches:
            bid = str(b.get("batch_id") or "")
            gid = str(b.get("generation_id") or "")
            state, badge = hub.batch_status(bid, sm)
            if state == "UPGRADED":
                up_batch_n += 1
            else:
                pend_batch_n += 1
            for c in b.get("cases", []):
                dec = str(c.get("final_decision") or "NO_TRADE")
                if filt == "traded" and dec not in {"LONG", "SHORT"}:
                    continue
                if filt == "issues" and str(c.get("upgrade_module") or "MATCHED") == "MATCHED":
                    continue
                if filt == "mainstream" and c.get("tier") != "TIER1_MAINSTREAM":
                    continue
                rows.append((state, badge, bid, gid, c))

        total_rows = len(rows)
        display_rows = rows[:600]
        self.lbl_bt_count.setText(
            f"显示 {len(display_rows)}"
            + (f" / {total_rows}" if total_rows > len(display_rows) else "")
            + f" 例（已升级 {up_batch_n} 批 / 待升级 {pend_batch_n} 批）"
        )

        green_c = QColor(_tone_hex("green"))
        red_c = QColor(_tone_hex("red"))
        amber_c = QColor(_tone_hex("amber"))

        self.tbl_backtest_cases.setUpdatesEnabled(False)
        try:
            self.tbl_backtest_cases.setRowCount(len(display_rows))
            for r, (state, badge, bid, gid, c) in enumerate(display_rows):
                dec = str(c.get("final_decision") or "NO_TRADE")
                net_r = float(c.get("net_r", 0.0) or 0.0)
                mfe_r = float(c.get("trade_mfe_r", 0.0) or 0.0)
                act_chg = float(c.get("actual_change_pct", 0.0) or 0.0)
                mod = str(c.get("upgrade_module") or "MATCHED")
                se_v = str(c.get("smart_exit_verdict") or "NO_TRADE")
                se_lbl = SMART_EXIT_VERDICT_LABELS.get(se_v, se_v)
                se_txt = f"{c.get('exit_mode', 'SMART_ADAPTIVE')} · {se_lbl}" if dec in {"LONG", "SHORT"} else "—"
                lv = str(c.get("leverage_verdict") or "NO_TRADE")
                lv_lbl = SMART_LEVERAGE_VERDICT_LABELS.get(lv, lv)
                lmode = "动态" if str(c.get("leverage_mode") or "dynamic") == "dynamic" else "固定"
                lv_txt = (
                    f"{lmode} {c.get('used_leverage', 3)}/{c.get('max_leverage', 3)}x · {lv_lbl}"
                    if dec in {"LONG", "SHORT"}
                    else "—"
                )
                tier_cn = "主力主流" if c.get("tier") == "TIER1_MAINSTREAM" else ("活跃永续" if c.get("tier") == "TIER2_ACTIVE_PERP" else "扩展")
                pred_txt = f"{fmt_regime(str(c.get('regime_at_t', '')))} · {fmt_side(str(c.get('predicted_direction', '')))} ({float(c.get('predicted_change_pct', 0.0) or 0.0):+.1f}%)"
                strat_txt = f"{c.get('lead_strategy_id') or '-'} (切{c.get('dynamic_switches', 0)}次)"
                dec_txt = f"{fmt_side(dec)} ({fmt_exit_reason(str(c.get('exit_reason', '')))})" if dec in {"LONG", "SHORT"} else "观望"

                vals = [
                    badge,
                    f"{bid[-12:]} ({gid})",
                    f"{c.get('symbol')} ({tier_cn})",
                    str(c.get("cut_time_utc") or ""),
                    pred_txt,
                    strat_txt,
                    dec_txt,
                    se_txt,
                    lv_txt,
                    f"{act_chg:+.2f}%",
                    f"+{mfe_r:.2f}R" if dec in {"LONG", "SHORT"} else "—",
                    f"{net_r:+.2f}R" if dec in {"LONG", "SHORT"} else "—",
                    f"{fmt_upgrade_module(mod)} · {c.get('diagnosis_cn', '')}",
                ]
                for col, txt in enumerate(vals):
                    it = QTableWidgetItem(txt)
                    it.setToolTip(f"批次：{bid} | 代数：{gid} | 状态：{badge}\n{txt}" if col in (0, 1, 12) else txt)
                    if col == 0:
                        it.setForeground(_status_color(state))
                    elif col == 7 and se_v in {"SMART_SAVED_PROFIT", "SMART_TP_HIT"}:
                        it.setForeground(green_c)
                    elif col == 7 and se_v in {"SMART_TOO_TIGHT", "SMART_GIVEBACK_LATE"}:
                        it.setForeground(amber_c)
                    elif col == 9:
                        it.setForeground(green_c if act_chg >= 0 else red_c)
                    elif col == 11 and dec in {"LONG", "SHORT"}:
                        it.setForeground(green_c if net_r >= 0 else red_c)
                    elif col == 12:
                        it.setForeground(green_c if mod == "MATCHED" else amber_c)
                    self.tbl_backtest_cases.setItem(r, col, it)
        finally:
            self.tbl_backtest_cases.setUpdatesEnabled(True)

    # ---------- Source 3 & Source 4 Tabs ----------

    def _fill_smart_exit_tab(self, se: dict[str, Any], *, has_cleared: bool = False, all_saved_n: int = 0) -> None:
        bt_s = se["backtest_smart"]
        bt_m = se["backtest_manual"]
        okx_s = se["okx_smart"]
        okx_m = se["okx_manual"]
        delta_str = f"{se['backtest_delta_r']:+.3f}R" if se.get("backtest_delta_r") is not None else "待手动对照批次"
        okx_delta = f"{se['okx_delta_r']:+.3f}R" if se.get("okx_delta_r") is not None else "暂无手动实盘对照"

        vc = se.get("verdict_counts", {})
        vc_str = " | ".join(
            f"{SMART_EXIT_VERDICT_LABELS.get(k, k)}: {v}" for k, v in vc.items() if int(v or 0) > 0
        )

        text_lines = [
            f"【回溯盲测 A/B 对照】智能止盈 {bt_s['trades']} 笔：胜率 {bt_s['win_rate']:.1%} | 均R {bt_s['avg_r']:+.3f}R | MFE 捕获 {bt_s['avg_mfe_capture']:.1%} | 保本触发 {bt_s['breakeven_triggers']} 次 / ATR追踪 {bt_s['trailing_triggers']} 次",
            f"                  手动止盈 {bt_m['trades']} 笔：胜率 {bt_m['win_rate']:.1%} | 均R {bt_m['avg_r']:+.3f}R | MFE 捕获 {bt_m['avg_mfe_capture']:.1%} | A/B 差值 {delta_str}",
            f"【欧易实盘/模拟盘】智能止盈 {okx_s['trades']} 笔：胜率 {okx_s['win_rate']:.1%} | 净盈亏 {okx_s['total_pnl_usdt']:+.2f}U | 追踪止盈 {okx_s['trailing_exits']} 笔 / 自适应TP {okx_s['tp_exits']} 笔 | 对照差值 {okx_delta}",
            f"                  手动下单/止盈 {okx_m['trades']} 笔：胜率 {okx_m['win_rate']:.1%} | 净盈亏 {okx_m['total_pnl_usdt']:+.2f}U",
            f"【判例分布】{vc_str or '暂无'}",
            "【智能止盈调参建议】",
        ]
        if has_cleared and bt_s["trades"] == 0 and okx_s["trades"] == 0:
            text_lines.append(
                f"  • 当前工作区已清空，历史累计锁定/兑现收益 {all_saved_n} 笔已归档在「收集迭代历史」；新增盲测或实盘成交后将在此展示新样本分析。"
            )
        else:
            for rec in se.get("smart_exit_recommendations", []):
                text_lines.append(f"  • {rec}")
        self.smart_exit_summary.setPlainText("\n".join(text_lines))

        green_c = QColor(_tone_hex("green"))
        red_c = QColor(_tone_hex("red"))
        amber_c = QColor(_tone_hex("amber"))

        cases = se.get("smart_exit_cases", [])
        self.lbl_se_count.setText(f"展示 {len(cases)} 条智能止盈/手动对照样本")
        self.tbl_smart_exit.setUpdatesEnabled(False)
        try:
            self.tbl_smart_exit.setRowCount(len(cases))
            for r, c in enumerate(cases):
                net_r = float(c.get("net_r", 0.0) or 0.0)
                pnl = float(c.get("pnl_usdt", 0.0) or 0.0)
                verdict = str(c.get("verdict", ""))
                vals = [
                    str(c.get("source", "")),
                    str(c.get("symbol", "")),
                    str(c.get("exit_mode", "")),
                    str(c.get("exit_reason", "")),
                    str(c.get("verdict_cn", verdict)),
                    f"+{float(c.get('mfe_r', 0.0) or 0.0):.2f}R",
                    f"{net_r:+.2f}R",
                    f"{float(c.get('mfe_capture', 0.0) or 0.0):.0%}",
                    f"{pnl:+.2f}",
                    str(c.get("time", "")),
                ]
                for col, txt in enumerate(vals):
                    it = QTableWidgetItem(txt)
                    it.setToolTip(txt)
                    if col == 4:
                        if verdict in {"SMART_SAVED_PROFIT", "SMART_TP_HIT"}:
                            it.setForeground(green_c)
                        elif verdict in {"SMART_TOO_TIGHT", "SMART_GIVEBACK_LATE"}:
                            it.setForeground(amber_c)
                    elif col in (6, 8):
                        it.setForeground(green_c if net_r >= 0 else red_c)
                    self.tbl_smart_exit.setItem(r, col, it)
        finally:
            self.tbl_smart_exit.setUpdatesEnabled(True)

    def _fill_smart_leverage_tab(self, sl: dict[str, Any], *, has_cleared: bool = False, all_dyn_n: int = 0) -> None:
        bt_d = sl.get("backtest_dynamic", {"trades": 0, "win_rate": 0.0, "avg_r": 0.0, "avg_used_leverage": 0.0, "avg_max_leverage": 0.0, "liq_count": 0, "avoided_liq_count": 0, "pnl_usdt": 0.0})
        bt_f = sl.get("backtest_fixed", {"trades": 0, "win_rate": 0.0, "avg_r": 0.0, "avg_used_leverage": 0.0, "liq_count": 0, "pnl_usdt": 0.0})
        okx_d = sl.get("okx_dynamic", {"trades": 0, "win_rate": 0.0, "avg_used_leverage": 0.0, "total_pnl_usdt": 0.0})
        okx_f = sl.get("okx_fixed", {"trades": 0, "win_rate": 0.0, "avg_used_leverage": 0.0, "total_pnl_usdt": 0.0})
        vc = sl.get("verdict_counts", {})
        vc_str = " | ".join(
            f"{SMART_LEVERAGE_VERDICT_LABELS.get(k, k)}: {v}" for k, v in vc.items() if int(v or 0) > 0
        )
        text_lines = [
            f"【回溯盲测 A/B 对照】智能动态杠杆 {bt_d['trades']} 笔：均实际 {bt_d['avg_used_leverage']:.1f}x (均上限 {bt_d['avg_max_leverage']:.1f}x) | 胜率 {bt_d['win_rate']:.1%} | 均R {bt_d['avg_r']:+.3f}R | 强平 {bt_d['liq_count']} 笔 / 避强平 {bt_d['avoided_liq_count']} 笔 | 净盈亏 {bt_d['pnl_usdt']:+.2f}U",
            f"                  固定杠杆对照 {bt_f['trades']} 笔：均杠杆 {bt_f['avg_used_leverage']:.1f}x | 胜率 {bt_f['win_rate']:.1%} | 均R {bt_f['avg_r']:+.3f}R | 强平 {bt_f['liq_count']} 笔 | 净盈亏 {bt_f['pnl_usdt']:+.2f}U",
            f"【欧易实盘/模拟盘】智能动态杠杆 {okx_d['trades']} 笔：均实际 {okx_d['avg_used_leverage']:.1f}x | 胜率 {okx_d['win_rate']:.1%} | 净盈亏 {okx_d['total_pnl_usdt']:+.2f}U",
            f"                  固定杠杆 {okx_f['trades']} 笔：均杠杆 {okx_f['avg_used_leverage']:.1f}x | 胜率 {okx_f['win_rate']:.1%} | 净盈亏 {okx_f['total_pnl_usdt']:+.2f}U",
            f"【杠杆判例分布】{vc_str or '暂无'}",
            "【智能动态杠杆进化建议】",
        ]
        if has_cleared and bt_d["trades"] == 0 and okx_d["trades"] == 0:
            text_lines.append(
                f"  • 当前工作区已清空，历史累计 {all_dyn_n} 笔动态杠杆记录已归档在「收集迭代历史」；新增盲测或欧易成交后将自动呈现最新对照数据。"
            )
        else:
            for rec in sl.get("smart_leverage_recommendations", []):
                text_lines.append(f"  • {rec}")
        self.smart_lev_summary.setPlainText("\n".join(text_lines))

        green_c = QColor(_tone_hex("green"))
        red_c = QColor(_tone_hex("red"))
        amber_c = QColor(_tone_hex("amber"))

        cases = sl.get("smart_leverage_cases", [])
        self.lbl_slev_count.setText(f"展示 {len(cases)} 条智能动态杠杆/固定对照样本")
        self.tbl_smart_lev.setUpdatesEnabled(False)
        try:
            self.tbl_smart_lev.setRowCount(len(cases))
            for r, c in enumerate(cases):
                net_r = float(c.get("net_r", 0.0) or 0.0)
                pnl = float(c.get("pnl_usdt", 0.0) or 0.0)
                verdict = str(c.get("verdict", ""))
                lmode = "智能动态" if str(c.get("leverage_mode", "dynamic")) == "dynamic" else "固定杠杆"
                vals = [
                    str(c.get("source", "")),
                    str(c.get("symbol", "")),
                    lmode,
                    f"{c.get('max_leverage', 3)}x → {c.get('used_leverage', 3)}x",
                    str(c.get("verdict_cn", verdict)),
                    f"{float(c.get('mae_r', 0.0) or 0.0):+.2f}R",
                    f"{net_r:+.2f}R",
                    f"{pnl:+.2f}",
                    str(c.get("reason", "")),
                ]
                for col, txt in enumerate(vals):
                    it = QTableWidgetItem(txt)
                    it.setToolTip(txt)
                    if col == 4:
                        if verdict in {"LEV_AVOIDED_LIQ", "LEV_EFFICIENT_WIN"}:
                            it.setForeground(green_c)
                        elif verdict in {"LEV_OVER_LEVERAGED", "LEV_FIXED_LIQ_RISK"}:
                            it.setForeground(red_c)
                        elif verdict == "LEV_TOO_CONSERVATIVE":
                            it.setForeground(amber_c)
                    elif col in (6, 7):
                        it.setForeground(green_c if net_r >= 0 else red_c)
                    self.tbl_smart_lev.setItem(r, col, it)
        finally:
            self.tbl_smart_lev.setUpdatesEnabled(True)

    # ---------- Source 2 OKX Table ----------

    def _refresh_okx_table(self) -> None:
        hub = EvolutionHub(self._hub_dir)
        sm = self._status_map or hub.get_item_upgrade_status()
        cleared_o = set(sm.get("cleared_okx", set()))
        view_scope = self.cb_okx_view_scope.currentData() if hasattr(self, "cb_okx_view_scope") else "workspace"
        mode_f = self.cb_okx_mode.currentData() if hasattr(self, "cb_okx_mode") else "all"
        scope_f = self.cb_okx_scope.currentData() if hasattr(self, "cb_okx_scope") else "all"

        records = hub.load_okx_losses() if scope_f == "loss" else hub.load_okx_trades()
        if view_scope == "workspace" and cleared_o:
            records = [r for r in records if str(r.get("case_key") or "") not in cleared_o]
        if mode_f in {"demo", "live"}:
            records = [r for r in records if r.get("mode") == mode_f]

        loss_cnt = sum(1 for r in records if r.get("is_loss", True))
        up_cnt = 0
        pend_cnt = 0
        green_c = QColor(_tone_hex("green"))
        red_c = QColor(_tone_hex("red"))

        self.tbl_okx_records.setUpdatesEnabled(False)
        try:
            self.tbl_okx_records.setRowCount(len(records))
            for r, rec in enumerate(records):
                ck = str(rec.get("case_key") or "")
                state, badge = hub.okx_status(ck, sm)
                if state == "UPGRADED":
                    up_cnt += 1
                else:
                    pend_cnt += 1
                pnl = float(rec.get("realized_pnl", 0.0) or 0.0)
                mod = str(rec.get("upgrade_module", ""))
                se_v = str(rec.get("smart_exit_verdict", ""))
                mod_txt = SMART_EXIT_VERDICT_LABELS.get(se_v, fmt_upgrade_module(mod)) if mod == "MATCHED" and se_v else fmt_upgrade_module(mod)
                vals = [
                    badge,
                    fmt_mode(str(rec.get("mode", "demo")).upper()),
                    str(rec.get("trade_id", "")),
                    str(rec.get("inst_id", "")),
                    "主力主流" if rec.get("tier") == "TIER1_MAINSTREAM" else "活跃永续",
                    fmt_side(str(rec.get("side", ""))),
                    str(rec.get("strategy_id", "")),
                    str(rec.get("exit_mode", "SMART_ADAPTIVE")),
                    f"{rec.get('entry_price', 0)} -> {rec.get('exit_price', 0)}",
                    f"+{float(rec.get('peak_r', 0) or 0):.2f}R",
                    f"{pnl:+.4f}U",
                    mod_txt,
                    str(rec.get("diagnosis_cn", "")),
                ]
                for col, txt in enumerate(vals):
                    it = QTableWidgetItem(txt)
                    it.setToolTip(txt)
                    if col == 0:
                        it.setForeground(_status_color(state))
                    elif col == 10:
                        it.setForeground(green_c if pnl >= 0 else red_c)
                    elif col == 11 and mod == "MATCHED":
                        it.setForeground(green_c)
                    self.tbl_okx_records.setItem(r, col, it)
        finally:
            self.tbl_okx_records.setUpdatesEnabled(True)

        self.lbl_okx_count.setText(
            f"共 {len(records)} 笔记录（已升级 {up_cnt} / 待升级 {pend_cnt} / 亏损回吐 {loss_cnt} 笔）"
        )

    # ---------- Iteration History Tab ----------

    def _refresh_iter_history_tab(self) -> None:
        if not hasattr(self, "tbl_iter_history"):
            return
        history = self._history_cache
        all_diag = self._all_diag_cache
        if history:
            latest = history[0]
            self.lbl_iter_totals.setText(
                f"累计归档 {len(history)} 轮升级 | 累计回溯 {all_diag.get('total_batches', 0)} 批 / {all_diag.get('total_backtest_cases', 0)} 例 | "
                f"累计欧易 {all_diag.get('total_okx_trades', 0)} 笔（亏损 {all_diag.get('total_okx_losses', 0)} 笔）| "
                f"最新归档时间：{latest.get('archived_at_local', '')}"
            )
        else:
            self.lbl_iter_totals.setText("尚无已归档迭代记录，点击右上角「一键采集升级」后自动沉淀至此。")

        green_c = QColor(_tone_hex("green"))
        red_c = QColor(_tone_hex("red"))
        blue_c = QColor(_tone_hex("blue"))

        self.tbl_iter_history.setUpdatesEnabled(False)
        try:
            self.tbl_iter_history.setRowCount(len(history))
            for r, h in enumerate(history):
                bt_avg_r = float(h.get("backtest_avg_r", 0.0) or 0.0)
                okx_pnl = float(h.get("okx_total_pnl_usdt", 0.0) or 0.0)
                vals = [
                    str(h.get("new_gen_label") or f"Gen-{h.get('new_gen_number', '')}"),
                    str(h.get("archived_at_local") or h.get("archived_at_utc") or ""),
                    f"+{h.get('new_backtest_batches', 0)}批 / +{h.get('new_backtest_cases', 0)}例",
                    f"+{h.get('new_okx_trades', 0)}笔 (亏{h.get('new_okx_losses', 0)})",
                    f"{h.get('total_backtest_cases', 0)}盲测 / {h.get('total_okx_trades', 0)}欧易",
                    f"{float(h.get('backtest_win_rate', 0.0) or 0.0):.1%} / {bt_avg_r:+.3f}R",
                    f"{float(h.get('okx_win_rate', 0.0) or 0.0):.1%} / {okx_pnl:+.2f}U",
                    f"锁盈{h.get('smart_exit_saved', 0)} / 紧{h.get('smart_exit_tight', 0)} / 吐{h.get('smart_exit_late', 0)}",
                    f"动态{h.get('smart_lev_dynamic_trades', 0)} / 避强平{h.get('smart_lev_avoided_liq', 0)}",
                    str(h.get("adjustment_summary") or h.get("notes") or ""),
                ]
                for col, txt in enumerate(vals):
                    it = QTableWidgetItem(txt)
                    it.setToolTip(txt)
                    if col == 0:
                        it.setForeground(blue_c)
                    elif col == 5:
                        it.setForeground(green_c if bt_avg_r >= 0 else red_c)
                    elif col == 6:
                        it.setForeground(green_c if okx_pnl >= 0 else red_c)
                    self.tbl_iter_history.setItem(r, col, it)
        finally:
            self.tbl_iter_history.setUpdatesEnabled(True)

        if history:
            self.tbl_iter_history.selectRow(0)
            self._on_iter_history_selected(0, 0, -1, -1)
        else:
            self.iter_history_detail.clear()

    def _on_iter_history_selected(self, row: int, _col: int, _pr: int, _pc: int) -> None:
        if not (0 <= row < len(self._history_cache)):
            return
        h = self._history_cache[row]
        boosted = ", ".join(h.get("boosted") or []) or "无"
        attenuated = ", ".join(h.get("attenuated") or []) or "无"
        disabled = ", ".join(h.get("newly_disabled") or []) or "无"
        new_batches = ", ".join(h.get("new_batch_ids") or []) or "无新增"
        snap = h.get("strategy_board_snapshot") or []
        top_strats = " | ".join(
            f"{s['strategy_id']}({float(s.get('weighted_avg_r', 0)):+.2f}R, {int(s.get('trades', 0))}笔)"
            for s in snap[:4]
        )
        detail = [
            f"迭代代数：{h.get('new_gen_label')} (父代 {h.get('parent_gen_id') or '无'}) | 归档时间：{h.get('archived_at_local')} (UTC {h.get('archived_at_utc')})",
            f"本轮新增：回溯 +{h.get('new_backtest_batches', 0)}批/+{h.get('new_backtest_cases', 0)}例 ({new_batches}) | 欧易 +{h.get('new_okx_trades', 0)}笔 (亏损 {h.get('new_okx_losses', 0)}笔)",
            f"累计总量：回溯 {h.get('total_backtest_batches', 0)}批 / {h.get('total_backtest_cases', 0)}例 | 欧易 {h.get('total_okx_trades', 0)}笔 (净盈亏 {float(h.get('okx_total_pnl_usdt', 0.0) or 0.0):+.2f}U)",
            f"策略调整：提权 [{boosted}] | 降权 [{attenuated}] | 本代暂停 [{disabled}]",
            f"当轮排行前列：{top_strats or '无'}",
        ]
        self.iter_history_detail.setPlainText("\n".join(detail))

    def _jump_to_selected_history_board(self) -> None:
        if not self._history_cache or not hasattr(self, "cb_board_scope"):
            return
        row = self.tbl_iter_history.currentRow()
        if not (0 <= row < len(self._history_cache)):
            row = 0
        hid = str(self._history_cache[row].get("history_id") or "")
        idx = self.cb_board_scope.findData(f"hist:{hid}")
        if idx >= 0:
            self.cb_board_scope.setCurrentIndex(idx)
            self.sub_tabs.setCurrentIndex(0)

    # ---------- Actions ----------

    def refresh_and_clear_workspace(self) -> dict[str, Any]:
        """将已完成升级的样本从当前工作区清空，保留未升级新样本与永久迭代历史。"""
        hub = EvolutionHub(self._hub_dir)
        res = hub.clear_upgraded_workspace()
        self.refresh_all()

        cl_b = int(res.get("cleared_batches", 0) or 0)
        cl_o = int(res.get("cleared_okx", 0) or 0)
        rem_b = int(res.get("remaining_pending_batches", 0) or 0)
        rem_o = int(res.get("remaining_pending_okx", 0) or 0)
        rounds = int(res.get("total_archived_rounds", 0) or 0)

        if cl_b > 0 or cl_o > 0:
            self.lbl_upgrade_status.setStyleSheet(f"color: {_tone_hex('green')}; font-weight: 600;")
            self.lbl_upgrade_status.setText(
                f"✓ 已刷新工作区：清空 {cl_b} 批已升级回溯与 {cl_o} 笔已升级欧易记录（已永久保存在「收集迭代历史」共 {rounds} 轮）；"
                f"当前保留待升级 {rem_b} 批回溯 / {rem_o} 笔欧易。"
            )
        elif rem_b > 0 or rem_o > 0:
            self.lbl_upgrade_status.setStyleSheet(f"color: {_tone_hex('blue')}; font-weight: 600;")
            self.lbl_upgrade_status.setText(
                f"工作区已刷新：当前有 {rem_b} 批回溯与 {rem_o} 笔欧易为「已收集待升级」状态（未升级前将保留在此，升级后即可清空）。"
            )
        else:
            self.lbl_upgrade_status.setStyleSheet(f"color: {_tone_hex('green')};")
            self.lbl_upgrade_status.setText(
                f"✓ 工作区已刷新并处于干净状态：全部 {rounds} 轮历史迭代与样本均已保存在「收集迭代历史」。"
            )
        return res

    def one_click_collect_evolve_and_summon(self) -> dict[str, Any]:
        """合二为一超级升级：自动全量采集 → 防重复校验 + 本地参数进化 + 归档历史 → 复制指令 → 自动唤起 Antigravity 专窗。"""
        is_offscreen = QApplication.platformName() == "offscreen"
        if not is_offscreen:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            self.lbl_upgrade_status.setText("正在采集最新四源数据并生成升级简报，请稍候...")
            QApplication.processEvents()
        try:
            return self._run_one_click_collect_evolve_and_summon(is_offscreen=is_offscreen)
        finally:
            if not is_offscreen:
                QApplication.restoreOverrideCursor()

    def _run_one_click_collect_evolve_and_summon(self, *, is_offscreen: bool) -> dict[str, Any]:
        hub = EvolutionHub(self._hub_dir)
        store = TraderStore(self._db_path) if self._db_path else TraderStore()

        # 1. 自动采集欧易模拟盘 + 实盘全量交易（含智能止盈、智能动态杠杆与亏损回吐）
        res_demo = hub.collect_okx_losses_from_store(store, mode="demo")
        res_live = hub.collect_okx_losses_from_store(store, mode="live")
        collected_okx = int(res_demo.get("collected_count", 0)) + int(res_live.get("collected_count", 0))

        # 2. 防重复升级门禁校验：只有出现新增盲测或新增欧易成交记录才升级到下一代！
        readiness = hub.check_upgrade_readiness()
        if readiness["reason_code"] == "NO_DATA":
            self.refresh_all()
            show_notice(
                self,
                title="暂无可升级样本",
                headline="请先运行随机盲测或产生欧易模拟/实盘交易记录",
                body="当前回测盲测与欧易平仓记录均为空，积累样本后再点击升级。",
                tone="warn",
            )
            return {"status": "empty", "evolved": False, "reason_code": "NO_DATA"}

        evolved = False
        if readiness["can_evolve"]:
            active_spec = hub.evolve_to_next_generation()
            evolved = True
            self.refresh_all()
            self.generation_evolved.emit(active_spec.gen_id)
        else:
            active_spec = GenerationManager().get_generation()
            self.refresh_all()

        # 3. 生成最新四源诊断简报 & 专窗升级指令并写入剪贴板
        target_win = load_ui_settings().upgrade_antigravity_window
        brief_path, base_prompt = hub.build_ai_summon_brief()
        if evolved:
            header_line = (
                f"【专属升级窗口：{target_win} | 本次已自动采集并基于新增样本"
                f"（+{readiness['new_backtest_cases']}例盲测 / +{readiness['new_okx_trades']}笔欧易平仓）"
                f"完成本地参数升级并归档 -> `{active_spec.gen_id}`（{active_spec.display_title()}），请继续执行代码级深度重构与对比验收】"
            )
        else:
            header_line = (
                f"【专属升级窗口：{target_win} | 暂无新增样本，已拦截重复跳代并保持 `{active_spec.gen_id}`（{active_spec.display_title()}）；"
                f"请直接基于当前简报执行代码级深度策略优化】"
            )
        full_prompt = f"{header_line}\n\n{base_prompt}"
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(full_prompt)

        # 4. 自动唤起/置顶桌面端 Antigravity（测试 offscreen 模式下跳过窗口抢焦点）
        agy_status, agy_detail = (
            ("offscreen", target_win) if is_offscreen else launch_or_focus_antigravity(target_win)
        )

        if agy_status in {"focused", "launched", "offscreen"}:
            action_txt = "已自动置顶 Antigravity 窗口" if agy_status == "focused" else "已自动启动 Antigravity 桌面端"
            if evolved:
                self.lbl_upgrade_status.setStyleSheet(f"color: {_tone_hex('green')}; font-weight: 600;")
                self.lbl_upgrade_status.setText(
                    f"✓ 已全量采集（欧易 {collected_okx} 条）、全域升级至 {active_spec.display_title()} 并归档到「收集迭代历史」| "
                    f"{action_txt}「{target_win}」（已复制指令，直接 Ctrl+V 发送）"
                )
            else:
                self.lbl_upgrade_status.setStyleSheet(f"color: {_tone_hex('amber')}; font-weight: 600;")
                self.lbl_upgrade_status.setText(
                    f"已拦截重复升级并保持在 {active_spec.display_title()}（指令已复制）| {action_txt}，直接 Ctrl+V 发送。"
                )
        else:
            self.lbl_upgrade_status.setStyleSheet(f"color: {_tone_hex('amber')}; font-weight: 600;")
            self.lbl_upgrade_status.setText(
                f"当前代数 {active_spec.display_title()}，指令已复制（{agy_detail}），请切到「{target_win}」按 Ctrl+V。"
            )
            if not is_offscreen:
                show_notice(
                    self,
                    title="升级指令已复制到剪贴板",
                    headline=f"当前代数：{active_spec.display_title()}",
                    body=(
                        f"未能自动将 Antigravity 切到最前（{agy_detail}）。\n"
                        f"最新四源升级指令已写入剪贴板，请直接切到「{target_win}」窗口按 Ctrl+V 发送即可。\n"
                        f"简报路径：{brief_path}"
                    ),
                    tone="info",
                )

        return {
            "status": agy_status,
            "evolved": evolved,
            "reason_code": readiness["reason_code"],
            "generation_id": active_spec.gen_id,
            "brief_path": str(brief_path),
            "target_window": target_win,
            "prompt": full_prompt,
        }

    def collect_okx_records(self) -> None:
        hub = EvolutionHub(self._hub_dir)
        store = TraderStore(self._db_path) if self._db_path else TraderStore()
        res_demo = hub.collect_okx_losses_from_store(store, mode="demo")
        res_live = hub.collect_okx_losses_from_store(store, mode="live")
        total_trades = len(hub.load_okx_trades())
        total_losses = res_demo["total_okx_losses"]
        added = res_demo["collected_count"] + res_live["collected_count"]
        self.refresh_all()
        show_notice(
            self,
            title="欧易实盘/模拟盘采集完成",
            headline=f"已汇合 {total_trades} 笔欧易平仓记录（含亏损 {total_losses} 笔）",
            body=(
                f"本次扫描处理 {added} 条模拟盘与实盘记录（含盈利智能止盈锁盈案例与亏损回吐案例），\n"
                "已纳入「策略升级数据采集中心」与随机盲测、智能止盈、智能动态杠杆系统共同参与诊断进化。"
            ),
            tone="info",
        )

    def evolve_generation(self) -> None:
        hub = EvolutionHub(self._hub_dir)
        readiness = hub.check_upgrade_readiness()
        if not readiness["can_evolve"]:
            show_notice(
                self,
                title="已拦截重复或无样本升级" if readiness["reason_code"] == "NO_NEW_DATA" else "暂无诊断样本",
                headline=(
                    f"当前已是最新代数（Gen-{readiness['active_gen_number']}），暂无新增样本"
                    if readiness["reason_code"] == "NO_NEW_DATA"
                    else "请先运行随机盲测或采集欧易实盘/模拟盘记录"
                ),
                body=readiness["message_cn"],
                tone="warn",
            )
            return

        new_spec = hub.evolve_to_next_generation()
        self.refresh_all()
        self.generation_evolved.emit(new_spec.gen_id)
        show_notice(
            self,
            title="量策代数全域升级成功",
            headline=f"已升级、归档并全域激活：{new_spec.display_title()}",
            body=(
                f"{new_spec.notes}\n\n"
                "已全域同步更新并立即生效：\n"
                "1) 自动交易（策略权重、准入门槛与智能保本追踪）\n"
                "2) K线行情与下单 → 量化行为预测（共识权重、预测幅度缩放、置信云带与方向门槛）\n"
                "3) 策略分析 → 单币智能择策与缠论诊断\n"
                "4) 历史回测 → 下一轮随机盲测验证\n"
                "5) 已归档至「收集迭代历史」（点击「刷新工作区」可清空当前已升级列表）"
            ),
            tone="info",
        )

    def summon_ai_upgrade(self) -> None:
        hub = EvolutionHub(self._hub_dir)
        brief_path, prompt = hub.build_ai_summon_brief()
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(prompt)
        confirmed = ask_confirm(
            self,
            title="召唤 AI 深度进化升级",
            headline="四源合一诊断简报已生成，升级指令已复制到剪贴板！",
            body=(
                f"简报路径：{brief_path}\n\n"
                "已汇合：1) 历史回测随机盲测 + 2) 欧易实盘/模拟盘结果 + 3) 智能止盈选择系统 + 4) 智能动态杠杆分析。\n"
                "请在 AI 对话框按 Ctrl+V 粘贴并发送即可开始代码级迭代优化。\n\n"
                "是否立即打开该简报文件预览？"
            ),
            tone="info",
            confirm_text="打开简报并去粘贴召唤",
            cancel_text="已复制，稍后处理",
        )
        if confirmed:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(brief_path)))

    def _open_hub_dir(self) -> None:
        hub = EvolutionHub(self._hub_dir)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(hub.hub_dir)))

    def _open_user_guide(self) -> None:
        from app.settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.window(), initial_tab=4)
        dlg.user_guide.guide_tabs.setCurrentIndex(2)
        dlg.exec()
