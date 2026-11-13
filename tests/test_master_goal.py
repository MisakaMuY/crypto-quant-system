from research.master_goal import TASKS, GoalStore


def test_seed_keeps_user_text_reopen_and_evidence_history(tmp_path):
    store = GoalStore(tmp_path / "todo.sqlite3")
    store.add("原事项", "保留文字", identity="old")
    store.ensure_seed()
    assert len(store.members()) == len(TASKS) == 25
    done = store.rows(completed=True)
    assert len(done) == 7
    store.complete(done[0]["id"], False)
    store.ensure_seed()
    assert len(store.rows(completed=True)) == 6
    assert next(r for r in store.rows() if r["id"] == "old")["detail"] == "保留文字"
    store.save_expanded("goal1", False)
    assert GoalStore(store.path).expanded("goal1", True) is False
    assert any(e["action"] == "AGENT_COMPLETED" for e in store.history())


def test_goal_tree_group_check_and_reload(qapp, tmp_path):
    from PySide6.QtCore import Qt

    from app.goal_tree import GoalTree

    store = GoalStore(tmp_path / "todo.sqlite3")
    store.ensure_seed()
    tree = GoalTree(store)
    root = tree.topLevelItem(0)
    assert root.childCount() == 8
    assert "7/25" in root.text(0)
    group = root.child(0)
    group.setExpanded(True)
    leaf = group.child(4)
    leaf.setCheckState(0, Qt.CheckState.Checked)
    qapp.processEvents()
    assert "8/25" in tree.topLevelItem(0).text(0)
    reloaded = GoalTree(GoalStore(store.path))
    assert reloaded.topLevelItem(0).child(0).isExpanded()


def test_cli_add_and_complete_preserves_completion_evidence(tmp_path, monkeypatch):
    import research.todos
    from research.master_goal import CATEGORIES, main

    path = tmp_path / "todo.sqlite3"
    monkeypatch.setattr(research.todos, "DEFAULT_PATH", path)
    assert (
        main(["add", "--id", "new", "--title", "New requirement", "--category", CATEGORIES[0]]) == 0
    )
    assert main(["complete", "--id", "new", "--evidence", "Verified receipt"]) == 0
    store = GoalStore(path)
    assert store.members()["new"] == CATEGORIES[0]
    assert any(r["id"] == "new" for r in store.rows(completed=True))
