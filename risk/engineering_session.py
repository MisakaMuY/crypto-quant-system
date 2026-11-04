"""One explicitly authorized demo acceptance epoch; never resets the old circuit."""

import json
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from risk.circuit import CircuitLedger

AUTHORIZATION = "MISAKA_20261104_ISSUE90_ONE_DEMO_ACCEPTANCE"
BUDGET = Decimal(100)


class EngineeringSession:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.circuit = CircuitLedger(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS acceptance (id INTEGER PRIMARY KEY, data TEXT)")

    def begin(self, authorization, now, equity, archive_sha256):
        if authorization != AUTHORIZATION or equity <= 0 or len(archive_sha256) != 64:
            raise ValueError("EXPLICIT_DEMO_ACCEPTANCE_AUTHORIZATION_REQUIRED")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT data FROM acceptance WHERE id=1").fetchone()
            if prior:
                raise ValueError("ACCEPTANCE_EPOCH_ALREADY_EXISTS_NO_RESET")
            payload = {
                "authorization": authorization,
                "started_ms": now,
                "expires_ms": now + 1_800_000,
                "initial_account_equity": str(equity),
                "budget": str(BUDGET),
                "archive_sha256": archive_sha256,
                "entry_id": None,
                "entry_attempted": False,
            }
            db.execute("INSERT INTO acceptance VALUES(1,?)", (json.dumps(payload),))

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT data FROM acceptance WHERE id=1").fetchone()
        if not row:
            raise ValueError("ACCEPTANCE_EPOCH_MISSING")
        return json.loads(row[0])

    def observe(self, now, equity):
        session = self.snapshot()
        if not session["started_ms"] <= now < session["expires_ms"]:
            raise ValueError("ACCEPTANCE_EPOCH_EXPIRED")
        # All account changes since this explicit epoch count conservatively.
        # Manual changes after the start cannot be silently excluded or reset.
        virtual = min(BUDGET, BUDGET + equity - Decimal(session["initial_account_equity"]))
        if virtual <= 0:
            raise ValueError("ACCEPTANCE_BUDGET_EXHAUSTED")
        return self.circuit.observe(now, virtual, verified_day_equity=BUDGET)

    def reserve_entry(self, identifier):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM acceptance WHERE id=1").fetchone()
            data = json.loads(row[0])
            if data["entry_attempted"]:
                raise ValueError("ACCEPTANCE_SINGLE_ENTRY_ALREADY_ATTEMPTED")
            data.update(entry_id=identifier, entry_attempted=True)
            db.execute("UPDATE acceptance SET data=? WHERE id=1", (json.dumps(data),))
