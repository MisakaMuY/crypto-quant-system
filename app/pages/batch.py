"""v2 「历史回测与数据仓库」页面：随机盲测对比分析 + 历史数据采集与分级索引管理。"""

from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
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

from app.expandable import attach_expand_button
from app.info import explained
from app.pages.data_page import DataPage
from app.terms_cn import (
    fmt_exit_reason,
    fmt_regime,
    fmt_side,
    fmt_split,
    fmt_upgrade_module,
)
from app.theme import is_light_theme
from app.validation import batch, runner
from data.catalog_optimizer import POOL_MODES
from research.random_backtest_v2 import (
    RandomBacktestConfig,
    evaluate_batch_quality,
    generate_auto_backtest_params,
    run_random_blind_backtest,
)
from trader.adaptive_leverage import SMART_LEVERAGE_VERDICT_LABELS
from trader.evolution_hub import SMART_EXIT_VERDICT_LABELS, EvolutionHub
from trader.generation_manager import GenerationManager
from trader.trading_modes import (
    AUTO_MIXED_MODE_ID,
    BACKTEST_MODE_OPTIONS,
    DEFAULT_TRADING_MODE_ID,
    get_trading_mode,
    normalize_trading_mode,
)


def _card(title: str) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("Card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(10)
    label = QLabel(title)
    label.setObjectName("CardTitle")
    layout.addWidget(label)
    return card, layout


def _muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName("CardBody")
    label.setWordWrap(True)
    return label


COLUMNS = (
    "币种 (分级)",
    "随机切点 T (UTC)",
    "T 时刻状态与预测",
    "动态择策 (切换次)",
    "模拟操作",
    "止盈方式与评价",
    "T 后真实走势",
    "盘中最高 MFE",
    "模拟盈亏 (U)",
    "净 R",
    "差异归因与改进指向",
    "升级状态",
    "1U 试投变化",
)

CASE_FILTERS: dict[str, Any] = {
    "全部": None,
    "只看成交的": lambda c: c.get("final_decision") in {"LONG", "SHORT"},
    "只看亏损与待改进案例": lambda c: c.get("upgrade_module") != "MATCHED",
    "只看主力核心币 (Tier-1)": lambda c: c.get("tier") == "TIER1_MAINSTREAM",
    "需改·动态择策层": lambda c: c.get("upgrade_module") == "DYNAMIC_SELECTOR",
    "需改·策略内容层": lambda c: c.get("upgrade_module") == "STRATEGY_LOGIC",
    "需改·止盈保本追踪": lambda c: c.get("upgrade_module") == "EXIT_AND_TRAIL",
    "需改·择策门槛层": lambda c: c.get("upgrade_module") == "SELECTOR_THRESHOLD",
}

_MODULE_SHORT_CN: dict[str, str] = {
    "MATCHED": "✓ 吻合有效",
    "DYNAMIC_SELECTOR": "⚙ 需改动态择策",
    "STRATEGY_LOGIC": "⚙ 需改策略内容",
    "EXIT_AND_TRAIL": "⚙ 需改保本追踪",
    "SELECTOR_THRESHOLD": "⚙ 需改择策门槛",
}


class _Bridge(QObject):
    progress = Signal(int, int, str)
    done = Signal(object)
    failed = Signal(str)
    cancelled = Signal()


class _BlindRunJob(QRunnable):
    def __init__(self, cfg: RandomBacktestConfig, cancel_event: threading.Event, bridge: _Bridge) -> None:
        super().__init__()
        self.cfg = cfg
        self.cancel_event = cancel_event
        self.bridge = bridge

    def run(self) -> None:
        try:
            res = run_random_blind_backtest(
                self.cfg,
                on_progress=lambda d, tot, msg: self.bridge.progress.emit(d, tot, msg),
                cancel_event=self.cancel_event,
            )
            self.bridge.done.emit(res)
        except InterruptedError:
            self.bridge.cancelled.emit()
        except Exception as exc:  # noqa: BLE001
            self.bridge.failed.emit(str(exc))


class SortItem(QTableWidgetItem):
    """Numeric/timestamp-aware sortable table cell."""

    def __init__(self, text: str, key: Any) -> None:
        super().__init__(text)
        self._key = key

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, SortItem) and type(self._key) is type(other._key):
            return self._key < other._key
        return super().__lt__(other)


class BatchPage(QWidget):
    """Random causal blind backtesting, OKX demo loss convergence, and generation evolution center."""

    def __init__(
        self,
        runs_dir: Path = runner.RUNS_DIR,
        *,
        hub_dir: Path | None = None,
        store_dir: Path | None = None,
        db_path: Path | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("AutoTrader")
        self._runs_dir = runs_dir
        self._hub_dir = hub_dir
        self._store_dir = store_dir
        self._db_path = db_path
        self._cancel_event: threading.Event | None = None
        self._running = False
        self._current_cases: list[dict[str, Any]] = []
        self._visible_cases: list[dict[str, Any]] = []
        self._batches_cache: list[dict[str, Any]] = []
        self._expanded_log: QPlainTextEdit | None = None
        self._log_dialog: QDialog | None = None
        self._status_map: dict[str, Any] = {}
        self._current_batch_status: tuple[str, str] = ("COLLECTED", "✓ 已收集(待升级)")
        self._hub_mtime_sig: tuple[float | None, ...] | None = None
        self._last_progress_log_ts: float = 0.0
        self._last_auto_filled: bool = False
        self._last_auto_trading_mode: str | None = None
        self._auto_random_in_progress: bool = False

        self._bridge = _Bridge()
        self._bridge.progress.connect(self._on_progress)
        self._bridge.done.connect(self._on_run_done)
        self._bridge.failed.connect(self._on_run_failed)
        self._bridge.cancelled.connect(self._on_run_cancelled)

        self._build_ui()
        self.reload_generations()
        self.reload_batches()
        self._hub_mtime_sig = self._hub_files_sig()

    def _hub_files_sig(self) -> tuple[float | None, ...]:
        def _mt(p: Path) -> float | None:
            try:
                return p.stat().st_mtime if p.is_file() else None
            except OSError:
                return None

        hub = EvolutionHub(self._hub_dir)
        mgr = GenerationManager()
        return (_mt(mgr.path), _mt(hub.batches_path), _mt(hub.history_path), _mt(hub.workspace_state_path))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        sig = self._hub_files_sig()
        if sig != self._hub_mtime_sig:
            self._hub_mtime_sig = sig
            cur_bid = self.batches.currentData() if hasattr(self, "batches") else None
            self.reload_generations(preserve_selected=True)
            self.reload_batches(select_batch_id=str(cur_bid) if cur_bid else None)

    # ---------- UI Construction ----------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        header_row = QHBoxLayout()
        header_row.setSpacing(12)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("历史回测与数据仓库")
        title.setObjectName("PageTitle")
        desc = QLabel(
            "按设定数量随机抽取币种、随机历史时间段与未知切点 T，启用当前代数量策与智能止盈止损执行回测；"
            "右侧同步内置历史数据采集与分级索引工具，回测与智能止盈结果自动汇入「策略分析 → 策略升级数据采集中心」。"
        )
        desc.setObjectName("PageDesc")
        desc.setWordWrap(True)
        title_col.addWidget(title)
        title_col.addWidget(desc)
        header_row.addLayout(title_col, 1)
        root.addLayout(header_row)

        # Top KPI & status bar
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        tl = QHBoxLayout(top_bar)
        tl.setContentsMargins(14, 10, 14, 10)
        tl.setSpacing(16)
        self.kv_gen = self._metric("当前量策代数", "—")
        self.kv_perf = self._metric("本批胜率 / 平均R", "—")
        self.kv_mainstream = self._metric("主力核心币均R", "—")
        self.kv_equity = self._metric("100U 模拟资金", "—")
        self.kv_unit1u = self._metric("1U 试投变化", "—")
        self.kv_exit = self._metric("智能止盈模式 / 效果", "—")
        for box, _ in (
            self.kv_gen,
            self.kv_perf,
            self.kv_mainstream,
            self.kv_equity,
            self.kv_unit1u,
            self.kv_exit,
        ):
            tl.addWidget(box)
        tl.addStretch(1)

        self.lbl_sync_note = _muted("标准短线有效批次自动汇入「策略分析 → 策略升级数据采集中心」，实验对照批次自动隔离")
        self.lbl_sync_note.setWordWrap(True)
        tl.addWidget(self.lbl_sync_note)
        root.addWidget(top_bar)

        # Body Splitter: Left Parameter Form | Right Tabbed Results & Evolution Hub
        body = QSplitter(Qt.Orientation.Horizontal)
        body.setHandleWidth(8)
        body.setChildrenCollapsible(False)

        form_card = self._build_form()
        self.form_scroll = QScrollArea()
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form_scroll.setMinimumWidth(475)
        self.form_scroll.setMaximumWidth(520)
        self.form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll.setWidget(form_card)
        body.addWidget(self.form_scroll)

        body.addWidget(self._build_right_tabs())
        body.setSizes([475, 740])
        root.addWidget(body, 1)

    @staticmethod
    def _metric(title: str, initial: str) -> tuple[QWidget, QLabel]:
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

    @staticmethod
    def _compact_combo(combo: QComboBox) -> QComboBox:
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(6)
        combo.setMinimumWidth(0)
        return combo

    def _build_form(self) -> QFrame:
        card, layout = _card("随机盲测参数设置")
        card.setMinimumWidth(0)

        # 1. Quant Generation Selector
        self.cb_generation = self._compact_combo(QComboBox())
        self.cb_generation.currentIndexChanged.connect(self._on_generation_combo_changed)
        btn_gen_refresh = QPushButton("刷新")
        btn_gen_refresh.setObjectName("SecondaryButton")
        btn_gen_refresh.setFixedWidth(56)
        btn_gen_refresh.clicked.connect(lambda: self.reload_generations(preserve_selected=False))
        gen_row = QHBoxLayout()
        gen_row.setSpacing(6)
        gen_row.addWidget(self.cb_generation, 1)
        gen_row.addWidget(btn_gen_refresh)

        self.lbl_gen_note = _muted("")
        self.lbl_gen_note.setWordWrap(True)

        # 1.5 Trading Rhythm Mode selector (AUTO_MIXED rotates across all 4 validated modes)
        self.cb_trading_mode = self._compact_combo(QComboBox())
        for m_id, m_lbl in BACKTEST_MODE_OPTIONS:
            self.cb_trading_mode.addItem(m_lbl, m_id)
        self.cb_trading_mode.currentIndexChanged.connect(self._on_trading_mode_changed)
        self.lbl_mode_desc = _muted(
            "全模式智能随机轮换：每次点击「⚡ 自动历史回溯」将在 4 套模式有效安全区间内随机轮换抽参，增强验证充分性。"
        )
        self.lbl_mode_desc.setWordWrap(True)

        # 2. Pool Mode (Mainstream priority vs non-perp broad training)
        self.cb_pool_mode = self._compact_combo(QComboBox())
        for code, label in POOL_MODES:
            self.cb_pool_mode.addItem(label, code)

        self.first_month = QLineEdit("2024-01")
        self.last_month = QLineEdit("2026-09")

        self.count = QSpinBox()
        self.count.setRange(1, 200)
        self.count.setValue(12)
        self.count.setSuffix(" 个币")

        self.windows = QSpinBox()
        self.windows.setRange(1, 10)
        self.windows.setValue(2)
        self.windows.setSuffix(" 段/币")

        self.scan_hours = QDoubleSpinBox()
        self.scan_hours.setRange(0.5, 24.0)
        self.scan_hours.setDecimals(1)
        self.scan_hours.setSingleStep(0.5)
        self.scan_hours.setValue(4.0)
        self.scan_hours.setSuffix(" 小时")
        self.scan_hours.setSpecialValueText("0.5 小时 (30分钟)")

        self.chk_dynamic_switch = QCheckBox("启用 T 后动态择策重选（行情切换/异动自动换策）")
        self.chk_dynamic_switch.setChecked(True)

        self.chk_smart_exit = QCheckBox("启用智能止盈止损（关闭用手动%）")
        self.chk_smart_exit.setChecked(True)
        self.chk_smart_exit.setToolTip(
            "勾选=启用动态智能止盈止损系统（下方可独立微调自适应止盈 / 移动保本 / ATR追踪）；\n"
            "取消勾选=改用下方手动固定止损/止盈幅度，可用同一随机种子直接 A/B 对比验证智能止盈系统准确性与可行性。"
        )
        self.chk_smart_exit.toggled.connect(self._sync_exit_mode_ui)

        self.smart_exit_sub_box = QWidget()
        smart_sub_lay = QVBoxLayout(self.smart_exit_sub_box)
        smart_sub_lay.setContentsMargins(14, 0, 0, 2)
        smart_sub_lay.setSpacing(4)
        self.chk_adaptive_tp = QCheckBox("单币自适应止盈 + 手续费门槛")
        self.chk_adaptive_tp.setChecked(True)
        self.chk_adaptive_tp.setToolTip("按单币波动率分位与状态动态校准 TP 目标 R，并校验预期利润 >= 手续费门槛。")
        self.chk_breakeven = QCheckBox("浮盈达标自动移动保本")
        self.chk_breakeven.setChecked(True)
        self.chk_breakeven.setToolTip("浮盈达到触发倍数 (+R) 后将止损线锁定至入场价+手续费缓冲以上。")
        self.chk_trailing_tp = QCheckBox("浮盈达标启动 ATR 动态追踪止盈")
        self.chk_trailing_tp.setChecked(True)
        self.chk_trailing_tp.setToolTip("浮盈超越追踪触发位后按行情状态自适应 ATR 回撤幅度动态抬升锁利线。")
        for sub_chk in (self.chk_adaptive_tp, self.chk_breakeven, self.chk_trailing_tp):
            smart_sub_lay.addWidget(sub_chk)

        self.manual_sl_pct = QDoubleSpinBox()
        self.manual_sl_pct.setRange(0.0, 50.0)
        self.manual_sl_pct.setDecimals(2)
        self.manual_sl_pct.setSingleStep(0.25)
        self.manual_sl_pct.setValue(1.50)
        self.manual_sl_pct.setSuffix(" %")
        self.manual_sl_pct.setSpecialValueText("沿用策略止损")

        self.manual_tp_pct = QDoubleSpinBox()
        self.manual_tp_pct.setRange(0.0, 200.0)
        self.manual_tp_pct.setDecimals(2)
        self.manual_tp_pct.setSingleStep(0.50)
        self.manual_tp_pct.setValue(3.00)
        self.manual_tp_pct.setSuffix(" %")
        self.manual_tp_pct.setSpecialValueText("沿用策略止盈")

        self.risk_pct = QDoubleSpinBox()
        self.risk_pct.setDecimals(1)
        self.risk_pct.setSingleStep(0.5)
        self.risk_pct.setRange(0.5, 25.0)
        self.risk_pct.setValue(2.0)
        self.risk_pct.setSuffix(" %")
        self.risk_pct.setToolTip(
            "按每笔最多承受多少止损风险下单：不是只拿 2% 的钱买币，"
            "而是「若该单触发止损，最多只亏模拟本金 (100 USDT) 的 X%（默认 2% = 最多亏 2.00U）」。"
        )

        self.cb_leverage_mode = self._compact_combo(QComboBox())
        self.cb_leverage_mode.addItem("智能动态杠杆 (不超过上限)", "dynamic")
        self.cb_leverage_mode.addItem("固定杠杆 (严格按设定)", "fixed")
        self.cb_leverage_mode.currentIndexChanged.connect(self._sync_leverage_mode_ui)

        self.lbl_leverage_field = QLabel("动态杠杆上限")
        self.leverage = QSpinBox()
        self.leverage.setRange(runner.LEVERAGE_MIN, runner.LEVERAGE_MAX)
        self.leverage.setValue(runner.LEVERAGE_DEFAULT)
        self.leverage.setSuffix(" 倍")

        self.seed = QSpinBox()
        self.seed.setRange(0, 2_000_000_000)
        self.seed.setValue(7)
        self.auto_seed = QCheckBox("每次验证自动生成新随机种子")
        self.auto_seed.setChecked(True)
        self.seed.setEnabled(False)
        self.auto_seed.toggled.connect(lambda checked: self.seed.setEnabled(not checked))

        for control in (
            self.cb_generation,
            self.cb_trading_mode,
            self.cb_pool_mode,
            self.first_month,
            self.last_month,
            self.count,
            self.windows,
            self.scan_hours,
            self.manual_sl_pct,
            self.manual_tp_pct,
            self.risk_pct,
            self.cb_leverage_mode,
            self.leverage,
            self.seed,
        ):
            control.setMinimumHeight(control.fontMetrics().height() + 16)

        form = QFormLayout()
        self._param_form = form
        form.setSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.addRow("量策代数", gen_row)
        form.addRow(self.lbl_gen_note)
        form.addRow(
            "交易模式",
            explained(
                self.cb_trading_mode,
                "回测交易节奏与自动轮换模式",
                "• 全模式智能随机轮换（推荐）：每次自动盲测随机挑选一种模式及其安全验证窗口，大幅提升验证覆盖面；\n"
                "• 短线快周转 (20~60m)：高频重扫 + 快保本停滞，专注高胜率短波段；\n"
                "• 标准日内 (1~4h) / 趋势波段 (4~12h) / 主流稳健：对应不同持仓上限、停滞敏感度与安全验证窗口。",
            ),
        )
        form.addRow(self.lbl_mode_desc)
        form.addRow(
            "币池抽样重心",
            explained(
                self.cb_pool_mode,
                "币池抽样重心",
                "优先主力主流币（BTC/ETH/SOL等Tier-1约占80%），避免山寨异常插针污染升级方向；切至「全库广谱训练池」可纳入无永续或退市币参与形态训练（进化算低权重）。",
            ),
        )
        form.addRow(
            "起始月份",
            explained(
                self.first_month,
                "回测区间起始月份 (YYYY-MM)",
                "限制随机抽取切点 T 的最早月份（需本地已下载该月数据）。\n"
                "举例：填 2024-01 则不会从 2023 年抽样，聚焦最近两年行情。",
            ),
        )
        form.addRow(
            "结束月份",
            explained(
                self.last_month,
                "回测区间结束月份 (YYYY-MM)",
                "限制随机抽取切点 T 的最晚月份。\n"
                "举例：配合起始月份 2024-01 和结束 2026-09，在 2024~2026 年间随机抽取测试窗口。",
            ),
        )
        form.addRow(
            "随机抽币数量",
            explained(
                self.count,
                "随机抽币数量",
                "每次盲测随机抽取的不重复币种数，每个币还会随机抽取多段可用时间与未知切点 T。\n"
                "举例：设 12 个币 × 每币 2 段 = 共 24 个随机盲测案例。",
            ),
        )
        form.addRow(
            "每币切点数",
            explained(
                self.windows,
                "每个币抽取多少个时间切点",
                "同一币种在不同随机月份/日期重复抽几次盲测，避免单日偶然行情误导评估。\n"
                "举例：每币 3 段，可同时测到 BTC 在牛市、震荡、下跌 3 种时期的表现。",
            ),
        )
        form.addRow(
            "T 后验证时长",
            explained(
                self.scan_hours,
                "T 后未知预测验证时长（短线黄金档）",
                "切点 T 之前的数据对策略已知；T 之后该时长内的行情严格隐藏为未知未来，用于检验短线开仓与止盈止损。\n"
                "推荐默认 4.0 小时：可完整走完「等待信号 (0.5~1.5h) + 短线持仓 (30~90分钟) + 离场后止盈复盘」；最低可设 0.5 小时（30分钟）做超短实验。",
            ),
        )
        form.addRow(
            "单笔止损风险",
            explained(
                self.risk_pct,
                "单笔最大止损比例 (%)",
                "注意：不是「只用 X% 的钱买币」，而是「若这单打到止损线，最多只允许亏模拟本金 (100 USDT) 的 X%」。\n"
                "举例：设 2.0% 时，每单哪怕打止损最多亏 2.00U（相当于拿 2U 风险押注），止损越窄仓位越大（不超过杠杆上限）；"
                "盈亏 R 倍数不受此比例影响，但 100U 模拟资金的绝对盈亏金额会按此比例同倍放大。",
            ),
        )
        form.addRow(
            "杠杆模式",
            explained(
                self.cb_leverage_mode,
                "回测：智能动态杠杆 vs 固定杠杆",
                "• 智能动态杠杆：下方倍数作为「最高上限」，开仓时按止损强平安全线、ATR 波动、市场状态与信号置信度智能选择 1x~上限；\n"
                "• 固定杠杆：严格按下方倍数执行，便于用同一种子与智能动态杠杆做 A/B 对照（回测结果自动汇入升级中心）。",
            ),
        )
        form.addRow(
            self.lbl_leverage_field,
            explained(
                self.leverage,
                "回测逐仓杠杆上限 / 固定倍数",
                "动态模式下为最高允许杠杆；固定模式下为严格执行倍数（若固定高倍导致强平先于止损，回测会真实记录强平事件）。\n"
                "举例：设 50 倍时，选「智能动态」会自动降到强平安全线以内；选「固定」则全程 50 倍对照。",
            ),
        )
        form.addRow(
            "止盈止损模式",
            explained(
                self.chk_smart_exit,
                "动态智能止盈止损 vs 手动固定比例",
                "勾选=启用动态智能止盈止损（可在下方单独开关单币自适应TP、移动保本与ATR动态追踪）；\n"
                "取消勾选=严格按下方手动百分比挂固定止盈止损，便于在同一随机种子下做 A/B 对照回测。",
            ),
        )
        self._row_manual_sl = explained(
            self.manual_sl_pct,
            "手动止损幅度 (%)",
            "关闭智能止盈止损后生效的固定价格止损距离；0 表示仍沿用策略原始结构止损。",
        )
        form.addRow("手动止损幅度", self._row_manual_sl)
        self._row_manual_tp = explained(
            self.manual_tp_pct,
            "手动止盈幅度 (%)",
            "关闭智能止盈止损后生效的固定价格止盈目标；0 表示仍沿用策略原始 target_r。",
        )
        form.addRow("手动止盈幅度", self._row_manual_tp)
        form.addRow("随机种子", self.seed)
        form.addRow("抽样方式", self.auto_seed)
        layout.addLayout(form)
        layout.addWidget(self.smart_exit_sub_box)
        layout.addWidget(self.chk_dynamic_switch)

        self.chk_record_evolution = QCheckBox("记入策略进化样本库（取消勾选=纯对照实验，不污染升级）")
        self.chk_record_evolution.setChecked(True)
        self.chk_record_evolution.setToolTip(
            "做 0.5h 超短压力测试或固定 100x 对比时，取消勾选即可仅查看结果、不污染「策略分析 → 升级中心」。"
        )
        layout.addWidget(self.chk_record_evolution)

        self.lbl_quality_warn = _muted("")
        self.lbl_quality_warn.setVisible(False)
        layout.addWidget(self.lbl_quality_warn)

        for sig in (
            self.scan_hours.valueChanged,
            self.leverage.valueChanged,
            self.cb_leverage_mode.currentIndexChanged,
            self.chk_record_evolution.toggled,
        ):
            sig.connect(self._sync_quality_warn)
        self._sync_exit_mode_ui()

        # Hidden legacy compat container (deprecated v1 controls removed from visible workflow)
        g_compat = QGroupBox("核心策略引擎与参考配置")
        self._legacy_compat_box = g_compat
        gl = QVBoxLayout(g_compat)
        gl.setContentsMargins(10, 10, 10, 8)
        gl.setSpacing(6)

        strat_hdr = QHBoxLayout()
        strat_hdr.addWidget(QLabel("对比引擎"))
        strat_hdr.addStretch(1)
        btn_only_v2 = QPushButton("仅智能自选")
        btn_only_v2.clicked.connect(lambda: self._select_strategy_preset("v2"))
        btn_all_strat = QPushButton("全选对比")
        btn_all_strat.clicked.connect(lambda: self._select_strategy_preset("all"))
        strat_hdr.addWidget(btn_only_v2)
        strat_hdr.addWidget(btn_all_strat)
        gl.addLayout(strat_hdr)

        self.strategy_boxes: dict[str, QCheckBox] = {}
        if "ADAPTIVE_V2_5M" in batch.STRATEGIES:
            v2_box = QCheckBox(batch.STRATEGIES["ADAPTIVE_V2_5M"])
            v2_box.setChecked(True)
            v2_box.setObjectName("HighlightCheck")
            v2_box.toggled.connect(self._on_v2_box_toggled)
            self.strategy_boxes["ADAPTIVE_V2_5M"] = v2_box
            gl.addWidget(v2_box)

        self.lbl_adaptive_only_hint = _muted("已启用智能自选 v2。")
        gl.addWidget(self.lbl_adaptive_only_hint)

        classic_items = [(k, n) for k, n in batch.STRATEGIES.items() if k != "ADAPTIVE_V2_5M"]
        self._classic_strat_container = QWidget()
        sgrid = QGridLayout(self._classic_strat_container)
        sgrid.setContentsMargins(0, 0, 0, 0)
        for idx, (key, name) in enumerate(classic_items):
            box = QCheckBox(name)
            box.setChecked(False)
            self.strategy_boxes[key] = box
            sgrid.addWidget(box, idx // 2, idx % 2)
        gl.addWidget(self._classic_strat_container)
        self._sync_strategy_list_visibility()
        self._sync_leverage_mode_ui()

        self.chk_show_legacy_pool = QCheckBox("展开旧版 v1 候选池路径")
        self.chk_show_legacy_pool.setChecked(False)
        gl.addWidget(self.chk_show_legacy_pool)

        pool = batch.default_pool()
        self.pool = QLineEdit(str(pool) if pool else "")
        self.pool.setMinimumWidth(0)
        self.pool.setToolTip(self.pool.text())
        self.pool.textChanged.connect(self.pool.setToolTip)
        self.pool.setCursorPosition(0)
        self._legacy_pool_box = QWidget()
        pool_row = QHBoxLayout(self._legacy_pool_box)
        pool_row.setContentsMargins(0, 0, 0, 0)
        pool_row.addWidget(self.pool, 1)
        self._legacy_pool_box.setVisible(False)
        self.chk_show_legacy_pool.toggled.connect(self._legacy_pool_box.setVisible)
        gl.addWidget(self._legacy_pool_box)

        self.split = self._compact_combo(QComboBox())
        for s_code in runner.SPLITS:
            self.split.addItem(fmt_split(s_code), s_code)
        self.generation = QSpinBox()
        self.generation.setRange(0, 2_147_483_647)
        self.generation.setValue(2)
        gl.addWidget(self.split)
        gl.addWidget(self.generation)
        g_compat.setVisible(False)
        layout.addWidget(g_compat)
        self._sync_quality_warn()

        # Run / Auto Backtest / Cancel Buttons
        self.btn_auto_backtest = QPushButton("⚡ 自动历史回溯（随机安全填参并开跑）")
        self.btn_auto_backtest.setObjectName("PrimaryButton")
        self.btn_auto_backtest.setToolTip(
            "自动从本地历史库随机抽取币池重心、起止月份、币数(10~24)、每币切点(2~4)、"
            "短线时长(2.5~6.0h)、风险比例(1%~5%)与动态杠杆(20~100x)，全程记入批次参数档案。"
        )
        self.btn_auto_backtest.clicked.connect(self.start_auto_backtest)
        self.btn_auto_fill = QPushButton("🎲 随机安全填参")
        self.btn_auto_fill.setObjectName("SecondaryButton")
        self.btn_auto_fill.setToolTip("仅自动随机填入一组安全范围内的合理参数到左侧表单，检查后手动点下方开跑。")
        self.btn_auto_fill.clicked.connect(self.apply_auto_random_params)
        auto_row = QHBoxLayout()
        auto_row.setSpacing(6)
        auto_row.addWidget(self.btn_auto_backtest, 1)
        auto_row.addWidget(self.btn_auto_fill)
        layout.addLayout(auto_row)

        self.start_button = QPushButton("▶ 按当前参数开始盲测")
        self.start_button.setObjectName("SecondaryButton")
        self.start_button.clicked.connect(lambda: self.start(auto_randomized=self._last_auto_filled))
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setObjectName("SecondaryButton")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        buttons.addWidget(self.start_button, 1)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

        self.form_error = _muted()
        self.form_error.setStyleSheet("color: #f06565;")
        layout.addWidget(self.form_error)

        self.lbl_run_status = _muted("就绪：设定参数后点击「开始随机抽样盲测验证」。")
        layout.addWidget(self.lbl_run_status)
        self.progress = QProgressBar()
        self.progress.setValue(0)
        layout.addWidget(self.progress)

        self.log = QPlainTextEdit()
        self.log.setObjectName("Editor")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText("随机抽样盲测与进化日志")
        self.log.setMinimumHeight(100)
        self.expand_log_button = QPushButton("放大查看运行日志")
        self.expand_log_button.clicked.connect(self.expand_log)
        layout.addWidget(self.expand_log_button)
        layout.addWidget(self.log, 1)
        attach_expand_button(card, title="随机盲测参数设置")
        return card

    def _build_right_tabs(self) -> QTabWidget:
        tabs = QTabWidget()

        # ---- Tab 1: Blind Backtest Comparison Details ----
        w_cases = QWidget()
        lc = QVBoxLayout(w_cases)
        lc.setContentsMargins(12, 12, 12, 12)
        lc.setSpacing(8)

        batch_row = QHBoxLayout()
        batch_row.addWidget(_muted("选择回测批次"), 0)
        self.batches = QComboBox()
        self.batches.currentIndexChanged.connect(self._on_batch_selected)
        batch_row.addWidget(self.batches, 1)
        self.btn_toggle_eligible = QPushButton("屏蔽升级")
        self.btn_toggle_eligible.setObjectName("SecondaryButton")
        self.btn_toggle_eligible.setToolTip("将该批次标记为「仅实验对照」(不计入策略进化) 或恢复为「标准有效样本」")
        self.btn_toggle_eligible.clicked.connect(self.toggle_current_batch_eligible)
        batch_row.addWidget(self.btn_toggle_eligible)
        self.btn_delete_batch = QPushButton("移除此批次")
        self.btn_delete_batch.setObjectName("SecondaryButton")
        self.btn_delete_batch.setToolTip("彻底删除误跑/失真测试批次，防止污染统计")
        self.btn_delete_batch.clicked.connect(self.delete_current_batch)
        batch_row.addWidget(self.btn_delete_batch)
        btn_open_hub = QPushButton("打开汇合目录")
        btn_open_hub.setObjectName("SecondaryButton")
        btn_open_hub.clicked.connect(self._open_hub_dir)
        batch_row.addWidget(btn_open_hub)
        lc.addLayout(batch_row)

        self.lbl_batch_upgrade_status = QLabel("")
        self.lbl_batch_upgrade_status.setWordWrap(True)
        self.lbl_batch_upgrade_status.setVisible(False)
        lc.addWidget(self.lbl_batch_upgrade_status)

        self.summary = _muted("尚无随机盲测批次。请点击左侧「开始随机抽样盲测验证」开启首轮盲测。")
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lc.addWidget(self.summary)

        filter_row = QHBoxLayout()
        filter_row.addWidget(_muted("筛选"), 0)
        self.show_filter = QComboBox()
        self.show_filter.addItems(list(CASE_FILTERS))
        self.show_filter.currentIndexChanged.connect(self._fill_table)
        filter_row.addWidget(self.show_filter)
        filter_row.addStretch(1)
        self.count_label = _muted("显示 0 / 0 条")
        filter_row.addWidget(self.count_label)
        lc.addLayout(filter_row)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setResizeContentsPrecision(25)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSortingEnabled(True)
        self.table.currentCellChanged.connect(self._on_case_row_selected)
        lc.addWidget(self.table, 1)

        self.case_detail = QPlainTextEdit()
        self.case_detail.setReadOnly(True)
        self.case_detail.setMaximumHeight(96)
        self.case_detail.setPlaceholderText("点击上方任意一行，查看完整动态切换轨迹、T时刻预测与真实行情对比详情。")
        lc.addWidget(self.case_detail)
        tabs.addTab(w_cases, "随机盲测对比明细")

        # ---- Tab 2: Embedded Historical Data Acquisition & Tier Management ----
        tabs.setMinimumWidth(0)
        self.data_page = DataPage()
        self.data_page.layout().setContentsMargins(12, 12, 12, 12)
        self.data_page.catalog_updated.connect(
            lambda: self._append_log("[数据采集] 已更新本地历史数据库与主流/非永续分级索引。")
        )
        data_scroll = QScrollArea()
        data_scroll.setWidgetResizable(True)
        data_scroll.setFrameShape(QFrame.Shape.NoFrame)
        data_scroll.setMinimumWidth(0)
        data_scroll.setWidget(self.data_page)
        tabs.addTab(data_scroll, "历史数据采集与分级管理")

        attach_expand_button(tabs, title="历史回测与数据管理")
        self.tabs = tabs
        return tabs

    # ---------- Generation & Preset Helpers ----------

    def reload_generations(self, *, preserve_selected: bool = True) -> None:
        mgr = GenerationManager()
        gens = mgr.list_generations()
        prev_id = self.cb_generation.currentData() if preserve_selected else None
        active_id = mgr.get_active_generation_id()
        target_id = prev_id if (prev_id and any(g.gen_id == prev_id for g in gens)) else active_id

        self.cb_generation.blockSignals(True)
        self.cb_generation.clear()
        for g in gens:
            tag = " ★当前激活" if g.gen_id == active_id else ""
            self.cb_generation.addItem(f"{g.display_title()}{tag}", g.gen_id)
        idx = self.cb_generation.findData(target_id)
        if idx >= 0:
            self.cb_generation.setCurrentIndex(idx)
        self.cb_generation.blockSignals(False)
        self._on_generation_combo_changed()

    def _on_generation_combo_changed(self) -> None:
        gid = self.cb_generation.currentData()
        if not gid:
            return
        g = GenerationManager().get_generation(str(gid))
        self.generation.blockSignals(True)
        self.generation.setValue(g.number)
        self.generation.blockSignals(False)
        self.kv_gen[1].setText(f"Gen-{g.number}")
        self.lbl_gen_note.setText(
            f"说明：{g.notes}\n"
            f"参数：准入≥{g.quality_floor:.0f}分 | 费率≥{g.min_fee_multiple:.1f}x | "
            f"保本+{g.breakeven_trigger_r:.2f}R | 追踪+{g.trailing_trigger_r:.2f}R | "
            f"淘汰{len(g.disabled_strategies)}策"
        )

    def _sync_exit_mode_ui(self) -> None:
        is_manual = not self.chk_smart_exit.isChecked()
        self._param_form.setRowVisible(self._row_manual_sl, is_manual)
        self._param_form.setRowVisible(self._row_manual_tp, is_manual)
        self.manual_sl_pct.setEnabled(is_manual)
        self.manual_tp_pct.setEnabled(is_manual)
        self.smart_exit_sub_box.setVisible(not is_manual)

    @staticmethod
    def _format_exit_badge(batch_payload: dict[str, Any], *, long_form: bool = False) -> str:
        if not batch_payload.get("enable_smart_exit", True):
            em = str(batch_payload.get("exit_mode", "MANUAL"))
            return f"手动止盈止损 ({em})" if long_form else f"手动({em})"
        em = str(batch_payload.get("exit_mode", "SMART_ADAPTIVE"))
        if em == "SMART_ADAPTIVE":
            return "智能自适应止盈" if long_form else "智能自适应"
        return em

    def _sync_leverage_mode_ui(self) -> None:
        is_dyn = (self.cb_leverage_mode.currentData() or "dynamic") == "dynamic"
        self.lbl_leverage_field.setText("动态杠杆上限" if is_dyn else "固定杠杆倍数")

    def _on_v2_box_toggled(self, checked: bool) -> None:
        if checked:
            for key, box in self.strategy_boxes.items():
                if key != "ADAPTIVE_V2_5M":
                    box.setChecked(False)
        self._sync_strategy_list_visibility()

    def _sync_strategy_list_visibility(self) -> None:
        v2_box = self.strategy_boxes.get("ADAPTIVE_V2_5M")
        has_classic_checked = any(
            box.isChecked() for key, box in self.strategy_boxes.items() if key != "ADAPTIVE_V2_5M"
        )
        hide_classic = bool(v2_box is not None and v2_box.isChecked() and not has_classic_checked)
        self._classic_strat_container.setVisible(not hide_classic)
        self.lbl_adaptive_only_hint.setVisible(hide_classic)

    def _select_strategy_preset(self, preset: str) -> None:
        only_v2 = preset in {"v2", "adaptive_only"}
        for key, box in self.strategy_boxes.items():
            box.blockSignals(True)
            box.setChecked(True if preset == "all" else (key == "ADAPTIVE_V2_5M" if only_v2 else False))
            box.blockSignals(False)
        self._sync_strategy_list_visibility()

    def _effective_manual_trading_mode(self) -> str:
        raw = str(self.cb_trading_mode.currentData() or AUTO_MIXED_MODE_ID)
        if raw == AUTO_MIXED_MODE_ID:
            return DEFAULT_TRADING_MODE_ID
        return normalize_trading_mode(raw, allow_auto=False)

    def _on_trading_mode_changed(self) -> None:
        raw = str(self.cb_trading_mode.currentData() or AUTO_MIXED_MODE_ID)
        if raw == AUTO_MIXED_MODE_ID:
            self.lbl_mode_desc.setText(
                "全模式智能随机轮换：每次点击「⚡ 自动历史回溯」将在 4 套模式有效安全区间内随机轮换抽参，增强验证充分性。"
            )
            self._sync_quality_warn()
            return
        ms = get_trading_mode(raw)
        self.lbl_mode_desc.setText(ms.summary_cn)
        if not self._auto_random_in_progress:
            self.scan_hours.setValue(float(ms.default_forward_hours))
            if ms.mode_id == "DEFENSIVE_MAIN":
                p_idx = self.cb_pool_mode.findData("MAINSTREAM_ONLY")
                if p_idx >= 0:
                    self.cb_pool_mode.setCurrentIndex(p_idx)
        self._sync_quality_warn()

    def _sync_quality_warn(self) -> None:
        if not hasattr(self, "lbl_quality_warn"):
            return
        cfg = RandomBacktestConfig(
            trading_mode=self._effective_manual_trading_mode(),
            forward_hours=float(self.scan_hours.value()),
            leverage_mode=str(self.cb_leverage_mode.currentData() or "dynamic"),
            leverage=self.leverage.value(),
            evolution_eligible=None if self.chk_record_evolution.isChecked() else False,
        )
        ok, _flag, reason = evaluate_batch_quality(cfg)
        if ok:
            self.lbl_quality_warn.setVisible(False)
            return
        light = is_light_theme()
        c_hex = "#b45309" if light else "#f3c168"
        self.lbl_quality_warn.setStyleSheet(f"color: {c_hex}; font-weight: 600;")
        self.lbl_quality_warn.setText(f"防污染提醒：{reason}")
        self.lbl_quality_warn.setVisible(True)

    def apply_auto_random_params(self, mode_id: str | None = None) -> dict[str, Any]:
        """Fill all backtest inputs with randomized parameters inside safe bounds for the selected mode."""
        req_mode = mode_id or str(self.cb_trading_mode.currentData() or AUTO_MIXED_MODE_ID)
        params = generate_auto_backtest_params(self._store_dir, mode_id=req_mode)
        self._last_auto_trading_mode = str(params.get("trading_mode") or DEFAULT_TRADING_MODE_ID)
        self._auto_random_in_progress = True
        try:
            if mode_id is not None and mode_id != AUTO_MIXED_MODE_ID:
                idx_m = self.cb_trading_mode.findData(params["trading_mode"])
                if idx_m >= 0:
                    self.cb_trading_mode.setCurrentIndex(idx_m)
            idx_pool = self.cb_pool_mode.findData(params["pool_mode"])
            if idx_pool >= 0:
                self.cb_pool_mode.setCurrentIndex(idx_pool)
            self.first_month.setText(params["first_month"])
            self.last_month.setText(params["last_month"])
            self.count.setValue(int(params["coin_count"]))
            self.windows.setValue(int(params["segments_per_coin"]))
            self.scan_hours.setValue(float(params["forward_hours"]))
            self.risk_pct.setValue(float(params["risk_pct"]))
            idx_lev = self.cb_leverage_mode.findData(params["leverage_mode"])
            if idx_lev >= 0:
                self.cb_leverage_mode.setCurrentIndex(idx_lev)
            self.leverage.setValue(int(params["leverage"]))
            self.chk_dynamic_switch.setChecked(bool(params["enable_dynamic_switch"]))
            self.chk_smart_exit.setChecked(bool(params["enable_smart_exit"]))
            self.chk_adaptive_tp.setChecked(bool(params["enable_adaptive_tp"]))
            self.chk_breakeven.setChecked(bool(params["enable_breakeven"]))
            self.chk_trailing_tp.setChecked(bool(params["enable_trailing_tp"]))
            self.auto_seed.setChecked(False)
            self.seed.setValue(int(params["seed"]))
            self.chk_record_evolution.setChecked(True)
            self._last_auto_filled = True
        finally:
            self._auto_random_in_progress = False
        self.lbl_mode_desc.setText(
            f"本次自动抽中：[{params['trading_mode_label']}] · T后 {params['forward_hours']}h · "
            f"风险 {params['risk_pct']}% · 动态≤{params['leverage']}x（计入策略升级）"
        )
        self._sync_quality_warn()
        self._append_log(
            f"[自动填参] 模式={params['trading_mode_label']} | 币池={params['pool_mode']} | 区间={params['first_month']}~{params['last_month']} | "
            f"{params['coin_count']}币×{params['segments_per_coin']}段 | T后={params['forward_hours']}h | "
            f"止损风险={params['risk_pct']}% | 动态≤{params['leverage']}x | Seed={params['seed']}"
        )
        return params

    def start_auto_backtest(self) -> dict[str, Any]:
        """Auto-fill safe randomized parameters and immediately launch a blind backtest."""
        params = self.apply_auto_random_params()
        self.start(auto_randomized=True)
        return params

    def expand_log(self) -> None:
        if self._log_dialog is None:
            self._log_dialog = QDialog(self)
            self._log_dialog.setWindowTitle("运行日志 · 可放大、滚动和复制")
            self._log_dialog.resize(1000, 650)
            self._log_dialog.setSizeGripEnabled(True)
            self._log_dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
            layout = QVBoxLayout(self._log_dialog)
            self._expanded_log = QPlainTextEdit()
            self._expanded_log.setReadOnly(True)
            self._expanded_log.setDocument(self.log.document())
            layout.addWidget(self._expanded_log)
        self._log_dialog.show()
        self._log_dialog.raise_()
        self._log_dialog.activateWindow()

    def _append_log(self, text: str) -> None:
        self.log.appendPlainText(text)
        self.log.ensureCursorVisible()

    # ---------- Blind Backtest Execution ----------

    def start(self, *, auto_randomized: bool = False) -> None:
        if self._running:
            return
        if not auto_randomized and self.auto_seed.isChecked():
            self.seed.setValue(secrets.randbelow(2_000_000_001))

        first_m = self.first_month.text().strip()
        last_m = self.last_month.text().strip()
        if not (batch.MONTH.fullmatch(first_m) and batch.MONTH.fullmatch(last_m)) or first_m > last_m:
            self.form_error.setText("月份格式须为 YYYY-MM 且起始月份不能晚于结束月份")
            return
        self.form_error.setText("")

        gid = str(self.cb_generation.currentData() or "gen_2")
        pool_mode = str(self.cb_pool_mode.currentData() or "MAINSTREAM_PRIORITY")
        eligible_opt: bool | None = None if self.chk_record_evolution.isChecked() else False
        selected_mode = str(self.cb_trading_mode.currentData() or AUTO_MIXED_MODE_ID)
        if auto_randomized or (self._last_auto_filled and selected_mode == AUTO_MIXED_MODE_ID):
            run_mode = self._last_auto_trading_mode or DEFAULT_TRADING_MODE_ID
        else:
            run_mode = self._effective_manual_trading_mode()
        cfg = RandomBacktestConfig(
            generation_id=gid,
            trading_mode=run_mode,
            pool_mode=pool_mode,
            coin_count=self.count.value(),
            segments_per_coin=self.windows.value(),
            first_month=first_m,
            last_month=last_m,
            forward_hours=float(self.scan_hours.value()),
            risk_pct=float(self.risk_pct.value()),
            leverage_mode=str(self.cb_leverage_mode.currentData() or "dynamic"),
            leverage=self.leverage.value(),
            seed=self.seed.value(),
            enable_dynamic_switch=self.chk_dynamic_switch.isChecked(),
            enable_smart_exit=self.chk_smart_exit.isChecked(),
            enable_adaptive_tp=self.chk_adaptive_tp.isChecked(),
            enable_breakeven=self.chk_breakeven.isChecked(),
            enable_trailing_tp=self.chk_trailing_tp.isChecked(),
            manual_sl_pct=float(self.manual_sl_pct.value()),
            manual_tp_pct=float(self.manual_tp_pct.value()),
            store_dir=self._store_dir,
            hub_dir=self._hub_dir,
            record_to_hub=True,
            auto_randomized=bool(auto_randomized),
            evolution_eligible=eligible_opt,
        )

        self._cancel_event = threading.Event()
        self._running = True
        self._auto_random_in_progress = bool(auto_randomized)
        self._last_progress_log_ts = 0.0
        self.start_button.setEnabled(False)
        self.btn_auto_backtest.setEnabled(False)
        self.btn_auto_fill.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.log.clear()
        self.progress.setRange(0, cfg.coin_count * cfg.segments_per_coin)
        self.progress.setValue(0)
        self.lbl_run_status.setText("正在随机抽样并执行严格因果盲测...")
        if cfg.enable_smart_exit:
            sub_tags = [
                lbl
                for on, lbl in (
                    (cfg.enable_adaptive_tp, "自适应TP"),
                    (cfg.enable_breakeven, "保本"),
                    (cfg.enable_trailing_tp, "ATR追踪"),
                )
                if on
            ]
            exit_desc = f"智能({'+'.join(sub_tags) if sub_tags else '纯策略'})"
        else:
            exit_desc = f"手动(SL={cfg.manual_sl_pct:g}%/TP={cfg.manual_tp_pct:g}%)"
        lev_desc = (
            f"智能动态≤{cfg.leverage}x" if cfg.leverage_mode == "dynamic" else f"固定{cfg.leverage}x"
        )
        el_ok, _, el_msg = evaluate_batch_quality(cfg)
        mode_tag = "自动随机填参" if auto_randomized else "手动参数"
        tmode_lbl = get_trading_mode(run_mode).short_label
        self._append_log(
            f"开始盲测 [{mode_tag} · {tmode_lbl}] | 代数={gid} | 币池={pool_mode} | 区间={first_m}~{last_m} | 抽币={cfg.coin_count}×{cfg.segments_per_coin}段 | "
            f"T后={cfg.forward_hours:g}h | 风险={cfg.risk_pct:g}% | 杠杆={lev_desc} | 止盈={exit_desc} | Seed={cfg.seed}"
        )
        if not el_ok:
            self._append_log(f"[防污染隔离] {el_msg}")
        QThreadPool.globalInstance().start(_BlindRunJob(cfg, self._cancel_event, self._bridge))

    def cancel(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.lbl_run_status.setText("正在中断盲测任务...")
            self._append_log("已请求取消当前随机盲测。")

    def _on_progress(self, done: int, total: int, message: str) -> None:
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(min(done, total))
        self.progress.setFormat(f"{done} / {total}")
        self.lbl_run_status.setText(message)
        now = time.monotonic()
        if done <= 0 or done >= total or total <= 30 or (now - self._last_progress_log_ts) >= 0.15:
            self._last_progress_log_ts = now
            self._append_log(message)

    def _set_run_buttons_enabled(self, enabled: bool) -> None:
        self.start_button.setEnabled(enabled)
        self.btn_auto_backtest.setEnabled(enabled)
        self.btn_auto_fill.setEnabled(enabled)
        self.cancel_button.setEnabled(not enabled)

    def _on_run_done(self, payload: dict[str, Any]) -> None:
        self._running = False
        self._auto_random_in_progress = False
        self._last_auto_filled = False
        self._set_run_buttons_enabled(True)
        s = payload.get("summary", {})
        end_eq = s.get("end_equity_usdt")
        eq_hint = f" | 100U→{end_eq:.2f}U" if isinstance(end_eq, (int, float)) else ""
        self.lbl_run_status.setText(
            f"完成：抽 {s.get('coins_sampled', 0)} 币 / {s.get('total_cases', 0)} 段 | "
            f"成交 {s.get('traded_cases', 0)} 笔 | 胜率 {s.get('win_rate', 0):.0%} | 平均 {s.get('avg_r', 0):+.2f}R{eq_hint}"
        )
        if payload.get("evolution_eligible", True):
            self._append_log("=== 随机盲测完成，已按有效样本汇入「策略分析 → 策略升级数据采集中心」===")
        else:
            self._append_log(f"=== 随机盲测完成（已自动隔离为对照实验：{payload.get('quality_reason_cn', '')}）===")
        self.reload_batches(select_batch_id=payload.get("batch_id"))
        self._hub_mtime_sig = self._hub_files_sig()

    def _on_run_failed(self, err: str) -> None:
        self._running = False
        self._auto_random_in_progress = False
        self._set_run_buttons_enabled(True)
        self.progress.setValue(0)
        self.form_error.setText(f"运行失败：{err}")
        self.lbl_run_status.setText("盲测失败")
        self._append_log(f"[错误] {err}")

    def _on_run_cancelled(self) -> None:
        self._running = False
        self._auto_random_in_progress = False
        self._set_run_buttons_enabled(True)
        self.progress.setValue(0)
        self.lbl_run_status.setText("已取消")
        self._append_log("已取消随机盲测。")

    # ---------- Batch Display, Management & Table Rendering ----------

    def toggle_current_batch_eligible(self) -> None:
        bid = str(self.batches.currentData() or "")
        if not bid:
            return
        cur = next((b for b in self._batches_cache if str(b.get("batch_id") or "") == bid), None)
        if cur is None:
            return
        new_val = not bool(cur.get("evolution_eligible", True))
        if EvolutionHub(self._hub_dir).set_batch_evolution_eligible(bid, new_val):
            self._append_log(f"[样本管理] {bid} -> {'已恢复记入策略进化库' if new_val else '已屏蔽为仅实验对照'}")
            self.reload_batches(select_batch_id=bid)
            self._hub_mtime_sig = self._hub_files_sig()

    def delete_current_batch(self, *, skip_confirm: bool = False) -> bool:
        bid = str(self.batches.currentData() or "")
        if not bid:
            return False
        if not skip_confirm:
            ans = QMessageBox.question(
                self,
                "确认移除回测批次",
                f"确定彻底移除批次「{bid}」吗？\n（通常用于清理 0.5h 截断等失真对照批次；此操作仅移除该批次结果）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return False
        ok = EvolutionHub(self._hub_dir).delete_batch(bid)
        if ok:
            self._append_log(f"[样本管理] 已删除回测批次 {bid}")
            self.reload_batches()
            self._hub_mtime_sig = self._hub_files_sig()
        return ok

    def reload_batches(self, select_batch_id: str | None = None) -> None:
        hub = EvolutionHub(self._hub_dir)
        self._status_map = hub.get_item_upgrade_status()
        self._batches_cache = hub.load_batches()
        self.batches.blockSignals(True)
        self.batches.clear()
        for b in self._batches_cache:
            bid = str(b.get("batch_id") or "")
            _, badge = hub.batch_status(bid, self._status_map)
            s = b.get("summary", {})
            exit_badge = self._format_exit_badge(b, long_form=False)
            auto_tag = "自动" if b.get("auto_randomized") else "手动"
            tmode_lbl = str(
                b.get("trading_mode_label")
                or get_trading_mode(b.get("trading_mode")).short_label
            )
            fwd_txt = f"{b['forward_hours']:g}h" if b.get("forward_hours") else ""
            label = (
                f"[{badge}] [{auto_tag}·{tmode_lbl}] {bid} · {b.get('generation_id')} · {exit_badge}"
                + (f" · {fwd_txt}" if fwd_txt else "")
                + f" · {s.get('coins_sampled', 0)}币/{s.get('total_cases', 0)}段 · "
                f"胜率{s.get('win_rate', 0):.0%} · {s.get('avg_r', 0):+.2f}R"
            )
            self.batches.addItem(label, bid)
        self.batches.blockSignals(False)

        if not self._batches_cache:
            self._current_cases = []
            self._current_batch_status = ("UNCOLLECTED", "未收集")
            if hasattr(self, "lbl_batch_upgrade_status"):
                self.lbl_batch_upgrade_status.setVisible(False)
            self.btn_toggle_eligible.setEnabled(False)
            self.btn_delete_batch.setEnabled(False)
            self.kv_perf[1].setText("—")
            self.kv_mainstream[1].setText("—")
            self.kv_equity[1].setText("—")
            self.kv_unit1u[1].setText("—")
            self.kv_exit[1].setText("—")
            self.summary.setText("尚无随机盲测记录。点击「⚡ 自动历史回溯」或设定参数后开始。")
            self._fill_table()
            return

        self.btn_toggle_eligible.setEnabled(True)
        self.btn_delete_batch.setEnabled(True)
        idx = 0
        if select_batch_id:
            found = self.batches.findData(select_batch_id)
            if found >= 0:
                idx = found
        self.batches.setCurrentIndex(idx)
        self._on_batch_selected(idx)

    @staticmethod
    def _compute_batch_capital_fallback(batch_dict: dict[str, Any], cases: list[dict[str, Any]]) -> dict[str, float]:
        s = batch_dict.get("summary", {}) or {}
        traded = [c for c in cases if c.get("final_decision") in {"LONG", "SHORT"}]
        start_eq = float(s.get("start_equity_usdt") or 100.0)
        if "end_equity_usdt" in s and "max_drawdown_pct" in s:
            end_eq = float(s["end_equity_usdt"])
            ret_pct = float(s.get("total_return_pct", 0.0) or 0.0)
            dd_pct = float(s.get("max_drawdown_pct", 0.0) or 0.0)
            pf = float(s.get("profit_factor", 0.0) or 0.0)
        else:
            eq = start_eq
            peak = eq
            dd_pct = 0.0
            gp = 0.0
            gl = 0.0
            for c in sorted(traded, key=lambda x: int(x.get("cut_ts_ms", 0) or 0)):
                p = float(c.get("net_pnl_usdt", 0.0) or 0.0)
                eq += p
                if p >= 0:
                    gp += p
                else:
                    gl += abs(p)
                peak = max(peak, eq)
                if peak > 0:
                    dd_pct = max(dd_pct, (peak - eq) / peak * 100.0)
            end_eq = round(eq, 2)
            ret_pct = round((end_eq - start_eq) / start_eq * 100.0, 2)
            pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)

        if "unit_1u_traded_end" in s and "unit_1u_all_end" in s:
            u_all_start = int(s["unit_1u_all_start"])
            u_all_end = float(s["unit_1u_all_end"])
            u_tr_start = int(s["unit_1u_traded_start"])
            u_tr_end = float(s["unit_1u_traded_end"])
            u_avg = float(s.get("unit_1u_per_trade_avg", 1.0) or 1.0)
        else:
            u_vals = [
                float(
                    c["unit_1u_end"]
                    if "unit_1u_end" in c
                    else (max(0.0, 1.0 + float(c.get("net_r", 0.0) or 0.0)) if c.get("final_decision") in {"LONG", "SHORT"} else 1.0)
                )
                for c in cases
            ]
            u_tr_vals = [
                float(
                    c["unit_1u_end"]
                    if "unit_1u_end" in c
                    else max(0.0, 1.0 + float(c.get("net_r", 0.0) or 0.0))
                )
                for c in traded
            ]
            u_all_start = len(cases)
            u_all_end = round(sum(u_vals), 2)
            u_tr_start = len(traded)
            u_tr_end = round(sum(u_tr_vals), 2)
            u_avg = round(u_tr_end / u_tr_start, 3) if u_tr_start > 0 else 1.0
        return {
            "start_eq": start_eq,
            "end_eq": end_eq,
            "ret_pct": ret_pct,
            "dd_pct": round(dd_pct, 2),
            "pf": pf,
            "u_all_start": u_all_start,
            "u_all_end": u_all_end,
            "u_all_delta": round(u_all_end - u_all_start, 2),
            "u_tr_start": u_tr_start,
            "u_tr_end": u_tr_end,
            "u_avg": u_avg,
        }

    def _on_batch_selected(self, index: int) -> None:
        if not (0 <= index < len(self._batches_cache)):
            return
        b = self._batches_cache[index]
        bid = str(b.get("batch_id") or "")
        hub = EvolutionHub(self._hub_dir)
        if not self._status_map:
            self._status_map = hub.get_item_upgrade_status()
        state, badge = hub.batch_status(bid, self._status_map)
        self._current_batch_status = (state, badge)
        light = is_light_theme()
        is_elig = bool(b.get("evolution_eligible", True))
        self.btn_toggle_eligible.setText("屏蔽升级" if is_elig else "恢复升级")

        if state == "EXPERIMENTAL":
            c_hex = "#b45309" if light else "#f3c168"
            self.lbl_batch_upgrade_status.setStyleSheet(f"color: {c_hex}; font-weight: 700;")
            self.lbl_batch_upgrade_status.setText(
                f"{badge} · {b.get('quality_reason_cn') or '此批次已隔离，不计入策略升级统计（可点击上方「恢复升级」或「移除此批次」）'}"
            )
            self.lbl_batch_upgrade_status.setVisible(True)
        elif state == "UPGRADED":
            meta = self._status_map.get("batches", {}).get(bid, {})
            arch_t = f" · 归档时间 {meta.get('archived_at')}" if meta.get("archived_at") else ""
            c_hex = "#059669" if light else "#3bd198"
            self.lbl_batch_upgrade_status.setStyleSheet(f"color: {c_hex}; font-weight: 700;")
            self.lbl_batch_upgrade_status.setText(
                f"{badge} · 该批次盲测与智能止盈/杠杆数据已收集并完成升级系统改进处理{arch_t}"
            )
            self.lbl_batch_upgrade_status.setVisible(True)
        else:
            c_hex = "#2563eb" if light else "#38bdf8"
            self.lbl_batch_upgrade_status.setStyleSheet(f"color: {c_hex}; font-weight: 600;")
            self.lbl_batch_upgrade_status.setText(
                f"{badge} · 已自动收集至「策略分析 → 策略升级数据采集中心」，等待点击「一键采集升级」改进系统"
            )
            self.lbl_batch_upgrade_status.setVisible(True)

        s = b.get("summary", {})
        mods = b.get("module_counts", {})
        self._current_cases = list(b.get("cases", []))
        cap = self._compute_batch_capital_fallback(b, self._current_cases)

        wr = float(s.get("win_rate", 0.0))
        avg_r = float(s.get("avg_r", 0.0))
        ms_r = float(s.get("mainstream_avg_r", 0.0))
        self.kv_perf[1].setText(f"{wr:.0%} / {avg_r:+.2f}R")
        self.kv_mainstream[1].setText(f"{ms_r:+.2f}R")
        self.kv_equity[1].setText(
            f"{cap['start_eq']:.0f}→{cap['end_eq']:.1f}U ({cap['ret_pct']:+.1f}%)"
        )
        self.kv_unit1u[1].setText(
            f"单笔均 {cap['u_avg']:.2f}U | 全切点 {cap['u_all_start']}→{cap['u_all_end']:.1f}U"
        )

        mod_str = " | ".join(
            f"{_MODULE_SHORT_CN.get(k, k)}:{mods.get(k, 0)}"
            for k in ("MATCHED", "DYNAMIC_SELECTOR", "STRATEGY_LOGIC", "EXIT_AND_TRAIL", "SELECTOR_THRESHOLD")
            if mods.get(k, 0) > 0
        )
        exit_badge = self._format_exit_badge(b, long_form=True)
        short_exit = self._format_exit_badge(b, long_form=False)
        vc = s.get("smart_exit_verdicts", {}) or {}
        saved_n = int(vc.get("SMART_SAVED_PROFIT", 0) or 0) + int(vc.get("SMART_TP_HIT", 0) or 0)
        mfe_cap = float(s.get("avg_mfe_capture_ratio", 0.0) or 0.0)
        self.kv_exit[1].setText(
            f"{short_exit} · 锁盈{saved_n}例" if b.get("enable_smart_exit", True) else f"{short_exit} · 捕获{mfe_cap:.0%}"
        )
        lev_m = str(b.get("leverage_mode") or s.get("leverage_mode") or "dynamic")
        max_l = int(b.get("max_leverage") or s.get("max_leverage") or 3)
        avg_l = float(s.get("avg_used_leverage") or max_l)
        liq_n = int(s.get("liq_count", 0) or 0)
        lev_summary = (
            f"智能动态(上限{max_l}x/均{avg_l:.1f}x/强平{liq_n})"
            if lev_m == "dynamic"
            else f"固定({max_l}x/强平{liq_n})"
        )
        ps = b.get("params_snapshot") or {}
        auto_lbl = "自动随机填参" if (b.get("auto_randomized") or ps.get("auto_randomized")) else "手动参数"
        tmode_lbl = str(
            b.get("trading_mode_label")
            or ps.get("trading_mode_label")
            or get_trading_mode(b.get("trading_mode") or ps.get("trading_mode")).short_label
        )
        fwd_val = b.get("forward_hours") or ps.get("forward_hours") or "—"
        risk_val = b.get("risk_pct") or ps.get("risk_pct") or "—"
        range_txt = (
            f"{ps.get('first_month', '—')}~{ps.get('last_month', '—')}"
            if ps.get("first_month")
            else "本地历史区间"
        )
        self.summary.setText(
            f"批次 {bid} | 状态 {badge} | 参数记录 [{auto_lbl}·{tmode_lbl}] {range_txt} · {b.get('pool_mode')} · T后 {fwd_val}h · 风险 {risk_val}% · {lev_summary} · 种子 {b.get('seed')}\n"
            f"直观资金账本：模拟 100U 账户 → {cap['end_eq']:.2f}U ({cap['ret_pct']:+.2f}%, 最大回撤 {cap['dd_pct']:.2f}%, 盈亏比 {cap['pf']:.2f}) | "
            f"每切点 1U 试投：全 {cap['u_all_start']}U → {cap['u_all_end']:.2f}U ({cap['u_all_delta']:+.2f}U)，出手 {cap['u_tr_start']} 笔每 1U 变 {cap['u_avg']:.3f}U\n"
            f"量化明细：代数 {b.get('generation_id')} | 止盈 {exit_badge} | 抽 {s.get('coins_sampled', 0)} 币 {s.get('total_cases', 0)} 切点 · 成交 {s.get('traded_cases', 0)} 笔 · 胜率 {wr:.0%} · 均R {avg_r:+.2f}R · 主力均R {ms_r:+.2f}R · 归因 {mod_str or '无异常'}"
        )
        self._fill_table()

    def _fill_table(self) -> None:
        pred = CASE_FILTERS.get(self.show_filter.currentText())
        shown = [c for c in self._current_cases if pred is None or pred(c)]
        self._visible_cases = shown

        st_state, st_badge = self._current_batch_status
        light = is_light_theme()
        green_c = QColor("#059669" if light else "#3bd198")
        red_c = QColor("#dc2626" if light else "#f06565")
        amber_c = QColor("#b45309" if light else "#f3c168")
        blue_c = QColor("#2563eb" if light else "#38bdf8")

        self.table.setSortingEnabled(False)
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(shown))
            for r, c in enumerate(shown):
                dec = str(c.get("final_decision", "NO_TRADE"))
                net_r = float(c.get("net_r", 0.0) or 0.0)
                pnl = float(c.get("net_pnl_usdt", 0.0) or 0.0)
                mfe_r = float(c.get("trade_mfe_r", 0.0) or 0.0)
                act_chg = float(c.get("actual_change_pct", 0.0) or 0.0)
                mod = str(c.get("upgrade_module", "MATCHED"))
                se_v = str(c.get("smart_exit_verdict") or "NO_TRADE")
                se_lbl = SMART_EXIT_VERDICT_LABELS.get(se_v, se_v)
                se_tag = f"{c.get('exit_mode', 'SMART_ADAPTIVE')} · {se_lbl}" if dec in {"LONG", "SHORT"} else "—"
                pred_str = f"{fmt_regime(str(c.get('regime_at_t', '')))} · {fmt_side(str(c.get('predicted_direction', '')))} ({c.get('predicted_change_pct', 0):+.1f}%)"
                strat_str = f"{c.get('lead_strategy_id') or '-'} (切{c.get('dynamic_switches', 0)}次)"
                dec_str = f"{fmt_side(dec)} ({fmt_exit_reason(str(c.get('exit_reason', '')))})" if dec in {"LONG", "SHORT"} else "NO_TRADE (观望)"
                truth_str = f"{act_chg:+.2f}% (↑{c.get('actual_max_up_pct', 0):.1f}%/↓{c.get('actual_max_down_pct', 0):.1f}%)"
                u1_end = float(
                    c["unit_1u_end"]
                    if "unit_1u_end" in c
                    else (max(0.0, 1.0 + net_r) if dec in {"LONG", "SHORT"} else 1.0)
                )
                u1_str = f"1.00→{u1_end:.2f}U" if dec in {"LONG", "SHORT"} else "1.00U(观望)"

                cells = (
                    SortItem(f"{c.get('symbol')} ({c.get('tier_cn')})", str(c.get("symbol"))),
                    SortItem(str(c.get("cut_time_utc")), int(c.get("cut_ts_ms", 0) or 0)),
                    SortItem(pred_str, float(c.get("predicted_change_pct", 0.0) or 0.0)),
                    SortItem(strat_str, int(c.get("dynamic_switches", 0) or 0)),
                    SortItem(dec_str, dec),
                    SortItem(se_tag, se_v),
                    SortItem(truth_str, act_chg),
                    SortItem(f"+{mfe_r:.2f}R" if dec in {"LONG", "SHORT"} else "—", mfe_r),
                    SortItem(f"{pnl:+.2f}" if dec in {"LONG", "SHORT"} else "—", pnl if dec in {"LONG", "SHORT"} else -999.0),
                    SortItem(f"{net_r:+.2f}R" if dec in {"LONG", "SHORT"} else "—", net_r if dec in {"LONG", "SHORT"} else -999.0),
                    SortItem(f"{_MODULE_SHORT_CN.get(mod, mod)} · {c.get('diagnosis_cn', '')}", mod),
                    SortItem(st_badge, st_state),
                    SortItem(u1_str, u1_end),
                )
                for col, item in enumerate(cells):
                    item.setToolTip(item.text())
                    if col == 5 and se_v in {"SMART_SAVED_PROFIT", "SMART_TP_HIT"}:
                        item.setForeground(green_c)
                    elif col == 5 and se_v in {"SMART_TOO_TIGHT", "SMART_GIVEBACK_LATE"}:
                        item.setForeground(amber_c)
                    elif col in (8, 9, 12) and dec in {"LONG", "SHORT"}:
                        item.setForeground(green_c if net_r >= 0 else red_c)
                    elif col == 6:
                        item.setForeground(green_c if act_chg >= 0 else red_c)
                    elif col == 10:
                        item.setForeground(green_c if mod == "MATCHED" else amber_c)
                    elif col == 11:
                        st_c = green_c if st_state == "UPGRADED" else (amber_c if st_state == "EXPERIMENTAL" else blue_c)
                        item.setForeground(st_c)
                    self.table.setItem(r, col, item)
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.setSortingEnabled(True)
        self.count_label.setText(f"显示 {len(shown)} / {len(self._current_cases)} 条")

    def _on_case_row_selected(self, row: int, _col: int, _pr: int, _pc: int) -> None:
        if not (0 <= row < len(self._visible_cases)):
            return
        c = self._visible_cases[row]
        trace = " -> ".join(c.get("switch_trace") or [])
        se_v = str(c.get("smart_exit_verdict") or "NO_TRADE")
        lv = str(c.get("leverage_verdict") or "NO_TRADE")
        lmode_cn = "智能动态" if str(c.get("leverage_mode") or "dynamic") == "dynamic" else "固定"
        lev_info = f"{lmode_cn} {c.get('used_leverage', 3)}x (上限{c.get('max_leverage', 3)}x) | 评价={SMART_LEVERAGE_VERDICT_LABELS.get(lv, lv)}"
        if c.get("leverage_reason_cn"):
            lev_info += f" · {c.get('leverage_reason_cn')}"
        self.case_detail.setPlainText(
            f"[{c.get('symbol')} · {c.get('tier_cn')}] 切点={c.get('cut_time_utc')} | "
            f"T预测={fmt_side(str(c.get('predicted_direction', '')))} {c.get('predicted_change_pct', 0):+.2f}% (置信 {c.get('predicted_confidence', 0):.0f}%) | "
            f"T后真实={c.get('actual_change_pct', 0):+.2f}% (最高+{c.get('actual_max_up_pct', 0):.2f}% / 最低-{c.get('actual_max_down_pct', 0):.2f}%)\n"
            f"执行：决定={fmt_side(str(c.get('final_decision', '')))} 入场={c.get('entry_price')} 止损={c.get('stop_price')} 止盈={c.get('tp_price')} 平仓={c.get('exit_price')} ({fmt_exit_reason(str(c.get('exit_reason', '')))})\n"
            f"杠杆系统：{lev_info}\n"
            f"止盈系统：{c.get('exit_mode', 'SMART_ADAPTIVE')} | 判例={SMART_EXIT_VERDICT_LABELS.get(se_v, se_v)} | MFE捕获={float(c.get('mfe_capture_ratio', 0.0) or 0.0):.0%} | 动态轨迹：{trace}\n"
            f"诊断归因 [{fmt_upgrade_module(str(c.get('upgrade_module', '')))}]：{c.get('diagnosis_cn')}"
        )

    def _open_hub_dir(self) -> None:
        hub = EvolutionHub(self._hub_dir)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(hub.hub_dir)))
