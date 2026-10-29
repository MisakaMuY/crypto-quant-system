from datetime import UTC, datetime

import pandas as pd
import pytest

from data import download, load_klines, source, store
from tests.data.fixtures import KLINE_HEADER, checksum_for, kline_rows, make_zip

NOW = datetime(2023, 4, 15, tzinfo=UTC)  # 最近完整月份为 2023-03


class FakeSite:
    """模拟数据站：只有登记过的文件存在，其余返回 404。"""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []

    def add(self, url: str, payload: bytes, checksum: bytes | None = None) -> None:
        self.files[url] = payload
        self.files[url + ".CHECKSUM"] = checksum or checksum_for(payload, url.rsplit("/", 1)[1])

    def fetch(self, url: str) -> bytes:
        self.requests.append(url)
        if url not in self.files:
            raise source.NotAvailable(url)
        return self.files[url]


def _month_zip(month: str) -> bytes:
    return make_zip([KLINE_HEADER, *kline_rows(f"{month}-01", 3)])


def test_downloads_then_skips_existing(tmp_path):
    site = FakeSite()
    for m in ("2023-01", "2023-02"):
        site.add(source.file_url("trade", "BTCUSDT", m, "1m"), _month_zip(m))
    jobs = download.plan_jobs(["BTCUSDT"], ["trade"], ["1m"], ["2023-01", "2023-02"])

    first = download.run(jobs, tmp_path, site.fetch, workers=2, now=NOW)
    assert len(first.downloaded) == 2 and not first.failed

    site.requests.clear()
    second = download.run(jobs, tmp_path, site.fetch, workers=2, now=NOW)
    assert len(second.skipped) == 2 and site.requests == []

    df = load_klines("BTCUSDT", "1m", "2023-01-01", "2023-03-01", store_dir=tmp_path)
    assert len(df) == 6


def test_old_missing_months_are_remembered_but_recent_ones_are_retried(tmp_path):
    site = FakeSite()
    jobs = download.plan_jobs(["NEWUSDT"], ["trade"], ["1m"], ["2023-01", "2023-03"])
    summary = download.run(jobs, tmp_path, site.fetch, now=NOW)
    assert len(summary.unavailable) == 2

    remembered = store.load_unavailable(tmp_path)
    assert "trade/NEWUSDT/1m/2023-01" in remembered
    assert "trade/NEWUSDT/1m/2023-03" not in remembered  # 最近月份可能只是还没发布


def test_checksum_mismatch_is_reported_and_nothing_written(tmp_path):
    site = FakeSite()
    url = source.file_url("trade", "BTCUSDT", "2023-01", "1m")
    site.add(url, _month_zip("2023-01"), checksum=b"0" * 64 + b"  x.zip\n")
    jobs = download.plan_jobs(["BTCUSDT"], ["trade"], ["1m"], ["2023-01"])

    summary = download.run(jobs, tmp_path, site.fetch, now=NOW)
    assert len(summary.failed) == 1 and "ChecksumMismatch" in summary.failed[0][1]
    assert not store.month_path(tmp_path, "trade", "BTCUSDT", "2023-01", "1m").exists()


def test_funding_has_no_interval_level(tmp_path):
    t = int(pd.Timestamp("2023-01-01", tz="UTC").timestamp() * 1000)
    site = FakeSite()
    site.add(
        source.file_url("funding", "BTCUSDT", "2023-01"),
        make_zip(["calc_time,funding_interval_hours,last_funding_rate", f"{t},8,0.0001"]),
    )
    jobs = download.plan_jobs(["BTCUSDT"], ["funding"], ["1m", "1h"], ["2023-01"])
    assert len(jobs) == 1
    assert len(download.run(jobs, tmp_path, site.fetch, now=NOW).downloaded) == 1


def test_month_helpers():
    assert download.month_range("2023-11", "2024-02") == [
        "2023-11",
        "2023-12",
        "2024-01",
        "2024-02",
    ]
    assert download.last_complete_month(NOW) == "2023-03"


@pytest.mark.parametrize("kind", ["funding", "bogus"])
def test_load_klines_rejects_non_kline_kinds(tmp_path, kind):
    with pytest.raises(ValueError):
        load_klines("BTCUSDT", "1m", kind=kind, store_dir=tmp_path)
