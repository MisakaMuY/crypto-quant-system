
import pytest

from execution.account_reconciliation import reconcile_flat_account
from tests.test_account_reconciliation import DAY, NOW, inputs


def transfer(amount="5000", subtype="11"):
    return {
        "billId": "9",
        "type": "1",
        "subType": subtype,
        "ts": str(DAY + 900),
        "instType": "",
        "ccy": "USDT",
        "balChg": amount,
        "bal": amount,
        "posBalChg": "",
        "pnl": "",
        "fee": "",
    }


def test_initial_deposit_is_not_trading_profit_or_a_new_epoch():
    bill = transfer()
    balance = [{"details": [{"ccy": "USDT", "eq": "5000", "cashBal": "5000", "upl": "0"}]}]
    audit = reconcile_flat_account(balance, [bill], [], NOW)
    assert audit.day_net == 0 and audit.day_equity == 5000 and audit.completed == ()


def test_deposit_preserves_closed_losses():
    balance, bills, history, now = inputs()
    balance[0]["details"][0].update(eq="5991", cashBal="5991")
    bill = transfer()
    bill["bal"] = "5991"
    audit = reconcile_flat_account(balance, [*bills, bill], history, now)
    assert audit.day_net == -9 and audit.day_equity == 6000


@pytest.mark.parametrize(
    "changes",
    [
        {"subType": "12"},
        {"fee": "-1"},
        {"posBalChg": "10"},
        {"pnl": "1"},
        {"instType": "SWAP"},
        {"bal": "4999"},
        {"ccy": "BTC"},
    ],
)
def test_unverified_or_inconsistent_transfers_fail(changes):
    bill = transfer()
    bill.update(changes)
    balance = [{"details": [{"ccy": "USDT", "eq": "5000", "cashBal": "5000", "upl": "0"}]}]
    with pytest.raises(ValueError):
        reconcile_flat_account(balance, [bill], [], NOW)
