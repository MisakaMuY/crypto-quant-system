"""Consistent dark trading workspace with readable controls and tables."""

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

from app.branding import ASSETS

COLORS = {
    "bg": "#0c111b",
    "sidebar": "#101722",
    "card": "#141e2c",
    "border": "#2c394b",
    "text": "#e8edf5",
    "muted": "#a2aec1",
    "accent": "#45d6b8",
    "accent_soft": "rgba(69, 214, 184, 0.13)",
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

QLabel {{ background: transparent; }}
QToolTip {{ background: #202d40; color: {text}; border: 1px solid {border}; padding: 7px; }}
#Nav::item {{ min-height: 28px; padding: 8px 12px; margin: 3px 0; }}
#Nav::item:selected {{ border-left: 3px solid {accent}; font-weight: 600; }}
QPushButton {{
    background: #1a2739; border: 1px solid #34465f; border-radius: 7px;
    padding: 7px 14px; min-height: 23px; color: {text};
}}
QPushButton:hover {{ background: #23344b; border-color: #6b819e; }}
QPushButton:pressed {{ background: #101c2c; }}
QPushButton:focus {{ border-color: {accent}; }}
QPushButton:disabled {{ color: #738198; background: #141d2b; border-color: #253145; }}
#PrimaryButton {{ color: #071917; font-weight: 600; }}
#PrimaryButton:hover {{ background: #72e4cb; }}
#SecondaryButton {{ background: #182334; }}
#SecondaryButton:hover {{ background: #23344b; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit,
#Card QLineEdit, #Card QComboBox, #Card QSpinBox, #Card QDoubleSpinBox, #Card QDateTimeEdit {{
    background: #0f1724; border: 1px solid #384b65; border-radius: 6px;
    min-height: 26px; padding: 5px 30px 5px 10px; selection-background-color: #245d60;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateTimeEdit:focus,
#Card QLineEdit:focus, #Card QComboBox:focus, #Card QSpinBox:focus,
#Card QDoubleSpinBox:focus, #Card QDateTimeEdit:focus {{ border-color: {accent}; }}
QComboBox::drop-down {{ width: 26px; border: none; }}
QComboBox::down-arrow {{ image: url("{down}"); width: 14px; height: 14px; }}
QComboBox QAbstractItemView {{ background: #182438;
    border: 1px solid #425776;
    padding: 5px;
    selection-background-color: #275057;
    }}
QAbstractSpinBox::up-button {{ subcontrol-origin: border;
    subcontrol-position: top right;
    width: 26px;
    border-left: 1px solid #2c394b;
    border-top-right-radius: 6px;
    background: #1b293c;
    }}
QAbstractSpinBox::down-button {{ subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 26px;
    border-left: 1px solid #2c394b;
    border-bottom-right-radius: 6px;
    background: #1b293c;
    }}
QAbstractSpinBox::up-arrow {{ image: url("{up}"); width: 12px; height: 12px; }}
QAbstractSpinBox::down-arrow {{ image: url("{down}"); width: 12px; height: 12px; }}
QPlainTextEdit, QTextEdit {{ background: #0f1724;
    border: 1px solid {border};
    border-radius: 7px;
    padding: 8px;
    selection-background-color: #245d60;
    }}
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 17px; height: 17px; background: #111c2a; border-color: #71839b; }}
QCheckBox::indicator:checked {{ background: {accent};
    border-color: {accent};
    image: url("{check}");
    }}
QTableWidget {{ alternate-background-color: #182334;
    selection-background-color: #22424a;
    gridline-color: #253246;
    }}
QTreeWidget {{ selection-background-color: #22424a; selection-color: {text}; }}
QTreeWidget::item:selected {{ background: #22424a; color: {text}; }}
QTableWidget::item {{ padding: 7px 9px; border-bottom: 1px solid #253246; }}
QHeaderView::section {{ color: #c4cfdf; font-weight: 600; padding: 10px 9px; background: #192537; }}
QTableCornerButton::section {{ background: #192537; border: none; }}
QScrollBar:horizontal {{ height: 10px; background: #111b28; }}
QScrollBar::handle:horizontal {{ min-width: 30px; background: #4a5c74; border-radius: 4px; }}
QScrollBar::handle:vertical {{ background: #4a5c74; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QGroupBox {{ border: 1px solid {border}; border-radius: 8px; margin-top: 16px; padding-top: 14px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 5px; color: #c4cfdf; }}
""".format(
    **COLORS,
    down=(ASSETS / "chevron-down.svg").as_posix(),
    up=(ASSETS / "chevron-up.svg").as_posix(),
    check=(ASSETS / "check.svg").as_posix(),
)


STYLESHEET += (
    "QSplitter::handle {background:#2c394b;} QSplitter::handle:hover {background:#45d6b8;}"
)


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    font = QFont("Microsoft YaHei UI", 10)
    app.setFont(font)
    # 富文本链接的颜色 QSS 管不到，只能走调色板；保持黑白
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Link, QColor(COLORS["text"]))
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)
    from app.layout_controls import install_zoom

    install_zoom(app)
