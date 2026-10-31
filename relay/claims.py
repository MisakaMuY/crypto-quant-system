"""Local expiring claims: completion is recorded only after work succeeds."""

import json
import os
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from relay.auto import pending_for
from relay.board import Directive, Source
from relay.filelock import file_lock
from relay.state import DEFAULT_PATH, DoneState

CLAIM_PATH = DEFAULT_PATH.with_name("relay_claims.local.json")
LOCK_PATH = DEFAULT_PATH.with_name("relay_claim_lock.local.json")
LEASE = timedelta(minutes=90)


class ClaimError(Exception):
    """A claim cannot be safely acquired or completed."""


@contextmanager
def claim_lock(path: Path):
    try:
        with file_lock(path):
            yield
    except OSError as error:
        raise ClaimError("转达记录正在写入，请稍后重试") from error


def _read(path: Path):
    if not path.exists():
        return {"version": 1, "claims": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if set(payload) != {"version", "claims"} or payload["version"] != 1:
            raise ValueError("invalid claim format")
        if not isinstance(payload["claims"], dict):
            raise ValueError("invalid claims")
        for claim in payload["claims"].values():
            if not isinstance(claim, dict) or set(claim) != {"target", "expires_at", "items"}:
                raise ValueError("invalid claim envelope")
            expires = datetime.fromisoformat(claim["expires_at"])
            if expires.tzinfo is None or not isinstance(claim["items"], list):
                raise ValueError("invalid claim")
            if any(
                not isinstance(item, dict)
                or set(item) != {"key", "directive"}
                or not isinstance(item["key"], str)
                or not isinstance(item["directive"], dict)
                for item in claim["items"]
            ):
                raise ValueError("invalid claim item")
        return payload
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ClaimError("领取记录损坏或无法读取，未修改原文件") from error


def _write(path: Path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix="relay-",
            suffix=".tmp",
            delete=False,
        ) as file:
            tmp = Path(file.name)
            json.dump(payload, file, ensure_ascii=False, indent=1)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


class ClaimStore:
    def __init__(
        self, path: Path = CLAIM_PATH, done_path: Path = DEFAULT_PATH, lock_path: Path = LOCK_PATH
    ):
        self.path, self.done_path, self.lock_path = path, done_path, lock_path

    def reserve(self, target: str, sources: list[Source], now: datetime | None = None):
        now = now or datetime.now(UTC)
        with claim_lock(self.lock_path):
            payload = _read(self.path)
            claims = payload["claims"]
            expired = [
                key
                for key, value in claims.items()
                if datetime.fromisoformat(value["expires_at"]) <= now
            ]
            for key in expired:
                del claims[key]
            active = {item["key"] for claim in claims.values() for item in claim["items"]}
            pending = [
                d
                for d in pending_for(target, sources, DoneState(self.done_path, strict=True).keys)
                if d.key not in active
            ]
            if not pending:
                if expired:
                    _write(self.path, payload)
                return None, []
            claim_id = uuid.uuid4().hex
            items = []
            for d in pending:
                data = asdict(d)
                data["time"] = d.time.isoformat()
                items.append({"key": d.key, "directive": data})
            claims[claim_id] = {
                "target": target,
                "expires_at": (now + LEASE).isoformat(),
                "items": items,
            }
            _write(self.path, payload)
            return claim_id, pending

    def finish(self, claim_id: str, *, success: bool, now: datetime | None = None):
        now = now or datetime.now(UTC)
        with claim_lock(self.lock_path):
            payload = _read(self.path)
            claim = payload["claims"].get(claim_id)
            if claim is None or datetime.fromisoformat(claim["expires_at"]) <= now:
                raise ClaimError("领取不存在或已过期，请重新领取")
            if success:
                directives = []
                for item in claim["items"]:
                    values = dict(item["directive"])
                    values["time"] = datetime.fromisoformat(values["time"])
                    directive = Directive(**values)
                    if directive.key != item["key"] or directive.target != claim["target"]:
                        raise ClaimError("领取内容不匹配，未确认完成")
                    directives.append(directive)
                state = DoneState(self.done_path, strict=True)
                for directive in directives:
                    state.mark(directive, now)
            del payload["claims"][claim_id]
            _write(self.path, payload)
            return len(claim["items"])

    def renew(self, claim_id: str, now: datetime | None = None):
        now = now or datetime.now(UTC)
        with claim_lock(self.lock_path):
            payload = _read(self.path)
            claim = payload["claims"].get(claim_id)
            if claim is None or datetime.fromisoformat(claim["expires_at"]) <= now:
                raise ClaimError("领取不存在或已过期，请重新领取")
            claim["expires_at"] = (now + LEASE).isoformat()
            _write(self.path, payload)
            return claim["expires_at"]
