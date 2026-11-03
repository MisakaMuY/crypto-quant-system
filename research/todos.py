"""Durable project work list with user-confirmed completion and an append-only history."""

import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_PATH = (
    Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CryptoQuantSystem/project-todos.sqlite3"
)


class TodoStore:
    def __init__(self, path: Path = DEFAULT_PATH):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS todos (id TEXT PRIMARY KEY, title TEXT, "
                "detail TEXT, progress TEXT, created_at TEXT, completed_at TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, "
                "todo_id TEXT, action TEXT, at_utc TEXT, payload TEXT)"
            )

    def add(
        self, title: str, detail: str = "", *, identity: str | None = None, progress: str = "待处理"
    ) -> str:
        title = title.strip()
        if not title or len(title) > 240 or len(detail) > 12000:
            raise ValueError("请输入1–240字的事项，详情不超过12000字")
        identity = identity or uuid.uuid4().hex
        at = datetime.now(UTC).isoformat()
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO todos VALUES (?,?,?,?,?,NULL)",
                (identity, title, detail, progress, at),
            )
            if cursor.rowcount:
                db.execute(
                    "INSERT INTO events(todo_id,action,at_utc,payload) VALUES (?,?,?,?)",
                    (
                        identity,
                        "CREATED",
                        at,
                        json.dumps({"title": title, "detail": detail}, ensure_ascii=False),
                    ),
                )
        return identity

    def complete(self, identity: str, completed: bool) -> None:
        at = datetime.now(UTC).isoformat()
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT completed_at FROM todos WHERE id=?", (identity,)).fetchone()
            if row is None:
                raise ValueError("事项不存在")
            if bool(row[0]) == completed:
                return
            db.execute(
                "UPDATE todos SET completed_at=? WHERE id=?", (at if completed else None, identity)
            )
            db.execute(
                "INSERT INTO events(todo_id,action,at_utc,payload) VALUES (?,?,?,?)",
                (identity, "USER_COMPLETED" if completed else "USER_REOPENED", at, "{}"),
            )

    def rows(self, *, completed: bool = False) -> list[dict]:
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            return [
                dict(x)
                for x in db.execute(
                    "SELECT * FROM todos WHERE completed_at IS "
                    + ("NOT NULL" if completed else "NULL")
                    + " ORDER BY created_at,id"
                )
            ]

    def history(self) -> list[dict]:
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            return [dict(x) for x in db.execute("SELECT * FROM events ORDER BY seq DESC")]
