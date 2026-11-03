import pytest

from research.todos import TodoStore


def test_persistence_completion_history_and_reopen(tmp_path):
    store = TodoStore(tmp_path / "todos.sqlite3")
    identity = store.add("核验成本", "不要利用封存集", identity="cost")
    store.add("重复种子不覆盖用户内容", identity="cost")
    assert store.rows()[0]["title"] == "核验成本"
    store.complete(identity, True)
    store.complete(identity, True)
    reloaded = TodoStore(store.path)
    assert not reloaded.rows() and len(reloaded.rows(completed=True)) == 1
    assert len(reloaded.history()) == 2
    reloaded.complete(identity, False)
    assert len(reloaded.rows()) == 1 and not reloaded.rows(completed=True)
    assert len(reloaded.history()) == 3
    with pytest.raises(ValueError):
        store.add(" ")


def test_user_checks_then_refresh_hides_completed_and_history_remains(qapp, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt

    from app.pages.todos import TodoPage

    store = TodoStore(tmp_path / "todos.sqlite3")
    monkeypatch.setattr("app.pages.todos.TodoStore", lambda: store)
    page = TodoPage()
    page.title.setText("实现界面")
    page.add_task()
    assert page.table.rowCount() == 1
    page.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    assert page.table.rowCount() == 1
    page.refresh_pending()
    assert page.table.rowCount() == 0
    page.refresh_completed()
    assert page.table.rowCount() == 1
    page.show_history()
    assert "USER_COMPLETED" in page.history_text.toPlainText()
