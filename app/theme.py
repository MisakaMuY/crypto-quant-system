"""Consistent dark trading workspace with readable controls and tables."""

from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

from app.branding import ASSETS

COLORS = {
    "bg": "#202123",
    "sidebar": "#171819",
    "card": "#292b2d",
    "border": "#3a3c3f",
    "text": "#ececec",
    "muted": "#a7aaae",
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
QToolTip {{ background: #3b3e41; color: {text}; border: 1px solid {border}; padding: 7px; }}
#Nav::item {{ min-height: 28px; padding: 8px 12px; margin: 3px 0; }}
#Nav::item:selected {{ border-left: 3px solid {accent}; font-weight: 600; }}
QPushButton {{
    background: #303235; border: 1px solid #45484b; border-radius: 7px;
    padding: 7px 14px; min-height: 23px; color: {text};
}}
QPushButton:hover {{ background: #3b3e41; border-color: #a7aaae; }}
QPushButton:pressed {{ background: #252729; }}
QPushButton:focus {{ border-color: {accent}; }}
QPushButton:disabled {{ color: #85888c; background: #252729; border-color: #393b3e; }}
#PrimaryButton {{ color: #071917; font-weight: 600; }}
#PrimaryButton:hover {{ background: #72e4cb; }}
#SecondaryButton {{ background: #2a2c2f; }}
#SecondaryButton:hover {{ background: #3b3e41; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit,
#Card QLineEdit, #Card QComboBox, #Card QSpinBox, #Card QDoubleSpinBox, #Card QDateTimeEdit {{
    background: #252729; border: 1px solid #45484b; border-radius: 6px;
    min-height: 26px; padding: 5px 30px 5px 10px; selection-background-color: #245d60;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateTimeEdit:focus,
#Card QLineEdit:focus, #Card QComboBox:focus, #Card QSpinBox:focus,
#Card QDoubleSpinBox:focus, #Card QDateTimeEdit:focus {{ border-color: {accent}; }}
QComboBox::drop-down {{ width: 26px; border: none; }}
QComboBox::down-arrow {{ image: url("{down}"); width: 14px; height: 14px; }}
QComboBox QAbstractItemView {{ background: #303235;
    border: 1px solid #72767b;
    padding: 5px;
    selection-background-color: #275057;
    }}
QAbstractSpinBox::up-button {{ subcontrol-origin: border;
    subcontrol-position: top right;
    width: 26px;
    border-left: 1px solid #3a3c3f;
    border-top-right-radius: 6px;
    background: #303235;
    }}
QAbstractSpinBox::down-button {{ subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 26px;
    border-left: 1px solid #3a3c3f;
    border-bottom-right-radius: 6px;
    background: #303235;
    }}
QAbstractSpinBox::up-arrow {{ image: url("{up}"); width: 12px; height: 12px; }}
QAbstractSpinBox::down-arrow {{ image: url("{down}"); width: 12px; height: 12px; }}
QPlainTextEdit, QTextEdit {{ background: #252729;
    border: 1px solid {border};
    border-radius: 7px;
    padding: 8px;
    selection-background-color: #245d60;
    }}
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 17px; height: 17px; background: #252729; border-color: #72767b; }}
QCheckBox::indicator:checked {{ background: {accent};
    border-color: {accent};
    image: url("{check}");
    }}
QTableWidget {{ alternate-background-color: #2a2c2f;
    selection-background-color: #3b4541;
    gridline-color: #3a3c3e;
    }}
QTreeWidget {{ selection-background-color: #3b4541; selection-color: {text}; }}
QTreeWidget::item:selected {{ background: #3b4541; color: {text}; }}
QTableWidget::item {{ padding: 7px 9px; border-bottom: 1px solid #3a3c3e; }}
QHeaderView::section {{ color: #c4c7ca; font-weight: 600; padding: 10px 9px; background: #303235; }}
QTableCornerButton::section {{ background: #303235; border: none; }}
QScrollBar:horizontal {{ height: 10px; background: #202123; }}
QScrollBar::handle:horizontal {{ min-width: 30px; background: #62666b; border-radius: 4px; }}
QScrollBar::handle:vertical {{ background: #62666b; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QGroupBox {{ border: 1px solid {border}; border-radius: 8px; margin-top: 16px; padding-top: 14px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 5px; color: #c4c7ca; }}
""".format(
    **COLORS,
    down=(ASSETS / "chevron-down.svg").as_posix(),
    up=(ASSETS / "chevron-up.svg").as_posix(),
    check=(ASSETS / "check.svg").as_posix(),
)


STYLESHEET += (
    "QSplitter::handle {background:#3a3c3f;} QSplitter::handle:hover {background:#45d6b8;}"
)


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    if "Microsoft YaHei UI" not in QFontDatabase.families():
        for folder in QStandardPaths.standardLocations(
            QStandardPaths.StandardLocation.FontsLocation
        ):
            font_file = Path(folder) / "msyh.ttc"
            if font_file.is_file():
                QFontDatabase.addApplicationFont(str(font_file))
    font = QFont("Microsoft YaHei UI", 10)
    app.setFont(font)
    # 富文本链接的颜色 QSS 管不到，只能走调色板；保持黑白
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Link, QColor(COLORS["text"]))
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)
    from app.layout_controls import install_zoom

    install_zoom(app)
