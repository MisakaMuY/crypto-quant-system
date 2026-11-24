"""Lightweight SQLite store for bot positions, trade history, scans, and CSV export."""

from __future__ import annotations

import csv
import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from trader.config import DEFAULT_RUNTIME_DIR


@dataclass
class ManagedTrade:
    id: int
    mode: str
    inst_id: str
    side: str  # "LONG" | "SHORT"
    pos_side: str  # "net" | "long" | "short"
    margin_mode: str
    leverage: int
    strategy_id: str
    status: str  # "PENDING_ENTRY" | "OPEN" | "CLOSED"
    entry_ord_id: str
    qty: Decimal
    entry_price: Decimal
    stop_price: Decimal | None
    take_profit_price: Decimal | None
    opened_ms: int
    valid_until_ms: int
    hold_ms: int
    stagnation_ms: int | None
    stagnation_min_r: Decimal | None
    signal_exit: str | None
    closed_ms: int | None = None
    exit_price: Decimal | None = None
    exit_reason: str = ""
    realized_pnl: Decimal = Decimal("0")
    fee: Decimal = Decimal("0")
    peak_price: Decimal | None = None
    trail_stop_price: Decimal | None = None
    breakeven_armed: bool = False
    trail_atr_mult: float = 1.0
    exit_mode: str = "SMART_ADAPTIVE"
    leverage_mode: str = "dynamic"
    max_leverage: int = 3


class TraderStore:
    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (DEFAULT_RUNTIME_DIR / "trader_v2.sqlite3")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mode TEXT NOT NULL,
                    inst_id TEXT NOT NULL,
                    side TEXT NOT NULL,
                    pos_side TEXT NOT NULL,
                    margin_mode TEXT NOT NULL,
                    leverage INTEGER NOT NULL,
                    strategy_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    entry_ord_id TEXT NOT NULL,
                    qty TEXT NOT NULL,
                    entry_price TEXT NOT NULL,
                    stop_price TEXT,
                    take_profit_price TEXT,
                    opened_ms INTEGER NOT NULL,
                    valid_until_ms INTEGER NOT NULL,
                    hold_ms INTEGER NOT NULL,
                    stagnation_ms INTEGER,
                    stagnation_min_r TEXT,
                    signal_exit TEXT,
                    closed_ms INTEGER,
                    exit_price TEXT,
                    exit_reason TEXT NOT NULL DEFAULT '',
                    realized_pnl TEXT NOT NULL DEFAULT '0',
                    fee TEXT NOT NULL DEFAULT '0',
                    peak_price TEXT,
                    trail_stop_price TEXT,
                    breakeven_armed INTEGER NOT NULL DEFAULT 0,
                    trail_atr_mult TEXT NOT NULL DEFAULT '1.0',
                    exit_mode TEXT NOT NULL DEFAULT 'SMART_ADAPTIVE',
                    leverage_mode TEXT NOT NULL DEFAULT 'dynamic',
                    max_leverage INTEGER NOT NULL DEFAULT 3
                )
                """
            )
            # Non-destructive schema migration for existing SQLite databases
            for col_sql in (
                "ALTER TABLE trades ADD COLUMN peak_price TEXT",
                "ALTER TABLE trades ADD COLUMN trail_stop_price TEXT",
                "ALTER TABLE trades ADD COLUMN breakeven_armed INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE trades ADD COLUMN trail_atr_mult TEXT NOT NULL DEFAULT '1.0'",
                "ALTER TABLE trades ADD COLUMN exit_mode TEXT NOT NULL DEFAULT 'SMART_ADAPTIVE'",
                "ALTER TABLE trades ADD COLUMN leverage_mode TEXT NOT NULL DEFAULT 'dynamic'",
                "ALTER TABLE trades ADD COLUMN max_leverage INTEGER NOT NULL DEFAULT 3",
            ):
                try:
                    db.execute(col_sql)
                except sqlite3.OperationalError:
                    pass
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS scan_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_ms INTEGER NOT NULL,
                    mode TEXT NOT NULL,
                    inst_id TEXT NOT NULL,
                    regime TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS conditionals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mode TEXT NOT NULL,
                    inst_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    side TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    trigger_price TEXT NOT NULL,
                    entry_limit TEXT NOT NULL,
                    stop_price TEXT NOT NULL,
                    target_r TEXT,
                    valid_until_ms INTEGER NOT NULL,
                    hold_ms INTEGER NOT NULL,
                    stagnation_ms INTEGER,
                    stagnation_min_r TEXT,
                    signal_exit TEXT,
                    status TEXT NOT NULL DEFAULT 'WAITING'
                )
                """
            )

    @staticmethod
    def _row_to_trade(row: sqlite3.Row) -> ManagedTrade:
        return ManagedTrade(
            id=int(row["id"]),
            mode=row["mode"],
            inst_id=row["inst_id"],
            side=row["side"],
            pos_side=row["pos_side"],
            margin_mode=row["margin_mode"],
            leverage=int(row["leverage"]),
            strategy_id=row["strategy_id"],
            status=row["status"],
            entry_ord_id=row["entry_ord_id"],
            qty=Decimal(row["qty"]),
            entry_price=Decimal(row["entry_price"]),
            stop_price=Decimal(row["stop_price"]) if row["stop_price"] else None,
            take_profit_price=(Decimal(row["take_profit_price"]) if row["take_profit_price"] else None),
            opened_ms=int(row["opened_ms"]),
            valid_until_ms=int(row["valid_until_ms"]),
            hold_ms=int(row["hold_ms"]),
            stagnation_ms=int(row["stagnation_ms"]) if row["stagnation_ms"] is not None else None,
            stagnation_min_r=(Decimal(row["stagnation_min_r"]) if row["stagnation_min_r"] else None),
            signal_exit=row["signal_exit"],
            closed_ms=int(row["closed_ms"]) if row["closed_ms"] is not None else None,
            exit_price=Decimal(row["exit_price"]) if row["exit_price"] else None,
            exit_reason=row["exit_reason"] or "",
            realized_pnl=Decimal(row["realized_pnl"] or "0"),
            fee=Decimal(row["fee"] or "0"),
            peak_price=Decimal(row["peak_price"]) if row["peak_price"] else None,
            trail_stop_price=Decimal(row["trail_stop_price"]) if row["trail_stop_price"] else None,
            breakeven_armed=bool(row["breakeven_armed"]) if "breakeven_armed" in row.keys() else False,
            trail_atr_mult=float(row["trail_atr_mult"] or 1.0) if "trail_atr_mult" in row.keys() else 1.0,
            exit_mode=str(row["exit_mode"] or "SMART_ADAPTIVE") if "exit_mode" in row.keys() else "SMART_ADAPTIVE",
            leverage_mode=(
                str(row["leverage_mode"] or "dynamic") if "leverage_mode" in row.keys() else "dynamic"
            ),
            max_leverage=(
                int(row["max_leverage"])
                if ("max_leverage" in row.keys() and row["max_leverage"] is not None)
                else int(row["leverage"])
            ),
        )

    def create_trade(self, trade: ManagedTrade) -> int:
        with closing(self._connect()) as db, db:
            cur = db.execute(
                """
                INSERT INTO trades (
                    mode, inst_id, side, pos_side, margin_mode, leverage, strategy_id,
                    status, entry_ord_id, qty, entry_price, stop_price, take_profit_price,
                    opened_ms, valid_until_ms, hold_ms, stagnation_ms, stagnation_min_r,
                    signal_exit, peak_price, trail_stop_price, breakeven_armed, trail_atr_mult,
                    exit_mode, leverage_mode, max_leverage
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    trade.mode,
                    trade.inst_id,
                    trade.side,
                    trade.pos_side,
                    trade.margin_mode,
                    trade.leverage,
                    trade.strategy_id,
                    trade.status,
                    trade.entry_ord_id,
                    str(trade.qty),
                    str(trade.entry_price),
                    str(trade.stop_price) if trade.stop_price is not None else None,
                    str(trade.take_profit_price) if trade.take_profit_price is not None else None,
                    trade.opened_ms,
                    trade.valid_until_ms,
                    trade.hold_ms,
                    trade.stagnation_ms,
                    str(trade.stagnation_min_r) if trade.stagnation_min_r is not None else None,
                    trade.signal_exit,
                    str(trade.peak_price) if trade.peak_price is not None else None,
                    str(trade.trail_stop_price) if trade.trail_stop_price is not None else None,
                    1 if trade.breakeven_armed else 0,
                    str(trade.trail_atr_mult),
                    trade.exit_mode,
                    trade.leverage_mode,
                    int(trade.max_leverage or trade.leverage),
                ),
            )
            return int(cur.lastrowid)

    def update_trailing_state(
        self,
        trade_id: int,
        *,
        peak_price: Decimal,
        trail_stop_price: Decimal | None,
        breakeven_armed: bool,
    ) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "UPDATE trades SET peak_price=?, trail_stop_price=?, breakeven_armed=? WHERE id=?",
                (
                    str(peak_price),
                    str(trail_stop_price) if trail_stop_price is not None else None,
                    1 if breakeven_armed else 0,
                    trade_id,
                ),
            )

    def mark_open(self, trade_id: int, fill_price: Decimal, fill_qty: Decimal, opened_ms: int) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "UPDATE trades SET status='OPEN', entry_price=?, qty=?, opened_ms=? WHERE id=?",
                (str(fill_price), str(fill_qty), opened_ms, trade_id),
            )

    def mark_closed(
        self,
        trade_id: int,
        *,
        exit_price: Decimal | None,
        exit_reason: str,
        realized_pnl: Decimal = Decimal("0"),
        fee: Decimal = Decimal("0"),
        closed_ms: int | None = None,
    ) -> None:
        ts = closed_ms if closed_ms is not None else int(time.time() * 1000)
        with closing(self._connect()) as db, db:
            db.execute(
                """
                UPDATE trades
                SET status='CLOSED', closed_ms=?, exit_price=?, exit_reason=?,
                    realized_pnl=?, fee=?
                WHERE id=?
                """,
                (
                    ts,
                    str(exit_price) if exit_price is not None else None,
                    exit_reason,
                    str(realized_pnl),
                    str(fee),
                    trade_id,
                ),
            )
        self.export_csv()

    def active_trades(self, mode: str) -> list[ManagedTrade]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM trades WHERE mode=? AND status IN ('PENDING_ENTRY','OPEN') ORDER BY id DESC",
                (mode,),
            ).fetchall()
        return [self._row_to_trade(r) for r in rows]

    def recent_closed_trades(self, mode: str, limit: int = 100) -> list[ManagedTrade]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM trades WHERE mode=? AND status='CLOSED' ORDER BY closed_ms DESC, id DESC LIMIT ?",
                (mode, limit),
            ).fetchall()
        return [self._row_to_trade(r) for r in rows]

    def last_exit_ms(self, mode: str, inst_id: str) -> int | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT MAX(closed_ms) AS m FROM trades WHERE mode=? AND inst_id=? AND status='CLOSED'",
                (mode, inst_id),
            ).fetchone()
        return int(row["m"]) if row and row["m"] is not None else None

    def daily_stats(self, mode: str) -> tuple[Decimal, int]:
        """Return (today_realized_pnl_usdt, consecutive_losses) for optional circuit checks."""
        now_utc = datetime.now(UTC)
        day_start_ms = int(datetime(now_utc.year, now_utc.month, now_utc.day, tzinfo=UTC).timestamp() * 1000)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT realized_pnl, closed_ms FROM trades WHERE mode=? AND status='CLOSED' "
                "AND exit_reason NOT IN ('ENTRY_EXPIRED','ENTRY_CANCELED') "
                "ORDER BY closed_ms DESC, id DESC LIMIT 50",
                (mode,),
            ).fetchall()
        today_pnl = Decimal("0")
        for r in rows:
            if r["closed_ms"] and int(r["closed_ms"]) >= day_start_ms:
                today_pnl += Decimal(r["realized_pnl"] or "0")
        consec = 0
        for r in rows:
            pnl = Decimal(r["realized_pnl"] or "0")
            if pnl < 0:
                consec += 1
            elif pnl > 0:
                break
        return today_pnl, consec

    def log_scan(
        self,
        *,
        mode: str,
        inst_id: str,
        regime: str,
        decision: str,
        strategy_id: str,
        reason: str,
        detail: dict[str, Any],
    ) -> None:
        ts = int(time.time() * 1000)
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO scan_log (ts_ms, mode, inst_id, regime, decision, strategy_id, reason, detail_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    ts,
                    mode,
                    inst_id,
                    regime,
                    decision,
                    strategy_id,
                    reason,
                    json.dumps(detail, ensure_ascii=False),
                ),
            )
            # Keep scan_log bounded to latest 2000 rows
            db.execute("DELETE FROM scan_log WHERE id NOT IN (SELECT id FROM scan_log ORDER BY id DESC LIMIT 2000)")

    def recent_scans(self, mode: str, limit: int = 100) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM scan_log WHERE mode=? ORDER BY id DESC LIMIT ?", (mode, limit)).fetchall()
        return [dict(r) for r in rows]

    def export_csv(self, csv_path: Path | None = None) -> Path:
        out = csv_path or (self.db_path.parent / "trades.csv")
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM trades ORDER BY id DESC").fetchall()
        if not rows:
            return out
        cols = rows[0].keys()
        with out.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(cols)
            for r in rows:
                writer.writerow([r[c] for c in cols])
        return out
