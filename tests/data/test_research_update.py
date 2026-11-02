import hashlib
import json
from datetime import UTC, datetime

import pytest

from data import source, store
from data.research_update import repair_update, update_archive
from tests.data.fixtures import kline_rows, make_zip
from tests.data.test_download import FakeSite

NOW = datetime(2026, 11, 2, tzinfo=UTC)


def listing(_):
    return f"<Prefix>{source.LISTING_PREFIX}BTCUSDT/</Prefix>".encode()


def site_with_gap():
    site = FakeSite()
    rows = kline_rows("2026-10-01", 31 * 288, 300_000)
    for kind in ("trade", "mark"):
        site.add(source.file_url(kind, "BTCUSDT", "2026-10", "5m"), make_zip(rows[288:]))
        day_url = source.file_url(kind, "BTCUSDT", "2026-10-01", "5m").replace(
            "/monthly/", "/daily/"
        )
        site.add(day_url, make_zip(rows[:288]))
    site.add(
        source.file_url("funding", "BTCUSDT", "2026-10"),
        make_zip(["calc_time,funding_interval_hours,last_funding_rate", "1790812800000,8,0.0001"]),
    )
    return site


def test_hash_verified_incomplete_month_is_not_published_then_daily_recovery_is_traced(tmp_path):
    site = site_with_gap()
    root, archive = tmp_path / "store", tmp_path / "archive"
    result = update_archive(root, archive, ["BTCUSDT"], "2026-10", listing, site.fetch, now=NOW)
    assert [d["status"] for d in result["datasets"]] == ["INCOMPLETE_DATA_NOT_PUBLISHED"] * 2 + [
        "DOWNLOADED"
    ]
    trade = store.month_path(root, "trade", "BTCUSDT", "2026-10", "5m")
    assert not trade.exists()
    receipt = archive / "UpdateReceipt.json"
    before = receipt.read_bytes()
    repaired = repair_update(root, receipt, tmp_path / "recovery", site.fetch)
    assert all(
        d["status"] == "RECOVERED_NEW_FILE" and d["rows"] == 8928 and d["added_bars"] == 288
        for d in repaired["datasets"]
    )
    assert repaired["parent_sha256"] == hashlib.sha256(before).hexdigest()
    assert receipt.read_bytes() == before
    old = trade.read_bytes()
    again = repair_update(root, receipt, tmp_path / "retry", site.fetch)
    assert all(d["status"] == "ERROR" for d in again["datasets"])
    assert trade.read_bytes() == old


def test_corrupted_parent_or_checksum_is_rejected_without_publishing(tmp_path):
    site = site_with_gap()
    for kind in ("trade", "mark"):
        url = source.file_url(kind, "BTCUSDT", "2026-10", "5m")
        site.files[url + ".CHECKSUM"] = b"0000 wrong.zip"
    report = update_archive(
        tmp_path / "store",
        tmp_path / "archive",
        ["BTCUSDT"],
        "2026-10",
        listing,
        site.fetch,
        now=NOW,
    )
    assert all("ChecksumMismatch" in x["error"] for x in report["datasets"][:2])
    assert not list((tmp_path / "store").glob("binance_um/trade/**/*.parquet"))
    assert report["sealed_data_released"] is False


def test_update_refuses_incomplete_calendar_and_existing_output_before_network(tmp_path):
    with pytest.raises(ValueError, match="complete UTC"):
        update_archive(tmp_path, tmp_path / "new", ["BTCUSDT"], "2026-11", listing, None, now=NOW)
    with pytest.raises(FileExistsError):
        update_archive(tmp_path, tmp_path, ["BTCUSDT"], "2026-10", listing, None, now=NOW)


def test_recovery_rejects_mutated_monthly_evidence(tmp_path):
    site = site_with_gap()
    archive = tmp_path / "archive"
    update_archive(
        tmp_path / "store", archive, ["BTCUSDT"], "2026-10", listing, site.fetch, now=NOW
    )
    (archive / "raw/trade/BTCUSDT/source.zip").write_bytes(b"corrupt")
    result = repair_update(
        tmp_path / "store", archive / "UpdateReceipt.json", tmp_path / "recovery", site.fetch
    )
    assert result["datasets"][0]["status"] == "ERROR"
    assert "checksum changed" in result["datasets"][0]["error"]
    assert (
        json.loads((archive / "UpdateReceipt.json").read_bytes())["historical_validation_success"]
        is False
    )
