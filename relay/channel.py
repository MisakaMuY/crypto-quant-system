"""沟通区：GitHub 上一个置顶 Issue，Misaka 和各 AI 固定在这里发评论、看评论。"""

from dataclasses import dataclass
from pathlib import Path

import yaml

from relay.board import Source

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "relay.yaml"
RECIPIENTS = ("DeepSeek", "Codex", "Claude")


@dataclass(frozen=True)
class ChannelConfig:
    issue_number: int

    @property
    def label(self) -> str:
        return f"Issue #{self.issue_number}"


def load_channel_config(path: Path = CONFIG_PATH) -> ChannelConfig:
    with path.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return ChannelConfig(issue_number=int(raw["channel_issue"]))


def compose(recipients: list[str], text: str) -> str:
    """发到沟通区的评论正文：开头标明收件人。"""
    if not recipients:
        raise ValueError("至少选择一个收件人")
    if not text.strip():
        raise ValueError("评论内容不能为空")
    return f"→ 收件人：{'、'.join(recipients)}\n\n{text.strip()}\n"


def notify_text(comment_url: str) -> str:
    """发送成功后复制到剪贴板、粘贴给各 AI 的一句话。"""
    return f"我在沟通区发了新评论，去看一下写给你的部分，并按 AGENTS.md 在沟通区回复：{comment_url}"


def thread(sources: list[Source], config: ChannelConfig, limit: int = 50) -> list[Source]:
    """沟通区里最近的评论，新的在前（不含 Issue 正文本身）。"""
    comments = [s for s in sources if s.label == config.label and "#issuecomment-" in s.url]
    return sorted(comments, key=lambda s: s.time, reverse=True)[:limit]
