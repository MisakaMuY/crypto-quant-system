import pytest

from execution.market_scan import PublicScanner
from execution.runtime_store import RuntimeStore
from tests.test_demo_runtime import PublicClient


def test_slightly_slow_local_clock_does_not_make_new_quote_future(tmp_path):
    now = [10000]
    client = PublicClient()

    def timestamp():
        now[0] += 100
        return {"code": "0", "data": [{"ts": "10300"}]}

    client.publicGetPublicTime = timestamp
    scanner = PublicScanner(client, RuntimeStore(tmp_path / "h.sqlite3"), clock=lambda: now[0])
    assert scanner.server_time() == 10300
    # Actual server at receive is at most 10400. Conservative time is 10400.
    assert scanner.exchange_clock() == 10400
    assert 0 <= scanner.exchange_clock() - 10380 <= 2000
    assert scanner.exchange_clock() - 8000 > 2000
    now[0] -= 100
    assert scanner.exchange_clock() == 10400


def test_slow_clock_sample_is_retried_boundedly_then_refused(tmp_path):
    now = [10000]
    count = [0]
    client = PublicClient()

    def timestamp():
        count[0] += 1
        now[0] += 1100
        return {"code": "0", "data": [{"ts": str(now[0])}]}

    client.publicGetPublicTime = timestamp
    scanner = PublicScanner(client, RuntimeStore(tmp_path / "h.sqlite3"), clock=lambda: now[0])
    with pytest.raises(ValueError, match="too uncertain"):
        scanner.server_time()
    assert count[0] == 3


def test_normal_stop_requests_stop_without_resetting_runtime(tmp_path, monkeypatch):
    from execution import service
    from execution.__main__ import main

    path = tmp_path / "h.sqlite3"
    store = RuntimeStore(path)
    store.begin("owner", {"investment": "5000"})
    monkeypatch.setattr(service, "okx_history_path", lambda: path)
    assert main(["okx-stop"]) == 0
    assert store.snapshot()["stop_requested"] is True
    assert store.snapshot()["investment"] == "5000"
    assert main(["okx-stop", "--mode", "live"]) == 1
