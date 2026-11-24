"""批量回测：组装三条命令（候选窗口 → 抽样冻结 → 批量运行），读取批次报告做汇总。

和单案例页一样，只调用命令行、只读 JSON 产物，不 import 验证核心的内部类。
"""

import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from app.validation import runner

MODES = {"IMMEDIATE": "即时", "CONDITIONAL": "条件", "SCAN": "盯盘"}
STRATEGIES = {
    "ADAPTIVE_V2_5M": "★ 智能自选 v2 (29策略)",
    "P01_DUAL_5M": "P01 趋势突破",
    "P01_DUAL_CONFIRM_5M": "P01 回踩确认",
    "STR004_TREND_PULLBACK_5M_RESEARCH": "STR004 趋势回踩",
    "STR005_BREAKOUT_PULLBACK_5M_RESEARCH": "STR005 突破回踩",
    "STR011_RANGE_5M_RESEARCH": "STR011 区间回归",
    "STR017_FALSE_BREAK_15M_RESEARCH": "STR017 假突破",
    "STR023_NR7_BREAKOUT_5M_RESEARCH": "STR023 NR7突破",
    "STR036_SHORT_HORIZON_5M_RESEARCH": "STR036 多因子",
}
# 决策 0011：训练 / 验证各自只能用自己的时间段；最终考试（2026-01 至 09）不从这里跑。
# REGRESSION 是在训练期里重测旧窗口。
SPLIT_PERIODS = {
    "TRAIN": ("2021-01", "2024-12"),
    "VALIDATION": ("2025-01", "2025-12"),
    "REGRESSION": ("2021-01", "2024-12"),
}
ENTRY_PLUS_HOLD_HOURS = 5  # 条件模式等 1 小时 + 最长持有 4 小时，向上取整
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
PROGRESS = re.compile(r"PROGRESS (\d+)/(\d+)")


@dataclass(frozen=True)
class BatchInput:
    pool: Path
    first_month: str
    last_month: str
    split: str = "TRAIN"
    count: int = 30
    windows_per_symbol: int = 3
    modes: tuple[str, ...] = ("IMMEDIATE", "CONDITIONAL", "SCAN")
    scan_hours: int = 24
    risk_pct: Decimal = runner.RISK_PCT_DEFAULT
    leverage: int = runner.LEVERAGE_DEFAULT
    seed: int = 7
    generation: int = 1
    strategies: tuple[str, ...] = tuple(STRATEGIES)

    @property
    def eval_hours(self) -> int:
        """评估窗口要盖住"盯盘时长 + 入场等待 + 最长持有"；没有盯盘就 6 小时。"""
        watch = self.scan_hours if "SCAN" in self.modes else 1
        return watch + ENTRY_PLUS_HOLD_HOURS


def default_pool() -> Path | None:
    """数据目录里最新的候选池文件（python -m data pool 生成）。"""
    from data.config import load_config

    folder = load_config().store_dir / "binance_um" / "universe"
    pools = sorted(folder.rglob("pool_top*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    return pools[0] if pools else None


def validate(b: BatchInput, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(UTC)
    errors = []
    if not b.pool.is_file():
        errors.append("找不到候选池文件，请先运行 python -m data pool")
    if not (MONTH.fullmatch(b.first_month) and MONTH.fullmatch(b.last_month)):
        errors.append("月份格式应为 YYYY-MM")
    elif b.first_month > b.last_month:
        errors.append("起始月份不能晚于结束月份")
    elif b.last_month >= f"{now:%Y-%m}":
        errors.append("结束月份必须早于本月（数据只到上个完整月份）")
    elif b.split in SPLIT_PERIODS:
        low, high = SPLIT_PERIODS[b.split]
        if not low <= b.first_month <= b.last_month <= high:
            errors.append(f"{b.split} 只能用 {low} 至 {high} 的数据（决策 0011）")
    elif b.split == "FORWARD_RESEARCH" and b.first_month < "2026-10":
        errors.append("FORWARD_RESEARCH 只能从2026-10开始，不解封1–9月")
    if b.split not in runner.SPLITS:
        errors.append(f"数据切分只能是 {' / '.join(runner.SPLITS)}")
    if not 1 <= b.count <= 500 or not 1 <= b.windows_per_symbol <= 5:
        errors.append("币数 1–500，每币窗口 1–5")
    if not b.modes or not set(b.modes) <= set(MODES):
        errors.append("至少选一种模式")
    if not b.strategies or not set(b.strategies) <= set(STRATEGIES):
        errors.append("至少选一个研究策略，且必须是已登记的研究策略")
    if "SCAN" in b.modes and not 1 <= b.scan_hours <= 168:
        errors.append("盯盘时长 1–168 小时")
    if not runner.RISK_PCT_MIN <= Decimal(b.risk_pct) <= runner.RISK_PCT_MAX:
        errors.append(
            f"每笔风险只能在 {runner.RISK_PCT_MIN}% 到 {runner.RISK_PCT_MAX}% 之间（风控红线）"
        )
    if not runner.LEVERAGE_MIN <= b.leverage <= runner.LEVERAGE_MAX:
        errors.append(
            f"杠杆只能在 {runner.LEVERAGE_MIN} 到 {runner.LEVERAGE_MAX} 倍之间（风控红线）"
        )
    return errors


def make_batch_id(b: BatchInput, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    return f"batch-g{b.generation}-{b.split}-{b.first_month}_{b.last_month}-{now:%Y%m%d%H%M%S}"


def write_config(b: BatchInput, batch_dir: Path) -> Path:
    batch_dir.mkdir(parents=True, exist_ok=False)
    case = runner.CaseInput("BATCH", datetime.now(UTC), risk_pct=b.risk_pct, leverage=b.leverage)
    path = batch_dir / "config.json"
    path.write_text(json.dumps(runner.config_payload(case), sort_keys=True, indent=2) + "\n",
                    encoding="utf-8")  # fmt: skip
    (batch_dir / "BatchInput.json").write_text(
        json.dumps(asdict(b), default=str, indent=2), encoding="utf-8"
    )
    return path


def plan_steps(
    b: BatchInput, batch_dir: Path, config: Path, code_version: str
) -> list[runner.Step]:
    core = ("-m", "validation_core")
    candidates, spec = batch_dir / "candidates.json", batch_dir / "spec.json"
    scan = ("--scan-hours", str(b.scan_hours)) if "SCAN" in b.modes else ()
    from research.evidence import REGISTRY

    isolation = ("--observed-sources", str(REGISTRY)) if REGISTRY.is_file() else ()
    return [
        runner.Step("candidates", "生成候选窗口（按时点币池）",
                    (*core, "pool-candidates", "--pool", str(b.pool),
                     "--first-month", b.first_month, "--last-month", b.last_month,
                     "--split", b.split, "--history-days", str(runner.MIN_HISTORY_DAYS),
                     "--eval-hours", str(b.eval_hours), "--seed", str(b.seed),
                     "--output", str(candidates))),
        runner.Step("sample", "随机抽样并冻结批次",
                    (*core, "sample-generation", "--candidates", str(candidates),
                     "--count", str(b.count), "--seed", str(b.seed),
                     "--generation", str(b.generation), "--code-version", code_version,
                     "--universe-source", b.pool.stem, "--config", str(config),
                     "--cost-profile", str(runner.COST_PROFILE),
                     "--windows-per-symbol", str(b.windows_per_symbol),
                     "--modes", *b.modes, "--strategies", *b.strategies,
                     *scan, *isolation, "--output", str(spec))),
        runner.Step("run", "批量回放",
                    (*core, "run-generation", "--spec", str(spec),
                     "--output", str(batch_dir / "run"))),
        runner.Step("feedback", "汇总失败并登记下一轮待办",
                    ("-m","execution","feedback-review","--batch",str(batch_dir/"run"),
                     "--output",str(batch_dir/"feedback"))),
    ]  # fmt: skip


def parse_progress(text: str) -> tuple[int, int] | None:
    found = PROGRESS.findall(text)
    return (int(found[-1][0]), int(found[-1][1])) if found else None


def list_batches(root: Path) -> list[Path]:
    """有完整报告的批次目录，最新的在前。"""
    from research.locations import ArchiveLocations

    done = [
        p for p in ArchiveLocations().catalogue(root) if (p / "run" / "BatchReport.json").exists()
    ]
    return sorted(done, key=lambda p: (p / "run" / "BatchReport.json").stat().st_mtime,
                  reverse=True)  # fmt: skip


def list_attempts(root: Path) -> list[Path]:
    """Preserve visibility of rejected, interrupted and completed attempts alike."""
    from research.locations import ArchiveLocations

    paths = [
        p
        for p in ArchiveLocations().catalogue(root)
        if p.is_dir()
        and any(
            (p / name).is_file()
            for name in ("BatchInput.json", "config.json", "run/BatchReport.json")
        )
    ]
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)


def attempt_status(root: Path) -> str:
    path = root / "AttemptState.json"
    try:
        return json.loads(path.read_bytes())["status"]
    except (OSError, ValueError, KeyError):
        return "COMPLETE" if (root / "run/BatchReport.json").is_file() else "INCOMPLETE"


@dataclass
class ModeSummary:
    mode: str
    cases: int = 0
    status: Counter = field(default_factory=Counter)
    trades: int = 0
    win_rate: Decimal | None = None
    mean_r: Decimal | None = None
    mean_of_symbol_mean_r: Decimal | None = None
    symbols_with_trades: int = 0
    symbols_positive: int = 0
    liquidations: int = 0


def summarize(rows: list[dict]) -> list[ModeSummary]:
    """按模式汇总；R 先按币平均再跨币平均（同一币的多个窗口不是独立样本）。"""
    out = []
    for mode in MODES:
        subset = [r for r in rows if r.get("mode") == mode]
        if not subset:
            continue
        s = ModeSummary(mode, len(subset), Counter(r["status"] for r in subset))
        closed = [r for r in subset if r["status"] == "CLOSED" and r.get("r_multiple") is not None]
        if closed:
            values = [Decimal(r["r_multiple"]) for r in closed]
            per_symbol = defaultdict(list)
            for r, v in zip(closed, values, strict=True):
                per_symbol[r.get("symbol")].append(v)
            means = [sum(v) / len(v) for v in per_symbol.values()]
            s.trades = len(values)
            s.win_rate = Decimal(sum(v > 0 for v in values)) / len(values)
            s.mean_r = sum(values) / len(values)
            s.mean_of_symbol_mean_r = sum(means) / len(means)
            s.symbols_with_trades = len(means)
            s.symbols_positive = sum(m > 0 for m in means)
            s.liquidations = sum("LIQUIDATED" in r["reason_codes"] for r in closed)
        out.append(s)
    return out


def load_report(batch_dir: Path) -> dict:
    from research.locations import ArchiveLocations

    batch_dir = ArchiveLocations().resolve(batch_dir)
    spec = batch_dir / "run" / "GenerationSpec.json"
    if spec.is_file() and any(
        job.get("split") == "SEALED_OOS" for job in json.loads(spec.read_bytes())["jobs"]
    ):
        raise ValueError("封存批次不能通过研究页面打开")
    return json.loads((batch_dir / "run" / "BatchReport.json").read_text(encoding="utf-8"))


def sampling_capacity(batch_dir: Path, requested: int) -> str | None:
    rows = json.loads((batch_dir / "candidates.json").read_bytes())
    available = len({row["symbol"] for row in rows})
    if requested > available:
        return (
            f"要求抽{requested}个不同币，但当前时段只有{available}个合格币。"
            "请降低抽币数后重试；程序不会重复币种来凑数。"
        )
    return None


def review_lines(batch_dir: Path) -> list[str]:
    from hashlib import sha256

    directories = [batch_dir / "feedback" / "review", batch_dir / "run" / "analysis"]
    index = runner.REPO_ROOT / "config" / "failure_reviews.local.json"
    batch_receipt = batch_dir / "run" / "BatchReceipt.json"
    if index.is_file() and batch_receipt.is_file():
        registered = json.loads(index.read_bytes()).get(
            sha256(batch_receipt.read_bytes()).hexdigest()
        )
        if registered:
            directories.append(Path(registered))
    for directory in directories:
        path = directory / "FailureReview.json"
        receipt = directory / "ReviewReceipt.json"
        if path.is_file() and receipt.is_file():
            reference = json.loads(receipt.read_bytes())
            if sha256(path.read_bytes()).hexdigest() != reference["files"][path.name]:
                return ["失败复盘摘要校验未通过，请核对原档。"]
            report = json.loads(path.read_bytes())
            return [
                "失败与下一轮待办已自动整理：",
                *[
                    "· " + task["reason"] + "（" + task["state"] + "）"
                    for task in report["iteration_tasks"]
                ],
                "代次标签不等于策略升级；没有自动改参数或授予交易准入。",
            ]
    return ["这份旧批次尚无自动失败复盘；新批次结束后会自动生成分类与迭代待办。"]


DECISIONS = {"LONG": "做多", "SHORT": "做空", "NO_TRADE": "不交易"}
OUTCOMES = {
    "CLOSED": "已平仓",
    "NO_TRADE": "不交易",
    "EXPIRED": "没等到入场",
    "CANCELLED": "触发前失效",
    "REJECTED": "不开仓",
    "INCOMPLETE_DATA": "数据不足",
    "CENSORED": "结果未定",
    "ERROR": "出错",
}
# 平仓原因优先显示这些（回放原因码里还混有模型说明）
EXIT_CODES = ("LIQUIDATED", "TARGET", "STOP_GAP", "STOP", "STRUCTURE_FAILED",
              "NO_FOLLOW_THROUGH", "HOLDING_CAP", "TIME_EXIT")  # fmt: skip


@dataclass(frozen=True)
class CaseRow:
    """清单里的一行：系统挑的一个币、一个时间点，策略怎么判断，结果如何。"""

    symbol: str
    decided_at: datetime | None  # 策略做判断的时刻（盯盘模式是出信号的时刻）
    watch_start: datetime | None  # 系统随机挑的时间点 T
    mode: str
    decision: str
    outcome: str
    pnl: Decimal | None  # 本金 100 USDT 的模型盈亏
    r: Decimal | None
    note: str
    modeled_return_percent: Decimal | None = None


def _utc(ms: int | None) -> datetime | None:
    return datetime.fromtimestamp(ms / 1000, UTC) if ms is not None else None


def _note(row: dict) -> str:
    from app.validation.results import CODE_NOTES

    def plain(code: str) -> str:
        return CODE_NOTES.get(code, code)

    if row["status"] == "ERROR":
        error = row.get("error") or {}
        return f"出错：{error.get('message', '')[:80]}"
    if row["status"] == "CLOSED":
        exits = [c for c in EXIT_CODES if c in row["reason_codes"]]
        return plain(exits[0]) if exits else ""
    if row["status"] == "INCOMPLETE_DATA":
        causes = (row.get("scan") or {}).get("relative_volume_unknown_causes", {})
        if causes.get("NONPOSITIVE_BASELINE"):
            return "成交量基准为0，放量比未定义；未生成交易或盈亏结论"
    if row["status"] == "NO_TRADE":
        scan = row.get("scan") or {}
        counts = scan.get("first_failed_gate_counts")
        if counts:
            detail = "；".join(f"{plain(code)} {n}根" for code, n in sorted(counts.items()))
            return f"检查{scan.get('bars_watched', 0)}根，无信号；首个未通过条件：{detail}"
        reasons = row.get("signal_reasons") or row["reason_codes"]
        return plain(reasons[0]) if reasons else ""
    meaningful = [c for c in row["reason_codes"] if c != "OHLC_MODEL_NOT_LIVE_EXECUTION"]
    return plain(meaningful[-1]) if meaningful else ""


def report_rows(batch_dir: Path, report: dict) -> list[dict]:
    """报告行，缺币种时从冻结的批次设置补上（早期报告行里没有 symbol 字段）。"""
    spec = json.loads((batch_dir / "run" / "GenerationSpec.json").read_text(encoding="utf-8"))
    symbols = {job["run_id"]: job.get("symbol") for job in spec["jobs"]}
    return [{**row, "symbol": row.get("symbol") or symbols.get(row["run_id"])} for row in
            report["rows"]]  # fmt: skip


def case_rows(batch_dir: Path, report: dict) -> list[CaseRow]:
    """把批次报告整理成清单；时间点从冻结的批次设置里取，盈亏从每次检验的结果里取。"""
    run = batch_dir / "run"
    spec = json.loads((run / "GenerationSpec.json").read_text(encoding="utf-8"))
    jobs = {job["run_id"]: job for job in spec["jobs"]}
    rows = []
    for row in report["rows"]:
        job = jobs.get(row["run_id"], {})
        start = job.get("decision_at_ms")
        decided = start
        if row.get("mode") == "SCAN":
            decided = (row.get("scan") or {}).get("signal_at_ms")
        pnl = None
        modeled_return_percent = None
        result = run / row["artifact_dir"] / "results" / "ReplayResult.json"
        if row["status"] == "CLOSED" and result.exists():
            replay = json.loads(result.read_text(encoding="utf-8"))
            modeled = replay.get("modeled_pnl")
            pnl = Decimal(modeled) if modeled is not None else None
            if replay.get("modeled_return") is not None:
                ratio = Decimal(replay["modeled_return"])
                modeled_return_percent = ratio * 100 if ratio.is_finite() else None
        rows.append(
            CaseRow(
                symbol=row.get("symbol") or job.get("symbol", "?"),
                decided_at=_utc(decided),
                watch_start=_utc(start),
                mode=MODES.get(row.get("mode"), row.get("mode") or "?"),
                decision=DECISIONS.get(row.get("decision"), "—"),
                outcome=OUTCOMES.get(row["status"], row["status"]),
                pnl=pnl,
                r=Decimal(row["r_multiple"]) if row.get("r_multiple") is not None else None,
                note=_note(row),
                modeled_return_percent=modeled_return_percent,
            )
        )
    return rows
