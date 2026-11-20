"""Lightweight smooth rotating arc spinner widget for async loading feedback."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget


class SpinnerWidget(QWidget):
    """Smooth anti-aliased rotating arc spinner; automatically pauses timer when hidden."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        size: int = 18,
        color: str = "#45d6b8",
        track_color: str = "#2d323b",
        line_width: float = 2.4,
    ) -> None:
        super().__init__(parent)
        self._angle = 0
        self._color = QColor(color)
        self._track = QColor(track_color)
        self._line_width = line_width
        self._active = False
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setStyleSheet("background: transparent;")

        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30 fps, very light CPU
        self._timer.timeout.connect(self._advance)

    def start(self) -> None:
        self._active = True
        self.setVisible(True)
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def stop(self, *, hide: bool = True) -> None:
        self._active = False
        self._timer.stop()
        if hide:
            self.setVisible(False)
        else:
            self.update()

    def is_spinning(self) -> bool:
        return self._active

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._active and not self._timer.isActive():
            self._timer.start()

    def _advance(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        m = self._line_width + 1.0
        rect = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)
        p.setPen(QPen(self._track, self._line_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, 0, 360 * 16)
        p.setPen(QPen(self._color, self._line_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, -self._angle * 16, -110 * 16)
