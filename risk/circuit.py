"""Persistent account circuit. Unknown daily baseline never silently becomes zero."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

DAY = 86_400_000


@dataclass(frozen=True)
class CircuitState:
    known_at_ms: int
    daily_loss_fraction: Decimal | None
    consecutive_losses: int
    latched: bool
    reason: str


class CircuitLedger:
    def __init__(self, path: Path):
        self.path = path
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS circuit_state (id INTEGER PRIMARY KEY CHECK(id=1), "
                "payload TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS circuit_trades (id TEXT PRIMARY KEY, "
                "closed_ms INTEGER NOT NULL, net TEXT NOT NULL)"
            )

    def observe(
        self,
        now_ms: int,
        equity: Decimal,
        *,
        verified_day_equity: Decimal | None = None,
        completed_trades: tuple[tuple[str, int, Decimal], ...] = (),
    ) -> CircuitState:
        if (
            type(now_ms) is not int
            or now_ms < 0
            or not isinstance(equity, Decimal)
            or not equity.is_finite()
            or equity <= 0
        ):
            raise ValueError("Invalid account observation")
        if verified_day_equity is not None and (
            not isinstance(verified_day_equity, Decimal)
            or not verified_day_equity.is_finite()
            or verified_day_equity <= 0
        ):
            raise ValueError("Invalid verified daily baseline")
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM circuit_state WHERE id=1").fetchone()
            prior = json.loads(row[0]) if row else {}
            if now_ms < prior.get("known_at_ms", 0):
                raise ValueError("Stale circuit observation")
            day = now_ms // DAY * DAY
            baseline = prior.get("baseline") if prior.get("day") == day else None
            if (
                baseline is not None
                and verified_day_equity is not None
                and Decimal(baseline) != verified_day_equity
            ):
                raise ValueError(
                    "Verified daily baseline changed; external cashflow review required"
                )
            if baseline is None and verified_day_equity is not None:
                baseline = str(verified_day_equity)
            for identity, closed, net in completed_trades:
                if (
                    not identity
                    or type(closed) is not int
                    or not 0 <= closed <= now_ms
                    or not isinstance(net, Decimal)
                    or not net.is_finite()
                ):
                    raise ValueError("Incomplete settlement cannot update circuit")
                existing = db.execute(
                    "SELECT closed_ms,net FROM circuit_trades WHERE id=?", (identity,)
                ).fetchone()
                if existing and existing != (closed, str(net)):
                    raise ValueError("Settlement identity changed")
                db.execute(
                    "INSERT OR IGNORE INTO circuit_trades VALUES (?,?,?)",
                    (identity, closed, str(net)),
                )
            losses = 0
            for (net,) in db.execute(
                "SELECT net FROM circuit_trades WHERE closed_ms>? ORDER BY closed_ms,id",
                (prior.get("resume_after_ms", -1),),
            ):
                if Decimal(net) < 0:
                    losses += 1
                elif Decimal(net) > 0:
                    losses = 0
            loss = (
                max(Decimal(0), (Decimal(baseline) - equity) / Decimal(baseline))
                if baseline
                else None
            )
            latched = (
                prior.get("latched", False)
                or losses >= 5
                or loss is not None
                and loss >= Decimal(".03")
            )
            reason = (
                "CIRCUIT_BREAKER"
                if latched
                else "UNKNOWN_DAY_BASELINE"
                if loss is None
                else "WITHIN_CIRCUIT_LIMITS"
            )
            payload = {
                "known_at_ms": now_ms,
                "day": day,
                "baseline": baseline,
                "latched": latched,
                "consecutive_losses": losses,
                "daily_loss_fraction": str(loss) if loss is not None else None,
                "reason": reason,
                "resume_after_ms": prior.get("resume_after_ms", -1),
                "epoch_started_ms": prior.get("epoch_started_ms", 0),
                "epoch_id": prior.get("epoch_id"),
                "archive_receipt_sha256": prior.get("archive_receipt_sha256"),
            }
            db.execute(
                "INSERT INTO circuit_state VALUES (1,?) ON CONFLICT(id) "
                "DO UPDATE SET payload=excluded.payload",
                (json.dumps(payload),),
            )
        return CircuitState(now_ms, loss, losses, bool(latched), reason)

    def epoch_start(self) -> int:
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            row = db.execute("SELECT payload FROM circuit_state WHERE id=1").fetchone()
        return json.loads(row[0]).get("epoch_started_ms", 0) if row else 0

    def manual_resume(self, now_ms: int, *, confirmed_flat: bool, data_complete: bool, note: str):
        if (
            confirmed_flat is not True
            or data_complete is not True
            or not isinstance(note, str)
            or not note.strip()
        ):
            raise ValueError("Manual resume requires reconciled flat account and a reason")
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM circuit_state WHERE id=1").fetchone()
            if not row:
                raise ValueError("Circuit has not been initialized")
            prior = json.loads(row[0])
            if (
                now_ms < prior["known_at_ms"]
                or prior["day"] != now_ms // DAY * DAY
                or prior["baseline"] is None
            ):
                raise ValueError("Fresh verified daily baseline required")
            if prior["daily_loss_fraction"] is None or Decimal(
                prior["daily_loss_fraction"]
            ) >= Decimal(".03"):
                raise ValueError("Daily loss limit still exceeded")
            prior.update(latched=False, known_at_ms=now_ms, manual_resume_note=note)
            # Keep historical trades; the reset boundary only changes the loss streak.
            prior["resume_after_ms"] = now_ms
            db.execute("UPDATE circuit_state SET payload=? WHERE id=1", (json.dumps(prior),))
