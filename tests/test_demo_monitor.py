import pytest

from execution.controller import DemoController
from execution.history import DemoHistory
from tests.test_demo_controller import intent
from tests.test_okx_demo_broker import broker, engine


def test_controller_cannot_use_a_different_store_for_the_same_broker(tmp_path, monkeypatch):
    instance, _ = broker(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="account-bound history"):
        DemoController(DemoHistory(tmp_path / "unbound.sqlite"), instance)


@pytest.mark.parametrize("exit_reason", ["TIME", "SIGNAL", "STOP"])
def test_managed_position_exits_on_holding_cap_signal_or_lost_stop(
    tmp_path, monkeypatch, exit_reason
):
    controller, instance, client = engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    timestamp = [1000]
    instance.clock = controller.clock = lambda: timestamp[0]
    assert controller.monitor(1000) == "OPEN"
    assert len(client.creates) == 1
    if exit_reason == "TIME":
        timestamp[0] = 1000 + intent().risk.maximum_holding_ms
    elif exit_reason == "STOP":
        client.algos[0]["reduceOnly"] = "false"
    assert controller.monitor(timestamp[0], exit_signal=exit_reason == "SIGNAL") == "HALTED"
    assert len(client.creates) == 2 and client.creates[-1][5]["reduceOnly"] is True
    assert controller.monitor(timestamp[0], exit_signal=True) == "HALTED"
    assert len(client.creates) == 2
    event = next(
        e for e in reversed(controller.history.events()) if e["event"] == "EMERGENCY_CLOSE_RESERVED"
    )
    assert (
        event["reason"]
        == {
            "TIME": "MAXIMUM_HOLDING_TIME",
            "SIGNAL": "STRATEGY_EXIT_SIGNAL",
            "STOP": "STOP_NOT_VERIFIED",
        }[exit_reason]
    )
    assert event["symbol"] == intent().symbol


def test_unknown_monitor_observation_keeps_rechecking_without_new_entries(tmp_path, monkeypatch):
    from dataclasses import replace

    controller, _, client = engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    saved = client.positions[0]["pos"]
    client.positions[0]["pos"] = ""
    assert controller.monitor(1000) == "HALTED_WITH_EXPOSURE"
    assert len(client.creates) == 1
    assert controller.submit(replace(intent(), client_id="another"), 1000) == "NOT_READY"
    client.positions[0]["pos"] = saved
    assert controller.monitor(1000) == "OPEN"
    assert len(client.creates) == 1


def test_managed_exit_timeout_is_never_repeated_by_monitor(tmp_path, monkeypatch):
    controller, _, client = engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    client.fail_create = True
    assert controller.monitor(1000, exit_signal=True) == "HALTED_WITH_EXPOSURE"
    for _ in range(2):
        assert controller.monitor(1000, exit_signal=True) == "HALTED_WITH_EXPOSURE"
    assert len(client.creates) == 2


def test_position_gone_requires_account_reconciliation_and_settlement(tmp_path, monkeypatch):
    controller, _, client = engine(tmp_path, monkeypatch)
    assert controller.submit(intent(), 1000) == "OPEN"
    client.positions = []
    assert controller.monitor(1000) == "HALTED_WITH_EXPOSURE"
    client.algos = []
    assert controller.monitor(1000) == "HALTED"
    assert controller.history.events()[-1]["reason"] == "SETTLEMENT_REQUIRED"
    assert len(client.creates) == 1
