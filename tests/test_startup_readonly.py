import sqlite3
from hashlib import sha256

import pytest
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QPushButton

from app.main_window import MainWindow
from app.pages import PageSpec
from execution.history import DemoHistory
from research.collector import Collector


def test_existing_stores_open_readonly_without_changing_bytes(tmp_path, monkeypatch):
    collector = Collector(tmp_path / "collection")
    history = DemoHistory(tmp_path / "history.sqlite3")
    paths = [collector.path, history.path]
    before = [sha256(p.read_bytes()).hexdigest() for p in paths]
    connect = sqlite3.connect

    def readonly(path, *args, **kwargs):
        return connect(path.resolve().as_uri() + "?mode=ro", uri=True)

    monkeypatch.setattr(sqlite3, "connect", readonly)
    assert Collector(collector.folder).settings()["enabled"] is False
    DemoHistory(history.path)
    with pytest.raises(sqlite3.OperationalError):
        Collector(collector.folder).update(enabled=True)
    assert [sha256(p.read_bytes()).hexdigest() for p in paths] == before


def test_page_storage_failure_keeps_shell_and_can_retry(qapp, monkeypatch):
    fail = [True]

    def factory():
        if fail[0]:
            raise sqlite3.OperationalError("attempt to write a readonly database")
        return QLabel("recovered")

    monkeypatch.setattr(
        "app.main_window.PAGES",
        (
            PageSpec("broken", "故障页", factory),
            PageSpec("good", "正常页", lambda: QLabel("healthy")),
        ),
    )
    window = MainWindow(start_page="broken")
    page = window.stack.widget(0)
    assert window.stack.count() == 2
    assert "readonly database" in page.findChild(QPlainTextEdit).toPlainText()
    assert window.stack.widget(1).text() == "healthy"
    fail[0] = False
    page.findChild(QPushButton).click()
    assert window.stack.count() == 2
    assert window.stack.currentWidget().text() == "recovered"


def test_programming_errors_are_not_silently_hidden(qapp, monkeypatch):
    def bug():
        raise TypeError("unexpected bug")

    monkeypatch.setattr("app.main_window.PAGES", (PageSpec("bug", "bug", bug),))
    with pytest.raises(TypeError, match="unexpected bug"):
        MainWindow()
