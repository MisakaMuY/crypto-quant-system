"""候选币池：每月按"当时可知"的成交额排名取前 N 名，含已下架的币（无幸存者偏差）。

规则见 docs/decisions/0007-候选币池规则.md 与 docs/data/universe.md：
- 月份 M 的排名只用 M 开始之前 volume_days 天的日线成交额（USDT），不看 M 及以后
- M 开始时上市不满 min_age_days 天的不参加排名
- 股票 / 商品等非加密合约排除，allow 名单除外（目前只有黄金 XAUUSDT）
- 无法确认分类的合约一律排除，并报告出来等人工确认，不猜
"""

from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from data.config import CONFIG_DIR, REPO_ROOT, _read_yaml
from data.store import VENUE_DIR

CONTRACTS_FILE = REPO_ROOT / "data" / "reference" / "binance_um_testnet_contracts.csv"
POOL_DIR = "universe"

COIN, TRADFI, ALLOW, UNKNOWN = "coin", "tradfi", "allow", "unknown"


@dataclass(frozen=True)
class UniverseConfig:
    start: str
    top_n: int
    volume_days: int
    min_age_days: int
    tradfi_since: str  # 币安第一个股票 / 商品永续的上市月份；此前上市的合约都是加密币
    allow: frozenset[str] = field(default_factory=frozenset)
    crypto_confirmed: frozenset[str] = field(default_factory=frozenset)


def load_universe_config(config_dir: Path = CONFIG_DIR) -> UniverseConfig:
    raw = _read_yaml(config_dir / "universe.yaml")
    return UniverseConfig(
        start=str(raw["start"]),
        top_n=int(raw["top_n"]),
        volume_days=int(raw["volume_days"]),
        min_age_days=int(raw["min_age_days"]),
        tradfi_since=str(raw["tradfi_since"]),
        allow=frozenset(raw.get("allow") or []),
        crypto_confirmed=frozenset(raw.get("crypto_confirmed") or []),
    )


def load_contract_types(path: Path = CONTRACTS_FILE) -> dict[str, str]:
    """交易对 → contract_type（测试网快照）。"""
    if not path.exists():
        return {}
    table = pd.read_csv(path, dtype=str, keep_default_na=False)
    return dict(zip(table.symbol, table.contract_type, strict=True))


def classify(
    symbol: str, first_month: str, contract_types: dict[str, str], cfg: UniverseConfig
) -> str:
    if symbol in cfg.allow:
        return ALLOW
    official = contract_types.get(symbol)
    if official is not None:
        return TRADFI if official == "TRADIFI_PERPETUAL" else COIN
    if first_month < cfg.tradfi_since or symbol in cfg.crypto_confirmed:
        return COIN
    return UNKNOWN


def load_daily(store_dir: Path) -> pd.DataFrame:
    """全部交易对的 1d 成交价 K 线（只取时间和 USDT 成交额）。"""
    frames = []
    for folder in sorted((store_dir / VENUE_DIR / "trade").glob("*/1d")):
        files = sorted(folder.glob("*.parquet"))
        if files:
            df = pd.concat(pd.read_parquet(f, columns=["open_time", "quote_volume"]) for f in files)
            frames.append(df.assign(symbol=folder.parent.name))
    if not frames:
        return pd.DataFrame(columns=["open_time", "quote_volume", "symbol"])
    return pd.concat(frames, ignore_index=True)


@dataclass
class PoolResult:
    pool: pd.DataFrame  # month, symbol, rank, quote_volume
    unconfirmed: pd.DataFrame  # month, symbol, would_rank：因分类未确认而排除、否则会进池的
    incomplete: pd.DataFrame  # month, symbol, rows, unique_days: ranking coverage failures


def monthly_pool(
    daily: pd.DataFrame, classes: dict[str, str], cfg: UniverseConfig, end: str
) -> PoolResult:
    first_seen = daily.groupby("symbol").open_time.min()
    rows, skipped, incomplete = [], [], []
    for month in pd.period_range(cfg.start, end, freq="M"):
        cut = pd.Timestamp(month.start_time, tz="UTC")
        window = daily[
            (daily.open_time < cut) & (daily.open_time >= cut - pd.Timedelta(days=cfg.volume_days))
        ]
        expected = pd.date_range(
            cut - pd.Timedelta(days=cfg.volume_days), cut, freq="D", inclusive="left"
        )
        complete = []
        for symbol, group in window.groupby("symbol"):
            values = pd.to_numeric(group.quote_volume, errors="coerce")
            if (
                len(group) == cfg.volume_days
                and list(group.open_time.sort_values()) == list(expected)
                and values.notna().all()
                and values.ge(0).all()
                and values.lt(float("inf")).all()
            ):
                complete.append(symbol)
            else:
                incomplete.append((str(month), symbol, len(group), group.open_time.nunique()))
        volume = window[window.symbol.isin(complete)].groupby("symbol").quote_volume.sum()
        aged = first_seen[first_seen <= cut - pd.Timedelta(days=cfg.min_age_days)].index
        ranked = volume[volume.index.isin(aged)].sort_values(ascending=False, kind="stable")
        candidates = [s for s in ranked.index if classes.get(s, UNKNOWN) != TRADFI]
        kept = 0
        for position, symbol in enumerate(candidates, start=1):
            if kept == cfg.top_n:
                break
            if classes.get(symbol, UNKNOWN) == UNKNOWN:
                skipped.append((str(month), symbol, position))
                continue
            kept += 1
            rows.append((str(month), symbol, kept, float(ranked[symbol])))
    return PoolResult(
        pd.DataFrame(rows, columns=["month", "symbol", "rank", "quote_volume"]),
        pd.DataFrame(skipped, columns=["month", "symbol", "would_rank"]),
        pd.DataFrame(incomplete, columns=["month", "symbol", "rows", "unique_days"]),
    )


def months_needed(pool: pd.DataFrame, last_month: str) -> pd.DataFrame:
    """需要 5m 数据的 (交易对, 月份)：在池中的月份 + 前一个月（策略预热），不超过 last_month。"""
    need = set()
    for month, symbol in zip(pool.month, pool.symbol, strict=True):
        m = pd.Period(month, freq="M")
        need |= {(symbol, str(m)), (symbol, str(m - 1))}
    table = pd.DataFrame(sorted(need), columns=["symbol", "month"])
    return table[table.month <= last_month].reset_index(drop=True)
