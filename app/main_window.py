"""主窗口：左侧扁平导航 + 右侧页面区 + 底部状态栏（v2 整修版）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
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


class MainWindow(QMainWindow):
    def __init__(
        self,
        start_page: str | None = None,
        *,
        env_path: Path | None = None,
        lazy_pages: bool = False,
    ) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} · {APP_SUBTITLE}")
        self.setMinimumSize(1120, 720)
        self.resize(1460, 920)
        self.setWindowIcon(app_icon())

        self.nav = QListWidget()
        self.nav.setObjectName("Nav")
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stack = QStackedWidget()

        self.env_path = env_path
        self.sidebar_collapsed = False
        self._unloaded_pages: set[int] = set()
        self._queued_pages: set[int] = set()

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

        self.nav.currentRowChanged.connect(self._select_page)
        self.nav.setCurrentRow(initial)

        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        sidebar = self._build_sidebar()
        sidebar.setMinimumWidth(160)
        sidebar.setMaximumWidth(320)

        self.workspace_split = QSplitter(Qt.Orientation.Horizontal)
        self.workspace_split.setHandleWidth(6)
        self.workspace_split.setChildrenCollapsible(False)
        self.workspace_split.addWidget(sidebar)
        self.workspace_split.addWidget(self.stack)
        self.workspace_split.setSizes([210, 1250])
        layout.addWidget(self.workspace_split)
        self.setCentralWidget(root)

        self.mode_label = QLabel(MODE_TEXT)
        self.mode_label.setObjectName("ModeLabel")
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().addPermanentWidget(self.mode_label)
        for index in range(self.stack.count()):
            self._wire_mode(index, self.stack.widget(index))
        self.tray = WindowTray(self)

    def _select_page(self, index: int) -> None:
        if index < 0:
            return
        self.stack.setCurrentIndex(index)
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
        # Stop trading loop cleanly on actual exit
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            if hasattr(w, "engine") and getattr(w.engine, "running", False):
                w.engine.stop()
        event.accept()

    def _wire_mode(self, index: int, page: QWidget) -> None:
        if hasattr(page, "mode_changed"):
            page.mode_changed.connect(
                lambda text: (
                    self.mode_label.setText(text) if self.stack.currentIndex() == index else None
                )
            )

    def _load_page(self, spec, index: int) -> QWidget:
        try:
            if spec.key in {"auto_trader", "okx_trade"} and self.env_path is not None:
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

        brand = QLabel(APP_NAME)
        brand.setObjectName("Brand")
        subtitle = QLabel("v2 自动化交易工作台")
        subtitle.setObjectName("BrandSub")

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(18, 22, 18, 18)
        self.sidebar_layout = layout
        layout.setSpacing(6)

        self.sidebar_toggle = QToolButton()
        icon_path = Path(__file__).parent / "assets/sidebar-toggle.svg"
        if icon_path.exists():
            self.sidebar_toggle.setIcon(QIcon(str(icon_path)))
        else:
            self.sidebar_toggle.setText("≡")
        self.sidebar_toggle.setToolTip("收起侧边栏")
        self.sidebar_toggle.setFixedSize(30, 30)
        self.sidebar_toggle.clicked.connect(self.toggle_sidebar)
        layout.addWidget(self.sidebar_toggle)

        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(42, 42))
        layout.addWidget(logo)
        layout.addSpacing(6)
        layout.addWidget(brand)
        layout.addWidget(subtitle)
        layout.addSpacing(18)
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
        self.sidebar.setMinimumWidth(52 if collapsed else 160)
        self.sidebar.setMaximumWidth(52 if collapsed else 320)
        self.sidebar_layout.setContentsMargins(
            8 if collapsed else 18, 16, 8 if collapsed else 18, 16
        )
        for widget in self.brand_widgets:
            widget.setVisible(not collapsed)
        self.nav.setVisible(not collapsed)
        self.connection_indicator.setVisible(not collapsed)
        self.sidebar_toggle.setToolTip("展开侧边栏" if collapsed else "收起侧边栏")
        expanded = max(160, min(320, getattr(self, "_sidebar_expanded_size", 210)))
        width = 52 if collapsed else expanded
        self.workspace_split.setSizes([width, max(500, self.width() - width)])
