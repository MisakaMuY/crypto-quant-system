from app.main_window import MODE_TEXT, MainWindow
from app.pages import PAGES
from app.pages.validation import ValidationPage
from app.theme import apply_theme


def test_main_window_lists_registered_pages(qapp):
    apply_theme(qapp)
    window = MainWindow()

    titles = [window.nav.item(i).text() for i in range(window.nav.count())]
    assert titles == [spec.title for spec in PAGES]
    assert titles[0] == "历史回溯验证"
    assert window.stack.count() == len(PAGES)
    assert isinstance(window.stack.currentWidget(), ValidationPage)


def test_status_bar_shows_paper_mode(qapp):
    window = MainWindow()
    assert window.mode_label.text() == MODE_TEXT
    assert "模拟模式" in MODE_TEXT


def test_validation_not_runnable_until_strategy_exists(qapp):
    page = ValidationPage()
    assert not page.start_button.isEnabled()
