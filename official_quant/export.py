"""Export only pure strategy code into an extension of the official upstream tree."""

import argparse
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ["__init__.py", "contracts.py", "plugins.py", "signal_plan.py"]


def export(upstream):
    upstream = upstream.resolve()
    assert (upstream / "packages/core/src/index.ts").is_file()
    target = upstream / "extensions/misaka-quant"
    if target.exists():
        raise FileExistsError("Keep prior export; use a separate upstream snapshot")
    target.mkdir(parents=True)
    sources = [ROOT / "validation_core" / name for name in CORE]
    sources += list((ROOT / "validation_strategies").glob("*.py"))
    sources += [ROOT / "docs/research/S1/hypotheses/STR036-short-horizon-v0.1.0.json"]
    hashes = {}
    for source in sources:
        relative = source.relative_to(ROOT)
        dest = target / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        hashes[relative.as_posix()] = hashlib.sha256(dest.read_bytes()).hexdigest()
    for name in ("strategy_adapter.py", "probe.mjs", "README.md"):
        shutil.copyfile(ROOT / "official_quant" / name, target / name)
    manifest = {
        "upstream": "https://github.com/okx/agent-trade-kit",
        "upstream_version": json.loads((upstream / "package.json").read_bytes())["version"],
        "origin_strategy_revision": "06ba6255fc4dd0ee03abb9dbf080a9f54b0f27c8",
        "strategy_files": hashes,
        "legacy_runtime_copied": False,
        "credentials_copied": False,
        "account_ledgers_copied": False,
        "automatic_execution_implemented": False,
    }
    (target / "SourceManifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")
    return {"extension": str(target), "files": len(hashes), "legacy_runtime_copied": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--upstream", type=Path, required=True)
    print(json.dumps(export(parser.parse_args().upstream)))
