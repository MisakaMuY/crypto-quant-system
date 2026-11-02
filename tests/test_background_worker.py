import json
import sys
from hashlib import sha256

import pytest

from execution.background import registration_script, run_request, validate_worker


def test_background_task_only_accepts_public_local_workers():
    assert validate_worker([sys.executable, "-m", "research.collector", "run"], "collector") == (
        "research.collector",
        ["run"],
    )
    assert (
        validate_worker(
            [sys.executable, "-m", "execution", "run", "--max-positions", "5"], "paper"
        )[0]
        == "execution"
    )
    for args in (
        [sys.executable, "-m", "execution", "okx-run"],
        [sys.executable, "-m", "execution", "run", "--env-file", "credentials"],
        [sys.executable, "-m", "os", "run"],
    ):
        with pytest.raises(ValueError):
            validate_worker(args, "paper")


def test_task_registration_has_no_boot_trigger_or_elevation_and_paths_are_data():
    script = registration_script(
        {
            "name": "test",
            "executable": r"C:\a b\pythonw.exe",
            "arguments": 'x"; bad()',
            "cwd": r"C:\a b",
            "description": "owned",
        }
    )
    assert "New-ScheduledTaskTrigger" not in script and "-Trigger" not in script
    assert "-RunLevel Limited" in script and "-LogonType Interactive" in script
    assert "-ExecutionTimeLimit ([TimeSpan]::Zero)" in script
    assert "-RestartCount 3" in script
    assert "bad()" not in script and "FromBase64String" in script
    assert "already running" in script and "Foreign task name collision" in script


def test_background_request_tamper_and_private_execution_are_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr("execution.background.JOBS", tmp_path)
    root = __import__("execution.background", fromlist=["ROOT"]).ROOT
    path = tmp_path / "request.json"
    job = {
        "kind": "paper",
        "module": "execution",
        "argv": ["okx-run"],
        "cwd": str(root),
        "log": str(tmp_path / "log"),
    }
    raw = json.dumps(job).encode()
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="changed"):
        run_request(path, "0" * 64)
    with pytest.raises(ValueError, match="Only local"):
        run_request(path, sha256(raw).hexdigest())
    assert not (tmp_path / "log").exists()
