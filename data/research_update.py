"""Append-only public archive updates; downloading data never releases a sealed split."""

import hashlib
import json
import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from data import download, parse, source, store
from data.quality import check_klines


def _write(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as target:
        json.dump(value, target, ensure_ascii=False, indent=2)
        target.write("\n")


def repair_update(store_dir: Path, previous: Path, output: Path, fetch: source.Fetch) -> dict:
    """Recover only absent 5m bars from verified official daily files, retaining parents."""
    parent_raw = previous.read_bytes()
    parent = json.loads(parent_raw)
    if parent.get("kind") != "PUBLIC_ARCHIVE_UPDATE_V1":
        raise ValueError("Expected public update receipt")
    output.mkdir(parents=True, exist_ok=False)
    pending = [x for x in parent["datasets"] if x["status"] == "INCOMPLETE_DATA_NOT_PUBLISHED"]

    def collect(item):
        kind, symbol, interval, month = item["key"].split("/")
        if (
            kind not in {"trade", "mark"}
            or interval != "5m"
            or not re.fullmatch(r"\w+USDT", symbol)
            or not re.fullmatch(r"\d{4}-\d{2}", month)
        ):
            raise ValueError("Unexpected recovery key")
        result = {"key": item["key"], "status": "ERROR", "daily_sources": []}
        try:
            raw_dir = previous.parent / "raw" / kind / symbol
            payload = (raw_dir / "source.zip").read_bytes()
            checksum = (raw_dir / "source.zip.CHECKSUM").read_bytes()
            if (
                hashlib.sha256(payload).hexdigest() != item["zip_sha256"]
                or hashlib.sha256(checksum).hexdigest() != item["checksum_sha256"]
                or checksum.decode().split()[0].lower() != item["zip_sha256"]
            ):
                raise ValueError("Monthly source checksum changed")
            frame = parse.parse_klines(payload, kind)
            start = pd.Timestamp(month + "-01", tz="UTC")
            end = start + pd.offsets.MonthBegin(1)
            expected = pd.date_range(start, end, freq="5min", inclusive="left")
            missing = expected.difference(pd.DatetimeIndex(frame.open_time))
            for day in sorted({t.strftime("%Y-%m-%d") for t in missing}):
                url = source.file_url(kind, symbol, day, "5m").replace("/monthly/", "/daily/")
                daily_raw, daily_check = fetch(url), fetch(url + ".CHECKSUM")
                sha = hashlib.sha256(daily_raw).hexdigest()
                if sha != daily_check.decode().split()[0].lower():
                    raise source.ChecksumMismatch(url)
                daily_dir = output / "raw" / kind / symbol / day
                daily_dir.mkdir(parents=True, exist_ok=False)
                (daily_dir / "source.zip").write_bytes(daily_raw)
                (daily_dir / "source.zip.CHECKSUM").write_bytes(daily_check)
                result["daily_sources"].append(
                    {
                        "url": url,
                        "sha256": sha,
                        "checksum_sha256": hashlib.sha256(daily_check).hexdigest(),
                    }
                )
                daily = parse.parse_klines(daily_raw, kind)
                day_start = pd.Timestamp(day, tz="UTC")
                if list(daily.open_time) != list(
                    pd.date_range(day_start, periods=288, freq="5min")
                ):
                    raise ValueError("Daily source is incomplete")
                combined = pd.concat([frame, daily], ignore_index=True)
                duplicate = combined[combined.duplicated("open_time", keep=False)]
                if (
                    not duplicate.empty
                    and duplicate.groupby("open_time").nunique(dropna=False).gt(1).any().any()
                ):
                    raise ValueError("Monthly/daily observations conflict")
                frame = (
                    combined.drop_duplicates("open_time")
                    .sort_values("open_time")
                    .reset_index(drop=True)
                )
            if list(frame.open_time) != list(expected) or not check_klines(frame, "5m").ok:
                raise ValueError("Recovered month failed calendar/OHLC validation")
            path = store.month_path(store_dir, kind, symbol, month, "5m")
            _publish(frame, path)
            result.update(
                status="RECOVERED_NEW_FILE",
                rows=len(frame),
                added_bars=len(missing),
                path=str(path),
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        except Exception as exc:  # noqa: BLE001 — archive unsuccessful recovery attempts too
            result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    results = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(collect, pending):
            _write(output / f"Dataset-{len(results):04d}.json", result)
            results.append(result)
    report = {
        "kind": "PUBLIC_DAILY_RECOVERY_V1",
        "parent_path": str(previous),
        "parent_sha256": hashlib.sha256(parent_raw).hexdigest(),
        "datasets": results,
        "sealed_data_released": False,
        "historical_validation_success": False,
    }
    _write(output / "RecoveryReceipt.json", report)
    return report


def _publish(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".parquet.tmp")
    os.close(fd)
    temporary = Path(name)
    try:
        frame.to_parquet(temporary, index=False)
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def update_archive(
    store_dir: Path,
    output: Path,
    symbols: list[str],
    month: str,
    listing_fetch: source.Fetch,
    file_fetch: source.Fetch,
    workers: int = 4,
    now: datetime | None = None,
) -> dict:
    """Keep raw ZIP/checksum evidence and publish only new, atomically created parquet files.

    The listing includes delisted symbols. It is an observed catalog, never a historical
    eligibility list. Existing data and pools are not rewritten. Failures remain in the
    receipt; a downloaded funding file does not establish full costs/strategy admission.
    """
    now = now or datetime.now(UTC)
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise ValueError("Expected YYYY-MM")
    if month > download.last_complete_month(now):
        raise ValueError("Only complete UTC months can be archived")
    if not 1 <= workers <= 8 or not symbols or len(set(symbols)) != len(symbols):
        raise ValueError("Use distinct symbols and 1–8 workers")
    if any(not re.fullmatch(r"[\w]+USDT", s) for s in symbols):
        raise ValueError("Expected USDT archive symbols")
    output.mkdir(parents=True, exist_ok=False)
    observed = [s for s in source.list_symbols(listing_fetch) if s.endswith("USDT")]
    _write(
        output / "SymbolInventory.json",
        {
            "source": "BINANCE_PUBLIC_ARCHIVE_INCLUDING_DELISTED",
            "observed_at_utc": now.isoformat(),
            "symbols": observed,
            "historical_membership": False,
        },
    )
    if not set(symbols) <= set(observed):
        raise ValueError("Requested symbols absent from observed public archive")
    jobs = download.plan_jobs(symbols, ("trade", "mark", "funding"), ("5m",), [month])

    def collect(job: download.Job) -> dict:
        path = store.month_path(store_dir, job.kind, job.symbol, month, job.interval)
        result = {"key": job.key, "path": str(path), "status": "ERROR"}
        try:
            if path.exists():
                result.update(
                    status="EXISTING_UNCHANGED",
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                )
                return result
            url = source.file_url(job.kind, job.symbol, month, job.interval)
            payload, checksum = file_fetch(url), file_fetch(url + ".CHECKSUM")
            actual = hashlib.sha256(payload).hexdigest()
            if checksum.decode().split()[0].lower() != actual:
                raise source.ChecksumMismatch(job.key)
            raw = output / "raw" / job.kind / job.symbol
            raw.mkdir(parents=True, exist_ok=False)
            (raw / "source.zip").write_bytes(payload)
            (raw / "source.zip.CHECKSUM").write_bytes(checksum)
            frame = (
                parse.parse_funding(payload)
                if job.kind == "funding"
                else parse.parse_klines(payload, job.kind)
            )
            result.update(
                url=url,
                zip_sha256=actual,
                checksum_sha256=hashlib.sha256(checksum).hexdigest(),
                rows=len(frame),
            )
            if job.kind != "funding":
                quality = check_klines(frame, "5m")
                start = pd.Timestamp(month + "-01", tz="UTC")
                end = start + pd.offsets.MonthBegin(1)
                expected = int((end - start) / pd.Timedelta(minutes=5))
                complete = (
                    quality.ok
                    and len(frame) == expected
                    and frame.open_time.min() == start
                    and frame.open_time.max() == end - pd.Timedelta(minutes=5)
                )
                result.update(
                    full_month=complete,
                    expected_rows=expected,
                    missing_bars=quality.missing_bars,
                    duplicates=quality.duplicates,
                    bad_ohlc=quality.bad_ohlc,
                )
                if not complete:
                    result["status"] = "INCOMPLETE_DATA_NOT_PUBLISHED"
                    return result
            elif frame.empty:
                result["status"] = "EMPTY_FUNDING_NOT_PUBLISHED"
                return result
            # Hard-link publishes a finished file atomically and refuses replacement.
            _publish(frame, path)
            result.update(status="DOWNLOADED", sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        except source.NotAvailable:
            result["status"] = "NOT_YET_PUBLISHED_OR_UNAVAILABLE"
        except Exception as exc:  # noqa: BLE001 — retain every per-file failure
            result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = []
        for index, result in enumerate(pool.map(collect, jobs)):
            _write(output / f"Dataset-{index:04d}.json", result)
            results.append(result)
    receipt = {
        "kind": "PUBLIC_ARCHIVE_UPDATE_V1",
        "observed_at_utc": now.isoformat(),
        "month": month,
        "requested_symbols": symbols,
        "catalog_symbols": len(observed),
        "datasets": results,
        "private_api_calls": 0,
        "orders": 0,
        "sealed_data_released": False,
        "historical_validation_success": False,
        "funding_coverage_and_trading_rules_require_separate_verification": True,
    }
    _write(output / "UpdateReceipt.json", receipt)
    return receipt
