"""One signed financial palette; missing/nonfinite is never a zero return."""

from decimal import Decimal, InvalidOperation

from PySide6.QtGui import QColor

POSITIVE = "#45d6a4"
NEGATIVE = "#ff7385"
NEUTRAL = "#a2aec1"


def number(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and not isinstance(value, bool) else None
    except (ValueError, InvalidOperation):
        return None


def color(value):
    value = number(value)
    return (
        POSITIVE
        if value is not None and value > 0
        else (NEGATIVE if value is not None and value < 0 else NEUTRAL)
    )


def signed(value, places=4):
    value = number(value)
    return f"{value:+.{places}f}" if value is not None else "—"


def paint_label(label, value):
    label.setStyleSheet(f"color: {color(value)};")


def paint_item(item, value):
    item.setForeground(QColor(color(value)))
