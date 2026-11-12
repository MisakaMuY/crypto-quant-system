"""Verify the source binding on new live-plan archives; retain legacy archives."""

import json
from pathlib import Path

from validation_core.contracts import digest
from validation_core.plugins import verify_plugin_archive


def verify_live_archive(path: Path):
    manifest, plan = verify_plugin_archive(path)
    if manifest.run_id.startswith("live-v2-"):
        try:
            binding = json.loads((path / "MarketDataSource.json").read_bytes())
        except (OSError, ValueError):
            raise ValueError("Frozen market data source is missing or invalid") from None
        if digest(binding) != manifest.simulation_config_hash:
            raise ValueError("Frozen market data source changed")
    return manifest, plan
