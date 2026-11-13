"""「历史回溯」页面：保留抽样、失败、完成的尝试与完整历史结果。

只调用命令行（python -m validation_core），只读取 BatchReport.json。
"""

import json
import secrets
from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.info import explained
from app.pages.validation import STEP_ICONS, _card, _muted
from app.validation import batch, runner
from research.baseline import load_baseline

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

        title = QLabel("历史回溯")
        title.setObjectName("PageTitle")
        desc = QLabel(
            "系统自己在历史上随机挑币和时间点（只从当时成交额前 50 的币里挑），用策略判断做多、"
            "做空还是不交易，再用之后真实发生的行情检验结果。右边清单里每一行就是一次检验。"
            "你不需要下单，也不需要设置交易；想再跑一批时才用左边。"
        )
        desc.setObjectName("PageDesc")
        desc.setWordWrap(True)
        notice = QLabel(NOTICE)
        notice.setObjectName("Notice")
        notice.setWordWrap(True)

        body = QSplitter(Qt.Orientation.Horizontal)
        body.setHandleWidth(8)
        body.setChildrenCollapsible(False)
        form_card = self._build_form()
        self.form_scroll = QScrollArea()
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setMinimumWidth(280)
        self.form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll.setWidget(form_card)
        body.addWidget(self.form_scroll)
        body.addWidget(self._build_results())
        body.setSizes([450, 900])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 32, 48, 32)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(desc)
        layout.addWidget(notice)
        layout.addSpacing(8)
        layout.addWidget(body, 1)
        self.reload_batches()

    # ---------- 新建批次 ----------

    def _build_form(self) -> QFrame:
        card, layout = _card("再跑一批（可选）")
        card.setMinimumWidth(420)
        layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)

        pool = batch.default_pool()
        self.pool = QLineEdit(str(pool) if pool else "")
        self.pool.setToolTip(self.pool.text())
        self.pool.textChanged.connect(self.pool.setToolTip)
        self.pool.setCursorPosition(0)
        browse = QPushButton("选择")
        browse.setObjectName("SecondaryButton")
        browse.setMinimumWidth(72)
        browse.clicked.connect(self._browse_pool)
        pool_row = QHBoxLayout()
        pool_row.addWidget(self.pool, 1)
        pool_row.addWidget(browse)

        self.first_month = QLineEdit("2021-01")
        self.last_month = QLineEdit("2024-12")
        self.split = QComboBox()
        self.split.addItems(runner.SPLITS)
        self.split.currentTextChanged.connect(self._on_split_changed)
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
        self.strategy_boxes = {}
        strategies_row = QHBoxLayout()
        for key, name in batch.STRATEGIES.items():
            box = QCheckBox(name)
            box.setChecked(True)
            self.strategy_boxes[key] = box
            strategies_row.addWidget(box)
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
        self.auto_seed = QCheckBox("每批自动生成新种子")
        self.auto_seed.setToolTip("实际随机种子保存在批次收据中，可用于重现抽样。")
        self.auto_seed.setChecked(True)
        self.seed.setEnabled(False)
        self.auto_seed.toggled.connect(lambda checked: self.seed.setEnabled(not checked))
        self.generation = QSpinBox()
        self.generation.setRange(0, 2_147_483_647)
        self.generation.setValue(1)
        for control in (
            self.pool,
            self.first_month,
            self.last_month,
            self.split,
            self.count,
            self.windows,
            self.scan_hours,
            self.risk_pct,
            self.leverage,
            self.seed,
            self.generation,
        ):
            control.setMinimumHeight(control.fontMetrics().height() + 16)

        form = QFormLayout()
        form.setSpacing(8)
        try:
            baseline = load_baseline()
            model_text = f"量策 {baseline['baseline_id']} · {baseline['version']}（研究基线）"
        except (OSError, ValueError, KeyError):
            model_text = "研究基线尚未通过文件核验"
        self.baseline_label = QLabel(model_text)
        self.baseline_label.setWordWrap(True)
        form.addRow("当前研究版本", self.baseline_label)
        form.addRow(QLabel("候选池（悬停查看完整路径）"))
        form.addRow(pool_row)
        form.addRow("起始月份", self.first_month)
        form.addRow("结束月份", self.last_month)
        form.addRow(
            "数据切分",
            explained(
                self.split,
                "数据切分",
                "TRAIN用于研究和调整；REGRESSION重测旧窗口；VALIDATION用于独立评估。FORWARD_RESEARCH单列2026年10月以后观察，当前只作报告；预热不进入封存的1–9月。最终考试不从这里运行。",
            ),
        )
        form.addRow(
            "抽多少个币",
            explained(
                self.count,
                "抽币数量",
                "是不同合格币的数量，不是案例数。当前时段的合格币可能不足；不足时会报出实际数量，不会重复币种凑数。多窗口和多模式会增加案例，但不会增加独立币数。",
            ),
        )
        form.addRow("每币窗口数", self.windows)
        form.addRow("模式", modes_row)
        form.addRow("研究策略", strategies_row)
        form.addRow("盯盘时长", self.scan_hours)
        form.addRow("每笔风险（占权益）", self.risk_pct)
        form.addRow("杠杆上限（逐仓）", self.leverage)
        form.addRow(
            "种子",
            explained(
                self.seed,
                "种子",
                "随机抽签编号。输入数据、代码和其余设置相同时，同一个编号重现同一批抽样。它不代表收益或策略优劣，不应挑选成绩最好看的种子来报告。",
            ),
        )
        form.addRow("抽样方式", self.auto_seed)
        form.addRow(
            "批次标签",
            explained(
                self.generation,
                "批次标签与模型代次",
                "这份研究批次的标签。修改数字不会自动学习或更新策略；真正迭代需要父代收据、明确改动、样本隔离和新验证记录。数字大不代表策略更好。",
            ),
        )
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
                          ("sample", "随机抽样并冻结批次"), ("run", "批量回放"),
                          ("feedback","汇总失败并登记下一轮待办")):  # fmt: skip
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
        self.log.setMinimumHeight(110)
        self._log_dialog = None
        self.expand_log_button = QPushButton("放大查看运行日志")
        self.expand_log_button.clicked.connect(self.expand_log)
        layout.addWidget(self.expand_log_button)
        layout.addWidget(self.log, 1)
        return card

    def expand_log(self):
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

    def _on_split_changed(self, split: str) -> None:
        """换切分时把月份范围设成该切分允许的整段（决策 0011）。"""
        if split in batch.SPLIT_PERIODS:
            low, high = batch.SPLIT_PERIODS[split]
            self.first_month.setText(low)
            self.last_month.setText(high)
        elif split == "FORWARD_RESEARCH":
            from data.download import last_complete_month

            self.first_month.setText("2026-10")
            self.last_month.setText(last_complete_month())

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
            strategies=tuple(k for k, box in self.strategy_boxes.items() if box.isChecked()),
            scan_hours=self.scan_hours.value(),
            risk_pct=Decimal(f"{self.risk_pct.value():.1f}"),
            leverage=self.leverage.value(),
            seed=self.seed.value(),
            generation=self.generation.value(),
        )

    def start(self) -> None:
        if self.auto_seed.isChecked():
            self.seed.setValue(secrets.randbelow(2_000_000_001))
        b = self.batch_input()
        self._running_input = b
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
        self._log(
            f"批次 {batch_id}\n随机种子 {b.seed}"
            f"（币和UTC时间均抽样，分布见 SamplingAudit.json）\n目录 {self._batch_dir}\n"
        )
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
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat(step.title)
        if step.key == "sample":
            problem = batch.sampling_capacity(self._batch_dir, self._running_input.count)
            if problem:
                self._set_step(step, "fail")
                self.form_error.setText(problem)
                self._log(problem + "\n后续回放未运行。\n")
                self._finish(ok=False)
                return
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
            self.progress.setValue(0)
            self.progress.setFormat("步骤失败，后续未运行")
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
            self._log("\n已取消。未完成的批次没有最终报告，配置和日志保留在回验历史中。\n")
        self._finish(ok=False)

    def _finish(self, ok: bool) -> None:
        self._proc = None
        if self._batch_dir and (self._batch_dir / "run/BatchReceipt.json").is_file():
            from research.evidence import register_batch

            try:
                register_batch(self._batch_dir / "run")
            except (OSError, ValueError, KeyError):
                self._log("\n本次收据未能加入样本隔离登记，后续迭代前需要修复登记。\n")
        if self._batch_dir and self._batch_dir.is_dir():
            (self._batch_dir / "AttemptState.json").write_text(
                json.dumps(
                    {
                        "status": "COMPLETE" if ok else "INTERRUPTED_OR_FAILED",
                        "last_step": self._steps[self._step_index].key
                        if self._step_index >= 0
                        else None,
                    }
                ),
                encoding="utf-8",
            )
        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.reload_batches(select=self._batch_dir)

    def _set_step(self, step: runner.Step, state: str) -> None:
        self.step_labels[step.key].setText(f"{STEP_ICONS[state]}  {step.title}")

    def _log(self, text: str) -> None:
        if self._batch_dir is not None and self._batch_dir.is_dir():
            with (self._batch_dir / "run.log").open("a", encoding="utf-8") as stream:
                stream.write(text)
        self.log.moveCursor(self.log.textCursor().MoveOperation.End)
        self.log.insertPlainText(text)
        self.log.ensureCursorVisible()

    # ---------- 回溯清单 ----------

    def _build_results(self) -> QFrame:
        card, layout = _card("回溯清单")
        self.batches = QComboBox()
        self.batches.currentIndexChanged.connect(self._on_batch_selected)
        open_dir = QPushButton("打开文件夹")
        open_dir.setObjectName("SecondaryButton")
        open_dir.clicked.connect(self._open_dir)
        row = QHBoxLayout()
        row.addWidget(_muted("选择一批"), 0)
        row.addWidget(self.batches, 1)
        row.addWidget(open_dir)
        layout.addLayout(row)

        self.summary = _muted()
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.summary)

        self.show_filter = QComboBox()
        self.show_filter.addItems(list(SHOW_FILTERS))
        self.mode_filter = QComboBox()
        self.mode_filter.addItem("全部方式")
        self.mode_filter.addItems(list(batch.MODES.values()))
        self.show_filter.currentIndexChanged.connect(self._fill_table)
        self.mode_filter.currentIndexChanged.connect(self._fill_table)
        self.count_label = _muted()
        filters = QHBoxLayout()
        filters.addWidget(_muted("显示"), 0)
        filters.addWidget(self.show_filter)
        filters.addWidget(self.mode_filter)
        filters.addStretch(1)
        filters.addWidget(self.count_label)
        layout.addLayout(filters)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSortingEnabled(True)
        layout.addWidget(self.table, 1)
        layout.addWidget(_muted(
            "R = 这笔赚或亏了几个「止损额」；每笔止损额约为本金的 1%（每笔风险）。"
            "盈亏按每次检验本金 100 USDT 计算，未计资金费，是模型结果，不是实盘。"
        ))  # fmt: skip
        self.cases: list[batch.CaseRow] = []
        return card

    def reload_batches(self, select: Path | None = None) -> None:
        try:
            paths = batch.list_attempts(self._runs_dir)
        except (OSError, ValueError) as exc:
            self.batches.clear()
            self.show_batch(None)
            self.summary.setText(f"历史资料定位未通过核对：{exc}。原始记录未修改。")
            return
        self.batches.blockSignals(True)
        self.batches.clear()
        for p in paths:
            labels = {
                "COMPLETE": "有回放报告",
                "INTERRUPTED_OR_FAILED": "失败/中断",
                "INCOMPLETE": "未完成",
            }
            self.batches.addItem(
                p.name + " · " + labels.get(batch.attempt_status(p), "运行记录"), str(p)
            )
        self.batches.blockSignals(False)
        index = 0
        if select is not None and str(select) in [str(p) for p in paths]:
            index = [str(p) for p in paths].index(str(select))
        if paths:
            self.batches.setCurrentIndex(index)
            self._on_batch_selected(index)
        else:
            self.show_batch(None)

    def _on_batch_selected(self, index: int) -> None:
        path = self.batches.itemData(index)
        self.show_batch(Path(path) if path else None)

    def _open_dir(self) -> None:
        path = self.batches.currentData()
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def show_batch(self, batch_dir: Path | None) -> None:
        self.report = (
            batch.load_report(batch_dir)
            if batch_dir and (batch_dir / "run/BatchReport.json").is_file()
            else None
        )
        if self.report is None:
            self.cases = []
            self.summary.setText(
                "该次回验未生成完整报告。抽样、配置和日志仍保留，可打开文件夹查看；不能计为一次已完成的策略验证。"
                if batch_dir
                else "尚无回验记录。成功、失败和中断的尝试都会保留在此列表。"
            )
            self._fill_table()
            return
        self.cases = batch.case_rows(batch_dir, self.report)
        rows = batch.report_rows(batch_dir, self.report)  # 早期报告要补币种，才能按币统计
        symbols = len({c.symbol for c in self.cases})
        errors = sum(r["status"] == "ERROR" for r in rows)
        lines = [
            f"共检验 {len(rows)} 次，涉及 {symbols} 个币"
            f"（批次标签 {self.report['generation']}，出错 {errors} 次；该标签不是模型代次）。"
        ]
        for s in batch.summarize(rows):
            name = batch.MODES[s.mode]
            if not s.trades:
                lines.append(f"· {name}：检验 {s.cases} 次，没有成交。")
                continue
            lines.append(
                f"· {name}：检验 {s.cases} 次，成交 {s.trades} 笔，胜率 {s.win_rate:.0%}，"
                f"平均每笔 {s.mean_r:+.2f}R；按币平均 {s.mean_of_symbol_mean_r:+.2f}R"
                f"（有成交的 {s.symbols_with_trades} 个币里 {s.symbols_positive} 个为正），"
                f"强平 {s.liquidations} 次。"
            )  # fmt: skip
        lines.append("同一个币的多次检验不是独立样本，看效果以「按币平均」为准。")
        lines.extend(batch.review_lines(batch_dir))
        self.summary.setText("\n".join(lines))
        self._fill_table()

    def visible_cases(self) -> list[batch.CaseRow]:
        wanted = SHOW_FILTERS[self.show_filter.currentText()]
        mode = self.mode_filter.currentText()
        return [
            c for c in self.cases
            if (wanted is None or wanted(c)) and (mode == "全部方式" or c.mode == mode)
        ]  # fmt: skip

    def _fill_table(self) -> None:
        from app.financial import paint_item

        shown = self.visible_cases()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(shown))
        for r, c in enumerate(shown):
            cells = (
                SortItem(c.symbol, c.symbol),
                SortItem(_time(c.watch_start), c.watch_start.timestamp() if c.watch_start else 0),
                SortItem(c.mode, c.mode),
                SortItem(_time(c.decided_at), c.decided_at.timestamp() if c.decided_at else 0),
                SortItem(c.decision, c.decision),
                SortItem(c.outcome, c.outcome),
                SortItem(f"{c.pnl:+.2f}" if c.pnl is not None else "—", _num(c.pnl)),
                SortItem(f"{c.r:+.2f}" if c.r is not None else "—", _num(c.r)),
                SortItem(c.note, c.note),
                SortItem(
                    f"{c.modeled_return_percent:+.2f}%"
                    if c.modeled_return_percent is not None
                    else "—",
                    _num(c.modeled_return_percent),
                ),
            )
            cells[8].setToolTip(c.note)
            cells[9].setToolTip(
                "该案例模型收益率=ReplayResult.modeled_return×100；按案例冻结初始权益计算。"
                "成本不完整时不能视为净收益；未完成交易不计算。"
            )
            paint_item(cells[6], c.pnl)
            paint_item(cells[7], c.r)
            paint_item(cells[9], c.modeled_return_percent)
            for col, item in enumerate(cells):
                self.table.setItem(r, col, item)
        self.table.setSortingEnabled(True)
        self.table.sortItems(1, Qt.SortOrder.AscendingOrder)  # 默认按系统挑的时间先后
        self.table.resizeColumnsToContents()
        self.count_label.setText(f"显示 {len(shown)} / {len(self.cases)} 条")


COLUMNS = ("币种", "系统挑的时间 T（UTC）", "方式", "策略判断时刻", "判断", "结果",
           "模型盈亏（USDT）", "R", "说明", "模型收益率 %")  # fmt: skip
SHOW_FILTERS = {
    "全部": None,
    "只看成交的": lambda c: c.outcome == "已平仓",
    "只看不交易的": lambda c: c.outcome == "不交易",
    "只看其他（没入场、数据不足等）": lambda c: c.outcome not in {"已平仓", "不交易"},
}


class SortItem(QTableWidgetItem):
    """按真实数值 / 时间排序，而不是按显示的文字排序。"""

    def __init__(self, text: str, key) -> None:
        super().__init__(text)
        self._key = key

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, SortItem) and type(self._key) is type(other._key):
            return self._key < other._key
        return super().__lt__(other)


def _time(at) -> str:
    return f"{at:%Y-%m-%d %H:%M}" if at else "—"


def _num(value) -> float:
    return float(value) if value is not None else float("-inf")
