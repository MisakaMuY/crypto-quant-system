import ccxt
import pytest

from tests.test_demo_controller import intent
from tests.test_okx_demo_broker import engine, response


def fail_leverage(client):
    def write(*args):
        client.leverages.append(args)
        raise ccxt.RequestTimeout("SECRET MUST NEVER LEAK")

    client.set_leverage = write


def test_failed_leverage_without_order_send_reconciles_flat_and_never_retries(
    tmp_path, monkeypatch
):
    controller, broker, client = engine(tmp_path, monkeypatch)
    fail_leverage(client)
    assert controller.submit(intent(), 1000) == "RECONCILE"
    assert client.creates == []
    assert broker.reconcile_order("intent1").status == "NOT_SUBMITTED"
    assert controller.reconcile(1000) == "READY"
    assert controller.submit(intent(), 1000) == "ALREADY_RECORDED_NO_RESUBMIT"
    assert len(client.leverages) == 1
    client.positions = [{"pos": "-1"}]
    assert controller.reconcile(1000) == "HALTED_WITH_EXPOSURE"


def test_readback_recovers_lost_leverage_ack_without_repeating_write(tmp_path, monkeypatch):
    controller, broker, client = engine(tmp_path, monkeypatch)
    fail_leverage(client)
    client.privateGetAccountLeverageInfo = lambda params: response(
        {"instId": client.market["id"], "mgnMode": "isolated", "posSide": "net", "lever": "3"}
    )
    assert controller.submit(intent(), 1000) == "OPEN"
    assert len(client.leverages) == len(client.creates) == 1
    assert broker.reconcile_order("intent1").status == "FILLED"


@pytest.mark.parametrize(
    "change",
    [{"lever": "5"}, {"mgnMode": "cross"}, {"instId": "ETH-USDT-SWAP"}, {"posSide": "long"}],
)
def test_wrong_leverage_readback_cannot_allow_order(tmp_path, monkeypatch, change):
    controller, broker, client = engine(tmp_path, monkeypatch)
    fail_leverage(client)
    row = {"instId": client.market["id"], "mgnMode": "isolated", "posSide": "net", "lever": "3"}
    row.update(change)
    client.privateGetAccountLeverageInfo = lambda params: response(row)
    assert controller.submit(intent(), 1000) == "RECONCILE"
    assert client.creates == []
    assert controller.reconcile(1000) == "READY"
