from datetime import UTC, datetime, timedelta

import pytest

from relay.board import Source
from relay.channel import ChannelConfig, compose, load_channel_config, notify_text, thread

CFG = ChannelConfig(issue_number=23)
T0 = datetime(2026, 10, 30, 8, tzinfo=UTC)


def _c(url: str, minutes: int, body: str = "x", label: str = "Issue #23") -> Source:
    return Source(url, label, T0 + timedelta(minutes=minutes), body)


def test_compose_marks_recipients():
    assert compose(["DeepSeek", "Codex"], "  看一下  ") == "→ 收件人：DeepSeek、Codex\n\n看一下\n"


@pytest.mark.parametrize(("recipients", "text"), [([], "hi"), (["Codex"], "   ")])
def test_compose_rejects_empty(recipients, text):
    with pytest.raises(ValueError):
        compose(recipients, text)


def test_notify_text_contains_link():
    assert "https://x/1" in notify_text("https://x/1")


def test_thread_keeps_only_channel_comments_newest_first():
    sources = [
        _c("https://github.com/o/r/issues/23#issuecomment-1", 1),
        _c("https://github.com/o/r/issues/23", 0),  # Issue 正文，不算评论
        _c("https://github.com/o/r/pull/8#issuecomment-2", 2, label="PR #8"),
        _c("https://github.com/o/r/issues/23#issuecomment-3", 3),
    ]
    assert [s.url[-1] for s in thread(sources, CFG)] == ["3", "1"]


def test_config_file_in_repo_points_to_channel():
    assert load_channel_config().issue_number == 23


def test_panel_send_flow(qapp):
    from app.pages.channel_panel import ChannelPanel

    posted: list[tuple[int, str]] = []

    def poster(issue: int, body: str) -> str:
        posted.append((issue, body))
        return "https://github.com/o/r/issues/23#issuecomment-9"

    panel = ChannelPanel(CFG, poster=poster, confirm=lambda *_: True, runner=lambda fn: fn())
    events: list[bool] = []
    panel.posted.connect(lambda: events.append(True))

    panel.send()  # 没选收件人
    assert posted == [] and "收件人" in panel.status.text()

    panel.recipients["Codex"].setChecked(True)
    panel.editor.setPlainText("去看 PR #8")
    panel.send()
    assert posted == [(23, "→ 收件人：Codex\n\n去看 PR #8\n")]
    assert events == [True]
    assert panel.editor.toPlainText() == ""
    assert "issuecomment-9" in qapp.clipboard().text()
    assert "Codex" in panel.status.text()


def test_panel_cancel_does_not_post(qapp):
    from app.pages.channel_panel import ChannelPanel

    posted: list = []
    panel = ChannelPanel(
        CFG,
        poster=lambda *a: posted.append(a) or "u",
        confirm=lambda *_: False,
        runner=lambda fn: fn(),
    )
    panel.recipients["DeepSeek"].setChecked(True)
    panel.editor.setPlainText("hi")
    panel.send()
    assert posted == [] and panel.editor.toPlainText() == "hi"


def test_panel_failure_is_shown(qapp):
    from app.pages.channel_panel import ChannelPanel

    def poster(issue: int, body: str) -> str:
        raise RuntimeError("网络断了")

    panel = ChannelPanel(CFG, poster=poster, confirm=lambda *_: True, runner=lambda fn: fn())
    panel.recipients["Claude"].setChecked(True)
    panel.editor.setPlainText("hi")
    panel.send()
    assert "网络断了" in panel.status.text() and panel.send_button.isEnabled()
    assert panel.editor.toPlainText() == "hi"  # 失败时保留草稿


def test_panel_shows_thread(qapp):
    from app.pages.channel_panel import ChannelPanel

    panel = ChannelPanel(CFG, poster=lambda *a: "u")
    panel.show_thread([_c("https://github.com/o/r/issues/23#issuecomment-1", 1, "【Codex】好的")])
    assert panel.comment_count() == 1
