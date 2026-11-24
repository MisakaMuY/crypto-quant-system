"""Offline bridge to the local market data API; unpriced funding remains explicitly unknown.

Preparation is an evaluator operation. Planning subsequently reads history only.
No exchange client, download, parquet reader or network call is implemented here.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from validation_core.contracts import (
    Bar,
    RunManifest,
    SourceRef,
    canonical,
    checked_keys,
    decimal,
    digest,
    load_frozen,
)
from validation_core.costs import DEFAULT_COST_PROFILE, VenueCostProfile, validate_funding_inputs
from validation_core.plugins import generate_frozen_plan, verify_plugin_archive
from validation_core.replay import FundingEvent, SimulationConfig

INTERVAL_MS = 300_000
AVAILABILITY_MODEL = "BAR_CLOSE_ASSUMED"
BRIDGE_VERSION = "0.4.0"
LIMITATIONS = (
    "HISTORICAL_BAR_AVAILABILITY_ASSUMED_AT_CLOSE",
    "UPSTREAM_FLOAT64_PRECISION_NOT_RECOVERABLE",
    "RAW_ARCHIVE_PROVENANCE_NOT_EXPOSED_BY_DATA_API",
    "FUNDING_COVERAGE_UNCONFIRMED",
    "FUNDING_SETTLEMENT_MARK_UNAVAILABLE",
    "EXCHANGE_RULES_UNVERIFIED_CONFIG_IS_RESEARCH_ASSUMPTION",
    "NO_STRATEGY_ADMISSION",
)


def profile_limitations(profile: VenueCostProfile) -> tuple[str, ...]:
    base = LIMITATIONS
    if profile.market_data_venue == "OKX":
        base = tuple(
            x
            for x in base
            if x
            not in {
                "UPSTREAM_FLOAT64_PRECISION_NOT_RECOVERABLE",
                "RAW_ARCHIVE_PROVENANCE_NOT_EXPOSED_BY_DATA_API",
            }
        )
        base += ("OKX_PUBLIC_ARCHIVE_VERIFIED_CURRENT_RULES_NOT_HISTORICAL_RULES",)
    if profile.funding_mode == "EXPLICIT_EVENTS":
        base = tuple(x for x in base if x != "FUNDING_SETTLEMENT_MARK_UNAVAILABLE")
    return (*base, *profile.labels())


@dataclass(frozen=True)
class LocalCaseRequest:
    run_id: str
    generation: int
    seed: int
    symbol: str
    front_start_ms: int
    decision_at_ms: int
    evaluation_end_ms: int
    split: str
    code_version: str
    availability_model: str

    @property
    def interval_ms(self) -> int:
        return INTERVAL_MS

    def manifest(self, config: SimulationConfig, sources: tuple[SourceRef, ...]) -> RunManifest:
        if self.availability_model != AVAILABILITY_MODEL:
            raise ValueError("Explicit BAR_CLOSE_ASSUMED research model required")
        if self.split not in {"TRAIN", "VALIDATION", "REGRESSION", "FORWARD_RESEARCH"}:
            raise ValueError("Local bridge cannot prepare/release a sealed final set")
        if config.funding_complete:
            # Fixed-capital 1x and isolated risk-budget leverage are both allowed here.
            raise ValueError("Local bridge requires incomplete funding")
        if self.front_start_ms % self.interval_ms:
            raise ValueError("History start must align with the execution interval")
        return RunManifest(
            self.run_id,
            self.generation,
            self.seed,
            self.symbol,
            self.interval_ms,
            self.interval_ms,
            self.front_start_ms,
            self.decision_at_ms,
            self.evaluation_end_ms,
            self.split,
            "100",
            self.code_version,
            digest(config),
            sources,
        )


@dataclass(frozen=True)
class TimeframeCaseRequest(LocalCaseRequest):
    execution_interval_ms: int = 900_000

    @property
    def interval_ms(self) -> int:
        if type(self.execution_interval_ms) is not int or self.execution_interval_ms not in {
            60_000,
            300_000,
            900_000,
        }:
            raise ValueError("Local execution supports only 1m/5m/15m")
        return self.execution_interval_ms


def case_request_from_dict(values: dict) -> LocalCaseRequest:
    cls = TimeframeCaseRequest if "execution_interval_ms" in values else LocalCaseRequest
    checked_keys(cls, values)
    return cls(**values)


def timestamp_ms(value: Any) -> int:
    # pandas Timestamp.value is nanoseconds even if the storage dtype uses ms/us.
    if getattr(value, "tzinfo", None) is None:
        raise ValueError("Data timestamps must be timezone-aware")
    ns = getattr(value, "value", None)
    if ns is None or int(ns) % 1_000_000:
        raise ValueError("Timestamp must retain exact milliseconds")
    return int(ns) // 1_000_000


def number(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValueError("Missing/boolean market value")
    try:
        # str is an explicit conversion of the supplied float64, NOT raw CSV recovery.
        return decimal(str(value))
    except (InvalidOperation, TypeError) as error:
        raise ValueError("Invalid market decimal") from error


def bars_from_frame(
    frame: Any, start: int, end: int, kind: str, interval_ms: int = INTERVAL_MS
) -> tuple[Bar, ...]:
    if interval_ms not in {60_000, 300_000, 900_000}:
        raise ValueError("Unsupported bar interval")
    required = {"open_time", "open", "high", "low", "close"}
    if kind == "trade":
        required.add("volume")
    if not len(frame):
        return ()
    if not frame.columns.is_unique or not required.issubset(frame.columns):
        raise ValueError("Data API bar fields are missing/duplicated")
    result = []
    for row in frame.to_dict("records"):
        at = timestamp_ms(row["open_time"])
        if not start <= at < end or at % interval_ms or at + interval_ms > end:
            raise ValueError("Bar outside requested final/aligned window")
        if result and at <= result[-1].start_ms:
            raise ValueError("Duplicate/unordered market bar")
        result.append(
            Bar(
                at,
                at + interval_ms,
                *(number(row[x]) for x in ("open", "high", "low", "close")),
                number(row["volume"]) if kind == "trade" else None,
                at + interval_ms,
            )
        )
    return tuple(result)


def funding_observations(frame: Any, start: int, end: int) -> tuple[dict, ...]:
    if not len(frame):
        return ()
    required = {"funding_time", "funding_interval_hours", "funding_rate"}
    if not frame.columns.is_unique or not required.issubset(frame.columns):
        raise ValueError("Data API funding fields are missing/duplicated")
    result = []
    for row in frame.to_dict("records"):
        at = timestamp_ms(row["funding_time"])
        interval = number(row["funding_interval_hours"])
        if interval <= 0 or interval != int(interval) or not start <= at < end:
            raise ValueError("Invalid funding interval/window")
        if result and at <= result[-1]["timestamp_ms"]:
            raise ValueError("Duplicate/unordered funding event")
        result.append(
            {
                "timestamp_ms": at,
                "interval_hours": int(interval),
                "rate": number(row["funding_rate"]),
                "settlement_mark": None,
            }
        )
    return tuple(result)


def iso(at: int) -> str:
    return datetime.fromtimestamp(at / 1000, UTC).isoformat()


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare_local_case(
    request: LocalCaseRequest,
    config: SimulationConfig,
    output: Path,
    store_dir: Path | None = None,
    data_api: Any = None,
    cost_profile: VenueCostProfile = DEFAULT_COST_PROFILE,
    funding_events: tuple[FundingEvent, ...] | None = None,
) -> dict:
    """Evaluator prepares datasets before analysis; does not generate a signal."""
    if output.exists():
        raise FileExistsError(output)
    placeholder = (SourceRef("TRADE_OHLCV", "pending://normalization", "0" * 64),)
    request.manifest(config, placeholder)  # validate before any data API call
    if not isinstance(cost_profile, VenueCostProfile):
        raise ValueError("Expected VenueCostProfile")
    validate_funding_inputs(
        cost_profile, funding_events, request.decision_at_ms, request.evaluation_end_ms
    )
    if data_api is None:
        import data as data_api
    source_venue = getattr(data_api, "source_venue", "BINANCE_USDM")
    if cost_profile.market_data_venue != source_venue:
        raise ValueError(
            "Cost profile must match actual data source; do not relabel Binance as OKX"
        )
    if source_venue == "OKX" and getattr(data_api, "source_receipt", {}).get("venue") != "OKX":
        raise ValueError("Verified OKX source receipt required")

    f, t, e = request.front_start_ms, request.decision_at_ms, request.evaluation_end_ms
    step = request.interval_ms
    interval = {60_000: "1m", 300_000: "5m", 900_000: "15m"}[step]

    def read(start: int, end: int, kind: str) -> Any:
        return data_api.load_klines(
            request.symbol, interval, iso(start), iso(end), kind=kind, store_dir=store_dir
        )

    history = bars_from_frame(read(f, t, "trade"), f, t, "trade", step)
    trade = bars_from_frame(read(t, e, "trade"), t, e, "trade", step)
    mark = bars_from_frame(read(t, e, "mark"), t, e, "mark", step)
    observations = funding_observations(
        data_api.load_funding(request.symbol, iso(t), iso(e), store_dir=store_dir), t, e
    )
    payloads = {
        "request.json": request,
        "config.json": config,
        "history.json": history,
        "trade.json": trade,
        "mark.json": mark,
        "funding-unpriced.json": observations,
        "CostProfile.json": cost_profile,
    }
    if funding_events is not None:
        payloads["funding.json"] = funding_events
    raw = {name: (canonical(value) + "\n").encode("utf-8") for name, value in payloads.items()}
    sources = tuple(
        SourceRef(kind, name, hashlib.sha256(raw[name]).hexdigest())
        for kind, name in (("TRADE_OHLCV", "trade.json"), ("MARK_OHLC", "mark.json"))
    )
    if funding_events is not None:
        sources += (
            SourceRef("FUNDING", "funding.json", hashlib.sha256(raw["funding.json"]).hexdigest()),
        )
    manifest = request.manifest(config, sources)
    raw["manifest.json"] = (canonical(manifest) + "\n").encode("utf-8")
    quality = {
        "requested_bars": {"history": (t - f) // step, "future": (e - t) // step},
        "present_bars": {"history": len(history), "trade": len(trade), "mark": len(mark)},
        "unpriced_funding_events": len(observations),
        "funding_complete": False,
        "limitations": profile_limitations(cost_profile),
        "cost_profile": json.loads(canonical(cost_profile)),
        "explicit_funding_input_events": len(funding_events or ()),
        "raw_funding_observations_venue": source_venue,
    }
    if source_venue == "OKX":
        quality["source_archive_receipt"] = data_api.source_receipt
    receipt = {
        "bridge_version": BRIDGE_VERSION,
        "manifest_hash": digest(manifest),
        "quality": quality,
        "files": {name: hashlib.sha256(value).hexdigest() for name, value in raw.items()},
    }
    output.mkdir(parents=True, exist_ok=False)
    for name, value in raw.items():
        (output / name).write_bytes(value)
    (output / "LocalDataReceipt.json").write_text(canonical(receipt) + "\n", encoding="utf-8")
    return {"output": str(output), "quality": quality, "manifest_hash": digest(manifest)}


def local_plan_inputs(case: Path) -> tuple[RunManifest, tuple[Bar, ...], bytes]:
    """Read manifest/history/receipt only: never open a future dataset during planning."""
    raw = (case / "LocalDataReceipt.json").read_bytes()
    receipt = json.loads(raw)
    if (
        not isinstance(receipt, dict)
        or set(receipt) != {"bridge_version", "manifest_hash", "quality", "files"}
        or not isinstance(receipt["files"], dict)
        or not isinstance(receipt["quality"], dict)
    ):
        raise ValueError("Invalid local data receipt structure")
    names = {
        "request.json",
        "config.json",
        "history.json",
        "trade.json",
        "mark.json",
        "funding-unpriced.json",
        "manifest.json",
    }
    version = receipt.get("bridge_version")
    profile = None
    if version in {"0.2.0", "0.3.0", BRIDGE_VERSION}:
        name = "CostProfile.json"
        profile_raw = (case / name).read_bytes()
        if hashlib.sha256(profile_raw).hexdigest() != receipt["files"].get(name):
            raise ValueError("Local cost profile changed")
        values = json.loads(profile_raw)
        checked_keys(VenueCostProfile, values)
        profile = VenueCostProfile(**values)
        names.add(name)
        if profile.funding_mode == "EXPLICIT_EVENTS":
            names.add("funding.json")
        if receipt["quality"].get("cost_profile") != values:
            raise ValueError("Cost profile labels do not match the input archive")
        if receipt["quality"].get("raw_funding_observations_venue") != profile.market_data_venue:
            raise ValueError("Do not relabel the raw funding observations")
        if profile.market_data_venue == "OKX" and (
            version != BRIDGE_VERSION
            or receipt["quality"].get("source_archive_receipt", {}).get("venue") != "OKX"
        ):
            raise ValueError("Verified OKX source archive required")
    if (
        set(receipt) != {"bridge_version", "manifest_hash", "quality", "files"}
        or version not in {"0.1.0", "0.2.0", "0.3.0", BRIDGE_VERSION}
        or set(receipt["files"]) != names
        or receipt["quality"]["funding_complete"] is not False
        or tuple(receipt["quality"]["limitations"])
        != (profile_limitations(profile) if profile else LIMITATIONS)
    ):
        raise ValueError("Invalid local data receipt")
    for name in ("manifest.json", "history.json", "config.json", "request.json"):
        if file_hash(case / name) != receipt["files"][name]:
            raise ValueError("Local planning input changed")
    manifest = RunManifest.from_dict(json.loads((case / "manifest.json").read_bytes()))
    if digest(manifest) != receipt["manifest_hash"] or manifest.split == "SEALED_OOS":
        raise ValueError("Local manifest mismatch/final set not allowed")
    data = json.loads((case / "config.json").read_bytes())
    checked_keys(SimulationConfig, data)
    config = SimulationConfig(**data)
    values = json.loads((case / "request.json").read_bytes())
    request = case_request_from_dict(values)
    expected_sources = {("TRADE_OHLCV", "trade.json"), ("MARK_OHLC", "mark.json")}
    if profile and profile.funding_mode == "EXPLICIT_EVENTS":
        expected_sources.add(("FUNDING", "funding.json"))
    if (
        {(s.kind, s.uri) for s in manifest.sources} != expected_sources
        or request.manifest(config, manifest.sources) != manifest
        or any(receipt["files"][s.uri] != s.sha256 for s in manifest.sources)
    ):
        raise ValueError("Local request/config/source mismatch")
    history = tuple(Bar(**x) for x in json.loads((case / "history.json").read_bytes()))
    return manifest, history, raw


def plan_local_p01(
    case: Path,
    parameters: dict,
    output: Path,
    last_exit_at_ms: int | None = None,
    strategy: str = "G1_P01_5M_LONG",
) -> dict:
    from validation_strategies.adaptive_v2 import AdaptiveV2Plugin
    from validation_strategies.breakout_pullback import BreakoutPullbackPlugin
    from validation_strategies.false_break import FalseBreakPlugin
    from validation_strategies.multifactor import ShortHorizonMultifactorPlugin
    from validation_strategies.nr7 import Nr7BreakoutPlugin
    from validation_strategies.p01 import P01Plugin
    from validation_strategies.p01_confirm import P01ConfirmPlugin
    from validation_strategies.p01_dual import P01DualPlugin
    from validation_strategies.range_reversion import RangeReversionPlugin
    from validation_strategies.trend_pullback import TrendPullbackPlugin

    plugins = {
        "ADAPTIVE_V2_5M": AdaptiveV2Plugin,
        "G1_P01_5M_LONG": P01Plugin,
        "P01_DUAL_5M": P01DualPlugin,
        "STR011_RANGE_5M_RESEARCH": RangeReversionPlugin,
        "STR017_FALSE_BREAK_15M_RESEARCH": FalseBreakPlugin,
        "P01_DUAL_CONFIRM_5M": P01ConfirmPlugin,
        "STR004_TREND_PULLBACK_5M_RESEARCH": TrendPullbackPlugin,
        "STR005_BREAKOUT_PULLBACK_5M_RESEARCH": BreakoutPullbackPlugin,
        "STR023_NR7_BREAKOUT_5M_RESEARCH": Nr7BreakoutPlugin,
        "STR036_SHORT_HORIZON_5M_RESEARCH": ShortHorizonMultifactorPlugin,
    }
    if strategy not in plugins:
        raise ValueError("Unknown registered local strategy")

    manifest, history, receipt = local_plan_inputs(case)
    plan = generate_frozen_plan(
        plugins[strategy](), manifest, parameters, history, output, last_exit_at_ms=last_exit_at_ms
    )
    (output / "LocalDataReceipt.json").write_bytes(receipt)
    path = output / "PluginReceipt.json"
    plugin_receipt = json.loads(path.read_bytes())
    plugin_receipt["files"]["LocalDataReceipt.json"] = file_hash(output / "LocalDataReceipt.json")
    path.write_text(canonical(plugin_receipt) + "\n", encoding="utf-8")
    verify_plugin_archive(output)
    return {"decision": plan.decision, "output": str(output), "plan_hash": digest(plan)}


def run_local_case(case: Path, frozen: Path, output: Path, consumed: Path | None = None) -> dict:
    from validation_core.__main__ import run_files

    # Receipt/plan checks happen before run_files is allowed to open future sources.
    manifest, _ = verify_plugin_archive(frozen.parent)
    if load_frozen(frozen)[0] != manifest:
        raise ValueError("Unexpected frozen file")
    local_manifest, _, receipt = local_plan_inputs(case)
    if (
        manifest != local_manifest
        or (frozen.parent / "LocalDataReceipt.json").read_bytes() != receipt
    ):
        raise ValueError("Frozen local provenance does not match this case")
    # The unpriced audit stream must also remain intact, even though no cashflow uses it.
    if (
        file_hash(case / "funding-unpriced.json")
        != json.loads(receipt)["files"]["funding-unpriced.json"]
    ):
        raise ValueError("Unpriced funding audit changed")
    result = run_files(
        frozen,
        case / "config.json",
        case / "trade.json",
        output,
        mark=case / "mark.json",
        funding_path=case / "funding.json"
        if any(s.kind == "FUNDING" for s in manifest.sources)
        else None,
        consumed_path=consumed,
    )
    (output / "LocalDataReceipt.json").write_bytes(receipt)
    result["quality"] = json.loads(receipt)["quality"]
    return result
