"""Immutable public OKX history snapshots via ccxt; never reads credentials."""

import json
import re
import time
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import ccxt
import pandas as pd

from exchange.okx import proxy_url

STEPS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1Dutc": 86_400_000}
METHODS = {
    "publicGetPublicTime",
    "publicGetPublicInstruments",
    "publicGetMarketHistoryCandles",
    "publicGetMarketHistoryMarkPriceCandles",
    "publicGetPublicFundingRateHistory",
    "publicGetMarketBooks",
    "publicGetPublicOpenInterest",
}


def public_client():
    options = {
        "enableRateLimit": True,
        "timeout": 20_000,
        "verbose": False,
        "options": {"maxRetriesOnFailure": 0},
    }
    if proxy := proxy_url({}):
        options["httpsProxy"] = proxy
    return ccxt.okx(options)


def utc_ms(value):
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    return int(stamp.timestamp() * 1000)


def stable_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        stream.write("\n")


class Collector:
    def __init__(self, client, output, progress=lambda _: None):
        if (
            client.id != "okx"
            or client.verbose is not False
            or any(getattr(client, k, None) for k in ("apiKey", "secret", "password"))
        ):
            raise ValueError("Public history collector cannot receive credentials")
        self.client, self.output, self.progress = client, Path(output), progress
        self.counter = 0

    def read(self, name, params=None):
        if name not in METHODS:
            raise ValueError("Private or unregistered history endpoint")
        for attempt in range(3):
            try:
                method = getattr(self.client, name)
                result = method(params) if params is not None else method()
                if result.get("code") != "0" or not isinstance(result.get("data"), list):
                    raise ValueError("Public response incomplete")
                self.counter += 1
                self.progress({"requests": self.counter, "endpoint": name})
                return result["data"]
            except (ccxt.NetworkError, ccxt.RateLimitExceeded):
                if attempt == 2:
                    raise ValueError("Public history network retries exhausted") from None
                time.sleep(0.3 * (attempt + 1))

    def candles(self, inst, interval, start, end, kind):
        name = (
            "publicGetMarketHistoryCandles"
            if kind == "trade"
            else "publicGetMarketHistoryMarkPriceCandles"
        )
        limit = 300 if kind == "trade" else 100
        step = STEPS[interval]
        cursor = end
        seen = {}
        folder = self.output / inst / interval / kind
        folder.mkdir(parents=True)
        for page in range((end - start) // step // limit + 5):
            rows = self.read(
                name, {"instId": inst, "bar": interval, "after": str(cursor), "limit": str(limit)}
            )
            stable_json(
                folder / f"page-{page:05d}.json",
                {
                    "endpoint": name,
                    "requested_after_ms": cursor,
                    "received_at_ms": time.time_ns() // 1_000_000,
                    "data": rows,
                },
            )
            if not rows:
                break
            for row in rows:
                expected = 9 if kind == "trade" else 6
                if len(row) != expected:
                    raise ValueError("Unknown candle schema")
                stamp = int(row[0])
                if row[-1] != "1" or not start <= stamp or stamp + step > end:
                    continue
                prices = [Decimal(x) for x in row[1:5]]
                if (
                    any(not p.is_finite() or p <= 0 for p in prices)
                    or prices[1] < max(prices[0], prices[2], prices[3])
                    or prices[2] > min(prices[0], prices[1], prices[3])
                ):
                    raise ValueError("Invalid OHLC")
                if stamp % step or stamp in seen and seen[stamp] != row:
                    raise ValueError("Candle alignment or revision conflict")
                seen[stamp] = row
            oldest = min(int(row[0]) for row in rows)
            if oldest >= cursor:
                raise ValueError("Candle pagination did not advance")
            if oldest <= start:
                break
            cursor = oldest
        ordered = [seen[t] for t in sorted(seen)]
        normalized = [
            {
                "open_time_ms": int(r[0]),
                "open": r[1],
                "high": r[2],
                "low": r[3],
                "close": r[4],
                **({"volume": r[6]} if kind == "trade" else {}),
            }
            for r in ordered
        ]
        stable_json(folder / "normalized.json", normalized)
        expected = (end - start) // step
        missing = expected - len(ordered)
        return {
            "rows": len(ordered),
            "expected_rows": expected,
            "missing_bars": missing,
            "coverage_complete": missing == 0,
            "normalized_file": str((folder / "normalized.json").relative_to(self.output)),
        }

    def funding(self, inst, start, end):
        cursor = end + 1
        seen = {}
        folder = self.output / inst / "funding"
        folder.mkdir(parents=True)
        for page in range(100):
            rows = self.read(
                "publicGetPublicFundingRateHistory",
                {"instId": inst, "after": str(cursor), "limit": "400"},
            )
            stable_json(
                folder / f"page-{page:04d}.json",
                {"received_at_ms": time.time_ns() // 1_000_000, "data": rows},
            )
            if not rows:
                break
            for row in rows:
                stamp = int(row["fundingTime"])
                if row.get("instId") != inst or not row.get("realizedRate"):
                    raise ValueError("Actual settled funding rate unknown")
                rate = Decimal(row["realizedRate"])
                if not rate.is_finite():
                    raise ValueError("Invalid funding rate")
                if stamp in seen and seen[stamp] != row:
                    raise ValueError("Funding revision conflict")
                seen[stamp] = row
            oldest = min(int(r["fundingTime"]) for r in rows)
            if oldest >= cursor:
                raise ValueError("Funding pagination did not advance")
            if oldest < start:
                break
            cursor = oldest
        normalized = []
        prior = None
        for stamp, row in sorted(seen.items()):
            if start <= stamp < end:
                hours = (stamp - prior) / 3_600_000 if prior is not None else None
                normalized.append(
                    {
                        "funding_time_ms": stamp,
                        "funding_rate": row["realizedRate"],
                        "funding_interval_hours": int(hours)
                        if hours is not None and hours.is_integer() and 0 < hours <= 8
                        else None,
                    }
                )
            prior = stamp
        stable_json(folder / "normalized.json", normalized)
        return {
            "rows": len(normalized),
            "coverage_complete": False,
            "limitation": "PUBLIC_HISTORY_RETENTION_AND_SETTLEMENT_SCHEDULE_NOT_CERTIFIED",
            "interval_basis": "OBSERVED_SETTLEMENT_TIME_DIFFERENCE",
            "normalized_file": str((folder / "normalized.json").relative_to(self.output)),
        }

    def collect(self, instruments, interval, start, end):
        if (
            interval not in STEPS
            or start >= end
            or start % STEPS[interval]
            or end % STEPS[interval]
        ):
            raise ValueError("Aligned UTC range and supported interval required")
        if len(set(instruments)) != len(instruments) or any(
            not re.fullmatch(r"[A-Z0-9]+-USDT-SWAP", s) for s in instruments
        ):
            raise ValueError("Unique explicit USDT swap instruments required")
        self.output.mkdir(parents=True, exist_ok=False)
        stamp = int(self.read("publicGetPublicTime")[0]["ts"])
        if end > stamp // STEPS[interval] * STEPS[interval]:
            raise ValueError("No incomplete/future candles may be requested")
        inventory = self.read("publicGetPublicInstruments", {"instType": "SWAP"})
        stable_json(
            self.output / "InstrumentSnapshot.json", {"observed_at_ms": stamp, "data": inventory}
        )
        eligible = {
            r["instId"]: r
            for r in inventory
            if r.get("instType") == "SWAP"
            and r.get("ctType") == "linear"
            and r.get("settleCcy") == "USDT"
            and r.get("state") == "live"
            and r.get("instCategory") == "1"
        }
        datasets = {}
        errors = {}
        for inst in instruments:
            try:
                if inst not in eligible:
                    raise ValueError("Instrument classification or current state not qualified")
                if not eligible[inst].get("listTime") or int(eligible[inst]["listTime"]) > start:
                    raise ValueError("Instrument listing does not cover requested start")
                parts = {
                    kind: self.candles(inst, interval, start, end, kind)
                    for kind in ("trade", "mark")
                }
                parts["funding"] = self.funding(inst, start, end)
                for method, params, label in [
                    ("publicGetMarketBooks", {"instId": inst, "sz": "5"}, "CurrentOrderBook"),
                    (
                        "publicGetPublicOpenInterest",
                        {"instType": "SWAP", "instId": inst},
                        "CurrentOpenInterest",
                    ),
                ]:
                    observations = self.read(method, params)
                    stable_json(
                        self.output / inst / (label + ".json"),
                        {
                            "known_at_ms": time.time_ns() // 1_000_000,
                            "historical_backfill": False,
                            "data": observations,
                        },
                    )
                datasets[inst] = parts
            except Exception as error:
                errors[inst] = str(error) if type(error) is ValueError else type(error).__name__
                self.progress(
                    {"instrument": inst, "status": "INCOMPLETE", "error_type": type(error).__name__}
                )
        manifest = {
            "kind": "OKX_PUBLIC_HISTORY_ARCHIVE_V1",
            "venue": "OKX",
            "start_ms": start,
            "end_ms": end,
            "interval": interval,
            "observed_at_ms": stamp,
            "instruments": instruments,
            "datasets": datasets,
            "errors": errors,
            "private_api_calls": 0,
            "requests": self.counter,
            "market_snapshot_is_not_historical_universe": True,
            "costs_complete": False,
            "limitations": [
                "CURRENT_CONTRACT_RULES_NOT_POINT_IN_TIME",
                "DELISTED_INSTRUMENTS_NOT_COVERED",
                "PUBLIC_FUNDING_HISTORY_UP_TO_THREE_MONTHS",
                "SETTLEMENT_MARK_NOT_CERTIFIED",
                "CURRENT_DEPTH_AND_OPEN_INTEREST_NOT_HISTORICAL_FEATURES",
            ],
        }
        stable_json(self.output / "Archive.json", manifest)
        files = {
            str(p.relative_to(self.output)): sha256(p.read_bytes()).hexdigest()
            for p in self.output.rglob("*")
            if p.is_file()
        }
        stable_json(
            self.output / "Receipt.json", {"kind": "OKX_PUBLIC_DATA_FILE_HASHES_V1", "files": files}
        )
        return manifest


class ArchiveReader:
    source_venue = "OKX"

    def __init__(self, archive):
        self.archive = Path(archive)
        receipt = (self.archive / "Receipt.json").read_bytes()
        self.receipt = json.loads(receipt)
        if self.receipt.get("kind") != "OKX_PUBLIC_DATA_FILE_HASHES_V1":
            raise ValueError("Not an OKX history archive receipt")
        self.source_receipt = {
            "venue": "OKX",
            "archive": str(self.archive.resolve()),
            "sha256": sha256(receipt).hexdigest(),
        }
        self.manifest = self._read("Archive.json")
        if (
            self.manifest.get("kind") != "OKX_PUBLIC_HISTORY_ARCHIVE_V1"
            or self.manifest.get("venue") != "OKX"
        ):
            raise ValueError("Archive venue/schema mismatch")

    def _read(self, name):
        path = (self.archive / name).resolve()
        if not path.is_relative_to(self.archive.resolve()):
            raise ValueError("Archive path escape")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != self.receipt["files"].get(name):
            raise ValueError("Historical source file checksum changed")
        return json.loads(raw)

    def _dataset(self, symbol, kind):
        inst = (
            symbol if symbol.endswith("-USDT-SWAP") else symbol.replace("/USDT:USDT", "-USDT-SWAP")
        )
        if inst.endswith("USDT") and "-" not in inst:
            inst = inst[:-4] + "-USDT-SWAP"
        meta = self.manifest["datasets"][inst][kind]
        return self._read(meta["normalized_file"])

    def load_klines(self, symbol, interval, start=None, end=None, kind="trade", store_dir=None):
        if interval != self.manifest["interval"] or kind not in {"trade", "mark"}:
            raise ValueError("Requested interval/kind not in frozen OKX archive")
        rows = self._dataset(symbol, kind)
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        frame["open_time"] = pd.to_datetime(frame.pop("open_time_ms"), unit="ms", utc=True)
        if start is not None:
            frame = frame[frame.open_time >= pd.to_datetime(utc_ms(start), unit="ms", utc=True)]
        if end is not None:
            frame = frame[frame.open_time < pd.to_datetime(utc_ms(end), unit="ms", utc=True)]
        return frame.reset_index(drop=True)

    def load_funding(self, symbol, start=None, end=None, store_dir=None):
        rows = self._dataset(symbol, "funding")
        rows = [
            r
            for r in rows
            if (start is None or r["funding_time_ms"] >= utc_ms(start))
            and (end is None or r["funding_time_ms"] < utc_ms(end))
        ]
        if any(r["funding_interval_hours"] is None for r in rows):
            raise ValueError("Observed funding cadence unknown; cannot invent it")
        frame = pd.DataFrame(rows)
        if not frame.empty:
            frame["funding_time"] = pd.to_datetime(
                frame.pop("funding_time_ms"), unit="ms", utc=True
            )
        return frame
