"""Lightweight in-process network observer & ConnectionIndicator with manual refresh."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections import deque
from pathlib import Path
from statistics import median

import requests
from PySide6.QtCore import QObject, QProcess, QTimer, Signal
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout

from app.financial import NEGATIVE, NEUTRAL, POSITIVE
from app.spinner import SpinnerWidget
from trader.okx_client import DEFAULT_ENV_PATH, load_env, resolve_proxy

OKX_PUBLIC_TIME_URL = "https://www.okx.com/api/v5/public/time"


class _FastNetworkProbe:
    """Persistent HTTP keep-alive session for zero-subprocess, sub-millisecond-overhead OKX latency checks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: requests.Session | None = None
        self._warmed = False

    def _get_session(self) -> requests.Session:
        if self._session is None:
            s = requests.Session()
            proxy = resolve_proxy(load_env(DEFAULT_ENV_PATH))
            if proxy:
                s.proxies.update({"http": proxy, "https": proxy})
            self._session = s
        return self._session

    def measure(self) -> dict:
        with self._lock:
            sess = self._get_session()
            cold_ms = None
            try:
                if not self._warmed:
                    t0 = time.perf_counter()
                    r0 = sess.get(OKX_PUBLIC_TIME_URL, timeout=6.0)
                    r0.raise_for_status()
                    cold_ms = int(round((time.perf_counter() - t0) * 1000))
                    self._warmed = True
                t1 = time.perf_counter()
                r = sess.get(OKX_PUBLIC_TIME_URL, timeout=6.0)
                r.raise_for_status()
                warm_ms = int(round((time.perf_counter() - t1) * 1000))
                payload = r.json()
                ok = isinstance(payload, dict) and payload.get("code") == "0"
                return {
                    "kind": "OKX_NETWORK_V1",
                    "connected": ok,
                    "latency_ms": warm_ms,
                    "cold_latency_ms": cold_ms if cold_ms is not None else warm_ms,
                }
            except Exception as exc:  # noqa: BLE001
                self._warmed = False
                return {
                    "kind": "OKX_NETWORK_V1",
                    "connected": False,
                    "reason": type(exc).__name__,
                }


_FAST_PROBE = _FastNetworkProbe()


class ReadObserver(QObject):
    received = Signal(dict)

    def __init__(self, parent):
        super().__init__(parent)
        self.process = None
        self._busy_thread = False
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.expire)

    def start(self, arguments):
        if arguments == ["okx-network"]:
            if self._busy_thread:
                return
            self._busy_thread = True

            def _run() -> None:
                report = _FAST_PROBE.measure()
                self._busy_thread = False
                try:
                    self.received.emit(report)
                except RuntimeError:
                    pass

            threading.Thread(target=_run, name="OkxLatencyProbe", daemon=True).start()
            return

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
            process.kill()
            process.finished.connect(process.deleteLater)
            self.received.emit({"connected": False, "reason": "READ_OBSERVER_TIMEOUT"})


class ConnectionIndicator(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ConnCard")
        self.setMinimumWidth(178)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 9, 10, 9)
        layout.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        self.title = QLabel("接口响应 · 未检测")
        self.title.setStyleSheet("font-size: 12px; font-weight: 600;")
        top_row.addWidget(self.title, 1)

        self.spinner = SpinnerWidget(self, size=14, color="#45d6b8", line_width=2.0)
        self.spinner.setVisible(False)
        top_row.addWidget(self.spinner)

        self.btn_refresh = QToolButton(self)
        self.btn_refresh.setObjectName("ConnRefreshBtn")
        self.btn_refresh.setText("↻")
        self.btn_refresh.setToolTip("立即刷新网络状态与延迟")
        self.btn_refresh.setFixedSize(22, 22)
        self.btn_refresh.clicked.connect(self.manual_refresh)
        top_row.addWidget(self.btn_refresh)
        layout.addLayout(top_row)

        self.bars = QLabel("▁ ▃ ▅ ▇")
        self.bars.setStyleSheet(f"color: {NEUTRAL}; font-size: 20px;")
        self.detail = QLabel("公开接口 · 点击右上角可手动刷新")
        self.detail.setObjectName("ConnDetail")
        self.detail.setWordWrap(True)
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
        QTimer.singleShot(800, self.refresh_visible)

    def refresh_visible(self):
        if self.isVisible() and QApplication.platformName() != "offscreen":
            self.refresh()

    def manual_refresh(self):
        self.btn_refresh.setEnabled(False)
        self.spinner.start()
        self.title.setText("接口响应 · 检测中...")
        self.refresh()

    def refresh(self):
        self.observer.start(["okx-network"])
        if self.last_success and time.time() - self.last_success > 30:
            self.title.setText("接口响应 · 状态已过期")
            self.bars.setStyleSheet(f"color: {NEUTRAL}; font-size: 20px;")

    def update_report(self, report):
        self.spinner.stop()
        self.btn_refresh.setEnabled(True)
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
        self.bars.setStyleSheet(f"color: {tint}; font-size: 20px;")
        self.setToolTip(
            "每15秒通过本机轻量长连接测量 OKX 公开接口延迟（零额外进程，可点 ↻ 立即刷新）。"
            f"本次首次连接耗时 {report.get('cold_latency_ms', '未知')} ms。"
        )
