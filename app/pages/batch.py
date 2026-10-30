"""「批量回测」页面：按时点币池随机抽币和时间点，一次跑完一整批，再按模式汇总。

只调用命令行（python -m validation_core），只读取 BatchReport.json。
"""

from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.pages.validation import STEP_ICONS, _card, _muted
from app.validation import batch, runner

NOTICE = (
    "批量结果只用于研究和找问题，不是策略准入证据（AGENTS.md 第 6 节）。"
    "R 是模型口径（资金费未定价）；同一个币的多个窗口不是独立样本，有效样本按币数计。"
)


class BatchPage(QWidget):
    def __init__(self, runs_dir: Path = runner.RUNS_DIR) -> None:
        super().__init__()
        self._runs_dir = runs_dir
        self._steps: list[runner.Step] = []
        self._step_index = -1
        self._batch_dir: Path | None = None
        self._proc: QProcess | None = None

        title = QLabel("批量回测")
        title.setObjectName("PageTitle")
        desc = QLabel(
            "程序按固定种子，从当时成交额前 50 的币里随机抽币和时间点，一次跑完一整批，"
            "再按模式汇总胜率和 R。"
        )
        desc.setObjectName("PageDesc")
        desc.setWordWrap(True)
        notice = QLabel(NOTICE)
        notice.setObjectName("Notice")
        notice.setWordWrap(True)

        body = QHBoxLayout()
        body.setSpacing(16)
        body.addWidget(self._build_form(), 0)
        body.addWidget(self._build_results(), 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 32, 48, 32)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(desc)
        layout.addWidget(notice)
        layout.addSpacing(8)
        layout.addLayout(body, 1)
        self.reload_batches()

    # ---------- 新建批次 ----------

    def _build_form(self) -> QFrame:
        card, layout = _card("新建批次")
        card.setFixedWidth(380)

        pool = batch.default_pool()
        self.pool = QLineEdit(str(pool) if pool else "")
        browse = QPushButton("选择")
        browse.setObjectName("SecondaryButton")
        browse.clicked.connect(self._browse_pool)
        pool_row = QHBoxLayout()
        pool_row.addWidget(self.pool, 1)
        pool_row.addWidget(browse)

        self.first_month = QLineEdit("2021-01")
        self.last_month = QLineEdit("2024-12")
        self.split = QComboBox()
        self.split.addItems(runner.SPLITS)
        self.count = QSpinBox()
        self.count.setRange(1, 500)
        self.count.setValue(30)
        self.windows = QSpinBox()
        self.windows.setRange(1, 5)
        self.windows.setValue(3)
        self.mode_boxes = {}
        modes_row = QHBoxLayout()
        for key, name in batch.MODES.items():
            box = QCheckBox(name)
            box.setChecked(True)
            self.mode_boxes[key] = box
            modes_row.addWidget(box)
        self.scan_hours = QSpinBox()
        self.scan_hours.setRange(1, 168)
        self.scan_hours.setValue(24)
        self.scan_hours.setSuffix(" 小时")
        self.risk_pct = QDoubleSpinBox()
        self.risk_pct.setDecimals(1)
        self.risk_pct.setSingleStep(0.1)
        self.risk_pct.setRange(float(runner.RISK_PCT_MIN), float(runner.RISK_PCT_MAX))
        self.risk_pct.setValue(float(runner.RISK_PCT_DEFAULT))
        self.risk_pct.setSuffix(" %")
        self.leverage = QSpinBox()
        self.leverage.setRange(runner.LEVERAGE_MIN, runner.LEVERAGE_MAX)
        self.leverage.setValue(runner.LEVERAGE_DEFAULT)
        self.leverage.setSuffix(" 倍")
        self.seed = QSpinBox()
        self.seed.setRange(0, 2_000_000_000)
        self.seed.setValue(7)
        self.generation = QSpinBox()
        self.generation.setRange(0, 999)
        self.generation.setValue(1)

        form = QFormLayout()
        form.setSpacing(8)
        form.addRow("候选池", pool_row)
        form.addRow("起始月份", self.first_month)
        form.addRow("结束月份", self.last_month)
        form.addRow("数据切分", self.split)
        form.addRow("抽多少个币", self.count)
        form.addRow("每币窗口数", self.windows)
        form.addRow("模式", modes_row)
        form.addRow("盯盘时长", self.scan_hours)
        form.addRow("每笔风险（占权益）", self.risk_pct)
        form.addRow("杠杆上限（逐仓）", self.leverage)
        form.addRow("种子", self.seed)
        form.addRow("代数", self.generation)
        layout.addLayout(form)
        modes_help = (
            "即时 = T 那一根判断；条件 = T 时定好触发价再等；"
            "盯盘 = 从 T 开始逐根等第一个信号。时间点和币都由种子决定。"
        )
        layout.addWidget(_muted(modes_help))

        self.start_button = QPushButton("开始批量回测")
        self.start_button.setObjectName("PrimaryButton")
        self.start_button.clicked.connect(self.start)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setObjectName("SecondaryButton")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        buttons = QHBoxLayout()
        buttons.addWidget(self.start_button, 1)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

        self.form_error = _muted()
        layout.addWidget(self.form_error)
        self.step_labels: dict[str, QLabel] = {}
        for key, name in (("candidates", "生成候选窗口（按时点币池）"),
                          ("sample", "随机抽样并冻结批次"), ("run", "批量回放")):  # fmt: skip
            label = _muted(f"{STEP_ICONS['wait']}  {name}")
            self.step_labels[key] = label
            layout.addWidget(label)
        self.progress = QProgressBar()
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setObjectName("Editor")
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("运行日志")
        layout.addWidget(self.log, 1)
        return card

    def _browse_pool(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择候选池", self.pool.text(), "CSV (*.csv)")
        if path:
            self.pool.setText(path)

    def batch_input(self) -> batch.BatchInput:
        return batch.BatchInput(
            pool=Path(self.pool.text().strip()),
            first_month=self.first_month.text().strip(),
            last_month=self.last_month.text().strip(),
            split=self.split.currentText(),
            count=self.count.value(),
            windows_per_symbol=self.windows.value(),
            modes=tuple(k for k, box in self.mode_boxes.items() if box.isChecked()),
            scan_hours=self.scan_hours.value(),
            risk_pct=Decimal(f"{self.risk_pct.value():.1f}"),
            leverage=self.leverage.value(),
            seed=self.seed.value(),
            generation=self.generation.value(),
        )

    def start(self) -> None:
        b = self.batch_input()
        errors = batch.validate(b)
        if errors:
            self.form_error.setText("；".join(errors))
            return
        self.form_error.setText("")
        batch_id = batch.make_batch_id(b)
        self._batch_dir = self._runs_dir / batch_id
        config = batch.write_config(b, self._batch_dir)
        self._steps = batch.plan_steps(b, self._batch_dir, config, runner.code_version())
        self._step_index = -1
        self.log.clear()
        self.progress.setValue(0)
        self._log(f"批次 {batch_id}\n目录 {self._batch_dir}\n")
        for step in self._steps:
            self._set_step(step, "wait")
        self.start_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self._next_step()

    def _next_step(self) -> None:
        self._step_index += 1
        if self._step_index >= len(self._steps):
            self._finish(ok=True)
            return
        step = self._steps[self._step_index]
        self._set_step(step, "run")
        self._log(f"\n== {step.title} ==\n")
        proc = QProcess(self)
        proc.setWorkingDirectory(str(runner.REPO_ROOT))
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUTF8", "1")
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda: self._on_output(proc))
        proc.finished.connect(self._on_step_finished)
        self._proc = proc
        proc.start(runner.python_executable(), list(step.args))

    def _on_output(self, proc: QProcess) -> None:
        text = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
        done = batch.parse_progress(text)
        if done:
            self.progress.setRange(0, done[1])
            self.progress.setValue(done[0])
            self.progress.setFormat(f"{done[0]} / {done[1]} 个案例")
        lines = [x for x in text.splitlines(keepends=True) if not x.startswith("PROGRESS ")]
        if lines:
            self._log("".join(lines))

    def _on_step_finished(self, exit_code: int, _status) -> None:
        step = self._steps[self._step_index]
        if exit_code != 0:
            self._set_step(step, "fail")
            self._log(f"\n{step.title}失败（退出码 {exit_code}），后续步骤未运行。\n")
            self._finish(ok=False)
            return
        self._set_step(step, "ok")
        self._next_step()

    def cancel(self) -> None:
        if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.finished.disconnect()
            self._proc.kill()
            self._proc.waitForFinished(3000)
            self._set_step(self._steps[self._step_index], "fail")
            self._log("\n已取消。未完成的批次没有最终报告，不会出现在结果列表里。\n")
        self._finish(ok=False)

    def _finish(self, ok: bool) -> None:
        self._proc = None
        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.reload_batches(select=self._batch_dir if ok else None)

    def _set_step(self, step: runner.Step, state: str) -> None:
        self.step_labels[step.key].setText(f"{STEP_ICONS[state]}  {step.title}")

    def _log(self, text: str) -> None:
        self.log.moveCursor(self.log.textCursor().MoveOperation.End)
        self.log.insertPlainText(text)
        self.log.ensureCursorVisible()

    # ---------- 结果 ----------

    def _build_results(self) -> QFrame:
        card, layout = _card("批次结果")
        self.batches = QComboBox()
        self.batches.currentIndexChanged.connect(self._on_batch_selected)
        open_dir = QPushButton("打开文件夹")
        open_dir.setObjectName("SecondaryButton")
        open_dir.clicked.connect(self._open_dir)
        row = QHBoxLayout()
        row.addWidget(_muted("已完成批次"), 0)
        row.addWidget(self.batches, 1)
        row.addWidget(open_dir)
        layout.addLayout(row)

        self.result_body = QWidget()
        self.result_body.setObjectName("RelayList")
        self.result_layout = QVBoxLayout(self.result_body)
        self.result_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.result_body)
        layout.addWidget(scroll, 1)
        return card

    def reload_batches(self, select: Path | None = None) -> None:
        paths = batch.list_batches(self._runs_dir)
        self.batches.blockSignals(True)
        self.batches.clear()
        for p in paths:
            self.batches.addItem(p.name, str(p))
        self.batches.blockSignals(False)
        index = 0
        if select is not None and str(select) in [str(p) for p in paths]:
            index = [str(p) for p in paths].index(str(select))
        if paths:
            self.batches.setCurrentIndex(index)
            self._on_batch_selected(index)
        else:
            self.show_report(None)

    def _on_batch_selected(self, index: int) -> None:
        path = self.batches.itemData(index)
        self.show_report(batch.load_report(Path(path)) if path else None)

    def _open_dir(self) -> None:
        path = self.batches.currentData()
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def show_report(self, report: dict | None) -> None:
        while self.result_layout.count():
            item = self.result_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.report = report
        if report is None:
            self.result_layout.addWidget(
                _muted("还没有完成的批次。在左边设置好后点「开始批量回测」。")
            )
            self.result_layout.addStretch(1)
            return
        rows = report["rows"]
        symbols = len({r.get("symbol") for r in rows})
        errors = sum(r["status"] == "ERROR" for r in rows)
        self.result_layout.addWidget(QLabel(
            f"第 {report['generation']} 代 · {len(rows)} 个案例 · {symbols} 个币 · "
            f"报告状态 {report['status']} · 出错 {errors}"
        ))  # fmt: skip

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        headers = ("模式", "案例", "成交", "胜率", "平均 R（按笔）", "平均 R（按币）",
                   "有成交的币", "均 R>0 的币", "强平", "不交易 / 其他")  # fmt: skip
        for c, h in enumerate(headers):
            grid.addWidget(_muted(h), 0, c)
        for r, s in enumerate(batch.summarize(rows), start=1):
            other = s.cases - s.trades
            cells = (
                batch.MODES[s.mode], str(s.cases), str(s.trades),
                f"{s.win_rate:.0%}" if s.win_rate is not None else "—",
                f"{s.mean_r:+.2f}" if s.mean_r is not None else "—",
                f"{s.mean_of_symbol_mean_r:+.2f}" if s.mean_of_symbol_mean_r is not None else "—",
                str(s.symbols_with_trades), str(s.symbols_positive), str(s.liquidations),
                f"{s.status.get('NO_TRADE', 0)} / {other - s.status.get('NO_TRADE', 0)}",
            )  # fmt: skip
            for c, text in enumerate(cells):
                label = QLabel(text)
                label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                grid.addWidget(label, r, c)
        self.result_layout.addLayout(grid)
        self.result_layout.addSpacing(10)
        self.result_layout.addWidget(_muted(
            "胜率和 R 只算已平仓的交易。「按币」= 先算每个币自己的平均 R，再跨币平均，"
            "有效样本是币数；按笔平均容易被少数几个币主导。"
        ))  # fmt: skip
        self.result_layout.addSpacing(10)
        self.result_layout.addWidget(_muted("报告限制"))
        for code in report.get("limitations", []):
            self.result_layout.addWidget(QLabel(f"· {code}"))
        self.result_layout.addStretch(1)
