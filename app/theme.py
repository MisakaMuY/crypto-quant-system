"""黑白主题：所有颜色集中在这里，页面代码只用 objectName。"""

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

COLORS = {
    "bg": "#0a0a0a",
    "sidebar": "#111111",
    "card": "#141414",
    "border": "#2a2a2a",
    "text": "#f2f2f2",
    "muted": "#8c8c8c",
    "accent": "#f2f2f2",
    "accent_soft": "rgba(255, 255, 255, 0.08)",
}

STYLESHEET = """
QWidget {{
    background: {bg};
    color: {text};
}}
#Sidebar {{
    background: {sidebar};
    border-right: 1px solid {border};
}}
#Sidebar QLabel, #Nav {{
    background: transparent;
}}
#Brand {{
    font-size: 22px;
    font-weight: 600;
}}
#BrandSub {{
    color: {muted};
}}
#Nav {{
    border: none;
    outline: none;
}}
#Nav::item {{
    padding: 10px 12px;
    margin: 2px 0;
    border-radius: 8px;
    color: {muted};
}}
#Nav::item:hover {{
    background: rgba(255, 255, 255, 0.04);
    color: {text};
}}
#Nav::item:selected {{
    background: {accent_soft};
    color: {text};
}}
#PageTitle {{
    font-size: 24px;
    font-weight: 600;
}}
#PageDesc, #CardBody {{
    color: {muted};
}}
#Card {{
    background: {card};
    border: 1px solid {border};
    border-radius: 12px;
}}
#Card QLabel {{
    background: transparent;
}}
#CardTitle {{
    font-size: 18px;
    font-weight: 600;
}}
#Card QScrollArea, #RelayList, #Card QCheckBox {{
    background: transparent;
}}
#RelayItem {{
    background: {bg};
    border: 1px solid {border};
    border-radius: 8px;
}}
#RelayItem QLabel, #RelayItem QCheckBox {{
    background: transparent;
}}
#RelayMeta, #RelayNoop {{
    color: {muted};
}}
QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    border: 1px solid {muted};
    border-radius: 3px;
    background: transparent;
}}
QCheckBox::indicator:checked {{
    background: {text};
    border-color: {text};
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
}}
QScrollBar::handle:vertical {{
    background: {border};
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    height: 0;
}}
#PrimaryButton {{
    background: {accent};
    color: {bg};
    border: none;
    border-radius: 8px;
    padding: 9px 28px;
}}
#Notice {{
    color: {text};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 8px 12px;
}}
#ResultValue {{
    background: transparent;
}}
#Card QComboBox, #Card QLineEdit, #Card QSpinBox, #Card QDoubleSpinBox, #Card QDateTimeEdit {{
    background: {bg};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 4px 8px;
}}
#Editor {{
    background: {bg};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 6px;
}}
#Editor:focus {{
    border-color: {muted};
}}
QSplitter::handle {{
    background: transparent;
    height: 12px;
}}
#SecondaryButton {{
    background: transparent;
    color: {text};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 8px 20px;
}}
#SecondaryButton:hover {{
    border-color: {muted};
}}
QTableWidget {{
    background: {card};
    border: 1px solid {border};
    border-radius: 8px;
    gridline-color: {border};
    selection-background-color: {accent_soft};
    selection-color: {text};
}}
QHeaderView::section {{
    background: {sidebar};
    color: {muted};
    border: none;
    border-bottom: 1px solid {border};
    padding: 6px 8px;
}}
#PrimaryButton:disabled {{
    background: {border};
    color: {muted};
}}
QStatusBar {{
    background: {sidebar};
    border-top: 1px solid {border};
}}
QStatusBar::item {{
    border: none;
}}
#ModeLabel {{
    background: transparent;
    color: {muted};
    padding: 2px 10px;
}}
""".format(**COLORS)


def apply_theme(app: QApplication) -> None:
    font = QFont("Microsoft YaHei UI", 10)
    app.setFont(font)
    # 富文本链接的颜色 QSS 管不到，只能走调色板；保持黑白
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Link, QColor(COLORS["text"]))
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)
