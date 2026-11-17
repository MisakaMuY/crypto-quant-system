"""主窗口：左侧导航 + 右侧页面区 + 底部状态栏。"""

import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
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
    QVBoxLayout,
    QWidget,
)

from app import APP_NAME, APP_SUBTITLE
from app.branding import app_icon
from app.observations import ConnectionIndicator
from app.pages import PAGES
from app.tray import WindowTray

# 对应 AGENTS.md 第 3 节第 7 条：默认模拟盘。接入实盘前这里必须改为醒目警告。
MODE_TEXT = "模拟模式 · 未连接交易所"


class MainWindow(QMainWindow):
    def __init__(
        self, start_page: str | None = None, *, env_path: Path | None = None, lazy_pages=False
    ) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} · {APP_SUBTITLE}")
        self.setMinimumSize(1100, 700)
        self.resize(1440, 920)
        self.setWindowIcon(app_icon())

        self.nav = QListWidget()
        self.nav.setObjectName("Nav")
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stack = QStackedWidget()

        self.env_path = env_path
        self._unloaded_pages = set()
        self._queued_pages = set()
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
                QVBoxLayout(page).addWidget(QLabel("正在打开" + spec.title + "…"))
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
        sidebar.setMaximumWidth(480)
        self.workspace_split = QSplitter(Qt.Orientation.Horizontal)
        self.workspace_split.setHandleWidth(8)
        self.workspace_split.setChildrenCollapsible(False)
        self.workspace_split.addWidget(sidebar)
        self.workspace_split.addWidget(self.stack)
        self.workspace_split.setSizes([232, 1208])
        layout.addWidget(self.workspace_split)
        self.setCentralWidget(root)

        self.mode_label = QLabel(MODE_TEXT)
        self.mode_label.setObjectName("ModeLabel")
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().addPermanentWidget(self.mode_label)
        for index in range(self.stack.count()):
            page = self.stack.widget(index)
            self._wire_mode(index, page)
        self.tray = WindowTray(self)

    def _select_page(self, index):
        self.stack.setCurrentIndex(index)
        if index in self._unloaded_pages and index not in self._queued_pages:
            self._queued_pages.add(index)
            # Show a loading surface before constructing Qt widgets on the UI thread.
            QTimer.singleShot(0, self, lambda: self._materialize_page(index))

    def _materialize_page(self, index):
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

    def closeEvent(self, event):
        if not self.tray.exiting and self.tray.hide_window():
            event.ignore()
            return
        event.accept()

    def _wire_mode(self, index, page):
        if hasattr(page, "mode_changed"):
            page.mode_changed.connect(
                lambda text: (
                    self.mode_label.setText(text) if self.stack.currentIndex() == index else None
                )
            )

    def _load_page(self, spec, index):
        try:
            if (
                spec.key in {"auto_trading", "okx_trading", "okx_toolkit"}
                and self.env_path is not None
            ):
                return spec.factory(env_path=self.env_path)
            return spec.factory()
        except (sqlite3.Error, OSError) as error:
            page = QWidget()
            page.setObjectName("StorageErrorPage")
            layout = QVBoxLayout(page)
            title = QLabel(f"{spec.title}暂时无法读取")
            title.setWordWrap(True)
            layout.addWidget(title)
            message = QLabel("本地数据访问失败。请检查数据目录权限或文件占用后重试。")
            message.setWordWrap(True)
            layout.addWidget(message)
            details = QPlainTextEdit(f"{type(error).__name__}: {error}")
            details.setReadOnly(True)
            layout.addWidget(details)
            retry = QPushButton("重新加载此页")
            retry.clicked.connect(lambda: self._retry_page(spec, index, page))
            layout.addWidget(retry)
            return page

    def _retry_page(self, spec, index, old):
        page = self._load_page(spec, index)
        current = self.stack.currentIndex()
        self.stack.removeWidget(old)
        self.stack.insertWidget(index, page)
        self.stack.setCurrentIndex(current)
        self._wire_mode(index, page)
        old.deleteLater()

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(216)

        brand = QLabel(APP_NAME)
        brand.setObjectName("Brand")
        subtitle = QLabel(APP_SUBTITLE)
        subtitle.setObjectName("BrandSub")

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(20, 28, 20, 20)
        layout.setSpacing(4)
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(46, 46))
        layout.addWidget(logo)
        layout.addSpacing(10)
        layout.addWidget(brand)
        layout.addWidget(subtitle)
        layout.addSpacing(28)
        layout.addWidget(self.nav, 1)
        self.connection_indicator = ConnectionIndicator(sidebar)
        layout.addWidget(self.connection_indicator)
        return sidebar
