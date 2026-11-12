from decimal import Decimal as D

from execution.paper_metrics import paper_metrics
from tests.test_paper_portfolio import portfolio


def test_display_equity_reconciles_five_positions_without_extra_public_calls(tmp_path):
    p, client, store, now, scan = portfolio(tmp_path)
    p.cycle(scan)
    p.account(marked=True)
    brokers = [e.broker for e in p.all_engines()]
    values = paper_metrics(brokers, now[0])
    assert values["fresh"] and values["actual_exchange_pnl"] is None
    assert D(values["realized_net_pnl"]) == 0
    assert D(values["equity"]) < 1000 and D(values["total_net_pnl"]) < 0
    assert D(values["available_capital"]) < D(values["cash"])
    expired = paper_metrics(brokers, now[0] + 10_001)
    assert expired["equity"] is None and expired["total_net_pnl"] is None
    assert expired["realized_net_pnl"] == "0"


def test_ui_cross_option_never_launches_an_isolated_worker_disguised_as_cross(
    qapp, tmp_path, monkeypatch
):
    from app.pages.auto_trading import AutoTradingPage
    from app.pages.okx_trading import OkxTradingPage

    def forbidden(*args, **kwargs):
        raise AssertionError("Unvalidated cross margin cannot start a service")

    monkeypatch.setattr("app.pages.auto_trading.spawn_service", forbidden)
    monkeypatch.setattr("app.pages.okx_trading.spawn_okx_service", forbidden)
    pages = [
        AutoTradingPage(tmp_path / "history.sqlite3"),
        OkxTradingPage(env_path=tmp_path / "missing.env"),
    ]
    for page in pages:
        assert page.margin_mode.currentData() == "isolated"
        page.margin_mode.setCurrentIndex(1)
        assert page.margin_mode.currentData() == "cross" and not page.start_button.isEnabled()
        page.start_service()
        assert "尚未验收" in page.status.text()
