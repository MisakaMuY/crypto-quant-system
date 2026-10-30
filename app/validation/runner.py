"""新建一个 P01 单案例：校验输入、生成 request.json，并列出要依次运行的命令行步骤。

步骤见 docs/validation/local-data-bridge-v0.1.md 与 venue-cost-config-v0.2.md：
下载缺失数据 → prepare-local → plan-local-p01 → run-local。
"""

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNS_DIR = REPO_ROOT / "research-runs"
EXAMPLES = REPO_ROOT / "docs" / "validation" / "examples"
# 以下三份都是研究假设（费率、数量规则未核实），界面上如实标注
CONFIG_FILE = EXAMPLES / "unverified-research-config.json"
COST_PROFILE = EXAMPLES / "venue-cost-unverified.json"
PARAMETERS = EXAMPLES / "p01-parameters.json"

BAR_MS = 300_000  # P01 固定 5m
SPLITS = ("TRAIN", "VALIDATION", "REGRESSION")  # SEALED_OOS 走封存流程，不从这里开
MIN_HISTORY_DAYS = 21  # P01 预热需要 21 天连续 5m 历史
MIN_EVAL_HOURS = 4  # P01 默认最长持有 4 小时


@dataclass(frozen=True)
class CaseInput:
    symbol: str
    decision_at: datetime  # UTC
    history_days: int = MIN_HISTORY_DAYS
    eval_hours: int = MIN_EVAL_HOURS
    split: str = "TRAIN"
    generation: int = 1
    seed: int = 7

    @property
    def front_start(self) -> datetime:
        return self.decision_at - timedelta(days=self.history_days)

    @property
    def evaluation_end(self) -> datetime:
        return self.decision_at + timedelta(hours=self.eval_hours)


@dataclass(frozen=True)
class Step:
    key: str
    title: str
    args: tuple[str, ...]  # 传给 python 的参数，例如 ("-m", "data", ...)


def _ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def validate(case: CaseInput, now: datetime | None = None) -> list[str]:
    """返回给用户看的错误列表；空列表表示可以运行。"""
    now = now or datetime.now(UTC)
    errors = []
    if not re.fullmatch(r"[A-Z0-9]+USDT", case.symbol):
        errors.append("交易对格式应为大写的 XXXUSDT，例如 BTCUSDT")
    if case.decision_at.tzinfo is None:
        errors.append("决策时间必须带时区（UTC）")
    elif _ms(case.decision_at) % BAR_MS:
        errors.append("决策时间 T 必须对齐 5 分钟（例如 00:00、00:05）")
    if case.history_days < MIN_HISTORY_DAYS:
        errors.append(f"历史天数至少 {MIN_HISTORY_DAYS} 天（P01 预热需要）")
    if case.eval_hours < MIN_EVAL_HOURS:
        errors.append(f"评估时长至少 {MIN_EVAL_HOURS} 小时（P01 最长持有 4 小时）")
    if case.split not in SPLITS:
        errors.append(f"数据切分只能是 {' / '.join(SPLITS)}")
    if case.generation < 0 or case.seed < 0:
        errors.append("代数和种子不能为负")
    if case.decision_at.tzinfo is not None:
        # 依赖数据模块"只提供已结束月份"（data.binance.vision 的月度归档）。
        # 以后数据模块若支持当月增量数据，这里要同步放宽。
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if case.evaluation_end > month_start:
            errors.append("评估窗口必须在上个月底之前结束（数据站只提供已结束月份的数据）")
    return errors


def make_run_id(case: CaseInput, now: datetime | None = None) -> str:
    """每次运行唯一：同一案例重跑也得到新目录，旧结果永不覆盖。"""
    now = now or datetime.now(UTC)
    t = case.decision_at.astimezone(UTC)
    return f"{case.symbol}-{t:%Y%m%dT%H%MZ}-g{case.generation}-{case.split}-{now:%Y%m%d%H%M%S}"


def request_payload(case: CaseInput, run_id: str, code_version: str) -> dict:
    """LocalCaseRequest 的全部字段（不多不少）。"""
    return {
        "availability_model": "BAR_CLOSE_ASSUMED",
        "code_version": code_version,
        "decision_at_ms": _ms(case.decision_at),
        "evaluation_end_ms": _ms(case.evaluation_end),
        "front_start_ms": _ms(case.front_start),
        "generation": case.generation,
        "run_id": run_id,
        "seed": case.seed,
        "split": case.split,
        "symbol": case.symbol,
    }


def month_span(case: CaseInput) -> tuple[str, str]:
    last = case.evaluation_end - timedelta(milliseconds=1)  # 评估窗口左闭右开
    return f"{case.front_start:%Y-%m}", f"{last:%Y-%m}"


def write_request(case: CaseInput, run_dir: Path, run_id: str, code_version: str) -> Path:
    run_dir.mkdir(parents=True, exist_ok=False)
    path = run_dir / "request.json"
    payload = request_payload(case, run_id, code_version)
    path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    return path


def plan_steps(case: CaseInput, run_dir: Path, request_path: Path) -> list[Step]:
    first, last = month_span(case)
    inp, plugin = run_dir / "input", run_dir / "plugin"
    core = ("-m", "validation_core")
    return [
        Step(
            "data",
            "下载缺失数据",
            ("-m", "data", "download", "--symbols", case.symbol, "--timeframes", "5m",
             "--kinds", "trade", "mark", "funding", "--start", first, "--end", last),
        ),
        Step(
            "prepare",
            "准备案例",
            (*core, "prepare-local", "--request", str(request_path),
             "--config", str(CONFIG_FILE), "--cost-profile", str(COST_PROFILE),
             "--output", str(inp)),
        ),
        Step(
            "plan",
            "冻结 P01 判断",
            (*core, "plan-local-p01", "--case", str(inp), "--parameters", str(PARAMETERS),
             "--output", str(plugin)),
        ),
        Step(
            "run",
            "回放评估",
            (*core, "run-local", "--case", str(inp), "--frozen", str(plugin / "frozen.json"),
             "--output", str(run_dir / "results")),
        ),
    ]  # fmt: skip


def code_version() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.strip() or "unknown"


def python_executable() -> str:
    """从快捷方式启动时 sys.executable 是 pythonw.exe；子进程用同目录的 python.exe 以便收集输出。"""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if exe.name.lower() == "pythonw.exe" and console.exists() else exe)
