"""Bounded asynchronous read-only observers, independent of the trading worker."""

import json
import sys
import time
from collections import deque
from pathlib import Path
from statistics import median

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
        self.title = QLabel("接口响应 · 未检测")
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
        self.samples = deque(maxlen=5)

    def refresh_visible(self):
        if self.isVisible() and QApplication.platformName() != "offscreen":
            self.refresh()

    def refresh(self):
        self.observer.start(["okx-network"])
        if self.last_success and time.time() - self.last_success > 30:
            self.title.setText("接口响应 · 状态已过期")
            self.bars.setStyleSheet(f"color: {NEUTRAL}; font-size: 22px;")

    def update_report(self, report):
        self.last_attempt = time.time()
        valid = (
            report.get("kind") == "OKX_NETWORK_V1"
            and report.get("connected")
            and type(report.get("latency_ms")) is int
            and report["latency_ms"] >= 0
        )
        self.samples.append(report["latency_ms"] if valid else None)
        failures = sum(value is None for value in self.samples)
        if valid:
            self.last_success = time.time()
            ms = int(median(value for value in self.samples if value is not None))
            bars, state, tint = (
                (4, "顺畅", POSITIVE)
                if ms <= 500
                else (
                    (3, "正常", POSITIVE)
                    if ms <= 1000
                    else ((2, "较慢", "#f1c078") if ms <= 2500 else (1, "缓慢", "#f1c078"))
                )
            )
            self.title.setText(f"接口响应 · {state}")
            self.bars.setText(" ".join(("▁", "▃", "▅", "▇")[:bars]))
            self.detail.setText(
                f"近{len(self.samples)}次中位 {ms} ms\n"
                f"失败 {failures}/{len(self.samples)} · {time.strftime('%H:%M:%S')}"
            )
        else:
            tint = NEGATIVE
            self.title.setText("接口响应 · 查询失败")
            self.bars.setText("— — — —")
            self.detail.setText(f"{time.strftime('%H:%M:%S')} · 正在重试\n账户连接需单独核验")
        self.bars.setStyleSheet(f"color: {tint}; font-size: 22px;")
        self.setToolTip(
            "每15秒测量公开接口：先建立连接，再测同连接请求，显示近5次成功值中位数和失败次数。"
            f"本次首次连接耗时 {report.get('cold_latency_ms', '未知')} ms。"
            "非下载带宽、Wi-Fi信号或下单许可。"
        )
