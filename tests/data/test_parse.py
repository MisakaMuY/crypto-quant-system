import pandas as pd

from data.parse import parse_funding, parse_klines
from tests.data.fixtures import KLINE_HEADER, kline_rows, make_zip


def test_klines_with_header_are_utc_and_typed():
    df = parse_klines(make_zip([KLINE_HEADER, *kline_rows("2023-01-01", 3)]), "trade")
    assert list(df["open_time"]) == list(
        pd.date_range("2023-01-01", periods=3, freq="1min", tz="UTC")
    )
    assert df["trades"].dtype == "int64"
    assert df["close"].iloc[0] == 101.0


def test_klines_without_header_are_parsed():
    df = parse_klines(make_zip(kline_rows("2023-01-01", 2)), "trade")
    assert len(df) == 2


def test_microsecond_timestamps_are_normalized():
    t_us = int(pd.Timestamp("2025-02-01", tz="UTC").timestamp() * 1_000_000)
    row = f"{t_us},1,2,0.5,1.5,3,{t_us + 59_999_999},4,5,1,2,0"
    df = parse_klines(make_zip([row]), "trade")
    assert df["open_time"].iloc[0] == pd.Timestamp("2025-02-01", tz="UTC")


def test_mark_klines_drop_meaningless_volume_columns():
    df = parse_klines(make_zip([KLINE_HEADER, *kline_rows("2023-01-01", 2, mark=True)]), "mark")
    assert list(df.columns) == ["open_time", "open", "high", "low", "close"]


def test_funding():
    t = int(pd.Timestamp("2023-01-01", tz="UTC").timestamp() * 1000)
    payload = make_zip(["calc_time,funding_interval_hours,last_funding_rate", f"{t},8,0.00010000"])
    df = parse_funding(payload)
    assert df.iloc[0]["funding_time"] == pd.Timestamp("2023-01-01", tz="UTC")
    assert df.iloc[0]["funding_interval_hours"] == 8
    assert df.iloc[0]["funding_rate"] == 0.0001
