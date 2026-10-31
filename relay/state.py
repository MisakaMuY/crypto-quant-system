"""「已转达」记录，只保存在本机（config/relay_state.local.json，不提交）。

每条记录保存转达时间和当时的内容快照，这样即使发件人发了新一轮、旧条目从板上消失，
「转达历史」里仍然看得到。
"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from relay.board import Directive
from relay.filelock import file_lock

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "relay_state.local.json"


@dataclass(frozen=True)
class HistoryEntry:
    key: str
    done_at: str  # ISO 8601，UTC；旧格式迁移来的记录为空字符串
    target: str = ""
    sender: str = ""
    text: str = ""
    label: str = ""
    url: str = ""


class DoneState:
    def __init__(self, path: Path = DEFAULT_PATH, *, strict: bool = False) -> None:
        self.path = path
        self._entries: dict[str, HistoryEntry] = {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if strict and path.exists():
                raise ValueError("转达完成记录损坏或无法读取") from None
            raw = None
        try:
            if isinstance(raw, list):  # 旧格式：只有 key 列表
                if not all(isinstance(k, str) for k in raw):
                    raise ValueError("invalid legacy keys")
                self._entries = {k: HistoryEntry(k, "") for k in raw}
            elif isinstance(raw, dict):
                if not isinstance(raw.get("entries", []), list):
                    raise ValueError("invalid entries")
                self._entries = {e["key"]: HistoryEntry(**e) for e in raw.get("entries", [])}
            elif raw is not None:
                raise ValueError("invalid state")
        except (TypeError, KeyError, ValueError):
            if strict:
                raise ValueError("转达完成记录格式损坏，未修改原文件") from None
            self._entries = {}

    @property
    def keys(self) -> set[str]:
        return set(self._entries)

    def mark(self, d: Directive, now: datetime | None = None) -> None:
        when = (now or datetime.now(UTC)).isoformat(timespec="seconds")
        with file_lock(self._lock_path()):
            self.reload()
            self._entries[d.key] = HistoryEntry(
                d.key, when, d.target, d.sender, d.text, d.label, d.url
            )
            self._save()

    def unmark(self, key: str) -> None:
        with file_lock(self._lock_path()):
            self.reload()
            self._entries.pop(key, None)
            self._save()

    def _lock_path(self) -> Path:
        return self.path.with_name(self.path.stem.replace(".local", "") + "_lock.local.json")

    def reload(self) -> None:
        self._entries = DoneState(self.path, strict=True)._entries

    def history(self) -> list[HistoryEntry]:
        """最近转达的排在前面。"""
        return sorted(self._entries.values(), key=lambda e: e.done_at, reverse=True)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 2, "entries": [asdict(e) for e in self.history()]}
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix="relay-state-",
                suffix=".tmp",
                delete=False,
            ) as file:
                tmp = Path(file.name)
                json.dump(payload, file, ensure_ascii=False, indent=1)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, self.path)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
