"""Frozen TRAIN-only preprocessing and factor diagnostics; no automatic optimization."""

from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from research.features import VERSION, causal_features
from validation_core.contracts import Bar, canonical, digest

TRAIN_START = 1_609_459_200_000
TRAIN_END = 1_735_689_600_000


def correlation(x: list[Decimal], y: list[Decimal]) -> Decimal | None:
    if len(x) != len(y) or len(x) < 3:
        return None
    mx, my = sum(x) / len(x), sum(y) / len(y)
    xx, yy = sum((v - mx) ** 2 for v in x), sum((v - my) ** 2 for v in y)
    return (
        sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True)) / (xx * yy).sqrt()
        if xx and yy
        else None
    )


def ranks(values: list[Decimal]) -> list[Decimal]:
    ordered = sorted(values)
    # Average ranks preserve ties instead of inventing a preferred contract.
    lookup = {
        v: Decimal(ordered.index(v) + 1 + len(ordered) - ordered[::-1].index(v)) / 2
        for v in set(values)
    }
    return [lookup[v] for v in values]


@dataclass(frozen=True)
class FrozenTransform:
    lower: Decimal
    upper: Decimal
    mean: Decimal
    scale: Decimal
    trained_through_ms: int
    training_input_hash: str

    def transform(self, value: Decimal, *, decision_at_ms: int) -> Decimal:
        if decision_at_ms <= self.trained_through_ms or not value.is_finite():
            raise ValueError("Transform requires a later decision and finite feature")
        return (max(self.lower, min(self.upper, value)) - self.mean) / self.scale


def fit_transform(values: list[tuple[int, Decimal]], *, split: str) -> FrozenTransform:
    if (
        split != "TRAIN"
        or len(values) < 20
        or any(not TRAIN_START <= t < TRAIN_END or not v.is_finite() for t, v in values)
        or any(a[0] >= b[0] for a, b in zip(values[:-1], values[1:], strict=True))
    ):
        raise ValueError("Only chronological TRAIN observations may fit preprocessing")
    ordered = sorted(v for _, v in values)
    trim = len(ordered) // 100
    low, high = ordered[trim], ordered[-trim - 1]
    clipped = [max(low, min(high, v)) for _, v in values]
    mean = sum(clipped) / len(clipped)
    scale = (sum((v - mean) ** 2 for v in clipped) / len(clipped)).sqrt()
    return FrozenTransform(low, high, mean, scale or Decimal(1), values[-1][0], digest(values))


def diagnose(history: tuple[Bar, ...], interval_ms: int, *, split: str, horizon_bars=3):
    if (
        split != "TRAIN"
        or not history
        or type(horizon_bars) is not int
        or horizon_bars < 1
        or history[0].start_ms < TRAIN_START
        or history[-1].end_ms > TRAIN_END
    ):
        raise ValueError("Factor research is restricted to TRAIN, never validation or sealed data")
    features, labels = [], []
    for i in range(69, len(history) - horizon_bars, horizon_bars):
        prefix = history[max(0, i - 69) : i + 1]
        values = causal_features(prefix, history[i].end_ms, interval_ms)
        future = history[i + horizon_bars]
        label_window = history[i : i + horizon_bars + 1]
        if any(
            b.start_ms != a.end_ms for a, b in zip(label_window[:-1], label_window[1:], strict=True)
        ):
            raise ValueError("Forward label contains a gap")
        features.append(values)
        labels.append((future.close / history[i].close).ln())
    results = {}
    if features:
        for name in features[0]:
            values = [row[name] for row in features]
            results[name] = {
                "pearson_ic": correlation(values, labels),
                "rank_ic": correlation(ranks(values), ranks(labels)),
            }
    return {
        "kind": "S1_TRAIN_FACTOR_DIAGNOSTICS_V1",
        "feature_version": VERSION,
        "split": split,
        "input_hash": digest(history),
        "samples": len(labels),
        "sample_stride_bars": horizon_bars,
        "horizon_bars": horizon_bars,
        "results": results,
        "forward_label_basis": "GROSS_CLOSE_TO_CLOSE_NOT_EXECUTABLE_NET_PNL",
        "independent_samples_proven": False,
        "formal_admission": False,
        "automatic_parameter_changes": False,
        "historical_validation_success": False,
        "limitations": [
            "SMALL_DEPENDENT_SAMPLE",
            "NO_COST_OR_EXECUTION_ADJUSTMENT",
            "TEMPORAL_IC_NOT_CROSS_SECTIONAL_IC",
            "CORRELATION_NOT_CAUSATION",
        ],
    }


def write_diagnostics(report: dict, output: Path, transforms=()):
    output.mkdir(parents=True, exist_ok=False)
    payloads = {
        "FactorDiagnostics.json": report,
        "FrozenTransforms.json": [asdict(t) for t in transforms],
    }
    from hashlib import sha256

    files = {}
    for name, payload in payloads.items():
        path = output / name
        path.write_text(canonical(payload) + "\n", encoding="utf-8")
        files[name] = sha256(path.read_bytes()).hexdigest()
    (output / "Receipt.json").write_text(canonical({"files": files}) + "\n", encoding="utf-8")
