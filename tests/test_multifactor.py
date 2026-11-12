from dataclasses import replace
from decimal import Decimal as D

import pytest

from execution.live_engine import regime_matches, research_versions
from risk.signal_reward import reward_rejection
from tests.test_pretrade import request
from tests.validation_core.test_research_core import setup_case
from validation_core.contracts import Bar, digest
from validation_core.plugins import StrategyContext, generate_frozen_plan
from validation_core.signal_plan import exit_signal_met
from validation_strategies.multifactor import (
    PARAMETERS,
    STEP,
    ShortHorizonMultifactorPlugin,
    factor_observations,
)


def sample(side=1):
    history = tuple(
        Bar(
            i * STEP,
            (i + 1) * STEP,
            D(150) + side * D(".4") * i - D(".1"),
            D(150) + side * D(".4") * i + D(".8"),
            D(150) + side * D(".4") * i - D(".8"),
            D(150) + side * D(".4") * i,
            D(100),
            (i + 1) * STEP,
        )
        for i in range(30, 100)
    )
    m, _, config, _ = setup_case()
    m = replace(
        m,
        front_start_ms=30 * STEP,
        decision_at_ms=100 * STEP,
        evaluation_end_ms=110 * STEP,
        split="REGRESSION",
    )
    context = StrategyContext(m, dict(PARAMETERS), digest(dict(PARAMETERS)), (), None)
    return history, m, config, context


@pytest.mark.parametrize("side,decision", [(1, "LONG"), (-1, "SHORT")])
def test_fixed_components_generate_both_directions_with_short_frozen_exit_rules(
    tmp_path, side, decision
):
    history, m, config, context = sample(side)
    plan = generate_frozen_plan(
        ShortHorizonMultifactorPlugin(), m, dict(PARAMETERS), history, tmp_path / "plan"
    )
    assert plan.decision == decision and plan.hold_ms == 3 * STEP and plan.stagnation_ms == 2 * STEP
    assert plan.stagnation_min_r == D(".25") and plan.signal_exit == "MULTIFACTOR_DIRECTION_FLIP"
    assert plan.expected_return is None and plan.strength_score is None
    assert side * factor_observations(history)["score"] >= D(".35")


def test_zero_activity_and_changed_parameters_do_not_force_a_position():
    history, m, c, context = sample()
    bars = history[:-1] + (replace(history[-1], volume=D(0)),)
    assert ShortHorizonMultifactorPlugin().analyze(bars, context).decision == "NO_TRADE"
    context = replace(context, parameters={**dict(PARAMETERS), "score_min": "0"})
    with pytest.raises(ValueError, match="exact"):
        ShortHorizonMultifactorPlugin().analyze(history, context)


def test_future_history_is_rejected_by_archive_protocol(tmp_path):
    history, m, c, context = sample()
    with pytest.raises(ValueError):
        generate_frozen_plan(
            ShortHorizonMultifactorPlugin(),
            m,
            dict(PARAMETERS),
            history
            + (
                replace(
                    history[-1], start_ms=100 * STEP, end_ms=101 * STEP, available_at_ms=101 * STEP
                ),
            ),
            tmp_path / "plan",
        )


def test_fixed_factor_direction_flip_can_exit_a_short_horizon_position():
    history, m, c, context = sample()
    plan = ShortHorizonMultifactorPlugin().analyze(history, context)
    reverse = tuple(
        Bar(
            i * STEP,
            (i + 1) * STEP,
            D(200) - D(2) * (i - 100),
            D(201) - D(2) * (i - 100),
            D(198) - D(2) * (i - 100),
            D(199) - D(2) * (i - 100),
            D(100),
            (i + 1) * STEP,
        )
        for i in range(100, 115)
    )
    assert exit_signal_met(plan, history + reverse)


def test_new_candidate_is_local_only_and_unknown_regime_does_not_match():
    name = ShortHorizonMultifactorPlugin.spec.strategy_id
    assert (name, "0.1.0") in research_versions("LOCAL_PAPER", include_experimental=True)
    assert all(s != name for s, v in research_versions())
    assert regime_matches("RANGE", "ANY_KNOWN") and not regime_matches("UNKNOWN", "ANY_KNOWN")


def test_live_target_is_compared_with_actual_fee_and_funding_reserves():
    history, m, c, context = sample()
    plan = ShortHorizonMultifactorPlugin().analyze(history, context)
    r = replace(
        request(),
        entry_limit=plan.entry_limit,
        stop_price=plan.stop_price,
        estimated_funding_loss_per_contract=D(0),
        taker_fee=D(".0005"),
    )
    assert reward_rejection(plan, r) is None
    assert (
        reward_rejection(plan, replace(r, taker_fee=D(".05"))) == "FROZEN_TARGET_BELOW_COST_RESERVE"
    )


def test_real_local_engine_uses_composite_then_exits_without_exchange_orders(tmp_path):
    from execution.live_plans import freeze_candidate
    from execution.paper import PaperEngine, paper_feedback
    from execution.runtime_store import RuntimeStore
    from tests.test_live_demo_engine import ResearchClient, Scanner

    now = [100 * STEP]
    client = ResearchClient(lambda: now[0])
    for name in dir(client):
        if name.startswith("private") or name in {"create_order", "set_leverage"}:
            setattr(client, name, lambda *a, **k: pytest.fail("Private API forbidden"))
    history, m, c, context = sample()
    offset = D("196.8") - history[-1].close
    history = tuple(
        replace(
            b,
            open=b.open + offset,
            high=b.high + offset,
            low=b.low + offset,
            close=b.close + offset,
        )
        for b in history
    )
    scan = Scanner(lambda: now[0])
    scan.history = lambda *a: history
    store = RuntimeStore(tmp_path / "local-paper/history.sqlite3")
    store.begin("test", {"status": "LOCAL_PAPER_RUNNING"})
    engine = PaperEngine(client, scan, store, D(100), 3, experimental_candidates=True)
    row = {"symbol": "BTC/USDT:USDT", "instrument": "BTC-USDT-SWAP", "regime": "TREND"}
    plan, path = freeze_candidate(
        scan,
        store,
        row,
        ShortHorizonMultifactorPlugin(),
        dict(PARAMETERS),
        now[0],
        D(100),
        3,
        venue="LOCAL_PAPER",
    )
    assert engine.controller.reconcile(now[0]) == "READY"
    assert engine.submit_plan(plan, client.instrument) == "OPEN"
    assert (
        engine.broker.account()["position"]["strategy_id"]
        == ShortHorizonMultifactorPlugin.spec.strategy_id
    )
    now[0] += 3 * STEP
    assert engine.manage() == "READY"
    assert engine.broker.account()["position"] is None
    report = paper_feedback(store)
    assert report["local_closed_positions"] == 1 and report["actual_exchange_net_pnl"] is None
    assert not client.creates


def test_failed_candidate_is_not_in_normal_services_or_native_execution():
    name = ShortHorizonMultifactorPlugin.spec.strategy_id
    assert all(s != name for s, v in research_versions("LOCAL_PAPER"))
    with pytest.raises(ValueError, match="local research only"):
        research_versions("OKX_DEMO", include_experimental=True)


def test_later_no_trade_model_does_not_hide_a_real_execution_rejection(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from execution import live_engine
    from tests.test_live_demo_engine import engine
    from validation_strategies.range_reversion import PARAMETERS as RANGE
    from validation_strategies.range_reversion import RangeReversionPlugin

    instance, client, store, now = engine(tmp_path, monkeypatch)
    monkeypatch.setattr(live_engine, "research_versions", lambda: (("A", "1"), ("B", "1")))
    monkeypatch.setattr(
        live_engine,
        "deployed_plugins",
        lambda: {
            "A": (RangeReversionPlugin, RANGE, "RANGE"),
            "B": (RangeReversionPlugin, RANGE, "RANGE"),
        },
    )
    count = [0]

    def freeze(*args, **kwargs):
        count[0] += 1
        plan = SimpleNamespace(
            decision="LONG" if count[0] == 1 else "NO_TRADE",
            reason_codes=("TEST",),
            valid_until_ms=now[0] + STEP,
            mode="IMMEDIATE",
        )
        args[2].update(decision=plan.decision, reason="RESEARCH_SIGNAL:TEST")
        return plan, tmp_path

    monkeypatch.setattr(live_engine, "freeze_candidate", freeze)
    monkeypatch.setattr(instance, "submit_plan", lambda *a, **k: "FROZEN_TARGET_BELOW_COST_RESERVE")
    row = {"symbol": "BTC/USDT:USDT", "instrument": "BTC-USDT-SWAP", "regime": "RANGE"}
    instance.cycle({"decision_at_ms": now[0], "rows": [row]})
    assert row["reason"] == "EXECUTION_BLOCKED:FROZEN_TARGET_BELOW_COST_RESERVE"
    assert row["signal_decision"] == "LONG" and row["decision"] == "NO_TRADE"
    assert len(row["strategy_checks"]) == 2 and not client.creates
