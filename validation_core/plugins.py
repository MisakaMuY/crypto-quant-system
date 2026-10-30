"""Trusted code-rule plugin boundary; no dynamic imports or LLM calls are supplied."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

from validation_core.contracts import (
    Bar,
    FrozenPlan,
    RunManifest,
    canonical,
    decimal,
    digest,
    freeze_plan,
    history_prefix,
    integer,
    load_frozen,
    required,
)

PLUGIN_PROTOCOL_VERSION = "0.1.0"


@dataclass(frozen=True)
class BackgroundObservation:
    series_id: str
    observation_end_ms: int
    released_at_ms: int
    available_at_ms: int
    vintage_id: str
    value: Decimal | None
    unit: str
    source_uri: str

    def __post_init__(self) -> None:
        for name in ("series_id", "vintage_id", "unit", "source_uri"):
            required(getattr(self, name))
        for name in ("observation_end_ms", "released_at_ms", "available_at_ms"):
            integer(getattr(self, name), name)
        if not self.observation_end_ms <= self.released_at_ms <= self.available_at_ms:
            raise ValueError("Observation/release/availability order is invalid")
        if self.value is not None:
            object.__setattr__(self, "value", decimal(self.value))


def background_asof(
    observations: tuple[BackgroundObservation, ...], cutoff: int
) -> tuple[BackgroundObservation, ...]:
    integer(cutoff, "cutoff")
    latest: dict[tuple[str, int], BackgroundObservation] = {}
    identities = set()
    timestamps = set()
    for observation in observations:
        if observation.available_at_ms > cutoff:
            continue
        key = (observation.series_id, observation.observation_end_ms)
        identity = (*key, observation.vintage_id)
        if identity in identities:
            raise ValueError("Duplicate background vintage")
        identities.add(identity)
        stamp = (*key, observation.available_at_ms)
        if stamp in timestamps:
            raise ValueError("Ambiguous simultaneous background revisions")
        timestamps.add(stamp)
        prior = latest.get(key)
        if prior is None or observation.available_at_ms > prior.available_at_ms:
            latest[key] = observation
    return tuple(latest[key] for key in sorted(latest))


@dataclass(frozen=True)
class PluginSpec:
    strategy_id: str
    strategy_version: str
    execution_interval_ms: int
    minimum_history_bars: int
    requires_volume: bool
    supported_modes: tuple[str, ...]
    protocol_version: str = PLUGIN_PROTOCOL_VERSION

    def __post_init__(self) -> None:
        required(self.strategy_id)
        required(self.strategy_version)
        integer(self.minimum_history_bars, "minimum_history_bars")
        integer(self.execution_interval_ms, "execution_interval_ms")
        if not self.minimum_history_bars or self.execution_interval_ms not in {
            60_000,
            300_000,
            900_000,
        }:
            raise ValueError("Invalid lookback or execution interval")
        if type(self.requires_volume) is not bool:
            raise ValueError("requires_volume must be boolean")
        object.__setattr__(self, "supported_modes", tuple(self.supported_modes))
        if not self.supported_modes or any(
            x not in {"IMMEDIATE", "CONDITIONAL"} for x in self.supported_modes
        ):
            raise ValueError("Unsupported plugin mode")
        if self.protocol_version != PLUGIN_PROTOCOL_VERSION:
            raise ValueError("Unknown plugin protocol")


@dataclass(frozen=True)
class StrategyContext:
    manifest: RunManifest
    parameters: Any  # recursively read-only MappingProxyType/tuple values
    parameter_set_id: str
    background: tuple[BackgroundObservation, ...]
    last_exit_at_ms: int | None = None


class StrategyPlugin(Protocol):
    spec: PluginSpec

    def analyze(self, history: tuple[Bar, ...], context: StrategyContext) -> FrozenPlan: ...


def clean_parameters(value: Any) -> Any:
    if value is None or type(value) in {str, int, bool}:
        return value
    if isinstance(value, Decimal):
        return str(decimal(value))
    if isinstance(value, (list, tuple)):
        return [clean_parameters(x) for x in value]
    if isinstance(value, dict):
        for key in value:
            required(key)
        return {key: clean_parameters(x) for key, x in value.items()}
    raise ValueError("Parameters require JSON values; decimal numbers must be strings")


def readonly(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({k: readonly(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(readonly(x) for x in value)
    return value


def generate_frozen_plan(
    plugin: StrategyPlugin,
    manifest: RunManifest,
    parameters: dict,
    history: tuple[Bar, ...],
    output: Path,
    background: tuple[BackgroundObservation, ...] = (),
    last_exit_at_ms: int | None = None,
) -> FrozenPlan:
    """Only a history-prefix API, not a sandbox for hostile Python plugins."""
    if output.exists():
        raise FileExistsError(output)
    spec = plugin.spec
    if last_exit_at_ms is not None:
        integer(last_exit_at_ms, "last_exit_at_ms")
        if last_exit_at_ms > manifest.decision_at_ms:
            raise ValueError("Execution state cannot contain a future exit")
    if (
        not isinstance(spec, PluginSpec)
        or spec.execution_interval_ms != manifest.execution_interval_ms
    ):
        raise ValueError("Plugin interval/spec does not match run")
    prefix = history_prefix(tuple(history), manifest)
    if len(prefix) != len(history):
        raise ValueError("Only the completed available history prefix may be supplied")
    if len(prefix) < spec.minimum_history_bars or prefix[-1].end_ms != manifest.decision_at_ms:
        raise ValueError("Insufficient/current final history bar missing")
    for i, bar in enumerate(prefix):
        if bar.end_ms - bar.start_ms != spec.execution_interval_ms or (
            i and prefix[i - 1].end_ms != bar.start_ms
        ):
            raise ValueError("History interval/gap/order error")
        if spec.requires_volume and bar.volume is None:
            raise ValueError("Trade volume is required; mark OHLC is not a substitute")
    if not isinstance(parameters, dict):
        raise ValueError("Parameter set must be an object")
    values = clean_parameters(parameters)
    parameter_id = digest(values)
    selected = background_asof(background, manifest.decision_at_ms)
    snapshot = {"as_of_ms": manifest.decision_at_ms, "observations": selected}
    context = StrategyContext(manifest, readonly(values), parameter_id, selected, last_exit_at_ms)
    plan = plugin.analyze(prefix, context)
    if not isinstance(plan, FrozenPlan):
        raise ValueError("Plugin must return FrozenPlan, never quantities/fills/equity")
    if (
        plan.manifest_hash != digest(manifest)
        or plan.known_at_ms != manifest.decision_at_ms
        or plan.strategy_id != spec.strategy_id
        or plan.strategy_version != spec.strategy_version
        or plan.parameter_set_id != parameter_id
        or plan.mode not in spec.supported_modes
        or plan.valid_until_ms > manifest.evaluation_end_ms
    ):
        raise ValueError("Plugin identity/cutoff/parameters/mode mismatch")
    payloads = {
        "PluginSpec.json": spec,
        "ParameterSet.json": values,
        "BackgroundSnapshot.json": snapshot,
        "ExecutionState.json": {
            "known_at_ms": manifest.decision_at_ms,
            "last_exit_at_ms": last_exit_at_ms,
        },
        "HistoryPrefix.json": prefix,
    }
    output.mkdir(parents=True, exist_ok=False)
    for name, payload in payloads.items():
        (output / name).write_text(canonical(payload) + "\n", encoding="utf-8")
    freeze_plan(output / "frozen.json", manifest, plan)
    receipt = {
        "protocol_version": PLUGIN_PROTOCOL_VERSION,
        "plan_hash": digest(plan),
        "files": {
            name: hashlib.sha256((output / name).read_bytes()).hexdigest() for name in payloads
        },
    }
    (output / "PluginReceipt.json").write_text(canonical(receipt) + "\n", encoding="utf-8")
    return plan


def verify_plugin_archive(output: Path) -> tuple[RunManifest, FrozenPlan]:
    manifest, plan = load_frozen(output / "frozen.json")
    receipt = json.loads((output / "PluginReceipt.json").read_text(encoding="utf-8"))
    names = {
        "PluginSpec.json",
        "ParameterSet.json",
        "BackgroundSnapshot.json",
        "ExecutionState.json",
        "HistoryPrefix.json",
    }
    if (
        set(receipt) != {"protocol_version", "plan_hash", "files"}
        or receipt["protocol_version"] != PLUGIN_PROTOCOL_VERSION
        or receipt["plan_hash"] != digest(plan)
        or set(receipt["files"]) not in (names, names | {"LocalDataReceipt.json"})
    ):
        raise ValueError("Invalid plugin receipt")
    for name in receipt["files"]:
        if hashlib.sha256((output / name).read_bytes()).hexdigest() != receipt["files"][name]:
            raise ValueError("Plugin input archive changed")
    parameters = json.loads((output / "ParameterSet.json").read_text(encoding="utf-8"))
    if digest(parameters) != plan.parameter_set_id:
        raise ValueError("Parameter hash does not match frozen plan")
    return manifest, plan
