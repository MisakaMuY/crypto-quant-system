"""深色主题：所有颜色集中在这里，页面代码只用 objectName。"""

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

COLORS = {
    "bg": "#0f1115",
    "sidebar": "#151821",
    "card": "#181c25",
    "border": "#262b36",
    "text": "#e6e8ee",
    "muted": "#8a91a0",
    "accent": "#4f8cff",
    "accent_soft": "rgba(79, 140, 255, 0.14)",
    "paper": "#f5b544",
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
#PrimaryButton {{
    background: {accent};
    color: white;
    border: none;
    border-radius: 8px;
    padding: 9px 28px;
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
    color: {paper};
    padding: 2px 10px;
}}
""".format(**COLORS)


def apply_theme(app: QApplication) -> None:
    font = QFont("Microsoft YaHei UI", 10)
    app.setFont(font)
    app.setStyleSheet(STYLESHEET)
