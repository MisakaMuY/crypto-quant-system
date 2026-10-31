import json
from urllib.parse import parse_qs, urlparse

import pytest
from PySide6.QtWidgets import QCheckBox

from app.pages.relay import HistoryDialog, RelayPage
from relay.board import build_board
from relay.github import RelayError, fetch_sources
from relay.state import DoneState
from tests.test_relay_claims import sources


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        {"bad": "data"},
        {"version": 3, "entries": []},
        {"version": 2, "entries": [{"key": "a", "done_at": 123}]},
        {"version": 2, "entries": [{"key": "a", "done_at": "bad"}]},
        {"version": 2, "entries": [{"key": "a", "done_at": "2026-10-31T12:00:00"}]},
    ],
)
def test_invalid_state_is_not_treated_as_empty_or_overwritten(tmp_path, raw):
    path = tmp_path / "done.json"
    original = json.dumps(raw)
    path.write_text(original)
    with pytest.raises(ValueError, match="损坏"):
        DoneState(path, strict=True)
    with pytest.raises(ValueError, match="损坏"):
        DoneState(path).mark(build_board(sources())["Codex"][0])
    assert path.read_text() == original


def test_stale_instances_preserve_other_writer_entries(tmp_path):
    path = tmp_path / "done.json"
    first, second = DoneState(path), DoneState(path)
    directive = build_board(sources())["Codex"][0]
    from dataclasses import replace

    other = replace(directive, text="另一个任务")
    first.mark(directive)
    second.mark(other)
    assert DoneState(path).keys == {directive.key, other.key}


def test_checkbox_failure_is_visible_and_rolled_back(qapp, tmp_path, monkeypatch):
    state = DoneState(tmp_path / "done.json")
    page = RelayPage(loader=sources, state=state)
    page.apply_sources(sources())
    column = page.columns["Codex"]
    checkbox = column.findChild(QCheckBox)

    def fail():
        raise OSError("test disk failure")

    monkeypatch.setattr(state, "_save", fail)
    checkbox.setChecked(True)
    assert not checkbox.isChecked() and not state.keys
    assert "保存失败" in column.state_error.text()


def test_history_undo_failure_keeps_saved_entry(qapp, tmp_path, monkeypatch):
    state = DoneState(tmp_path / "done.json")
    state.mark(build_board(sources())["Codex"][0])
    dialog = HistoryDialog(state)
    dialog.table.selectRow(0)

    def fail():
        raise OSError("test disk failure")

    monkeypatch.setattr(state, "_save", fail)
    dialog.undo_selected()
    assert state.keys and dialog.table.rowCount() == 1
    assert "取消失败" in dialog.state_error.text()


def test_more_than_three_comment_pages_are_read_and_overflow_is_explicit():
    def fetch(url):
        if "issues?" in url:
            return []
        page = int(parse_qs(urlparse(url).query)["page"][0])
        comment = {
            "issue_url": "https://api.github.com/repos/o/r/issues/1",
            "html_url": f"https://github.com/o/r/issues/1#issuecomment-{page}",
            "created_at": "2026-10-31T01:00:00Z",
            "body": "text",
        }
        return [comment] * (100 if page < 4 else 1)

    assert len(fetch_sources(fetch, "o/r")) == 301

    def never_ends(url):
        return [] if "issues?" in url else fetch(url.replace("page=10", "page=1")) * 100

    with pytest.raises(RelayError, match="上限"):
        fetch_sources(never_ends, "o/r")
