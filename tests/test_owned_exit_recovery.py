import json
from dataclasses import asdict
from decimal import Decimal as D

import pytest

from execution.controller import AccountObservation, OrderObservation, PositionObservation
from execution.history import AuditEvent, DemoHistory
from execution.owned_exit_recovery import recover_owned_exit
from tests.test_demo_controller import intent
from tests.test_okx_demo_broker import response
from validation_core.contracts import canonical


class RecoveryBroker:
    demo_verified = True
    execution_venue = "OKX_DEMO"

    def __init__(self, path):
        self.history = DemoHistory(path)
        self.now = 4_000_000
        self.client = self
        self.quantity = D(5)
        self.attempts = self.cancels = 0
        self.timeout = False
        self.cost_complete = True
        self.order = None
        self.fills = [
            {
                "instId": "BTC-USDT-SWAP",
                "clOrdId": "intent1",
                "tradeId": "fill1",
                "fillSz": "5",
                "side": "buy",
                "posSide": "net",
                "ts": "1100",
            }
        ]
        self.algos = [{"algoId": "stop1"}]
        data = asdict(intent())
        for key, origin, target, ids, evidence in [
            ("ready", "DISABLED", "READY", [], None),
            ("intent:intent1", "READY", "ENTRY_PENDING", ["intent1"], {"intent": data}),
            ("stop", "ENTRY_PENDING", "OPEN", ["intent1", "stop1"], None),
            ("old-close", "OPEN", "HALTED_WITH_EXPOSURE", ["intent1", "old-exit"], None),
        ]:
            event = {
                "ready": "RECONCILE_RESULT",
                "intent:intent1": "ENTRY_INTENT_RESERVED",
                "stop": "EXCHANGE_STOP_CONFIRMED",
                "old-close": "EMERGENCY_CLOSE_RESERVED",
            }[key]
            self.history.append(
                AuditEvent(
                    key,
                    origin,
                    event,
                    1000,
                    target,
                    "SYNTHETIC",
                    "UNKNOWN",
                    tuple(ids),
                    data["symbol"],
                    data["strategy_version"],
                    canonical(evidence) if evidence else None,
                )
            )

    def clock(self):
        return self.now

    def _market(self, _):
        return {"id": "BTC-USDT-SWAP"}

    def _read(self, method, params):
        return method(params)

    def _rows(self, result):
        return result["data"]

    def reconcile_order(self, client_id):
        if client_id == "intent1":
            return OrderObservation(
                True, "FILLED", D(5), D(0), D(5), "stop1", D(99), True, "MARK", D(100)
            )
        if self.order and client_id == self.order:
            return OrderObservation(True, "FILLED", D(5), D(0), average_price=D(101))
        return OrderObservation(False, "UNKNOWN", D(0), D(0))

    def observe_position(self, _):
        return PositionObservation(self.now, True, self.quantity, "LONG" if self.quantity else None)

    def privateGetTradeFillsHistory(self, _):  # noqa: N802
        return response(*self.fills)

    def privateGetTradeOrdersPending(self, _):  # noqa: N802
        return response()

    def privateGetTradeOrdersAlgoPending(self, params):  # noqa: N802
        return response(*(self.algos if params["ordType"] == "conditional" else []))

    def emergency_close(self, client_id, symbol, side, quantity, *, reduce_only):
        assert reduce_only and symbol == "BTC/USDT:USDT" and side == "LONG" and quantity == D(5)
        self.attempts += 1
        self.history.append(
            AuditEvent(
                "transport:CREATE_EMERGENCY_EXIT:" + client_id,
                "EXIT_PENDING",
                "TRANSPORT_WRITE_RESERVED",
                self.now,
                "EXIT_PENDING",
                "SYNTHETIC",
                "UNKNOWN",
                (client_id,),
                symbol,
            )
        )
        if self.timeout:
            return False
        self.quantity = D(0)
        self.order = client_id
        return False  # A leftover stop still needs its own confirmed cleanup.

    def cleanup_flat_stop(self, _):
        assert not self.quantity
        self.cancels += 1
        self.algos = []
        return True

    def reconcile_account(self):
        return AccountObservation(self.now, True, bool(self.quantity), bool(self.algos))

    def privateGetTradeOrder(self, params):  # noqa: N802
        entry = params["clOrdId"] == "intent1"
        return response(
            {
                "instId": "BTC-USDT-SWAP",
                "clOrdId": params["clOrdId"],
                "ordId": "entry-order" if entry else "recovery-order",
                "tdMode": "isolated",
                "posSide": "net",
                "state": "filled",
                "sz": "5",
                "accFillSz": "5",
                "side": "buy" if entry else "sell",
                "avgPx": "100" if entry else "101",
                "reduceOnly": "false" if entry else "true",
                "feeCcy": "USDT",
                "fee": "-.25" if entry else "-.255",
                "cTime": "1100",
                "uTime": str(self.now),
            }
        )

    def privateGetAccountPositionsHistory(self, _):  # noqa: N802
        return response(
            {
                "posId": "owned-position",
                "instId": "BTC-USDT-SWAP",
                "ccy": "USDT",
                "instType": "SWAP",
                "mgnMode": "isolated",
                "posSide": "net",
                "cTime": "1100",
                "uTime": str(self.now),
                "closeTotalPos": "5",
                "openAvgPx": "100",
                "closeAvgPx": "101",
                "pnl": "5",
                "fee": "-.505",
                "liqPenalty": "0",
                "fundingFee": "0" if self.cost_complete else "",
                "settledPnl": "",
                "realizedPnl": "4.495",
            }
        )


def test_owned_deadline_recovery_has_one_reduce_only_attempt_and_complete_costs(tmp_path):
    broker = RecoveryBroker(tmp_path / "history.sqlite3")
    check = recover_owned_exit(broker, "intent1")
    assert check["state"] == "READY_FOR_BOUNDED_REDUCTION"
    assert broker.attempts == broker.cancels == 0
    result = recover_owned_exit(broker, "intent1", apply=True)
    assert result["state"] == "SETTLED_REMAIN_HALTED"
    assert result["settlement"]["net_pnl"] == D("4.495")
    assert broker.attempts == broker.cancels == 1
    assert broker.history.snapshot()[0] == "HALTED"
    events = broker.history.events()
    quarantine = next(e for e in events if e["event"] == "UNRESOLVED_REDUCE_ONLY_EXIT_QUARANTINED")
    assert quarantine["order_ids"] == ["old-exit"]
    assert json.loads(quarantine["evidence_json"])["future_entry_for_symbol_prohibited"]
    assert recover_owned_exit(broker, "intent1", apply=True)["state"] == "ALREADY_SETTLED"
    assert broker.attempts == 1


def test_recovery_timeout_never_generates_a_third_exit_or_removes_stop(tmp_path):
    broker = RecoveryBroker(tmp_path / "history.sqlite3")
    broker.timeout = True
    assert (
        recover_owned_exit(broker, "intent1", apply=True)["state"] == "RECOVERY_PENDING_OR_UNKNOWN"
    )
    assert (
        recover_owned_exit(broker, "intent1", apply=True)["state"] == "RECOVERY_PENDING_OR_UNKNOWN"
    )
    assert broker.attempts == 1 and broker.cancels == 0 and broker.algos


@pytest.mark.parametrize(
    "fault", ["manual_fill", "changed_position", "deadline", "live", "wrong_entry"]
)
def test_recovery_refuses_external_activity_or_ineligible_context_before_any_order(tmp_path, fault):
    broker = RecoveryBroker(tmp_path / "history.sqlite3")
    entry_id = "intent1"
    if fault == "manual_fill":
        broker.fills.append({**broker.fills[0], "clOrdId": "manual", "tradeId": "fill2"})
    elif fault == "changed_position":
        broker.quantity = D(6)
    elif fault == "deadline":
        broker.now = 2000
    elif fault == "live":
        broker.execution_venue = "OKX_LIVE"
    else:
        entry_id = "manual-btc"
    with pytest.raises(ValueError):
        recover_owned_exit(broker, entry_id, apply=True)
    assert broker.attempts == broker.cancels == 0


def test_missing_cost_does_not_become_settled_or_clear_quarantine_pending_work(tmp_path):
    broker = RecoveryBroker(tmp_path / "history.sqlite3")
    broker.cost_complete = False
    result = recover_owned_exit(broker, "intent1", apply=True)
    assert result["state"] == "COMPLETE_COST_PROOF_PENDING"
    assert not any(e["event"] == "LIVE_POSITION_SETTLED" for e in broker.history.events())
    assert broker.attempts == 1
