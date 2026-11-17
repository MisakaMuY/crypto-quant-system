from decimal import Decimal
from pathlib import Path

import pytest

from app import toolkit_service as service
from app.pages.okx_toolkit import ToolkitPage
from risk.toolkit_draft import preview


def parameters(**updates):
    return (
        dict(
            equity="1000",
            risk="1",
            entry="100",
            stop="98",
            take_profit="104",
            leverage="3",
            cost_bps="20",
            side="long",
        )
        | updates
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"risk": "1.01"},
        {"risk": "0"},
        {"leverage": "101"},
        {"leverage": "0.5"},
        {"equity": "NaN"},
        {"equity": "Infinity"},
        {"entry": "oops"},
        {"stop": "102"},
        {"take_profit": "97"},
        {"side": "buy; execute"},
        {"cost_bps": "0"},
        {"stop": "100"},
        {"equity": "-1"},
    ],
)
def test_draft_rejects_unsafe_and_invalid_input(changes):
    with pytest.raises(ValueError):
        preview(parameters(**changes))


@pytest.mark.parametrize("side,stop,tp", [("long", "98", "104"), ("short", "102", "96")])
def test_draft_includes_costs_and_never_approves_execution(side, stop, tp):
    result = preview(parameters(side=side, stop=stop, take_profit=tp))
    assert Decimal(result["estimated_loss"]) <= 10
    assert Decimal(result["cost_reserve"]) > 0
    assert Decimal(result["notional_cap"]) < 500
    assert result["execution"] == "BLOCKED_PREVIEW_ONLY"


def test_form_draft_cleared_by_input_and_environment(qapp, tmp_path):
    page = ToolkitPage(env_path=tmp_path / ".env")
    for key, value in parameters().items():
        if key in page.inputs:
            page.inputs[key].setText(value)
    page._preview()
    assert page._draft["mode"] == "demo"
    assert not page.submit.isEnabled()
    page.inputs["entry"].setText("101")
    assert page._draft is None
    page._preview()
    page.mode.setCurrentIndex(1)
    assert page._draft is None
    assert not page.submit.isEnabled()
    assert "真实资金" in page.badge.text()


def test_no_network_or_process_on_construction(qapp, monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("construction must not run tools or query accounts")

    monkeypatch.setattr(service.subprocess, "run", denied)
    monkeypatch.setattr(service, "account_report", denied)
    page = ToolkitPage()
    assert page.mode.currentData() == "demo"
    assert page.stack.count() == 6
    assert "尚未查询" in page.account_summary.text()


def test_old_environment_response_dropped(qapp):
    page = ToolkitPage()
    seen = []
    page._pending = (0, seen.append)
    page._busy = True
    page.mode.setCurrentIndex(1)
    page._received(0, {"mode": "demo", "equity_usdt": "999"})
    assert not seen
    assert page.account_table.rowCount() == 0


def test_credentials_failure_never_dispatches_order_read(monkeypatch):
    monkeypatch.setattr(service, "account_report", lambda *a, **kw: {"connected": False})
    monkeypatch.setattr(service, "account_client", lambda *a: pytest.fail("credential gate bypass"))
    assert service.query_account("orders", "live")["connected"] is False


@pytest.mark.parametrize("operation", ["place", "cancel", "amend", "transfer", "close", "create"])
def test_no_write_operation_dispatch(operation):
    with pytest.raises(ValueError):
        service.query_account(operation, "demo", Path("never-read.env"))


def test_local_status_checks_only_version_and_deduplicates(monkeypatch, tmp_path):
    for folder in (".agents", ".codex"):
        dest = tmp_path / folder / "skills/okx-cex-market"
        dest.mkdir(parents=True)
        (dest / "SKILL.md").write_text("test")
    monkeypatch.setattr(service, "cli_version_command", lambda _: ["node", "cli.js", "--version"])
    commands = []

    def run(command, **kwargs):
        commands.append((command, kwargs))
        return type("Result", (), {"returncode": 0, "stdout": "1.5.1\n"})()

    monkeypatch.setattr(service.subprocess, "run", run)
    report = service.local_status(tmp_path)
    assert len(report["skills"]) == 1
    assert commands[0][0] == ["node", "cli.js", "--version"]
    assert not commands[0][1].get("shell", False)
    assert commands[0][1]["timeout"] == 8


def test_query_failure_redacts_private_exception(monkeypatch):
    monkeypatch.setattr(service, "account_report", lambda *a, **kw: {"connected": True})

    def fail(*a):
        raise RuntimeError("sensitive-content-must-not-be-displayed")

    monkeypatch.setattr(service, "account_client", fail)
    result = service.query_account("orders", "live")
    assert result == {"connected": False, "mode": "live", "reason": "ORDER_READ_FAILED"}


def test_orders_only_dispatches_allowlisted_read_and_projects_fields(monkeypatch):
    calls = []

    class Client:
        def privateGetTradeOrdersPending(self, params):
            calls.append(params)
            return {
                "code": "0",
                "data": [{"instId": "BTC-USDT-SWAP", "ordId": "1", "secret": "do-not-forward"}],
            }

    monkeypatch.setattr(service, "account_report", lambda *a, **kw: {"connected": True})
    monkeypatch.setattr(service, "account_client", lambda *a: Client())
    report = service.query_account("orders", "demo")
    assert calls == [{"instType": "SWAP", "limit": "100"}]
    assert "secret" not in report["rows"][0]


def test_draft_clipboard_contains_no_executable_order(qapp):
    page = ToolkitPage()
    for key, value in parameters().items():
        if key in page.inputs:
            page.inputs[key].setText(value)
    page._preview()
    page._copy_draft()
    text = qapp.clipboard().text()
    assert '"trade_authorization": false' in text
    assert "不执行交易" in text
    assert "swap place" not in text
