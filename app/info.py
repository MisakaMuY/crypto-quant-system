"""Hover & click-to-open explanations (with examples), dismissed by clicking elsewhere."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolButton,
    QWidget,
    QWidgetAction,
)

from app.theme import get_theme_tokens


class InfoButton(QToolButton):
    def __init__(self, title: str, explanation: str, parent=None):
        super().__init__(parent)
        self._title = title
        self._explanation = explanation
        self.setObjectName("InfoCircleBtn")
        self.setText("i")
        self.setAccessibleName("说明：" + title)
        self.setToolTip(f"【{title}】\n{explanation}")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(18, 18)

        self.popup = QMenu(self)
        self.popup.setObjectName("InfoPopupMenu")
        self._popup_label = QLabel(f"【{title}】\n\n{explanation}")
        self._popup_label.setWordWrap(True)
        self._popup_label.setFixedWidth(380)
        self._popup_label.setContentsMargins(14, 12, 14, 12)
        action = QWidgetAction(self.popup)
        action.setDefaultWidget(self._popup_label)
        self.popup.addAction(action)
        self.clicked.connect(self._open_popup)

    def _open_popup(self) -> None:
        t = get_theme_tokens()
        self.popup.setStyleSheet(
            f"QMenu#InfoPopupMenu {{ background: {t['popup']}; color: {t['text']}; "
            f"border: 1px solid {t['border_strong']}; border-radius: 8px; padding: 2px; }}"
        )
        self._popup_label.setStyleSheet(
            f"background: transparent; color: {t['text']}; font-size: 12px; line-height: 1.45;"
        )
        self.popup.popup(self.mapToGlobal(QPoint(0, self.height() + 4)))


def explained(widget: QWidget, title: str, text: str) -> QWidget:
    wrapper = QWidget()
    wrapper.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    pol = widget.sizePolicy()
    if pol.horizontalPolicy() == QSizePolicy.Policy.Preferred:
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, pol.verticalPolicy())
    wrapper.setSizePolicy(widget.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Preferred)
    if not widget.toolTip():
        widget.setToolTip(f"【{title}】\n{text}")
    layout = QHBoxLayout(wrapper)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    layout.addWidget(widget, 1)
    layout.addWidget(InfoButton(title, text), 0, Qt.AlignmentFlag.AlignVCenter)
    return wrapper
