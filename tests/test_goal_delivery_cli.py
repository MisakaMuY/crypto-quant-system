"""Native delivery records preserve user text and never check off broad goals."""

import pytest

from research.master_goal import GoalStore, main


def test_cli_delivery_is_idempotent_and_keeps_user_content(tmp_path, monkeypatch):
    import research.todos

    path = tmp_path / "todos.sqlite3"
    monkeypatch.setattr(research.todos, "DEFAULT_PATH", path)
    store = GoalStore(path)
    store.add("用户标题", "用户原说明", identity="specific-subtask")
    for _ in range(2):
        assert main(["deliver", "--id", "specific-subtask", "--evidence", "核验收据#152"]) == 0
    row = next(r for r in store.rows() if r["id"] == "specific-subtask")
    assert row["title"] == "用户标题" and row["detail"] == "用户原说明"
    assert row["progress"] == "已交付待确认" and row["completed_at"] is None
    events = [e for e in store.history() if e["todo_id"] == "specific-subtask"]
    assert [e["action"] for e in events].count("AGENT_DELIVERED") == 1
    assert not any(e["action"] in {"AGENT_COMPLETED", "USER_COMPLETED"} for e in events)


def test_delivery_preserves_already_checked_user_item(tmp_path, monkeypatch):
    import research.todos

    path = tmp_path / "todos.sqlite3"
    monkeypatch.setattr(research.todos, "DEFAULT_PATH", path)
    store = GoalStore(path)
    store.add("已确认", identity="specific-subtask")
    store.complete("specific-subtask", True)
    before = store.rows(completed=True)[0]
    assert main(["deliver", "--id", "specific-subtask", "--evidence", "补充资料"]) == 0
    after = next(r for r in store.rows(completed=True) if r["id"] == "specific-subtask")
    assert after == before


def test_delivery_requires_existing_task_and_nonempty_evidence(tmp_path, monkeypatch):
    import research.todos

    monkeypatch.setattr(research.todos, "DEFAULT_PATH", tmp_path / "todos.sqlite3")
    with pytest.raises(ValueError, match="事项不存在"):
        main(["deliver", "--id", "missing", "--evidence", "receipt"])
    with pytest.raises(SystemExit):
        main(["deliver", "--id", "missing"])


def test_standalone_delivery_does_not_expand_overall_goal(tmp_path, monkeypatch):
    import research.todos

    path = tmp_path / "todos.sqlite3"
    monkeypatch.setattr(research.todos, "DEFAULT_PATH", path)
    store = GoalStore(path)
    store.ensure_seed()
    before = store.members()
    assert main(["add", "--id", "subtask", "--title", "具体子交付", "--standalone"]) == 0
    assert main(["deliver", "--id", "subtask", "--evidence", "具体证据"]) == 0
    assert store.members() == before
    row = next(r for r in store.rows() if r["id"] == "subtask")
    assert row["progress"] == "已交付待确认" and row["completed_at"] is None
    with pytest.raises(SystemExit):
        main(["add", "--id", "invalid", "--title", "不明确"])
    with pytest.raises(SystemExit):
        main(["add", "--title", "冲突", "--standalone", "--category", "欧易模拟交易"])
