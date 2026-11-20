"""主窗口：一体化深色自定义标题栏（对标 Antigravity / Codex）+ 可完全收起侧边栏 + 页面区 + 状态栏。"""

from __future__ import annotations

import ctypes
import sqlite3
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QIcon, QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app import APP_NAME, APP_SUBTITLE
from app.branding import app_icon
from app.observations import ConnectionIndicator
from app.pages import PAGES
from app.tray import WindowTray

MODE_TEXT = "模拟盘 DEMO · 已停止"

TITLEBAR_STYLE = """
QFrame#TitleBar {
    background: #141517;
    border-bottom: 1px solid #26292f;
}
QFrame#TitleBar QLabel {
    background: transparent;
    color: #d6dae0;
    font-size: 12px;
}
QFrame#TitleBar QLabel#TitleAppName {
    color: #eceeef;
    font-size: 12px;
    font-weight: 600;
}
QFrame#TitleBar QLabel#TitleModePill {
    background: #1d2025;
    border: 1px solid #2d313a;
    border-radius: 10px;
    color: #9ea5b0;
    font-size: 11px;
    padding: 2px 10px;
}
QFrame#TitleBar QFrame#TitleSep {
    background: #2b2e35;
    border: none;
}
QFrame#TitleBar QToolButton#TitleIconBtn {
    background: transparent;
    border: none;
    border-radius: 6px;
    color: #9ea4ae;
    font-size: 15px;
    padding: 0px;
}
QFrame#TitleBar QToolButton#TitleIconBtn:hover {
    background: rgba(255, 255, 255, 0.08);
    color: #ffffff;
}
QFrame#TitleBar QToolButton#TitleIconBtn:disabled {
    color: #4b4f57;
}
QFrame#TitleBar QPushButton#TopNavBtn {
    background: transparent;
    border: none;
    border-radius: 6px;
    color: #9aa0a9;
    font-size: 12px;
    font-weight: 500;
    padding: 4px 10px;
    min-height: 22px;
}
QFrame#TitleBar QPushButton#TopNavBtn:hover {
    background: rgba(255, 255, 255, 0.07);
    color: #eceeef;
}
QFrame#TitleBar QPushButton#TopNavBtn:checked {
    background: rgba(69, 214, 184, 0.14);
    color: #7ee2b8;
    font-weight: 600;
}
QFrame#TitleBar QToolButton#WinBtn {
    background: transparent;
    border: none;
    border-radius: 0px;
    color: #b5bac2;
    font-size: 13px;
    padding: 0px;
}
QFrame#TitleBar QToolButton#WinBtn:hover {
    background: rgba(255, 255, 255, 0.09);
    color: #ffffff;
}
QFrame#TitleBar QToolButton#WinCloseBtn {
    background: transparent;
    border: none;
    border-radius: 0px;
    color: #b5bac2;
    font-size: 13px;
    padding: 0px;
}
QFrame#TitleBar QToolButton#WinCloseBtn:hover {
    background: #c42b1c;
    color: #ffffff;
}
"""


def _apply_windows_rounded_corners(win: QWidget) -> None:
    """Enable native Windows 11 rounded corners and dark DWM frame safely."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(win.winId())
        dwmapi = ctypes.windll.dwmapi
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        dark = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        round_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref))
    except Exception:  # noqa: BLE001
        pass


class _TitleBar(QFrame):
    """Sleek dark custom title bar modeled after Antigravity & Codex desktop apps."""

    def __init__(self, owner: MainWindow) -> None:
        super().__init__(owner)
        self._owner = owner
        self.setObjectName("TitleBar")
        self.setFixedHeight(38)
        self.setStyleSheet(TITLEBAR_STYLE)
        self._drag_pos: QPoint | None = None

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 0, 0)
        lay.setSpacing(2)

        # Sidebar toggle button (clean borderless icon right at top-left, like Codex)
        self.sidebar_toggle = QToolButton(self)
        self.sidebar_toggle.setObjectName("TitleIconBtn")
        icon_path = Path(__file__).parent / "assets/sidebar-toggle.svg"
        if icon_path.exists():
            self.sidebar_toggle.setIcon(QIcon(str(icon_path)))
        else:
            self.sidebar_toggle.setText("◧")
        self.sidebar_toggle.setToolTip("收起侧边栏")
        self.sidebar_toggle.setFixedSize(30, 28)
        self.sidebar_toggle.clicked.connect(owner.toggle_sidebar)
        lay.addWidget(self.sidebar_toggle)

        # History Back / Forward buttons (like Codex)
        self.btn_back = QToolButton(self)
        self.btn_back.setObjectName("TitleIconBtn")
        self.btn_back.setText("‹")
        self.btn_back.setToolTip("返回上一页")
        self.btn_back.setFixedSize(26, 28)
        self.btn_back.setEnabled(False)
        self.btn_back.clicked.connect(owner.navigate_back)
        lay.addWidget(self.btn_back)

        self.btn_fwd = QToolButton(self)
        self.btn_fwd.setObjectName("TitleIconBtn")
        self.btn_fwd.setText("›")
        self.btn_fwd.setToolTip("前进")
        self.btn_fwd.setFixedSize(26, 28)
        self.btn_fwd.setEnabled(False)
        self.btn_fwd.clicked.connect(owner.navigate_forward)
        lay.addWidget(self.btn_fwd)

        sep = QFrame(self)
        sep.setObjectName("TitleSep")
        sep.setFixedSize(1, 14)
        lay.addSpacing(4)
        lay.addWidget(sep)
        lay.addSpacing(6)

        # Compact app mark + title
        ico = QLabel(self)
        ico.setPixmap(app_icon().pixmap(16, 16))
        ico.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(ico)
        lay.addSpacing(4)

        lbl_name = QLabel(APP_NAME, self)
        lbl_name.setObjectName("TitleAppName")
        lbl_name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(lbl_name)
        lay.addSpacing(10)

        # Clean top navigation pills (like Antigravity/Codex top menu bar — always accessible even when sidebar is hidden)
        self.top_nav_buttons: list[QPushButton] = []
        for idx, spec in enumerate(PAGES):
            btn = QPushButton(spec.title, self)
            btn.setObjectName("TopNavBtn")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda checked=False, i=idx: owner.nav.setCurrentRow(i))
            self.top_nav_buttons.append(btn)
            lay.addWidget(btn)

        lay.addStretch(1)

        # Subtle mode status pill
        self.mode_pill = QLabel(MODE_TEXT, self)
        self.mode_pill.setObjectName("TitleModePill")
        self.mode_pill.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.mode_pill)
        lay.addSpacing(10)

        # Native-sized dark window controls (Minimize / Maximize / Close)
        self.btn_min = QToolButton(self)
        self.btn_min.setObjectName("WinBtn")
        self.btn_min.setText("─")
        self.btn_min.setToolTip("最小化")
        self.btn_min.setFixedSize(46, 38)
        self.btn_min.clicked.connect(owner.showMinimized)
        lay.addWidget(self.btn_min)

        self.btn_max = QToolButton(self)
        self.btn_max.setObjectName("WinBtn")
        self.btn_max.setText("□")
        self.btn_max.setToolTip("最大化")
        self.btn_max.setFixedSize(46, 38)
        self.btn_max.clicked.connect(owner.toggle_maximize)
        lay.addWidget(self.btn_max)

        self.btn_close = QToolButton(self)
        self.btn_close.setObjectName("WinCloseBtn")
        self.btn_close.setText("✕")
        self.btn_close.setToolTip("关闭")
        self.btn_close.setFixedSize(46, 38)
        self.btn_close.clicked.connect(owner.close)
        lay.addWidget(self.btn_close)

    def sync_active_page(self, index: int) -> None:
        for i, btn in enumerate(self.top_nav_buttons):
            btn.setChecked(i == index)

    def sync_max_button(self, maximized: bool) -> None:
        self.btn_max.setText("❐" if maximized else "□")
        self.btn_max.setToolTip("还原" if maximized else "最大化")

    def _is_interactive_child(self, pos: QPoint) -> bool:
        child = self.childAt(pos)
        return isinstance(child, (QToolButton, QPushButton))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._is_interactive_child(event.position().toPoint()):
            handle = self._owner.windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self._drag_pos = event.globalPosition().toPoint() - self._owner.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            if self._owner.isMaximized():
                self._owner.showNormal()
            self._owner.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._is_interactive_child(event.position().toPoint()):
            self._owner.toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    _RESIZE_MARGIN = 5

    def __init__(
        self,
        start_page: str | None = None,
        *,
        env_path: Path | None = None,
        lazy_pages: bool = False,
    ) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.setWindowTitle(f"{APP_NAME} · {APP_SUBTITLE}")
        self.setMinimumSize(1120, 720)
        self.resize(1460, 920)
        self.setWindowIcon(app_icon())
        self.setMouseTracking(True)

        self.nav = QListWidget()
        self.nav.setObjectName("Nav")
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stack = QStackedWidget()

        self.env_path = env_path
        self.sidebar_collapsed = False
        self._unloaded_pages: set[int] = set()
        self._queued_pages: set[int] = set()
        self._nav_history: list[int] = []
        self._nav_pos: int = -1
        self._nav_jumping: bool = False
        self._dwm_applied: bool = False

        keys = [spec.key for spec in PAGES]
        initial = keys.index(start_page) if start_page in keys else 0

        for spec in PAGES:
            item = QListWidgetItem(spec.title)
            item.setData(Qt.ItemDataRole.UserRole, spec.key)
            self.nav.addItem(item)
            index = self.stack.count()
            if lazy_pages and index != initial:
                page = QWidget()
                page.setObjectName("DeferredPage")
                QVBoxLayout(page).addWidget(QLabel("正在打开 " + spec.title + "…"))
                self._unloaded_pages.add(index)
            else:
                page = self._load_page(spec, index)
            self.stack.addWidget(page)

        # Unified frame container: Custom dark TitleBar + Workspace Splitter
        shell = QWidget()
        shell.setObjectName("WindowShell")
        shell.setStyleSheet("#WindowShell { background: #2b2e35; }")
        shell.setMouseTracking(True)
        self._shell_layout = QVBoxLayout(shell)
        self._shell_layout.setContentsMargins(1, 1, 1, 1)
        self._shell_layout.setSpacing(0)

        self.title_bar = _TitleBar(self)
        self.sidebar_toggle = self.title_bar.sidebar_toggle
        self._shell_layout.addWidget(self.title_bar)

        sidebar = self._build_sidebar()
        sidebar.setMinimumWidth(160)
        sidebar.setMaximumWidth(280)

        self.workspace_split = QSplitter(Qt.Orientation.Horizontal)
        self.workspace_split.setHandleWidth(4)
        self.workspace_split.setChildrenCollapsible(False)
        self.workspace_split.addWidget(sidebar)
        self.workspace_split.addWidget(self.stack)
        self.workspace_split.setSizes([200, 1260])
        self._shell_layout.addWidget(self.workspace_split, 1)
        self.setCentralWidget(shell)

        self.mode_label = QLabel(MODE_TEXT)
        self.mode_label.setObjectName("ModeLabel")
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().addPermanentWidget(self.mode_label)

        self.nav.currentRowChanged.connect(self._select_page)
        self.nav.setCurrentRow(initial)
        self._select_page(initial)

        for index in range(self.stack.count()):
            self._wire_mode(index, self.stack.widget(index))
        self.tray = WindowTray(self)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            _apply_windows_rounded_corners(self)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.WindowStateChange:
            is_max = self.isMaximized()
            self.title_bar.sync_max_button(is_max)
            m = 0 if is_max else 1
            self._shell_layout.setContentsMargins(m, m, m, m)
        super().changeEvent(event)

    def toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    # ---------- Edge Resizing for Frameless Window ----------

    def _edges_at(self, pos: QPoint) -> Qt.Edge:
        if self.isMaximized():
            return Qt.Edge(0)
        m = self._RESIZE_MARGIN
        edges = Qt.Edge(0)
        if pos.x() <= m:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - m:
            edges |= Qt.Edge.RightEdge
        if pos.y() <= m:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - m:
            edges |= Qt.Edge.BottomEdge
        return edges

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        edges = self._edges_at(event.position().toPoint())
        if edges in (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edges in (Qt.Edge.RightEdge | Qt.Edge.TopEdge, Qt.Edge.LeftEdge | Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edges in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            edges = self._edges_at(event.position().toPoint())
            if edges:
                handle = self.windowHandle()
                if handle is not None and handle.startSystemResize(edges):
                    event.accept()
                    return
        super().mousePressEvent(event)

    # ---------- Navigation ----------

    def _sync_history_buttons(self) -> None:
        self.title_bar.btn_back.setEnabled(self._nav_pos > 0)
        self.title_bar.btn_fwd.setEnabled(0 <= self._nav_pos < len(self._nav_history) - 1)

    def navigate_back(self) -> None:
        if self._nav_pos > 0:
            self._nav_pos -= 1
            self._nav_jumping = True
            try:
                self.nav.setCurrentRow(self._nav_history[self._nav_pos])
            finally:
                self._nav_jumping = False
            self._sync_history_buttons()

    def navigate_forward(self) -> None:
        if 0 <= self._nav_pos < len(self._nav_history) - 1:
            self._nav_pos += 1
            self._nav_jumping = True
            try:
                self.nav.setCurrentRow(self._nav_history[self._nav_pos])
            finally:
                self._nav_jumping = False
            self._sync_history_buttons()

    def _select_page(self, index: int) -> None:
        if index < 0:
            return
        self.stack.setCurrentIndex(index)
        self.title_bar.sync_active_page(index)
        if not self._nav_jumping:
            if self._nav_pos < 0 or self._nav_history[self._nav_pos] != index:
                self._nav_history = self._nav_history[: self._nav_pos + 1]
                self._nav_history.append(index)
                self._nav_pos = len(self._nav_history) - 1
            self._sync_history_buttons()
        if index in self._unloaded_pages and index not in self._queued_pages:
            self._queued_pages.add(index)
            QTimer.singleShot(0, self, lambda: self._materialize_page(index))

    def _materialize_page(self, index: int) -> None:
        self._queued_pages.discard(index)
        if index not in self._unloaded_pages:
            return
        old = self.stack.widget(index)
        page = self._load_page(PAGES[index], index)
        self.stack.removeWidget(old)
        self.stack.insertWidget(index, page)
        self._unloaded_pages.remove(index)
        self._wire_mode(index, page)
        self.stack.setCurrentIndex(self.nav.currentRow())
        old.deleteLater()

    def closeEvent(self, event) -> None:
        if not self.tray.exiting and self.tray.hide_window():
            event.ignore()
            return
        stack = getattr(self, "stack", None)
        if stack is not None:
            for i in range(stack.count()):
                w = stack.widget(i)
                if hasattr(w, "engine") and getattr(w.engine, "running", False):
                    w.engine.stop()
        event.accept()

    def _set_mode_text(self, text: str) -> None:
        self.mode_label.setText(text)
        self.title_bar.mode_pill.setText(text)

    def _wire_mode(self, index: int, page: QWidget) -> None:
        if hasattr(page, "mode_changed"):
            page.mode_changed.connect(
                lambda text: self._set_mode_text(text) if self.stack.currentIndex() == index else None
            )

    def _load_page(self, spec, index: int) -> QWidget:
        try:
            if spec.key in {"auto_trader", "selector_lab", "okx_trade"} and self.env_path is not None:
                return spec.factory(env_path=self.env_path)
            return spec.factory()
        except (sqlite3.Error, OSError) as error:
            page = QWidget()
            page.setObjectName("StorageErrorPage")
            layout = QVBoxLayout(page)
            title = QLabel(f"{spec.title} 暂时无法读取")
            title.setWordWrap(True)
            layout.addWidget(title)
            details = QPlainTextEdit(f"{type(error).__name__}: {error}")
            details.setReadOnly(True)
            layout.addWidget(details)
            retry = QPushButton("重新加载此页")
            retry.clicked.connect(lambda: self._retry_page(spec, index, page))
            layout.addWidget(retry)
            return page

    def _retry_page(self, spec, index: int, old: QWidget) -> None:
        page = self._load_page(spec, index)
        current = self.stack.currentIndex()
        self.stack.removeWidget(old)
        self.stack.insertWidget(index, page)
        self.stack.setCurrentIndex(current)
        self._wire_mode(index, page)
        old.deleteLater()

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        self.sidebar = sidebar
        sidebar.setObjectName("Sidebar")

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(14, 16, 14, 14)
        self.sidebar_layout = layout
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(32, 32))
        header.addWidget(logo)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)
        brand = QLabel(APP_NAME)
        brand.setObjectName("Brand")
        brand.setStyleSheet("font-size: 16px; font-weight: 700;")
        subtitle = QLabel("v2 自动化交易工作台")
        subtitle.setObjectName("BrandSub")
        subtitle.setStyleSheet("font-size: 11px;")
        title_col.addWidget(brand)
        title_col.addWidget(subtitle)
        header.addLayout(title_col, 1)
        layout.addLayout(header)
        layout.addSpacing(12)
        self.brand_widgets = [logo, brand, subtitle]

        layout.addWidget(self.nav, 1)
        self.connection_indicator = ConnectionIndicator(sidebar)
        layout.addWidget(self.connection_indicator)
        return sidebar

    def toggle_sidebar(self) -> None:
        if not self.sidebar_collapsed:
            self._sidebar_expanded_size = self.workspace_split.sizes()[0]
        self.sidebar_collapsed = not self.sidebar_collapsed
        collapsed = self.sidebar_collapsed
        self.sidebar.setVisible(not collapsed)
        self.nav.setVisible(not collapsed)
        self.connection_indicator.setVisible(not collapsed)
        self.sidebar_toggle.setToolTip("展开侧边栏" if collapsed else "收起侧边栏")
        if not collapsed:
            expanded = max(160, min(280, getattr(self, "_sidebar_expanded_size", 200)))
            self.workspace_split.setSizes([expanded, max(500, self.width() - expanded)])
