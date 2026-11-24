"""读取 config/data.yaml，并用 config/data.local.yaml 覆盖本机专用项。"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO_ROOT / "config"


@dataclass(frozen=True)
class DataConfig:
    store_dir: Path
    start: str
    timeframes: tuple[str, ...]
    file_use_proxy: bool
    listing_use_proxy: bool
    workers: int
    timeout_seconds: float
    retries: int


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_config(config_dir: Path = CONFIG_DIR) -> DataConfig:
    raw = _read_yaml(config_dir / "data.yaml")
    raw.update(_read_yaml(config_dir / "data.local.yaml"))

    store_dir = Path(os.environ.get("CRYPTOQUANT_DATA_STORE", raw.get("store_dir", "data_store")))
    if not store_dir.is_absolute():
        store_dir = REPO_ROOT / store_dir

    return DataConfig(
        store_dir=store_dir,
        start=str(raw.get("start", "2021-01")),
        timeframes=tuple(raw.get("timeframes", ("5m", "15m"))),
        file_use_proxy=bool(raw.get("file_use_proxy", False)),
        listing_use_proxy=bool(raw.get("listing_use_proxy", True)),
        workers=int(raw.get("workers", 4)),
        timeout_seconds=float(raw.get("timeout_seconds", 30.0)),
        retries=int(raw.get("retries", 3)),
    )
