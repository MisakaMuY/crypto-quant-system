"""Accept an oversized typed amount and commit the ceiling, not the old value."""

from PySide6.QtCore import Signal
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import QDoubleSpinBox


class AmountInput(QDoubleSpinBox):
    capped = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setKeyboardTracking(False)

    def _number(self, text):
        clean = text.strip().removeprefix(self.prefix()).removesuffix(self.suffix()).strip()
        return self.locale().toDouble(clean)

    def validate(self, text, position):
        value, ok = self._number(text)
        if ok and value > self.maximum():
            return QValidator.State.Intermediate, text, position
        return super().validate(text, position)

    def fixup(self, text):
        value, ok = self._number(text)
        if ok and value > self.maximum():
            self.capped.emit(self.maximum())
            return self.prefix() + self.textFromValue(self.maximum()) + self.suffix()
        return super().fixup(text)
