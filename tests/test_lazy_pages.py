import pytest
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget

import app.main_window as main
from app.pages import PageSpec


@pytest.fixture
def setup_pages(monkeypatch):
    qt = QApplication.instance() or QApplication([])
    calls = []

    def factory(index):
        def create():
            calls.append(index)
            page = QWidget()
            page.input = QLineEdit(page)
            return page

        return create

    monkeypatch.setattr(
        main, "PAGES", tuple(PageSpec(str(i), str(i), factory(i)) for i in range(4))
    )
    return qt, calls


def test_only_initial_page_is_built_and_visits_preserve_input(setup_pages):
    qt, calls = setup_pages
    window = main.MainWindow(start_page="2", lazy_pages=True)
    assert calls == [2] and window.stack.count() == 4
    window.nav.setCurrentRow(1)
    assert window.stack.widget(1).objectName() == "DeferredPage"
    qt.processEvents()
    page = window.stack.widget(1)
    page.input.setText("未提交草稿")
    window.nav.setCurrentRow(2)
    window.nav.setCurrentRow(1)
    qt.processEvents()
    assert calls == [2, 1]
    assert window.stack.widget(1) is page and page.input.text() == "未提交草稿"
    window.tray.exiting = True
    window.close()


def test_queued_visits_do_not_change_current_navigation(setup_pages):
    qt, calls = setup_pages
    window = main.MainWindow(lazy_pages=True)
    window.nav.setCurrentRow(1)
    window.nav.setCurrentRow(3)
    qt.processEvents()
    assert window.stack.currentIndex() == window.nav.currentRow() == 3
    assert calls.count(1) == calls.count(3) == 1
    window.tray.exiting = True
    window.close()


def test_eager_diagnostic_compatibility(setup_pages):
    _, calls = setup_pages
    window = main.MainWindow()
    assert calls == [0, 1, 2, 3]
    window.tray.exiting = True
    window.close()
