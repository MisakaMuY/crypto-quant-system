"""离线样例：按数据站真实格式生成 zip，测试不访问网络。"""

import hashlib
import io
import zipfile

import pandas as pd

KLINE_HEADER = (
    "open_time,open,high,low,close,volume,close_time,quote_volume,count,"
    "taker_buy_volume,taker_buy_quote_volume,ignore"
)


def kline_rows(start: str, n: int, step_ms: int = 60_000, mark: bool = False) -> list[str]:
    t0 = int(pd.Timestamp(start, tz="UTC").timestamp() * 1000)
    rows = []
    for i in range(n):
        t = t0 + i * step_ms
        price = 100 + i
        vol = 0 if mark else 1.5
        rows.append(
            f"{t},{price},{price + 2},{price - 1},{price + 1},{vol},{t + step_ms - 1},"
            f"{vol * price},{0 if mark else 10},{vol / 2},{vol * price / 2},0"
        )
    return rows


def make_zip(lines: list[str], name: str = "x.csv") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, "\n".join(lines) + "\n")
    return buf.getvalue()


def checksum_for(payload: bytes, name: str) -> bytes:
    return f"{hashlib.sha256(payload).hexdigest()}  {name}\n".encode()
