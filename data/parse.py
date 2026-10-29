"""把数据站 zip 里的 CSV 解析成统一字段的 DataFrame（字段说明见 docs/data/schema.md）。"""

import io
import zipfile

import pandas as pd

KLINE_COLUMNS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "trades",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
]
TRADE_KEEP = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "quote_volume",
    "trades",
    "taker_buy_volume",
    "taker_buy_quote_volume",
]
# 标记价格 K 线的成交量字段在源文件里恒为 0，不保留，免得被误当成真实成交量
MARK_KEEP = ["open_time", "open", "high", "low", "close"]
FUNDING_COLUMNS = ["calc_time", "funding_interval_hours", "last_funding_rate"]


def _read_csv(payload: bytes, columns: list[str]) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        raw = zf.read(zf.namelist()[0])
    first_cell = raw.split(b",", 1)[0].strip()
    has_header = not first_cell.isdigit()  # 较早的文件没有表头
    return pd.read_csv(io.BytesIO(raw), header=0 if has_header else None, names=columns, dtype=str)


def _to_utc(ms_or_us: pd.Series) -> pd.Series:
    values = ms_or_us.astype("int64")
    # 毫秒时间戳约 1.7e12；超过 1e14 视为微秒
    values = values.where(values < 10**14, values // 1000)
    # 统一成纳秒精度，与 docs/data/schema.md 一致（pandas 3 默认会保留毫秒精度）
    return pd.to_datetime(values, unit="ms", utc=True).astype("datetime64[ns, UTC]")


def parse_klines(payload: bytes, kind: str) -> pd.DataFrame:
    df = _read_csv(payload, KLINE_COLUMNS)
    keep = MARK_KEEP if kind == "mark" else TRADE_KEEP
    out = df[keep].copy()
    out["open_time"] = _to_utc(out["open_time"])
    for col in keep[1:]:
        out[col] = out[col].astype("int64" if col == "trades" else "float64")
    return out.sort_values("open_time").reset_index(drop=True)


def parse_funding(payload: bytes) -> pd.DataFrame:
    df = _read_csv(payload, FUNDING_COLUMNS)
    out = pd.DataFrame(
        {
            "funding_time": _to_utc(df["calc_time"]),
            "funding_interval_hours": df["funding_interval_hours"].astype("int64"),
            "funding_rate": df["last_funding_rate"].astype("float64"),
        }
    )
    return out.sort_values("funding_time").reset_index(drop=True)
