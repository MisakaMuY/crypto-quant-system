import pandas as pd

from data import source
from data.config import load_config
from data.parse import parse_klines
from data.quality import check_klines
from tests.data.fixtures import KLINE_HEADER, kline_rows, make_zip


def _klines(rows: list[str]) -> pd.DataFrame:
    return parse_klines(make_zip([KLINE_HEADER, *rows]), "trade")


def test_clean_data_passes():
    r = check_klines(_klines(kline_rows("2023-01-01", 10)), "1m")
    assert r.ok and r.rows == 10 and r.zero_volume == 0


def test_gap_duplicate_misaligned_and_bad_ohlc_are_flagged():
    rows = kline_rows("2023-01-01", 10)
    rows = rows[:3] + rows[6:]  # 缺 3 根
    rows.append(rows[0])  # 重复
    t = int(pd.Timestamp("2023-01-01 01:00:30", tz="UTC").timestamp() * 1000)
    rows.append(f"{t},1,2,0.5,1.5,1,{t + 59_999},1,1,0,0,0")  # 未对齐到整分钟
    rows.append(f"{t + 3_600_000 - 30_000},10,9,8,10,1,0,1,1,0,0,0")  # high < close

    r = check_klines(_klines(rows), "1m")
    assert not r.ok
    assert r.duplicates == 1 and r.misaligned == 1 and r.bad_ohlc == 1
    assert r.gaps[0][2] == 3


def test_zero_volume_is_counted_not_hidden():
    t = int(pd.Timestamp("2023-01-01", tz="UTC").timestamp() * 1000)
    r = check_klines(_klines([f"{t},1,1,1,1,0,{t + 59_999},0,0,0,0,0"]), "1m")
    assert r.zero_volume == 1


def test_file_urls_match_data_site_layout():
    assert source.file_url("trade", "BTCUSDT", "2024-06", "1h") == (
        "https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2024-06.zip"
    )
    assert source.file_url("mark", "BTCUSDT", "2023-01", "1m").endswith(
        "/markPriceKlines/BTCUSDT/1m/BTCUSDT-1m-2023-01.zip"
    )
    assert source.file_url("funding", "BTCUSDT", "2023-01").endswith(
        "/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2023-01.zip"
    )


def test_symbol_listing_follows_pagination():
    prefix = source.LISTING_PREFIX
    pages = [
        f"<r><IsTruncated>true</IsTruncated><NextMarker>{prefix}BBB/</NextMarker>"
        f"<CommonPrefixes><Prefix>{prefix}AAA/</Prefix></CommonPrefixes>"
        f"<CommonPrefixes><Prefix>{prefix}BBB/</Prefix></CommonPrefixes></r>",
        f"<r><IsTruncated>false</IsTruncated>"
        f"<CommonPrefixes><Prefix>{prefix}CCC/</Prefix></CommonPrefixes></r>",
    ]
    urls = []

    def fetch(url: str) -> bytes:
        urls.append(url)
        return pages[len(urls) - 1].encode()

    assert source.list_symbols(fetch) == ["AAA", "BBB", "CCC"]
    assert urls[1].endswith(f"marker={prefix}BBB/")


def test_month_listing():
    p = f"{source.LISTING_PREFIX}BTCUSDT/1d/"
    xml = f"<Key>{p}BTCUSDT-1d-2020-01.zip</Key><Key>{p}BTCUSDT-1d-2020-01.zip.CHECKSUM</Key>"
    xml += f"<Key>{p}BTCUSDT-1d-2019-12.zip</Key>"
    assert source.list_months(lambda _: xml.encode(), "BTCUSDT") == ["2019-12", "2020-01"]


def test_non_ascii_symbols_are_percent_encoded():
    # 币安确有中文名的合约；URL 未编码时 urllib 直接报 UnicodeEncodeError
    url = source.file_url("trade", "币安USDT", "2025-10", "5m")
    assert url.isascii() and url.endswith("/%E5%B8%81%E5%AE%89USDT-5m-2025-10.zip")
    p = f"{source.LISTING_PREFIX}币安USDT/1d/"
    xml = f"<Key>{p}币安USDT-1d-2025-10.zip</Key>"
    urls = []

    def fetch(u: str) -> bytes:
        urls.append(u)
        return xml.encode()

    assert source.list_months(fetch, "币安USDT") == ["2025-10"]
    assert urls[0].isascii()


def test_local_config_overrides_defaults(tmp_path):
    (tmp_path / "data.yaml").write_text(
        "store_dir: data_store\nstart: '2023-01'\ntimeframes: [1m]\nfile_use_proxy: false\n"
        "listing_use_proxy: true\nworkers: 4\ntimeout_seconds: 60\nretries: 4\n",
        encoding="utf-8",
    )
    elsewhere = (tmp_path / "somewhere").as_posix()  # 任何系统上都是绝对路径
    (tmp_path / "data.local.yaml").write_text(f"store_dir: {elsewhere}\n", encoding="utf-8")
    cfg = load_config(tmp_path)
    assert cfg.store_dir.as_posix() == elsewhere
    assert cfg.timeframes == ("1m",)
