"""「已转达」勾选状态，只保存在本机（config/relay_state.local.json，不提交）。"""

import json
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "relay_state.local.json"


class DoneState:
    def __init__(self, path: Path = DEFAULT_PATH) -> None:
        self.path = path
        try:
            self.keys: set[str] = set(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            self.keys = set()

    def set_done(self, key: str, done: bool) -> None:
        if done:
            self.keys.add(key)
        else:
            self.keys.discard(key)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(sorted(self.keys), ensure_ascii=False, indent=0), encoding="utf-8"
        )
