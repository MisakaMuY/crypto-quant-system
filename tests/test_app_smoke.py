from app.main_window import MODE_TEXT, MainWindow
from app.pages import PAGES
from app.pages.batch import BatchPage
from app.pages.validation import ValidationPage
from app.theme import apply_theme


def test_hidden_exchange_page_does_not_replace_current_runtime_status(qapp):
    window = MainWindow(start_page="okx_trading")
    exchange = window.stack.currentWidget()
    exchange.mode_changed.emit("欧易研究模拟运行中")
    assert window.mode_label.text() == "欧易研究模拟运行中"
    window.nav.setCurrentRow(0)
    exchange.mode_changed.emit("旧后台状态")
    assert window.mode_label.text() == "欧易研究模拟运行中"


def test_main_window_lists_registered_pages(qapp):
    apply_theme(qapp)
    window = MainWindow()

    titles = [window.nav.item(i).text() for i in range(window.nav.count())]
    assert titles == [spec.title for spec in PAGES]
    assert titles[0] == "历史回溯"  # 系统自己挑币和时间的清单放在第一页
    assert not {"转达板", "单点调试", "模拟自动交易"}.intersection(titles)
    assert window.stack.count() == len(PAGES)
    assert isinstance(window.stack.currentWidget(), BatchPage)


def test_start_page_option(qapp):
    from app.pages.okx_toolkit import ToolkitPage
    from app.pages.okx_trading import OkxTradingPage

    page = MainWindow(start_page="okx_trading").stack.currentWidget()
    assert isinstance(page, ToolkitPage)
    assert isinstance(page.automation, OkxTradingPage)
    assert page.nav.currentRow() == 0
    for legacy in ("relay", "validation", "auto_trading", "nope"):
        assert isinstance(MainWindow(start_page=legacy).stack.currentWidget(), BatchPage)


def test_account_read_controls_are_above_overview(qapp):
    from app.pages.okx_trading import OkxTradingPage
    page = OkxTradingPage()
    assert page.content_layout.itemAt(2).layout() is page.reads
    assert page.content_layout.indexOf(page.overview) > 2


def test_status_bar_shows_paper_mode(qapp):
    window = MainWindow()
    assert window.mode_label.text() == MODE_TEXT
    assert "模拟模式" in MODE_TEXT


def test_validation_page_is_ready_to_start(qapp, tmp_path):
    page = ValidationPage(runs_dir=tmp_path)
    assert page.start_button.isEnabled() and not page.cancel_button.isEnabled()
    assert page.summary is None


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


def test_relay_done_items_move_to_history_on_refresh(qapp, tmp_path):
    from datetime import UTC, datetime

    from app.pages.relay import HistoryDialog, RelayPage
    from relay.board import Source
    from relay.state import DoneState

    body = "【Codex】x\n\n### 接下来该谁动\n- → DeepSeek：审 PR #8\n- → DeepSeek：再看 PR #3\n"
    sources = [Source("https://github.com/o/r/pull/8#c", "PR #8", datetime.now(UTC), body)]
    state = DoneState(tmp_path / "s.json")
    page = RelayPage(loader=lambda: sources, state=state)
    page.apply_sources(sources)
    column = page.columns["DeepSeek"]

    first = next(d for d in column._directives if d.text == "审 PR #8")
    column.toggle(first, True)
    assert column.count.text() == "待转达 1"
    assert "审 PR #8" in column.visible_texts()  # 勾选后当场不消失

    page.apply_sources(sources)  # 相当于点「刷新」
    assert column.visible_texts() == ["再看 PR #3"]

    dialog = HistoryDialog(state, page)
    dialog.unmarked.connect(lambda: page.apply_sources(sources))
    assert dialog.table.rowCount() == 1 and dialog.table.item(0, 3).text() == "审 PR #8"

    dialog.table.selectRow(0)
    dialog.undo_selected()
    assert dialog.table.rowCount() == 0
    assert sorted(column.visible_texts()) == ["再看 PR #3", "审 PR #8"]  # 取消后回到栏里
