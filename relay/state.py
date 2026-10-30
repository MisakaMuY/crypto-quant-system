"""「已转达」记录，只保存在本机（config/relay_state.local.json，不提交）。

每条记录保存转达时间和当时的内容快照，这样即使发件人发了新一轮、旧条目从板上消失，
「转达历史」里仍然看得到。
"""

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from relay.board import Directive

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
    def __init__(self, path: Path = DEFAULT_PATH) -> None:
        self.path = path
        self._entries: dict[str, HistoryEntry] = {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, list):  # 旧格式：只有 key 列表
            self._entries = {k: HistoryEntry(k, "") for k in raw}
        elif isinstance(raw, dict):
            self._entries = {e["key"]: HistoryEntry(**e) for e in raw.get("entries", [])}

    @property
    def keys(self) -> set[str]:
        return set(self._entries)

    def mark(self, d: Directive, now: datetime | None = None) -> None:
        when = (now or datetime.now(UTC)).isoformat(timespec="seconds")
        self._entries[d.key] = HistoryEntry(d.key, when, d.target, d.sender, d.text, d.label, d.url)
        self._save()

    def unmark(self, key: str) -> None:
        self._entries.pop(key, None)
        self._save()

    def history(self) -> list[HistoryEntry]:
        """最近转达的排在前面。"""
        return sorted(self._entries.values(), key=lambda e: e.done_at, reverse=True)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 2, "entries": [asdict(e) for e in self.history()]}
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
