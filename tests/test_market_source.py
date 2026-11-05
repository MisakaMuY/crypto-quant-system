import json
from decimal import Decimal

import pytest

from execution.market_scan import PublicScanner
from execution.market_source import PublicReadClient, source_metadata
from execution.runtime_store import RuntimeStore
from research.market_data_audit import audit_sources, candle_summary
from tests.test_demo_runtime import NOW, STEP, PublicClient


def reader(identity):
    c = PublicClient()
    c.options = {"sandboxMode": identity == "OKX_DEMO_PUBLIC_V1"}
    c.headers = {"x-simulated-trading": "1"} if c.options["sandboxMode"] else {}
    if identity == "OKX_PRODUCTION_PUBLIC_V1":
        original = c.publicGetMarketHistoryCandles

        def candles(params):
            r = original(params)
            for b in r["data"]:
                b[5] = "20"
            return r

        c.publicGetMarketHistoryCandles = candles
    return PublicReadClient(identity, transport=c)


def test_public_reader_forbids_accounts_orders_credentials_and_mode_changes():
    client = reader("OKX_PRODUCTION_PUBLIC_V1")
    assert source_metadata(client)["environment"] == "PRODUCTION_PUBLIC"
    for name in ["privateGetAccountBalance", "create_order", "set_leverage", "request"]:
        with pytest.raises(AttributeError):
            getattr(client, name)
    client._transport.apiKey = "SYNTHETIC_TEST_KEY"
    with pytest.raises(ValueError, match="credential-free"):
        client.publicGetPublicTime()
    with pytest.raises(ValueError):
        PublicReadClient("LIVE_ACCOUNT")


def test_cache_is_separate_from_other_environment_and_unlabelled_legacy(tmp_path):
    store = RuntimeStore(tmp_path / "history.sqlite3")
    demo = PublicScanner(reader("OKX_DEMO_PUBLIC_V1"), store, clock=lambda: NOW)
    prod = PublicScanner(reader("OKX_PRODUCTION_PUBLIC_V1"), store, clock=lambda: NOW)
    store.rolling_cache("rolling-history:BTC-USDT-SWAP:300000", {"rows": [["legacy"]]})
    d = demo.history("BTC-USDT-SWAP", STEP, 100, NOW)
    p = prod.history("BTC-USDT-SWAP", STEP, 100, NOW)
    assert d[-1].volume == 10 and p[-1].volume == 20
    assert store.cached("rolling-history:BTC-USDT-SWAP:300000")["rows"] == [["legacy"]]
    assert demo.universe(NOW)["market_data_source"] != prod.universe(NOW)["market_data_source"]
    with pytest.raises(ValueError, match="sources differ"):
        prod.scan(demo.universe(NOW))


def test_short_history_does_not_discard_warmup_or_force_another_download(tmp_path):
    store = RuntimeStore(tmp_path / "history.sqlite3")
    c = PublicClient()
    scan = PublicScanner(c, store, clock=lambda: NOW)
    full = scan.history("BTC-USDT-SWAP", STEP, 100, NOW)
    assert scan.history("BTC-USDT-SWAP", STEP, 70, NOW) == full[-70:]
    assert scan.history("BTC-USDT-SWAP", STEP, 100, NOW) == full
    assert c.calls["5m"] == 1
    row = store.cached("market:OKX_DEMO_PUBLIC_V1:rolling-history:BTC-USDT-SWAP:300000")
    assert len(row["rows"]) == 100 and row["source"] == scan.source


def test_scan_rejects_cross_client_private_calls_and_source_mutation(tmp_path):
    c = PublicClient()
    scan = PublicScanner(c, RuntimeStore(tmp_path / "history.sqlite3"), clock=lambda: NOW)
    scan.server_time()
    with pytest.raises(ValueError, match="mix clients"):
        scan.read(PublicClient().publicGetPublicTime)
    with pytest.raises(ValueError, match="mix clients"):
        scan.read(lambda: {"code": "0", "data": []})
    c.options = {"sandboxMode": False}
    with pytest.raises(ValueError, match="environment"):
        scan.server_time()


def test_zero_volume_is_valid_but_missing_duplicate_unconfirmed_and_invalid_are_not():
    rows = PublicClient().publicGetMarketHistoryCandles({"instId": "BTC-USDT-SWAP", "bar": "5m"})[
        "data"
    ]
    rows[0][5] = "0"
    summary, bars = candle_summary(rows, NOW, 70)
    assert summary["coverage_complete"] and summary["zero_volume_bars"] == 1
    summary, _ = candle_summary(rows[1:], NOW, 70)
    assert len(summary["missing_or_invalid_at_ms"]) == 1
    summary, _ = candle_summary(rows + [rows[1]], NOW, 70)
    assert not summary["coverage_complete"] and len(summary["duplicate_at_ms"]) == 1
    rows[0][8] = "0"
    rows[1][5] = "NaN"
    summary, _ = candle_summary(rows, NOW, 70)
    assert not summary["coverage_complete"] and len(summary["missing_or_invalid_at_ms"]) == 2


def test_comparison_preserves_both_raw_sources_and_never_reports_strategy_success(tmp_path):
    p = tmp_path / "audit"
    report = audit_sources(["BTC-USDT-SWAP"], NOW, 70, p, factory=reader)
    assert report["comparisons"][0]["volume_differences"] == 70
    assert report["orders_submitted"] == report["private_api_calls"] == 0
    assert report["credentials_loaded"] is False and report["strategy_validation_success"] is False
    raw = json.loads((p / "PublicResponses.json").read_bytes())
    assert len(raw) == 2
    with pytest.raises(FileExistsError):
        audit_sources(["BTC-USDT-SWAP"], NOW, 70, p, factory=reader)


def test_new_live_plan_source_is_frozen_and_tamper_or_removal_is_rejected(tmp_path, monkeypatch):
    from execution.live_plans import freeze_candidate
    from execution.live_source import verify_live_archive
    from tests.test_live_demo_engine import engine
    from validation_core.contracts import digest
    from validation_strategies.range_reversion import PARAMETERS, RangeReversionPlugin

    instance, client, store, now = engine(tmp_path, monkeypatch)
    instance.scanner.source = {"id": "OKX_DEMO_PUBLIC_V1"}
    row = {"symbol": "BTC/USDT:USDT", "instrument": "BTC-USDT-SWAP", "regime": "RANGE"}
    plan, path = freeze_candidate(
        instance.scanner, store, row, RangeReversionPlugin(), PARAMETERS, now[0], Decimal(100), 3
    )
    manifest, checked = verify_live_archive(path)
    binding = json.loads((path / "MarketDataSource.json").read_bytes())
    assert checked == plan and digest(binding) == manifest.simulation_config_hash
    binding["market_data_source"] = {"id": "OKX_PRODUCTION_PUBLIC_V1"}
    (path / "MarketDataSource.json").write_text(json.dumps(binding), encoding="utf-8")
    with pytest.raises(ValueError, match="source changed"):
        verify_live_archive(path)
    (path / "MarketDataSource.json").unlink()
    with pytest.raises(ValueError, match="source is missing"):
        verify_live_archive(path)
