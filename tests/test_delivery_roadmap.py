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
