"""System tray integration and modern dark exit confirmation dialog."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.branding import app_icon


def _tray_menu_style() -> str:
    try:
        from app.theme import get_theme_tokens

        t = get_theme_tokens()
    except Exception:  # noqa: BLE001
        t = {
            "popup": "#12151E",
            "text": "#EFF2F7",
            "faint": "#5C6477",
            "border_strong": "#2B3242",
            "border": "#1D222F",
            "sel_bg": "#162E26",
            "accent_text": "#6EE7B7",
        }
    return f"""
QMenu {{
    background: {t["popup"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 8px;
    padding: 5px;
    font-size: 12px;
}}
QMenu::item {{
    padding: 6px 18px;
    border-radius: 5px;
}}
QMenu::item:selected {{
    background: {t["sel_bg"]};
    color: {t["accent_text"]};
}}
QMenu::item:disabled {{
    color: {t["faint"]};
}}
QMenu::separator {{
    height: 1px;
    background: {t["border"]};
    margin: 4px 6px;
}}
"""


def _exit_dialog_style() -> str:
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
            "accent_border": "#26785B",
            "accent_text": "#6EE7B7",
            "sel_bg": "#112921",
        }
    run_col = "#B45309" if light else "#f3c168"
    return f"""
QDialog#ExitDialog {{
    background: {t["sidebar"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 12px;
}}
QFrame#ExitHeader {{
    background: {t["bg"]};
    border-bottom: 1px solid {t["border"]};
    border-top-left-radius: 11px;
    border-top-right-radius: 11px;
}}
QLabel {{
    background: transparent;
    color: {t["text"]};
}}
QLabel#ExitTitle {{
    font-size: 13px;
    font-weight: 700;
    color: {t["text"]};
}}
QLabel#ExitLead {{
    font-size: 15px;
    font-weight: 700;
    color: {t["text"]};
}}
QLabel#ExitDesc {{
    font-size: 12.5px;
    color: {t["muted"]};
    line-height: 1.5;
}}
QFrame#ExitInfoCard {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 9px;
}}
QLabel#StatusRunning {{
    color: {run_col};
    font-size: 12.5px;
    font-weight: 600;
}}
QLabel#StatusIdle {{
    color: {t["accent_text"]};
    font-size: 12.5px;
    font-weight: 600;
}}
QToolButton#ExitCloseX {{
    background: transparent;
    border: none;
    border-radius: 6px;
    color: {t["muted"]};
    font-size: 13px;
}}
QToolButton#ExitCloseX:hover {{
    background: #c42b1c;
    color: #ffffff;
}}
QPushButton#BtnCancel {{
    background: {t["surface"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 7px;
    padding: 7px 16px;
    font-weight: 600;
    min-height: 20px;
}}
QPushButton#BtnCancel:hover {{
    background: {t["surface_hover"]};
    border-color: {t["muted"]};
}}
QPushButton#BtnTray {{
    background: {t["sel_bg"]};
    color: {t["accent_text"]};
    border: 1px solid {t["accent_border"]};
    border-radius: 7px;
    padding: 7px 16px;
    font-weight: 600;
    min-height: 20px;
}}
QPushButton#BtnTray:hover {{
    background: {t["surface_hover"]};
}}
QPushButton#BtnQuit {{
    background: #A93236;
    color: #ffffff;
    border: 1px solid #C73E43;
    border-radius: 7px;
    padding: 7px 18px;
    font-weight: 700;
    min-height: 20px;
}}
QPushButton#BtnQuit:hover {{
    background: #C23B40;
    border-color: #e45d5d;
}}
"""


TRAY_MENU_STYLE = _tray_menu_style()
EXIT_DIALOG_STYLE = _exit_dialog_style()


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


class ExitConfirmDialog(QDialog):
    """Frameless dark exit confirmation dialog matching the Antigravity visual style."""

    ACTION_CANCEL = "cancel"
    ACTION_TRAY = "tray"
    ACTION_QUIT = "quit"

    def __init__(self, parent: QWidget | None = None, *, engine_running: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("ExitDialog")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.setFixedWidth(430)
        self.setStyleSheet(_exit_dialog_style())
        self.choice = self.ACTION_CANCEL
        self._drag_pos: QPoint | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Header ----
        header = QFrame(self)
        header.setObjectName("ExitHeader")
        header.setFixedHeight(40)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(14, 0, 8, 0)
        hl.setSpacing(8)

        ico = QLabel(header)
        ico.setPixmap(app_icon().pixmap(18, 18))
        hl.addWidget(ico)

        title = QLabel("退出量化交易系统", header)
        title.setObjectName("ExitTitle")
        hl.addWidget(title)
        hl.addStretch(1)

        btn_x = QToolButton(header)
        btn_x.setObjectName("ExitCloseX")
        btn_x.setText("✕")
        btn_x.setFixedSize(28, 28)
        btn_x.clicked.connect(self.reject)
        hl.addWidget(btn_x)
        root.addWidget(header)

        # ---- Body ----
        body = QWidget(self)
        bl = QVBoxLayout(body)
        bl.setContentsMargins(20, 18, 20, 18)
        bl.setSpacing(14)

        lead = QLabel("确定要退出量化交易系统吗？", body)
        lead.setObjectName("ExitLead")
        bl.addWidget(lead)

        card = QFrame(body)
        card.setObjectName("ExitInfoCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(6)

        if engine_running:
            status = QLabel("● 当前自动交易正在运行中", card)
            status.setObjectName("StatusRunning")
            desc_text = (
                "• 退出后将停止本机自动交易扫描循环。\n"
                "• 欧易交易所已开仓位及交易所端止盈 / 止损条件单会保持有效，不会被撤销。\n"
                "• 如希望继续在后台自动运行，请选择「最小化到托盘」。"
            )
        else:
            status = QLabel("● 当前自动交易已停止，可安全退出", card)
            status.setObjectName("StatusIdle")
            desc_text = (
                "• 你的交易参数配置与历史成交记录均已自动保存。\n"
                "• 欧易交易所已有持仓与止盈止损单不受影响。"
            )
        cl.addWidget(status)

        desc = QLabel(desc_text, card)
        desc.setObjectName("ExitDesc")
        desc.setWordWrap(True)
        cl.addWidget(desc)
        bl.addWidget(card)

        # ---- Action Buttons ----
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.btn_cancel = QPushButton("取消", body)
        self.btn_cancel.setObjectName("BtnCancel")
        self.btn_cancel.clicked.connect(self._on_cancel)
        btn_row.addWidget(self.btn_cancel)

        self.btn_tray = QPushButton("最小化到托盘", body)
        self.btn_tray.setObjectName("BtnTray")
        self.btn_tray.clicked.connect(self._on_tray)
        btn_row.addWidget(self.btn_tray)

        self.btn_quit = QPushButton("确认退出", body)
        self.btn_quit.setObjectName("BtnQuit")
        self.btn_quit.clicked.connect(self._on_quit)
        btn_row.addWidget(self.btn_quit)

        bl.addLayout(btn_row)
        root.addWidget(body)
        self.btn_cancel.setDefault(True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _apply_win11_round(self)

    def _on_cancel(self) -> None:
        self.choice = self.ACTION_CANCEL
        self.reject()

    def _on_tray(self) -> None:
        self.choice = self.ACTION_TRAY
        self.accept()

    def _on_quit(self) -> None:
        self.choice = self.ACTION_QUIT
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


class WindowTray(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.exiting = False
        self.notified = False
        self.icon = QSystemTrayIcon(app_icon(), self)
        self.icon.setToolTip("量化交易系统 v2 · 双击打开主窗口")
        self.menu = QMenu(window)
        self.menu.setStyleSheet(_tray_menu_style())
        self.menu.addAction("打开主界面", self.restore)
        self.menu.addSeparator()
        self.menu.addAction("退出程序", self.request_exit)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self.activated)

    def available(self):
        return QSystemTrayIcon.isSystemTrayAvailable()

    def hide_window(self):
        if not self.available():
            return False  # Never hide an inaccessible window without a working tray.
        self.icon.show()
        self.window.hide()
        if not self.notified:
            self.icon.showMessage(
                "量化交易系统已最小化到托盘", "双击右下角图标可随时恢复窗口；自动交易会在后台继续运行。"
            )
            self.notified = True
        return True

    def activated(self, reason):
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.restore()

    def restore(self):
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _is_engine_running(self) -> bool:
        stack = getattr(self.window, "stack", None)
        if stack is None:
            return False
        for i in range(stack.count()):
            w = stack.widget(i)
            if hasattr(w, "engine") and getattr(w.engine, "running", False):
                return True
        return False

    def prompt_exit(self) -> str:
        dlg = ExitConfirmDialog(self.window, engine_running=self._is_engine_running())
        dlg.exec()
        return dlg.choice

    def request_exit(self):
        choice = self.prompt_exit()
        if choice == ExitConfirmDialog.ACTION_TRAY:
            self.hide_window()
            return
        if choice != ExitConfirmDialog.ACTION_QUIT:
            return
        self.exiting = True
        self.icon.hide()
        self.window.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()
