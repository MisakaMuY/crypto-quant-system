"""Exchange account view and demo controls; live execution has no route."""

import json
import sys
import time
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

from PySide6.QtCore import QProcess, QTimer
from PySide6.QtWidgets import QComboBox, QLabel

from app.info import explained
from app.pages.auto_trading import DEFAULT_HISTORY, AutoTradingPage
from app.resume_check import start_resume_check
from exchange.okx import ENV_FILE
from execution.launch_checks import StorageUnavailable, process_alive
from execution.okx_account import credentials_path
from execution.resume_diagnostics import resume_message
from execution.service import okx_history_path, spawn_okx_service


class OkxTradingPage(AutoTradingPage):
    def __init__(self, *, env_path: Path = ENV_FILE):
        self.exchange_mode = QComboBox()
        self.exchange_mode.addItem("欧易模拟盘 · 交易所模拟资金", "demo")
        self.exchange_mode.addItem("欧易实盘 · 仅查询，自动下单未开放", "live")
        self.account_read = None
        self._launch_failure = None
        self.venue_label = "欧易模拟盘 · 与本地虚拟盘分开"
        super().__init__(
            DEFAULT_HISTORY.with_name("okx-unconnected.local.sqlite3"),
            env_path=credentials_path(env_path),
        )
        self._follow_service = True
        self.content_layout.itemAt(0).widget().setText("欧易自动交易")
        self.content_layout.insertWidget(
            1,
            explained(
                self.exchange_mode,
                "欧易账户模式",
                "欧易模拟盘使用交易所虚拟资金，可以单独启动研究模拟服务。实盘目前只读取资金，不提供自动下单入口。两种模式使用独立凭证，不会混用本地虚拟盘记录。",
            ),
        )
        self.content_layout.removeItem(self.reads)
        self.content_layout.insertLayout(2, self.reads)
        self.balance_label.setText("尚未读取所选模式的账户。只在点击“读取所选账户资金”后查询。")
        self.balance_label.setWordWrap(True)
        self.pnl_label.setText("账户未实现盈亏：未读取；程序已平净收益尚未核验。")
        self.status.setText("模拟研究观察：可收集收益不足成本的信号；费用、单笔风险与止损照常检查。实盘仅查询。")
        self._syncing_settings = True
        self.allocation_mode.clear()
        self.allocation_mode.addItem("欧易执行初版 · 最多1仓", 1)
        self._syncing_settings = False
        self.allocation_help.setText(
            "欧易适配器当前仅支持单仓。五仓模式在本地虚拟盘验证；所选账户的可用资金仍需扣除你的投入上限及风控预留。"
        )
        self.runtime_status.setText("尚未启动欧易模拟账户交易。账户查询成功不等于已获策略准入。")
        self.start_button.setText("开始欧易模拟自动交易")
        self.start_button.setEnabled(False)
        self.check_button.setText("读取所选账户资金")
        self.account_exposure_label = QLabel(
            "交易所账户持仓/挂单：尚未读取；下方持仓表仅显示程序跟踪的仓位。"
        )
        self.account_exposure_label.setWordWrap(True)
        self.content_layout.insertWidget(3, self.account_exposure_label)
        self.acceptance_label = QLabel("工程验收：尚无完整开仓、交易所止损、平仓与结算记录。")
        self.acceptance_label.setWordWrap(True)
        self.details_layout.addWidget(self.acceptance_label)
        self.exchange_mode.currentIndexChanged.connect(self.mode_changed_selection)
        self._account_timer = QTimer(self)
        self._account_timer.timeout.connect(self._refresh_visible_account)
        self._account_timer.start(15_000)
        self.poll_service()

    def _refresh_visible_account(self):
        if self.isVisible() and self.account_read and self.account_read.get("connected"):
            self.check_connection()

    def session_path(self):
        if hasattr(self, "exchange_mode") and self.exchange_mode.currentData() == "demo":
            path = okx_history_path()
            if path is None and self.account_read and self.account_read.get("connected"):
                candidate = Path(self.account_read["history_path"])
                path = candidate if candidate.is_file() else None
            return path
        return None

    def refresh_history(self):
        if self.exchange_mode.currentData() == "live":
            self.table.setRowCount(0)
            return
        path = self.session_path()
        if path is not None:
            self.history_path = path
        super().refresh_history()

    def mode_changed_selection(self):
        self.account_read = None
        self.acceptance_label.setText("工程验收：仅显示所选欧易模拟账户的独立验收记录。")
        self.account_exposure_label.setText("交易所账户持仓/挂单：切换模式后需重新读取。")
        self.positions.setRowCount(0)
        self.candidates.setRowCount(0)
        self.table.setRowCount(0)
        self.balance_label.setText("账户模式已切换，请点击“读取所选账户资金”。")
        self.pnl_label.setText("账户未实现盈亏：未读取；程序已平净收益尚未核验。")
        self.start_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.status.setText(
            "实盘仅查询，自动下单未开放。"
            if self.exchange_mode.currentData() == "live"
            else "欧易模拟盘：尚未读取账户。"
        )
        self.poll_service()

    def check_connection(self):
        if self._check_process is not None:
            return
        mode = self.exchange_mode.currentData()
        self.check_button.setEnabled(False)
        self.exchange_mode.setEnabled(False)
        process = QProcess(self)
        self._check_process = process
        process.setWorkingDirectory(str(Path(__file__).resolve().parents[2]))
        process.setProgram(sys.executable)
        process.setArguments(
            ["-m", "execution", "okx-account", "--mode", mode, "--env-file", str(self.env_path)]
        )

        def finished(*_args):
            if self._check_process is not process:
                return
            try:
                report = json.loads(bytes(process.readAllStandardOutput()).decode("utf-8"))
                if report.get("kind") != "OKX_ACCOUNT_READ_ONLY_V1" or report.get("mode") != mode:
                    raise ValueError("Unexpected account report")
                self.account_read = report
                exposure = report.get("exposure") or {}
                if mode == "demo" and exposure.get("complete"):
                    positions = exposure["positions"]
                    detail = "；".join(
                        f"{p['instrument']} 净合约数{p['signed_contracts']}（归属待核对）"
                        for p in positions
                    )
                    self.account_exposure_label.setText(
                        f"交易所账户持仓 {len(positions)} 项；"
                        + (
                            "有待核对挂单。"
                            if exposure["pending_orders_present"]
                            else "未观察到挂单。"
                        )
                        + detail
                        + " 下方仅显示程序跟踪仓位，空表不代表交易所空仓。"
                    )
                elif mode == "demo":
                    self.account_exposure_label.setText(
                        "交易所账户持仓/挂单读取不完整，不能判断空仓；不会自动接管或平仓。"
                    )
                if report["connected"]:
                    self.balance_label.setText(
                        f"{'欧易模拟盘' if mode == 'demo' else '欧易实盘'}："
                        f"USDT权益 {Decimal(report['equity_usdt']):.4f}；"
                        f"可用 {Decimal(report['available_usdt']):.4f}。"
                        "总投入上限由你设置，程序不会自动使用全部账户资金。"
                    )
                    upl = report.get("unrealized_pnl_usdt")
                    self.pnl_label.setText(
                        "账户未实现盈亏 "
                        + (f"{Decimal(upl):+.4f} USDT" if upl is not None else "未知")
                        + "；页面打开时约15秒刷新。包含账户其他交易，不等于本程序策略收益；"
                        "程序已平净收益尚未核验。"
                    )
                    self.status.setText(
                        "账户已读取；启动前仍会重新核对风险、仓位、费用和保护。"
                        if mode == "demo"
                        else "实盘账户只读完成；没有下单权限入口。"
                    )
                else:
                    hints = {
                        "LIVE_READ_CREDENTIALS_MISSING": (
                            "尚未配置专用实盘只读凭证，未尝试使用模拟盘凭证连接实盘。"
                        ),
                        "DEMO_CREDENTIALS_MISSING": "本机尚未配置欧易模拟盘凭证。",
                        "API_PERMISSIONS_UNSAFE_OR_UNKNOWN": "账户权限不符合要求，拒绝继续。",
                    }
                    self.balance_label.setText(
                        hints.get(
                            report.get("reason"),
                            "账户读取未完成：" + report.get("reason", "UNKNOWN"),
                        )
                    )
                self.poll_service()
            except (ValueError, UnicodeError, KeyError):
                self.status.setText("账户查询未完成，自动下单保持停用。")
            finally:
                self._check_process = None
                process.deleteLater()
                self.check_button.setEnabled(True)
                self.exchange_mode.setEnabled(True)

        process.finished.connect(finished)
        process.errorOccurred.connect(
            lambda _error: (
                finished() if process.state() == QProcess.ProcessState.NotRunning else None
            )
        )
        process.start()

    def poll_service(self):
        if not hasattr(self, "start_button"):
            return
        mode = self.exchange_mode.currentData()
        if mode == "live":
            self.edit_settings_button.setEnabled(False)
            for control in self.setting_controls():
                control.setEnabled(False)
            self.start_button.setEnabled(False)
            self.resume_button.setEnabled(False)
            self.stop_button.setEnabled(False)
            self.runtime_status.setText(
                "实盘自动交易未开放：需完成策略正式准入、模拟盘验收及后续实盘授权。当前仅可读取资金。"
            )
            return
        self.edit_settings_button.setEnabled(True)
        super().poll_service()
        path = self.session_path()
        if path:
            from execution.runtime_store import RuntimeStore

            snapshot = RuntimeStore(path).snapshot() or {}
            last_check = RuntimeStore(path).cached("last-resume-check")
            if last_check and self._resume_process is None:
                at = datetime.fromtimestamp(last_check["checked_at_ms"] / 1000, UTC)
                self.resume_result_label.setText(
                    f"最近检查 {at:%Y-%m-%d %H:%M:%S} UTC："
                    + resume_message(last_check)
                    + "（历史检查结果；启动前仍会重新核验。）"
                )
            if hasattr(self, "acceptance_label"):
                acceptance = RuntimeStore(path).cached("engineering-acceptance-result")
                if acceptance and acceptance.get("success") is True:
                    net = Decimal(acceptance["settlement"]["net_pnl"])
                    self.acceptance_label.setText(
                        "工程验收已完成：BTC永续最小单已成交、交易所止损已核验、"
                        f"已平仓并核对费用；净结果 {net:+.10f} USDT。"
                        "这是独立工程测试，不是量策盈利成绩；自动策略运行状态另行核对。"
                    )
            if snapshot.get("controller_state") == "HALTED_WITH_EXPOSURE":
                self.runtime_status.setText(
                    "账户持仓或挂单尚未与程序账本核对，已阻止新开仓。"
                    "程序跟踪表为空也可能有账户原有持仓；请先读取账户持仓详情。"
                    "不会自动接管、平仓或解除风控。"
                )
        report = self.account_read or {}
        active = self.stop_button.isEnabled()
        permitted = (
            report.get("connected") is True
            and report.get("mode") == "demo"
            and report.get("account_mode") == "2"
            and report.get("position_mode") == "net_mode"
            and report.get("trade_permission") is True
            and self.margin_mode.currentData() == "isolated"
            and 0 <= time.time_ns() // 1_000_000 - report.get("observed_at_ms", 0) < 60_000
        )
        self.start_button.setEnabled(permitted and not active)
        if (
            report.get("connected")
            and not active
            and time.time_ns() // 1_000_000 - report.get("observed_at_ms", 0) >= 60_000
        ):
            self.status.setText("账户信息已超过1分钟，请重新读取后再启动；启动时仍会独立复核风控。")
        self.resume_button.setText("人工复核后恢复" if active else "检查启动条件（只读）")
        self.resume_button.setEnabled(path is not None and self._resume_process is None)
        self.refresh_overview()
        self.exchange_mode.setEnabled(
            not active and self._check_process is None and self._resume_process is None
        )
        self._show_launch_state()

    def _show_launch_state(self):
        requested = self._launch_requested_ms
        if requested is not None:
            snapshot = getattr(self, "_summary_snapshot", {}) or {}
            if (
                snapshot.get("pid") == self._service_pid
                and snapshot.get("started_at_ms", 0) >= requested
                and snapshot.get("heartbeat_ms", 0) >= requested
            ):
                self._launch_requested_ms = None
            elif process_alive(self._service_pid) is False:
                self._launch_requested_ms = None
                self._launch_failure = (
                    "本次后台启动后已退出，尚未确认运行成功。请检查应用数据目录下的service-logs；"
                    "页面中的旧记录不代表本次已启动。"
                )
            else:
                self.start_button.setEnabled(False)
                elapsed = time.time_ns() // 1_000_000 - requested
                self._launch_notice(
                    "本次启动超过1分钟仍未确认；保留等待，防止重复启动。旧运行记录不是本次结果。"
                    if elapsed > 60_000 else "正在等待本次后台确认启动，尚未确认可以开仓。",
                    "启动待核对" if elapsed > 60_000 else "正在启动",
                )
                self.exchange_mode.setEnabled(False)
                return
        if self._launch_failure:
            self._launch_notice(self._launch_failure, "启动未完成")

    def _launch_notice(self, text, title):
        self.runtime_status.setText(text)
        if hasattr(self, "overview"):
            self.overview.state.setText(title)
            self.overview.reason.setText(text)

    def record_resume_result(self, result):
        from execution.runtime_store import RuntimeStore

        path = self.session_path()
        if path is None:
            return
        report = {
            key: result[key]
            for key in (
                "ok",
                "reason",
                "preflight_only",
                "daily_loss_fraction",
                "unclassified_bill_types",
                "ignore_simulation_circuit",
            )
            if key in result
        }
        report["checked_at_ms"] = time.time_ns() // 1_000_000
        RuntimeStore(path).rolling_cache("last-resume-check", report)

    def amount_limit(self):
        report = self.account_read or {}
        if (
            self.exchange_mode.currentData() == "demo"
            and report.get("connected") is True
            and report.get("mode") == "demo"
            and 0 <= time.time_ns() // 1_000_000 - report.get("observed_at_ms", 0) < 60_000
        ):
            available = Decimal(report.get("available_usdt", "NaN"))
            if available.is_finite() and available >= 1:
                ceiling = available.quantize(Decimal(".01"), rounding=ROUND_FLOOR)
                return min(self.amount.maximum(), float(ceiling))
        return super().amount_limit()

    def start_service(self):
        if not self._margin_supported():
            return
        if not self.start_button.isEnabled() or self.exchange_mode.currentData() != "demo":
            return
        self.amount.interpretText()
        self._commit_amount()
        report = self.account_read or {}
        if Decimal(str(self.amount.value())) > Decimal(report.get("available_usdt", "0")):
            self.status.setText("总投入超过所选模拟账户可用资金，请降低金额。")
            return
        self._follow_service = True
        self._launch_failure = None
        requested = time.time_ns() // 1_000_000
        try:
            self._service_pid = spawn_okx_service(
                self.env_path,
                Decimal(str(self.amount.value())),
                self.leverage.value(),
                universe_mode=self.universe_mode.currentData(),
                **(
                    {"ignore_simulation_circuit": True}
                    if self.circuit_mode.currentData() is True
                    else {}
                ),
            )
        except StorageUnavailable as exc:
            self._launch_failure = f"服务未启动：本机账本或数据目录无法写入。位置：{exc.path}"
            self._launch_notice(self._launch_failure, "账本无法写入")
            return
        except (OSError, RuntimeError, ValueError):
            self._launch_failure = "服务未启动：后台进程创建失败，请检查应用启动日志。"
            self._launch_notice(self._launch_failure, "启动失败")
            return
        self._editing_settings = False
        self.cancel_settings_button.setEnabled(False)
        self.start_button.setEnabled(False)
        self._launch_requested_ms = requested
        self._launch_notice(
            "正在启动欧易模拟服务，重新核对账户和风控；尚不能视为已开仓。", "正在启动"
        )

    def resume_service(self):
        if self.exchange_mode.currentData() != "demo" or self._resume_process is not None:
            return
        arguments = [
            "-m",
            "execution",
            "okx-resume",
            "--mode",
            "demo",
            "--env-file",
            str(self.env_path),
        ]
        if not self.stop_button.isEnabled():
            arguments.append("--check-only")
            arguments.extend(
                [
                    "--ignore-simulation-circuit",
                    "true" if self.circuit_mode.currentData() is True else "false",
                ]
            )
        start_resume_check(self, arguments)
