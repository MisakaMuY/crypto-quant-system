"""Verified evidence gate, with no CLI/UI switch to self-admit a strategy."""

import json
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADMISSION_PATH = ROOT / "config" / "demo_admission.json"


def admitted_versions(path: Path = ADMISSION_PATH) -> tuple[tuple[str, str], ...]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        set(data) != {"schema_version", "strategies"}
        or data["schema_version"] != "1.0"
        or not isinstance(data["strategies"], list)
    ):
        raise ValueError("Unknown admission registry schema")
    admitted = []
    for entry in data["strategies"]:
        if set(entry) != {"strategy_id", "strategy_version", "report", "sha256"}:
            raise ValueError("Incomplete admission evidence")
        report_path = (ROOT / entry["report"]).resolve()
        if not report_path.is_relative_to((ROOT / "docs" / "validation").resolve()):
            raise ValueError("Admission report outside validation archive")
        raw = report_path.read_bytes()
        if sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("Admission report hash changed")
        report = json.loads(raw)
        if (
            report.get("artifact_kind") != "STRATEGY_ADMISSION_V1"
            or report.get("admitted") is not True
        ):
            raise ValueError("Not a strategy admission report")
        if (report.get("strategy_id"), report.get("strategy_version")) != (
            entry["strategy_id"],
            entry["strategy_version"],
        ):
            raise ValueError("Admission identity changed")
        for split in ("VALIDATION", "SEALED_OOS"):
            metrics = report.get(split, {})
            if (
                metrics.get("complete_costs") is not True
                or metrics.get("trades", 0) < 150
                or metrics.get("symbols", 0) < 100
                or metrics.get("receipt_verified") is not True
                or Decimal(str(metrics.get("symbol_mean_r_95_lower", "NaN"))).is_finite()
                is not True
                or Decimal(str(metrics["symbol_mean_r_95_lower"])) <= 0
            ):
                raise ValueError("Admission criteria not met")
        identity = (entry["strategy_id"], entry["strategy_version"])
        if identity in admitted:
            raise ValueError("Duplicate admission identity")
        admitted.append(identity)
    return tuple(sorted(admitted))
