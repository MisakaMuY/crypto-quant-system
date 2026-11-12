"""Transactional audit storage, independent of exchange clients and execution authority."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path

STATES = {
    "DISABLED",
    "RECONCILE",
    "READY",
    "ENTRY_PENDING",
    "OPEN",
    "EXIT_PENDING",
    "HALTED",
    "HALTED_WITH_EXPOSURE",
}


@dataclass(frozen=True)
class AuditEvent:
    event_id: str
    from_state: str
    event: str
    known_at_ms: int
    to_state: str
    reason: str
    position: str
    order_ids: tuple[str, ...] = ()
    symbol: str | None = None
    strategy_version: str | None = None
    evidence_json: str | None = None

    def encoded(self) -> str:
        if self.from_state not in STATES or self.to_state not in STATES:
            raise ValueError("Unknown audit state")
        if type(self.known_at_ms) is not int or self.known_at_ms < 0:
            raise ValueError("known_at_ms must be a nonnegative integer UTC timestamp")
        if self.position not in {"FLAT", "OPEN", "UNKNOWN"}:
            raise ValueError("Unknown position state")
        if any(
            not isinstance(v, str) or not v.strip()
            for v in (self.event_id, self.event, self.reason, *self.order_ids)
        ):
            raise ValueError("Audit identifiers and reasons must be nonempty strings")
        payload = asdict(self)
        if self.evidence_json is None:
            payload.pop("evidence_json")  # preserve legacy event encoding
        elif not isinstance(json.loads(self.evidence_json), dict):
            raise ValueError("Audit evidence must be a JSON object")
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class DemoHistory:
    """Persist events and their associated state atomically.

    These states are audit observations, not permissions to trade. This class
    neither validates exchange reconciliation nor strategy admission. Order
    submission idempotency must be enforced by the future execution controller.
    """

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as connection, connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError("Unsupported demo history schema")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS events (sequence INTEGER PRIMARY KEY, "
                "event_id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS runtime (id INTEGER PRIMARY KEY "
                "CHECK(id=1), state TEXT NOT NULL, known_at_ms INTEGER NOT NULL)"
            )
            if connection.execute("SELECT 1 FROM runtime WHERE id=1").fetchone() and version == 1:
                return  # Do not rewrite runtime or schema version just to display history.
            connection.execute("INSERT OR IGNORE INTO runtime VALUES (1, 'DISABLED', 0)")
            connection.execute("PRAGMA user_version=1")

    def append(self, event: AuditEvent, *, require_new: bool = False) -> int:
        payload = event.encoded()
        with closing(sqlite3.connect(self.path, timeout=5)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT sequence,payload FROM events WHERE event_id=?", (event.event_id,)
            ).fetchone()
            if previous is not None:
                if require_new:
                    raise ValueError("Event ID already reserved")
                if previous[1] != payload:
                    raise ValueError("Event ID already has a different payload")
                return previous[0]
            state, known_at = connection.execute(
                "SELECT state,known_at_ms FROM runtime WHERE id=1"
            ).fetchone()
            if state != event.from_state or event.known_at_ms < known_at:
                raise ValueError("Stale audit state or timestamp")
            cursor = connection.execute(
                "INSERT INTO events(event_id,payload) VALUES (?,?)", (event.event_id, payload)
            )
            connection.execute(
                "UPDATE runtime SET state=?,known_at_ms=? WHERE id=1",
                (event.to_state, event.known_at_ms),
            )
            return cursor.lastrowid

    def snapshot(self) -> tuple[str, int]:
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            return connection.execute("SELECT state,known_at_ms FROM runtime WHERE id=1").fetchone()

    def find_event(self, event_id: str) -> dict | None:
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            row = connection.execute(
                "SELECT payload FROM events WHERE event_id=?", (event_id,)
            ).fetchone()
            return json.loads(row[0]) if row else None

    def events(self, *, limit: int | None = None) -> list[dict]:
        if limit is not None and (type(limit) is not int or limit <= 0):
            raise ValueError("Positive audit display limit required")
        with closing(sqlite3.connect(self.path, timeout=5)) as connection:
            if limit is not None:
                return [
                    json.loads(row[0])
                    for row in connection.execute(
                        "SELECT payload FROM (SELECT sequence,payload FROM events "
                        "ORDER BY sequence DESC LIMIT ?) ORDER BY sequence",
                        (limit,),
                    )
                ]
            return [
                json.loads(row[0])
                for row in connection.execute("SELECT payload FROM events ORDER BY sequence")
            ]
