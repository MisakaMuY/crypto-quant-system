"""Read and verify the immutable S1 inventory, without loading credentials or trading."""

import json
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "docs/research/S1/Baseline.json"
POINTER = "config/research_baseline.json"


def reference_hash(raw: bytes, reference: dict) -> str:
    mode = reference.get("hash_mode", "RAW")
    if mode not in {"RAW", "TEXT_LF"}:
        raise ValueError("Unknown research reference hash mode")
    return sha256(raw.replace(b"\r\n", b"\n") if mode == "TEXT_LF" else raw).hexdigest()


def baseline_path(root: Path = ROOT) -> Path:
    pointer = root / POINTER
    if not pointer.is_file():
        return root / BASELINE
    data = json.loads(pointer.read_bytes())
    if set(data) != {"schema_version", "active"} or data["schema_version"] != "1.0":
        raise ValueError("Unknown research baseline pointer")
    path = (root / data["active"]["path"]).resolve()
    if not path.is_relative_to((root / "docs/research/S1/revisions").resolve()):
        raise ValueError("Research revision escaped the committed revision directory")
    if reference_hash(path.read_bytes(), data["active"]) != data["active"]["sha256"]:
        raise ValueError("Research revision checksum changed")
    return path


def load_baseline(root: Path = ROOT) -> dict:
    baseline = json.loads(baseline_path(root).read_bytes())
    if (
        baseline.get("kind") != "QUANT_RESEARCH_BASELINE_V1"
        or baseline.get("baseline_id") != "S1"
        or baseline.get("formal_admission") is not False
        or baseline.get("historical_validation_success") is not False
    ):
        raise ValueError("Unknown or misleading research baseline")
    parent = baseline.get("previous_revision")
    if parent:
        path = (root / parent["path"]).resolve()
        if not path.is_relative_to((root / "docs/research/S1").resolve()):
            raise ValueError("Research parent escaped the baseline directory")
        if reference_hash(path.read_bytes(), parent) != parent["sha256"]:
            raise ValueError("Previous immutable research baseline changed")
    for entry in baseline["sources"]:
        path = (root / entry["path"]).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError("Research inventory source path escaped repository")
        if sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError("Research baseline source changed; freeze a new reviewed revision")
    return baseline


def strategy_rows(root: Path = ROOT) -> list[dict]:
    baseline = load_baseline(root)
    catalog = json.loads((root / baseline["knowledge_catalog"]).read_bytes())
    rows = [
        {
            "id": s["id"],
            "name": s["name"],
            "scope": s["scope"],
            "state": "知识卡片 · 不直接执行",
            "version": s["version"],
            "trade_enabled": False,
        }
        for s in catalog["strategies"]
    ]
    rows.extend(
        {**entry, "state": "已实现研究插件 · 未正式准入", "trade_enabled": False}
        for entry in baseline["research_plugins"]
    )
    return rows
