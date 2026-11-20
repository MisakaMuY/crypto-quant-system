import pytest

from execution.runtime_store import RuntimeStore
from execution.start_activation import checked_start_activation


def setup(tmp_path):
    store = RuntimeStore(tmp_path / "state.sqlite3")
    store.begin("new", {})
    store.control(pause=True)
    return store, store.cached("control-revision")


def test_start_captures_its_own_revision_atomically(tmp_path):
    store = RuntimeStore(tmp_path / "state.sqlite3")
    token = store.begin("new", {}, paused=True)
    store.control(pause=True)
    assert not store.activate_started_owner("new", token)
    assert store.snapshot()["pause_requested"]


def test_start_activates_only_after_checks_without_clearing_circuit(tmp_path):
    store, token = setup(tmp_path)

    class Engine:
        def manual_resume(self, note, *, clear_circuit):
            assert not clear_circuit and note == "USER_EXPLICIT_APPLICATION_START"
            assert store.snapshot()["pause_requested"]

    assert checked_start_activation(Engine(), store, "new", token)["ok"]
    assert not store.snapshot()["pause_requested"]
    assert not store.activate_started_owner("new", token)


@pytest.mark.parametrize("action", ["stop", "pause", "replace", "failed_check"])
def test_new_control_or_failed_checks_cannot_be_overridden(tmp_path, action):
    store, token = setup(tmp_path)

    class Engine:
        def manual_resume(self, *_args, **_kwargs):
            if action == "failed_check":
                raise ValueError("Unknown daily baseline")
            if action == "stop":
                store.control(stop=True)
            elif action == "pause":
                store.control(pause=True)
            else:
                store.begin("another", {})

    assert not checked_start_activation(Engine(), store, "new", token)["ok"]
    assert store.snapshot()["pause_requested"]


@pytest.mark.parametrize("loss,latched", [(None, False), (0, True)])
def test_actual_engine_start_checks_cannot_clear_unknown_or_latched_circuit(
    tmp_path, monkeypatch, loss, latched
):
    from types import SimpleNamespace

    from tests.test_live_demo_engine import engine

    instance, _client, _store, _now = engine(tmp_path, monkeypatch)
    monkeypatch.setattr(instance, "_bills", lambda *_: [])
    monkeypatch.setattr(
        instance,
        "_account_circuit",
        lambda *_: SimpleNamespace(daily_loss_fraction=loss, latched=latched),
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Explicit start cannot reset a circuit")

    monkeypatch.setattr(instance.circuit, "manual_resume", forbidden)
    with pytest.raises(ValueError, match="Circuit remains latched"):
        instance.manual_resume("start", clear_circuit=False)
