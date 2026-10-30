"""转达板下方的「沟通区」面板：看沟通区（置顶 Issue）的最近评论，在这里写评论发到 GitHub。

这是程序里唯一会写 GitHub 的地方：只在 Misaka 点「发送评论」并确认后，往沟通区发一条评论。
"""

from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from relay.board import Source
from relay.channel import RECIPIENTS, ChannelConfig, compose, notify_text, thread
from relay.parse import detect_sender

Poster = Callable[[int, str], str]  # (Issue 编号, 正文) -> 评论链接
Confirm = Callable[[QWidget, str], bool]
Runner = Callable[[Callable[[], None]], None]

PREVIEW_CHARS = 300


def _default_poster(issue_number: int, body: str) -> str:
    from relay.github import post_comment

    return post_comment(issue_number, body)


def _ask(parent: QWidget, body: str) -> bool:
    reply = QMessageBox.question(
        parent,
        "确认发送",
        f"将以你的 GitHub 身份把下面这条评论发到沟通区：\n\n{body}",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return reply == QMessageBox.StandardButton.Yes


class _Job(QRunnable):
    def __init__(self, fn: Callable[[], None]) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        self._fn()


def _run_in_background(fn: Callable[[], None]) -> None:
    QThreadPool.globalInstance().start(_Job(fn))


class _Signals(QObject):
    sent = Signal(str)
    failed = Signal(str)


class ChannelPanel(QFrame):
    posted = Signal()  # 发送成功，页面据此刷新

    def __init__(
        self,
        config: ChannelConfig,
        poster: Poster | None = None,
        confirm: Confirm | None = None,
        runner: Runner | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("Card")
        self._config = config
        self._poster = poster or _default_poster
        self._confirm = confirm or _ask
        self._runner = runner or _run_in_background
        self._signals = _Signals()
        self._signals.sent.connect(self._on_sent)
        self._signals.failed.connect(self._on_failed)

        title = QLabel(f"沟通区（{config.label}）")
        title.setObjectName("CardTitle")
        hint = QLabel("固定在这里发评论、看评论；AI 的回复也发在这里")
        hint.setObjectName("CardBody")
        head = QHBoxLayout()
        head.addWidget(title)
        head.addSpacing(12)
        head.addWidget(hint)
        head.addStretch(1)

        self._list = QVBoxLayout()
        self._list.setSpacing(8)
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

        self.recipients = {name: QCheckBox(name) for name in RECIPIENTS}
        to_row = QHBoxLayout()
        to_label = QLabel("发给：")
        to_label.setObjectName("CardBody")
        to_row.addWidget(to_label)
        for box in self.recipients.values():
            to_row.addWidget(box)
        to_row.addStretch(1)

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("Editor")
        self.editor.setPlaceholderText("在这里写评论……")
        self.editor.setFixedHeight(90)

        self.status = QLabel("")
        self.status.setObjectName("CardBody")
        self.status.setWordWrap(True)
        self.send_button = QPushButton("发送评论")
        self.send_button.setObjectName("PrimaryButton")
        self.send_button.clicked.connect(self.send)
        send_row = QHBoxLayout()
        send_row.addWidget(self.status, 1)
        send_row.addWidget(self.send_button)

        compose_box = QVBoxLayout()
        compose_box.addLayout(to_row)
        compose_box.addWidget(self.editor)
        compose_box.addLayout(send_row)

        body = QHBoxLayout()
        body.setSpacing(16)
        body.addWidget(scroll, 3)
        body.addLayout(compose_box, 2)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        layout.addLayout(head)
        layout.addLayout(body, 1)

    def show_thread(self, sources: list[Source]) -> None:
        while self._list.count():
            widget = self._list.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        comments = thread(sources, self._config)
        if not comments:
            empty = QLabel("沟通区还没有评论")
            empty.setObjectName("CardBody")
            self._list.addWidget(empty)
        for c in comments:
            self._list.addWidget(self._item(c))

    def comment_count(self) -> int:
        widgets = (self._list.itemAt(i).widget() for i in range(self._list.count()))
        return sum(1 for w in widgets if w is not None and w.objectName() == "RelayItem")

    def _item(self, c: Source) -> QWidget:
        box = QFrame()
        box.setObjectName("RelayItem")
        when = c.time.astimezone().strftime("%m-%d %H:%M")
        meta = QLabel(f'{detect_sender(c.body)} · {when} · <a href="{c.url}">在 GitHub 打开</a>')
        meta.setObjectName("RelayMeta")
        meta.setTextFormat(Qt.TextFormat.RichText)
        meta.setOpenExternalLinks(True)
        text = c.body.strip()
        if len(text) > PREVIEW_CHARS:
            text = text[:PREVIEW_CHARS] + "……"
        body = QLabel(text)
        body.setObjectName("RelayText")
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)
        layout.addWidget(meta)
        layout.addWidget(body)
        return box

    def selected_recipients(self) -> list[str]:
        return [name for name, box in self.recipients.items() if box.isChecked()]

    def send(self) -> None:
        recipients = self.selected_recipients()
        try:
            body = compose(recipients, self.editor.toPlainText())
        except ValueError as e:
            self.status.setText(str(e))
            return
        if not self._confirm(self, body):
            self.status.setText("已取消，未发送")
            return

        self.send_button.setEnabled(False)
        self.status.setText("正在发送 ...")
        self._pending_recipients = recipients
        issue = self._config.issue_number

        def job() -> None:
            try:
                self._signals.sent.emit(self._poster(issue, body))
            except Exception as e:  # noqa: BLE001 — 失败原因显示在界面上
                self._signals.failed.emit(str(e) or type(e).__name__)

        self._runner(job)

    def _on_sent(self, url: str) -> None:
        QGuiApplication.clipboard().setText(notify_text(url))
        self.editor.clear()
        self.send_button.setEnabled(True)
        who = "、".join(self._pending_recipients)
        self.status.setText(f"已发送。通知语已复制到剪贴板，粘贴给：{who}")
        self.posted.emit()

    def _on_failed(self, message: str) -> None:
        self.send_button.setEnabled(True)
        self.status.setText(f"发送失败：{message}")
