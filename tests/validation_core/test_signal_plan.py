from dataclasses import asdict, replace

import pytest

from tests.validation_core.test_research_core import setup_case
from validation_core.contracts import Bar, digest, freeze_plan, load_frozen
from validation_core.replay import replay
from validation_core.signal_plan import SignalPlan

STEP = 300_000


def test_signal_plan_roundtrip_preserves_frozen_absolute_target_and_legacy_hash(tmp_path):
    m, legacy, c, bars = setup_case()
    legacy_hash = digest(legacy)
    p = SignalPlan(**asdict(legacy), absolute_target_price="101.5")
    path = tmp_path / "plan.json"
    freeze_plan(path, m, p)
    assert load_frozen(path) == (m, p)
    result = replay(m, p, c, bars)
    assert result.status == "CLOSED" and result.ledger[-2].price == p.absolute_target_price
    old_path = tmp_path / "old.json"
    freeze_plan(old_path, m, legacy)
    assert digest(load_frozen(old_path)[1]) == legacy_hash


def test_actual_fill_reward_gate_rejects_before_entry_fee_or_position():
    m, p, c, bars = setup_case()
    extended = SignalPlan(**asdict(p), absolute_target_price="100.8")
    result = replay(m, extended, c, bars)
    assert result.status == "REJECTED" and result.quantity == 0 and result.ledger == ()
    assert "TARGET_REWARD_OR_COST_GATE" in result.reason_codes


def test_setup_invalidation_does_not_use_future_low_to_cancel_an_already_triggered_entry():
    m, p, c, _ = setup_case()
    p = replace(p, mode="CONDITIONAL", trigger="CLOSE_ABOVE", trigger_price="100")
    extended = SignalPlan(**asdict(p), entry_cancel_price="99.5")
    bars = (
        Bar(STEP, 2 * STEP, "99.9", "100.2", "99.6", "100.1"),
        Bar(2 * STEP, 3 * STEP, "100", "100.1", "98.5", "99.6"),
    )
    result = replay(m, extended, c, bars)
    assert result.status == "CLOSED" and "STOP" in result.reason_codes
    assert result.ledger[0].known_at_ms == 2 * STEP


def test_indicator_exit_uses_close_then_next_open_and_requires_prior_history():
    m, p, c, _ = setup_case()
    m = replace(m, decision_at_ms=70 * STEP, evaluation_end_ms=74 * STEP)
    p = replace(
        p,
        manifest_hash=digest(m),
        known_at_ms=70 * STEP,
        valid_until_ms=71 * STEP,
        hold_ms=3 * STEP,
        entry_limit="101",
        stop_price="90",
    )
    p = SignalPlan(
        **asdict(p),
        absolute_target_price="110",
        minimum_target_r="0.5",
        signal_exit="ADX30_BB20_OUTSIDE",
    )
    history = tuple(
        Bar(
            i * STEP,
            (i + 1) * STEP,
            str(90 + i / 10),
            str(90.2 + i / 10),
            str(89.8 + i / 10),
            str(90 + i / 10),
            available_at_ms=(i + 1) * STEP,
        )
        for i in range(70)
    )
    bars = (
        Bar(70 * STEP, 71 * STEP, "100", "100.1", "94", "94", available_at_ms=71 * STEP),
        Bar(71 * STEP, 72 * STEP, "94", "95", "93", "94", available_at_ms=72 * STEP),
    )
    with pytest.raises(ValueError, match="frozen history"):
        replay(m, p, c, bars)
    result = replay(m, p, c, bars, history=history)
    assert result.status == "CLOSED"
    assert "EXIT_RULE_MET:ADX30_BB20_OUTSIDE" in result.reason_codes
    assert result.ledger[-2].known_at_ms == 71 * STEP and result.ledger[-2].price == 94
    future = replace(history[-1], available_at_ms=71 * STEP)
    with pytest.raises(ValueError, match="future data"):
        replay(m, p, c, bars, history=history[:-1] + (future,))
