import json

import pytest

from execution.resume_diagnostics import resume_failure, resume_message


@pytest.mark.parametrize(
    "reason,fragment",
    [
        ("Manual resume requires confirmed flat account", "无持仓"),
        ("Daily loss limit still exceeded", "3%"),
        ("Daily bills coverage incomplete", "账单覆盖"),
        ("Paper portfolio still has exposure", "未结束仓位"),
        ("Execution journal busy", "账本暂被占用"),
    ],
)
def test_known_resume_failure_has_actionable_reason(reason, fragment):
    report = resume_failure(ValueError(reason))
    assert report["ok"] is False
    assert fragment in resume_message(report) and "下一步" in resume_message(report)


def test_unknown_errors_and_untrusted_report_text_never_echo_secrets():
    report = resume_failure(ValueError("API_SECRET=DO_NOT_ECHO"))
    assert "DO_NOT_ECHO" not in json.dumps(report)
    assert "未分类异常" in resume_message(report)
    assert "SECRET" not in resume_message({"reason": "SECRET", "message": "SECRET"})


def test_cli_resume_failure_preserves_pause_and_reports_real_condition(
    tmp_path, monkeypatch, capsys
):
    from execution.__main__ import main
    from execution.runtime_store import RuntimeStore
    from tests.test_okx_demo_broker import Client

    path = tmp_path / "history.sqlite3"
    store = RuntimeStore(path)
    store.begin("test", {})
    store.control(pause=True)
    monkeypatch.setattr("execution.service.connect_store", lambda _: (Client(), store, {}))

    def blocked(*args):
        raise ValueError("Daily loss limit still exceeded")

    monkeypatch.setattr("execution.live_engine.LiveDemoEngine.manual_resume", blocked)
    monkeypatch.setattr("execution.live_engine.LiveDemoEngine.__init__", lambda *a, **k: None)
    assert main(["okx-resume", "--mode", "demo"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] == "DAILY_LOSS_LIMIT"
    assert store.snapshot()["pause_requested"] is True
