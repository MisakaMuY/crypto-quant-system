"""Public/local evidence collection and a durable Codex review outbox.

No model optimization, credentials, exchange orders, or message API is used.
The desktop heartbeat reads the outbox; requests never imply promotion.
"""

import argparse
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from execution.runtime_store import exclusive_file
from validation_core.contracts import canonical, digest
from validation_core.generation import load_previous

DEFAULT_DIR = (
    Path(os.environ.get("LOCALAPPDATA", Path.home())) / "CryptoQuantSystem" / "research-collection"
)
RUNS = Path(
    os.environ.get("CRYPTOQUANT_RUNS_DIR", Path(__file__).resolve().parents[1] / "research-runs")
)


class Collector:
    def __init__(self, folder: Path = DEFAULT_DIR):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "collection.sqlite3"
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, payload TEXT)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS items "
                "(id TEXT PRIMARY KEY, payload TEXT, counted INTEGER)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests "
                "(id TEXT PRIMARY KEY, payload TEXT, status TEXT)"
            )
            if db.execute("SELECT 1 FROM settings WHERE id=1").fetchone():
                return  # Opening existing observations must not require write access.
            db.execute(
                "INSERT OR IGNORE INTO settings VALUES (1,?)",
                (
                    canonical(
                        {
                            "enabled": False,
                            "threshold": 100,
                            "reviewed_count": 0,
                            "heartbeat_ms": 0,
                        }
                    ),
                ),
            )

    def settings(self) -> dict:
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            return json.loads(db.execute("SELECT payload FROM settings WHERE id=1").fetchone()[0])

    def update(self, **changes):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            settings = json.loads(
                db.execute("SELECT payload FROM settings WHERE id=1").fetchone()[0]
            )
            settings.update(changes)
            db.execute("UPDATE settings SET payload=? WHERE id=1", (canonical(settings),))

    def ingest(self, observations: list[dict], *, baseline=False) -> int:
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            before = db.total_changes
            for item in observations:
                db.execute(
                    "INSERT OR IGNORE INTO items VALUES (?,?,?)",
                    (
                        item["identity"],
                        canonical(item),
                        0 if baseline or item.get("review_eligible") is False else 1,
                    ),
                )
            return db.total_changes - before

    def start(self, observations: list[dict], *, threshold=100):
        if type(threshold) is not int or not 10 <= threshold <= 1000:
            raise ValueError("Collection threshold must be 10..1000")
        # First click establishes a watermark. Old results stay available for
        # context, but don't instantly satisfy a request for NEW observations.
        settings = self.settings()
        if not settings.get("started_at_ms"):
            self.ingest(observations, baseline=True)
        self.update(
            enabled=True,
            threshold=threshold,
            started_at_ms=settings.get("started_at_ms") or time.time_ns() // 1_000_000,
            launch_requested_at_ms=time.time_ns() // 1_000_000,
        )

    def status(self) -> dict:
        settings = self.settings()
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            count = db.execute("SELECT COUNT(*) FROM items WHERE counted=1").fetchone()[0]
            total = db.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            pending = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT payload FROM requests WHERE status='PENDING' ORDER BY rowid"
                )
            ]
        return {
            **settings,
            "new_observations": count,
            "total_records": total,
            "since_last_review": count - settings["reviewed_count"],
            "pending_requests": pending,
        }

    def request_review(self, reason: str, *, category="ITERATION_REVIEW") -> dict:
        if category not in {"ENGINEERING_HELP", "ITERATION_REVIEW"}:
            raise ValueError("Unknown review request category")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("Review reason required")
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = []
            for payload, status in db.execute(
                "SELECT payload,status FROM requests ORDER BY rowid DESC"
            ):
                request = json.loads(payload)
                if request.get("category") == category and request.get("reason") == reason:
                    prior.append((request, status))
            saved = next((r for r, status in prior if status == "PENDING"), None)
            if saved is None:
                settings = json.loads(
                    db.execute("SELECT payload FROM settings WHERE id=1").fetchone()[0]
                )
                key = {
                    "category": category,
                    "reason": reason,
                    "reviewed_count": settings["reviewed_count"],
                }
                if prior:
                    key["previous_request_id"] = prior[0][0]["id"]
                saved = {
                    "id": digest(key),
                    "category": category,
                    "reason": reason,
                    "state": "PENDING",
                    "new_observations": db.execute(
                        "SELECT COUNT(*) FROM items WHERE counted=1"
                    ).fetchone()[0],
                    "requested_at_ms": time.time_ns() // 1_000_000,
                    "baseline": "S1",
                    "automatic_trade_authorization": False,
                    "instruction": (
                        "核验资料和去重，先修数据/成本；在TRAIN冻结下一轮假设和证据，不能按数量直接晋级。"
                    ),
                }
                db.execute(
                    "INSERT INTO requests VALUES (?,?,'PENDING')", (saved["id"], canonical(saved))
                )
        identity = saved["id"]
        folder = self.folder / "requests"
        folder.mkdir(exist_ok=True)
        target = folder / (identity + ".json")
        if not target.exists():
            try:
                with target.open("x", encoding="utf-8") as stream:
                    stream.write(canonical(saved) + "\n")
            except FileExistsError:
                pass
        return saved

    def acknowledge(self, request_id: str):
        # This is receipt of a research review, not an increment of model generation.
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT payload,status FROM requests WHERE id=?", (request_id,)
            ).fetchone()
            if not row:
                raise ValueError("Unknown review request")
            request = json.loads(row[0])
            if request.get("category") not in {"ENGINEERING_HELP", "ITERATION_REVIEW"}:
                raise ValueError("Unknown review request category")
            if row[1] == "REVIEWED":
                return
            if row[1] != "PENDING":
                raise ValueError("Unknown review request state")
            if request["category"] == "ITERATION_REVIEW":
                reviewed_through = request["new_observations"]
                count = db.execute("SELECT COUNT(*) FROM items WHERE counted=1").fetchone()[0]
                if type(reviewed_through) is not int or not 0 <= reviewed_through <= count:
                    raise ValueError("Invalid frozen review watermark")
                settings = json.loads(
                    db.execute("SELECT payload FROM settings WHERE id=1").fetchone()[0]
                )
                settings["reviewed_count"] = max(settings["reviewed_count"], reviewed_through)
                db.execute("UPDATE settings SET payload=? WHERE id=1", (canonical(settings),))
            db.execute("UPDATE requests SET status='REVIEWED' WHERE id=?", (request_id,))

    def request_rows(self, *, limit: int = 50) -> list[dict]:
        """Database status is authoritative; immutable outbox files are submission evidence."""
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("Request list limit must be 1..200")
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            return [
                {**json.loads(payload), "state": status}
                for payload, status in db.execute(
                    "SELECT payload,status FROM requests ORDER BY rowid DESC LIMIT ?", (limit,)
                )
            ]

    def tick(self, observations: list[dict]):
        if not self.settings()["enabled"]:
            return
        self.ingest(observations)
        self.update(heartbeat_ms=time.time_ns() // 1_000_000, last_error=None)
        state = self.status()
        review_pending = any(
            r.get("category") == "ITERATION_REVIEW" for r in state["pending_requests"]
        )
        if state["since_last_review"] >= state["threshold"] and not review_pending:
            self.request_review("NEW_EVIDENCE_THRESHOLD_REACHED")

    def check_health(self, runtime: dict | None, *, now_ms: int) -> list[dict]:
        state = self.settings()
        if not state["enabled"]:
            return []
        requests = []
        last_alive = max(state["heartbeat_ms"], state.get("launch_requested_at_ms", 0))
        if state.get("started_at_ms") and now_ms - last_alive > 90_000:
            requests.append(
                self.request_review(
                    "COLLECTOR_HEARTBEAT_STALE:" + str(state["heartbeat_ms"]),
                    category="ENGINEERING_HELP",
                )
            )
        if runtime and runtime.get("execution_enabled"):
            if runtime.get("error"):
                requests.append(
                    self.request_review(
                        "PAPER_RUNTIME_ERROR:"
                        + str(runtime.get("started_at_ms", 0))
                        + ":"
                        + str(runtime["error"]),
                        category="ENGINEERING_HELP",
                    )
                )
            if (runtime.get("circuit") or {}).get("latched"):
                requests.append(
                    self.request_review(
                        "PAPER_CIRCUIT_REQUIRES_MANUAL_REVIEW:"
                        + str(runtime.get("started_at_ms", 0)),
                        category="ENGINEERING_HELP",
                    )
                )
            status = runtime.get("status", "")
            terminal = status in {"LOCAL_PAPER_STOPPED", "LOCAL_PAPER_ONE_SCAN_FINISHED"}
            if not terminal and now_ms - runtime.get("heartbeat_ms", 0) > 90_000:
                requests.append(
                    self.request_review(
                        "PAPER_HEARTBEAT_STALE:" + str(runtime.get("heartbeat_ms", 0)),
                        category="ENGINEERING_HELP",
                    )
                )
        return requests


def observations(runs: Path = RUNS, paper_path: Path | None = None) -> list[dict]:
    from research.locations import ArchiveLocations

    results = []
    receipts = sorted(
        path / "run/BatchReceipt.json" for path in ArchiveLocations().catalogue(runs)
        if (path / "run/BatchReceipt.json").is_file()
    )
    seen_receipts = set()
    for receipt in receipts:
        root = receipt.parent
        metadata = json.loads((root / "GenerationSpec.json").read_bytes())
        if any(j["split"] == "SEALED_OOS" for j in metadata["jobs"]):
            continue  # Do not open sealed report bytes, even for collection.
        _spec, report = load_previous(root)
        receipt_hash = digest(json.loads(receipt.read_bytes()))
        if receipt_hash in seen_receipts:
            continue
        seen_receipts.add(receipt_hash)
        for row in report["rows"]:
            if row["status"] == "NO_TRADE":
                continue  # Repeated empty scans cannot manufacture sufficient evidence.
            results.append(
                {
                    "identity": digest([receipt_hash, row["run_id"]]),
                    "source": "HISTORICAL_REPLAY",
                    "status": row["status"],
                    "symbol": row.get("symbol"),
                    "split": row["split"],
                    "reason_codes": row.get("reason_codes", []),
                    "artifact_dir": row.get("artifact_dir"),
                    "receipt_path": str(receipt),
                    "receipt_hash": receipt_hash,
                }
            )
    if paper_path is not None and paper_path.is_file() and "local-paper" in paper_path.parts:
        from execution.paper import paper_feedback
        from execution.runtime_store import RuntimeStore

        feedback = paper_feedback(RuntimeStore(paper_path))
        for row in feedback.get("local_settlements", []):
            results.append(
                {
                    "identity": digest(["LOCAL_PAPER", row["entry_client_id"]]),
                    "source": "LOCAL_PAPER_MODEL",
                    "status": "CLOSED",
                    "strategy": row["strategy_id"],
                    "version": row["strategy_version"],
                    "symbol": row["symbol"],
                    "research_track": row.get("research_track", "LEGACY"),
                    "modeled_net_pnl": row["modeled_net_pnl"],
                    "exit_reason": row["exit_reason"],
                }
            )
        snapshot = RuntimeStore(paper_path).snapshot() or {}
        scan = snapshot.get("scan") or {}
        for row in scan.get("rows", []):
            if not row.get("s1_features"):
                continue
            results.append(
                {
                    "identity": digest(
                        [
                            "PUBLIC_FEATURES",
                            snapshot.get("research_track"),
                            row["instrument"],
                            row["decision_at_ms"],
                            row["history_hash"],
                        ]
                    ),
                    "source": "PUBLIC_MARKET_FEATURES",
                    "review_eligible": False,
                    "symbol": row["instrument"],
                    "known_at_ms": scan["known_at_ms"],
                    "feature_version": row["s1_feature_version"],
                    "features": row["s1_features"],
                    "history_hash": row["history_hash"],
                    "decision_at_ms": row["decision_at_ms"],
                    "decision": row.get("decision"),
                    "reason": row.get("reason"),
                    "research_track": snapshot.get("research_track"),
                }
            )
        if snapshot.get("error"):
            # One observation per error type/UTC day; not every five-second heartbeat.
            identity = digest(
                ["RUNTIME_ERROR", snapshot["error"], snapshot.get("heartbeat_ms", 0) // 86_400_000]
            )
            results.append(
                {
                    "identity": identity,
                    "source": "RUNTIME_ENGINEERING",
                    "reason": snapshot["error"],
                    "status": snapshot.get("status"),
                }
            )
    return results


def spawn_collector() -> int:
    from execution.background import spawn_public_worker

    return spawn_public_worker(
        [sys.executable, "-m", "research.collector", "run"], kind="collector"
    )


def collect_all_observations(runs: Path = RUNS, paper_path: Path | None = None):
    from research.model_evidence import observations as model_observations

    return observations(runs, paper_path) + model_observations()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["run", "status", "health", "ack"])
    parser.add_argument("--request-id")
    args = parser.parse_args()
    collector = Collector()
    if args.command == "health":
        from execution.runtime_store import RuntimeStore
        from execution.service import latest_history_path

        path = latest_history_path()
        runtime = RuntimeStore(path).snapshot() if path else None
        collector.check_health(runtime, now_ms=time.time_ns() // 1_000_000)
    if args.command == "ack":
        if not args.request_id:
            parser.error("ack requires --request-id")
        collector.acknowledge(args.request_id)
    if args.command != "run":
        print(canonical(collector.status()))
        return
    from execution.service import latest_history_path

    with exclusive_file(collector.path.with_suffix(".lock")):
        while collector.settings()["enabled"]:
            try:
                collector.tick(collect_all_observations(paper_path=latest_history_path()))
                from execution.runtime_store import RuntimeStore

                path = latest_history_path()
                collector.check_health(
                    RuntimeStore(path).snapshot() if path else None,
                    now_ms=time.time_ns() // 1_000_000,
                )
            except Exception as error:
                collector.update(
                    last_error=type(error).__name__, heartbeat_ms=time.time_ns() // 1_000_000
                )
                collector.request_review(
                    "COLLECTOR_INPUT_COULD_NOT_BE_VERIFIED", category="ENGINEERING_HELP"
                )
            time.sleep(30)


if __name__ == "__main__":
    main()
