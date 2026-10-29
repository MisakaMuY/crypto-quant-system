"""本地 parquet 存储：每个 (种类, 交易对, 周期, 月份) 一个文件。

目录：{store}/binance_um/{trade|mark}/{SYMBOL}/{interval}/{YYYY-MM}.parquet
      {store}/binance_um/funding/{SYMBOL}/{YYYY-MM}.parquet
"""

import os
from pathlib import Path

import pandas as pd

VENUE_DIR = "binance_um"
UNAVAILABLE_FILE = "_unavailable.txt"


def month_path(store: Path, kind: str, symbol: str, month: str, interval: str | None) -> Path:
    base = store / VENUE_DIR / kind / symbol
    if kind != "funding":
        base = base / interval
    return base / f"{month}.parquet"


def write_month(df: pd.DataFrame, path: Path) -> None:
    """先写临时文件再替换，中途中断不会留下半个文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def read_range(
    store: Path,
    kind: str,
    symbol: str,
    interval: str | None,
    start: pd.Timestamp | None,
    end: pd.Timestamp | None,
    time_col: str,
) -> pd.DataFrame:
    folder = month_path(store, kind, symbol, "x", interval).parent
    files = sorted(folder.glob("*.parquet")) if folder.exists() else []
    if start is not None:
        files = [f for f in files if f.stem >= start.strftime("%Y-%m")]
    if end is not None:
        files = [f for f in files if f.stem <= end.strftime("%Y-%m")]
    if not files:
        return pd.DataFrame()

    df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    if start is not None:
        df = df[df[time_col] >= start]
    if end is not None:
        df = df[df[time_col] < end]
    return df.reset_index(drop=True)


def _unavailable_path(store: Path) -> Path:
    return store / VENUE_DIR / UNAVAILABLE_FILE


def load_unavailable(store: Path) -> set[str]:
    path = _unavailable_path(store)
    if not path.exists():
        return set()
    return set(path.read_text(encoding="utf-8").split())


def add_unavailable(store: Path, keys: list[str]) -> None:
    if not keys:
        return
    path = _unavailable_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.writelines(k + "\n" for k in keys)
