"""Causal OKX public-data scanner. A scan never grants order permission."""

import time
from decimal import Decimal, localcontext
from pathlib import Path

import ccxt
import yaml

from execution.market_source import READ_METHODS, source_metadata
from execution.okx_demo import DemoTransportError
from execution.runtime_store import RuntimeStore
from research.features import VERSION as FEATURE_VERSION
from research.features import causal_features
from validation_core.contracts import Bar, digest
from validation_strategies.regime import classify_regime

DAY, STEP = 86_400_000, 300_000
POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "universe.yaml"


def decimal_field(value, *, positive=False):
    if value in (None, "") or isinstance(value, bool):
        raise ValueError("Public numeric field unknown")
    result = Decimal(str(value))
    if not result.is_finite() or result < 0 or positive and result == 0:
        raise ValueError("Invalid public numeric field")
    return result


class PublicScanner:
    def __init__(self, client, store: RuntimeStore, *, clock=None, progress=lambda _: None):
        self.client, self.store, self.progress = client, store, progress
        self._source = None
        self.clock = clock or (lambda: time.time_ns() // 1_000_000)
        self._exchange_offset = 0
        self._last_exchange_clock = 0
        with POLICY_PATH.open(encoding="utf-8") as stream:
            policy = yaml.safe_load(stream)
        self.policy = {key: policy[key] for key in ("top_n", "volume_days", "min_age_days")}
        if self.policy != {"top_n": 50, "volume_days": 30, "min_age_days": 60}:
            raise ValueError("Live universe policy needs an explicit version update")

    @property
    def source(self):
        current = source_metadata(self.client)
        if self._source is None:
            self._source = current
        if current != self._source:
            raise DemoTransportError("MARKET_DATA_SOURCE_CHANGED")
        return dict(current)

    def read(self, method, *args):
        if not any(getattr(self.client, name, None) == method for name in READ_METHODS):
            raise ValueError("Public scanner cannot mix clients or call private APIs")
        for attempt in range(3):
            if source_metadata(self.client) != self.source:
                raise DemoTransportError("MARKET_DATA_SOURCE_CHANGED")
            try:
                with localcontext():
                    response = method(*args)
                if (
                    not isinstance(response, dict)
                    or response.get("code") != "0"
                    or not isinstance(response.get("data"), list)
                ):
                    raise ValueError("Public response unknown")
                return response["data"]
            except (ccxt.NetworkError, ccxt.RateLimitExceeded):
                if attempt < 2:
                    time.sleep(0.25 * (attempt + 1))
                    continue
                break
            except Exception:
                break
        raise DemoTransportError("PUBLIC_DATA_UNKNOWN") from None

    def server_time(self) -> int:
        for _attempt in range(3):
            before = self.clock()
            rows = self.read(self.client.publicGetPublicTime)
            after = self.clock()
            if len(rows) != 1:
                raise ValueError("Server time unknown")
            stamp = int(rows[0]["ts"])
            if abs(stamp - after) > 5_000 or not 0 <= after - before <= 5_000:
                raise ValueError("Local and exchange clocks disagree")
            if after - before <= 1_000:
                break
        else:
            raise ValueError("Exchange clock roundtrip too uncertain")
        # Server generated its timestamp between send and receive. stamp-before
        # is an upper bound on its offset, not a midpoint guess. Biasing age
        # upward preserves TTL rejection; never move the execution clock back.
        self._exchange_offset = max(0, stamp - before)
        return stamp

    def exchange_clock(self):
        value = self.clock() + self._exchange_offset
        self._last_exchange_clock = max(value, self._last_exchange_clock)
        return self._last_exchange_clock

    def history(
        self, instrument: str, interval_ms: int, count: int, cutoff: int
    ) -> tuple[Bar, ...]:
        # Strategy warmup belongs to each plugin; regime classification's 70-bar
        # requirement must not reject valid 30/40/60-bar signal requests.
        if (
            interval_ms not in {STEP, 900_000}
            or cutoff % interval_ms
            or type(count) is not int
            or not 1 <= count <= 6500
        ):
            raise ValueError("Unsupported live history request")
        key = f"market:{self.source['id']}:rolling-history:{instrument}:{interval_ms}"
        saved = self.store.cached(key) or {"rows": []}
        if saved.get("source", self.source) != self.source:
            raise ValueError("Cached market data source changed")
        by_start = {int(row[0]): row for row in saved["rows"]}
        start, cursor = cutoff - count * interval_ms, cutoff
        expected = set(range(start, cutoff, interval_ms))
        for _ in range(30):
            self.progress(
                {
                    "phase": "STRATEGY_HISTORY",
                    "checked": len(expected.intersection(by_start)),
                    "total": count,
                }
            )
            if expected.issubset(by_start):
                break
            rows = self.read(
                self.client.publicGetMarketHistoryCandles,
                {
                    "instId": instrument,
                    "bar": "5m" if interval_ms == STEP else "15m",
                    "after": str(cursor),
                    "limit": "300",
                },
            )
            valid = [
                r
                for r in rows
                if len(r) == 9
                and r[8] == "1"
                and start <= int(r[0]) < cursor
                and int(r[0]) + interval_ms <= cutoff
            ]
            if not valid:
                break
            for row in valid:
                timestamp = int(row[0])
                if timestamp in by_start and by_start[timestamp] != row:
                    raise ValueError("Previously cached confirmed candle changed")
                by_start[timestamp] = row
            cursor = min(int(r[0]) for r in valid)
            if cursor <= start:
                break
        selected = [by_start[t] for t in range(start, cutoff, interval_ms) if t in by_start]
        if len(selected) != count:
            raise ValueError("Complete live strategy history unavailable")
        # A 70-bar exit check must not discard the 6048-bar strategy warmup.
        retained = [by_start[t] for t in sorted(by_start)[-6500:]]
        self.store.rolling_cache(
            key, {"source": self.source, "rows": retained, "observed_at_ms": self.clock()}
        )
        return tuple(
            Bar(
                int(r[0]),
                int(r[0]) + interval_ms,
                *(Decimal(str(r[i])) for i in range(1, 6)),
                int(r[0]) + interval_ms,
            )
            for r in selected
        )

    def universe(self, now_ms: int) -> dict:
        start = now_ms // DAY * DAY
        key = f"market:{self.source['id']}:universe-v1:" + str(start) + ":" + digest(self.policy)
        instruments = self.read(self.client.publicGetPublicInstruments, {"instType": "SWAP"})
        cached = self.store.cached(key)
        live = {r.get("instId"): r for r in instruments if r.get("state") == "live"}
        if cached:
            if cached.get("market_data_source") != self.source:
                raise ValueError("Cached universe source changed")
            result = dict(cached)
            result["eligible"] = [r for r in cached["eligible"] if r["instrument"] in live]
            result["rechecked_at_ms"] = self.clock()
            return result
        eligible, excluded = [], []
        for index, market in enumerate(instruments):
            identifier = market.get("instId", "UNKNOWN")
            self.progress({"phase": "UNIVERSE", "checked": index + 1, "total": len(instruments)})
            reason = None
            if (
                market.get("state") != "live"
                or market.get("instType") != "SWAP"
                or market.get("ctType") != "linear"
                or market.get("settleCcy") != "USDT"
                or not identifier.endswith("-USDT-SWAP")
            ):
                reason = "NOT_ACTIVE_USDT_LINEAR_SWAP"
            elif market.get("instCategory") != "1" and not (
                market.get("instCategory") == "4" and identifier == "XAU-USDT-SWAP"
            ):
                reason = "ASSET_CATEGORY_UNKNOWN_OR_EXCLUDED"
            else:
                try:
                    listed = int(market["listTime"])
                    if listed <= 0 or listed > start - self.policy["min_age_days"] * DAY:
                        reason = "LISTING_AGE_TOO_SHORT_OR_UNKNOWN"
                except (ValueError, KeyError, TypeError):
                    reason = "LISTING_AGE_UNKNOWN"
            if reason is None:
                try:
                    candles = self.read(
                        self.client.publicGetMarketHistoryCandles,
                        {
                            "instId": identifier,
                            "bar": "1Dutc",
                            "after": str(start),
                            "limit": "40",
                        },
                    )
                    complete = [
                        r
                        for r in candles
                        if len(r) == 9 and r[8] == "1" and start - 30 * DAY <= int(r[0]) < start
                    ]
                    complete.sort(key=lambda row: int(row[0]))
                    if [int(r[0]) for r in complete] != [start - i * DAY for i in range(30, 0, -1)]:
                        reason = "DAILY_TURNOVER_COVERAGE_UNKNOWN"
                    else:
                        turnover = sum((decimal_field(r[7]) for r in complete), Decimal(0))
                        if turnover <= 0:
                            reason = "NO_TURNOVER"
                        else:
                            eligible.append(
                                {
                                    "instrument": identifier,
                                    "symbol": identifier.removesuffix("-USDT-SWAP") + "/USDT:USDT",
                                    "turnover_30d_usdt": str(turnover),
                                    "daily_source_hash": digest(complete),
                                    "instrument_source_hash": digest(market),
                                    "list_time_ms": listed,
                                }
                            )
                except Exception:
                    reason = "DAILY_TURNOVER_READ_UNKNOWN"
            if reason:
                excluded.append({"instrument": identifier, "reason": reason})
        eligible.sort(key=lambda row: (-Decimal(row["turnover_30d_usdt"]), row["instrument"]))
        for row in eligible[self.policy["top_n"] :]:
            excluded.append({"instrument": row["instrument"], "reason": "OUTSIDE_TURNOVER_TOP_50"})
        result = {
            "kind": "OKX_LIVE_UNIVERSE_V1",
            "market_data_source": self.source,
            "as_of_day_ms": start,
            "known_at_ms": self.clock(),
            "source_instruments_hash": digest(instruments),
            "policy": self.policy,
            "policy_hash": digest(self.policy),
            "eligible": eligible[: self.policy["top_n"]],
            "excluded": excluded,
            "ranking_basis": "PREVIOUS_30_COMPLETE_UTC_DAYS_QUOTE_TURNOVER",
        }
        self.store.cache(key, result)
        return result

    def scan(self, universe: dict, *, admitted: tuple[str, ...] = ()) -> dict:
        # Classification is observational: no incomplete/future candle is used,
        # and no score is presented as probability or expected return.
        if universe.get("market_data_source", self.source) != self.source:
            raise ValueError("Universe and scanner data sources differ")
        cutoff = self.server_time() // STEP * STEP
        rows = []
        for index, item in enumerate(universe["eligible"]):
            self.progress(
                {"phase": "REGIME", "checked": index + 1, "total": len(universe["eligible"])}
            )
            base = {
                **item,
                "market_data_source": self.source,
                "decision_at_ms": cutoff,
                "execution_admitted": False,
                "selected_strategy": None,
                "decision": "NO_TRADE",
            }
            try:
                candles = self.read(
                    self.client.publicGetMarketHistoryCandles,
                    {
                        "instId": item["instrument"],
                        "bar": "5m",
                        "after": str(cutoff),
                        "limit": "100",
                    },
                )
                complete = [
                    r for r in candles if len(r) == 9 and r[8] == "1" and int(r[0]) + STEP <= cutoff
                ]
                complete.sort(key=lambda row: int(row[0]))
                complete = complete[-70:]
                history = tuple(
                    Bar(
                        int(r[0]),
                        int(r[0]) + STEP,
                        *(Decimal(str(r[i])) for i in range(1, 6)),
                        int(r[0]) + STEP,
                    )
                    for r in complete
                )
                regime = classify_regime(history, cutoff, STEP)
                reason = (
                    "REGIME_UNKNOWN:" + ",".join(regime.reasons)
                    if regime.state == "UNKNOWN"
                    else "NO_ADMITTED_STRATEGY"
                    if not admitted
                    else "PLAN_EVALUATION_REQUIRED"
                )
                rows.append(
                    {
                        **base,
                        "regime": regime.state,
                        "features": regime.features,
                        "regime_version": regime.version,
                        "regime_reasons": regime.reasons,
                        "reason": reason,
                        "history_hash": digest(history),
                        "history_bars": len(history),
                        "s1_feature_version": FEATURE_VERSION,
                        "s1_features": causal_features(history, cutoff, STEP),
                        "availability_model": "CONFIRMED_BAR_CLOSE_OBSERVED_AFTER_FETCH",
                    }
                )
            except Exception:
                rows.append({**base, "regime": "UNKNOWN", "reason": "CLOSED_HISTORY_UNKNOWN"})
        return {
            "kind": "LIVE_OBSERVATION_NOT_STRATEGY_ADMISSION",
            "market_data_source": self.source,
            "known_at_ms": self.clock(),
            "decision_at_ms": cutoff,
            "universe_hash": digest(universe),
            "rows": rows,
            "admitted_strategies": admitted,
            "orders_submitted": 0,
        }
