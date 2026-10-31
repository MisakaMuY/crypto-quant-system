"""解析评论里的署名和「接下来该谁动」小节（格式见 AGENTS.md 第 5 节）。"""

import re
from dataclasses import dataclass

AGENTS = ("DeepSeek", "Codex", "Claude", "Misaka")
AI_SENDERS = ("Claude", "Codex", "DeepSeek")

_SECTION = re.compile(r"^#{1,6}\s*接下来该谁动")
_HEADING = re.compile(r"^#{1,6}\s")
_ITEM = re.compile(r"^\s*[-*]\s*→\s*(DeepSeek|Codex|Claude|Misaka)\s*[：:]\s*(.*)$", re.IGNORECASE)
_NOOP = re.compile(r"^(无需动作|无|无待办|暂无)(?:[（(][^）)]*[）)])?[。.！!]?$")


@dataclass(frozen=True)
class Item:
    target: str
    text: str

    @property
    def is_noop(self) -> bool:
        return bool(_NOOP.match(self.text.strip()))


def detect_sender(body: str) -> str:
    """AI 的评论以【名字】开头；没有署名的视为 Misaka 本人。"""
    head = body.lstrip()
    for name in AI_SENDERS:
        if head.startswith(f"【{name}】"):
            return name
    return "Misaka"


def _canonical(name: str) -> str:
    return next(a for a in AGENTS if a.lower() == name.lower())


def _drop_code_blocks(lines: list[str]) -> list[str]:
    """代码块里的是格式示例（例如 AGENTS.md 或 Issue 里的说明），不是真的转达。"""
    kept, in_code = [], False
    for line in lines:
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if not in_code:
            kept.append(line)
    return kept


def extract_items(body: str) -> list[Item] | None:
    """返回小节里的转达条目；没有「接下来该谁动」小节时返回 None（区别于"有小节但为空"）。"""
    lines = _drop_code_blocks(body.splitlines())
    start = next((i for i, line in enumerate(lines) if _SECTION.match(line.strip())), None)
    if start is None:
        return None

    items: list[Item] = []
    for line in lines[start + 1 :]:
        if _HEADING.match(line.strip()):
            break
        match = _ITEM.match(line)
        if match:
            items.append(Item(_canonical(match.group(1)), match.group(2).strip()))
        elif items and line.startswith((" ", "\t")) and line.strip():
            # 缩进的续行并入上一条
            last = items[-1]
            items[-1] = Item(last.target, f"{last.text}\n{line.strip()}")
    return items
