import json
import sqlite3
import sys
from dataclasses import replace
from decimal import Decimal as D

import pytest

from risk.circuit import CircuitState
from risk.pretrade import assess_pretrade
from risk.simulation_circuit import SimulationCircuitPolicy, from_snapshot
from tests.test_pretrade import request


@pytest.mark.parametrize(
    "changes",
    [
        {"daily_loss_fraction": D(".302834")},
        {"consecutive_losses": 8},
        {"circuit_latched": True},
    ],
)
def test_selected_simulation_policy_ignores_loss_limits_without_rewriting_inputs(changes):
    r = replace(request(), **changes)
    assert assess_pretrade(r).reason == "CIRCUIT_BREAKER"
    policy = SimulationCircuitPolicy("OKX_DEMO", True)
    decision = assess_pretrade(r, simulation_policy=policy)
    assert decision.allowed and decision.estimated_loss <= r.equity * D(".01")
    assert all(getattr(r, key) == value for key, value in changes.items())
    assert (
        assess_pretrade(r, simulation_policy=SimulationCircuitPolicy("OKX_DEMO")).reason
        == "CIRCUIT_BREAKER"
    )


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"daily_loss_fraction": None}, "UNKNOWN_CIRCUIT_STATE"),
        ({"consecutive_losses": None}, "UNKNOWN_CIRCUIT_STATE"),
        ({"atomic_stop_supported": False}, "EXCHANGE_STOP_NOT_VERIFIED"),
        ({"stop_price": D("60")}, "STOP_BEYOND_LIQUIDATION"),
        ({"withdrawal_permission": True}, "API_PERMISSIONS_UNSAFE_OR_UNKNOWN"),
        ({"taker_fee": None}, "UNKNOWN_TAKER_FEE"),
        ({"demo_verified": False}, "DEMO_NOT_VERIFIED"),
    ],
)
def test_test_mode_keeps_data_permissions_protection_and_risk_requirements(changes, reason):
    r = replace(request(), **{"daily_loss_fraction": D(".3"), "circuit_latched": True, **changes})
    assert (
        assess_pretrade(r, simulation_policy=SimulationCircuitPolicy("OKX_DEMO", True)).reason
        == reason
    )


def test_test_policy_rejects_live_wrong_venue_and_non_boolean_settings():
    with pytest.raises(ValueError, match="simulation-only"):
        SimulationCircuitPolicy("LIVE", True)
    with pytest.raises(ValueError, match="boolean"):
        SimulationCircuitPolicy("OKX_DEMO", "true")
    with pytest.raises(ValueError, match="venue mismatch"):
        assess_pretrade(request(), simulation_policy=SimulationCircuitPolicy("LOCAL_PAPER", True))
    with pytest.raises(ValueError):
        assess_pretrade(
            replace(request(), execution_venue="LIVE"),
            simulation_policy=SimulationCircuitPolicy("OKX_DEMO", True),
        )
    assert not from_snapshot({}, "OKX_DEMO").ignore_loss_limits
    assert SimulationCircuitPolicy("OKX_DEMO", True).blocks(
        CircuitState(1, None, 0, False, "UNKNOWN")
    )


@pytest.mark.parametrize("enabled,expected", [(False, "READY"), (True, "OPEN")])
def test_real_engine_chain_uses_test_policy_and_keeps_original_circuit(
    tmp_path, monkeypatch, enabled, expected
):
    from execution.live_engine import LiveDemoEngine
    from execution.research_report import demo_research_report
    from tests.test_live_demo_engine import engine

    old, client, store, now = engine(tmp_path, monkeypatch)
    state = old.circuit.observe(now[0], D(700), verified_day_equity=D(1000))
    instance = LiveDemoEngine(
        client, old.scanner, store, D(100), 3, ignore_simulation_circuit=enabled
    )
    instance.clock = lambda: now[0]
    instance.controller.clock = instance.clock
    instance.broker.clock = instance.clock
    instance._account_circuit = lambda *args: state
    with sqlite3.connect(store.path) as db:
        before = db.execute("SELECT payload FROM circuit_state").fetchone()[0]
    scan = {
        "decision_at_ms": now[0],
        "rows": [{"instrument": "BTC-USDT-SWAP", "symbol": "BTC/USDT:USDT", "regime": "RANGE"}],
    }
    assert instance.cycle(scan) == expected
    assert len(client.creates) == int(enabled)
    if enabled:
        reservation = next(
            e for e in store.history.events() if e["event"] == "ENTRY_INTENT_RESERVED"
        )
        evidence = json.loads(reservation["evidence_json"])
        assert D(evidence["intent"]["risk"]["daily_loss_fraction"]) == D(".3")
        assert evidence["simulation_policy"]["ignore_loss_limits"] is True
        assert client.algos[0]["reduceOnly"] == "true"
        assert demo_research_report(store.history)["simulation_circuit_test_only"] is True
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT payload FROM circuit_state").fetchone()[0] == before


def test_test_resume_keeps_existing_latch_and_still_requires_flat(tmp_path, monkeypatch):
    from execution.live_engine import LiveDemoEngine
    from tests.test_live_demo_engine import engine

    old, client, store, now = engine(tmp_path, monkeypatch)
    state = old.circuit.observe(now[0], D(700), verified_day_equity=D(1000))
    instance = LiveDemoEngine(client, old.scanner, store, D(100), 3, ignore_simulation_circuit=True)
    instance.clock = lambda: now[0]
    instance.broker.clock = instance.clock
    instance._account_circuit = lambda *args: state
    assert instance.manual_resume("explicit test") == "READY"
    with sqlite3.connect(store.path) as db:
        data = json.loads(db.execute("SELECT payload FROM circuit_state").fetchone()[0])
    assert data["latched"] is True and D(data["daily_loss_fraction"]) == D(".3")
    client.positions = [{"pos": "-1"}]
    with pytest.raises(ValueError, match="confirmed flat"):
        instance.manual_resume("test")


def test_cli_rejects_live_or_attempt_to_change_running_policy_before_accessing_credentials(
    monkeypatch,
):
    from execution.__main__ import main

    for args in [
        ["okx-run", "--mode", "live", "--ignore-simulation-circuit", "true"],
        ["okx-resume", "--ignore-simulation-circuit", "true"],
        ["okx-account", "--ignore-simulation-circuit", "true"],
    ]:
        with pytest.raises(SystemExit) as exit:
            main(args)
        assert exit.value.code == 2


def test_public_worker_can_only_forward_explicit_boolean_test_policy():
    from execution.background import validate_worker

    args = [sys.executable, "-m", "execution", "run", "--ignore-simulation-circuit", "true"]
    assert validate_worker(args, "paper")[1][-2:] == ["--ignore-simulation-circuit", "true"]
    with pytest.raises(ValueError):
        validate_worker([*args[:-1], "sometimes"], "paper")


def test_native_settings_send_selected_policy_and_live_disables_control(
    qapp, tmp_path, monkeypatch
):
    from app.pages import okx_trading

    monkeypatch.setattr(okx_trading, "okx_history_path", lambda: None)
    page = okx_trading.OkxTradingPage(env_path=tmp_path / "ignored.env")
    assert page.circuit_mode.currentData() is False
    page.circuit_mode.setCurrentIndex(1)
    captured = []
    monkeypatch.setattr(okx_trading, "spawn_okx_service", lambda *a, **kw: captured.append(kw) or 1)
    page.account_read = {"available_usdt": "1000"}
    page.start_button.setEnabled(True)
    page.start_service()
    assert captured[0]["ignore_simulation_circuit"] is True
    page.exchange_mode.setCurrentIndex(1)
    assert not page.circuit_mode.isEnabled() and not page.start_button.isEnabled()


@pytest.mark.parametrize("enabled", [False, True])
def test_local_shared_portfolio_obeys_policy_but_not_manual_pause(tmp_path, enabled):
    from execution.paper_portfolio import PaperPortfolio, portfolio_feedback
    from tests.test_paper_portfolio import portfolio

    old, client, store, now, scan = portfolio(tmp_path)
    instance = PaperPortfolio(
        client, old.scanner, store, D(100), 3, 5, ignore_simulation_circuit=enabled
    )
    # Known latched state isolates policy routing; no balance or baseline is reset.
    state = CircuitState(now[0], D(".3"), 8, True, "CIRCUIT_BREAKER")
    instance.circuit_snapshot = lambda: state
    store.control(pause=True)
    instance.cycle(scan)
    assert not instance.account()["positions"]
    store.control(pause=False)
    instance.cycle(scan)
    assert len(instance.account()["positions"]) == (5 if enabled else 0)
    if enabled:
        assert portfolio_feedback(store)["simulation_circuit_test_only"] is True
        assert all(e.simulation_policy.ignore_loss_limits for e in instance.engines.values())
    assert not client.creates


@pytest.mark.parametrize(
    "recorded,override,expected", [(True, None, True), (False, True, True), (True, False, False)]
)
def test_stopped_probe_uses_explicit_draft_only_on_disposable_copy(
    tmp_path, monkeypatch, recorded, override, expected
):
    from execution.live_engine import LiveDemoEngine
    from execution.resume_probe import probe_resume
    from execution.runtime_store import RuntimeStore

    source = tmp_path / "history.sqlite3"
    store = RuntimeStore(source)
    store.begin("test", {"investment": "100", "leverage": 3, "ignore_simulation_circuit": recorded})
    store.control(pause=True)
    before = source.read_bytes()
    seen = []

    def init(*args, **kwargs):
        seen.append(kwargs.get("ignore_simulation_circuit", False))

    monkeypatch.setattr(LiveDemoEngine, "__init__", init)
    monkeypatch.setattr(LiveDemoEngine, "manual_resume", lambda *args: "READY")
    report = probe_resume(object(), source, ignore_simulation_circuit=override)
    assert report["ok"] and report["ignore_simulation_circuit"] is expected
    assert seen == [expected]
    assert report["pause_changed"] is False and report["orders_submitted"] == 0
    assert source.read_bytes() == before and store.snapshot()["pause_requested"] is True


def test_test_evidence_cannot_be_used_as_normal_release_feedback(tmp_path, monkeypatch):
    from hashlib import sha256

    from execution import model_release
    from tests.test_model_release import candidate

    builtins, pointer, released, feedback, _ = candidate(tmp_path, monkeypatch)
    data = json.loads(feedback.read_bytes())
    data["simulation_circuit_test_only"] = True
    feedback.write_text(json.dumps(data), encoding="utf-8")
    release = json.loads(released.read_bytes())
    release["strategies"][0]["paper_feedback"]["sha256"] = sha256(feedback.read_bytes()).hexdigest()
    released.write_text(json.dumps(release), encoding="utf-8")
    config = json.loads(pointer.read_bytes())
    config["active_release"]["sha256"] = sha256(released.read_bytes()).hexdigest()
    pointer.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError, match="paper feedback"):
        model_release.released_plugins(builtins, pointer=pointer)
    assert model_release.native_demo_release_ready(pointer=pointer) is False


def test_test_mode_wording_still_reports_manual_pause():
    from app.entry_status import entry_permission_text

    snapshot = {
        "pause_requested": False,
        "stop_requested": False,
        "execution_enabled": True,
        "controller_state": "READY",
        "status": "RESEARCH_DEMO_RUNNING",
        "ignore_simulation_circuit": True,
        "circuit": {"latched": True},
        "blockers": ["CIRCUIT_BREAKER"],
    }
    assert "已允许新开仓" in entry_permission_text(snapshot, active=True, reasons={})
    snapshot["pause_requested"] = True
    assert "已暂停" in entry_permission_text(snapshot, active=True, reasons={})
    snapshot["pause_requested"] = False
    snapshot["ignore_simulation_circuit"] = False
    assert "触发熔断" in entry_permission_text(snapshot, active=True, reasons={})
