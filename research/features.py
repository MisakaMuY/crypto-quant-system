"""S1 causal features on untouched, complete UTC price bars.

Features are observations, never a calibrated probability or a trade signal.
Large real returns stay in the input and the output; raw prices are not winsorized.
"""

from decimal import Decimal

from validation_core.contracts import Bar

VERSION = "s1-features-1.0"
ZERO = Decimal(0)


def causal_features(
    history: tuple[Bar, ...], decision_at_ms: int, interval_ms: int
) -> dict[str, Decimal]:
    if len(history) < 21 or interval_ms not in {60_000, 300_000, 900_000}:
        raise ValueError("Feature warmup or interval unavailable")
    for i, bar in enumerate(history):
        if (
            bar.end_ms > decision_at_ms
            or bar.available_at_ms is None
            or bar.available_at_ms > decision_at_ms
            or bar.end_ms - bar.start_ms != interval_ms
            or bar.start_ms % interval_ms
            or i
            and history[i - 1].end_ms != bar.start_ms
            or bar.close <= 0
        ):
            raise ValueError("Feature history is future, incomplete, or misaligned")
    if history[-1].end_ms != decision_at_ms:
        raise ValueError("Feature history is stale")
    closes = [b.close for b in history]
    returns = [(b / a).ln() for a, b in zip(closes[-21:-1], closes[-20:], strict=True)]
    mean_return = sum(returns) / 20
    volatility = (sum((r - mean_return) ** 2 for r in returns) / 20).sqrt()
    center = sum(closes[-20:]) / 20
    sigma = (sum((p - center) ** 2 for p in closes[-20:]) / 20).sqrt()
    changes = [b - a for a, b in zip(closes[:-1], closes[1:], strict=True)]
    gain = sum(max(ZERO, c) for c in changes[:14]) / 14
    loss = sum(max(ZERO, -c) for c in changes[:14]) / 14
    for change in changes[14:]:
        gain = (13 * gain + max(ZERO, change)) / 14
        loss = (13 * loss + max(ZERO, -change)) / 14
    rsi = (
        Decimal(50)
        if gain == loss == 0
        else (Decimal(100) if loss == 0 else Decimal(100) - 100 / (1 + gain / loss))
    )
    return {
        "log_return_1": returns[-1],
        "log_return_mean_20": mean_return,
        "log_return_volatility_20": volatility,
        "momentum_12": closes[-1] / closes[-13] - 1,
        "bb20_center": center,
        "bb20_upper": center + 2 * sigma,
        "bb20_lower": center - 2 * sigma,
        "rsi14_wilder": rsi,
    }
