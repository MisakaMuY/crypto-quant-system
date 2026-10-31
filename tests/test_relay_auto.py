from datetime import UTC, datetime, timedelta

from relay import auto
from relay.board import Source

NOW = datetime(2026, 10, 31, 2, 0, tzinfo=UTC)


def src(
    body: str, minutes_ago: int, url: str = "https://github.com/o/r/issues/23#issuecomment-"
) -> Source:
    return Source(f"{url}{minutes_ago}", "Issue #23", NOW - timedelta(minutes=minutes_ago), body)


def test_pending_skips_noop_done_and_self_notes():
    sources = [
        src("【DeepSeek】分析\n\n### 接下来该谁动\n- → Claude：实现 H1\n- → Codex：无需动作\n", 30),
        src("【Claude】说明\n\n### 接下来该谁动\n- → Claude：等意见\n- → DeepSeek：审 #39\n", 20),
    ]
    pending = auto.pending_for("Claude", sources, done=set())
    assert [d.text for d in pending] == ["实现 H1"]  # 自己写给自己的备注不算
    assert auto.pending_for("Claude", sources, done={pending[0].key}) == []
    assert [d.text for d in auto.pending_for("DeepSeek", sources, set())] == ["审 #39"]
    assert auto.pending_for("Codex", sources, set()) == []  # 无需动作


def test_auto_rounds_count_marked_comments_since_misaka_within_24h():
    mark = auto.AUTO_MARK
    sources = [
        src(f"【Claude】{mark}第一轮", 60 * 30),  # 超过 24 小时，不算
        src(f"【Claude】{mark}第二轮", 120),
        src("Misaka 说：继续", 90),  # Misaka 发言后重新计数
        src(f"【Claude】{mark}第三轮", 60),
        src("【Claude】手动处理的评论", 50),  # 没有自动标记，不算
        src(f"【DeepSeek】{mark}别人的", 40),
        src(f"【Claude】{mark}第四轮", 10),
    ]
    assert auto.auto_rounds("Claude", sources, NOW) == 2
    assert auto.auto_rounds("DeepSeek", sources, NOW) == 1


def test_unsigned_issue_body_does_not_reset_auto_count():
    sources = [
        src("【DeepSeek】（自动处理）review", 30),
        src("unsigned PR description", 5, "https://github.com/o/r/pull/"),
        src("future human", -10),
    ]
    assert auto.auto_rounds("DeepSeek", sources, NOW) == 1
