from decimal import Decimal as D

import pytest

from execution.paper import PaperBroker, PaperEngine, paper_feedback
from execution.runtime_store import RuntimeStore
from tests.test_live_demo_engine import STEP, ResearchClient, Scanner
from tests.test_okx_demo_broker import response


def paper(tmp_path):
    now = [100 * STEP]

    def clock():
        return now[0]

    client = ResearchClient(clock)

    def forbidden(*_args, **_kwargs):
        raise AssertionError(
            "A local simulation cannot call an authenticated API or create an exchange order"
        )

    for name in [
        n for n in dir(client) if n.startswith("private") or n in {"create_order", "set_leverage"}
    ]:
        setattr(client, name, forbidden)
    store = RuntimeStore(tmp_path / "local-paper" / "history.sqlite3")
    engine = PaperEngine(client, Scanner(clock), store, D(100), 3)
    scan = {
        "decision_at_ms": now[0],
        "rows": [{"instrument": "BTC-USDT-SWAP", "symbol": "BTC/USDT:USDT", "regime": "RANGE"}],
    }
    return engine, client, store, now, scan


def test_local_model_runs_strategy_entry_stop_holding_exit_and_accounting_without_private_api(
    tmp_path,
):
    engine, client, store, now, scan = paper(tmp_path)
    assert engine.cycle(scan) == "OPEN"
    position = engine.broker.account()["position"]
    assert position["strategy_id"] == "STR011_RANGE_5M_RESEARCH"
    assert client.creates == [] and client.leverages == []
    assert any(e["event"] == "MODEL_STOP_CONFIRMED" for e in store.history.events())
    now[0] += 8 * STEP
    assert engine.manage() == "READY"
    closed = engine.broker.closed()
    assert len(closed) == 1 and closed[0]["venue"] == "LOCAL_PAPER"
    assert closed[0]["actual_exchange_net_pnl"] is None
    assert closed[0]["cost_basis"] == "MODEL_ASSUMPTION"
    assert D(engine.broker.account()["cash"]) == D(1000) + D(closed[0]["modeled_net_pnl"])
    report = paper_feedback(store)
    assert report["formal_admission"] is False and report["actual_exchange_net_pnl"] is None
    assert report["local_closed_positions"] == 1
    restarted = PaperEngine(client, engine.scanner, store, D(100), 3)
    assert restarted.broker.account()["cash"] == engine.broker.account()["cash"]
    assert len(restarted.broker.closed()) == 1


def test_model_mark_stop_closes_only_the_virtual_position(tmp_path):
    engine, client, _store, _now, scan = paper(tmp_path)
    assert engine.cycle(scan) == "OPEN"
    client.publicGetPublicMarkPrice = lambda _: response(
        {"ts": str(engine.clock()), "markPx": "190"}
    )
    assert engine.manage() == "READY"
    assert engine.broker.account()["position"] is None
    assert engine.broker.closed()[0]["exit_reason"] == "MODEL_MARK_STOP"
    assert client.creates == []


def test_local_broker_rejects_clients_with_credentials_and_private_methods(tmp_path):
    engine, client, store, _now, _scan = paper(tmp_path)
    with pytest.raises(ValueError, match="private"):
        engine.broker._read(client.privateGetAccountConfig)
    client.apiKey = "SYNTHETIC_TEST_NOT_A_REAL_KEY"
    with pytest.raises(ValueError, match="credentials"):
        PaperBroker(client, store)


def test_paper_order_cannot_be_sent_through_okx_demo_transport(tmp_path, monkeypatch):
    from dataclasses import replace

    from execution.okx_demo import DemoTransportError
    from tests.test_demo_controller import intent
    from tests.test_okx_demo_broker import broker

    instance, client = broker(tmp_path, monkeypatch)
    request = replace(intent(), risk=replace(intent().risk, execution_venue="LOCAL_PAPER"))
    with pytest.raises(DemoTransportError, match="PAPER_REQUEST"):
        instance.submit_protected_entry(request, D(1))
    assert client.creates == []


def test_pausing_during_signal_evaluation_blocks_entry_before_risk_or_transport(tmp_path):
    engine, client, store, now, scan = paper(tmp_path)
    store.begin("test", {"status": "SCANNING"})
    store.control(pause=True)
    engine.cycle(scan)
    assert engine.broker.account()["position"] is None
    assert client.creates == []
    assert not any(e["event"] == "MODEL_STOP_CONFIRMED" for e in store.history.events())


def test_default_run_ignores_env_and_uses_only_local_worker(monkeypatch, tmp_path, capsys):
    from execution import __main__ as cli
    from execution import paper_service

    calls = []

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Default run cannot construct an authenticated client")

    def local(investment, leverage, *, once):
        calls.append((investment, leverage, once))
        return {"status": "LOCAL_PAPER_ONE_SCAN_FINISHED", "private_api_calls": 0}

    monkeypatch.setattr(cli, "client_from_local_env", forbidden)
    monkeypatch.setattr(paper_service, "run_paper_service", local)
    assert cli.main(["run", "--once", "--env-file", str(tmp_path / "does-not-exist.env")]) == 0
    assert calls == [(D(100), 3, True)]
    assert '"private_api_calls":0' in capsys.readouterr().out
