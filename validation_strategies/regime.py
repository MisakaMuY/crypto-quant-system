"""Causal rule-based research regime snapshot; no strategy admission or orders."""

from dataclasses import dataclass
from decimal import Decimal

from validation_core.contracts import Bar
from validation_strategies.p01 import atr_adx


@dataclass(frozen=True)
class RegimeSnapshot:
    known_at_ms: int
    interval_ms: int
    state: str
    direction: str | None
    reasons: tuple[str, ...]
    features: tuple[tuple[str, Decimal], ...] = ()
    version: str = "regime-research-0.1"


def classify_regime(
    history: tuple[Bar, ...], decision_at_ms: int, interval_ms: int
) -> RegimeSnapshot:
    """Freeze current features from complete closed bars, requiring 70 warmup bars.

    EMA50 is seeded by the first 50 supplied closes, then updated recursively.
    Its 20-bar change uses the same prefix. Seed/warmup is a frozen research
    implementation assumption, not a historical success claim.
    """
    if interval_ms not in {300_000, 900_000}:
        raise ValueError("Only project-period 5m/15m regime research is supported")
    if type(decision_at_ms) is not int or decision_at_ms % interval_ms:
        raise ValueError("Decision time must align with the interval")
    if any(
        b.end_ms > decision_at_ms or b.available_at_ms is None or b.available_at_ms > decision_at_ms
        for b in history
    ):
        raise ValueError("Only closed and available history may be supplied")

    def unknown(reason):
        return RegimeSnapshot(decision_at_ms, interval_ms, "UNKNOWN", None, (reason,))

    if len(history) < 70:
        return unknown("INDICATOR_WARMUP_INSUFFICIENT")
    if history[-1].end_ms != decision_at_ms:
        return unknown("CURRENT_BAR_MISSING")
    if any(
        b.end_ms - b.start_ms != interval_ms or (i and history[i - 1].end_ms != b.start_ms)
        for i, b in enumerate(history)
    ):
        return unknown("HISTORY_GAP_OR_ORDER_ERROR")
    atr, adx = atr_adx(history)
    if atr[-1] is None or adx[-1] is None or atr[-1] <= 0:
        return unknown("INDICATOR_UNAVAILABLE")
    ema = sum(b.close for b in history[:50]) / 50
    emas = [ema]
    alpha = Decimal(2) / 51
    for bar in history[50:]:
        ema += alpha * (bar.close - ema)
        emas.append(ema)
    delta = emas[-1] - emas[-21]
    sma = sum(b.close for b in history[-20:]) / 20
    close = history[-1].close
    features = (
        ("close", close),
        ("sma20", sma),
        ("adx14", adx[-1]),
        ("atr14", atr[-1]),
        ("ema50_change_20", delta),
    )
    if adx[-1] >= 20 and close != sma:
        direction = "LONG" if close > sma else "SHORT"
        reason = "TREND_GATE" if direction == "LONG" else "SHORT_MIRROR_HYPOTHESIS"
        return RegimeSnapshot(decision_at_ms, interval_ms, "TREND", direction, (reason,), features)
    if adx[-1] < 20 and abs(delta) < Decimal("0.5") * atr[-1]:
        return RegimeSnapshot(decision_at_ms, interval_ms, "RANGE", None, ("RANGE_GATE",), features)
    return RegimeSnapshot(
        decision_at_ms,
        interval_ms,
        "TRANSITION",
        None,
        ("TRANSITION_RESEARCH_HYPOTHESIS",),
        features,
    )
