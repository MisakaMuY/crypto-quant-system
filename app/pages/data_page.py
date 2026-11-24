"""Historical market data collection & local store viewer (wraps python -m data)."""

from __future__ import annotations

import sys

from PySide6.QtCore import QProcess, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.expandable import attach_expand_button
from app.info import explained
from data.catalog_optimizer import build_or_load_coin_catalog
from data.config import REPO_ROOT, load_config


class DataPage(QWidget):
    """GUI wrapper for downloading & inspecting Binance/OKX historical data."""

    catalog_updated = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._proc: QProcess | None = None
        self._cfg = load_config()
        self._build_ui()
        self._refresh_store_info()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        title = QLabel("历史数据采集与管理")
        title.setObjectName("PageTitle")
        root.addWidget(title)

        g_info = QGroupBox("本地历史数据仓库")
        li = QHBoxLayout(g_info)
        self.lbl_store = QLabel()
        self.lbl_store.setWordWrap(True)
        li.addWidget(self.lbl_store, 1)
        btn_open = QPushButton("打开数据目录")
        btn_open.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._cfg.store_dir)))
        )
        li.addWidget(btn_open)
        btn_recheck = QPushButton("刷新统计")
        btn_recheck.clicked.connect(self._refresh_store_info)
        li.addWidget(btn_recheck)
        attach_expand_button(g_info, title="本地历史数据仓库")
        root.addWidget(g_info)

        g_dl = QGroupBox("下载币安公开历史 K 线 / 标记价 / 资金费率")
        form = QFormLayout(g_dl)
        self.ed_symbols = QLineEdit("BTCUSDT ETHUSDT SOLUSDT")
        form.addRow(
            "交易对（空格分隔）",
            explained(
                self.ed_symbols,
                "批量下载历史 K 线交易对",
                "填写币安永续交易对代号并用空格隔开，一次性补齐本地离线回测仓库。\n"
                "举例：输入 BTCUSDT ETHUSDT SOLUSDT 后点击「开始下载」。",
            ),
        )

        self.ed_start = QLineEdit("2025-01")
        form.addRow(
            "起始月份 (YYYY-MM)",
            explained(
                self.ed_start,
                "下载起始月份",
                "按年-月格式填写从哪个月开始拉取公开历史行情。\n"
                "举例：填 2024-01 则会从 2024 年 1 月起逐月拉取到结束月份。",
            ),
        )

        self.ed_end = QLineEdit("")
        self.ed_end.setPlaceholderText("留空则到上个完整自然月")
        form.addRow(
            "结束月份 (可选)",
            explained(
                self.ed_end,
                "下载结束月份",
                "留空表示自动下载至上一个已结束的自然月；填写 YYYY-MM 可限定截止月份。\n"
                "举例：只补半年数据时起止可分别填 2025-01 与 2025-06。",
            ),
        )

        self.cb_tf = QComboBox()
        self.cb_tf.addItems(["5m 15m", "1m 5m 15m 1h 1d", "5m", "15m", "1h", "1d"])
        form.addRow(
            "K线周期",
            explained(
                self.cb_tf,
                "下载的 K 线时间周期",
                "实盘与智能择策默认基于 5m 周期运行，推荐下载「5m 15m」兼顾回测速度与硬盘空间。\n"
                "举例：做跨周期共振研究时可选「1m 5m 15m 1h 1d」。",
            ),
        )

        btn_row = QHBoxLayout()
        self.btn_dl = QPushButton("开始下载")
        self.btn_dl.clicked.connect(self._start_download)
        btn_row.addWidget(self.btn_dl)

        self.btn_pool = QPushButton("更新成交额候选池 (pool)")
        self.btn_pool.clicked.connect(lambda: self._run_cli(["-m", "data", "pool"]))
        btn_row.addWidget(self.btn_pool)

        self.btn_optimize = QPushButton("🧹 整理优化数据库 · 分级索引")
        self.btn_optimize.setToolTip("扫描本地所有币种5m/资金费率/标记价，生成主流优先+非永续训练分级索引")
        self.btn_optimize.clicked.connect(lambda: self._run_cli(["-m", "data.catalog_optimizer"]))
        btn_row.addWidget(self.btn_optimize)

        self.btn_stop = QPushButton("停止当前任务")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_proc)
        btn_row.addWidget(self.btn_stop)
        btn_row.addStretch(1)
        form.addRow(btn_row)
        attach_expand_button(g_dl, title="下载币安公开历史数据")
        root.addWidget(g_dl)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        attach_expand_button(self.log, title="数据采集运行日志")
        root.addWidget(self.log, 1)

    def _refresh_store_info(self) -> None:
        self._cfg = load_config()
        base = self._cfg.store_dir
        binance = base / "binance_um"
        okx = base / "okx_um"
        trade_syms = len(list((binance / "trade").iterdir())) if (binance / "trade").exists() else 0
        funding_syms = (
            len(list((binance / "funding").iterdir())) if (binance / "funding").exists() else 0
        )
        okx_items = len(list(okx.iterdir())) if okx.exists() else 0
        tier_line = "分级索引：尚未整理（点击下方「整理优化数据库 · 分级索引」一键生成）"
        cat_file = binance / "universe" / "v2_coin_catalog.json"
        fallback_cat = REPO_ROOT / "data_runtime" / "v2_coin_catalog.json"
        if cat_file.is_file() or fallback_cat.is_file():
            try:
                cat = build_or_load_coin_catalog(base, force_rebuild=False)
                sm = cat.get("summary", {})
                tc = sm.get("tier_counts", {})
                tier_line = (
                    f"v2 分级可用池（共 {sm.get('total_symbols', 0)} 币 / {sm.get('total_coin_months', 0)} 币·月）："
                    f"主力主流 {tc.get('TIER1_MAINSTREAM', 0)} · "
                    f"活跃永续 {tc.get('TIER2_ACTIVE_PERP', 0)} · "
                    f"训练扩展(含无永续/退市) {tc.get('TIER3_TRAINING_ONLY', 0)}"
                )
            except Exception:  # noqa: BLE001
                pass
        self.lbl_store.setText(
            f"数据目录：{base}\n"
            f"币安永续 (binance_um)：成交K线 {trade_syms} 个币种 · 资金费率 {funding_syms} 个币种\n"
            f"{tier_line}\n"
            f"欧易目录 (okx_um)：{okx_items} 个子目录"
        )

    def _start_download(self) -> None:
        syms = [s.strip().upper() for s in self.ed_symbols.text().split() if s.strip()]
        if not syms:
            self.log.appendPlainText("请至少填写一个交易对（如 BTCUSDT）。")
            return
        args = ["-m", "data", "download", *syms, "--timeframes", *self.cb_tf.currentText().split()]
        if self.ed_start.text().strip():
            args += ["--start", self.ed_start.text().strip()]
        if self.ed_end.text().strip():
            args += ["--end", self.ed_end.text().strip()]
        self._run_cli(args)

    def _run_cli(self, args: list[str]) -> None:
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            self.log.appendPlainText("已有数据任务正在运行，请先等待或停止。")
            return
        self.log.appendPlainText(f">>> {sys.executable} {' '.join(args)}")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(
            lambda: self.log.appendPlainText(
                bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace").rstrip()
            )
        )
        proc.finished.connect(self._on_finished)
        self._proc = proc
        self.btn_dl.setEnabled(False)
        self.btn_pool.setEnabled(False)
        self.btn_optimize.setEnabled(False)
        self.btn_stop.setEnabled(True)
        proc.start(sys.executable, args)

    def _stop_proc(self) -> None:
        if self._proc:
            self._proc.kill()
            self.log.appendPlainText("已强制终止任务。")

    def _on_finished(self, code: int) -> None:
        self.log.appendPlainText(f"=== 任务结束 (exit={code}) ===")
        self.btn_dl.setEnabled(True)
        self.btn_pool.setEnabled(True)
        self.btn_optimize.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self._refresh_store_info()
        self.catalog_updated.emit()
