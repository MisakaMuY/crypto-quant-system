"""给定时任务用的便宜检查：有没有写给某个 AI、还没处理的转达；自动轮次有没有超限。

定时任务每 30 分钟先跑这个（不调用大模型），没有新事项就直接结束（决策 0012）。
"""

from datetime import UTC, datetime, timedelta

from relay.board import Directive, Source, build_board
from relay.parse import detect_sender

AUTO_MARK = "（自动处理）"  # 定时任务发的评论第一行带这个标记，用来数自动轮次
AUTO_ROUND_LIMIT = 6  # Misaka 上次发言以后、24 小时内最多自动处理几轮，防止 AI 之间来回刷
WINDOW = timedelta(hours=24)


def pending_for(target: str, sources: list[Source], done: set[str]) -> list[Directive]:
    """写给 target、需要动作、还没标记处理过的条目；自己写给自己的状态备注不算。"""
    board = build_board(sources)
    return [d for d in board[target] if not d.is_noop and d.key not in done and d.sender != target]


def auto_rounds(agent: str, sources: list[Source], now: datetime | None = None) -> int:
    """Misaka 最近一次发言之后、最近 24 小时内，agent 的自动处理评论数。"""
    now = now or datetime.now(UTC)
    # An unsigned issue/PR body is not evidence of a new human comment.
    misaka = [
        s.time
        for s in sources
        if "#issuecomment-" in s.url and detect_sender(s.body) == "Misaka" and s.time <= now
    ]
    since = max([now - WINDOW, *misaka])
    return sum(
        1
        for s in sources
        if since < s.time <= now
        and detect_sender(s.body) == agent
        and AUTO_MARK in s.body.lstrip().splitlines()[0]
    )
