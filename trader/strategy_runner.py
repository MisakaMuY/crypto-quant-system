"""In-memory runner for the 7 existing validation_strategies plugins."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from validation_core.contracts import Bar, FrozenPlan, RunManifest, SourceRef, digest
from validation_core.plugins import StrategyContext, clean_parameters, readonly
from validation_core.signal_plan import SignalPlan, exit_signal_met
from validation_strategies.breakout_pullback import (
    PARAMETERS as STR005_PARAMS,
)
from validation_strategies.breakout_pullback import (
    BreakoutPullbackPlugin,
)
from validation_strategies.false_break import PARAMETERS as STR017_PARAMS
from validation_strategies.false_break import FalseBreakPlugin
from validation_strategies.multifactor import (
    PARAMETERS as STR036_PARAMS,
)
from validation_strategies.multifactor import (
    ShortHorizonMultifactorPlugin,
)
from validation_strategies.nr7 import PARAMETERS as STR023_PARAMS
from validation_strategies.nr7 import Nr7BreakoutPlugin
from validation_strategies.p01_dual import DUAL_PARAMETERS as P01_PARAMS
from validation_strategies.p01_dual import P01DualPlugin
from validation_strategies.range_reversion import (
    PARAMETERS as STR011_PARAMS,
)
from validation_strategies.range_reversion import (
    RangeReversionPlugin,
)
from validation_strategies.regime import RegimeSnapshot, classify_regime
from validation_strategies.selector import PRIORITY, REGISTERED, select_research_plan
from validation_strategies.trend_pullback import (
    PARAMETERS as STR004_PARAMS,
)
from validation_strategies.trend_pullback import (
    TrendPullbackPlugin,
)

DUMMY_HASH = "0" * 64


@dataclass(frozen=True)
class StrategyEntry:
    strategy_id: str
    display_name: str
    timeframe: str  # "5m" | "15m"
    interval_ms: int
    min_bars: int
    regime: str  # "TREND" | "RANGE" | "TRANSITION" | "ANY_KNOWN"
    plugin: Any
    parameters: dict[str, Any]


def _build_registry() -> dict[str, StrategyEntry]:
    items = [
        ("P01_DUAL_5M", "P01 双均线突破 (5m, 需21天)", "5m", P01DualPlugin(), dict(P01_PARAMS)),
        (
            "STR004_TREND_PULLBACK_5M_RESEARCH",
            "STR004 趋势回调 (5m)",
            "5m",
            TrendPullbackPlugin(),
            dict(STR004_PARAMS),
        ),
        (
            "STR005_BREAKOUT_PULLBACK_5M_RESEARCH",
            "STR005 突破回踩 (5m)",
            "5m",
            BreakoutPullbackPlugin(),
            dict(STR005_PARAMS),
        ),
        (
            "STR011_RANGE_5M_RESEARCH",
            "STR011 区间均值回归 (5m)",
            "5m",
            RangeReversionPlugin(),
            dict(STR011_PARAMS),
        ),
        (
            "STR017_FALSE_BREAK_15M_RESEARCH",
            "STR017 假突破条件单 (15m)",
            "15m",
            FalseBreakPlugin(),
            dict(STR017_PARAMS),
        ),
        (
            "STR023_NR7_BREAKOUT_5M_RESEARCH",
            "STR023 NR7 窄幅突破 (5m)",
            "5m",
            Nr7BreakoutPlugin(),
            dict(STR023_PARAMS),
        ),
        (
            "STR036_SHORT_HORIZON_5M_RESEARCH",
            "STR036 短周期多因子 (5m)",
            "5m",
            ShortHorizonMultifactorPlugin(),
            dict(STR036_PARAMS),
        ),
    ]
    registry: dict[str, StrategyEntry] = {}
    for sid, label, tf, plugin, params in items:
        _, regime_tag, interval_ms = REGISTERED[sid]
        registry[sid] = StrategyEntry(
            strategy_id=sid,
            display_name=label,
            timeframe=tf,
            interval_ms=interval_ms,
            min_bars=plugin.spec.minimum_history_bars,
            regime=regime_tag,
            plugin=plugin,
            parameters=params,
        )
    return registry


STRATEGY_REGISTRY: dict[str, StrategyEntry] = _build_registry()


@dataclass
class EvaluationOutcome:
    inst_id: str
    decision_at_ms: int
    regime: str
    regime_direction: str | None
    selected_plan: FrozenPlan | None
    selected_reason: str
    per_strategy: dict[str, tuple[str, str]]  # strategy_id -> (decision, reason)


def _make_manifest(inst_id: str, bars: tuple[Bar, ...], interval_ms: int) -> RunManifest:
    front_start = bars[0].start_ms
    decision_at = bars[-1].end_ms
    return RunManifest(
        run_id=f"live-{inst_id}-{decision_at}",
        generation=1,
        seed=0,
        symbol=inst_id,
        execution_interval_ms=interval_ms,
        analysis_interval_ms=interval_ms,
        front_start_ms=front_start,
        decision_at_ms=decision_at,
        evaluation_end_ms=decision_at + 48 * interval_ms,
        split="LIVE_DEMO",
        initial_equity=Decimal("1000"),
        code_version="v2",
        simulation_config_hash=DUMMY_HASH,
        sources=(SourceRef("TRADE_OHLCV", f"okx://{inst_id}", DUMMY_HASH),),
    )


def _trim_contiguous(bars: tuple[Bar, ...], interval_ms: int) -> tuple[Bar, ...]:
    """Keep the longest contiguous suffix with exact interval_ms spacing."""
    if not bars:
        return ()
    result = [bars[-1]]
    for i in range(len(bars) - 2, -1, -1):
        b = bars[i]
        nxt = result[-1]
        if b.end_ms == nxt.start_ms and b.end_ms - b.start_ms == interval_ms:
            result.append(b)
        else:
            break
    result.reverse()
    return tuple(result)


def evaluate_symbol(
    *,
    inst_id: str,
    bars_5m: tuple[Bar, ...],
    bars_15m: tuple[Bar, ...] = (),
    enabled_strategies: list[str],
    use_regime_routing: bool = True,
    last_exit_at_ms: int | None = None,
) -> EvaluationOutcome:
    """Run all enabled strategies in memory and select a winning plan."""
    clean_5m = _trim_contiguous(bars_5m, 300_000)
    if not clean_5m:
        return EvaluationOutcome(inst_id, 0, "UNKNOWN", None, None, "NO_5M_BARS", {})

    decision_at_ms = clean_5m[-1].end_ms
    snapshot: RegimeSnapshot = classify_regime(clean_5m, decision_at_ms, 300_000)

    clean_15m = _trim_contiguous(bars_15m, 900_000) if bars_15m else ()
    # Align 15m history to decision_at_ms
    if clean_15m:
        clean_15m = tuple(b for b in clean_15m if b.end_ms <= decision_at_ms)

    plans: list[FrozenPlan] = []
    per_strategy: dict[str, tuple[str, str]] = {}

    for sid in PRIORITY:
        if sid not in enabled_strategies or sid not in STRATEGY_REGISTRY:
            continue
        entry = STRATEGY_REGISTRY[sid]
        bars = clean_5m if entry.timeframe == "5m" else clean_15m
        if not bars or len(bars) < entry.min_bars:
            per_strategy[sid] = ("SKIP", f"WARMUP ({len(bars)}/{entry.min_bars})")
            continue
        if entry.timeframe == "15m" and (
            decision_at_ms % 900_000 != 0 or bars[-1].end_ms != decision_at_ms
        ):
            per_strategy[sid] = ("SKIP", "WAIT_15M_CLOSE")
            continue
        try:
            manifest = _make_manifest(inst_id, bars, entry.interval_ms)
            cleaned = clean_parameters(entry.parameters)
            ctx = StrategyContext(
                manifest=manifest,
                parameters=readonly(cleaned),
                parameter_set_id=digest(cleaned),
                background=(),
                last_exit_at_ms=last_exit_at_ms
                if (last_exit_at_ms and last_exit_at_ms <= decision_at_ms)
                else None,
            )
            plan = entry.plugin.analyze(bars, ctx)
            plans.append(plan)
            per_strategy[sid] = (plan.decision, ",".join(plan.reason_codes))
        except Exception as exc:  # noqa: BLE001
            per_strategy[sid] = ("ERROR", str(exc)[:120])

    if not plans:
        return EvaluationOutcome(
            inst_id,
            decision_at_ms,
            snapshot.state,
            snapshot.direction,
            None,
            "NO_PLANS_GENERATED",
            per_strategy,
        )

    if use_regime_routing:
        selection = select_research_plan(snapshot, tuple(plans))
        if selection.selected_strategy:
            winner = next(p for p in plans if p.strategy_id == selection.selected_strategy)
            return EvaluationOutcome(
                inst_id,
                decision_at_ms,
                snapshot.state,
                snapshot.direction,
                winner,
                f"SELECTED:{winner.strategy_id}",
                per_strategy,
            )
        return EvaluationOutcome(
            inst_id,
            decision_at_ms,
            snapshot.state,
            snapshot.direction,
            None,
            selection.reason,
            per_strategy,
        )

    # Direct mode (no regime filter): pick highest-priority active trade signal
    active = [p for p in plans if p.decision in {"LONG", "SHORT"}]
    if active:
        active.sort(key=lambda p: PRIORITY.index(p.strategy_id))
        winner = active[0]
        return EvaluationOutcome(
            inst_id,
            decision_at_ms,
            snapshot.state,
            snapshot.direction,
            winner,
            f"DIRECT:{winner.strategy_id}",
            per_strategy,
        )
    return EvaluationOutcome(
        inst_id,
        decision_at_ms,
        snapshot.state,
        snapshot.direction,
        None,
        "ALL_NO_TRADE",
        per_strategy,
    )


def should_signal_exit(
    *,
    signal_exit: str | None,
    side: str,
    bars_5m: tuple[Bar, ...],
) -> bool:
    """Evaluate a position's strategy exit_signal against closed 5m history."""
    if not signal_exit or len(bars_5m) < 70:
        return False
    clean_5m = _trim_contiguous(bars_5m, 300_000)
    if len(clean_5m) < 70:
        return False
    # Build a minimal SignalPlan stub solely for exit_signal_met
    stub = SignalPlan(
        case_id="exit-check",
        manifest_hash=DUMMY_HASH,
        strategy_id="EXIT",
        strategy_version="0.1.0",
        parameter_set_id=DUMMY_HASH,
        known_at_ms=clean_5m[-1].end_ms,
        mode="IMMEDIATE",
        decision=side,
        reason_codes=("CHECK",),
        valid_until_ms=clean_5m[-1].end_ms + 300_000,
        hold_ms=300_000,
        entry_limit=Decimal("100"),
        stop_price=Decimal("90") if side == "LONG" else Decimal("110"),
        stop_reference="MARK",
        target_r=Decimal("1.5"),
        trigger=None,
        trigger_price=None,
        signal_exit=signal_exit,
    )
    try:
        return bool(exit_signal_met(stub, clean_5m))
    except Exception:  # noqa: BLE001
        return False
