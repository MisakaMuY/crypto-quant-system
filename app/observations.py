"""Bounded asynchronous read-only observers, independent of the trading worker."""

import json
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QVBoxLayout

from app.financial import NEGATIVE, NEUTRAL, POSITIVE


class ReadObserver(QObject):
    received = Signal(dict)

    def __init__(self, parent):
        super().__init__(parent)
        self.process = None
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.expire)

    def start(self, arguments):
        if self.process is not None:
            return
        process = QProcess(self)
        self.process = process
        process.setWorkingDirectory(str(Path(__file__).resolve().parents[1]))
        process.setProgram(sys.executable)
        process.setArguments(["-m", "execution", *arguments])
        process.finished.connect(lambda *_: self.finish(process))
        process.errorOccurred.connect(
            lambda _: (
                self.finish(process)
                if process.state() == QProcess.ProcessState.NotRunning
                else None
            )
        )
        process.start()
        self.deadline.start(12_000)

    def finish(self, process):
        if self.process is not process:
            return
        self.deadline.stop()
        self.process = None
        try:
            report = json.loads(bytes(process.readAllStandardOutput()).decode("utf-8"))
            if not isinstance(report, dict):
                raise ValueError("Malformed observation")
        except (ValueError, UnicodeError):
            report = {"connected": False, "reason": "READ_OBSERVER_FAILED"}
        process.deleteLater()
        self.received.emit(report)

    def expire(self):
        if self.process is not None:
            process = self.process
            self.process = None
            process.kill()  # Only this disposable read observer, never the detached worker.
            process.finished.connect(process.deleteLater)
            self.received.emit({"connected": False, "reason": "READ_OBSERVER_TIMEOUT"})


class ConnectionIndicator(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 12, 0, 0)
        self.title = QLabel("欧易连接 · 未检测")
        self.bars = QLabel("▁ ▃ ▅ ▇")
        self.bars.setStyleSheet(f"color: {NEUTRAL}; font-size: 22px;")
        self.detail = QLabel("公开接口 · 非交易信号")
        self.detail.setWordWrap(True)
        layout.addWidget(self.title)
        layout.addWidget(self.bars)
        layout.addWidget(self.detail)
        self.observer = ReadObserver(self)
        self.observer.received.connect(self.update_report)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_visible)
        self.timer.start(15_000)
        self.last_success = None
        self.last_attempt = None

    def refresh_visible(self):
        if self.isVisible() and QApplication.platformName() != "offscreen":
            self.refresh()

    def refresh(self):
        self.observer.start(["okx-network"])
        if self.last_success and time.time() - self.last_success > 30:
            self.title.setText("欧易连接 · 状态已过期")
            self.bars.setStyleSheet(f"color: {NEUTRAL}; font-size: 22px;")

    def update_report(self, report):
        self.last_attempt = time.time()
        valid = (
            report.get("kind") == "OKX_NETWORK_V1"
            and report.get("connected")
            and type(report.get("latency_ms")) is int
            and report["latency_ms"] >= 0
        )
        if valid:
            self.last_success = time.time()
            ms = report["latency_ms"]
            bars, state, tint = (
                (4, "顺畅", POSITIVE)
                if ms <= 500
                else (
                    (3, "正常", POSITIVE)
                    if ms <= 1000
                    else ((2, "较慢", "#f1c078") if ms <= 2500 else (1, "缓慢", "#f1c078"))
                )
            )
            self.title.setText(f"欧易连接 · {state}")
            self.bars.setText(" ".join(("▁", "▃", "▅", "▇")[:bars]))
            self.detail.setText(f"{ms} ms · {time.strftime('%H:%M:%S')}\n公开接口 · 非交易信号")
        else:
            tint = NEGATIVE
            self.title.setText("欧易连接 · 查询失败")
            self.bars.setText("— — — —")
            self.detail.setText(f"{time.strftime('%H:%M:%S')} · 正在重试\n账户连接需单独核验")
        self.bars.setStyleSheet(f"color: {tint}; font-size: 22px;")
        self.setToolTip(
            "欧易公开接口请求耗时（含代理/TLS），每15秒检查。格数为延迟分档，非Wi-Fi信号或下单许可。"
        )
