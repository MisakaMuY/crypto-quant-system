from decimal import Decimal as D

import pytest

from execution.history import DemoHistory
from execution.settlement import closed_position_settlement
from risk.circuit import DAY, CircuitLedger
from risk.okx_snapshot import build_okx_risk
from risk.pretrade import assess_pretrade


def test_circuit_needs_baseline_and_latches_loss_across_restart_and_new_day(tmp_path):
    path = tmp_path / "account.sqlite"
    DemoHistory(path)
    ledger = CircuitLedger(path)
    assert ledger.observe(100, D(1000)).daily_loss_fraction is None
    state = ledger.observe(101, D(970), verified_day_equity=D(1000))
    assert state.latched and state.daily_loss_fraction == D(".03")
    assert CircuitLedger(path).observe(DAY + 100, D(1000), verified_day_equity=D(1000)).latched
    with pytest.raises(ValueError):
        ledger.manual_resume(DAY + 101, confirmed_flat=False, data_complete=True, note="test")
    ledger.manual_resume(
        DAY + 102, confirmed_flat=True, data_complete=True, note="synthetic manual reset"
    )
    assert not ledger.observe(DAY + 103, D(1000)).latched


def test_consecutive_losses_are_deduplicated_and_manual_resume_keeps_history(tmp_path):
    path = tmp_path / "account.sqlite"
    DemoHistory(path)
    ledger = CircuitLedger(path)
    losses = tuple((f"p{i}", i + 1, D(-1)) for i in range(5))
    state = ledger.observe(100, D(995), verified_day_equity=D(1000), completed_trades=losses)
    assert state.latched and state.consecutive_losses == 5
    assert ledger.observe(101, D(995), completed_trades=losses).consecutive_losses == 5
    ledger.manual_resume(
        102, confirmed_flat=True, data_complete=True, note="reviewed synthetic cases"
    )
    assert ledger.observe(103, D(995)).consecutive_losses == 0


def position_row():
    return {
        "ccy": "USDT",
        "openAvgPx": "100",
        "closeAvgPx": "110",
        "posId": "1",
        "instId": "BTC-USDT-SWAP",
        "mgnMode": "isolated",
        "posSide": "net",
        "closeTotalPos": "1",
        "cTime": "100",
        "uTime": "200",
        "pnl": "10",
        "fee": "-1",
        "fundingFee": "-.5",
        "liqPenalty": "0",
        "settledPnl": "0",
        "realizedPnl": "8.5",
    }


def test_closed_position_cost_components_must_match_and_missing_funding_stays_unknown():
    args = dict(
        instrument="BTC-USDT-SWAP", quantity=D(1), opened_after_ms=100, closed_before_ms=300
    )
    row = position_row()
    result = closed_position_settlement(row, **args)
    assert result.complete and result.net_pnl == D("8.5")
    row["fundingFee"] = ""
    assert closed_position_settlement(row, **args).net_pnl is None
    row = position_row()
    row["realizedPnl"] = "10"
    assert closed_position_settlement(row, **args).complete is False
    row = position_row()
    row.update(instType="SWAP", settledPnl="")
    assert closed_position_settlement(row, **args).net_pnl == D("8.5")


def risk_inputs(tmp_path):
    path = tmp_path / "risk.sqlite"
    DemoHistory(path)
    state = CircuitLedger(path).observe(1000, D(1000), verified_day_equity=D(1000))
    return dict(
        now_ms=1000,
        observed_ms=1000,
        side="LONG",
        entry=D(100),
        stop=D(95),
        investment=D(100),
        leverage=3,
        holding_ms=3600000,
        instrument={
            "instId": "BTC-USDT-SWAP",
            "instType": "SWAP",
            "state": "live",
            "ctType": "linear",
            "settleCcy": "USDT",
            "ctValCcy": "BTC",
            "ctVal": "1",
            "ctMult": "1",
            "lotSz": ".001",
            "minSz": ".001",
            "tickSz": ".01",
        },
        balance={"details": [{"ccy": "USDT", "eq": "1000", "availEq": "1000", "availBal": "1000"}]},
        fee={"takerU": "-.0005"},
        funding={
            "instId": "BTC-USDT-SWAP",
            "ts": "1000",
            "maxFundingRate": ".001",
            "minFundingRate": "-.001",
        },
        tiers=[{"minSz": "0", "maxSz": "100", "maxLever": "100", "mmr": ".005"}],
        circuit=state,
        admitted=True,
        flat_confirmed=True,
    )


def test_verified_snapshot_uses_contract_units_cost_reserve_and_liquidation_before_sizing(tmp_path):
    inputs = risk_inputs(tmp_path)
    request = build_okx_risk(**inputs)
    result = assess_pretrade(request)
    assert result.allowed and result.estimated_loss <= 10 and result.notional <= 300
    assert request.liquidation_bound < request.stop_price
    assert (
        result.margin
        + result.notional * request.taker_fee
        + result.quantity * request.estimated_funding_loss_per_contract
        <= 100
    )
    inputs["side"], inputs["stop"] = "SHORT", D(105)
    request = build_okx_risk(**inputs)
    assert assess_pretrade(request).allowed and request.liquidation_bound > request.stop_price


def test_unknown_tiers_equity_funding_or_nonflat_account_cannot_build_risk(tmp_path):
    for change in [
        dict(tiers=[]),
        dict(flat_confirmed=False),
        dict(balance={}),
        dict(funding={}),
        dict(leverage=101),
    ]:
        inputs = risk_inputs(tmp_path)
        inputs.update(change)
        with pytest.raises((ValueError, KeyError)):
            build_okx_risk(**inputs)
