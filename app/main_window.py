"""主窗口：一体化深色自定义标题栏（对标 Antigravity）+ 可完全收起侧边栏 + 页面区 + 状态栏。"""

from __future__ import annotations

import ctypes
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QIcon, QMouseEvent, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app import APP_NAME, APP_SUBTITLE, perf_engine
from app.branding import ASSETS, app_icon
from app.expandable import refresh_expand_buttons
from app.observations import ConnectionIndicator
from app.pages import PAGES
from app.settings_dialog import SettingsDialog
from app.startup_animation import StartupRevealOverlay
from app.system_audit import SystemAuditDialog
from app.theme import get_theme_tokens, is_light_theme, tinted_svg_icon
from app.tray import ExitConfirmDialog, WindowTray
from app.ui_settings import DEFAULT_NAV_ORDER, load_ui_settings, save_ui_settings
from trader.compute_pool import shutdown_process_pool
from trader.generation_manager import GenerationManager
from trader.system_audit import build_audit_ai_brief, record_adjustment_entry, run_system_health_audit

MODE_TEXT = "模拟盘 DEMO · 已停止"

TITLEBAR_STYLE = ""

_NAV_ICONS: dict[str, str] = {
    "auto_trader": "nav-trader.svg",
    "selector_lab": "nav-selector.svg",
    "okx_trade": "nav-kline.svg",
    "batch": "nav-batch.svg",
}


def _apply_windows_rounded_corners(win: QWidget) -> None:
    """Enable native Windows 11 rounded corners and theme-matched DWM frame safely."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(win.winId())
        dwmapi = ctypes.windll.dwmapi
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        dark = ctypes.c_int(0 if is_light_theme() else 1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        round_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref))
    except Exception:  # noqa: BLE001
        pass


_EDGE_WATCH_EVENTS = frozenset(
    {
        QEvent.Type.HoverMove,
        QEvent.Type.MouseMove,
        QEvent.Type.MouseButtonPress,
        QEvent.Type.Leave,
    }
)


class _WindowEdgeFilter(QObject):
    """Smooth frameless window edge resize in normal mode; suppresses edge resize arrows when maximized."""

    def __init__(self, win: MainWindow) -> None:
        super().__init__(win)
        self._win = win
        self._active = False

    def reset_cursor(self) -> None:
        if self._active:
            self._win.unsetCursor()
            self._active = False
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()

    def eventFilter(self, obj: object, event: QEvent) -> bool:
        etype = event.type()
        if etype not in _EDGE_WATCH_EVENTS:
            return False
        if self._win.isMaximized():
            if self._active:
                self.reset_cursor()
            return False
        if not isinstance(obj, QWidget) or obj.window() is not self._win:
            return False
        if QApplication.activeModalWidget() is not None:
            if self._active:
                self.reset_cursor()
            return False
        if etype == QEvent.Type.Leave:
            if obj is self._win:
                self.reset_cursor()
            return False
        if obj.metaObject().className() == "QSplitterHandle":
            self.reset_cursor()
            return False

        pos = self._win.mapFromGlobal(QCursor.pos())
        if isinstance(obj, QToolButton) and pos.y() > 3 and pos.x() < self._win.width() - 3:
            self.reset_cursor()
            return False

        edges = self._win._edges_at(pos)
        if etype in (QEvent.Type.HoverMove, QEvent.Type.MouseMove):
            if edges in (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge):
                self._win.setCursor(Qt.CursorShape.SizeFDiagCursor)
                self._active = True
            elif edges in (Qt.Edge.RightEdge | Qt.Edge.TopEdge, Qt.Edge.LeftEdge | Qt.Edge.BottomEdge):
                self._win.setCursor(Qt.CursorShape.SizeBDiagCursor)
                self._active = True
            elif edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
                self._win.setCursor(Qt.CursorShape.SizeHorCursor)
                self._active = True
            elif edges in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
                self._win.setCursor(Qt.CursorShape.SizeVerCursor)
                self._active = True
            else:
                self.reset_cursor()
            return False

        if (
            etype == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
            and edges
        ):
            handle = self._win.windowHandle()
            if handle is not None and handle.startSystemResize(edges):
                event.accept()
                return True
        return False


class _BrandLogoLabel(QLabel):
    """Clickable 5-square brand mark supporting single-click expand and double-click system audit."""

    clicked = Signal()
    double_clicked = Signal(QPoint)

    def __init__(self, parent: QWidget | None = None, *, single_click_enabled: bool = False) -> None:
        super().__init__(parent)
        self._single_click_enabled = single_click_enabled
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(180)
        self._click_timer.timeout.connect(self.clicked.emit)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (
            self._single_click_enabled
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self._click_timer.start()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._click_timer.stop()
            self.double_clicked.emit(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def _morph_ease_quint(t: float) -> float:
    x = 0.0 if t <= 0.0 else (1.0 if t >= 1.0 else t)
    if x < 0.5:
        return 16.0 * x * x * x * x * x
    u = -2.0 * x + 2.0
    return 1.0 - (u * u * u * u * u) / 2.0


class _LogoMorphOverlay(QWidget):
    """Smoothly morphs the 5-square logo between sidebar (56x56) and titlebar (24x24)."""

    def __init__(
        self,
        owner: MainWindow,
        start_rect: QRectF,
        end_rect: QRectF,
        *,
        on_progress: Callable[[float], None],
        on_done: Callable[[], None],
        duration_ms: float = 260.0,
    ) -> None:
        super().__init__(owner)
        self._owner = owner
        self._start = start_rect
        self._end = end_rect
        self._on_progress = on_progress
        self._on_done = on_done
        self._duration = max(80.0, float(duration_ms))
        self._progress = 0.0
        self._done = False
        self._pixmap = app_icon().pixmap(128, 128)
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._tick)

        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setGeometry(owner.rect())

        if QApplication.platformName() == "offscreen":
            self.finalize_immediately()
            return
        self.show()
        self.raise_()
        self._clock.start()
        self._timer.start()

    def _tick(self) -> None:
        raw = min(1.0, float(self._clock.elapsed()) / self._duration)
        self._progress = _morph_ease_quint(raw)
        self._on_progress(self._progress)
        self.update()
        if raw >= 1.0:
            self.finalize_immediately()

    def finalize_immediately(self) -> None:
        if self._done:
            return
        self._done = True
        self._timer.stop()
        self._progress = 1.0
        self._on_progress(1.0)
        self.hide()
        self._on_done()
        self.deleteLater()

    def paintEvent(self, _event) -> None:
        if self._pixmap.isNull():
            return
        t = self._progress
        rx = self._start.x() + (self._end.x() - self._start.x()) * t
        ry = self._start.y() + (self._end.y() - self._start.y()) * t
        rw = self._start.width() + (self._end.width() - self._start.width()) * t
        rh = self._start.height() + (self._end.height() - self._start.height()) * t
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.drawPixmap(QRectF(rx, ry, rw, rh), self._pixmap, QRectF(self._pixmap.rect()))
        p.end()


class _ReorderableNavList(QListWidget):
    """Sidebar nav list supporting internal drag-and-drop reordering of the 4 pages."""

    order_changed = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setMovement(QListView.Movement.Snap)

    def dropEvent(self, event) -> None:
        super().dropEvent(event)
        order = [
            str(self.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self.count())
            if self.item(i) is not None and self.item(i).data(Qt.ItemDataRole.UserRole)
        ]
        if order:
            self.order_changed.emit(order)


class _DraggableTopNavBtn(QPushButton):
    """Top bar navigation pill supporting click-to-switch AND horizontal drag-to-reorder."""

    def __init__(self, page_key: str, text: str, bar: _TitleBar) -> None:
        super().__init__(text, bar)
        self.page_key = page_key
        self._bar = bar
        self._press_pos = QPoint()
        self._dragged = False

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
            self._dragged = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (event.buttons() & Qt.MouseButton.LeftButton) and not self._press_pos.isNull():
            dist = (event.position().toPoint() - self._press_pos).manhattanLength()
            if self._dragged or dist >= max(6, QApplication.startDragDistance()):
                if not self._dragged:
                    self._dragged = True
                    self.setDown(False)
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self._bar._handle_nav_drag(self, event.globalPosition().toPoint())
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.unsetCursor()
        if self._dragged and event.button() == Qt.MouseButton.LeftButton:
            self._dragged = False
            self.setDown(False)
            self._bar._commit_nav_drag()
            event.accept()
            return
        self._dragged = False
        super().mouseReleaseEvent(event)


class _TitleBar(QFrame):
    """Sleek custom title bar with animated brand docking, aligned nav pills, and drag reordering."""

    def __init__(self, owner: MainWindow) -> None:
        super().__init__(owner)
        self._owner = owner
        self.setObjectName("TitleBar")
        self.setFixedHeight(40)
        self._drag_pos: QPoint | None = None
        self._max_drag_start: QPoint | None = None
        self._max_drag_ratio: float = 0.5

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 0, 0)
        lay.setSpacing(0)

        # Sidebar toggle button (clean borderless icon right at top-left)
        self.sidebar_toggle = QToolButton(self)
        self.sidebar_toggle.setObjectName("TitleIconBtn")
        icon_path = ASSETS / "sidebar-toggle.svg"
        if icon_path.exists():
            self.sidebar_toggle.setIcon(tinted_svg_icon(icon_path, size=16))
        else:
            self.sidebar_toggle.setText("◧")
        self.sidebar_toggle.setToolTip("收起侧边栏")
        self.sidebar_toggle.setFixedSize(30, 28)
        self.sidebar_toggle.clicked.connect(owner.toggle_sidebar)
        lay.addWidget(self.sidebar_toggle)

        # Hidden history buttons kept for keyboard/code compatibility (no visible < / > arrows)
        self.btn_back = QToolButton(self)
        self.btn_back.setVisible(False)
        self.btn_back.setEnabled(False)
        self.btn_back.clicked.connect(owner.navigate_back)
        self.btn_fwd = QToolButton(self)
        self.btn_fwd.setVisible(False)
        self.btn_fwd.setEnabled(False)
        self.btn_fwd.clicked.connect(owner.navigate_forward)

        # Dynamic spacer aligns top nav pills with sidebar splitter border when expanded, and tucks left when collapsed
        self._nav_lead_spacer = QWidget(self)
        self._nav_lead_spacer.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._nav_lead_spacer.setFixedWidth(180)
        lay.addWidget(self._nav_lead_spacer)

        # Docked compact app mark (ONLY visible after collapsing sidebar; single-click expands, double-click audits)
        self.brand_ico = _BrandLogoLabel(self, single_click_enabled=True)
        self.brand_ico.setFixedSize(24, 24)
        self.brand_ico.setPixmap(app_icon().pixmap(24, 24))
        self.brand_ico.setToolTip("单击：展开侧边栏 | 双击：系统综合运行体检、漏洞审计与重播启动动画")
        self.brand_ico.clicked.connect(lambda: owner.toggle_sidebar() if owner.sidebar_collapsed else None)
        self.brand_ico.double_clicked.connect(owner.open_brand_audit_menu)
        self.brand_ico.setVisible(False)
        lay.addWidget(self.brand_ico)

        self._brand_ico_gap = QWidget(self)
        self._brand_ico_gap.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._brand_ico_gap.setFixedWidth(8)
        self._brand_ico_gap.setVisible(False)
        lay.addWidget(self._brand_ico_gap)

        self.breadcrumb = QLabel(PAGES[0].title or "K线行情", self)
        self.breadcrumb.setObjectName("TitleBreadcrumb")
        self.breadcrumb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.breadcrumb.setVisible(False)

        # Clean top navigation pills (draggable to reorder; always synced with sidebar nav)
        self._nav_container = QWidget(self)
        self._nav_layout = QHBoxLayout(self._nav_container)
        self._nav_layout.setContentsMargins(0, 0, 0, 0)
        self._nav_layout.setSpacing(6)
        self._btn_by_key: dict[str, _DraggableTopNavBtn] = {}
        self.top_nav_buttons: list[_DraggableTopNavBtn] = []
        spec_by_key = {s.key: s for s in PAGES}
        for key in owner._nav_order:
            spec = spec_by_key[key]
            if spec.key == "okx_trade":
                btn = _DraggableTopNavBtn(spec.key, "", self)
                btn.setIcon(QIcon(str(ASSETS / "nav-kline.svg")))
                btn.setIconSize(QSize(26, 18))
                btn.setToolTip("K线行情与手动下单（可左右拖动调整顺序）")
            else:
                btn = _DraggableTopNavBtn(spec.key, spec.title, self)
                btn.setToolTip(f"{spec.title}（可左右拖动调整顺序）")
            btn.setObjectName("TopNavBtn")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda checked=False, k=spec.key: owner.select_page_by_key(k))
            self._btn_by_key[spec.key] = btn
            self.top_nav_buttons.append(btn)
            self._nav_layout.addWidget(btn)
        lay.addWidget(self._nav_container)

        lay.addStretch(1)

        # Hardware / GPU acceleration badge & profile switcher
        self.perf_btn = QPushButton(self)
        self.perf_btn.setObjectName("TitlePerfBtn")
        self.perf_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.perf_btn.clicked.connect(self._open_perf_menu)
        self.refresh_perf_badge()
        lay.addWidget(self.perf_btn)
        lay.addSpacing(4)

        # Settings Center button
        self.settings_btn = QPushButton(" 设置", self)
        self.settings_btn.setObjectName("TitleSettingsBtn")
        self.settings_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.settings_btn.setToolTip("打开应用设置中心（主题配色 · 硬件加速 · 行情与窗口行为）")
        gear_svg = ASSETS / "icon-settings.svg"
        if gear_svg.is_file():
            self.settings_btn.setIcon(tinted_svg_icon(gear_svg, size=14))
            self.settings_btn.setIconSize(QSize(14, 14))
        self.settings_btn.clicked.connect(owner.open_settings)
        lay.addWidget(self.settings_btn)
        lay.addSpacing(6)

        # Subtle mode status pill
        self.mode_pill = QLabel(MODE_TEXT, self)
        self.mode_pill.setObjectName("TitleModePill")
        self.mode_pill.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.mode_pill)
        lay.addSpacing(8)

        # Native-sized dark window controls (Minimize / Maximize / Close)
        self.btn_min = QToolButton(self)
        self.btn_min.setObjectName("WinBtn")
        self.btn_min.setText("─")
        self.btn_min.setToolTip("最小化")
        self.btn_min.setFixedSize(46, 40)
        self.btn_min.clicked.connect(owner.showMinimized)
        lay.addWidget(self.btn_min)

        self.btn_max = QToolButton(self)
        self.btn_max.setObjectName("WinBtn")
        self.btn_max.setText("□")
        self.btn_max.setToolTip("最大化")
        self.btn_max.setFixedSize(46, 40)
        self.btn_max.clicked.connect(owner.toggle_maximize)
        lay.addWidget(self.btn_max)

        self.btn_close = QToolButton(self)
        self.btn_close.setObjectName("WinCloseBtn")
        self.btn_close.setText("✕")
        self.btn_close.setToolTip("关闭")
        self.btn_close.setFixedSize(46, 40)
        self.btn_close.clicked.connect(owner.close)
        lay.addWidget(self.btn_close)

    def set_nav_lead_width(self, width_px: int) -> None:
        self._nav_lead_spacer.setFixedWidth(max(8, int(width_px)))

    def sync_expanded_state(self, collapsed: bool, sidebar_width: int) -> None:
        if collapsed:
            self.brand_ico.setVisible(True)
            self._brand_ico_gap.setVisible(True)
            self._nav_lead_spacer.setFixedWidth(8)
        else:
            self.brand_ico.setVisible(False)
            self._brand_ico_gap.setVisible(False)
            self._nav_lead_spacer.setFixedWidth(max(8, int(sidebar_width) - 38))

    def _apply_nav_button_widgets_order(self) -> None:
        while self._nav_layout.count():
            self._nav_layout.takeAt(0)
        for b in self.top_nav_buttons:
            self._nav_layout.addWidget(b)

    def _handle_nav_drag(self, btn: _DraggableTopNavBtn, global_pt: QPoint) -> None:
        if btn not in self.top_nav_buttons:
            return
        local_x = self._nav_container.mapFromGlobal(global_pt).x()
        idx = self.top_nav_buttons.index(btn)
        if idx > 0 and local_x < self.top_nav_buttons[idx - 1].geometry().center().x():
            self.top_nav_buttons[idx - 1], self.top_nav_buttons[idx] = (
                self.top_nav_buttons[idx],
                self.top_nav_buttons[idx - 1],
            )
            self._apply_nav_button_widgets_order()
        elif (
            idx < len(self.top_nav_buttons) - 1
            and local_x > self.top_nav_buttons[idx + 1].geometry().center().x()
        ):
            self.top_nav_buttons[idx + 1], self.top_nav_buttons[idx] = (
                self.top_nav_buttons[idx],
                self.top_nav_buttons[idx + 1],
            )
            self._apply_nav_button_widgets_order()

    def _commit_nav_drag(self) -> None:
        self._owner.apply_nav_order([b.page_key for b in self.top_nav_buttons], persist=True)

    def rebuild_nav_order(self, order: list[str], active_key: str) -> None:
        self.top_nav_buttons = [self._btn_by_key[k] for k in order if k in self._btn_by_key]
        self._apply_nav_button_widgets_order()
        self.sync_active_page_key(active_key)

    def refresh_perf_badge(self) -> None:
        badge, tip = perf_engine.status_badge_text()
        self.perf_btn.setText(badge)
        self.perf_btn.setToolTip(tip)

    def _open_perf_menu(self) -> None:
        cur = perf_engine.get_profile()
        t = get_theme_tokens()
        menu = QMenu(self)
        menu.setObjectName("PerfMenu")
        menu.setStyleSheet(
            f"QMenu {{ background: {t['popup']}; color: {t['text']}; border: 1px solid {t['border_strong']}; "
            "border-radius: 8px; padding: 4px; }"
            "QMenu::item { padding: 6px 14px; border-radius: 5px; }"
            f"QMenu::item:selected {{ background: {t['sel_bg']}; color: {t['accent_text']}; }}"
        )
        options = [
            ("eco", "节能低占用（25fps + 2并发核）"),
            ("auto", "智能动态（推荐 · 自动避让系统负载）"),
            ("boost", "高性能加速（60fps GPU + 最高50%核心）"),
            ("turbo", "极速模式（90fps GPU + 最高75%核心）"),
            ("max", "满载狂暴（120fps GPU + 全力核心并发）"),
        ]
        for key, label in options:
            prefix = "✓  " if key == cur else "     "
            act = menu.addAction(prefix + label)
            act.triggered.connect(lambda _chk=False, k=key: self._owner.set_perf_profile(k))
        menu.exec(self.perf_btn.mapToGlobal(QPoint(0, self.perf_btn.height() + 4)))

    def sync_active_page_key(self, page_key: str) -> None:
        for btn in self.top_nav_buttons:
            btn.setChecked(btn.page_key == page_key)
        spec = next((s for s in PAGES if s.key == page_key), None)
        if spec is not None:
            self.breadcrumb.setText(spec.title or "K线行情与手动下单")

    def sync_active_page(self, index: int) -> None:
        if 0 <= index < len(PAGES):
            self.sync_active_page_key(PAGES[index].key)

    def sync_max_button(self, maximized: bool) -> None:
        self.btn_max.setText("❐" if maximized else "□")
        self.btn_max.setToolTip("还原" if maximized else "最大化")

    def _is_interactive_child(self, pos: QPoint) -> bool:
        child = self.childAt(pos)
        return isinstance(child, (QToolButton, QPushButton, _BrandLogoLabel))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._is_interactive_child(event.position().toPoint()):
            if self._owner._edges_at(self._owner.mapFromGlobal(event.globalPosition().toPoint())):
                super().mousePressEvent(event)
                return
            if self._owner.isMaximized():
                self._max_drag_start = event.globalPosition().toPoint()
                self._max_drag_ratio = max(0.1, min(0.9, event.position().x() / max(1, self.width())))
                event.accept()
                return
            handle = self._owner.windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self._drag_pos = event.globalPosition().toPoint() - self._owner.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._max_drag_start is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            gp = event.globalPosition().toPoint()
            if (gp - self._max_drag_start).manhattanLength() >= QApplication.startDragDistance():
                self._max_drag_start = None
                self._owner.showNormal()
                new_w = max(600, self._owner.width())
                self._owner.move(gp.x() - int(new_w * self._max_drag_ratio), max(0, gp.y() - 18))
                handle = self._owner.windowHandle()
                if handle is not None and handle.startSystemMove():
                    event.accept()
                    return
                self._drag_pos = gp - self._owner.frameGeometry().topLeft()
                event.accept()
                return
        if self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            if self._owner.isMaximized():
                self._owner.showNormal()
            self._owner.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        self._max_drag_start = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._is_interactive_child(event.position().toPoint()):
            self._owner.toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    _RESIZE_MARGIN = 6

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

        self.nav = _ReorderableNavList()
        self.nav.setObjectName("Nav")
        self.nav.setIconSize(QSize(20, 18))
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stack = QStackedWidget()

        self.env_path = env_path
        self.sidebar_collapsed = False
        self._logo_morph: _LogoMorphOverlay | None = None
        self._unloaded_pages: set[int] = set()
        self._queued_pages: set[int] = set()
        self._nav_history: list[int] = []
        self._nav_pos: int = -1
        self._nav_jumping: bool = False
        self._dwm_applied: bool = False

        if start_page == "research":
            start_page = "selector_lab"
        elif start_page == "data":
            start_page = "batch"
        self._page_specs_by_key = {spec.key: spec for spec in PAGES}
        self._page_index_by_key = {spec.key: idx for idx, spec in enumerate(PAGES)}
        self._nav_order: list[str] = list(load_ui_settings().nav_order)
        start_key = start_page if start_page in self._page_index_by_key else PAGES[0].key
        initial = self._page_index_by_key[start_key]

        for idx, spec in enumerate(PAGES):
            if lazy_pages and idx != initial:
                page = QWidget()
                page.setObjectName("DeferredPage")
                disp_title = spec.title or "K线行情与手动下单"
                QVBoxLayout(page).addWidget(QLabel("正在打开 " + disp_title + "…"))
                self._unloaded_pages.add(idx)
            else:
                page = self._load_page(spec, idx)
            self.stack.addWidget(page)

        self._populate_sidebar_nav_items(active_key=start_key)
        self.nav.order_changed.connect(lambda order: self.apply_nav_order(order, persist=True))

        # Unified frame container: Custom dark TitleBar + Workspace Splitter
        shell = QWidget()
        shell.setObjectName("WindowShell")
        shell.setMouseTracking(True)
        self._shell_layout = QVBoxLayout(shell)
        self._shell_layout.setContentsMargins(1, 1, 1, 1)
        self._shell_layout.setSpacing(0)

        self.title_bar = _TitleBar(self)
        self.sidebar_toggle = self.title_bar.sidebar_toggle
        self._shell_layout.addWidget(self.title_bar)

        sidebar = self._build_sidebar()
        sidebar.setMinimumWidth(206)
        sidebar.setMaximumWidth(300)

        self.workspace_split = QSplitter(Qt.Orientation.Horizontal)
        self.workspace_split.setHandleWidth(4)
        self.workspace_split.setChildrenCollapsible(False)
        self.workspace_split.addWidget(sidebar)
        self.workspace_split.addWidget(self.stack)
        self.workspace_split.setSizes([218, 1242])
        self.workspace_split.splitterMoved.connect(lambda _p, _i: self._sync_titlebar_nav_alignment())
        self._shell_layout.addWidget(self.workspace_split, 1)
        self.setCentralWidget(shell)
        self.title_bar.sync_expanded_state(False, 218)

        self.mode_label = QLabel(MODE_TEXT)
        self.mode_label.setObjectName("ModeLabel")
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().addPermanentWidget(self.mode_label)

        self.nav.currentRowChanged.connect(self._on_nav_row_changed)
        init_row = self._nav_row_for_key(start_key)
        self.nav.setCurrentRow(init_row)
        self._select_page(initial)

        for index in range(self.stack.count()):
            self._wire_mode(index, self.stack.widget(index))
        self.tray = WindowTray(self)

        self._perf_timer = QTimer(self)
        self._perf_timer.setInterval(4000)
        self._perf_timer.timeout.connect(self._on_perf_timer)
        self._perf_timer.start()

        self._edge_filter = _WindowEdgeFilter(self)
        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.installEventFilter(self._edge_filter)

    def _on_perf_timer(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.title_bar.refresh_perf_badge()
            perf_engine.sync_thread_pool()

    def refresh_theme_assets(self) -> None:
        """Re-tint nav/titlebar/expand SVG icons and DWM frame when switching dark/light themes."""
        for i in range(self.nav.count()):
            item = self.nav.item(i)
            key = item.data(Qt.ItemDataRole.UserRole)
            if str(key) == "okx_trade":
                item.setIcon(QIcon(str(ASSETS / "nav-kline.svg")))
                continue
            nav_icon_name = _NAV_ICONS.get(str(key))
            if nav_icon_name and (ASSETS / nav_icon_name).is_file():
                item.setIcon(tinted_svg_icon(ASSETS / nav_icon_name, size=16))
        kline_btn = self.title_bar._btn_by_key.get("okx_trade")
        if kline_btn is not None:
            kline_btn.setIcon(QIcon(str(ASSETS / "nav-kline.svg")))
        if (ASSETS / "sidebar-toggle.svg").is_file():
            self.title_bar.sidebar_toggle.setIcon(tinted_svg_icon(ASSETS / "sidebar-toggle.svg", size=16))
        if (ASSETS / "icon-settings.svg").is_file():
            self.title_bar.settings_btn.setIcon(tinted_svg_icon(ASSETS / "icon-settings.svg", size=14))
        refresh_expand_buttons(self)
        if self._dwm_applied:
            _apply_windows_rounded_corners(self)
        for i in range(self.stack.count()):
            page = self.stack.widget(i)
            chart = getattr(page, "chart", None)
            if chart is not None and hasattr(chart, "update"):
                chart.update()

    def open_settings(self) -> None:
        dlg = SettingsDialog(self, version_text="v2.0.20")
        dlg.exec()
        self.title_bar.refresh_perf_badge()

    def play_startup_animation(self, *, force: bool = False) -> StartupRevealOverlay | None:
        """Play the in-window 5-phase CryptoQuant startup reveal animation."""
        if not force and QApplication.platformName() == "offscreen":
            return None
        prev = getattr(self, "_startup_overlay", None)
        if prev is not None:
            try:
                prev.stop_and_finish()
            except Exception:  # noqa: BLE001
                pass
        overlay = StartupRevealOverlay(self, auto_start=True)
        self._startup_overlay = overlay
        overlay.finished.connect(lambda: setattr(self, "_startup_overlay", None))
        return overlay

    def open_brand_audit_menu(self, global_pos: QPoint | None = None, *, exec_menu: bool = True) -> QMenu:
        """Show popup menu on brand logo double-click: audit modal, history, or Antigravity deep analysis."""
        t = get_theme_tokens()
        menu = QMenu(self)
        menu.setObjectName("BrandAuditMenu")
        menu.setStyleSheet(
            f"QMenu {{ background: {t['popup']}; color: {t['text']}; border: 1px solid {t['border_strong']}; "
            "border-radius: 8px; padding: 6px; }"
            "QMenu::item { padding: 7px 14px; border-radius: 5px; }"
            f"QMenu::item:selected {{ background: {t['sel_bg']}; color: {t['accent_text']}; }}"
        )
        act_audit = menu.addAction("系统综合运行体检与漏洞审计（含综合调整历史）")
        act_audit.triggered.connect(lambda: self.open_system_audit(initial_tab=0))
        act_hist = menu.addAction("查看综合调整历史记录")
        act_hist.triggered.connect(lambda: self.open_system_audit(initial_tab=1))
        menu.addSeparator()
        act_agy = menu.addAction("生成体检简报 · 唤起 Antigravity 深度分析")
        act_agy.triggered.connect(self.launch_system_audit_in_antigravity)
        menu.addSeparator()
        act_anim = menu.addAction("重播启动动画")
        act_anim.triggered.connect(lambda: self.play_startup_animation(force=True))

        anchor_w = self.title_bar.brand_ico if self.title_bar.brand_ico.isVisible() else self.sidebar_logo
        anchor = global_pos or anchor_w.mapToGlobal(QPoint(0, anchor_w.height() + 4))
        if exec_menu and QApplication.platformName() != "offscreen":
            menu.exec(anchor)
        return menu

    def open_system_audit(self, *, initial_tab: int = 0) -> None:
        dlg = SystemAuditDialog(self, initial_tab=initial_tab)
        dlg.exec()

    def launch_system_audit_in_antigravity(self) -> dict:
        from app.antigravity_bridge import launch_or_focus_antigravity
        from app.dialogs import show_notice

        audit = run_system_health_audit()
        brief_path, prompt = build_audit_ai_brief(audit)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(prompt)
        target_win = load_ui_settings().upgrade_antigravity_window
        is_offscreen = QApplication.platformName() == "offscreen"
        agy_status, agy_detail = (
            ("offscreen", target_win) if is_offscreen else launch_or_focus_antigravity(target_win)
        )
        if not is_offscreen and agy_status not in {"focused", "launched"}:
            show_notice(
                self,
                title="体检简报已复制剪贴板",
                headline=f"综合健康评分：{audit['health_score']}/100（高危 {audit['high_count']} / 中危 {audit['medium_count']}）",
                body=(
                    f"未能自动将 Antigravity 切到最前（{agy_detail}）。\n"
                    f"体检简报与分析指令已复制到剪贴板，请切到「{target_win}」按 Ctrl+V 发送即可。\n"
                    f"报告路径：{brief_path}"
                ),
                tone="info",
            )
        return {
            "status": agy_status,
            "brief_path": str(brief_path),
            "target_window": target_win,
            "audit": audit,
        }

    def set_perf_profile(self, profile: str) -> None:
        perf_engine.set_profile(profile)
        perf_engine.sync_thread_pool(profile)
        self.title_bar.refresh_perf_badge()
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            chart = getattr(w, "chart", None)
            if chart is not None and hasattr(chart, "sync_perf_interval"):
                chart.sync_perf_interval()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._dwm_applied:
            self._dwm_applied = True
            _apply_windows_rounded_corners(self)
        self._sync_titlebar_nav_alignment()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.WindowStateChange:
            is_max = self.isMaximized()
            edge_flt = getattr(self, "_edge_filter", None)
            if edge_flt is not None:
                edge_flt.reset_cursor()
            self.unsetCursor()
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

    def _populate_sidebar_nav_items(self, *, active_key: str) -> None:
        self.nav.blockSignals(True)
        try:
            self.nav.clear()
            for key in self._nav_order:
                spec = self._page_specs_by_key.get(key)
                if spec is None:
                    continue
                if spec.key == "okx_trade":
                    item = QListWidgetItem("")
                    item.setToolTip("K线行情与手动下单（可上下拖动调整顺序）")
                    item.setIcon(QIcon(str(ASSETS / "nav-kline.svg")))
                else:
                    item = QListWidgetItem(spec.title)
                    item.setToolTip(f"{spec.title}（可上下拖动调整顺序）")
                    nav_icon_name = _NAV_ICONS.get(spec.key)
                    if nav_icon_name and (ASSETS / nav_icon_name).is_file():
                        item.setIcon(tinted_svg_icon(ASSETS / nav_icon_name, size=16))
                item.setData(Qt.ItemDataRole.UserRole, spec.key)
                self.nav.addItem(item)
            row = self._nav_row_for_key(active_key)
            if row >= 0:
                self.nav.setCurrentRow(row)
        finally:
            self.nav.blockSignals(False)

    def _nav_row_for_key(self, page_key: str) -> int:
        for i in range(self.nav.count()):
            it = self.nav.item(i)
            if it is not None and str(it.data(Qt.ItemDataRole.UserRole)) == page_key:
                return i
        return 0 if self.nav.count() > 0 else -1

    def _on_nav_row_changed(self, row: int) -> None:
        if row < 0 or row >= self.nav.count():
            return
        it = self.nav.item(row)
        if it is None:
            return
        key = str(it.data(Qt.ItemDataRole.UserRole) or "")
        stack_idx = self._page_index_by_key.get(key, -1)
        if stack_idx >= 0:
            self._select_page(stack_idx)

    def select_page_by_key(self, page_key: str) -> None:
        row = self._nav_row_for_key(page_key)
        if row >= 0:
            self.nav.setCurrentRow(row)

    def apply_nav_order(self, order: list[str], *, persist: bool = True) -> list[str]:
        clean: list[str] = []
        for k in order:
            ks = str(k or "").strip()
            if ks in DEFAULT_NAV_ORDER and ks not in clean:
                clean.append(ks)
        for k in DEFAULT_NAV_ORDER:
            if k not in clean:
                clean.append(k)
        self._nav_order = clean
        cur_idx = self.stack.currentIndex()
        active_key = PAGES[cur_idx].key if 0 <= cur_idx < len(PAGES) else clean[0]
        self._populate_sidebar_nav_items(active_key=active_key)
        self.title_bar.rebuild_nav_order(clean, active_key)
        if persist:
            ui = load_ui_settings()
            save_ui_settings(replace(ui, nav_order=list(clean)))
        return list(clean)

    def navigate_back(self) -> None:
        if self._nav_pos > 0:
            self._nav_pos -= 1
            self._nav_jumping = True
            try:
                target_idx = self._nav_history[self._nav_pos]
                self.select_page_by_key(PAGES[target_idx].key)
            finally:
                self._nav_jumping = False
            self._sync_history_buttons()

    def navigate_forward(self) -> None:
        if 0 <= self._nav_pos < len(self._nav_history) - 1:
            self._nav_pos += 1
            self._nav_jumping = True
            try:
                target_idx = self._nav_history[self._nav_pos]
                self.select_page_by_key(PAGES[target_idx].key)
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
        else:
            page = self.stack.widget(index)
            if page is not None and hasattr(page, "upgrade_hub"):
                page.upgrade_hub.refresh_all()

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
        cur_idx = self._page_index_by_key.get(
            str(self.nav.currentItem().data(Qt.ItemDataRole.UserRole)) if self.nav.currentItem() else PAGES[0].key,
            0,
        )
        self.stack.setCurrentIndex(cur_idx)
        old.deleteLater()

    def closeEvent(self, event) -> None:
        tray = getattr(self, "tray", None)
        is_offscreen = QApplication.platformName() == "offscreen"
        if not is_offscreen and tray is not None and not tray.exiting and tray.available():
            action = load_ui_settings().close_action
            if action == "tray":
                if tray.hide_window():
                    event.ignore()
                    return
            elif action == "ask":
                choice = tray.prompt_exit()
                if choice == ExitConfirmDialog.ACTION_TRAY:
                    if tray.hide_window():
                        event.ignore()
                        return
                elif choice != ExitConfirmDialog.ACTION_QUIT:
                    event.ignore()
                    return
                tray.exiting = True
        perf_t = getattr(self, "_perf_timer", None)
        if perf_t is not None:
            perf_t.stop()
        edge_flt = getattr(self, "_edge_filter", None)
        if edge_flt is not None:
            app_inst = QApplication.instance()
            if app_inst is not None:
                app_inst.removeEventFilter(edge_flt)
            edge_flt.reset_cursor()
        stack = getattr(self, "stack", None)
        if stack is not None:
            for i in range(stack.count()):
                w = stack.widget(i)
                if hasattr(w, "engine") and getattr(w.engine, "running", False):
                    w.engine.stop()
        if tray is not None:
            tray.icon.hide()
        shutdown_process_pool()
        event.accept()

    def _set_mode_text(self, text: str) -> None:
        self.mode_label.setText(text)
        self.title_bar.mode_pill.setText(text)

    def _wire_mode(self, index: int, page: QWidget) -> None:
        if hasattr(page, "mode_changed"):
            page.mode_changed.connect(
                lambda text: self._set_mode_text(text) if self.stack.currentIndex() == index else None
            )
        if hasattr(page, "upgrade_hub") and hasattr(page.upgrade_hub, "generation_evolved"):
            page.upgrade_hub.generation_evolved.connect(self._on_generation_evolved)

    def _on_generation_evolved(self, gen_id: str = "") -> None:
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            if w is None:
                continue
            if hasattr(w, "reload_generations"):
                w.reload_generations(preserve_selected=False)
            if hasattr(w, "_reload_generations"):
                w._reload_generations(preserve_current=False, select_gen_id=gen_id or None)
            if hasattr(w, "on_generation_updated"):
                w.on_generation_updated(gen_id or None)
            if hasattr(w, "reload_generation_badge"):
                w.reload_generation_badge(gen_id or None)
        try:
            gen = GenerationManager().get_generation(gen_id or None)
            aud = run_system_health_audit()
            record_adjustment_entry(
                entry_id=f"evo_{gen.gen_id}",
                kind="量策代数进化",
                title=f"策略升级：{gen.display_title()}",
                changes_summary=gen.label,
                notes=gen.notes,
                audit=aud,
            )
        except Exception:  # noqa: BLE001
            pass

    def _get_auto_trader_engine(self):
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            if hasattr(w, "engine"):
                return w.engine
        return None

    def _load_page(self, spec, index: int) -> QWidget:
        try:
            if spec.key == "okx_trade":
                kwargs = {"engine_provider": self._get_auto_trader_engine}
                if self.env_path is not None:
                    kwargs["env_path"] = self.env_path
                return spec.factory(**kwargs)
            if spec.key in {"auto_trader", "selector_lab"} and self.env_path is not None:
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
        header.setContentsMargins(2, 0, 2, 0)
        logo = _BrandLogoLabel()
        logo.setFixedSize(56, 56)
        logo.setPixmap(app_icon().pixmap(56, 56))
        sp_logo = logo.sizePolicy()
        sp_logo.setRetainSizeWhenHidden(True)
        logo.setSizePolicy(sp_logo)
        logo.setToolTip(f"{APP_NAME} · {APP_SUBTITLE}\n（双击打开：系统综合运行体检、漏洞审计、综合调整历史与重播启动动画）")
        logo.double_clicked.connect(self.open_brand_audit_menu)
        self.sidebar_logo = logo
        header.addWidget(logo)
        header.addStretch(1)
        layout.addLayout(header)
        layout.addSpacing(12)
        self.brand_widgets = [logo]

        layout.addWidget(self.nav, 1)
        self.connection_indicator = ConnectionIndicator(sidebar)
        layout.addWidget(self.connection_indicator)
        return sidebar

    def _current_sidebar_width(self) -> int:
        if hasattr(self, "sidebar") and self.sidebar.width() >= 200 and not self.sidebar_collapsed:
            return int(self.sidebar.width())
        if hasattr(self, "workspace_split"):
            sizes = self.workspace_split.sizes()
            if sizes and sizes[0] >= 200:
                return int(sizes[0])
        return max(206, min(300, int(getattr(self, "_sidebar_expanded_size", 218) or 218)))

    def _sync_titlebar_nav_alignment(self) -> None:
        if self._logo_morph is not None or not hasattr(self, "title_bar"):
            return
        if self.sidebar_collapsed:
            self.title_bar.sync_expanded_state(True, 0)
        else:
            self.title_bar.sync_expanded_state(False, self._current_sidebar_width())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_titlebar_nav_alignment()

    def toggle_sidebar(self) -> None:
        if self._logo_morph is not None:
            self._logo_morph.finalize_immediately()
            self._logo_morph = None

        is_offscreen = QApplication.platformName() == "offscreen"

        if not self.sidebar_collapsed:
            side_w = self._current_sidebar_width()
            self._sidebar_expanded_size = side_w
            tl = self.sidebar_logo.mapTo(self, QPoint(0, 0))
            start_rect = QRectF(
                float(max(12, tl.x())),
                float(max(44, tl.y())),
                float(self.sidebar_logo.width()),
                float(self.sidebar_logo.height()),
            )
            start_lead = max(40, side_w - 38)

            self.sidebar_collapsed = True
            self.sidebar.setVisible(False)
            self.nav.setVisible(False)
            self.connection_indicator.setVisible(False)
            self.sidebar_toggle.setToolTip("展开侧边栏")

            if is_offscreen:
                self.title_bar.sync_expanded_state(True, 0)
                return

            self.title_bar.brand_ico.setVisible(False)
            self.title_bar._brand_ico_gap.setVisible(False)
            self.title_bar.set_nav_lead_width(start_lead)
            m_off = 0 if self.isMaximized() else 1
            end_rect = QRectF(float(46 + m_off), float(8 + m_off), 24.0, 24.0)

            def _on_prog(e: float) -> None:
                cur_lead = round(start_lead + (40 - start_lead) * e)
                self.title_bar.set_nav_lead_width(cur_lead)

            def _on_done() -> None:
                self._logo_morph = None
                if self.sidebar_collapsed:
                    self.title_bar.sync_expanded_state(True, 0)

            self._logo_morph = _LogoMorphOverlay(
                self, start_rect, end_rect, on_progress=_on_prog, on_done=_on_done
            )
        else:
            expanded = max(206, min(300, int(getattr(self, "_sidebar_expanded_size", 218) or 218)))
            ico_tl = self.title_bar.brand_ico.mapTo(self, QPoint(0, 0))
            m_off = 0 if self.isMaximized() else 1
            start_rect = (
                QRectF(float(ico_tl.x()), float(ico_tl.y()), 24.0, 24.0)
                if self.title_bar.brand_ico.isVisible() and ico_tl.x() > 0
                else QRectF(float(46 + m_off), float(8 + m_off), 24.0, 24.0)
            )
            target_lead = max(40, expanded - 38)

            self.sidebar_collapsed = False
            self.sidebar_logo.setVisible(False)
            self.sidebar.setVisible(True)
            self.nav.setVisible(True)
            self.connection_indicator.setVisible(True)
            self.workspace_split.setSizes([expanded, max(500, self.width() - expanded)])
            self.sidebar_toggle.setToolTip("收起侧边栏")

            if is_offscreen:
                self.sidebar_logo.setVisible(True)
                self.title_bar.sync_expanded_state(False, expanded)
                return

            self.title_bar.brand_ico.setVisible(False)
            self.title_bar._brand_ico_gap.setVisible(False)
            self.title_bar.set_nav_lead_width(40)
            if self.sidebar.layout() is not None:
                self.sidebar.layout().activate()
            self.workspace_split.activateWindow()
            logo_tl = self.sidebar_logo.mapTo(self, QPoint(0, 0))
            end_rect = QRectF(
                float(max(12, logo_tl.x())),
                float(max(44, logo_tl.y())),
                56.0,
                56.0,
            )

            def _on_prog(e: float) -> None:
                cur_lead = round(40 + (target_lead - 40) * e)
                self.title_bar.set_nav_lead_width(cur_lead)

            def _on_done() -> None:
                self._logo_morph = None
                self.sidebar_logo.setVisible(True)
                if not self.sidebar_collapsed:
                    self.title_bar.sync_expanded_state(False, self._current_sidebar_width())

            self._logo_morph = _LogoMorphOverlay(
                self, start_rect, end_rect, on_progress=_on_prog, on_done=_on_done
            )
