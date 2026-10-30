"""「转达板」页面：按收件人分四栏显示各 AI 的最新转达。只读，不在 GitHub 上写任何东西。"""

from collections.abc import Callable
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from relay.board import Directive, Source, build_board, copy_text
from relay.parse import AGENTS
from relay.state import DoneState

Loader = Callable[[], list[Source]]


def _default_loader() -> list[Source]:
    from relay.github import load_sources_from_github

    return load_sources_from_github()


class _Signals(QObject):
    loaded = Signal(object)
    failed = Signal(str)


class _LoadTask(QRunnable):
    def __init__(self, loader: Loader, signals: _Signals) -> None:
        super().__init__()
        self._loader = loader
        self._signals = signals

    def run(self) -> None:
        try:
            self._signals.loaded.emit(self._loader())
        except Exception as e:  # noqa: BLE001 — 任何失败都显示在界面上
            self._signals.failed.emit(str(e) or type(e).__name__)


def _local_time(t: datetime) -> str:
    return t.astimezone().strftime("%m-%d %H:%M")


class _Column(QFrame):
    def __init__(self, target: str, state: DoneState) -> None:
        super().__init__()
        self.setObjectName("Card")
        self.target = target
        self._state = state
        self._directives: list[Directive] = []

        self.title = QLabel(f"→ {target}")
        self.title.setObjectName("CardTitle")
        self.count = QLabel("")
        self.count.setObjectName("CardBody")

        head = QHBoxLayout()
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.count)

        self._list = QVBoxLayout()
        self._list.setSpacing(10)
        holder = QWidget()
        holder.setObjectName("RelayList")
        holder_layout = QVBoxLayout(holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.addLayout(self._list)
        holder_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(holder)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addLayout(head)
        layout.addWidget(scroll, 1)

        # Misaka 那一栏是给自己看的，不需要"复制给 TA"
        self.copy_button: QPushButton | None = None
        if target != "Misaka":
            self.copy_button = QPushButton(f"复制给 {target} 的话")
            self.copy_button.setObjectName("PrimaryButton")
            self.copy_button.clicked.connect(self._copy)
            layout.addWidget(self.copy_button)

    def show_directives(self, directives: list[Directive]) -> None:
        self._directives = directives
        while self._list.count():
            widget = self._list.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()

        pending = [d for d in directives if not d.is_noop and d.key not in self._state.keys]
        self.count.setText(f"待转达 {len(pending)}")
        if not directives:
            empty = QLabel("暂无转达")
            empty.setObjectName("CardBody")
            self._list.addWidget(empty)
        for d in directives:
            self._list.addWidget(self._item(d))

    def _item(self, d: Directive) -> QWidget:
        box = QFrame()
        box.setObjectName("RelayItem")
        meta = QLabel(
            f"来自 {d.sender} · {_local_time(d.time)} · "
            f'<a href="{d.url}">{d.label.replace(" ", "&nbsp;")}</a>'
        )
        meta.setObjectName("RelayMeta")
        meta.setTextFormat(Qt.TextFormat.RichText)
        meta.setOpenExternalLinks(True)
        meta.setWordWrap(True)
        text = QLabel(d.text)
        text.setObjectName("RelayNoop" if d.is_noop else "RelayText")
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        layout = QVBoxLayout(box)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        layout.addWidget(meta)
        layout.addWidget(text)
        if not d.is_noop:
            done = QCheckBox("已转达")
            done.setChecked(d.key in self._state.keys)
            done.toggled.connect(lambda checked, key=d.key: self._toggle(key, checked))
            layout.addWidget(done)
        return box

    def _toggle(self, key: str, checked: bool) -> None:
        self._state.set_done(key, checked)
        pending = [d for d in self._directives if not d.is_noop and d.key not in self._state.keys]
        self.count.setText(f"待转达 {len(pending)}")

    def copy_text(self) -> str:
        return copy_text(self.target, self._directives, self._state.keys)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.copy_text())
        if self.copy_button is not None:
            self.copy_button.setText("已复制")


class RelayPage(QWidget):
    def __init__(self, loader: Loader | None = None, state: DoneState | None = None) -> None:
        super().__init__()
        self._loader = loader or _default_loader
        self._state = state or DoneState()
        self._loaded_once = False
        self._signals = _Signals()
        self._signals.loaded.connect(self._on_loaded)
        self._signals.failed.connect(self._on_failed)

        title = QLabel("转达板")
        title.setObjectName("PageTitle")
        desc = QLabel(
            "自动汇总各 AI 在仓库评论里写的「接下来该谁动」，按收件人分栏。"
            "每个发件人只显示最新一轮。"
        )
        desc.setObjectName("PageDesc")
        desc.setWordWrap(True)

        self.status = QLabel("尚未刷新")
        self.status.setObjectName("PageDesc")
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("PrimaryButton")
        self.refresh_button.clicked.connect(self.refresh)

        bar = QHBoxLayout()
        bar.addWidget(self.status, 1)
        bar.addWidget(self.refresh_button)

        self.columns = {name: _Column(name, self._state) for name in AGENTS}
        grid = QHBoxLayout()
        grid.setSpacing(16)
        for column in self.columns.values():
            grid.addWidget(column, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 40, 48, 40)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(desc)
        layout.addSpacing(12)
        layout.addLayout(bar)
        layout.addSpacing(8)
        layout.addLayout(grid, 1)

    def showEvent(self, event) -> None:  # noqa: N802 — Qt 的方法名
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self.refresh()

    def refresh(self) -> None:
        self.refresh_button.setEnabled(False)
        self.status.setText("正在读取 GitHub ...")
        QThreadPool.globalInstance().start(_LoadTask(self._loader, self._signals))

    def apply_sources(self, sources: list[Source]) -> None:
        board = build_board(sources)
        for name, column in self.columns.items():
            column.show_directives(board[name])
            if column.copy_button is not None:
                column.copy_button.setText(f"复制给 {name} 的话")

    def _on_loaded(self, sources: list[Source]) -> None:
        self.apply_sources(sources)
        self.refresh_button.setEnabled(True)
        self.status.setText(f"已更新 {datetime.now().strftime('%H:%M:%S')}")

    def _on_failed(self, message: str) -> None:
        self.refresh_button.setEnabled(True)
        self.status.setText(f"刷新失败：{message}")
