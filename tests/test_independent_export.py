import hashlib
import json
import subprocess
import sys

from official_quant.export import export


def test_export_runs_catalogue_outside_legacy_tree_without_old_modules(tmp_path):
    upstream = tmp_path / "official"
    (upstream / "packages/core/src").mkdir(parents=True)
    (upstream / "packages/core/src/index.ts").write_text("// official marker")
    (upstream / "package.json").write_text('{"version":"1.5.1"}')
    output = export(upstream)
    root = upstream / "extensions/misaka-quant"
    manifest = json.loads((root / "SourceManifest.json").read_bytes())
    assert not output["legacy_runtime_copied"]
    for name, expected in manifest["strategy_files"].items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == expected
    assert not any((root / name).exists() for name in ("execution", "app", "exchange", ".env"))
    result = subprocess.run(
        [sys.executable, str(root / "strategy_adapter.py")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0
    catalog = json.loads(result.stdout)
    assert len(catalog["strategies"]) == 7 and not catalog["legacy_runtime_loaded"]
    assert all(not x["execution_authorized"] for x in catalog["strategies"])
    assert catalog["strategies"][-1]["scope"] == "LOCAL_PAPER_ONLY"
