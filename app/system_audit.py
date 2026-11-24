"""系统综合运行体检、漏洞审计与综合调整历史弹窗（双击品牌图标唤起）。"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app import APP_NAME
from app.antigravity_bridge import launch_or_focus_antigravity
from app.branding import app_icon
from app.dialogs import show_notice
from app.expandable import attach_expand_button
from app.theme import is_light_theme
from app.ui_settings import load_ui_settings
from trader.system_audit import (
    build_audit_ai_brief,
    ensure_baseline_adjustments,
    load_adjustment_history,
    record_adjustment_entry,
    run_system_health_audit,
)


def _apply_win11_round(widget: QWidget) -> None:
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        dwmapi = ctypes.windll.dwmapi
        dark = ctypes.c_int(0 if is_light_theme() else 1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        round_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref))
    except Exception:  # noqa: BLE001
        pass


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
    tbl.verticalHeader().setDefaultSectionSize(34)
    tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    tbl.setAlternatingRowColors(True)
    tbl.horizontalHeader().setResizeContentsPrecision(25)
    tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    tbl.horizontalHeader().setStretchLastSection(True)
    return tbl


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


class SystemAuditDialog(QDialog):
    """Frameless, maximizable System Health Audit & Adjustment History console."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        initial_tab: int = 0,
        hub_dir: Path | None = None,
        db_path: Path | None = None,
        settings_path: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsDialog")
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.setMinimumSize(920, 660)
        self.resize(1120, 820)
        self._hub_dir = hub_dir
        self._db_path = db_path
        self._settings_path = settings_path
        self._initial_tab = initial_tab
        self._drag_pos: QPoint | None = None
        self._dwm_applied = False
        self._audit: dict[str, Any] = {}
        self._history: list[dict[str, Any]] = []

        self._build_ui()
        ensure_baseline_adjustments(hub_dir=self._hub_dir, db_path=self._db_path, settings_path=self._settings_path)
        self.refresh_all()
        if 0 <= self._initial_tab < self.audit_tabs.count():
            self.audit_tabs.setCurrentIndex(self._initial_tab)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            _apply_win11_round(self)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Header ----
        header = QFrame(self)
        header.setObjectName("SettingsHeader")
        header.setFixedHeight(44)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(14, 0, 8, 0)
        hl.setSpacing(8)

        ico = QLabel(header)
        ico.setPixmap(app_icon().pixmap(18, 18))
        hl.addWidget(ico)

        lbl_title = QLabel(f"{APP_NAME} · 系统综合运行体检与漏洞审计中心", header)
        lbl_title.setStyleSheet("font-size: 13px; font-weight: 700;")
        hl.addWidget(lbl_title)
        hl.addStretch(1)

        self.btn_max = QToolButton(header)
        self.btn_max.setObjectName("WinBtn")
        self.btn_max.setText("□")
        self.btn_max.setToolTip("最大化")
        self.btn_max.setFixedSize(32, 32)
        self.btn_max.clicked.connect(self.toggle_maximize)
        hl.addWidget(self.btn_max)

        btn_x = QToolButton(header)
        btn_x.setObjectName("WinCloseBtn")
        btn_x.setText("✕")
        btn_x.setToolTip("关闭")
        btn_x.setFixedSize(32, 32)
        btn_x.clicked.connect(self.accept)
        hl.addWidget(btn_x)
        root.addWidget(header)

        # ---- Body ----
        body = QWidget(self)
        bl = QVBoxLayout(body)
        bl.setContentsMargins(16, 12, 16, 12)
        bl.setSpacing(10)

        # Top KPI & Actions Bar
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        tl = QVBoxLayout(top_bar)
        tl.setContentsMargins(14, 10, 14, 10)
        tl.setSpacing(8)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(16)
        self.kv_score = _metric_tile("综合健康评分", "—")
        self.kv_gen = _metric_tile("当前激活代数", "—")
        self.kv_issues = _metric_tile("检出高/中危项", "0 / 0")
        self.kv_okx = _metric_tile("欧易胜率 / 净盈亏", "—")
        self.kv_bt = _metric_tile("盲测均R / 成交率", "—")
        for box, _ in (self.kv_score, self.kv_gen, self.kv_issues, self.kv_okx, self.kv_bt):
            kpi_row.addWidget(box)
        kpi_row.addStretch(1)
        tl.addLayout(kpi_row)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.lbl_audit_status = QLabel("已就绪：支持实时体检扫描、调整记录归档及一键唤起 Antigravity 深度排查。")
        self.lbl_audit_status.setObjectName("Muted")
        self.lbl_audit_status.setWordWrap(True)
        act_row.addWidget(self.lbl_audit_status, 1)

        self.btn_rescan = QPushButton("重新扫描体检")
        self.btn_rescan.setObjectName("SecondaryButton")
        self.btn_rescan.clicked.connect(self.refresh_all)
        act_row.addWidget(self.btn_rescan)

        self.btn_save_snapshot = QPushButton("归档本次体检快照")
        self.btn_save_snapshot.setObjectName("SecondaryButton")
        self.btn_save_snapshot.clicked.connect(self.save_audit_snapshot)
        act_row.addWidget(self.btn_save_snapshot)

        self.btn_summon_audit = QPushButton("生成简报 · 唤起 Antigravity 深度分析")
        self.btn_summon_audit.setStyleSheet(
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1d4ed8, stop:1 #7c3aed); "
            "color: #ffffff; border: 1px solid #8b5cf6; border-radius: 8px; padding: 7px 14px; font-weight: 700;"
        )
        self.btn_summon_audit.clicked.connect(self.summon_antigravity_audit)
        act_row.addWidget(self.btn_summon_audit)
        tl.addLayout(act_row)
        bl.addWidget(top_bar)

        # ---- Tabs (pure text) ----
        self.audit_tabs = QTabWidget()

        # Tab 0: Health Audit & Findings (scrollable to prevent row vertical clipping on smaller viewports)
        w_aud = QWidget()
        la = QVBoxLayout(w_aud)
        la.setContentsMargins(10, 10, 10, 10)
        la.setSpacing(8)

        la.addWidget(QLabel("自动检出漏洞与优化建议（按风险级别排序）"))
        self.tbl_findings = _make_readonly_table(["风险等级", "所属模块", "问题/现象", "量化证据", "优化建议"])
        self.tbl_findings.setMinimumHeight(200)
        attach_expand_button(self.tbl_findings, title="系统漏洞与风险排查清单", corner_inset=(12, 4))
        la.addWidget(self.tbl_findings, 2)

        la.addWidget(QLabel("欧易已平仓按实际持仓时长分段表现（定位短线盈利黄金段与亏损漏损点）"))
        self.tbl_duration_buckets = _make_readonly_table(["持仓时长区间", "交易笔数", "胜率", "净盈亏 (U)", "累计手续费 (U)", "诊断结论"])
        self.tbl_duration_buckets.setMinimumHeight(212)
        self.tbl_duration_buckets.setMaximumHeight(240)
        attach_expand_button(self.tbl_duration_buckets, title="持仓时长分段体检", corner_inset=(12, 4))
        la.addWidget(self.tbl_duration_buckets)

        la.addWidget(QLabel("综合体检文本摘要（可直接复制）"))
        self.txt_audit_summary = QPlainTextEdit()
        self.txt_audit_summary.setReadOnly(True)
        self.txt_audit_summary.setMinimumHeight(130)
        attach_expand_button(self.txt_audit_summary, title="系统体检文本报告")
        la.addWidget(self.txt_audit_summary, 1)

        aud_scroll = QScrollArea()
        aud_scroll.setWidgetResizable(True)
        aud_scroll.setFrameShape(QFrame.Shape.NoFrame)
        aud_scroll.setWidget(w_aud)
        self.aud_scroll = aud_scroll
        self.audit_tabs.addTab(aud_scroll, "最近整体运行体检与漏洞审计")

        # Tab 1: Adjustment History
        w_adj = QWidget()
        lj = QVBoxLayout(w_adj)
        lj.setContentsMargins(10, 10, 10, 10)
        lj.setSpacing(8)

        add_bar = QHBoxLayout()
        add_bar.setSpacing(8)
        self.ed_adj_title = QLineEdit()
        self.ed_adj_title.setPlaceholderText("输入调整主题（如：调整盲测为4小时短线验证 / 手动切换 Gen-6）")
        add_bar.addWidget(self.ed_adj_title, 1)

        self.ed_adj_note = QLineEdit()
        self.ed_adj_note.setPlaceholderText("变更内容或预期目标备注（可选）")
        add_bar.addWidget(self.ed_adj_note, 1)

        self.btn_add_adj = QPushButton("记入综合调整历史")
        self.btn_add_adj.setObjectName("PrimaryButton")
        self.btn_add_adj.clicked.connect(self.add_manual_adjustment)
        add_bar.addWidget(self.btn_add_adj)
        lj.addLayout(add_bar)

        self.tbl_adj_history = _make_readonly_table(
            ["记录时间", "调整类别", "主题", "当时代数", "健康分", "欧易/盲测指标快照", "核心调整内容"]
        )
        self.tbl_adj_history.currentCellChanged.connect(self._on_adj_selected)
        attach_expand_button(self.tbl_adj_history, title="综合调整历史记录", corner_inset=(12, 4))
        lj.addWidget(self.tbl_adj_history, 1)

        self.txt_adj_detail = QPlainTextEdit()
        self.txt_adj_detail.setReadOnly(True)
        self.txt_adj_detail.setMaximumHeight(110)
        self.txt_adj_detail.setPlaceholderText("点击上方任意一条综合调整记录查看完整前后指标快照与备注。")
        attach_expand_button(self.txt_adj_detail, title="调整历史详情")
        lj.addWidget(self.txt_adj_detail)
        self.audit_tabs.addTab(w_adj, "综合调整历史记录")

        bl.addWidget(self.audit_tabs, 1)

        # Footer
        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_done = QPushButton("关闭", body)
        btn_done.setObjectName("SecondaryButton")
        btn_done.clicked.connect(self.accept)
        footer.addWidget(btn_done)
        footer.addWidget(QSizeGrip(self), 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        bl.addLayout(footer)

        root.addWidget(body, 1)

    # ---------- Window Controls ----------

    def toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "btn_max"):
            is_max = self.isMaximized()
            self.btn_max.setText("❐" if is_max else "□")
            self.btn_max.setToolTip("还原" if is_max else "最大化")
        super().changeEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and pos.y() <= 46
            and not isinstance(self.childAt(pos), QToolButton)
        ):
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            if self.isMaximized():
                self.showNormal()
                self._drag_pos = QPoint(max(80, self.width() // 2), 20)
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and pos.y() <= 46
            and not isinstance(self.childAt(pos), QToolButton)
        ):
            self.toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    # ---------- Data Refresh & Actions ----------

    def refresh_all(self) -> None:
        aud = run_system_health_audit(
            hub_dir=self._hub_dir,
            db_path=self._db_path,
            settings_path=self._settings_path,
        )
        self._audit = aud
        self._history = load_adjustment_history(self._hub_dir)

        green_c = QColor(_tone_hex("green"))
        red_c = QColor(_tone_hex("red"))
        amber_c = QColor(_tone_hex("amber"))
        blue_c = QColor(_tone_hex("blue"))

        score = int(aud["health_score"])
        self.kv_score[1].setText(f"{score} / 100")
        self.kv_score[1].setStyleSheet(
            f"color: {_tone_hex('green' if score >= 80 else ('amber' if score >= 60 else 'red'))};"
        )
        self.kv_gen[1].setText(str(aud["active_gen_id"]).upper())
        self.kv_issues[1].setText(f"高 {aud['high_count']} / 中 {aud['medium_count']}")
        self.kv_okx[1].setText(f"{aud['okx_win_rate']:.1%} / {aud['okx_total_pnl_usdt']:+.1f}U")
        self.kv_bt[1].setText(f"{aud['backtest_avg_r']:+.2f}R / {aud['backtest_trade_rate']:.0%}")
        self.txt_audit_summary.setPlainText(aud["summary_text"])

        findings = aud["findings"]
        sev_map = {"HIGH": ("高危", red_c), "MEDIUM": ("中危", amber_c), "LOW": ("提示", blue_c), "OK": ("正常", green_c)}
        self.tbl_findings.setUpdatesEnabled(False)
        try:
            self.tbl_findings.setRowCount(len(findings))
            for r, f in enumerate(findings):
                sev_lbl, sev_c = sev_map.get(f["severity"], (f["severity"], blue_c))
                vals = [sev_lbl, f["category"], f["title"], f["evidence"], f["suggestion"]]
                for c_idx, txt in enumerate(vals):
                    it = QTableWidgetItem(txt)
                    it.setToolTip(txt)
                    if c_idx == 0:
                        it.setForeground(sev_c)
                    self.tbl_findings.setItem(r, c_idx, it)
        finally:
            self.tbl_findings.setUpdatesEnabled(True)

        buckets = aud["duration_buckets"]
        self.tbl_duration_buckets.setUpdatesEnabled(False)
        try:
            self.tbl_duration_buckets.setRowCount(len(buckets))
            for r, b in enumerate(buckets):
                pnl = float(b["pnl_usdt"])
                vals = [
                    b["label"],
                    f"{b['count']} 笔",
                    f"{b['win_rate']:.1%}" if b["count"] else "—",
                    f"{pnl:+.2f}",
                    f"{float(b['fee_usdt']):+.2f}",
                    b["verdict_cn"],
                ]
                for c_idx, txt in enumerate(vals):
                    it = QTableWidgetItem(txt)
                    it.setToolTip(txt)
                    if c_idx == 3 and b["count"] > 0:
                        it.setForeground(green_c if pnl >= 0 else red_c)
                    elif c_idx == 5 and "黄金" in b["verdict_cn"]:
                        it.setForeground(green_c)
                    elif c_idx == 5 and ("大亏" in b["verdict_cn"] or "磨损" in b["verdict_cn"]):
                        it.setForeground(amber_c)
                    self.tbl_duration_buckets.setItem(r, c_idx, it)
        finally:
            self.tbl_duration_buckets.setUpdatesEnabled(True)

        self._render_adjustment_history()

    def _render_adjustment_history(self) -> None:
        green_c = QColor(_tone_hex("green"))
        blue_c = QColor(_tone_hex("blue"))
        self.tbl_adj_history.setUpdatesEnabled(False)
        try:
            self.tbl_adj_history.setRowCount(len(self._history))
            for r, h in enumerate(self._history):
                okx_s = h.get("okx_snapshot") or {}
                bt_s = h.get("backtest_snapshot") or {}
                snap_txt = (
                    f"欧易{okx_s.get('trades', 0)}笔({float(okx_s.get('pnl_usdt', 0.0)):+.0f}U) | "
                    f"盲测{bt_s.get('cases', 0)}例({float(bt_s.get('avg_r', 0.0)):+.2f}R)"
                )
                vals = [
                    str(h.get("timestamp_local") or ""),
                    str(h.get("kind") or ""),
                    str(h.get("title") or ""),
                    str(h.get("generation_id") or "").upper(),
                    str(h.get("health_score") or "—"),
                    snap_txt,
                    str(h.get("changes_summary") or ""),
                ]
                for c_idx, txt in enumerate(vals):
                    it = QTableWidgetItem(txt)
                    it.setToolTip(txt)
                    if c_idx == 1:
                        it.setForeground(blue_c)
                    elif c_idx == 4:
                        it.setForeground(green_c)
                    self.tbl_adj_history.setItem(r, c_idx, it)
        finally:
            self.tbl_adj_history.setUpdatesEnabled(True)

        if self._history:
            self.tbl_adj_history.selectRow(0)
            self._on_adj_selected(0, 0, -1, -1)

    def _on_adj_selected(self, row: int, _col: int, _pr: int, _pc: int) -> None:
        if not (0 <= row < len(self._history)):
            return
        h = self._history[row]
        okx_s = h.get("okx_snapshot") or {}
        bt_s = h.get("backtest_snapshot") or {}
        lines = [
            f"[{h.get('kind')}] {h.get('title')} | 时间：{h.get('timestamp_local')} | 当时代数：{h.get('generation_label')} | 健康分：{h.get('health_score', '—')}",
            f"指标快照：欧易 {okx_s.get('trades', 0)} 笔 (胜率 {float(okx_s.get('win_rate', 0.0)):.1%}, {float(okx_s.get('pnl_usdt', 0.0)):+.2f}U) | 盲测 {bt_s.get('cases', 0)} 例 (胜率 {float(bt_s.get('win_rate', 0.0)):.1%}, 全均 {float(bt_s.get('avg_r', 0.0)):+.3f}R / 主力 {float(bt_s.get('mainstream_avg_r', 0.0)):+.3f}R)",
            f"调整内容：{h.get('changes_summary')}",
        ]
        if h.get("notes"):
            lines.append(f"备注：{h.get('notes')}")
        self.txt_adj_detail.setPlainText("\n".join(lines))

    def save_audit_snapshot(self) -> None:
        if not self._audit:
            self.refresh_all()
        aud = self._audit
        record_adjustment_entry(
            kind="综合体检快照",
            title=f"系统运行体检存档 (健康分 {aud['health_score']}/100)",
            changes_summary=f"高危 {aud['high_count']} 项 / 中危 {aud['medium_count']} 项；持仓中位 {aud['duration_stats']['median_m']:.1f}m",
            notes="; ".join(f["title"] for f in aud["findings"] if f["severity"] in {"HIGH", "MEDIUM"}) or "系统各项指标正常",
            audit=aud,
            hub_dir=self._hub_dir,
        )
        self._history = load_adjustment_history(self._hub_dir)
        self._render_adjustment_history()
        self.lbl_audit_status.setStyleSheet(f"color: {_tone_hex('green')}; font-weight: 600;")
        self.lbl_audit_status.setText("✓ 已将本次综合体检快照写入「综合调整历史记录」。")

    def add_manual_adjustment(self) -> None:
        title = self.ed_adj_title.text().strip()
        if not title:
            show_notice(self, title="提示", headline="请输入调整主题", body="例如：修改 T 后验证时长为 4 小时。", tone="info")
            return
        note = self.ed_adj_note.text().strip()
        record_adjustment_entry(
            kind="手动调整记录",
            title=title,
            changes_summary=note or title,
            notes=note,
            audit=self._audit,
            hub_dir=self._hub_dir,
        )
        self.ed_adj_title.clear()
        self.ed_adj_note.clear()
        self._history = load_adjustment_history(self._hub_dir)
        self._render_adjustment_history()
        self.lbl_audit_status.setStyleSheet(f"color: {_tone_hex('green')}; font-weight: 600;")
        self.lbl_audit_status.setText(f"✓ 已记入调整历史：「{title}」。")

    def summon_antigravity_audit(self) -> dict[str, Any]:
        if not self._audit:
            self.refresh_all()
        brief_path, prompt = build_audit_ai_brief(self._audit, hub_dir=self._hub_dir)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(prompt)
        target_win = load_ui_settings().upgrade_antigravity_window
        is_offscreen = QApplication.platformName() == "offscreen"
        agy_status, agy_detail = (
            ("offscreen", target_win) if is_offscreen else launch_or_focus_antigravity(target_win)
        )
        if agy_status in {"focused", "launched", "offscreen"}:
            self.lbl_audit_status.setStyleSheet(f"color: {_tone_hex('green')}; font-weight: 600;")
            self.lbl_audit_status.setText(
                f"✓ 体检简报已生成并复制剪贴板，已唤起 Antigravity 窗口「{target_win}」，直接 Ctrl+V 发送即可！"
            )
        else:
            self.lbl_audit_status.setStyleSheet(f"color: {_tone_hex('amber')}; font-weight: 600;")
            self.lbl_audit_status.setText(
                f"体检简报已生成并复制剪贴板（{agy_detail}），请切到「{target_win}」按 Ctrl+V。"
            )
        return {
            "status": agy_status,
            "brief_path": str(brief_path),
            "target_window": target_win,
            "prompt": prompt,
        }
