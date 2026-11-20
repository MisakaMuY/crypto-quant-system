"""Account-local service control and observations; never stores API credentials."""

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from execution.history import DemoHistory
from validation_core.contracts import canonical


@contextmanager
def exclusive_file(path: Path):
    """Kernel-held process lock: a stale heartbeat never grants a second writer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        import os

        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class RuntimeStore:
    def __init__(self, path: Path):
        self.history = DemoHistory(path)
        self.path = path
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS service (id INTEGER PRIMARY KEY CHECK(id=1), "
                "owner TEXT NOT NULL, payload TEXT NOT NULL, pause INTEGER NOT NULL, "
                "stop INTEGER NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS public_cache "
                "(key TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )

    def begin(self, owner: str, payload: dict, *, paused=False):
        if type(paused) is not bool:
            raise ValueError("Explicit pause boolean required")
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute(
                "INSERT INTO service VALUES (1,?,?,?,0) ON CONFLICT(id) DO UPDATE SET "
                "owner=excluded.owner,payload=excluded.payload,pause=1,stop=0",
                (owner, canonical(payload), int(paused)),
            )
            return self._control_revision(db)

    @staticmethod
    def _control_revision(db):
        revision = uuid4().hex
        db.execute(
            "INSERT INTO public_cache VALUES ('control-revision',?) ON CONFLICT(key) "
            "DO UPDATE SET payload=excluded.payload",
            (canonical(revision),),
        )
        return revision

    def activate_started_owner(self, owner, revision):
        """Only the checked explicit start may consume its unchanged pause state."""
        if not isinstance(revision, str):
            return False
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            result = db.execute(
                "UPDATE service SET pause=0 WHERE id=1 AND owner=? AND pause=1 AND stop=0 "
                "AND EXISTS (SELECT 1 FROM public_cache WHERE key='control-revision' "
                "AND payload=?)",
                (owner, canonical(revision)),
            )
            if result.rowcount != 1:
                return False
            self._control_revision(db)
            return True

    def publish(self, owner: str, payload: dict):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            result = db.execute(
                "UPDATE service SET payload=? WHERE id=1 AND owner=?", (canonical(payload), owner)
            )
            if result.rowcount != 1:
                raise ValueError("Service ownership changed")

    def snapshot(self) -> dict | None:
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            row = db.execute("SELECT payload,pause,stop FROM service WHERE id=1").fetchone()
        if not row:
            return None
        payload = json.loads(row[0])
        # Control columns are current; a long-running scan's published payload
        # may still describe the pause that was just successfully cleared.
        if not row[1] and "blockers" in payload:
            payload["blockers"] = [b for b in payload["blockers"] if b != "USER_PAUSED_NEW_ENTRIES"]
        return {
            **payload,
            "pause_requested": bool(row[1]),
            "stop_requested": bool(row[2]),
        }

    def control(self, *, pause: bool | None = None, stop: bool = False):
        if pause is not None and type(pause) is not bool or type(stop) is not bool:
            raise ValueError("Explicit control booleans required")
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            if pause is not None:
                db.execute("UPDATE service SET pause=? WHERE id=1", (int(pause),))
            if stop:
                db.execute("UPDATE service SET pause=1,stop=1 WHERE id=1")
            if pause is not None or stop:
                self._control_revision(db)

    def cached(self, key: str) -> dict | None:
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            row = db.execute("SELECT payload FROM public_cache WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def cache(self, key: str, value: dict):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("INSERT OR IGNORE INTO public_cache VALUES (?,?)", (key, canonical(value)))

    def rolling_cache(self, key: str, value: dict):
        """Mutable retrieval cache; immutable plan/run evidence lives elsewhere."""
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute(
                "INSERT INTO public_cache VALUES (?,?) ON CONFLICT(key) "
                "DO UPDATE SET payload=excluded.payload",
                (key, canonical(value)),
            )
