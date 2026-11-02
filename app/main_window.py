"""主窗口：左侧导航 + 右侧页面区 + 底部状态栏。"""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app import APP_NAME, APP_SUBTITLE
from app.pages import PAGES

# 对应 AGENTS.md 第 3 节第 7 条：默认模拟盘。接入实盘前这里必须改为醒目警告。
MODE_TEXT = "模拟模式 · 未连接交易所"


class MainWindow(QMainWindow):
    def __init__(self, start_page: str | None = None, *, env_path: Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} · {APP_SUBTITLE}")
        self.setMinimumSize(1100, 700)

        self.nav = QListWidget()
        self.nav.setObjectName("Nav")
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stack = QStackedWidget()

        for spec in PAGES:
            item = QListWidgetItem(spec.title)
            item.setData(Qt.ItemDataRole.UserRole, spec.key)
            self.nav.addItem(item)
            if spec.key in {"auto_trading", "okx_trading"} and env_path is not None:
                page = spec.factory(env_path=env_path)
            else:
                page = spec.factory()
            self.stack.addWidget(page)

        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        keys = [spec.key for spec in PAGES]
        self.nav.setCurrentRow(keys.index(start_page) if start_page in keys else 0)

        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        self.mode_label = QLabel(MODE_TEXT)
        self.mode_label.setObjectName("ModeLabel")
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().addPermanentWidget(self.mode_label)
        for index in range(self.stack.count()):
            page = self.stack.widget(index)
            if hasattr(page, "mode_changed"):
                page.mode_changed.connect(
                    lambda text, page_index=index: (
                        self.mode_label.setText(text)
                        if self.stack.currentIndex() == page_index
                        else None
                    )
                )

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(232)

        brand = QLabel(APP_NAME)
        brand.setObjectName("Brand")
        subtitle = QLabel(APP_SUBTITLE)
        subtitle.setObjectName("BrandSub")

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(20, 28, 20, 20)
        layout.setSpacing(4)
        layout.addWidget(brand)
        layout.addWidget(subtitle)
        layout.addSpacing(28)
        layout.addWidget(self.nav, 1)
        return sidebar
