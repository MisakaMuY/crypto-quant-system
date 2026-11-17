"""主窗口：左侧导航 + 右侧页面区 + 底部状态栏。"""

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
        self.sidebar_collapsed = False
        self._unloaded_pages = set()
        self._queued_pages = set()
        keys = [spec.key for spec in PAGES]
        initial = (
            keys.index(start_page)
            if start_page in keys
            else keys.index("okx_toolkit")
            if start_page is None and "okx_toolkit" in keys
            else 0
        )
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
        if hasattr(self, "legacy_group") and PAGES[index].key != "okx_toolkit":
            self.legacy_group.setChecked(True)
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
        self.sidebar = sidebar
        sidebar.setObjectName("Sidebar")
        sidebar.setMinimumWidth(160)

        brand = QLabel(APP_NAME)
        brand.setObjectName("Brand")
        subtitle = QLabel(APP_SUBTITLE)
        subtitle.setObjectName("BrandSub")

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(20, 28, 20, 20)
        self.sidebar_layout = layout
        layout.setSpacing(4)
        self.sidebar_toggle = QToolButton()
        self.sidebar_toggle.setIcon(QIcon(str(Path(__file__).parent / "assets/sidebar-toggle.svg")))
        self.sidebar_toggle.setAccessibleName("收起侧边栏")
        self.sidebar_toggle.setToolTip("收起侧边栏")
        self.sidebar_toggle.setFixedSize(32, 32)
        self.sidebar_toggle.clicked.connect(self.toggle_sidebar)
        layout.addWidget(self.sidebar_toggle)
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(46, 46))
        layout.addWidget(logo)
        layout.addSpacing(10)
        layout.addWidget(brand)
        layout.addWidget(subtitle)
        layout.addSpacing(28)
        self.brand_widgets = [logo, brand, subtitle]
        self.official_index = next(
            (i for i, spec in enumerate(PAGES) if spec.key == "okx_toolkit"), None
        )
        self.official_button = QPushButton("OKX 官方版")
        self.official_button.setToolTip("打开官方工具入口；独立版不调用旧交易控制器")
        self.official_button.clicked.connect(
            lambda: (
                self.nav.setCurrentRow(self.official_index)
                if self.official_index is not None
                else None
            )
        )
        layout.addWidget(self.official_button)
        if self.official_index is None:
            self.official_button.hide()
        else:
            self.nav.item(self.official_index).setHidden(True)
        self.legacy_group = QToolButton()
        self.legacy_group.setText("我们原来的系统")
        self.legacy_group.setToolTip("展开历史回溯、策略研发、项目待办和旧交易界面")
        self.legacy_group.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.legacy_group.setCheckable(True)
        self.legacy_group.setArrowType(Qt.ArrowType.RightArrow)
        self.legacy_group.toggled.connect(self._expand_legacy)
        self.legacy_group.clicked.connect(
            lambda: self.toggle_sidebar() if self.sidebar_collapsed else None
        )
        layout.addWidget(self.legacy_group)
        layout.addWidget(self.nav)
        layout.addStretch(1)
        self._expand_legacy(PAGES[self.nav.currentRow()].key != "okx_toolkit")
        self.connection_indicator = ConnectionIndicator(sidebar)
        layout.addWidget(self.connection_indicator)
        return sidebar

    def _expand_legacy(self, expanded):
        self.legacy_group.setChecked(expanded)
        self.legacy_group.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.nav.setVisible(expanded and not self.sidebar_collapsed)
        rows = sum(not self.nav.item(i).isHidden() for i in range(self.nav.count()))
        self.nav.setMaximumHeight(rows * 54 + 8)

    def toggle_sidebar(self):
        if not self.sidebar_collapsed:
            self._sidebar_expanded_size = self.workspace_split.sizes()[0]
        self.sidebar_collapsed = not self.sidebar_collapsed
        collapsed = self.sidebar_collapsed
        self.sidebar.setMinimumWidth(58 if collapsed else 160)
        self.sidebar.setMaximumWidth(58 if collapsed else 480)
        self.sidebar_layout.setContentsMargins(
            8 if collapsed else 20, 16, 8 if collapsed else 20, 16
        )
        for widget in self.brand_widgets:
            widget.setVisible(not collapsed)
        self.connection_indicator.setVisible(not collapsed)
        self.official_button.setText("OKX" if collapsed else "OKX 官方版")
        self.official_button.setStyleSheet("padding:4px; min-width:0px;" if collapsed else "")
        self.legacy_group.setText("" if collapsed else "我们原来的系统")
        self.nav.setVisible(not collapsed and self.legacy_group.isChecked())
        self.sidebar_toggle.setAccessibleName("展开侧边栏" if collapsed else "收起侧边栏")
        self.sidebar_toggle.setToolTip(self.sidebar_toggle.accessibleName())
        expanded = max(160, min(480, getattr(self, "_sidebar_expanded_size", 232)))
        width = 58 if collapsed else expanded
        self.workspace_split.setSizes([width, max(500, self.width() - width)])
