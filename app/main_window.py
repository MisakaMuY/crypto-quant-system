"""主窗口：左侧导航 + 右侧页面区 + 底部状态栏。"""

import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt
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
    def __init__(self, start_page: str | None = None, *, env_path: Path | None = None) -> None:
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
        for spec in PAGES:
            item = QListWidgetItem(spec.title)
            item.setData(Qt.ItemDataRole.UserRole, spec.key)
            self.nav.addItem(item)
            page = self._load_page(spec, self.stack.count())
            self.stack.addWidget(page)

        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        keys = [spec.key for spec in PAGES]
        self.nav.setCurrentRow(keys.index(start_page) if start_page in keys else 0)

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
            if spec.key in {"auto_trading", "okx_trading"} and self.env_path is not None:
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
