"""Versioned, immutable research inputs. Money is a decimal string in JSON."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, fields
from decimal import Decimal
from pathlib import Path
from typing import Any

from validation_core import SCHEMA_VERSION

FORWARD_RESEARCH_START_MS = 1_790_812_800_000  # 2026-10-01T00:00:00Z


def decimal(value: str | Decimal | int) -> Decimal:
    if isinstance(value, (float, bool)):
        raise ValueError("Use decimal strings, not floats/bools")
    result = Decimal(value)
    if not result.is_finite():
        raise ValueError("Non-finite decimal")
    return result


def integer(value: int, name: str) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")


def required(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Empty/non-string identifier")


def canonical(value: Any) -> str:
    def encode(item: Any) -> Any:
        if isinstance(item, Decimal):
            return str(item)
        if hasattr(item, "__dataclass_fields__"):
            return asdict(item)
        raise TypeError(type(item).__name__)

    return json.dumps(
        value,
        default=encode,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def checked_keys(cls: type, data: dict[str, Any]) -> None:
    if not isinstance(data, dict) or set(data) != {f.name for f in fields(cls)}:
        raise ValueError(f"Exact fields required for {cls.__name__}")


@dataclass(frozen=True)
class SourceRef:
    kind: str
    uri: str
    sha256: str

    def __post_init__(self) -> None:
        if self.kind not in {"TRADE_OHLCV", "MARK_OHLC", "FUNDING"}:
            raise ValueError("Unknown source kind")
        required(self.uri)
        if len(self.sha256) != 64 or any(c not in "0123456789abcdef" for c in self.sha256):
            raise ValueError("Expected lowercase SHA256")


@dataclass(frozen=True)
class RunManifest:
    run_id: str
    generation: int
    seed: int
    symbol: str
    execution_interval_ms: int
    analysis_interval_ms: int
    front_start_ms: int
    decision_at_ms: int
    evaluation_end_ms: int
    split: str
    initial_equity: Decimal
    code_version: str
    simulation_config_hash: str
    sources: tuple[SourceRef, ...]
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        for name in ("run_id", "symbol", "code_version"):
            required(getattr(self, name))
        if len(self.simulation_config_hash) != 64:
            raise ValueError("Simulation configuration must be frozen by hash")
        for name in (
            "generation",
            "seed",
            "front_start_ms",
            "decision_at_ms",
            "evaluation_end_ms",
            "execution_interval_ms",
            "analysis_interval_ms",
        ):
            integer(getattr(self, name), name)
        if self.execution_interval_ms not in {60_000, 300_000, 900_000}:
            raise ValueError("Execution is restricted to 1m/5m/15m")
        if self.analysis_interval_ms < self.execution_interval_ms:
            raise ValueError("Analysis interval must not be shorter than execution")
        if self.analysis_interval_ms % self.execution_interval_ms:
            raise ValueError("Analysis interval must be a multiple of execution interval")
        if not self.front_start_ms < self.decision_at_ms < self.evaluation_end_ms:
            raise ValueError("Invalid research window")
        if (
            self.decision_at_ms % self.execution_interval_ms
            or self.evaluation_end_ms % self.execution_interval_ms
        ):
            raise ValueError("Decision/evaluation boundaries must align with execution bars")
        if self.split not in {
            "TRAIN",
            "VALIDATION",
            "SEALED_OOS",
            "REGRESSION",
            "LIVE_DEMO",
            "LOCAL_PAPER",
            "FORWARD_RESEARCH",
        }:
            raise ValueError("Unknown split")
        if self.split == "FORWARD_RESEARCH" and self.front_start_ms < FORWARD_RESEARCH_START_MS:
            raise ValueError("Forward research history must not enter the sealed Jan–Sep 2026 set")
        object.__setattr__(self, "initial_equity", decimal(self.initial_equity))
        if self.initial_equity <= 0 or self.schema_version != SCHEMA_VERSION:
            raise ValueError("Invalid equity or schema version")
        object.__setattr__(self, "sources", tuple(self.sources))
        if not self.sources or any(not isinstance(s, SourceRef) for s in self.sources):
            raise ValueError("Separate source records required")
        if len({s.kind for s in self.sources}) != len(self.sources):
            raise ValueError("Duplicate source kind")
        if "TRADE_OHLCV" not in {s.kind for s in self.sources}:
            raise ValueError("Trade source required")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunManifest:
        checked_keys(cls, data)
        values = dict(data)
        for source in values["sources"]:
            checked_keys(SourceRef, source)
        values["sources"] = tuple(SourceRef(**s) for s in values["sources"])
        return cls(**values)


@dataclass(frozen=True)
class FrozenPlan:
    case_id: str
    manifest_hash: str
    strategy_id: str
    strategy_version: str
    parameter_set_id: str
    known_at_ms: int
    mode: str
    decision: str
    reason_codes: tuple[str, ...]
    valid_until_ms: int
    hold_ms: int
    entry_limit: Decimal | None
    stop_price: Decimal | None
    stop_reference: str
    target_r: Decimal | None
    trigger: str | None
    trigger_price: Decimal | None
    failure_close_price: Decimal | None = None
    stagnation_ms: int | None = None
    stagnation_min_r: Decimal | None = None
    strength_score: Decimal | None = None
    expected_return: Decimal | None = None
    expected_loss: Decimal | None = None
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        for name in ("case_id", "strategy_id", "strategy_version", "parameter_set_id"):
            required(getattr(self, name))
        if len(self.manifest_hash) != 64:
            raise ValueError("Invalid manifest hash")
        for name in ("known_at_ms", "valid_until_ms", "hold_ms"):
            integer(getattr(self, name), name)
        if self.valid_until_ms <= self.known_at_ms or self.hold_ms <= 0:
            raise ValueError("Invalid deadline/holding time")
        if self.mode not in {"IMMEDIATE", "CONDITIONAL"}:
            raise ValueError("Unknown mode")
        if self.decision not in {"LONG", "SHORT", "NO_TRADE"}:
            raise ValueError("Unknown decision")
        if self.stop_reference not in {"TRADE", "MARK"}:
            raise ValueError("Unknown stop reference")
        if not isinstance(self.reason_codes, (list, tuple)):
            raise ValueError("Reason codes must be an array")
        object.__setattr__(self, "reason_codes", tuple(self.reason_codes))
        if not self.reason_codes:
            raise ValueError("Reason required, including NO_TRADE")
        for reason in self.reason_codes:
            required(reason)
        for name in (
            "entry_limit",
            "stop_price",
            "target_r",
            "trigger_price",
            "failure_close_price",
            "stagnation_min_r",
        ):
            v = getattr(self, name)
            if v is not None:
                object.__setattr__(self, name, decimal(v))
                if getattr(self, name) <= 0:
                    raise ValueError(f"{name} must be positive")
        if (self.stagnation_ms is None) != (self.stagnation_min_r is None):
            raise ValueError("Stagnation duration and R threshold must be paired")
        if self.stagnation_ms is not None:
            integer(self.stagnation_ms, "stagnation_ms")
            if not 0 < self.stagnation_ms <= self.hold_ms:
                raise ValueError("Stagnation duration must be positive and <= hold_ms")
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError("Unknown schema version")
        # This first version has no calibration artifact; never invent forecasts.
        if any(
            getattr(self, k) is not None
            for k in ("strength_score", "expected_return", "expected_loss")
        ):
            raise ValueError("Uncalibrated fields must be JSON null in v0.1")
        if self.decision != "NO_TRADE" and any(
            v is None for v in (self.entry_limit, self.stop_price, self.target_r)
        ):
            raise ValueError("Trading intent missing limits")
        if self.mode == "CONDITIONAL" and self.decision != "NO_TRADE":
            if self.trigger not in {"CLOSE_ABOVE", "CLOSE_BELOW"} or self.trigger_price is None:
                raise ValueError("Conditional intent requires an allowlisted trigger")
        elif self.trigger is not None or self.trigger_price is not None:
            raise ValueError("Unexpected trigger")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FrozenPlan:
        checked_keys(cls, data)
        return cls(**data)


@dataclass(frozen=True)
class Bar:
    start_ms: int
    end_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal | None = None
    available_at_ms: int | None = None

    def __post_init__(self) -> None:
        integer(self.start_ms, "start_ms")
        integer(self.end_ms, "end_ms")
        for name in ("open", "high", "low", "close"):
            object.__setattr__(self, name, decimal(getattr(self, name)))
        if not self.start_ms < self.end_ms or self.low <= 0:
            raise ValueError("Invalid bar bounds")
        if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError("Invalid OHLC")
        if self.volume is not None:
            object.__setattr__(self, "volume", decimal(self.volume))
            if self.volume < 0:
                raise ValueError("Negative volume")
        if self.available_at_ms is not None:
            integer(self.available_at_ms, "available_at_ms")
            if self.available_at_ms < self.end_ms:
                raise ValueError("Final bar cannot be available before its end")


def history_prefix(bars: tuple[Bar, ...], manifest: RunManifest) -> tuple[Bar, ...]:
    """An immutable copy, containing only completed bars in the research prefix.

    This is an interface restriction, not a sandbox for malicious Python code.
    Input end_ms is also the assumed availability time in this fixture model.
    """
    return tuple(
        b
        for b in bars
        if manifest.front_start_ms <= b.start_ms
        and b.end_ms <= manifest.decision_at_ms
        and (b.available_at_ms if b.available_at_ms is not None else b.end_ms)
        <= manifest.decision_at_ms
    )


@dataclass(frozen=True)
class EvaluationWindow:
    symbol: str
    front_start_ms: int
    evaluation_end_ms: int


@dataclass(frozen=True)
class GenerationReport:
    schema_version: str
    generation: int
    run_ids: tuple[str, ...]
    split: str
    consumed_windows: tuple[EvaluationWindow, ...]
    regression_case_ids: tuple[str, ...]
    blindness_guarantee: bool
    reason_codes: tuple[str, ...]


def freeze_plan(path: Path, manifest: RunManifest, plan: FrozenPlan) -> None:
    if plan.manifest_hash != digest(manifest) or plan.known_at_ms != manifest.decision_at_ms:
        raise ValueError("Plan does not match manifest/cutoff")
    payload = {"manifest": asdict(manifest), "plan": asdict(plan), "plan_hash": digest(plan)}
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(canonical(payload) + "\n")


def load_frozen(path: Path) -> tuple[RunManifest, FrozenPlan]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if set(data) != {"manifest", "plan", "plan_hash"}:
        raise ValueError("Invalid frozen envelope")
    manifest = RunManifest.from_dict(data["manifest"])
    if "rule_schema_version" in data["plan"]:
        from validation_core.signal_plan import SignalPlan

        plan = SignalPlan.from_dict(data["plan"])
    else:
        plan = FrozenPlan.from_dict(data["plan"])
    if digest(plan) != data["plan_hash"] or digest(manifest) != plan.manifest_hash:
        raise ValueError("Frozen input hash mismatch")
    if plan.known_at_ms != manifest.decision_at_ms:
        raise ValueError("Plan cutoff mismatch")
    return manifest, plan


def guard_new_evaluation(
    current: RunManifest, consumed: tuple[RunManifest, ...], embargo_ms: int = 0
) -> None:
    """Reject reuse/overlap for a claimed new sealed evaluation; retain regression."""
    integer(embargo_ms, "embargo_ms")
    if current.split != "SEALED_OOS":
        return
    for prior in consumed:
        if current.symbol == prior.symbol and (
            current.front_start_ms < prior.evaluation_end_ms + embargo_ms
            and prior.front_start_ms < current.evaluation_end_ms + embargo_ms
        ):
            raise ValueError("Consumed/overlapping case cannot be new SEALED_OOS")
