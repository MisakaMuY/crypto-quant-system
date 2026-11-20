"""Regression: real scanner must feed all deployed short-window plugins."""

from decimal import Decimal

import pytest

from execution.live_engine import PLUGINS
from execution.live_plans import freeze_candidate
from execution.market_scan import PublicScanner
from execution.runtime_store import RuntimeStore
from tests.test_demo_runtime import NOW, STEP, PublicClient


@pytest.mark.parametrize(
    "strategy",
    [
        "STR004_TREND_PULLBACK_5M_RESEARCH",
        "STR005_BREAKOUT_PULLBACK_5M_RESEARCH",
        "STR023_NR7_BREAKOUT_5M_RESEARCH",
    ],
)
def test_short_plugin_reaches_frozen_signal_through_real_scanner(tmp_path, strategy):
    store = RuntimeStore(tmp_path / "history.sqlite3")
    scanner = PublicScanner(PublicClient(), store, clock=lambda: NOW)
    factory, parameters, _ = PLUGINS[strategy]
    plugin = factory()
    row = {"instrument": "BTC-USDT-SWAP", "symbol": "BTC/USDT:USDT", "actual_observed_at_ms": NOW}
    plan, archive = freeze_candidate(
        scanner, store, row, plugin, parameters, NOW, Decimal("100"), 3
    )
    assert plan.strategy_id == strategy
    assert plan.decision in {"LONG", "SHORT", "NO_TRADE"}
    assert (archive / "MarketDataSource.json").is_file()
    assert row["reason"].startswith("RESEARCH_SIGNAL:")


def test_resumed_control_removes_only_stale_user_pause_blocker(tmp_path):
    store = RuntimeStore(tmp_path / "history.sqlite3")
    payload = {"blockers": ["USER_PAUSED_NEW_ENTRIES", "ACCOUNT_MODE_NOT_SUPPORTED"]}
    store.begin("owner", payload)
    store.control(pause=True)
    assert store.snapshot()["blockers"] == payload["blockers"]
    store.control(pause=False)
    assert store.snapshot()["blockers"] == ["ACCOUNT_MODE_NOT_SUPPORTED"]
    # A concurrent old scan publish cannot reinstate a cleared control flag.
    store.publish("owner", payload)
    assert store.snapshot()["blockers"] == ["ACCOUNT_MODE_NOT_SUPPORTED"]
    store.control(pause=True)
    assert store.snapshot()["pause_requested"] is True


@pytest.mark.parametrize("count", [0, -1, 6501, True, 3.5])
def test_invalid_history_request_still_rejected(tmp_path, count):
    scanner = PublicScanner(PublicClient(), RuntimeStore(tmp_path / "h.sqlite3"))
    with pytest.raises(ValueError, match="Unsupported live history"):
        scanner.history("BTC-USDT-SWAP", STEP, count, NOW)
