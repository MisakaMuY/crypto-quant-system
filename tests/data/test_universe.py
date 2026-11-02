import json

import pandas as pd

from data import source, universe
from data.universe import ALLOW, COIN, TRADFI, UNKNOWN, UniverseConfig

CFG = UniverseConfig(
    start="2026-02",
    top_n=2,
    volume_days=30,
    min_age_days=60,
    tradfi_since="2025-12",
    allow=frozenset({"XAUUSDT"}),
    crypto_confirmed=frozenset({"NEWCOINUSDT"}),
)
TYPES = {"BTCUSDT": "PERPETUAL", "AAPLUSDT": "TRADIFI_PERPETUAL", "XAUUSDT": "TRADIFI_PERPETUAL"}


def _daily(volumes: dict[str, float], start="2025-10-01", end="2026-03-31") -> pd.DataFrame:
    days = pd.date_range(start, end, freq="D", tz="UTC")
    return pd.concat(
        pd.DataFrame({"open_time": days, "quote_volume": v, "symbol": s})
        for s, v in volumes.items()
    )


def test_classify_uses_official_type_then_listing_date_then_confirmation():
    assert universe.classify("XAUUSDT", "2025-12", TYPES, CFG) == ALLOW
    assert universe.classify("AAPLUSDT", "2026-04", TYPES, CFG) == TRADFI
    assert universe.classify("BTCUSDT", "2020-01", TYPES, CFG) == COIN
    assert universe.classify("OLDUSDT", "2023-05", TYPES, CFG) == COIN  # 早于第一个股票合约
    assert universe.classify("NEWCOINUSDT", "2026-02", TYPES, CFG) == COIN
    assert universe.classify("MSFTUSDT", "2026-04", TYPES, CFG) == UNKNOWN  # 不猜


def test_pool_excludes_tradfi_and_unconfirmed_but_reports_unconfirmed():
    daily = _daily({"AAPLUSDT": 900, "MYSTUSDT": 800, "XAUUSDT": 50, "BTCUSDT": 100, "ETHUSDT": 10})
    classes = {"AAPLUSDT": TRADFI, "MYSTUSDT": UNKNOWN, "XAUUSDT": ALLOW, "BTCUSDT": COIN,
               "ETHUSDT": COIN}  # fmt: skip
    result = universe.monthly_pool(daily, classes, CFG, "2026-02")
    assert result.pool.symbol.tolist() == ["BTCUSDT", "XAUUSDT"]
    assert result.pool["rank"].tolist() == [1, 2]
    assert result.unconfirmed.to_dict("records") == [
        {"month": "2026-02", "symbol": "MYSTUSDT", "would_rank": 1}
    ]


def test_pool_uses_only_data_before_the_month():
    daily = _daily({"AUSDT": 100, "BUSDT": 50, "CUSDT": 10})
    later = daily.open_time >= "2026-02-01"
    daily.loc[later & (daily.symbol == "CUSDT"), "quote_volume"] = 10_000  # 二月才爆量
    classes = dict.fromkeys(["AUSDT", "BUSDT", "CUSDT"], COIN)
    pool = universe.monthly_pool(daily, classes, CFG, "2026-03").pool
    assert pool[pool.month == "2026-02"].symbol.tolist() == ["AUSDT", "BUSDT"]  # 看不到二月
    assert pool[pool.month == "2026-03"].symbol.tolist()[0] == "CUSDT"  # 三月初才可知


def test_pool_requires_minimum_listing_age():
    daily = pd.concat([_daily({"AUSDT": 1, "BUSDT": 2}), _daily({"NEWUSDT": 999}, "2025-12-20")])
    classes = dict.fromkeys(["AUSDT", "BUSDT", "NEWUSDT"], COIN)
    pool = universe.monthly_pool(daily, classes, CFG, "2026-03").pool
    assert "NEWUSDT" not in pool[pool.month == "2026-02"].symbol.tolist()  # 二月初上市 43 天
    assert "NEWUSDT" in pool[pool.month == "2026-03"].symbol.tolist()  # 三月初 71 天


def test_months_needed_adds_warmup_month_and_stops_at_last_complete_month():
    pool = pd.DataFrame({"month": ["2026-02", "2026-03", "2026-03"],
                         "symbol": ["AUSDT", "AUSDT", "BUSDT"]})  # fmt: skip
    need = universe.months_needed(pool, last_month="2026-02")
    assert need.to_dict("records") == [
        {"symbol": "AUSDT", "month": "2026-01"},
        {"symbol": "AUSDT", "month": "2026-02"},
        {"symbol": "BUSDT", "month": "2026-02"},
    ]


def test_contract_types_come_from_testnet_exchange_info():
    info = {"symbols": [
        {"symbol": "XAUUSDT", "contractType": "TRADIFI_PERPETUAL", "underlyingType": "COMMODITY",
         "underlyingSubType": ["TradFi"]},
        {"symbol": "BTCUSDT", "contractType": "PERPETUAL", "underlyingType": "COIN",
         "underlyingSubType": []},
    ]}  # fmt: skip
    urls = []

    def fetch(url: str) -> bytes:
        urls.append(url)
        return json.dumps(info).encode()

    rows = source.fetch_contract_types(fetch)
    assert urls == [source.TESTNET_EXCHANGE_INFO] and "testnet" in urls[0]
    assert [r["symbol"] for r in rows] == ["BTCUSDT", "XAUUSDT"]
    assert rows[1]["underlying_sub_type"] == "TradFi"


def test_repo_config_keeps_only_gold_among_tradfi():
    cfg = universe.load_universe_config()
    assert cfg.allow == {"XAUUSDT"} and cfg.top_n == 50
    types = universe.load_contract_types()
    assert types["XAUUSDT"] == "TRADIFI_PERPETUAL" and types["BTCUSDT"] == "PERPETUAL"
    assert not cfg.crypto_confirmed & {s for s, t in types.items() if t == "TRADIFI_PERPETUAL"}


def test_missing_duplicate_or_invalid_ranking_day_never_enters_new_pool():
    daily = _daily({"OKUSDT": 1, "GAPUSDT": 100, "DUPUSDT": 200, "BADUSDT": 300})
    at = pd.Timestamp("2026-01-10", tz="UTC")
    daily = daily[~((daily.symbol == "GAPUSDT") & (daily.open_time == at))]
    duplicate = daily[(daily.symbol == "DUPUSDT") & (daily.open_time == at)]
    daily = pd.concat([daily, duplicate], ignore_index=True)
    daily["quote_volume"] = daily.quote_volume.astype(float)
    daily.loc[(daily.symbol == "BADUSDT") & (daily.open_time == at), "quote_volume"] = float("inf")
    result = universe.monthly_pool(
        daily, dict.fromkeys(daily.symbol.unique(), COIN), CFG, "2026-02"
    )
    assert result.pool.symbol.tolist() == ["OKUSDT"]
    assert set(result.incomplete.symbol) == {"GAPUSDT", "DUPUSDT", "BADUSDT"}
