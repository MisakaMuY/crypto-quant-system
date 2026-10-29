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
    assert "转达板" in titles
    assert window.stack.count() == len(PAGES)
    assert isinstance(window.stack.currentWidget(), ValidationPage)


def test_status_bar_shows_paper_mode(qapp):
    window = MainWindow()
    assert window.mode_label.text() == MODE_TEXT
    assert "模拟模式" in MODE_TEXT


def test_validation_not_runnable_until_strategy_exists(qapp):
    page = ValidationPage()
    assert not page.start_button.isEnabled()


def test_relay_page_renders_columns_without_network(qapp, tmp_path):
    from datetime import UTC, datetime

    from app.pages.relay import RelayPage
    from relay.board import Source
    from relay.state import DoneState

    body = "【Codex】x\n\n### 接下来该谁动\n- → DeepSeek：审 PR #8\n- → Claude：无需动作\n"
    source = Source("https://github.com/o/r/pull/8#c", "PR #8", datetime.now(UTC), body)

    def loader() -> list[Source]:
        raise AssertionError("测试不应访问网络")

    page = RelayPage(loader=loader, state=DoneState(tmp_path / "s.json"))
    page.apply_sources([source])

    assert list(page.columns) == ["DeepSeek", "Codex", "Claude", "Misaka"]
    assert page.columns["Misaka"].copy_button is None
    assert page.columns["DeepSeek"].count.text() == "待转达 1"
    assert "审 PR #8" in page.columns["DeepSeek"].copy_text()
    assert page.columns["Claude"].count.text() == "待转达 0"
