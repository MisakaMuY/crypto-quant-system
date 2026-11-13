from research.delivery_roadmap import load_plan, progress
from research.master_goal import GoalStore


def test_roadmap_seed_preserves_reopened_state_and_dynamic_scope(tmp_path):
    store = GoalStore(tmp_path / "todo.sqlite3")
    store.ensure_seed()
    store.ensure_roadmap()
    data = progress(store)
    assert len(data["stages"]) == 8
    assert data["total"] == len(store.members())
    assert data["done"] == 7
    assert data["total"] > 25
    assert data["next"]["owner"] == "Codex"
    assert all(
        t["owner"] == "DeepSeek"
        for s in load_plan()["stages"]
        if s["id"] == "G"
        for t in s["tasks"]
    )
    store.complete("goal1:short-history", False)
    store.ensure_seed()
    store.ensure_roadmap()
    assert progress(store)["done"] == 6
    store.add("新增", identity="extra")
    store.attach("extra", "界面与工程")
    assert progress(store)["total"] == data["total"] + 1


def test_right_panel_counts_track_checkboxes(qapp, tmp_path):
    from unittest.mock import patch

    import app.pages.todos as todos
    from app.pages.todos import TodoPage
    from research.todos import TodoStore

    store = TodoStore(tmp_path / "todo.sqlite3")
    with patch.object(todos, "TodoStore", lambda: store):
        page = TodoPage()
    assert page.goal_split.count() == 2
    before = page.roadmap.bar.value()
    store.complete("goal1:short-history", False)
    page.reload()
    assert page.roadmap.bar.value() <= before
    assert page.roadmap.tree.topLevelItemCount() == 8


def test_zoom_bounds_and_content_splitters(qapp):
    from PySide6.QtWidgets import QPlainTextEdit, QSplitter, QVBoxLayout, QWidget

    from app.layout_controls import install_zoom, resizable_content

    install_zoom(qapp)
    zoom = qapp._workspace_zoom
    zoom.set_scale(900)
    assert zoom.scale == 180
    zoom.set_scale(1)
    assert zoom.scale == 70
    zoom.set_scale(100)
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.addWidget(QPlainTextEdit())
    layout.addWidget(QPlainTextEdit())
    resizable_content(layout)
    split = layout.itemAt(0).widget()
    assert isinstance(split, QSplitter) and split.count() == 2


def test_control_wheel_zooms_without_changing_plain_scroll(qapp):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QWidget

    from app.layout_controls import install_zoom

    install_zoom(qapp)
    zoom = qapp._workspace_zoom
    zoom.set_scale(100)

    target = QWidget()
    event = QWheelEvent(
        QPointF(1, 1),
        QPointF(1, 1),
        QPoint(),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.ControlModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    qapp.sendEvent(target, event)
    assert zoom.scale == 110
    zoom.set_scale(100)


def test_main_sequence_and_actual_runtime_prerequisite(tmp_path):
    store = GoalStore(tmp_path / "todo.sqlite3")
    store.ensure_seed()
    store.ensure_roadmap()
    stages = {s["id"]: s for s in load_plan()["stages"]}
    assert stages["B"]["depends_on"] == []
    assert stages["B"]["requires_tasks"] == ["goal1:runtime-baseline"]
    assert "G" not in stages["H"]["depends_on"]
    for stage in stages.values():
        for task in stage["tasks"]:
            if stage["id"] != "G":
                store.complete(task["id"], True)
    # Independent engineering reports must not prevent the Codex close-out work.
    store.complete("goal1:final", False)
    data = progress(store)
    assert [s["id"] for s in data["stages"]] == ["A", "B", "C", "D", "E", "F", "H", "G"]
    assert data["next"]["id"] == "goal1:final"


def test_scrollbars_keep_todo_sections_accessible_in_short_window(qapp, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt

    import app.pages.todos as todos
    from research.todos import TodoStore

    store = TodoStore(tmp_path / "todo.sqlite3")
    monkeypatch.setattr(todos, "TodoStore", lambda: store)
    page = todos.TodoPage()
    page.resize(1000, 600)
    page.show()
    qapp.processEvents()
    assert page.scroll_area.verticalScrollBar().maximum() > 0
    assert page.table.height() >= 230
    assert page.roadmap.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn
    assert page.roadmap.tree.height() >= 320
    assert page.roadmap.tree.topLevelItem(0).text(0).startswith("1. A")
    assert page.roadmap.tree.topLevelItem(7).text(0).startswith("独立协作")
    page.scroll_area.verticalScrollBar().setValue(page.scroll_area.verticalScrollBar().maximum())
    qapp.processEvents()
    assert page.table.mapTo(page.scroll_area.viewport(), page.table.rect().center()).y() < 600


def test_trading_headers_travel_with_their_tables(qapp, tmp_path):
    from PySide6.QtWidgets import QLabel

    from app.pages.auto_trading import AutoTradingPage

    page = AutoTradingPage(tmp_path / "history.sqlite3")
    page.resize(1100, 700)
    page.show()
    page.data_split.setSizes([180, 300, 180])
    qapp.processEvents()
    for key, table, heading in (
        ("positions", page.positions, "程序跟踪的持仓"),
        ("candidates", page.candidates, "候选合约与策略判断"),
        ("history", page.table, "运行事件记录（含未交易的判断）"),
    ):
        panel = page.table_panels[key]
        assert table.parentWidget() == panel and table.height() >= 110
        label = next(x for x in panel.findChildren(QLabel) if x.text() == heading)
        assert label.y() + label.height() <= table.y()
    assert page.scroll_area.verticalScrollBar().maximum() > 0
