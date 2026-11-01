import json

from execution import __main__ as cli
from execution.okx_demo import DemoTransportError


def test_readonly_check_sanitizes_unexpected_errors(tmp_path, monkeypatch, capsys):
    def fail(_):
        raise RuntimeError("SECRET MUST NEVER LEAK")

    monkeypatch.setattr(cli, "client_from_local_env", fail)
    assert cli.main(["check", "--env-file", str(tmp_path / ".env")]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["execution_enabled"] is False and result["reason"] == "DEMO_CHECK_FAILED"
    assert "SECRET" not in str(result)


def test_readonly_check_reports_configuration_blocker_without_creating_orders(
    tmp_path, monkeypatch
):
    def fail(_):
        raise DemoTransportError("ACCOUNT_MODE_NOT_SUPPORTED")

    monkeypatch.setattr(cli, "client_from_local_env", fail)
    result = cli.check_demo(tmp_path / ".env")
    assert result["connected"] is False
    assert result["reason"] == "ACCOUNT_MODE_NOT_SUPPORTED"


def test_readonly_check_uses_real_adapter_with_synthetic_account(tmp_path, monkeypatch):
    from tests.test_okx_demo_broker import Client

    client = Client()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(cli, "client_from_local_env", lambda _: client)
    result = cli.check_demo(tmp_path / ".env")
    assert result["connected"] is True and result["execution_state"] == "DISABLED"
    assert result["positions_open"] is False and result["orders_open"] is False
    assert result["admitted_strategies"] == 0 and result["execution_enabled"] is False
    assert client.creates == client.leverages == client.cancels == []
