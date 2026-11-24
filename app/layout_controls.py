import re

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QAbstractItemView, QPlainTextEdit, QSplitter


class AppZoom(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.scale = 100
        self.base_style = app.styleSheet()
        self.base_font = app.font()

    def eventFilter(self, obj, event):
        if (
            event.type() == QEvent.Type.Wheel
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            delta = event.angleDelta().y()
            if delta:
                self.set_scale(self.scale + (10 if delta > 0 else -10))
            return True
        if (
            event.type() == QEvent.Type.KeyPress
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
            and event.key() == Qt.Key.Key_0
        ):
            self.set_scale(100)
            return True
        return False

    def update_base_style(self, style: str, scale: int | None = None) -> None:
        self.base_style = style
        self.set_scale(self.scale if scale is None else scale)

    def set_scale(self, value):
        self.scale = max(70, min(180, value))
        font = self.base_font
        from PySide6.QtGui import QFont

        font = QFont(font)
        if font.pointSizeF() > 0:
            font.setPointSizeF(self.base_font.pointSizeF() * self.scale / 100)
        if self.app.font() != font:
            self.app.setFont(font)
        self.app.setStyleSheet(
            re.sub(
                r"font-size:\s*(\d+)px",
                lambda m: f"font-size: {round(int(m[1]) * self.scale / 100)}px",
                self.base_style,
            )
        )


def install_zoom(app):
    if not hasattr(app, "_workspace_zoom"):
        app._workspace_zoom = AppZoom(app)
        app.installEventFilter(app._workspace_zoom)


def resizable_content(layout):
    """Only large content panes; never turn form fields/buttons into splitters."""
    from PySide6.QtWidgets import QBoxLayout

    if not isinstance(layout, QBoxLayout):
        return
    candidates = []
    for i in range(layout.count()):
        item = layout.itemAt(i)
        w = item.widget()
        if isinstance(w, (QAbstractItemView, QPlainTextEdit)):
            candidates.append((i, w))
    if len(candidates) < 2:
        return
    splitter = QSplitter(Qt.Orientation.Vertical)
    splitter.setChildrenCollapsible(False)
    splitter.setHandleWidth(8)
    for _, w in candidates:
        layout.removeWidget(w)
        w.setMaximumHeight(16777215)
        splitter.addWidget(w)
    layout.insertWidget(candidates[0][0], splitter, 1)
