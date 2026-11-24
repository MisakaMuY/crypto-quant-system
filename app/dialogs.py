"""Unified modern frameless dark dialogs replacing legacy white-titlebar QMessageBox popups."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.branding import app_icon


def _dialog_style() -> str:
    light = False
    try:
        from app.theme import get_theme_tokens, is_light_theme

        t = get_theme_tokens()
        light = is_light_theme()
    except Exception:  # noqa: BLE001
        t = {
            "bg": "#040507",
            "sidebar": "#07080B",
            "card": "#0C0E12",
            "surface": "#12151C",
            "surface_hover": "#1A1F29",
            "border": "#181C24",
            "border_strong": "#262D3B",
            "text": "#EFF2F7",
            "muted": "#8A93A4",
            "accent": "#34D399",
            "accent_fg": "#03150E",
            "accent_hover": "#4ADE80",
            "accent_text": "#6EE7B7",
        }
    warn_col = "#B45309" if light else "#f3c168"
    danger_col = "#B91C1C" if light else "#ff8585"
    return f"""
QDialog#DarkDialog {{
    background: {t["sidebar"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 12px;
}}
QFrame#DlgHeader {{
    background: {t["bg"]};
    border-bottom: 1px solid {t["border"]};
    border-top-left-radius: 11px;
    border-top-right-radius: 11px;
}}
QLabel {{
    background: transparent;
    color: {t["text"]};
}}
QLabel#DlgTitle {{
    font-size: 13px;
    font-weight: 700;
    color: {t["text"]};
}}
QLabel#DlgLead {{
    font-size: 15px;
    font-weight: 700;
    color: {t["text"]};
}}
QFrame#DlgCard {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 9px;
}}
QLabel#DlgBody {{
    font-size: 12.5px;
    color: {t["muted"]};
}}
QLabel#DlgBadgeInfo {{ color: {t["accent_text"]}; font-size: 12px; font-weight: 700; }}
QLabel#DlgBadgeWarn {{ color: {warn_col}; font-size: 12px; font-weight: 700; }}
QLabel#DlgBadgeDanger {{ color: {danger_col}; font-size: 12px; font-weight: 700; }}
QToolButton#DlgCloseX {{
    background: transparent;
    border: none;
    border-radius: 6px;
    color: {t["muted"]};
    font-size: 13px;
}}
QToolButton#DlgCloseX:hover {{
    background: #c42b1c;
    color: #ffffff;
}}
QPushButton#DlgBtnCancel {{
    background: {t["surface"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 7px;
    padding: 7px 16px;
    font-weight: 600;
    min-height: 20px;
}}
QPushButton#DlgBtnCancel:hover {{
    background: {t["surface_hover"]};
    border-color: {t["muted"]};
}}
QPushButton#DlgBtnPrimary {{
    background: {t["accent"]};
    color: {t["accent_fg"]};
    border: none;
    border-radius: 7px;
    padding: 7px 18px;
    font-weight: 700;
    min-height: 20px;
}}
QPushButton#DlgBtnPrimary:hover {{
    background: {t["accent_hover"]};
}}
QPushButton#DlgBtnDanger {{
    background: #A93236;
    color: #ffffff;
    border: 1px solid #C73E43;
    border-radius: 7px;
    padding: 7px 18px;
    font-weight: 700;
    min-height: 20px;
}}
QPushButton#DlgBtnDanger:hover {{
    background: #C23B40;
    border-color: #e45d5d;
}}
"""


DIALOG_STYLE = _dialog_style()


def _apply_win11_round(widget: QWidget) -> None:
    if sys.platform != "win32":
        return
    try:
        from app.theme import is_light_theme

        hwnd = int(widget.winId())
        dwmapi = ctypes.windll.dwmapi
        dark = ctypes.c_int(0 if is_light_theme() else 1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        round_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref))
    except Exception:  # noqa: BLE001
        pass


class DarkModalDialog(QDialog):
    """Sleek frameless dark modal dialog with header drag, tone badge, and Chinese action buttons."""

    def __init__(
        self,
        parent: QWidget | None,
        *,
        title: str,
        headline: str,
        body: str,
        tone: str = "info",  # "info" | "warn" | "danger"
        confirm_text: str = "确认",
        cancel_text: str | None = "取消",
        danger_confirm: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("DarkDialog")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.setFixedWidth(420)
        self.setStyleSheet(_dialog_style())
        self._drag_pos: QPoint | None = None
        self.confirmed = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header
        header = QFrame(self)
        header.setObjectName("DlgHeader")
        header.setFixedHeight(40)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(14, 0, 8, 0)
        hl.setSpacing(8)
        ico = QLabel(header)
        ico.setPixmap(app_icon().pixmap(18, 18))
        hl.addWidget(ico)
        lbl_t = QLabel(title, header)
        lbl_t.setObjectName("DlgTitle")
        hl.addWidget(lbl_t)
        hl.addStretch(1)
        btn_x = QToolButton(header)
        btn_x.setObjectName("DlgCloseX")
        btn_x.setText("✕")
        btn_x.setFixedSize(28, 28)
        btn_x.clicked.connect(self.reject)
        hl.addWidget(btn_x)
        root.addWidget(header)

        # Body
        wrap = QWidget(self)
        bl = QVBoxLayout(wrap)
        bl.setContentsMargins(20, 18, 20, 18)
        bl.setSpacing(13)

        lbl_h = QLabel(headline, wrap)
        lbl_h.setObjectName("DlgLead")
        lbl_h.setWordWrap(True)
        bl.addWidget(lbl_h)

        card = QFrame(wrap)
        card.setObjectName("DlgCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(6)

        badge_map = {
            "info": ("● 操作提示", "DlgBadgeInfo"),
            "warn": ("▲ 风险提示", "DlgBadgeWarn"),
            "danger": ("● 高风险确认", "DlgBadgeDanger"),
        }
        badge_txt, badge_id = badge_map.get(tone, badge_map["info"])
        badge = QLabel(badge_txt, card)
        badge.setObjectName(badge_id)
        cl.addWidget(badge)

        lbl_b = QLabel(body, card)
        lbl_b.setObjectName("DlgBody")
        lbl_b.setWordWrap(True)
        cl.addWidget(lbl_b)
        bl.addWidget(card)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.btn_cancel: QPushButton | None = None
        if cancel_text is not None:
            self.btn_cancel = QPushButton(cancel_text, wrap)
            self.btn_cancel.setObjectName("DlgBtnCancel")
            self.btn_cancel.clicked.connect(self.reject)
            btn_row.addWidget(self.btn_cancel)

        self.btn_confirm = QPushButton(confirm_text, wrap)
        self.btn_confirm.setObjectName("DlgBtnDanger" if danger_confirm else "DlgBtnPrimary")
        self.btn_confirm.clicked.connect(self._accept_confirmed)
        btn_row.addWidget(self.btn_confirm)

        bl.addLayout(btn_row)
        root.addWidget(wrap)

        if self.btn_cancel is not None and danger_confirm:
            self.btn_cancel.setDefault(True)
        else:
            self.btn_confirm.setDefault(True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _apply_win11_round(self)

    def _accept_confirmed(self) -> None:
        self.confirmed = True
        self.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 42:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)


def ask_confirm(
    parent: QWidget | None,
    *,
    title: str,
    headline: str,
    body: str,
    tone: str = "warn",
    confirm_text: str = "确认",
    cancel_text: str = "取消",
    danger_confirm: bool = False,
) -> bool:
    dlg = DarkModalDialog(
        parent,
        title=title,
        headline=headline,
        body=body,
        tone=tone,
        confirm_text=confirm_text,
        cancel_text=cancel_text,
        danger_confirm=danger_confirm,
    )
    dlg.exec()
    return dlg.confirmed


def show_notice(
    parent: QWidget | None,
    *,
    title: str,
    headline: str,
    body: str,
    tone: str = "info",
    confirm_text: str = "知道了",
) -> None:
    dlg = DarkModalDialog(
        parent,
        title=title,
        headline=headline,
        body=body,
        tone=tone,
        confirm_text=confirm_text,
        cancel_text=None,
        danger_confirm=(tone == "danger"),
    )
    dlg.exec()
