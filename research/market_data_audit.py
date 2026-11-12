"""Bounded, credential-free comparison of demo and production public candles."""

import argparse
import json
import re
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from execution.market_source import PublicReadClient, source_metadata
from validation_core.contracts import canonical

STEP = 300_000


def candle_summary(rows, cutoff, count):
    expected = set(range(cutoff - count * STEP, cutoff, STEP))
    valid, invalid, duplicate, unconfirmed = {}, [], [], []
    for row in rows:
        try:
            stamp = int(row[0])
            if stamp not in expected:
                continue
            if len(row) != 9 or row[8] != "1":
                unconfirmed.append(stamp)
                continue
            values = [Decimal(str(x)) for x in row[1:8]]
            if any(not n.is_finite() or n < 0 for n in values) or any(n <= 0 for n in values[:4]):
                raise ValueError()
            if not values[2] <= min(values[0], values[3]) <= max(values[0], values[3]) <= values[1]:
                raise ValueError()
            if stamp in valid:
                duplicate.append(stamp)
                valid.pop(stamp)
                continue
            if stamp not in duplicate:
                valid[stamp] = row
        except (ValueError, TypeError, IndexError, ArithmeticError):
            invalid.append(row[0] if row else None)
    missing = sorted(expected - valid.keys())
    summary = {
        "expected_bars": count,
        "confirmed_valid_bars": len(valid),
        "missing_or_invalid_at_ms": missing,
        "invalid_at_ms": invalid,
        "duplicate_at_ms": duplicate,
        "unconfirmed_at_ms": unconfirmed,
        "zero_volume_bars": sum(Decimal(str(r[5])) == 0 for r in valid.values()),
        "coverage_complete": not (missing or invalid or duplicate),
        "zero_volume_is_not_missing": True,
    }
    return summary, valid


def audit_sources(instruments, cutoff: int, count: int, output: Path, *, factory=PublicReadClient):
    if (
        type(cutoff) is not int
        or cutoff < count * STEP
        or cutoff % STEP
        or type(count) is not int
        or not 1 <= count <= 300
        or not instruments
        or len(instruments) > 20
        or len(set(instruments)) != len(instruments)
        or any(not re.fullmatch(r"[A-Z0-9]+-USDT-SWAP", i) for i in instruments)
    ):
        raise ValueError("Bounded aligned 5m USDT swap comparison required")
    if output.exists():
        raise FileExistsError(output)
    output.mkdir(parents=True)
    raw, comparisons = {}, []
    for instrument in instruments:
        values, summaries = {}, {}
        for identity in ("OKX_DEMO_PUBLIC_V1", "OKX_PRODUCTION_PUBLIC_V1"):
            client = factory(identity)
            source = source_metadata(client)
            response = client.publicGetMarketHistoryCandles(
                {"instId": instrument, "bar": "5m", "after": str(cutoff), "limit": "300"}
            )
            if response.get("code") != "0" or not isinstance(response.get("data"), list):
                raise ValueError("Public candle comparison response unknown")
            key = instrument + ":" + identity
            raw[key] = {"source": source, "observed_response": response}
            summaries[identity], values[identity] = candle_summary(response["data"], cutoff, count)
        demo, production = values.values()
        common = sorted(demo.keys() & production.keys())
        comparisons.append(
            {
                "instrument": instrument,
                "sources": summaries,
                "common_valid_bars": len(common),
                "close_differences": sum(
                    Decimal(demo[t][4]) != Decimal(production[t][4]) for t in common
                ),
                "volume_differences": sum(
                    Decimal(demo[t][5]) != Decimal(production[t][5]) for t in common
                ),
                "demo_zero_production_positive": sum(
                    Decimal(demo[t][5]) == 0 < Decimal(production[t][5]) for t in common
                ),
                "maximum_close_difference_bps": str(
                    max(
                        (
                            abs(Decimal(demo[t][4]) / Decimal(production[t][4]) - 1) * 10000
                            for t in common
                        ),
                        default=Decimal(0),
                    )
                ),
            }
        )
    raw_bytes = (canonical(raw) + "\n").encode()
    (output / "PublicResponses.json").write_bytes(raw_bytes)
    report = {
        "kind": "PUBLIC_MARKET_SOURCE_AUDIT_V1",
        "decision_at_ms": cutoff,
        "interval_ms": STEP,
        "bars_per_source": count,
        "comparisons": comparisons,
        "credentials_loaded": False,
        "private_api_calls": 0,
        "orders_submitted": 0,
        "strategy_validation_success": False,
        "parameter_changes": False,
        "files": {"PublicResponses.json": sha256(raw_bytes).hexdigest()},
        "interpretation": "Source differences and data quality only; no strategy verdict",
    }
    (output / "CandleSourceAudit.json").write_bytes((canonical(report) + "\n").encode())
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instruments", nargs="+", required=True)
    parser.add_argument("--cutoff-ms", type=int, required=True)
    parser.add_argument("--bars", type=int, default=70)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = audit_sources(args.instruments, args.cutoff_ms, args.bars, args.output)
    print(
        json.dumps(
            {
                "report": str(args.output / "CandleSourceAudit.json"),
                "comparisons": report["comparisons"],
                "orders_submitted": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
