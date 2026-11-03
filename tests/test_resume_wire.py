import json
import os
import subprocess
import sys

import pytest

from execution.resume_probe import ReadOnlyClient, probe_resume


def test_unclassified_types_are_explained_without_ignoring_ledger_or_echoing_fields():
    from execution.resume_diagnostics import UnclassifiedCashflow, resume_failure, resume_message

    report = resume_failure(
        UnclassifiedCashflow(
            [
                {"type": "5", "secret": "DO_NOT_ECHO"},
                {"type": "10"},
            ]
        )
    )
    assert report["ok"] is False
    assert "强平" in resume_message(report) and "透支追偿" in resume_message(report)
    assert "DO_NOT_ECHO" not in json.dumps(report)


def test_resume_json_crosses_windows_local_encoding_pipe():
    code = (
        "import json;from execution.resume_diagnostics import resume_failure;"
        "print(json.dumps(resume_failure(ValueError('Daily bills coverage incomplete'))))"
    )
    env = {**os.environ, "PYTHONIOENCODING": "gbk"}
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env, check=True)
    report = json.loads(result.stdout.decode("utf-8"))
    assert report["reason"] == "DAILY_BILLS_INCOMPLETE"
    assert "账单" in report["message"]


def test_probe_guards_all_non_get_calls():
    class Client:
        def privateGetAccountBalance(self):
            return []

    c = ReadOnlyClient(Client())
    assert c.privateGetAccountBalance() == []
    with pytest.raises(RuntimeError, match="FORBIDS_WRITE"):
        c.privatePostTradeOrder()


def test_probe_failure_does_not_change_original_ledger(tmp_path, monkeypatch):
    from execution.live_engine import LiveDemoEngine
    from execution.runtime_store import RuntimeStore

    source = tmp_path / "history.sqlite3"
    store = RuntimeStore(source)
    store.begin("test", {"investment": "100", "leverage": 3})
    store.control(pause=True)
    before = source.read_bytes()
    monkeypatch.setattr(LiveDemoEngine, "__init__", lambda *a, **k: None)

    def blocked(*a):
        raise ValueError("Daily bills coverage incomplete")

    monkeypatch.setattr(LiveDemoEngine, "manual_resume", blocked)
    report = probe_resume(object(), source)
    assert report["reason"] == "DAILY_BILLS_INCOMPLETE"
    assert report["preflight_only"] is True and report["pause_changed"] is False
    assert source.read_bytes() == before
