"""Windows-owned local research workers, independent of the launching chat job.

Only public-market paper simulation and evidence collection are accepted. This
launcher cannot start OKX authenticated execution, a shell command, or live mode.
Tasks are demand-started, use the current interactive user at Limited privilege,
and have no login/reboot trigger or stored password.
"""

import argparse
import base64
import json
import os
import runpy
import subprocess
import sys
import time
import traceback
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
JOBS = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CryptoQuantSystem" / "service-jobs"


def validate_worker(args: list[str], kind: str) -> tuple[str, list[str]]:
    modules = {"paper": "execution", "collector": "research.collector"}
    if kind not in modules or len(args) < 4 or args[1:4] != ["-m", modules[kind], "run"]:
        raise ValueError("Only local public paper/collector workers are supported")
    tail = args[4:]
    if kind == "collector" and tail:
        raise ValueError("Collector background arguments are unsupported")
    allowed = {
        "--investment",
        "--leverage",
        "--max-positions",
        "--universe-mode",
        "--ignore-simulation-circuit",
    }
    if len(tail) % 2:
        raise ValueError("Worker settings must be explicit option/value pairs")
    values = {}
    for key, value in zip(tail[::2], tail[1::2], strict=True):
        if key not in allowed or key in values:
            raise ValueError("Unsupported or repeated public worker option")
        values[key] = value
    if kind == "paper":
        from execution.service import validate_settings

        validate_settings(
            Decimal(values.get("--investment", "100")), int(values.get("--leverage", "3"))
        )
        if not 1 <= int(values.get("--max-positions", "1")) <= 5:
            raise ValueError("Invalid position limit")
        if values.get("--universe-mode", "NORMAL") not in {"NORMAL", "MAINSTREAM"}:
            raise ValueError("Unknown universe research mode")
        if values.get("--ignore-simulation-circuit", "false") not in {"true", "false"}:
            raise ValueError("Explicit simulation circuit boolean required")
    return modules[kind], ["run", *tail]


def registration_script(payload: dict) -> str:
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    return "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            "$ProgressPreference = 'SilentlyContinue'",
            "$job = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"
            + encoded
            + "')) | ConvertFrom-Json",
            "$existing = Get-ScheduledTask -TaskName $job.name -ErrorAction SilentlyContinue",
            "if ($existing -and $existing.Description -ne $job.description) "
            "{ throw 'Foreign task name collision' }",
            "if ($existing -and $existing.State -eq 'Running') "
            "{ throw 'Local worker task is already running' }",
            "$action = New-ScheduledTaskAction -Execute $job.executable "
            "-Argument $job.arguments -WorkingDirectory $job.cwd",
            "$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value",
            "$principal = New-ScheduledTaskPrincipal -UserId $sid "
            "-LogonType Interactive -RunLevel Limited",
            "$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) "
            "-MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
            "-RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)",
            "Register-ScheduledTask -TaskName $job.name -Description $job.description "
            "-Action $action -Principal $principal -Settings $settings -Force | Out-Null",
            "Start-ScheduledTask -TaskName $job.name",
            "[pscustomobject]@{ task_name=$job.name; submitted=$true; "
            "backend='WINDOWS_TASK_SCHEDULER' } | ConvertTo-Json -Compress",
        ]
    )


def spawn_public_worker(args: list[str], *, kind: str) -> int:
    module, argv = validate_worker(args, kind)
    if os.name != "nt":
        from execution.service import spawn_detached

        return spawn_detached(args)
    JOBS.mkdir(parents=True, exist_ok=True)
    identifier = uuid4().hex
    log = JOBS / (identifier + ".log")
    request = {"kind": kind, "module": module, "argv": argv, "cwd": str(ROOT), "log": str(log)}
    path = JOBS / (identifier + ".json")
    raw = (json.dumps(request, sort_keys=True) + "\n").encode()
    with path.open("xb") as stream:
        stream.write(raw)
    task_name = "CryptoQuant-" + kind + "-" + sha256(str(ROOT).casefold().encode()).hexdigest()[:12]
    runner_args = [
        "-m",
        "execution.background",
        "--request",
        str(path),
        "--sha256",
        sha256(raw).hexdigest(),
    ]
    executable = str(Path(sys.executable).with_name("pythonw.exe"))
    payload = {
        "name": task_name,
        "description": "CryptoQuantSystem local-only worker: " + str(ROOT),
        "executable": executable,
        "arguments": subprocess.list2cmdline(runner_args),
        "cwd": str(ROOT),
    }
    completed = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            registration_script(payload),
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    receipt = {
        "task_name": task_name,
        "kind": kind,
        "request": str(path),
        "log": str(log),
        "submitted_at_ms": time.time_ns() // 1_000_000,
        "submitted": completed.returncode == 0,
        "backend": "WINDOWS_TASK_SCHEDULER",
        "has_boot_trigger": False,
    }
    (JOBS / (identifier + ".launch.json")).write_text(
        json.dumps(receipt, indent=2), encoding="utf-8"
    )
    if completed.returncode:
        # Log the scheduler's diagnostic locally, but do not reflect arbitrary
        # exception text into the UI or pretend a fragile fallback is durable.
        log.write_text(completed.stderr, encoding="utf-8")
        raise RuntimeError("WINDOWS_BACKGROUND_TASK_NOT_STARTED")
    return 0  # Task accepted; the real worker PID is published with its heartbeat.


def run_request(path: Path, expected_hash: str) -> int:
    path = path.resolve()
    if not path.is_relative_to(JOBS.resolve()):
        raise ValueError("Worker request must be in the local service-jobs folder")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected_hash:
        raise ValueError("Worker request changed after registration")
    job = json.loads(raw)
    if set(job) != {"kind", "module", "argv", "cwd", "log"} or Path(job["cwd"]).resolve() != ROOT:
        raise ValueError("Worker request does not match this checkout")
    validate_worker([sys.executable, "-m", job["module"], *job["argv"]], job["kind"])
    log = Path(job["log"]).resolve()
    if not log.is_relative_to(JOBS.resolve()):
        raise ValueError("Worker log escaped service-jobs folder")
    with log.open("a", encoding="utf-8", buffering=1) as stream:
        with redirect_stdout(stream), redirect_stderr(stream):
            print(
                json.dumps(
                    {
                        "event": "WORKER_STARTED",
                        "pid": os.getpid(),
                        "parent_pid": os.getppid(),
                        "at_ms": time.time_ns() // 1_000_000,
                        "kind": job["kind"],
                    }
                ),
                flush=True,
            )
            sys.argv = [job["module"], *job["argv"]]
            try:
                runpy.run_module(job["module"], run_name="__main__")
            except SystemExit as error:
                return error.code if isinstance(error.code, int) else int(error.code is not None)
            except Exception:
                traceback.print_exc()
                return 1
            finally:
                print(
                    json.dumps({"event": "WORKER_RETURNED", "at_ms": time.time_ns() // 1_000_000}),
                    flush=True,
                )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    return run_request(args.request, args.sha256)


if __name__ == "__main__":
    raise SystemExit(main())
