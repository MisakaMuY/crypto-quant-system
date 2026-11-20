from PySide6.QtCore import Qt

from app.main_window import MainWindow


def test_own_pages_expand_below_their_group_and_official_remains_separate(qapp):
    window = MainWindow(lazy_pages=True)
    assert window.nav.currentRow() == window.official_index
    assert not window.legacy_group.isChecked()
    assert window.nav.isHidden()
    window.legacy_group.click()
    assert window.legacy_group.isChecked() and not window.nav.isHidden()
    assert window.legacy_group.arrowType() == Qt.ArrowType.DownArrow
    window.nav.setCurrentRow(2)
    qapp.processEvents()
    selected = window.stack.currentWidget()
    window.legacy_group.click()
    assert window.stack.currentWidget() is selected
    window.legacy_group.click()
    assert window.stack.currentWidget() is selected
    window.tray.exiting = True
    window.close()


def test_sidebar_toggle_keeps_page_and_group_state(qapp):
    window = MainWindow(start_page="todos", lazy_pages=True)
    page = window.stack.currentWidget()
    assert window.legacy_group.isChecked()
    window.sidebar_toggle.click()
    assert window.sidebar_collapsed and window.sidebar.maximumWidth() == 58
    assert window.nav.isHidden() and window.sidebar_toggle.accessibleName() == "展开侧边栏"
    window.sidebar_toggle.click()
    assert not window.sidebar_collapsed and not window.nav.isHidden()
    assert window.stack.currentWidget() is page
    window.tray.exiting = True
    window.close()
