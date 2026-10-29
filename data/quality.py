"""K 线质量检查：只标记问题，不修补数据（缺的不补 0）。"""

from dataclasses import dataclass, field

import pandas as pd

INTERVAL_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
}


@dataclass
class QualityReport:
    rows: int
    duplicates: int
    misaligned: int
    bad_ohlc: int
    zero_volume: int
    # (缺口前最后一根的 open_time, 缺口后第一根的 open_time, 缺失根数)
    gaps: list[tuple[pd.Timestamp, pd.Timestamp, int]] = field(default_factory=list)

    @property
    def missing_bars(self) -> int:
        return sum(n for _, _, n in self.gaps)

    @property
    def ok(self) -> bool:
        return not (self.duplicates or self.misaligned or self.bad_ohlc or self.gaps)


def check_klines(df: pd.DataFrame, interval: str) -> QualityReport:
    step = INTERVAL_MS[interval]
    if df.empty:
        return QualityReport(0, 0, 0, 0, 0)

    epoch = pd.Timestamp(0, tz="UTC")
    ms = (df["open_time"] - epoch) // pd.Timedelta(milliseconds=1)
    dup = int(ms.duplicated().sum())
    misaligned = int((ms % step != 0).sum())
    bad_ohlc = int(
        (
            (df["high"] < df[["open", "close"]].max(axis=1))
            | (df["low"] > df[["open", "close"]].min(axis=1))
            | (df["low"] > df["high"])
        ).sum()
    )
    zero_volume = int((df["volume"] == 0).sum()) if "volume" in df else 0

    uniq = ms.drop_duplicates().sort_values().reset_index(drop=True)
    diffs = uniq.diff()
    gaps = [
        (
            pd.Timestamp(uniq[i - 1], unit="ms", tz="UTC"),
            pd.Timestamp(uniq[i], unit="ms", tz="UTC"),
            int(diffs[i] // step) - 1,
        )
        for i in diffs.index[diffs > step]
    ]
    return QualityReport(len(df), dup, misaligned, bad_ohlc, zero_volume, gaps)
