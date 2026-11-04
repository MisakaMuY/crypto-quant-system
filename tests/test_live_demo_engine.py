import json
from dataclasses import replace
from decimal import Decimal as D

import pytest

from execution.live_engine import LiveDemoEngine
from execution.live_plans import freeze_candidate
from execution.okx_demo import account_history_path
from execution.runtime_store import RuntimeStore
from tests.test_okx_demo_broker import Client, response
from tests.validation_core.test_false_break import (
    context as false_context,
)
from tests.validation_core.test_false_break import (
    fixture as false_history,
)
from tests.validation_core.test_range_reversion import STEP, fixture
from validation_core.contracts import Bar, digest
from validation_core.plugins import generate_frozen_plan, verify_plugin_archive
from validation_strategies.false_break import (
    PARAMETERS as FALSE_PARAMS,
)
from validation_strategies.false_break import (
    STEP as FALSE_STEP,
)
from validation_strategies.false_break import (
    FalseBreakPlugin,
)
from validation_strategies.range_reversion import PARAMETERS, RangeReversionPlugin


class ResearchClient(Client):
    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.all_orders = {}
        self.instrument = {
            "instId": "BTC-USDT-SWAP",
            "instType": "SWAP",
            "state": "live",
            "ctType": "linear",
            "settleCcy": "USDT",
            "ctValCcy": "BTC",
            "ctVal": "1",
            "ctMult": "1",
            "lotSz": ".001",
            "minSz": ".001",
            "tickSz": ".01",
            "instFamily": "BTC-USDT",
        }

    def publicGetPublicInstruments(self, params):  # noqa: N802
        return response(self.instrument)

    def privateGetAccountBalance(self, params):  # noqa: N802
        return response(
            {
                "details": [
                    {
                        "ccy": "USDT",
                        "eq": "1000",
                        "cashBal": "1000",
                        "upl": "0",
                        "availEq": "1000",
                        "availBal": "1000",
                    }
                ]
            }
        )

    def privateGetAccountTradeFee(self, params):  # noqa: N802
        return response({"takerU": "-.0005"})

    def publicGetPublicPositionTiers(self, params):  # noqa: N802
        return response({"minSz": "0", "maxSz": "100", "mmr": ".005", "maxLever": "100"})

    def publicGetPublicFundingRate(self, params):  # noqa: N802
        return response(
            {
                "instId": self.instrument["instId"],
                "ts": str(self.clock()),
                "maxFundingRate": ".0001",
                "minFundingRate": "-.0001",
            }
        )

    def privateGetAccountBills(self, params):  # noqa: N802
        return response()

    def privateGetAccountPositionsHistory(self, params):  # noqa: N802
        if len(self.creates) < 2:
            return response()
        return response(
            {
                "posId": "test-position",
                "instType": "SWAP",
                "type": "2",
                "ccy": "USDT",
                "openAvgPx": "196.8",
                "closeAvgPx": "196.5",
                "instId": self.instrument["instId"],
                "mgnMode": "isolated",
                "posSide": "net",
                "cTime": str(100 * STEP),
                "uTime": str(self.clock()),
                "closeTotalPos": self.creates[0][3],
                "pnl": "-1",
                "fee": "-.1",
                "fundingFee": "0",
                "liqPenalty": "0",
                "settledPnl": "0",
                "realizedPnl": "-1.1",
            }
        )

    def publicGetMarketBooks(self, params):  # noqa: N802
        return response(
            {
                "ts": str(self.clock()),
                "asks": [["196.8", "100", "0", "1"]],
                "bids": [["196.79", "100", "0", "1"]],
            }
        )

    def publicGetPublicMarkPrice(self, params):  # noqa: N802
        return response({"ts": str(self.clock()), "instId": "BTC-USDT-SWAP", "markPx": "196.8"})

    def create_order(self, *args):
        result = super().create_order(*args)
        self.order["avgPx"] = "196.8"
        self.all_orders[self.order["clOrdId"]] = dict(self.order)
        if not args[5]["reduceOnly"]:
            self.algos[0]["slTriggerPx"] = args[5]["attachAlgoOrds"][0]["slTriggerPx"]
        return result

    def privateGetTradeOrder(self, params):  # noqa: N802
        return response(self.all_orders[params["clOrdId"]])


class Scanner:
    def __init__(self, clock):
        self.clock = clock

    def read(self, method, *args):
        return method(*args)["data"]

    def history(self, *args):
        return fixture()

    def server_time(self):
        return self.clock()


def engine(tmp_path, monkeypatch):
    monkeypatch.setattr("execution.live_engine.research_venue_allowed", lambda _venue: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    now = [100 * STEP]

    def clock():
        return now[0]

    client = ResearchClient(clock)
    store = RuntimeStore(account_history_path("1234"))
    instance = LiveDemoEngine(client, Scanner(clock), store, D(100), 3)
    instance.clock = instance.broker.clock = instance.controller.clock = clock
    return instance, client, store, now


def test_actual_research_plugin_risk_broker_controller_exit_and_cost_archive_synthetic(
    tmp_path, monkeypatch
):
    instance, client, store, now = engine(tmp_path, monkeypatch)
    scan = {
        "decision_at_ms": now[0],
        "rows": [{"instrument": "BTC-USDT-SWAP", "symbol": "BTC/USDT:USDT", "regime": "RANGE"}],
    }
    assert instance.cycle(scan) == "OPEN"
    assert len(client.creates) == 1
    event = next(e for e in store.history.events() if e["event"] == "ENTRY_INTENT_RESERVED")
    risk = json.loads(event["evidence_json"])["intent"]["risk"]
    assert risk["strategy_admitted"] is False and risk["research_demo_authorized"] is True
    assert D(risk["available_margin"]) <= 100
    archive = next((store.path.parent / "live-plans").iterdir())
    manifest, _ = verify_plugin_archive(archive)
    assert manifest.split == "LIVE_DEMO"
    now[0] += 8 * STEP
    assert instance.manage() == "READY"
    assert len(client.creates) == 2 and client.creates[-1][5]["reduceOnly"] is True
    settled = next(e for e in store.history.events() if e["event"] == "LIVE_POSITION_SETTLED")
    assert json.loads(settled["evidence_json"])["settlement"]["net_pnl"] == "-1.1"


def test_unknown_funding_blocks_research_even_with_a_real_plugin_signal(tmp_path, monkeypatch):
    instance, client, store, now = engine(tmp_path, monkeypatch)
    client.publicGetPublicFundingRate = lambda _: response(
        {"instId": "BTC-USDT-SWAP", "ts": str(now[0])}
    )
    scan = {
        "decision_at_ms": now[0],
        "rows": [{"instrument": "BTC-USDT-SWAP", "symbol": "BTC/USDT:USDT", "regime": "RANGE"}],
    }
    assert instance.cycle(scan) == "READY"
    assert client.creates == []
    assert any(e["event"] == "LIVE_RESEARCH_CANDIDATE_SKIPPED" for e in store.history.events())


def test_manual_resume_cannot_forget_a_timed_out_entry(tmp_path, monkeypatch):
    instance, client, store, now = engine(tmp_path, monkeypatch)
    client.fail_create = True
    scan = {
        "decision_at_ms": now[0],
        "rows": [{"instrument": "BTC-USDT-SWAP", "symbol": "BTC/USDT:USDT", "regime": "RANGE"}],
    }
    assert instance.cycle(scan) == "RECONCILE"
    with pytest.raises(ValueError, match="unresolved"):
        instance.manual_resume("synthetic test")
    assert store.history.snapshot()[0] == "RECONCILE" and len(client.creates) == 1


def test_closed_position_cooldown_is_part_of_the_next_frozen_live_plan(tmp_path, monkeypatch):
    instance, client, store, now = engine(tmp_path, monkeypatch)
    scan = {
        "decision_at_ms": now[0],
        "rows": [{"instrument": "BTC-USDT-SWAP", "symbol": "BTC/USDT:USDT", "regime": "RANGE"}],
    }
    assert instance.cycle(scan) == "OPEN"
    now[0] += 8 * STEP
    assert instance.manage() == "READY"
    shifted = tuple(
        replace(
            b,
            start_ms=b.start_ms + 8 * STEP,
            end_ms=b.end_ms + 8 * STEP,
            available_at_ms=b.end_ms + 8 * STEP,
        )
        for b in fixture()
    )
    instance.scanner.history = lambda *_: shifted
    row = {"instrument": "BTC-USDT-SWAP", "symbol": "BTC/USDT:USDT"}
    plan, _ = freeze_candidate(
        instance.scanner, store, row, RangeReversionPlugin(), PARAMETERS, now[0], D(100), 3
    )
    assert plan.decision == "NO_TRADE" and "COOLDOWN_ACTIVE" in plan.reason_codes
    assert len(client.creates) == 2


@pytest.mark.parametrize("mode", ["THIRD_CLOSE", "CANCELLED", "LATE"])
def test_conditional_research_uses_closed_trigger_time_and_never_backdates_or_resubmits(
    tmp_path, monkeypatch, mode
):
    instance, client, store, now = engine(tmp_path, monkeypatch)
    manifest = replace(false_context().manifest, symbol="BTC/USDT:USDT", split="LIVE_DEMO")
    now[0] = manifest.decision_at_ms
    instance.controller.reconcile(now[0])
    archive = store.path.parent / "live-plans" / "armed-synthetic"
    plan = generate_frozen_plan(
        FalseBreakPlugin(), manifest, dict(FALSE_PARAMS), false_history(), archive
    )
    store.rolling_cache(
        "live-armed", {"plans": {digest(plan): {"path": str(archive), "state": "ARMED"}}}
    )
    count = 3 if mode == "THIRD_CLOSE" else 1
    future = []
    for i in range(count):
        start = manifest.decision_at_ms + i * FALSE_STEP
        future.append(
            Bar(
                start,
                start + FALSE_STEP,
                "100",
                "100.4",
                "99.4" if mode == "CANCELLED" else "99.7",
                "100.25" if i == count - 1 else "100.1",
                "1000",
                start + FALSE_STEP,
            )
        )
    instance.scanner.history = lambda *_: false_history()[-(70 - count) :] + tuple(future)
    now[0] = manifest.decision_at_ms + count * FALSE_STEP + (11000 if mode == "LATE" else 1000)
    submitted = []
    instance.submit_plan = lambda _plan, _instrument, **kwargs: (
        submitted.append(kwargs) or "SYNTHETIC_TEST_REJECTED"
    )
    instance.tick()
    state = store.cached("live-armed")["plans"][digest(plan)]["state"]
    if mode == "THIRD_CLOSE":
        assert state == "TRIGGER_OBSERVED" and len(submitted) == 1
        assert submitted[0]["expires_at_ms"] == plan.valid_until_ms + 10000
        instance.tick()
        assert len(submitted) == 1
    else:
        assert state == ("CANCELLED" if mode == "CANCELLED" else "MISSED_ENTRY_LATENCY_CAP")
        assert submitted == []
    assert client.creates == []
