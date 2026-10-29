"""数据模块：从 data.binance.vision 下载 USDT 本位永续历史数据，存本地 parquet 并提供读取接口。

只负责数据，不含策略、风控、下单逻辑。字段说明见 docs/data/schema.md。
"""

from pathlib import Path

import pandas as pd

from data import store
from data.config import load_config


def _ts(value: str | pd.Timestamp | None) -> pd.Timestamp | None:
    if value is None:
        return None
    ts = pd.Timestamp(value)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def load_klines(
    symbol: str,
    interval: str,
    start: str | pd.Timestamp | None = None,
    end: str | pd.Timestamp | None = None,
    kind: str = "trade",
    store_dir: Path | None = None,
) -> pd.DataFrame:
    """读取 [start, end) 区间的 K 线。kind="trade" 为成交价，"mark" 为标记价格。时间均为 UTC。"""
    if kind not in ("trade", "mark"):
        raise ValueError(f"kind must be 'trade' or 'mark', got {kind!r}")
    root = store_dir or load_config().store_dir
    return store.read_range(root, kind, symbol, interval, _ts(start), _ts(end), "open_time")


def load_funding(
    symbol: str,
    start: str | pd.Timestamp | None = None,
    end: str | pd.Timestamp | None = None,
    store_dir: Path | None = None,
) -> pd.DataFrame:
    """读取 [start, end) 区间的资金费率结算记录（UTC）。"""
    root = store_dir or load_config().store_dir
    return store.read_range(root, "funding", symbol, None, _ts(start), _ts(end), "funding_time")


__all__ = ["load_funding", "load_klines"]
