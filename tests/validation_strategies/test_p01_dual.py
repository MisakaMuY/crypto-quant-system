from dataclasses import replace
from decimal import Decimal

import pytest

from tests.validation_strategies.test_p01 import case
from validation_core.contracts import Bar
from validation_core.plugins import generate_frozen_plan
from validation_core.replay import replay
from validation_strategies.p01_dual import DUAL_PARAMETERS, P01DualPlugin

STEP = 300_000


def setup(side, mode):
    m, history, config = case()
    m = replace(m, evaluation_end_ms=m.decision_at_ms + 6 * 3_600_000)
    if mode == "CONDITIONAL":
        last, previous = history[-1], history[-2]
        history = history[:-1] + (
            replace(
                last,
                open=previous.close,
                close=previous.close,
                high=previous.close + Decimal("0.1"),
            ),
        )
    if side == "SHORT":
        history = tuple(
            replace(b, open=500 - b.open, high=500 - b.low, low=500 - b.high, close=500 - b.close)
            for b in history
        )
    return m, history, config


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("mode", ["IMMEDIATE", "CONDITIONAL"])
def test_both_sides_modes_freeze_then_enter_on_next_executable_open(tmp_path, side, mode):
    m, history, config = setup(side, mode)
    p = generate_frozen_plan(
        P01DualPlugin(), m, dict(DUAL_PARAMETERS, mode=mode), history, tmp_path / "plugin"
    )
    assert p.decision == side and p.mode == mode
    assert p.failure_close_price is not None and p.stagnation_ms is not None
    assert p.expected_return is None and p.expected_loss is None
    t = m.decision_at_ms
    d = Decimal(1) if side == "LONG" else Decimal(-1)
    future = []
    if mode == "CONDITIONAL":
        assert p.trigger == ("CLOSE_ABOVE" if side == "LONG" else "CLOSE_BELOW")
        opening, closing = history[-1].close, p.trigger_price + d * Decimal("0.01")
        future.append(
            Bar(
                t,
                t + STEP,
                opening,
                max(opening, closing) + Decimal("0.01"),
                min(opening, closing) - Decimal("0.01"),
                closing,
                "2",
            )
        )
        t += STEP
    opening = p.entry_limit - d * Decimal("0.1")
    closing = opening + d * 2
    future.append(
        Bar(
            t,
            t + STEP,
            opening,
            max(opening, closing) + Decimal("0.01"),
            min(opening, closing) - Decimal("0.01"),
            closing,
            "2",
        )
    )
    result = replay(m, p, config, tuple(future), tuple(future))
    assert result.status == "CLOSED" and "TARGET" in result.reason_codes
    assert result.ledger[0].known_at_ms == t
    assert result.modeled_return > 0 and result.net_return is None


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_condition_is_cancelled_before_trigger_and_never_forced_into_a_trade(tmp_path, side):
    m, history, config = setup(side, "CONDITIONAL")
    p = generate_frozen_plan(
        P01DualPlugin(), m, dict(DUAL_PARAMETERS, mode="CONDITIONAL"), history, tmp_path / "plugin"
    )
    at, price = m.decision_at_ms, history[-1].close
    b = Bar(
        at,
        at + STEP,
        price,
        max(price, p.stop_price) + Decimal("0.01"),
        min(price, p.stop_price) - Decimal("0.01"),
        price,
        "2",
    )
    result = replay(m, p, config, (b,), (b,))
    assert result.status == "CANCELLED" and result.quantity == 0 and not result.ledger
    assert result.cost_complete is True and result.net_return == 0


def test_trigger_at_exclusive_deadline_does_not_enter(tmp_path):
    m, history, config = setup("LONG", "CONDITIONAL")
    p = generate_frozen_plan(
        P01DualPlugin(),
        m,
        dict(DUAL_PARAMETERS, mode="CONDITIONAL", conditional_deadline_ms=STEP),
        history,
        tmp_path / "plugin",
    )
    at = m.decision_at_ms
    first = Bar(
        at,
        at + STEP,
        history[-1].close,
        p.trigger_price + Decimal("0.01"),
        history[-1].close,
        p.trigger_price + Decimal("0.01"),
        "2",
    )
    second = replace(first, start_ms=at + STEP, end_ms=at + 2 * STEP)
    result = replay(m, p, config, (first, second), (first, second))
    assert result.status == "EXPIRED" and result.quantity == 0
    assert result.cost_complete is True and result.net_return == 0


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_gap_past_frozen_entry_limit_is_rejected_without_inventing_a_fill(tmp_path, side):
    m, history, config = setup(side, "IMMEDIATE")
    p = generate_frozen_plan(
        P01DualPlugin(), m, dict(DUAL_PARAMETERS), history, tmp_path / "plugin"
    )
    at = m.decision_at_ms
    opening = p.entry_limit + (1 if side == "LONG" else -1)
    bar = Bar(at, at + STEP, opening, opening + 1, opening - 1, opening, "2")
    result = replay(m, p, config, (bar,), (bar,))
    assert result.status == "REJECTED" and "ENTRY_LIMIT_EXCEEDED" in result.reason_codes
    assert result.cost_complete is True and result.net_return == 0
    assert result.quantity == 0 and not result.ledger


def test_wrong_side_policy_and_already_crossed_setup_are_archived_no_trade(tmp_path):
    m, history, _ = setup("LONG", "IMMEDIATE")
    for name, changes, reason in (
        ("side", {"side_policy": "SHORT"}, "SIDE_POLICY_NOT_PASSED"),
        ("past", {"mode": "CONDITIONAL"}, "CONDITION_ALREADY_PASSED_AT_T"),
    ):
        p = generate_frozen_plan(
            P01DualPlugin(), m, dict(DUAL_PARAMETERS, **changes), history, tmp_path / name
        )
        assert p.decision == "NO_TRADE" and p.reason_codes == (reason,)


def test_future_history_and_short_horizon_are_rejected_before_archive(tmp_path):
    m, history, _ = setup("LONG", "IMMEDIATE")
    future = replace(history[-1], start_ms=m.decision_at_ms, end_ms=m.decision_at_ms + STEP)
    with pytest.raises(ValueError, match="prefix"):
        generate_frozen_plan(
            P01DualPlugin(), m, dict(DUAL_PARAMETERS), history + (future,), tmp_path / "future"
        )
    with pytest.raises(ValueError, match="horizon"):
        generate_frozen_plan(
            P01DualPlugin(),
            replace(m, evaluation_end_ms=m.decision_at_ms + STEP),
            dict(DUAL_PARAMETERS),
            history,
            tmp_path / "short",
        )
    assert not (tmp_path / "future").exists() and not (tmp_path / "short").exists()
