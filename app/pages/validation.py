"""「历史回溯验证」页面：新建 P01 单案例，在后台进程中依次运行，再展示结果。

界面只调用命令行（python -m data / python -m validation_core），只读取 JSON 产物；
不 import 验证核心的内部类（对应 DeepSeek 在 PR #7 提的接口边界）。
"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from PySide6.QtCore import (
    QDate,
    QDateTime,
    QProcess,
    QProcessEnvironment,
    Qt,
    QTime,
    QTimeZone,
    QUrl,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.validation import runner
from app.validation.results import (
    RunSummary,
    bar_counts,
    explain,
    fmt_ratio,
    fmt_usdt,
    list_runs,
    load_summary,
    null_note,
    position_text,
    r_text,
)

STEP_ICONS = {"wait": "○", "run": "◐", "ok": "✓", "fail": "✕", "skip": "–"}
NOTICE = (
    "单案例研究结果，不是策略准入证据（AGENTS.md 第 6 节）。"
    "手续费、数量规则、资金费均为研究假设；历史数据来自币安，目标交易所为欧易。"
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


class ValidationPage(QWidget):
    def __init__(self, runs_dir: Path = runner.RUNS_DIR) -> None:
        super().__init__()
        self._runs_dir = runs_dir
        self._steps: list[runner.Step] = []
        self._step_index = -1
        self._run_dir: Path | None = None
        self._proc: QProcess | None = None

        title = QLabel("单点调试（开发用）")
        title.setObjectName("PageTitle")
        desc = QLabel(
            "开发调试用：手动指定一个币和一个时间点，看策略在那一刻怎么判断。"
            "正式的回溯请看「历史回溯」页，那里的币和时间都由系统随机挑选。"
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

        self.reload_runs()

    # ---------- 新建案例 ----------

    def _build_form(self) -> QFrame:
        card, layout = _card("新建案例")
        card.setFixedWidth(360)

        self.symbol = QLineEdit("BTCUSDT")
        self.decision_at = QDateTimeEdit()
        self.decision_at.setTimeZone(QTimeZone.utc())
        self.decision_at.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.decision_at.setCalendarPopup(True)
        # 显式用 UTC 构造；直接传带时区的 datetime 会被当成本地时间（UTC+8）
        self.decision_at.setDateTime(QDateTime(QDate(2024, 1, 22), QTime(0, 0), QTimeZone.utc()))
        self.strategy = QComboBox()
        for key, (name, *_rest) in runner.STRATEGIES.items():
            self.strategy.addItem(name, key)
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
        self.leverage_hint = _muted()
        self.leverage.valueChanged.connect(self._update_leverage_hint)
        self._update_leverage_hint(self.leverage.value())
        self.history_days = QSpinBox()
        self.history_days.setRange(runner.MIN_HISTORY_DAYS, 365)
        self.eval_hours = QSpinBox()
        self.eval_hours.setRange(runner.MIN_EVAL_HOURS, 72)
        self.eval_hours.setValue(runner.CaseInput("X", datetime.now(UTC)).eval_hours)
        self.split = QComboBox()
        self.split.addItems(runner.SPLITS)
        self.generation = QSpinBox()
        self.generation.setRange(0, 999)
        self.generation.setValue(1)
        self.seed = QSpinBox()
        self.seed.setRange(0, 2_000_000_000)
        self.seed.setValue(7)

        form = QFormLayout()
        form.setSpacing(8)
        form.addRow("交易对", self.symbol)
        form.addRow("决策时间 T（UTC）", self.decision_at)
        form.addRow("策略", self.strategy)
        form.addRow("每笔风险（占权益）", self.risk_pct)
        form.addRow("杠杆上限（逐仓）", self.leverage)
        form.addRow("", self.leverage_hint)
        form.addRow("历史天数", self.history_days)
        form.addRow("评估时长（小时）", self.eval_hours)
        form.addRow("数据切分", self.split)
        form.addRow("代数", self.generation)
        form.addRow("种子", self.seed)
        layout.addLayout(form)
        layout.addWidget(
            _muted(
                "5 分钟 · 本金 100 USDT · 逐仓。仓位 = 止损时亏掉"
                "「每笔风险」，且名义仓位不超过本金 × 杠杆；止损必须在强平价之前。"
                f"风险 {runner.RISK_PCT_MIN}%–{runner.RISK_PCT_MAX}%、"
                f"杠杆 {runner.LEVERAGE_MIN}–{runner.LEVERAGE_MAX} 倍是风控红线范围。"
            )
        )

        self.start_button = QPushButton("开始验证")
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
        for key, name in (("data", "下载缺失数据"), ("prepare", "准备案例"),
                          ("plan", "冻结 P01 判断"), ("run", "回放评估")):  # fmt: skip
            label = _muted(f"{STEP_ICONS['wait']}  {name}")
            self.step_labels[key] = label
            layout.addWidget(label)

        self.log = QPlainTextEdit()
        self.log.setObjectName("Editor")
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("运行日志")
        layout.addWidget(self.log, 1)
        return card

    def _update_leverage_hint(self, leverage: int) -> None:
        distance = runner.liquidation_distance(leverage)
        text = f"价格反向走约 {distance:.1%} 就会强平；止损必须比这更近，否则不开仓"
        if leverage > runner.LEVERAGE_DEFAULT:
            text += "。杠杆越高，同样仓位放的保证金越少，并不会让 1% 风险的收益变多"
        self.leverage_hint.setText(text)

    def case_input(self) -> runner.CaseInput:
        t = self.decision_at.dateTime().toSecsSinceEpoch()
        return runner.CaseInput(
            symbol=self.symbol.text().strip().upper(),
            decision_at=datetime.fromtimestamp(t, UTC),
            history_days=self.history_days.value(),
            eval_hours=self.eval_hours.value(),
            split=self.split.currentText(),
            generation=self.generation.value(),
            seed=self.seed.value(),
            strategy=self.strategy.currentData(),
            risk_pct=Decimal(f"{self.risk_pct.value():.1f}"),
            leverage=self.leverage.value(),
        )

    def start(self) -> None:
        case = self.case_input()
        errors = runner.validate(case)
        if errors:
            self.form_error.setText("；".join(errors))
            return
        self.form_error.setText("")
        run_id = runner.make_run_id(case)
        self._run_dir = self._runs_dir / run_id
        request = runner.write_request(case, self._run_dir, run_id, runner.code_version())
        self._steps = runner.plan_steps(case, self._run_dir, request)
        self._step_index = -1
        self.log.clear()
        self._log(f"案例 {run_id}\n目录 {self._run_dir}\n")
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
        proc.readyReadStandardOutput.connect(
            lambda: self._log(bytes(proc.readAllStandardOutput()).decode("utf-8", "replace"))
        )
        proc.finished.connect(self._on_step_finished)
        self._proc = proc
        proc.start(runner.python_executable(), list(step.args))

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
            self._log("\n已取消。\n")
        self._finish(ok=False)

    def _finish(self, ok: bool) -> None:
        self._proc = None
        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.reload_runs(select=self._run_dir if ok else None)

    def _set_step(self, step: runner.Step, state: str) -> None:
        self.step_labels[step.key].setText(f"{STEP_ICONS[state]}  {step.title}")

    def _log(self, text: str) -> None:
        self.log.moveCursor(self.log.textCursor().MoveOperation.End)
        self.log.insertPlainText(text)
        self.log.ensureCursorVisible()

    # ---------- 结果 ----------

    def _build_results(self) -> QFrame:
        card, layout = _card("结果")

        self.runs = QComboBox()
        self.runs.currentIndexChanged.connect(self._on_run_selected)
        open_dir = QPushButton("打开文件夹")
        open_dir.setObjectName("SecondaryButton")
        open_dir.clicked.connect(self._open_dir)
        row = QHBoxLayout()
        row.addWidget(_muted("历史运行"), 0)
        row.addWidget(self.runs, 1)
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

    def reload_runs(self, select: Path | None = None) -> None:
        paths = list_runs(self._runs_dir)
        self.runs.blockSignals(True)
        self.runs.clear()
        for p in paths:
            self.runs.addItem(p.name, str(p))
        self.runs.blockSignals(False)
        index = next((i for i, p in enumerate(paths) if select is not None and p == select), 0)
        if paths:
            self.runs.setCurrentIndex(index)
            self._on_run_selected(index)
        else:
            self.show_summary(None)

    def _on_run_selected(self, index: int) -> None:
        path = self.runs.itemData(index)
        self.show_summary(load_summary(Path(path)) if path else None)

    def _open_dir(self) -> None:
        path = self.runs.currentData()
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def show_summary(self, s: RunSummary | None) -> None:
        while self.result_layout.count():
            item = self.result_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.summary = s
        if s is None:
            self.result_layout.addWidget(
                _muted("还没有运行结果。在左边新建一个案例并点「开始验证」。")
            )
            self.result_layout.addStretch(1)
            return

        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(6)
        modeled_null = null_note(s.status)  # 模型收益不含资金费，null 与成本无关
        net_null = null_note(s.status, s.cost_complete)
        rows = [
            ("交易对 / 决策时间", f"{s.symbol} · {s.decision_at:%Y-%m-%d %H:%M} UTC"),
            ("切分 / 代数", f"{s.split} · 第 {s.generation} 代"),
            ("策略", s.strategy),
            ("P01 判断", s.decision),
            ("判断理由", "；".join(explain(c) for c in s.plan_reasons)),
            ("回放状态", s.status),
            ("仓位", position_text(s)),
            ("R 倍数", r_text(s)),
            ("模型收益率", fmt_ratio(s.modeled_return, modeled_null)),
            ("模型盈亏", fmt_usdt(s.modeled_pnl, modeled_null)),
            ("净收益率", fmt_ratio(s.net_return, net_null)),
            ("净盈亏", fmt_usdt(s.net_pnl, net_null)),
            ("成本完整", "是" if s.cost_complete else "否"),
            ("账本事件", str(s.ledger_events)),
            ("回放说明", "；".join(explain(c) for c in s.replay_reasons)),
        ]
        for r, (key, value) in enumerate(rows):
            k = _muted(key)
            v = QLabel(value)
            v.setObjectName("ResultValue")
            v.setWordWrap(True)
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(k, r, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(v, r, 1)
        grid.setColumnStretch(1, 1)
        self.result_layout.addLayout(grid)

        self.result_layout.addSpacing(10)
        self.result_layout.addWidget(_muted("滑点敏感性（同一冻结判断，只改成本压力）"))
        for sc in s.scenarios:
            self.result_layout.addWidget(
                QLabel(
                    f"{sc.slippage_bps} bps · {sc.status}"
                    f" · 模型 {fmt_ratio(sc.modeled_return, null_note(sc.status))}"
                    f" · 净 {fmt_ratio(sc.net_return, null_note(sc.status, s.cost_complete))}"
                )
            )

        self.result_layout.addSpacing(10)
        self.result_layout.addWidget(_muted(f"数据根数（请求 / 实有）：{bar_counts(s)}"))

        self.result_layout.addSpacing(10)
        self.result_layout.addWidget(_muted("本案例的已知限制（来自 LocalDataReceipt，全部列出）"))
        for code in s.limitations:
            item = QLabel(f"·  {explain(code)}")
            item.setWordWrap(True)
            self.result_layout.addWidget(item)
        self.result_layout.addStretch(1)
