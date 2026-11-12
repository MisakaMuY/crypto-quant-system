"""Small click-to-open explanations, dismissed by clicking elsewhere."""

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QToolButton, QWidget, QWidgetAction


class InfoButton(QToolButton):
    def __init__(self, title: str, explanation: str, parent=None):
        super().__init__(parent)
        self.setText("i")
        self.setAccessibleName("说明：" + title)
        self.setToolTip("点击查看：" + title)
        self.setFixedSize(20, 20)
        self.setStyleSheet(
            "QToolButton {border:1px solid #888; border-radius:10px; font-weight:bold;}"
        )
        self.popup = QMenu(self)
        label = QLabel(title + "\n\n" + explanation)
        label.setWordWrap(True)
        label.setFixedWidth(360)
        label.setContentsMargins(14, 12, 14, 12)
        action = QWidgetAction(self.popup)
        action.setDefaultWidget(label)
        self.popup.addAction(action)
        self.clicked.connect(lambda: self.popup.popup(self.mapToGlobal(QPoint(0, self.height()))))


def explained(widget: QWidget, title: str, text: str) -> QWidget:
    wrapper = QWidget()
    layout = QHBoxLayout(wrapper)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(widget, 1)
    layout.addWidget(InfoButton(title, text))
    return wrapper
