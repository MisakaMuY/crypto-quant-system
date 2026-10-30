"""把各来源（评论 / Issue / PR 正文）汇总成按收件人分栏的转达板。"""

import hashlib
from dataclasses import dataclass
from datetime import datetime

from relay.parse import AGENTS, detect_sender, extract_items


@dataclass(frozen=True)
class Source:
    """一段可能含转达小节的文字：一条评论，或一个 Issue / PR 的正文。"""

    url: str
    label: str  # 例如 "PR #3" / "Issue #5"
    time: datetime
    body: str


@dataclass(frozen=True)
class Directive:
    sender: str
    target: str
    text: str
    is_noop: bool
    url: str
    label: str
    time: datetime

    @property
    def key(self) -> str:
        """用于本机记录「已转达」；内容变了就视为新条目。"""
        digest = hashlib.sha1(self.text.encode()).hexdigest()[:12]
        return f"{self.url}|{self.sender}|{self.target}|{digest}"


def build_board(sources: list[Source]) -> dict[str, list[Directive]]:
    """每个发件人只取它最新一轮的转达（时间最晚、含转达小节的那段文字）。"""
    latest: dict[str, tuple[Source, list]] = {}
    for src in sorted(sources, key=lambda s: s.time):
        items = extract_items(src.body)
        if items is not None:
            latest[detect_sender(src.body)] = (src, items)

    board: dict[str, list[Directive]] = {name: [] for name in AGENTS}
    for sender, (src, items) in latest.items():
        for item in items:
            board[item.target].append(
                Directive(
                    sender, item.target, item.text, item.is_noop, src.url, src.label, src.time
                )
            )
    for directives in board.values():
        directives.sort(key=lambda d: d.time, reverse=True)
    return board


def copy_text(target: str, directives: list[Directive], done: set[str]) -> str:
    """「复制给 TA 的话」：只含尚未转达、需要动作的条目。"""
    pending = [d for d in directives if not d.is_noop and d.key not in done]
    if not pending:
        return f"{target}，目前没有需要你处理的转达。"
    lines = [f"{target}，请按 AGENTS.md 处理下面的转达（来自仓库评论）："]
    lines += [f"- 来自 {d.sender}：{d.text}（{d.label}：{d.url}）" for d in pending]
    return "\n".join(lines)
