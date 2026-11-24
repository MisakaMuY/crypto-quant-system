"""Universal corner expand button, splitter drag-to-collapse, and scrollable enlarged-view dialog."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizeGrip,
    QSplitter,
    QTableWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from app.branding import ASSETS
from app.theme import is_light_theme, tinted_svg_icon


def _apply_win11_round(widget: QWidget) -> None:
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        dwmapi = ctypes.windll.dwmapi
        dark = ctypes.c_int(0 if is_light_theme() else 1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        round_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref))
    except Exception:  # noqa: BLE001
        pass


def _make_placeholder(title: str) -> QFrame:
    ph = QFrame()
    ph.setObjectName("ExpandPlaceholder")
    lay = QVBoxLayout(ph)
    lay.setContentsMargins(16, 16, 16, 16)
    lbl = QLabel(f"正在放大查看「{title or '当前面板'}」· 关闭放大窗口后自动还原")
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setWordWrap(True)
    lay.addWidget(lbl)
    return ph


def _detach_from_parent(
    widget: QWidget,
    placeholder: QWidget,
) -> Callable[[], None] | None:
    parent = widget.parentWidget()
    scroll_owner: QScrollArea | None = None
    if parent is not None and isinstance(parent.parentWidget(), QScrollArea):
        candidate = parent.parentWidget()
        if isinstance(candidate, QScrollArea) and candidate.widget() is widget:
            scroll_owner = candidate

    if scroll_owner is not None:
        scroll_owner.takeWidget()
        scroll_owner.setWidget(placeholder)

        def _restore_scroll() -> None:
            scroll_owner.takeWidget()
            placeholder.setParent(None)
            placeholder.deleteLater()
            scroll_owner.setWidget(widget)
            widget.show()

        return _restore_scroll

    if isinstance(parent, QSplitter) and (split_idx := parent.indexOf(widget)) >= 0:
        saved_sizes = parent.sizes()
        parent_win = widget.window()
        widget.setParent(parent_win if isinstance(parent_win, QWidget) else None)
        parent.insertWidget(split_idx, placeholder)
        parent.setSizes(saved_sizes)

        def _restore_splitter() -> None:
            cur_sizes = parent.sizes()
            idx_now = parent.indexOf(placeholder)
            if idx_now < 0:
                idx_now = split_idx
            placeholder.setParent(None)
            placeholder.deleteLater()
            parent.insertWidget(idx_now, widget)
            widget.show()
            parent.setSizes(cur_sizes if len(cur_sizes) == parent.count() else saved_sizes)

        return _restore_splitter

    if parent is not None and parent.layout() is not None:
        lay = parent.layout()
        if isinstance(lay, QGridLayout) and (g_idx := lay.indexOf(widget)) >= 0:
            row, col, row_span, col_span = lay.getItemPosition(g_idx)
            align = lay.itemAt(g_idx).alignment()
            lay.removeWidget(widget)
            lay.addWidget(placeholder, row, col, row_span, col_span, align)

            def _restore_grid() -> None:
                lay.removeWidget(placeholder)
                placeholder.setParent(None)
                placeholder.deleteLater()
                lay.addWidget(widget, row, col, row_span, col_span, align)
                widget.show()

            return _restore_grid

        if isinstance(lay, QBoxLayout) and (b_idx := lay.indexOf(widget)) >= 0:
            stretch = lay.stretch(b_idx)
            align = lay.itemAt(b_idx).alignment()
            lay.removeWidget(widget)
            lay.insertWidget(b_idx, placeholder, stretch, align)

            def _restore_box() -> None:
                idx_now = lay.indexOf(placeholder)
                if idx_now < 0:
                    idx_now = b_idx
                lay.removeWidget(placeholder)
                placeholder.setParent(None)
                placeholder.deleteLater()
                lay.insertWidget(idx_now, widget, stretch, align)
                widget.show()

            return _restore_box

    return None


class _CornerExpandFilter(QObject):
    """Positions a subtle expand QToolButton at the corner of any card/panel."""

    _WATCH = frozenset({QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest})

    def __init__(self, target: QWidget, btn: QToolButton, inset: tuple[int, int]) -> None:
        super().__init__(target)
        self._target = target
        self._btn = btn
        self._inset = inset
        self._reposition()

    def _reposition(self) -> None:
        w = self._target.width()
        h = self._target.height()
        if w <= 0:
            return
        inset_x, inset_y = self._inset
        x = max(4, w - self._btn.width() - inset_x)
        if isinstance(self._target, QTableWidget) and h > self._btn.height() + 36:
            # Place on bottom-right for tables so column headers (e.g. "操作") are never covered
            y = max(4, h - self._btn.height() - 14)
        elif isinstance(self._target, QGroupBox):
            y = 2
        else:
            y = inset_y
        self._btn.move(x, y)
        self._btn.raise_()

    def eventFilter(self, obj: object, event: QEvent) -> bool:
        if obj is self._target and event.type() in self._WATCH:
            self._reposition()
        return False


class ExpandedPanelDialog(QDialog):
    """Opaque frameless scrollable dialog hosting a live widget temporarily enlarged from its panel."""

    def __init__(
        self,
        target: QWidget,
        *,
        title: str = "",
        parent: QWidget | None = None,
        extra_widget: QWidget | None = None,
    ) -> None:
        anchor = parent or target.window()
        super().__init__(anchor if isinstance(anchor, QWidget) else None)
        self.setObjectName("ExpandDialog")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.setMinimumSize(720, 480)
        self._drag_pos: QPoint | None = None
        self._title = title or "放大查看"

        if isinstance(anchor, QWidget) and anchor.width() > 300 and anchor.height() > 300:
            w = max(860, int(anchor.width() * 0.88))
            h = max(600, int(anchor.height() * 0.88))
        else:
            w, h = 980, 680
        self.resize(w, h)
        if isinstance(anchor, QWidget) and anchor.isVisible():
            geo = anchor.frameGeometry()
            self.move(
                geo.center().x() - w // 2,
                geo.center().y() - h // 2,
            )

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Header ----
        self.header = QFrame(self)
        self.header.setObjectName("ExpandHeader")
        self.header.setFixedHeight(42)
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(14, 0, 10, 0)
        hl.setSpacing(8)

        ico = QLabel(self.header)
        ico.setPixmap(tinted_svg_icon(ASSETS / "icon-expand.svg", size=16).pixmap(16, 16))
        hl.addWidget(ico)

        lbl_title = QLabel(f"放大查看 · {self._title}", self.header)
        lbl_title.setStyleSheet("font-size: 13px; font-weight: 700;")
        hl.addWidget(lbl_title, 1)

        self.btn_max = QToolButton(self.header)
        self.btn_max.setObjectName("WinBtn")
        self.btn_max.setText("□")
        self.btn_max.setToolTip("最大化 / 还原")
        self.btn_max.setFixedSize(32, 28)
        self.btn_max.clicked.connect(self._toggle_max)
        hl.addWidget(self.btn_max)

        self.btn_close = QToolButton(self.header)
        self.btn_close.setObjectName("ExpandCornerBtn")
        self.btn_close.setText("")
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setIcon(tinted_svg_icon(ASSETS / "icon-expand.svg", size=15))
        self.btn_close.setIconSize(QSize(15, 15))
        self.btn_close.setToolTip("还原并关闭放大窗口 (Esc)")
        self.btn_close.clicked.connect(self.accept)
        hl.addWidget(self.btn_close)
        root.addWidget(self.header)

        # ---- Opaque Scrollable Body ----
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("ExpandScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        root.addWidget(self.scroll, 1)

        self._host = QWidget()
        self._host.setObjectName("ExpandHost")
        self._host.setAutoFillBackground(True)
        self._host_layout = QVBoxLayout(self._host)
        self._host_layout.setContentsMargins(14, 10, 14, 8)
        self._host_layout.setSpacing(8)
        self.scroll.setWidget(self._host)

        if extra_widget is not None:
            self._host_layout.addWidget(extra_widget, 0)
            extra_widget.show()
        self._host_layout.addWidget(target, 1)
        target.show()

        # ---- Opaque Footer + Resize Grip ----
        foot = QFrame(self)
        foot.setObjectName("ExpandFooter")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(14, 4, 4, 5)
        fl.setSpacing(6)
        hint = QLabel("提示：内容超出高度时右侧自动出现滚动条；按 Esc 或点击右上角图标可回到原页面。", foot)
        hint.setObjectName("CardBody")
        hint.setStyleSheet("font-size: 11px;")
        fl.addWidget(hint, 1)
        fl.addWidget(QSizeGrip(self), 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        root.addWidget(foot)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _apply_win11_round(self)

    def _toggle_max(self) -> None:
        if self.isMaximized():
            self.showNormal()
            self.btn_max.setText("□")
        else:
            self.showMaximized()
            self.btn_max.setText("❐")

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 44 and not self.isMaximized():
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

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 44:
            self._toggle_max()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def attach_expand_button(
    widget: QWidget,
    *,
    title: str = "",
    corner_inset: tuple[int, int] = (10, 6),
    host_button_in: QBoxLayout | None = None,
    extra_widget: QWidget | None = None,
) -> QToolButton:
    """Attach a subtle corner expand button that opens `widget` (plus optional `extra_widget`) in an enlarged dialog."""
    existing = getattr(widget, "_expand_btn", None)
    if isinstance(existing, QToolButton):
        return existing

    parent_for_btn = None if (isinstance(widget, QTabWidget) or host_button_in is not None) else widget
    btn = QToolButton(parent_for_btn)
    btn.setObjectName("ExpandCornerBtn")
    btn.setFixedSize(24, 24)
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    btn.setIcon(tinted_svg_icon(ASSETS / "icon-expand.svg", size=14))
    btn.setIconSize(btn.size() * 0.65)
    label_title = title or (widget.title() if isinstance(widget, QGroupBox) else "")
    btn.setToolTip(f"放大查看：{label_title}" if label_title else "放大查看")

    def open_expanded(*, block: bool = True) -> ExpandedPanelDialog | None:
        if widget.property("_expanded_active"):
            existing_dlg = getattr(widget, "_active_expand_dialog", None)
            if isinstance(existing_dlg, ExpandedPanelDialog):
                existing_dlg.raise_()
                existing_dlg.activateWindow()
            return existing_dlg

        parent = widget.parentWidget()
        old_min = widget.minimumSize()
        old_max = widget.maximumSize()
        placeholder = _make_placeholder(label_title)
        restore_main = _detach_from_parent(widget, placeholder)
        if restore_main is None:
            placeholder.deleteLater()
            return None

        restore_extra: Callable[[], None] | None = None
        extra_ph: QFrame | None = None
        if extra_widget is not None:
            extra_ph = QFrame()
            extra_ph.setObjectName("ExpandPlaceholder")
            extra_ph.setFixedHeight(max(34, extra_widget.height()))
            restore_extra = _detach_from_parent(extra_widget, extra_ph)

        widget.setProperty("_expanded_active", True)
        btn.setVisible(False)
        widget.setMaximumSize(16_777_215, 16_777_215)
        dlg = ExpandedPanelDialog(
            widget,
            title=label_title,
            parent=parent.window() if parent else None,
            extra_widget=extra_widget if restore_extra is not None else None,
        )
        widget._active_expand_dialog = dlg  # type: ignore[attr-defined]

        restored_flag = False

        def _cleanup(*_args: object) -> None:
            nonlocal restored_flag
            if restored_flag:
                return
            restored_flag = True
            widget.setMinimumSize(old_min)
            widget.setMaximumSize(old_max)
            restore_main()
            if restore_extra is not None:
                restore_extra()
            elif extra_ph is not None:
                extra_ph.deleteLater()
            btn.setVisible(True)
            btn.setIcon(tinted_svg_icon(ASSETS / "icon-expand.svg", size=14))
            widget.setProperty("_expanded_active", False)
            widget._active_expand_dialog = None  # type: ignore[attr-defined]

        dlg.finished.connect(_cleanup)
        if block and QApplication.platformName() != "offscreen":
            try:
                dlg.exec()
            finally:
                _cleanup()
        else:
            dlg.show()
        return dlg

    btn.clicked.connect(lambda: open_expanded(block=True))
    if host_button_in is not None:
        host_button_in.addWidget(btn)
        btn.show()
    elif isinstance(widget, QTabWidget):
        widget.setCornerWidget(btn, Qt.Corner.TopRightCorner)
        btn.show()
    else:
        flt = _CornerExpandFilter(widget, btn, corner_inset)
        widget.installEventFilter(flt)
        widget._expand_filter = flt  # type: ignore[attr-defined]
        btn.show()
        btn.raise_()

    widget._expand_btn = btn  # type: ignore[attr-defined]
    widget._expand_open = open_expanded  # type: ignore[attr-defined]
    widget._expand_is_tab = isinstance(widget, QTabWidget)  # type: ignore[attr-defined]
    return btn


def refresh_expand_buttons(root: QWidget) -> None:
    """Re-tint all corner expand button icons inside `root` after theme switches."""
    icon = tinted_svg_icon(ASSETS / "icon-expand.svg", size=14)
    for btn in root.findChildren(QToolButton, "ExpandCornerBtn"):
        btn.setIcon(icon)


class _SplitterDragCollapseFilter(QObject):
    """Collapses a side drawer when dragging a QSplitter handle past threshold beyond its minimum width."""

    def __init__(
        self,
        splitter: QSplitter,
        *,
        side: str,
        threshold_px: int,
        on_collapse: Callable[[], None],
        collapsed_strip: QWidget | None = None,
        on_expand: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(splitter)
        self._splitter = splitter
        self._side = side
        self._threshold = threshold_px
        self._on_collapse = on_collapse
        self._collapsed_strip = collapsed_strip
        self._on_expand = on_expand
        self._dragging_handle = False
        self._collapsed_drag_x: float | None = None
        self._collapsing = False

    def handle_drag_x(self, splitter_local_x: int) -> bool:
        if self._collapsing or not isValid(self._splitter) or self._splitter.width() <= 0:
            return False
        if self._side == "left":
            should_collapse = splitter_local_x < self._threshold
        else:
            should_collapse = (self._splitter.width() - splitter_local_x) < self._threshold
        if should_collapse:
            self._collapsing = True
            self._dragging_handle = False
            handle = self._splitter.handle(1)
            if handle is not None:
                handle.releaseMouse()
            self._on_collapse()
            self._collapsing = False
            return True
        return False

    def eventFilter(self, obj: object, event: QEvent) -> bool:
        etype = event.type()
        if etype not in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseMove,
            QEvent.Type.MouseButtonRelease,
        ) or not isValid(self._splitter):
            return False
        handle = self._splitter.handle(1)
        if obj is handle:
            if etype == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.LeftButton:
                    self._dragging_handle = True
            elif etype == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
                if self._dragging_handle and (event.buttons() & Qt.MouseButton.LeftButton):
                    lx = self._splitter.mapFromGlobal(event.globalPosition().toPoint()).x()
                    if self.handle_drag_x(lx):
                        event.accept()
                        return True
            elif etype == QEvent.Type.MouseButtonRelease:
                self._dragging_handle = False
            return False

        if self._collapsed_strip is not None and self._on_expand is not None:
            if etype == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.LeftButton:
                    self._collapsed_drag_x = event.globalPosition().x()
            elif etype == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
                if self._collapsed_drag_x is not None and (event.buttons() & Qt.MouseButton.LeftButton):
                    dx = event.globalPosition().x() - self._collapsed_drag_x
                    pulled_out = (dx > 18) if self._side == "left" else (dx < -18)
                    if pulled_out:
                        self._collapsed_drag_x = None
                        self._on_expand()
                        return True
            elif etype == QEvent.Type.MouseButtonRelease:
                self._collapsed_drag_x = None
        return False


def install_splitter_drag_collapse(
    splitter: QSplitter,
    *,
    side: str,
    threshold_px: int,
    on_collapse: Callable[[], None],
    collapsed_strip: QWidget | None = None,
    on_expand: Callable[[], None] | None = None,
) -> _SplitterDragCollapseFilter:
    """Attach drag-past-threshold collapse to `splitter.handle(1)` and drag-to-expand to `collapsed_strip`."""
    flt = _SplitterDragCollapseFilter(
        splitter,
        side=side,
        threshold_px=threshold_px,
        on_collapse=on_collapse,
        collapsed_strip=collapsed_strip,
        on_expand=on_expand,
    )
    handle = splitter.handle(1)
    if handle is not None:
        handle.installEventFilter(flt)
    if collapsed_strip is not None:
        collapsed_strip.installEventFilter(flt)
        for ch in collapsed_strip.findChildren(QWidget):
            ch.installEventFilter(flt)
    splitter._drag_collapse_filter = flt  # type: ignore[attr-defined]
    return flt
