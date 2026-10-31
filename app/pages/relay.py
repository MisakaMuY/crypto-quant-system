"""「转达板」页面：按收件人分四栏显示各 AI 的最新转达；下方是沟通区面板。

除沟通区的「发送评论」外，本页面只读，不在 GitHub 上写任何东西。
"""

from collections.abc import Callable
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.pages.channel_panel import ChannelPanel, Poster
from relay.board import Directive, Source, build_board, copy_text
from relay.channel import ChannelConfig, load_channel_config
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
        self.state_error = QLabel("")
        self.state_error.setWordWrap(True)
        layout.addWidget(self.state_error)
        layout.addWidget(scroll, 1)

        # Misaka 那一栏是给自己看的，不需要"复制给 TA"
        self.copy_button: QPushButton | None = None
        if target != "Misaka":
            self.copy_button = QPushButton(f"复制给 {target} 的话")
            self.copy_button.setObjectName("PrimaryButton")
            self.copy_button.clicked.connect(self._copy)
            layout.addWidget(self.copy_button)

    def show_directives(self, directives: list[Directive]) -> None:
        """刷新时调用：已转达的条目不再显示（在「转达历史」里查看）。"""
        self._directives = directives
        while self._list.count():
            widget = self._list.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()

        visible = [d for d in directives if d.key not in self._state.keys]
        self._update_count()
        if not visible:
            empty = QLabel("暂无待转达")
            empty.setObjectName("CardBody")
            self._list.addWidget(empty)
        for d in visible:
            self._list.addWidget(self._item(d))

    def visible_texts(self) -> list[str]:
        return [
            w.findChild(QLabel, "RelayText").text()
            for i in range(self._list.count())
            if (w := self._list.itemAt(i).widget()) is not None
            and w.findChild(QLabel, "RelayText") is not None
        ]

    def _update_count(self) -> None:
        pending = [d for d in self._directives if not d.is_noop and d.key not in self._state.keys]
        self.count.setText(f"待转达 {len(pending)}")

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
            # 勾选后当场不消失，防止误点；下次刷新才移到「转达历史」
            done = QCheckBox("已转达")
            done.toggled.connect(
                lambda checked, d=d, box=done: self._toggle_checkbox(d, checked, box)
            )
            layout.addWidget(done)
        return box

    def _toggle_checkbox(self, d: Directive, checked: bool, box: QCheckBox) -> None:
        if not self.toggle(d, checked):
            box.blockSignals(True)
            box.setChecked(d.key in self._state.keys)
            box.blockSignals(False)

    def toggle(self, d: Directive, checked: bool) -> bool:
        try:
            if checked:
                self._state.mark(d)
            else:
                self._state.unmark(d.key)
        except (OSError, ValueError) as error:
            self.state_error.setText(f"保存失败：{error}；请刷新后重试")
            return False
        self.state_error.setText("")
        self._update_count()
        return True

    def copy_text(self) -> str:
        return copy_text(self.target, self._directives, self._state.keys)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.copy_text())
        if self.copy_button is not None:
            self.copy_button.setText("已复制")


class RelayPage(QWidget):
    def __init__(
        self,
        loader: Loader | None = None,
        state: DoneState | None = None,
        channel: ChannelConfig | None = None,
        poster: Poster | None = None,
    ) -> None:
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
        self.history_button = QPushButton("转达历史")
        self.history_button.setObjectName("SecondaryButton")
        self.history_button.clicked.connect(self.open_history)
        self._sources: list[Source] = []

        bar = QHBoxLayout()
        bar.addWidget(self.status, 1)
        bar.addWidget(self.history_button)
        bar.addSpacing(8)
        bar.addWidget(self.refresh_button)

        self.columns = {name: _Column(name, self._state) for name in AGENTS}
        board = QWidget()
        grid = QHBoxLayout(board)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(16)
        for column in self.columns.values():
            grid.addWidget(column, 1)

        self.channel = ChannelPanel(channel or load_channel_config(), poster=poster)
        self.channel.posted.connect(self.refresh)

        # 上下可拖动分隔：上面转达四栏，下面沟通区
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(board)
        splitter.addWidget(self.channel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 32, 48, 32)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(desc)
        layout.addSpacing(8)
        layout.addLayout(bar)
        layout.addSpacing(4)
        layout.addWidget(splitter, 1)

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
        self._sources = sources
        board = build_board(sources)
        for name, column in self.columns.items():
            column.show_directives(board[name])
            if column.copy_button is not None:
                column.copy_button.setText(f"复制给 {name} 的话")
        self.channel.show_thread(sources)

    def _on_loaded(self, sources: list[Source]) -> None:
        try:
            self._state.reload()
        except (OSError, ValueError) as error:
            self._on_failed(str(error))
            return
        self.apply_sources(sources)
        self.refresh_button.setEnabled(True)
        self.status.setText(f"已更新 {datetime.now().strftime('%H:%M:%S')}")

    def _on_failed(self, message: str) -> None:
        self.refresh_button.setEnabled(True)
        self.status.setText(f"刷新失败：{message}")

    def open_history(self) -> None:
        dialog = HistoryDialog(self._state, self)
        dialog.unmarked.connect(lambda: self.apply_sources(self._sources))
        dialog.exec()


class HistoryDialog(QDialog):
    """转达历史：已转达的条目和转达时间；选中后可以取消，条目会回到对应栏。"""

    unmarked = Signal()
    HEADERS = ("转达时间", "收件人", "发件人", "内容", "来源")

    def __init__(self, state: DoneState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("转达历史")
        self.resize(960, 560)
        self._state = state

        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(True)
        header = self.table.horizontalHeader()
        for col in (0, 1, 2, 4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.cellDoubleClicked.connect(self._open_link)  # 双击打开来源链接

        self.undo_button = QPushButton("取消已转达")
        self.undo_button.setObjectName("SecondaryButton")
        self.undo_button.clicked.connect(self.undo_selected)
        close = QPushButton("关闭")
        close.setObjectName("PrimaryButton")
        close.clicked.connect(self.accept)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.undo_button)
        buttons.addWidget(close)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addWidget(self.table, 1)
        self.state_error = QLabel("")
        self.state_error.setWordWrap(True)
        layout.addWidget(self.state_error)
        layout.addLayout(buttons)
        self._fill()

    def _fill(self) -> None:
        entries = self._state.history()
        self.table.setRowCount(len(entries))
        for row, e in enumerate(entries):
            when = _local_time(datetime.fromisoformat(e.done_at)) if e.done_at else "—"
            values = (when, e.target, e.sender, e.text, e.label)
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, e.key)
                if col == 4 and e.url:
                    item.setToolTip(e.url)
                self.table.setItem(row, col, item)
        self.table.resizeRowsToContents()

    def _open_link(self, row: int, col: int) -> None:
        key = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        entry = next((e for e in self._state.history() if e.key == key), None)
        if entry and entry.url:
            QDesktopServices.openUrl(QUrl(entry.url))

    def undo_selected(self) -> None:
        rows = {i.row() for i in self.table.selectedIndexes()}
        keys = [self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in rows]
        for key in keys:
            try:
                self._state.unmark(key)
            except (OSError, ValueError) as error:
                self.state_error.setText(f"取消失败：{error}；请刷新后重试")
                self._fill()
                self.unmarked.emit()
                return
        self.state_error.setText("")
        if keys:
            self._fill()
            self.unmarked.emit()
