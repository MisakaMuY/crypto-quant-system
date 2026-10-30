from datetime import UTC, datetime

import pytest

from relay.board import Source, build_board, copy_text
from relay.github import RelayError, fetch_sources, repo_slug
from relay.parse import detect_sender, extract_items
from relay.state import DoneState

ROUND_1 = """【Codex】本轮完成了 X。

### 接下来该谁动
- → DeepSeek：审 PR #8 的字段（#8）
- → Claude：无需动作
- → Misaka：合并 PR #8
"""

ROUND_2 = """【Codex】第二轮。

### 接下来该谁动
- → DeepSeek：复审 PR #8 的增量
  重点看资金费符号
- → Misaka: 无需动作

### 附录
- → Claude：这一行在别的小节里，不算
"""


def _src(body: str, hour: int, url: str = "https://github.com/o/r/pull/8#c") -> Source:
    return Source(url, "PR #8", datetime(2026, 10, 30, hour, tzinfo=UTC), body)


def test_sender_detection():
    assert detect_sender("【Claude】你好") == "Claude"
    assert detect_sender("  【DeepSeek】x") == "DeepSeek"
    assert detect_sender("没有署名的是 Misaka") == "Misaka"


def test_extract_items_with_continuation_and_section_end():
    items = extract_items(ROUND_2)
    assert [(i.target, i.text) for i in items] == [
        ("DeepSeek", "复审 PR #8 的增量\n重点看资金费符号"),
        ("Misaka", "无需动作"),
    ]
    assert items[1].is_noop and not items[0].is_noop


def test_format_examples_inside_code_blocks_are_ignored():
    body = "【Claude】格式示例：\n```\n### 接下来该谁动\n- → Codex：示例\n```\n"
    assert extract_items(body) is None


def test_no_section_returns_none():
    assert extract_items("【Codex】只是普通评论") is None


def test_latest_round_per_sender_replaces_older():
    board = build_board([_src(ROUND_1, 9), _src(ROUND_2, 10)])
    assert [d.text for d in board["DeepSeek"]] == ["复审 PR #8 的增量\n重点看资金费符号"]
    assert board["Claude"] == []  # 第二轮没有给 Claude 的条目
    assert board["Misaka"][0].is_noop


def test_rounds_from_different_senders_are_kept_side_by_side():
    claude = "【Claude】完成\n\n### 接下来该谁动\n- → DeepSeek：看 PR #13\n"
    board = build_board([_src(ROUND_2, 10), _src(claude, 11, url="u2")])
    assert {d.sender for d in board["DeepSeek"]} == {"Codex", "Claude"}
    assert board["DeepSeek"][0].sender == "Claude"  # 新的排前面


def test_copy_text_skips_noop_and_done(tmp_path):
    board = build_board([_src(ROUND_1, 9)])
    state = DoneState(tmp_path / "s.json")
    text = copy_text("DeepSeek", board["DeepSeek"], state.keys)
    assert "审 PR #8 的字段" in text and "PR #8" in text

    state.mark(board["DeepSeek"][0])
    assert "没有需要你处理" in copy_text("DeepSeek", board["DeepSeek"], state.keys)
    assert "没有需要你处理" in copy_text("Claude", board["Claude"], state.keys)


def test_done_state_keeps_history_snapshot_and_time(tmp_path):
    path = tmp_path / "state.json"
    d1, d2 = build_board([_src(ROUND_1, 9)])["DeepSeek"] + build_board([_src(ROUND_1, 9)])["Misaka"]
    DoneState(path).mark(d1, now=datetime(2026, 10, 30, 1, tzinfo=UTC))
    DoneState(path).mark(d2, now=datetime(2026, 10, 30, 2, tzinfo=UTC))

    history = DoneState(path).history()
    assert [e.target for e in history] == ["Misaka", "DeepSeek"]  # 最近的在前
    assert history[1].text == d1.text and history[1].done_at.startswith("2026-10-30T01:00")

    state = DoneState(path)
    state.unmark(d1.key)
    assert DoneState(path).keys == {d2.key}


def test_old_key_list_format_is_migrated(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('["k1", "k2"]', encoding="utf-8")
    state = DoneState(path)
    assert state.keys == {"k1", "k2"}
    assert all(e.done_at == "" for e in state.history())


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/MisakaMuY/crypto-quant-system.git",
        "https://github.com/MisakaMuY/crypto-quant-system",
        "git@github.com:MisakaMuY/crypto-quant-system.git",
    ],
)
def test_repo_slug(url):
    assert repo_slug(url) == "MisakaMuY/crypto-quant-system"


def test_repo_slug_rejects_non_github():
    with pytest.raises(RelayError):
        repo_slug("https://gitlab.com/a/b.git")


def test_fetch_sources_maps_issues_prs_and_comments():
    issue_api = "https://api.github.com/repos/o/r/issues/5"
    pr_api = "https://api.github.com/repos/o/r/issues/8"
    responses = {
        "issues?": [
            {
                "url": issue_api,
                "number": 5,
                "html_url": "h5",
                "created_at": "2026-10-30T01:00:00Z",
                "body": "issue body",
            },
            {
                "url": pr_api,
                "number": 8,
                "pull_request": {},
                "html_url": "h8",
                "created_at": "2026-10-30T02:00:00Z",
                "body": None,
            },
        ],
        "comments?": [
            {
                "issue_url": pr_api,
                "html_url": "c1",
                "created_at": "2026-10-30T03:00:00Z",
                "body": ROUND_1,
            },
        ],
    }

    def fetch(url: str) -> list[dict]:
        return next(v for k, v in responses.items() if k in url)

    sources = fetch_sources(fetch, "o/r")
    assert [(s.label, s.url) for s in sources] == [("Issue #5", "h5"), ("PR #8", "c1")]
