"""Database organizer, coin tier classifier, and fault-tolerant 5m bundle loader for v2 backtesting.

Scans local ``binance_um`` (5m trade, mark, funding, 1d) and classifies all available symbols
into three clear tiers so random blind backtesting can prioritize high-liquidity mainstream
coins while still unlocking non-perpetual / delisted / short-history coins for training:

- ``TIER1_MAINSTREAM``: Top liquid mainstream perpetuals (BTC, ETH, SOL, BNB, XRP, DOGE, etc.),
  highest weight in strategy evolution (``1.0``).
- ``TIER2_ACTIVE_PERP``: Active perpetuals with >= 6 months of 5m+funding data up to recent months
  (evolution weight ``0.55``).
- ``TIER3_TRAINING_ONLY``: Delisted, newly listed, or missing-funding/mark symbols used for
  broad-spectrum candlestick/structure training with low evolution weight (``0.15``).
"""

from __future__ import annotations

import csv
import functools
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from data.config import REPO_ROOT, load_config
from data.universe import load_contract_types

TIER1_MAINSTREAM_SYMBOLS: frozenset[str] = frozenset(
    {
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
        "BNBUSDT",
        "XRPUSDT",
        "DOGEUSDT",
        "ADAUSDT",
        "AVAXUSDT",
        "LINKUSDT",
        "SUIUSDT",
        "NEARUSDT",
        "AAVEUSDT",
        "LTCUSDT",
        "BCHUSDT",
        "UNIUSDT",
        "DOTUSDT",
        "TRXUSDT",
        "ETCUSDT",
        "XLMUSDT",
        "ATOMUSDT",
        "INJUSDT",
        "APTUSDT",
        "OPUSDT",
        "ARBUSDT",
        "TAOUSDT",
        "ENAUSDT",
        "WLDUSDT",
        "1000PEPEUSDT",
        "1000SHIBUSDT",
        "FILUSDT",
        "CRVUSDT",
        "HBARUSDT",
        "ZECUSDT",
        "ALGOUSDT",
        "RENDERUSDT",
        "RNDRUSDT",
        "TONUSDT",
    }
)

TIER_LABELS_CN: dict[str, str] = {
    "TIER1_MAINSTREAM": "主力主流",
    "TIER2_ACTIVE_PERP": "活跃永续",
    "TIER3_TRAINING_ONLY": "训练扩展",
}

TIER_WEIGHTS: dict[str, float] = {
    "TIER1_MAINSTREAM": 1.00,
    "TIER2_ACTIVE_PERP": 0.55,
    "TIER3_TRAINING_ONLY": 0.15,
}

POOL_MODES: tuple[tuple[str, str], ...] = (
    ("MAINSTREAM_PRIORITY", "★ 主力主流币优先 (推荐·80%主力+20%活跃)"),
    ("MAINSTREAM_ONLY", "纯主力核心主流币 (高流动性防山寨污染)"),
    ("ACTIVE_PERPS", "全部活跃永续合约池 (主力+次主流)"),
    ("ALL_WITH_NON_PERP_TRAINING", "全库广谱训练池 (含无永续/退市训练币)"),
)


@dataclass(frozen=True)
class CoinCatalogEntry:
    symbol: str
    tier: str
    tier_cn: str
    evolution_weight: float
    has_okx_perp: bool
    has_funding: bool
    has_mark5m: bool
    months_count: int
    first_month: str
    last_month: str
    months: list[str]
    funding_months: list[str]
    avg_daily_quote_m: float


def _catalog_paths(store_dir: Path) -> tuple[Path, Path]:
    universe_dir = store_dir / "binance_um" / "universe"
    try:
        universe_dir.mkdir(parents=True, exist_ok=True)
        probe = universe_dir / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return universe_dir / "v2_coin_catalog.json", universe_dir / "v2_coin_catalog.csv"
    except OSError:
        fallback = REPO_ROOT / "data_runtime"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback / "v2_coin_catalog.json", fallback / "v2_coin_catalog.csv"


def _list_parquet_months(folder: Path) -> list[str]:
    if not folder.is_dir():
        return []
    months: list[str] = []
    for f in folder.iterdir():
        if f.suffix == ".parquet" and len(f.stem) == 7 and f.stem[4] == "-":
            months.append(f.stem)
    return sorted(months)


def _estimate_recent_daily_quote_m(trade_dir: Path, symbol: str) -> float:
    d1_dir = trade_dir / symbol / "1d"
    if not d1_dir.is_dir():
        return 0.0
    files = sorted(d1_dir.glob("*.parquet"))
    if not files:
        return 0.0
    try:
        df = pd.read_parquet(files[-1], columns=["quote_volume"])
        if df.empty:
            return 0.0
        val = float(pd.to_numeric(df["quote_volume"], errors="coerce").dropna().mean())
        return round(max(0.0, val) / 1_000_000.0, 2)
    except Exception:  # noqa: BLE001
        return 0.0


def build_coin_catalog(store_dir: Path | None = None) -> dict[str, Any]:
    """Scan local ``binance_um`` store and construct a tiered, indexed coin catalog."""
    resolved_store = store_dir or load_config().store_dir
    base = resolved_store / "binance_um"
    trade_dir = base / "trade"
    fund_dir = base / "funding"
    mark_dir = base / "mark"

    contract_types = load_contract_types()
    entries: list[CoinCatalogEntry] = []

    if trade_dir.is_dir():
        for sym_dir in sorted(trade_dir.iterdir()):
            if not sym_dir.is_dir():
                continue
            symbol = sym_dir.name.upper()
            if contract_types.get(symbol) == "TRADIFI_PERPETUAL":
                continue
            months_5m = _list_parquet_months(sym_dir / "5m")
            if not months_5m:
                continue

            fund_months = _list_parquet_months(fund_dir / symbol)
            mark_months = _list_parquet_months(mark_dir / symbol / "5m")
            has_funding = len(fund_months) > 0
            has_mark5m = len(mark_months) > 0
            last_m = months_5m[-1]
            first_m = months_5m[0]
            avg_q_m = _estimate_recent_daily_quote_m(trade_dir, symbol)

            is_recent = last_m >= "2026-06"
            if symbol in TIER1_MAINSTREAM_SYMBOLS and len(months_5m) >= 6:
                tier = "TIER1_MAINSTREAM"
            elif has_funding and (len(months_5m) >= 12 or (is_recent and len(months_5m) >= 6)):
                tier = "TIER2_ACTIVE_PERP"
            else:
                tier = "TIER3_TRAINING_ONLY"

            has_okx_perp = tier in {"TIER1_MAINSTREAM", "TIER2_ACTIVE_PERP"} or (has_funding and is_recent)
            entries.append(
                CoinCatalogEntry(
                    symbol=symbol,
                    tier=tier,
                    tier_cn=TIER_LABELS_CN[tier],
                    evolution_weight=TIER_WEIGHTS[tier],
                    has_okx_perp=has_okx_perp,
                    has_funding=has_funding,
                    has_mark5m=has_mark5m,
                    months_count=len(months_5m),
                    first_month=first_m,
                    last_month=last_m,
                    months=months_5m,
                    funding_months=fund_months,
                    avg_daily_quote_m=avg_q_m,
                )
            )

    # Sort Tier1 first, then Tier2, then Tier3, descending by months_count and daily quote volume
    tier_order = {"TIER1_MAINSTREAM": 0, "TIER2_ACTIVE_PERP": 1, "TIER3_TRAINING_ONLY": 2}
    entries.sort(key=lambda e: (tier_order[e.tier], -e.months_count, -e.avg_daily_quote_m, e.symbol))

    tier_counts = {
        "TIER1_MAINSTREAM": sum(1 for e in entries if e.tier == "TIER1_MAINSTREAM"),
        "TIER2_ACTIVE_PERP": sum(1 for e in entries if e.tier == "TIER2_ACTIVE_PERP"),
        "TIER3_TRAINING_ONLY": sum(1 for e in entries if e.tier == "TIER3_TRAINING_ONLY"),
    }
    total_coin_months = sum(e.months_count for e in entries)

    payload: dict[str, Any] = {
        "version": 2,
        "generated_at_utc": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "store_dir": str(resolved_store),
        "summary": {
            "total_symbols": len(entries),
            "total_coin_months": total_coin_months,
            "tier_counts": tier_counts,
            "with_funding": sum(1 for e in entries if e.has_funding),
            "with_mark5m": sum(1 for e in entries if e.has_mark5m),
            "training_only_symbols": tier_counts["TIER3_TRAINING_ONLY"],
        },
        "symbols": {e.symbol: asdict(e) for e in entries},
    }

    json_path, csv_path = _catalog_paths(resolved_store)
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "symbol",
                "tier",
                "tier_cn",
                "evolution_weight",
                "has_okx_perp",
                "has_funding",
                "has_mark5m",
                "months_count",
                "first_month",
                "last_month",
                "avg_daily_quote_m",
            ]
        )
        for e in entries:
            w.writerow(
                [
                    e.symbol,
                    e.tier,
                    e.tier_cn,
                    e.evolution_weight,
                    int(e.has_okx_perp),
                    int(e.has_funding),
                    int(e.has_mark5m),
                    e.months_count,
                    e.first_month,
                    e.last_month,
                    e.avg_daily_quote_m,
                ]
            )
    payload["catalog_json_path"] = str(json_path)
    payload["catalog_csv_path"] = str(csv_path)
    return payload


def build_or_load_coin_catalog(store_dir: Path | None = None, *, force_rebuild: bool = False) -> dict[str, Any]:
    """Load cached tiered coin catalog if valid, otherwise rebuild from local parquet store."""
    resolved_store = store_dir or load_config().store_dir
    if not force_rebuild:
        for candidate in (
            resolved_store / "binance_um" / "universe" / "v2_coin_catalog.json",
            REPO_ROOT / "data_runtime" / "v2_coin_catalog.json",
        ):
            if candidate.is_file():
                try:
                    data = json.loads(candidate.read_text(encoding="utf-8"))
                    if data.get("version") == 2 and isinstance(data.get("symbols"), dict) and data["symbols"]:
                        data["catalog_json_path"] = str(candidate)
                        return data
                except (OSError, ValueError):
                    pass
    return build_coin_catalog(resolved_store)


def select_pool_candidates(
    catalog: dict[str, Any],
    pool_mode: str,
    first_month: str,
    last_month: str,
) -> list[dict[str, Any]]:
    """Filter indexed coins that have at least 1 valid 5m month inside ``[first_month, last_month]``."""
    allowed_tiers = {
        "MAINSTREAM_ONLY": {"TIER1_MAINSTREAM"},
        "MAINSTREAM_PRIORITY": {"TIER1_MAINSTREAM", "TIER2_ACTIVE_PERP"},
        "ACTIVE_PERPS": {"TIER1_MAINSTREAM", "TIER2_ACTIVE_PERP"},
        "ALL_WITH_NON_PERP_TRAINING": {"TIER1_MAINSTREAM", "TIER2_ACTIVE_PERP", "TIER3_TRAINING_ONLY"},
    }.get(pool_mode, {"TIER1_MAINSTREAM", "TIER2_ACTIVE_PERP"})

    out: list[dict[str, Any]] = []
    for sym, info in catalog.get("symbols", {}).items():
        if info.get("tier") not in allowed_tiers:
            continue
        valid_months = [m for m in info.get("months", []) if first_month <= m <= last_month]
        if not valid_months:
            continue
        item = dict(info)
        item["symbol"] = sym
        item["valid_months"] = valid_months
        out.append(item)
    return out


def _prev_month(month: str) -> str:
    y, m = int(month[:4]), int(month[5:7])
    if m == 1:
        return f"{y - 1:04d}-12"
    return f"{y:04d}-{m - 1:02d}"


@functools.lru_cache(maxsize=64)
def _read_5m_parquet_cached(
    path_str: str, mtime_ns: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    del mtime_ns  # Cache invalidation key when underlying parquet file changes
    df = pd.read_parquet(Path(path_str), columns=["open_time", "open", "high", "low", "close", "volume"])
    if df.empty:
        empty_i = np.empty(0, dtype=np.int64)
        empty_f = np.empty(0, dtype=np.float64)
        for arr in (empty_i, empty_f):
            arr.setflags(write=False)
        return empty_i, empty_f, empty_f, empty_f, empty_f, empty_f
    df = df.sort_values("open_time").drop_duplicates(subset=["open_time"])
    ts = (df["open_time"].astype("int64") // 10**6).to_numpy(dtype=np.int64)
    o = df["open"].to_numpy(dtype=np.float64)
    h = df["high"].to_numpy(dtype=np.float64)
    lo = df["low"].to_numpy(dtype=np.float64)
    c = df["close"].to_numpy(dtype=np.float64)
    v = np.maximum(0.0, df["volume"].to_numpy(dtype=np.float64))
    valid = np.isfinite(o) & np.isfinite(h) & np.isfinite(lo) & np.isfinite(c) & (c > 0) & (o > 0) & (lo > 0)
    res = (ts[valid], o[valid], h[valid], lo[valid], c[valid], v[valid])
    for arr in res:
        arr.setflags(write=False)
    return res


def _read_5m_parquet(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    mtime_ns = path.stat().st_mtime_ns
    return _read_5m_parquet_cached(str(path), mtime_ns)


def _load_funding_series(base: Path, symbol: str, months: list[str], ts_ms: np.ndarray) -> np.ndarray:
    out = np.zeros(len(ts_ms), dtype=np.float64)
    if len(ts_ms) == 0:
        return out
    frames = []
    for m in months:
        p = base / "funding" / symbol / f"{m}.parquet"
        if p.is_file():
            try:
                df = pd.read_parquet(p, columns=["funding_time", "funding_rate"])
                if not df.empty:
                    frames.append(df)
            except Exception:  # noqa: BLE001
                continue
    if not frames:
        return out
    merged = pd.concat(frames, ignore_index=True).sort_values("funding_time")
    fts = (merged["funding_time"].astype("int64") // 10**6).to_numpy(dtype=np.int64)
    fr = pd.to_numeric(merged["funding_rate"], errors="coerce").fillna(0.0).to_numpy(dtype=np.float64)
    idx = np.searchsorted(fts, ts_ms, side="right") - 1
    ok = idx >= 0
    out[ok] = fr[idx[ok]]
    return out


@functools.lru_cache(maxsize=64)
def _load_bundle_cached(
    symbol: str,
    month: str,
    store_str: str,
    prev_month_warmup: int,
    cur_mtime_ns: int,
    prev_mtime_ns: int,
    fund_sig: tuple[tuple[str, int], ...],
) -> dict[str, Any]:
    del cur_mtime_ns, fund_sig  # Used in cache key for mtime invalidation
    base = Path(store_str) / "binance_um"
    cur_path = base / "trade" / symbol / "5m" / f"{month}.parquet"
    ts_cur, o_cur, h_cur, l_cur, c_cur, v_cur = _read_5m_parquet(cur_path)
    if len(ts_cur) == 0:
        raise ValueError(f"Empty 5m bars in {cur_path}")

    prev_m = _prev_month(month)
    prev_path = base / "trade" / symbol / "5m" / f"{prev_m}.parquet"
    prefix_len = 0
    months_used = [month]
    if prev_month_warmup > 0 and prev_mtime_ns > 0 and prev_path.is_file():
        ts_p, o_p, h_p, l_p, c_p, v_p = _read_5m_parquet(prev_path)
        if len(ts_p) > 0 and int(ts_cur[0] - ts_p[-1]) <= 600_000:
            take = min(prev_month_warmup, len(ts_p))
            prefix_len = take
            months_used = [prev_m, month]
            ts_cur = np.concatenate([ts_p[-take:], ts_cur])
            o_cur = np.concatenate([o_p[-take:], o_cur])
            h_cur = np.concatenate([h_p[-take:], h_cur])
            l_cur = np.concatenate([l_p[-take:], l_cur])
            c_cur = np.concatenate([c_p[-take:], c_cur])
            v_cur = np.concatenate([v_p[-take:], v_cur])

    fr = _load_funding_series(base, symbol, months_used, ts_cur)
    for arr in (ts_cur, o_cur, h_cur, l_cur, c_cur, v_cur, fr):
        arr.setflags(write=False)
    return {
        "symbol": symbol,
        "month": month,
        "prefix_len": prefix_len,
        "ts_ms": ts_cur,
        "open": o_cur,
        "high": h_cur,
        "low": l_cur,
        "close": c_cur,
        "volume": v_cur,
        "funding": fr,
    }


def load_coin_month_5m_bundle(
    symbol: str,
    month: str,
    store_dir: Path | None = None,
    *,
    prev_month_warmup: int = 280,
) -> dict[str, Any]:
    """Load continuous 5m OHLCV + aligned funding for ``month`` with seamless prior-month warmup.

    Works uniformly for Tier-1/2 perpetuals AND Tier-3 non-perp / delisted training coins:
    missing funding defaults to 0.0, missing prior month simply starts warmup inside ``month``.
    """
    resolved_store = store_dir or load_config().store_dir
    base = resolved_store / "binance_um"
    cur_path = base / "trade" / symbol / "5m" / f"{month}.parquet"
    if not cur_path.is_file():
        raise FileNotFoundError(f"5m parquet missing: {cur_path}")

    cur_mtime_ns = cur_path.stat().st_mtime_ns
    prev_m = _prev_month(month)
    prev_path = base / "trade" / symbol / "5m" / f"{prev_m}.parquet"
    prev_mtime_ns = prev_path.stat().st_mtime_ns if (prev_month_warmup > 0 and prev_path.is_file()) else 0

    fund_items: list[tuple[str, int]] = []
    for m in ([prev_m, month] if prev_mtime_ns > 0 else [month]):
        fp = base / "funding" / symbol / f"{m}.parquet"
        if fp.is_file():
            try:
                fund_items.append((m, fp.stat().st_mtime_ns))
            except OSError:
                pass

    bundle = _load_bundle_cached(
        symbol,
        month,
        str(resolved_store),
        prev_month_warmup,
        cur_mtime_ns,
        prev_mtime_ns,
        tuple(fund_items),
    )
    return dict(bundle)


def _main() -> int:
    catalog = build_coin_catalog()
    s = catalog["summary"]
    tc = s["tier_counts"]
    print(
        f"Indexed {s['total_symbols']} symbols ({s['total_coin_months']} coin-months) -> "
        f"{catalog.get('catalog_json_path')}"
    )
    print(
        f"  TIER1_MAINSTREAM={tc['TIER1_MAINSTREAM']} | "
        f"TIER2_ACTIVE_PERP={tc['TIER2_ACTIVE_PERP']} | "
        f"TIER3_TRAINING_ONLY={tc['TIER3_TRAINING_ONLY']}"
    )
    print(f"  with_funding={s['with_funding']} | with_mark5m={s['with_mark5m']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
