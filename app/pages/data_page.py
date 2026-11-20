"""Historical market data collection & local store viewer (wraps python -m data)."""

from __future__ import annotations

import sys

from PySide6.QtCore import QProcess, QUrl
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

from data.config import load_config


class DataPage(QWidget):
    """GUI wrapper for downloading & inspecting Binance/OKX historical data."""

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
        root.addWidget(g_info)

        g_dl = QGroupBox("下载币安公开历史 K 线 / 标记价 / 资金费率")
        form = QFormLayout(g_dl)
        self.ed_symbols = QLineEdit("BTCUSDT ETHUSDT SOLUSDT")
        form.addRow("交易对（空格分隔）", self.ed_symbols)

        self.ed_start = QLineEdit("2025-01")
        form.addRow("起始月份 (YYYY-MM)", self.ed_start)

        self.ed_end = QLineEdit("")
        self.ed_end.setPlaceholderText("留空则到上个完整自然月")
        form.addRow("结束月份 (可选)", self.ed_end)

        self.cb_tf = QComboBox()
        self.cb_tf.addItems(["5m 15m", "1m 5m 15m 1h 1d", "5m", "15m", "1h", "1d"])
        form.addRow("K线周期", self.cb_tf)

        btn_row = QHBoxLayout()
        self.btn_dl = QPushButton("开始下载")
        self.btn_dl.clicked.connect(self._start_download)
        btn_row.addWidget(self.btn_dl)

        self.btn_pool = QPushButton("更新成交额候选池 (pool)")
        self.btn_pool.clicked.connect(lambda: self._run_cli(["-m", "data", "pool"]))
        btn_row.addWidget(self.btn_pool)

        self.btn_stop = QPushButton("停止当前任务")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_proc)
        btn_row.addWidget(self.btn_stop)
        btn_row.addStretch(1)
        form.addRow(btn_row)
        root.addWidget(g_dl)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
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
        self.lbl_store.setText(
            f"数据目录：{base}\n"
            f"币安永续 (binance_um)：成交K线 {trade_syms} 个币种 · 资金费率 {funding_syms} 个币种\n"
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
        self.btn_stop.setEnabled(False)
        self._refresh_store_info()
