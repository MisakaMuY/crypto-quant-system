from decimal import Decimal as D

import pytest

from execution.paper import paper_feedback
from execution.paper_portfolio import PaperPortfolio
from execution.runtime_store import RuntimeStore
from risk.paper_portfolio import allocate, occupied_budgets
from tests.test_live_demo_engine import STEP, ResearchClient, Scanner
from tests.test_okx_demo_broker import response


def portfolio(tmp_path):
    now = [100 * STEP]
    client = ResearchClient(lambda: now[0])
    symbols = ["BTC", "ETH", "SOL", "XRP", "ADA", "DOGE"]
    instruments = [
        {**client.instrument, "instId": s + "-USDT-SWAP", "instFamily": s + "-USDT", "ctValCcy": s}
        for s in symbols
    ]
    client.publicGetPublicInstruments = lambda _: response(*instruments)
    client.publicGetPublicFundingRate = lambda p: response(
        {
            "instId": p["instId"],
            "ts": str(now[0]),
            "maxFundingRate": ".0001",
            "minFundingRate": "-.0001",
        }
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("Portfolio may not use private APIs or exchange orders")

    for name in dir(client):
        if name.startswith("private") or name in {"create_order", "set_leverage"}:
            setattr(client, name, forbidden)
    store = RuntimeStore(tmp_path / "local-paper" / "history.sqlite3")
    store.begin("test", {"status": "SCANNING"})
    instance = PaperPortfolio(client, Scanner(lambda: now[0]), store, D(100), 3, 5)
    scan = {
        "decision_at_ms": now[0],
        "rows": [
            {"instrument": s + "-USDT-SWAP", "symbol": s + "/USDT:USDT", "regime": "RANGE"}
            for s in symbols
        ],
    }
    return instance, client, store, now, scan


def test_five_real_plugin_positions_share_one_account_and_sixth_is_refused(tmp_path):
    p, client, store, now, scan = portfolio(tmp_path)
    p.cycle(scan)
    account = p.account()
    assert len(account["positions"]) == 5
    assert scan["rows"][-1]["reason"] == "PORTFOLIO_POSITION_LIMIT"
    capital, risk = occupied_budgets(account["positions"])
    assert capital <= D(100) and risk <= p.account(marked=True)["equity"] * D(".01")
    assert all(occupied_budgets([position])[0] <= 20 for position in account["positions"])
    assert account["cash"] < 1000 and account["cash"] > 999
    assert all(e.broker.account()["initial_equity"] == "0" for e in p.engines.values())
    assert client.creates == [] and client.leverages == []


def test_restart_recovers_all_positions_without_creating_more_funds_or_duplicates(tmp_path):
    p, client, store, now, scan = portfolio(tmp_path)
    p.cycle(scan)
    before = p.account()
    recovered = PaperPortfolio(client, p.scanner, store, D(100), 3, 5)
    assert recovered.account() == before
    recovered.cycle(scan)
    assert recovered.account() == before
    with pytest.raises(ValueError, match="exposure"):
        recovered.manual_resume("test")


def test_each_position_stops_independently_then_portfolio_history_and_cash_reconcile(tmp_path):
    p, client, store, now, scan = portfolio(tmp_path)
    store.rolling_cache("paper-allocation", {"max_positions": 5})
    p.cycle(scan)
    now[0] += 5000
    client.publicGetPublicMarkPrice = lambda params: response(
        {"ts": str(now[0]), "markPx": "190" if params["instId"] == "ETH-USDT-SWAP" else "196.8"}
    )
    p.tick(new_entries=False)
    assert len(p.account()["positions"]) == 4
    assert p.account()["closed"][0]["symbol"] == "ETH/USDT:USDT"
    now[0] += 8 * STEP
    p.tick(new_entries=False)
    assert not p.account()["positions"]
    report = paper_feedback(store)
    assert report["local_closed_positions"] == 5
    assert p.account()["cash"] == D(1000) + D(report["modeled_net_pnl"])
    p.tick(new_entries=False)
    assert paper_feedback(store)["local_closed_positions"] == 5


def test_pause_and_stop_never_open_new_positions_and_still_manage_existing_ones(tmp_path):
    p, client, store, now, scan = portfolio(tmp_path)
    store.control(pause=True)
    p.cycle(scan)
    assert not p.account()["positions"]
    store.control(pause=False)
    p.cycle(scan)
    store.control(stop=True)
    now[0] += 8 * STEP
    p.tick(new_entries=False)
    p.cycle(scan)
    assert not p.account()["positions"] and len(p.account()["closed"]) == 5


def test_shared_circuit_rejects_new_positions_after_account_loss(tmp_path):
    import sqlite3

    from validation_core.contracts import canonical

    p, client, store, now, scan = portfolio(tmp_path)
    p.circuit_snapshot()
    account = p.legacy.broker.account()
    account["cash"] = "960"
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE paper_account SET payload=? WHERE id=1", (canonical(account),))
    # An unexplained balance change cannot silently redefine the daily baseline.
    with pytest.raises(ValueError, match="baseline changed"):
        p.cycle(scan)
    assert not p.account()["positions"]


def test_allocations_do_not_allow_duplicate_contracts_or_ignore_reserved_costs(tmp_path):
    p, client, store, now, scan = portfolio(tmp_path)
    p.cycle({**scan, "rows": scan["rows"][:1]})
    positions = p.account()["positions"]
    assert (
        allocate(
            total=D(100),
            equity=D(1000),
            cash=D(1000),
            positions=positions,
            max_positions=5,
            symbol=positions[0]["symbol"],
        ).investment
        == 0
    )
    limited = allocate(
        total=D(10),
        equity=D(1000),
        cash=D(1000),
        positions=positions,
        max_positions=5,
        symbol="NEW/USDT:USDT",
    )
    assert limited.investment == 0
    with pytest.raises(ValueError, match="1..5"):
        PaperPortfolio(client, p.scanner, store, D(100), 3, 6)


def test_long_public_scan_checks_pending_triggers_before_whole_scan_finishes(tmp_path, monkeypatch):
    p, client, store, now, scan = portfolio(tmp_path)
    engine = p.engine("BTC/USDT:USDT")
    engine.store.rolling_cache("live-armed", {"plans": {"pending": {"state": "ARMED"}}})
    calls = []
    monkeypatch.setattr(engine, "tick", lambda **kwargs: calls.append(kwargs["new_entries"]))
    # No new cycle() call: progress from a lengthy public history fetch must
    # still drive the previously frozen conditional plan.
    p.progress({"phase": "STRATEGY_HISTORY"})
    assert calls == [True]
    store.control(pause=True)
    now[0] += 5000
    p.progress({"phase": "STRATEGY_HISTORY"})
    assert calls == [True]
