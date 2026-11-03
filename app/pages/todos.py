"""User-owned project work list; completion never changes research or trading gates."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from research.todos import TodoStore


class TodoPage(QWidget):
    def __init__(self):
        super().__init__()
        self.store = TodoStore()
        self.show_completed = False
        layout = QVBoxLayout(self)
        title = QLabel("项目待办与完成记录")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        note = QLabel(
            "聊天中的新要求由Codex整理登记；也可在这里直接添加。勾选完成后点击刷新，"
            "事项移入完成记录。勾选只表示你确认完成，不会启动交易或改变策略准入。"
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.title = QLineEdit()
        self.title.setPlaceholderText("新增待办事项")
        layout.addWidget(self.title)
        self.detail = QPlainTextEdit()
        self.detail.setPlaceholderText("具体要求、限制或验收标准（可选）")
        self.detail.setMaximumHeight(90)
        layout.addWidget(self.detail)
        controls = QHBoxLayout()
        for label, action in [
            ("添加待办", self.add_task),
            ("刷新待办", self.refresh_pending),
            ("查看完成记录", self.refresh_completed),
            ("查看操作记录", self.show_history),
        ]:
            button = QPushButton(label)
            button.clicked.connect(action)
            controls.addWidget(button)
        layout.addLayout(controls)
        self.status = QLabel()
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["已完成", "事项", "进展", "详情 / 完成时间（UTC）"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemChanged.connect(self.check_task)
        layout.addWidget(self.table, 1)
        self.history_text = QPlainTextEdit()
        self.history_text.setReadOnly(True)
        self.history_text.setMaximumHeight(160)
        layout.addWidget(self.history_text)
        self.refresh_pending()

    def add_task(self):
        try:
            self.store.add(self.title.text(), self.detail.toPlainText())
            self.title.clear()
            self.detail.clear()
            self.refresh_pending()
        except (OSError, ValueError) as error:
            self.status.setText(str(error))

    def refresh_pending(self):
        self.show_completed = False
        self.reload()

    def refresh_completed(self):
        self.show_completed = True
        self.reload()

    def reload(self):
        rows = self.store.rows(completed=self.show_completed)
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check.setData(Qt.ItemDataRole.UserRole, row["id"])
            check.setCheckState(
                Qt.CheckState.Checked if row["completed_at"] else Qt.CheckState.Unchecked
            )
            self.table.setItem(i, 0, check)
            for j, text in enumerate(
                (
                    row["title"],
                    row["progress"],
                    row["detail"] + ("\n" + row["completed_at"] if row["completed_at"] else ""),
                ),
                1,
            ):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(i, j, item)
        self.table.blockSignals(False)
        self.status.setText(
            ("完成记录" if self.show_completed else "待办事项") + f"：{len(rows)}项；"
            "可取消勾选恢复待办。实际工作进展以交付说明和证据为准。"
        )

    def check_task(self, item):
        if item.column() == 0:
            self.store.complete(
                item.data(Qt.ItemDataRole.UserRole), item.checkState() == Qt.CheckState.Checked
            )
            self.status.setText("已保存；点击刷新更新列表，完成事项保留在记录中。")

    def show_history(self):
        self.history_text.setPlainText(
            "\n".join(
                f"{x['at_utc']}  {x['action']}  {x['todo_id']}  {x['payload']}"
                for x in self.store.history()
            )
        )
