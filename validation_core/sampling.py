"""Deterministic metadata-only sampling and a procedural final-set release gate.

No prices or outcomes are loaded here. This is not an access-control vault:
operators with filesystem access can open files or reconstruct seeded selections.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from validation_core import SCHEMA_VERSION
from validation_core.contracts import canonical, checked_keys, digest, integer, required


@dataclass(frozen=True)
class Candidate:
    case_id: str
    symbol: str
    execution_interval_ms: int
    front_start_ms: int
    decision_at_ms: int
    evaluation_end_ms: int

    def __post_init__(self) -> None:
        required(self.case_id)
        required(self.symbol)
        for name in (
            "execution_interval_ms",
            "front_start_ms",
            "decision_at_ms",
            "evaluation_end_ms",
        ):
            integer(getattr(self, name), name)
        if self.execution_interval_ms not in {60_000, 300_000, 900_000}:
            raise ValueError("Sampling execution intervals must be 1m/5m/15m")
        if not self.front_start_ms < self.decision_at_ms < self.evaluation_end_ms:
            raise ValueError("Invalid candidate window")
        if (
            self.decision_at_ms % self.execution_interval_ms
            or self.evaluation_end_ms % self.execution_interval_ms
        ):
            raise ValueError("Candidate boundaries must align with execution bars")


@dataclass(frozen=True)
class SamplingConfig:
    seed: int
    research_count: int
    final_count: int
    execution_intervals_ms: tuple[int, ...]
    split_at_ms: int
    embargo_ms: int
    universe_source: str
    window_generation_version: str
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        for name in ("seed", "research_count", "final_count", "split_at_ms", "embargo_ms"):
            integer(getattr(self, name), name)
        if not self.research_count or not self.final_count:
            raise ValueError("Both phases need nonzero case counts")
        if not isinstance(self.execution_intervals_ms, (list, tuple)):
            raise ValueError("Intervals must be an array")
        intervals = tuple(sorted(self.execution_intervals_ms))
        if not intervals or len(set(intervals)) != len(intervals):
            raise ValueError("Intervals must be unique")
        if any(type(v) is not int or v not in {60_000, 300_000, 900_000} for v in intervals):
            raise ValueError("Unsupported sampling interval")
        object.__setattr__(self, "execution_intervals_ms", intervals)
        required(self.universe_source)
        required(self.window_generation_version)
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError("Unknown sampling schema")


def rank(seed: int, purpose: str, item: object) -> str:
    return digest({"seed": seed, "purpose": purpose, "item": item})


def select_cases(
    candidates: tuple[Candidate, ...], config: SamplingConfig
) -> tuple[tuple[dict, ...], tuple[dict, ...]]:
    if len({c.case_id for c in candidates}) != len(candidates):
        raise ValueError("Duplicate candidate id")

    def phase(final: bool) -> tuple[dict, ...]:
        label = "FINAL" if final else "RESEARCH"
        count = config.final_count if final else config.research_count
        eligible = tuple(
            c
            for c in candidates
            if (
                c.front_start_ms >= config.split_at_ms + config.embargo_ms
                if final
                else c.evaluation_end_ms <= config.split_at_ms
            )
        )
        symbols_by_interval = [
            {c.symbol for c in eligible if c.execution_interval_ms == interval}
            for interval in config.execution_intervals_ms
        ]
        common_symbols = set.intersection(*symbols_by_interval)
        if len(common_symbols) < count:
            raise ValueError(
                f"Insufficient eligible distinct symbols in {label}; do not relax silently"
            )
        symbols = sorted(
            common_symbols, key=lambda s: (rank(config.seed, label + ":symbol", s), s)
        )[:count]
        selected = []
        for index, symbol in enumerate(symbols):
            interval = config.execution_intervals_ms[index % len(config.execution_intervals_ms)]
            pool = [
                c for c in eligible if c.symbol == symbol and c.execution_interval_ms == interval
            ]
            candidate = min(
                pool, key=lambda c: (rank(config.seed, label + ":window", c), c.case_id)
            )
            mode = (
                "IMMEDIATE"
                if (index // len(config.execution_intervals_ms)) % 2 == 0
                else "CONDITIONAL"
            )
            selected.append({"candidate": candidate, "mode": mode})
        return tuple(selected)

    return phase(False), phase(True)


def freeze_batch(candidates: tuple[Candidate, ...], config: SamplingConfig, root: Path) -> dict:
    research, final = select_cases(candidates, config)
    ordered_pool = tuple(sorted(candidates, key=lambda c: c.case_id))
    pool_hash = digest(ordered_pool)
    sealed = {
        "schema_version": SCHEMA_VERSION,
        "sampling_config_hash": digest(config),
        "candidate_pool_hash": pool_hash,
        "cases": final,
    }
    commitment = digest(sealed)
    public = {
        "schema_version": SCHEMA_VERSION,
        "algorithm": "sha256-ranked-v1",
        "sampling_config": config,
        "candidate_pool_hash": pool_hash,
        "research_cases": research,
        "final_count": len(final),
        "final_commitment": commitment,
        "final_status": "SEALED_NOT_EVALUATED",
        "blindness_guarantee": False,
    }
    root.mkdir(parents=True, exist_ok=False)
    private = root / ".sealed"
    private.mkdir(mode=0o700)
    descriptor = os.open(private / "final_cases.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(canonical(sealed) + "\n")
    (root / "BatchManifest.json").write_text(canonical(public) + "\n", encoding="utf-8")
    return {
        "research_count": len(research),
        "final_count": len(final),
        "final_commitment": commitment,
        "final_status": "SEALED_NOT_EVALUATED",
    }


def release_final(root: Path, study_closed: Path, output: Path) -> dict:
    """Read final identities only after a matching closed-study authorization record."""
    public = json.loads((root / "BatchManifest.json").read_text(encoding="utf-8"))
    closed = json.loads(study_closed.read_text(encoding="utf-8"))
    if (
        public.get("schema_version") != SCHEMA_VERSION
        or set(closed) != {"status", "batch_manifest_hash", "authorization_ref", "study_version"}
        or closed["status"] != "CLOSED"
        or closed["batch_manifest_hash"] != digest(public)
    ):
        raise ValueError("Final set requires a matching closed-study record")
    required(closed["authorization_ref"])
    required(closed["study_version"])
    if output.exists():
        raise FileExistsError(output)
    receipt = root / "FinalReleaseReceipt.json"
    # An attempted release consumes this batch even if a later step fails.
    with receipt.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(
            canonical(
                {
                    "schema_version": SCHEMA_VERSION,
                    "state": "RELEASE_CLAIMED",
                    "batch_manifest_hash": digest(public),
                    "authorization_ref": closed["authorization_ref"],
                    "study_version": closed["study_version"],
                }
            )
            + "\n"
        )
    # Deliberately do not open the private file before the gate above passes.
    sealed = json.loads((root / ".sealed/final_cases.json").read_text(encoding="utf-8"))
    if digest(sealed) != public["final_commitment"]:
        raise ValueError("Final commitment mismatch")
    released = {
        "schema_version": SCHEMA_VERSION,
        "batch_manifest_hash": digest(public),
        "authorization_ref": closed["authorization_ref"],
        "study_version": closed["study_version"],
        "cases": sealed["cases"],
        "split": "FINAL_TEST",
        "data_loaded": False,
    }
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(canonical(released) + "\n")
    return {"final_count": len(sealed["cases"]), "split": "FINAL_TEST", "data_loaded": False}


def sample_files(candidates_path: Path, config_path: Path, output: Path) -> dict:
    values = json.loads(config_path.read_text(encoding="utf-8"))
    checked_keys(SamplingConfig, values)
    config = SamplingConfig(**values)
    candidates = []
    for item in json.loads(candidates_path.read_text(encoding="utf-8")):
        checked_keys(Candidate, item)
        candidates.append(Candidate(**item))
    return freeze_batch(tuple(candidates), config, output)
