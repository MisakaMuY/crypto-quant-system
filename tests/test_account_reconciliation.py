from copy import deepcopy
from decimal import Decimal as D

import pytest

from execution.account_reconciliation import account_settlement, reconcile_flat_account
from execution.resume_diagnostics import DailyLossLimit, resume_failure, resume_message
from risk.circuit import DAY, CircuitLedger
from tests.test_live_risk_state import position_row

NOW = DAY + 1000


def inputs(*, liquidation=False):
    # Opening margin 100 and closing release 90 are not +90 trading profit.
    history = position_row()
    history.update(
        instType="SWAP",
        type="3" if liquidation else "2",
        mgnMode="cross",
        cTime=str(DAY + 100),
        uTime=str(DAY + 200),
        pnl="-8",
        fee="-1",
        fundingFee="0",
        liqPenalty="-1" if liquidation else "0",
        realizedPnl="-10" if liquidation else "-9",
        settledPnl="",
    )
    net = D(history["realizedPnl"])
    equity = D(1000) + net
    balance = [
        {"details": [{"ccy": "USDT", "eq": str(equity), "cashBal": str(equity), "upl": "0"}]}
    ]
    bills = [
        {
            "billId": "1",
            "ts": str(DAY + 100),
            "ccy": "USDT",
            "instType": "SWAP",
            "type": "2",
            "subType": "1",
            "balChg": "-100",
            "posBalChg": "100",
            "bal": "900",
        },
        {
            "billId": "2",
            "ts": str(DAY + 200),
            "ccy": "USDT",
            "instType": "SWAP",
            "type": "5" if liquidation else "2",
            "subType": "107" if liquidation else "2",
            "balChg": str(100 + net),
            "posBalChg": "-100",
            "bal": str(equity),
        },
    ]
    return balance, bills, [history], NOW


def test_cross_manual_history_is_account_risk_only_and_strategy_rules_stay_isolated():
    from execution.settlement import closed_position_settlement

    b, bills, h, now = inputs()
    audit = reconcile_flat_account(b, bills, h, now)
    assert audit.day_equity == 1000 and audit.day_net == -9 and audit.equity == 991
    assert account_settlement(h[0], now)[2] == -9
    assert not closed_position_settlement(
        h[0],
        instrument=h[0]["instId"],
        quantity=D(1),
        opened_after_ms=0,
        closed_before_ms=NOW,
    ).complete


def test_liquidation_penalty_and_overloss_recovery_are_not_dropped():
    b, bills, h, now = inputs(liquidation=True)
    # Explicit signed recovery is preserved and must match settled net.
    bills.append(
        {
            "billId": "3",
            "ts": str(DAY + 200),
            "ccy": "USDT",
            "instType": "SWAP",
            "type": "10",
            "subType": "108",
            "balChg": "0",
            "posBalChg": "0",
            "bal": "990",
        }
    )
    assert reconcile_flat_account(b, bills, h, now).day_net == -10
    bills[-1]["posBalChg"] = "5"
    with pytest.raises(ValueError, match="mismatch"):
        reconcile_flat_account(b, bills, h, now)


@pytest.mark.parametrize("change", ["fee", "fundingFee", "liqPenalty", "pnl"])
def test_missing_or_inconsistent_costs_cannot_be_zeroed(change):
    b, bills, h, now = inputs()
    h[0][change] = ""
    with pytest.raises(ValueError, match="settlement unknown"):
        reconcile_flat_account(b, bills, h, now)


@pytest.mark.parametrize("case", ["duplicate", "future", "spot", "external", "missing", "nan"])
def test_incomplete_or_unclassified_bills_block(case):
    b, bills, h, now = inputs()
    if case == "duplicate":
        bills.append(deepcopy(bills[0]))
    elif case == "future":
        bills[0]["ts"] = str(now + 1)
    elif case == "spot":
        bills[0]["instType"] = "SPOT"
    elif case == "external":
        bills[0]["type"] = "1"
    elif case == "missing":
        bills[0].pop("posBalChg")
    else:
        bills[0]["balChg"] = "NaN"
    with pytest.raises(ValueError):
        reconcile_flat_account(b, bills, h, now)


def test_overnight_position_requires_real_day_start_evidence():
    b, bills, h, now = inputs()
    h[0]["cTime"] = str(DAY - 100)
    with pytest.raises(ValueError, match="Overnight"):
        reconcile_flat_account(b, bills, h, now)


def test_account_changed_while_paging_cannot_produce_a_verified_baseline():
    b, bills, h, now = inputs()
    b[0]["details"][0].update(eq="990", cashBal="990")
    with pytest.raises(ValueError, match="mismatch"):
        reconcile_flat_account(b, bills, h, now)


def test_daily_loss_stays_latched_and_appears_in_chinese_diagnostics(tmp_path):
    b, bills, h, now = inputs()
    h[0].update(pnl="-50", fee="-1", realizedPnl="-51")
    b[0]["details"][0].update(eq="949", cashBal="949")
    bills[-1].update(bal="949", balChg="49")
    audit = reconcile_flat_account(b, bills, h, now)
    ledger = CircuitLedger(tmp_path / "risk.sqlite3")
    state = ledger.observe(
        now, audit.equity, verified_day_equity=audit.day_equity, completed_trades=audit.completed
    )
    assert state.latched and state.daily_loss_fraction == D(".051")
    with pytest.raises(ValueError, match="Daily loss"):
        ledger.manual_resume(now, confirmed_flat=True, data_complete=True, note="test")
    report = resume_failure(DailyLossLimit(state.daily_loss_fraction))
    assert "5.1000%" in resume_message(report)


def test_position_history_pagination_and_nonadvancing_cursor(tmp_path, monkeypatch):
    from tests.test_live_demo_engine import engine
    from tests.test_okx_demo_broker import response

    instance, client, _store, _now = engine(tmp_path, monkeypatch)
    pages = []

    def history(params):
        pages.append(params.copy())
        return response(*([{"uTime": "100"}] * 100 if "after" not in params else []))

    client.privateGetAccountPositionsHistory = history
    assert len(instance._account_history()) == 100
    assert pages[-1]["after"] == "100"
    client.privateGetAccountPositionsHistory = lambda _: response(*([{"uTime": "100"}] * 100))
    with pytest.raises(ValueError, match="history incomplete"):
        instance._account_history()
