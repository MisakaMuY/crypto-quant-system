"""批量下载：按 (种类, 交易对, 周期, 月份) 逐个文件处理，已存在的跳过（增量 / 断点续传）。"""

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from data import parse, source, store

KINDS = ("trade", "mark", "funding")


def month_range(start: str, end: str) -> list[str]:
    return [p.strftime("%Y-%m") for p in pd.period_range(start, end, freq="M")]


def last_complete_month(now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    return (pd.Period(now.strftime("%Y-%m"), freq="M") - 1).strftime("%Y-%m")


@dataclass(frozen=True)
class Job:
    kind: str
    symbol: str
    month: str
    interval: str | None

    @property
    def key(self) -> str:
        return "/".join([self.kind, self.symbol, self.interval or "-", self.month])


@dataclass
class Summary:
    downloaded: list[Job] = field(default_factory=list)
    skipped: list[Job] = field(default_factory=list)
    unavailable: list[Job] = field(default_factory=list)
    failed: list[tuple[Job, str]] = field(default_factory=list)


def plan_jobs(
    symbols: Iterable[str], kinds: Iterable[str], intervals: Iterable[str], months: list[str]
) -> list[Job]:
    jobs = []
    for symbol in symbols:
        for kind in kinds:
            for interval in [None] if kind == "funding" else intervals:
                jobs.extend(Job(kind, symbol, m, interval) for m in months)
    return jobs


def run(
    jobs: list[Job],
    store_dir: Path,
    fetch: source.Fetch,
    workers: int = 4,
    now: datetime | None = None,
) -> Summary:
    summary = Summary()
    known_missing = store.load_unavailable(store_dir)
    latest = last_complete_month(now)

    todo = []
    for job in jobs:
        path = store.month_path(store_dir, job.kind, job.symbol, job.month, job.interval)
        if path.exists() or job.key in known_missing:
            summary.skipped.append(job)
        else:
            todo.append(job)

    def work(job: Job) -> tuple[Job, str]:
        url = source.file_url(job.kind, job.symbol, job.month, job.interval)
        try:
            payload = source.download_verified(fetch, url)
        except source.NotAvailable:
            return job, "unavailable"
        df = (
            parse.parse_funding(payload)
            if job.kind == "funding"
            else parse.parse_klines(payload, job.kind)
        )
        path = store.month_path(store_dir, job.kind, job.symbol, job.month, job.interval)
        store.write_month(df, path)
        return job, "ok"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, job) for job in todo]
        for job, fut in zip(todo, futures, strict=True):
            try:
                _, status = fut.result()
            except Exception as e:  # noqa: BLE001 — 单个文件失败不影响其他文件，汇总后报告
                summary.failed.append((job, f"{type(e).__name__}: {e}"))
                continue
            (summary.downloaded if status == "ok" else summary.unavailable).append(job)

    # 只记住早于最近完整月份的缺失；最近一个月的文件可能只是还没发布
    store.add_unavailable(store_dir, [j.key for j in summary.unavailable if j.month < latest])
    return summary
