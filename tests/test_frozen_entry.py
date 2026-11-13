import json
import sys

import pytest

from app.frozen_entry import main


def test_module_worker_dispatch_does_not_open_gui(monkeypatch):
    calls = []
    monkeypatch.setattr("app.frozen_entry.restore_stdio", lambda: None)
    monkeypatch.setattr(
        "app.frozen_entry.runpy.run_module",
        lambda name, run_name: calls.append((name, run_name, sys.argv.copy())),
    )
    assert main(["-m", "validation_core", "--help"]) == 0
    assert calls == [("validation_core", "__main__", ["validation_core", "--help"])]


def test_unknown_modules_are_rejected(monkeypatch):
    monkeypatch.setattr("app.frozen_entry.restore_stdio", lambda: None)
    with pytest.raises(ValueError, match="Unsupported"):
        main(["-m", "subprocess"])


def test_install_bindings_are_paths_only_and_worker_inherits_them(tmp_path, monkeypatch):
    folder = tmp_path / "Settings"
    folder.mkdir()
    (folder / "desktop.json").write_text(
        json.dumps(
            {
                "history_file": str(tmp_path / "existing.sqlite3"),
                "research_runs": str(tmp_path / "runs"),
                "research_locations": str(tmp_path / "locations.json"),
                "data_store": str(tmp_path / "market"),
            }
        )
    )
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "CryptoQuantSystem.exe"))
    monkeypatch.setattr("app.frozen_entry.restore_stdio", lambda: None)
    monkeypatch.setattr("app.frozen_entry.runpy.run_module", lambda *args, **kwargs: None)
    for name in [
        "CRYPTOQUANT_LOCAL_HISTORY", "CRYPTOQUANT_RUNS_DIR", "CRYPTOQUANT_DATA_STORE",
        "CRYPTOQUANT_RESEARCH_LOCATIONS",
    ]:
        monkeypatch.setenv(name, "")
    main(["-m", "data", "--help"])
    import os

    assert os.environ["CRYPTOQUANT_LOCAL_HISTORY"] == str(tmp_path / "existing.sqlite3")
    assert os.environ["CRYPTOQUANT_DATA_STORE"] == str(tmp_path / "market")
    assert os.environ["CRYPTOQUANT_RESEARCH_LOCATIONS"] == str(tmp_path / "locations.json")
    assert not (tmp_path / "existing.sqlite3").exists()
