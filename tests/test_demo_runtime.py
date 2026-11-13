import json
from collections import Counter
from decimal import Decimal as D

import pytest

from execution import service
from execution.market_scan import DAY, STEP, PublicScanner
from execution.runtime_store import RuntimeStore, exclusive_file

NOW = 100 * DAY + 100 * STEP


class PublicClient:
    id = "okx"
    verbose = False
    options = {"sandboxMode": True}
    headers = {"x-simulated-trading": "1"}

    def __init__(self):
        self.calls = Counter()
        self.instruments = [
            self.instrument("BTC"),
            self.instrument("ETH"),
            self.instrument("STOCK", "3"),
        ]
        self.missing = False
        self.future = False

    @staticmethod
    def instrument(base, category="1"):
        return {
            "instId": base + "-USDT-SWAP",
            "instType": "SWAP",
            "state": "live",
            "ctType": "linear",
            "settleCcy": "USDT",
            "listTime": str(DAY),
            "instCategory": category,
        }

    def publicGetPublicTime(self):  # noqa: N802
        return {"code": "0", "data": [{"ts": str(NOW)}]}

    def publicGetPublicInstruments(self, params):  # noqa: N802
        return {"code": "0", "data": self.instruments}

    def publicGetMarketHistoryCandles(self, params):  # noqa: N802
        self.calls[params["bar"]] += 1
        start = NOW // DAY * DAY if params["bar"] == "1Dutc" else NOW // STEP * STEP
        step, count = (DAY, 30) if params["bar"] == "1Dutc" else (STEP, 100)
        rows = [
            [str(start - i * step), "100", "102", "99", str(100 + i / 100), "10", "10", "1000", "1"]
            for i in range(1, count + 1)
        ]
        if params["instId"].startswith("ETH"):
            for row in rows:
                row[7] = "2000"
        if self.missing:
            rows = rows[1:]
        if self.future:
            rows.insert(0, [str(start), "100", "101", "99", "100", "10", "10", "999999", "0"])
        return {"code": "0", "data": rows}


def scanner(tmp_path):
    store = RuntimeStore(tmp_path / "history.sqlite3")
    client = PublicClient()
    return PublicScanner(client, store, clock=lambda: NOW), client, store


def test_universe_uses_complete_prior_days_official_category_and_deterministic_turnover(tmp_path):
    scan, client, _ = scanner(tmp_path)
    client.future = True
    universe = scan.universe(NOW)
    assert [r["instrument"] for r in universe["eligible"]] == ["ETH-USDT-SWAP", "BTC-USDT-SWAP"]
    assert universe["eligible"][0]["turnover_30d_usdt"] == "60000"
    assert universe["excluded"] == [
        {"instrument": "STOCK-USDT-SWAP", "reason": "ASSET_CATEGORY_UNKNOWN_OR_EXCLUDED"}
    ]
    assert client.calls["1Dutc"] == 2
    client.instruments[0]["state"] = "suspend"
    cached = scan.universe(NOW)
    assert [r["instrument"] for r in cached["eligible"]] == ["ETH-USDT-SWAP"]
    assert client.calls["1Dutc"] == 2


def test_incomplete_coverage_is_not_ranked_as_zero_or_added_to_qualified_pool(tmp_path):
    scan, client, _ = scanner(tmp_path)
    client.missing = True
    universe = scan.universe(NOW)
    assert universe["eligible"] == []
    assert any(r["reason"] == "DAILY_TURNOVER_COVERAGE_UNKNOWN" for r in universe["excluded"])


def test_observation_scan_never_turns_unadmitted_candidates_into_orders(tmp_path):
    scan, client, _ = scanner(tmp_path)
    client.future = True
    result = scan.scan(scan.universe(NOW))
    assert result["orders_submitted"] == 0 and len(result["rows"]) == 2
    assert all(
        r["execution_admitted"] is False and r["reason"] == "NO_ADMITTED_STRATEGY"
        for r in result["rows"]
    )
    assert all(r["history_bars"] == 70 for r in result["rows"])
    assert all(r["decision_at_ms"] == NOW // STEP * STEP for r in result["rows"])


def test_runtime_ownership_controls_and_kernel_lock_prevent_duplicate_workers(tmp_path):
    store = RuntimeStore(tmp_path / "history.sqlite3")
    store.begin("first", {"status": "STARTING"})
    store.control(pause=True)
    assert store.snapshot()["pause_requested"] is True
    with exclusive_file(store.path.with_suffix(".service.lock")):
        with pytest.raises(OSError), exclusive_file(store.path.with_suffix(".service.lock")):
            pass
    store.publish("first", {"status": "SCANNING"})
    with pytest.raises(ValueError, match="ownership"):
        store.publish("other", {"status": "SHOULD_NOT_WRITE"})
    store.control(stop=True)
    assert store.snapshot()["stop_requested"] is True


def test_service_once_really_scans_and_records_no_order_blockers(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "OKX_LATEST", tmp_path / "okx-demo-session.json")
    scan, client, store = scanner(tmp_path)
    monkeypatch.setattr(
        service,
        "connect_store",
        lambda _: (client, store, {"account_mode": "1", "position_mode": "net_mode"}),
    )
    monkeypatch.setattr(service, "PublicScanner", lambda *_args, **_kwargs: scan)
    monkeypatch.setattr(service, "admitted_versions", lambda: ())
    monkeypatch.setattr(service, "research_versions", lambda: ())
    result = service.run_service(tmp_path / ".env", D(100), 3, once=True)
    assert result["status"] == "ONE_SCAN_FINISHED_NO_ORDERS"
    assert result["orders_submitted"] == 0 and result["execution_enabled"] is False
    assert "NO_ADMITTED_STRATEGY" in result["blockers"]
    event = store.history.events()[-1]
    assert event["event"] == "MARKET_SCAN_COMPLETE"
    assert len(json.loads(event["evidence_json"])["scan"]["rows"]) == 2


def test_once_is_observation_only_even_when_the_account_supports_contracts(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "OKX_LATEST", tmp_path / "okx-demo-session.json")
    scan, client, store = scanner(tmp_path)
    monkeypatch.setattr(
        service,
        "connect_store",
        lambda _: (client, store, {"account_mode": "2", "position_mode": "net_mode"}),
    )
    monkeypatch.setattr(service, "PublicScanner", lambda *_a, **_k: scan)
    monkeypatch.setattr(service, "admitted_versions", lambda: ())
    monkeypatch.setattr(service, "research_versions", lambda: (("P01_DUAL_5M", "1.0.0"),))
    monkeypatch.setattr(service, "plan_observation", lambda _s, _d, result, *_, **_kw: result)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("--once cannot start a trading manager")

    monkeypatch.setattr(service, "LiveDemoEngine", forbidden)
    result = service.run_service(tmp_path / ".env", D(100), 3, once=True)
    assert result["execution_enabled"] is False and result["orders_submitted"] == 0
    assert result["status"] == "ONE_SCAN_FINISHED_NO_ORDERS"


@pytest.mark.parametrize(
    "amount,leverage", [(D(0), 3), (D("NaN"), 3), (D(100), 101), (D(100), True)]
)
def test_invalid_runtime_settings_do_not_start_a_session(amount, leverage):
    with pytest.raises(ValueError):
        service.validate_settings(amount, leverage)
