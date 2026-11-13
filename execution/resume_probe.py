"""Run existing demo resume checks on a disposable consistent copy of the ledger."""

import sqlite3
import traceback
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from execution.resume_diagnostics import resume_failure


class ReadOnlyClient:
    def __init__(self, client):
        self._client = client
        self.bill_types = Counter()
        self.bill_time_bounds = []

    def __getattr__(self, name):
        if name in {
            "id",
            "options",
            "headers",
            "enableRateLimit",
            "verbose",
            "timeout",
            "load_markets",
        }:
            return getattr(self._client, name)
        if name.startswith(("privateGet", "publicGet")):
            method = getattr(self._client, name)
            if name != "privateGetAccountBills":
                return method

            def read(*args, **kwargs):
                response = method(*args, **kwargs)
                self.bill_types.update(
                    (row.get("type", ""), row.get("subType", ""))
                    for row in response.get("data", [])
                )
                params = args[0] if args else {}
                stamps = [
                    int(r["ts"]) for r in response.get("data", []) if r.get("ts", "").isdigit()
                ]
                if stamps:
                    self.bill_time_bounds.append(
                        {
                            "requested_begin": params.get("begin"),
                            "requested_end": params.get("end"),
                            "first_ts": min(stamps),
                            "last_ts": max(stamps),
                            "outside_requested_window": sum(
                                not int(params.get("begin", 0))
                                <= t
                                <= int(params.get("end", 2**63))
                                for t in stamps
                            ),
                        }
                    )
                return response

            return read
        raise RuntimeError("READ_ONLY_PROBE_FORBIDS_WRITE")


def probe_resume(client, source: Path, *, ignore_simulation_circuit: bool | None = None) -> dict:
    from decimal import Decimal

    from execution.live_engine import LiveDemoEngine
    from execution.market_scan import PublicScanner
    from execution.okx_demo import account_history_path
    from execution.runtime_store import RuntimeStore

    if source is None or not source.is_file():
        return resume_failure(ValueError("DEMO_SESSION_MISSING"))
    with TemporaryDirectory(prefix="okx-resume-readonly-") as folder:
        clone = Path(folder) / "history.sqlite3"
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(clone)) as target:
                original.backup(target)

        def history_path(uid):
            if account_history_path(uid).resolve() != source.resolve():
                raise ValueError("ACCOUNT_ID_CHANGED")
            return clone

        store = RuntimeStore(clone)
        current = store.snapshot() or {}
        from risk.simulation_circuit import SimulationCircuitPolicy

        enabled = (
            current.get("ignore_simulation_circuit", False)
            if ignore_simulation_circuit is None
            else ignore_simulation_circuit
        )
        policy = SimulationCircuitPolicy("OKX_DEMO", enabled)
        read_only = ReadOnlyClient(client)
        engine = None
        try:
            # Broker journals must also point to the disposable copy. This probe
            # runs in a dedicated CLI process, never alongside another thread.
            with patch("execution.okx_demo.account_history_path", history_path):
                engine = LiveDemoEngine(
                    read_only,
                    PublicScanner(read_only, store),
                    store,
                    Decimal(current.get("investment", "100")),
                    current.get("leverage", 3),
                    **({"ignore_simulation_circuit": True} if policy.ignore_loss_limits else {}),
                )
                engine.manual_resume("READ_ONLY_PROBE_ON_DISPOSABLE_LEDGER")
            result = {"ok": True, "reason": "PREFLIGHT_PASSED"}
        except Exception as error:
            result = resume_failure(error)
            result["diagnostic_frames"] = [
                {"file": Path(f.filename).name, "function": f.name, "line": f.lineno}
                for f in traceback.extract_tb(error.__traceback__)
            ]
        return {
            **result,
            "preflight_only": True,
            "original_ledger_modified": False,
            "pause_changed": False,
            "orders_submitted": 0,
            "quarantined_symbols": sorted(
                getattr(getattr(engine, "broker", None), "quarantined_symbols", lambda: set())()
            ),
            "ignore_simulation_circuit": policy.ignore_loss_limits,
            "bill_type_counts": [
                {"type": t, "sub_type": s, "count": n}
                for (t, s), n in sorted(read_only.bill_types.items())
            ],
            "bill_time_bounds": read_only.bill_time_bounds,
            "account_reconciliation": getattr(engine, "last_account_reconciliation", None),
        }
