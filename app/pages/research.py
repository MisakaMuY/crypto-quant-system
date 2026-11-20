"""Clean v2 Executable Strategy Library showing real implemented strategies and live active status."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.pages.auto_trader import DARK_STYLE
from strategies_v2.base import StrategyV2
from strategies_v2.registry import ALL_STRATEGIES_V2, fast_strategies_v2
from trader.config import DEFAULT_SETTINGS_PATH, TraderSettings

REGIME_LABELS: dict[str, str] = {
    "TREND": "趋势",
    "RANGE": "震荡",
    "SQUEEZE": "压缩突破",
    "TRANSITION": "过渡",
    "CROWDED_FUNDING": "极端费率",
}


class ResearchPage(QWidget):
    """Displays all 31 real executable v2 strategies, their categories, logic, and live active status."""

    def __init__(self, settings_path: Path = DEFAULT_SETTINGS_PATH) -> None:
        super().__init__()
        self.setObjectName("AutoTrader")
        self.setStyleSheet(DARK_STYLE)
        self.settings_path = settings_path
        self._fast_ids = {s.meta.strategy_id for s in fast_strategies_v2()}
        self._visible_strategies: list[StrategyV2] = []
        self._build_ui()
        self.reload()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reload()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # ---- Top Summary Bar ----
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        tl = QHBoxLayout(top_bar)
        tl.setContentsMargins(16, 12, 16, 12)
        tl.setSpacing(20)

        self.kv_total = self._metric("已实装策略", f"{len(ALL_STRATEGIES_V2)} 个")
        self.kv_adaptive = self._metric("智能择策实时池", f"{len(self._fast_ids)} 个 (5m)")
        self.kv_mode = self._metric("当前交易模式", "—")
        self.kv_active = self._metric("当前启用数量", "—")
        for box, _ in (self.kv_total, self.kv_adaptive, self.kv_mode, self.kv_active):
            tl.addWidget(box)

        tl.addStretch(1)

        btn_refresh = QPushButton("刷新运行状态")
        btn_refresh.clicked.connect(self.reload)
        tl.addWidget(btn_refresh)
        root.addWidget(top_bar)

        # ---- Filter Bar ----
        filter_bar = QFrame()
        filter_bar.setObjectName("TopBar")
        fl = QHBoxLayout(filter_bar)
        fl.setContentsMargins(12, 8, 12, 8)
        fl.setSpacing(10)

        fl.addWidget(QLabel("类别"))
        self.cb_family = QComboBox()
        self.cb_family.addItem("全部类别", "ALL")
        seen_families: list[str] = []
        for s in ALL_STRATEGIES_V2.values():
            if s.meta.family not in seen_families:
                seen_families.append(s.meta.family)
                self.cb_family.addItem(s.meta.family, s.meta.family)
        self.cb_family.currentIndexChanged.connect(self._apply_filters)
        fl.addWidget(self.cb_family)

        fl.addWidget(QLabel("状态"))
        self.cb_status = QComboBox()
        self.cb_status.addItem("全部状态", "ALL")
        self.cb_status.addItem("当前已启用", "ACTIVE")
        self.cb_status.addItem("未在当前模式启用", "STANDBY")
        self.cb_status.currentIndexChanged.connect(self._apply_filters)
        fl.addWidget(self.cb_status)

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索策略编号、名称或适用行情...")
        self.ed_search.textChanged.connect(self._apply_filters)
        fl.addWidget(self.ed_search, 1)

        self.lbl_count = QLabel("")
        self.lbl_count.setObjectName("MetricKey")
        fl.addWidget(self.lbl_count)
        root.addWidget(filter_bar)

        # ---- Strategy Table + Detail Inspector ----
        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(8)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["策略编号", "策略名称", "策略类别", "适用行情", "周期 / 最少K线", "代码模块", "当前应用状态"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.currentCellChanged.connect(self._on_row_selected)
        split.addWidget(self.table)

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(130)
        self.details.setPlaceholderText("点击上方任意策略查看完整逻辑说明与当前启用状态。")
        split.addWidget(self.details)

        split.setSizes([460, 170])
        root.addWidget(split, 1)

    @staticmethod
    def _metric(title: str, initial: str) -> tuple[QWidget, QLabel]:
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

    def _strategy_status(self, strat: StrategyV2, settings: TraderSettings) -> tuple[bool, str]:
        sid = strat.meta.strategy_id
        if settings.selection_mode == "adaptive":
            if sid in self._fast_ids:
                return True, f"✓ 智能择策运行中（自动选 Top-{settings.adaptive_top_k}）"
            return False, "已实装 · 经典模式可勾选"
        if sid in settings.enabled_strategies:
            return True, "✓ 经典模式已启用"
        if sid in self._fast_ids:
            return False, "已实装 · 切至智能择策可用"
        return False, "已实装 · 未勾选"

    def reload(self) -> None:
        try:
            self._settings = TraderSettings.load(self.settings_path)
        except Exception:  # noqa: BLE001
            self._settings = TraderSettings()

        if self._settings.selection_mode == "adaptive":
            self.kv_mode[1].setText(f"智能择策 (Top-{self._settings.adaptive_top_k})")
            active_cnt = len(self._fast_ids)
        else:
            self.kv_mode[1].setText("经典手动勾选")
            active_cnt = sum(1 for sid in ALL_STRATEGIES_V2 if sid in self._settings.enabled_strategies)
        self.kv_active[1].setText(f"{active_cnt} / {len(ALL_STRATEGIES_V2)}")
        self._apply_filters()

    def _apply_filters(self) -> None:
        fam = self.cb_family.currentData()
        st_filter = self.cb_status.currentData()
        kw = self.ed_search.text().strip().lower()

        filtered: list[tuple[StrategyV2, bool, str]] = []
        for strat in ALL_STRATEGIES_V2.values():
            m = strat.meta
            is_active, status_txt = self._strategy_status(strat, self._settings)
            if fam != "ALL" and m.family != fam:
                continue
            if st_filter == "ACTIVE" and not is_active:
                continue
            if st_filter == "STANDBY" and is_active:
                continue
            regimes_cn = " / ".join(REGIME_LABELS.get(r, r) for r in m.preferred_regimes)
            if kw:
                haystack = f"{m.strategy_id} {m.catalog_ref} {m.name} {m.family} {regimes_cn} {m.description}".lower()
                if kw not in haystack:
                    continue
            filtered.append((strat, is_active, status_txt))

        self._visible_strategies = [item[0] for item in filtered]
        self.lbl_count.setText(f"显示 {len(filtered)} / {len(ALL_STRATEGIES_V2)} 个实装策略")

        self.table.setRowCount(len(filtered))
        for r, (strat, is_active, status_txt) in enumerate(filtered):
            m = strat.meta
            regimes_cn = " / ".join(REGIME_LABELS.get(rg, rg) for rg in m.preferred_regimes)
            mod_name = type(strat).__module__
            vals = [
                m.strategy_id,
                m.name,
                m.family,
                regimes_cn,
                f"{m.timeframe} / {m.min_bars} 根",
                mod_name,
                status_txt,
            ]
            for c, txt in enumerate(vals):
                item = QTableWidgetItem(txt)
                if c == 6:
                    item.setForeground(QColor("#3bd198" if is_active else "#d4a94e"))
                self.table.setItem(r, c, item)

        if filtered:
            self.table.selectRow(0)
            self._show_details(0)
        else:
            self.details.setPlainText("当前筛选条件下没有匹配的策略。")

    def _on_row_selected(self, row: int, _col: int, _prev_row: int, _prev_col: int) -> None:
        self._show_details(row)

    def _show_details(self, row: int) -> None:
        if not (0 <= row < len(self._visible_strategies)):
            return
        strat = self._visible_strategies[row]
        m = strat.meta
        is_active, status_txt = self._strategy_status(strat, self._settings)
        regimes_cn = "、".join(f"{REGIME_LABELS.get(rg, rg)} ({rg})" for rg in m.preferred_regimes)
        cls = type(strat)
        self.details.setPlainText(
            f"策略编号：{m.strategy_id}（原目录参考：{m.catalog_ref}）\n"
            f"策略名称：{m.name}\n"
            f"所属类别：{m.family}\n"
            f"适用行情：{regimes_cn}\n"
            f"运行周期：{m.timeframe}  |  最少所需K线：{m.min_bars} 根\n"
            f"实现位置：{cls.__module__}.{cls.__name__}\n"
            f"当前状态：{status_txt}\n"
            f"策略说明：{m.description or '已接入 v2 统一策略引擎，可在自动交易与智能择策中实时评估。'}\n"
            + (
                "提示：在「自动交易」页启用「智能择策」时，系统会自动对每个币种滚动实证打分并择优选用本策略。"
                if m.strategy_id in self._fast_ids
                else "提示：本策略需要较长历史窗口或 15m 周期，可在「自动交易」页切到「经典手动勾选」启用。"
            )
        )
