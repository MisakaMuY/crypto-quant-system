from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHeaderView, QTreeWidget, QTreeWidgetItem

from research.master_goal import CATEGORIES


class GoalTree(QTreeWidget):
    changed_progress = Signal()

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.setHeaderLabels(["总体目标 / 分类 / 事项", "状态", "验收范围与证据"])
        self.setMinimumHeight(280)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.itemChanged.connect(self.changed)
        self.itemExpanded.connect(
            lambda i: self.store.save_expanded(i.data(0, Qt.ItemDataRole.UserRole), True)
        )
        self.itemCollapsed.connect(
            lambda i: self.store.save_expanded(i.data(0, Qt.ItemDataRole.UserRole), False)
        )
        self.reload()

    def reload(self):
        self.blockSignals(True)
        self.clear()
        members = self.store.members()
        rows = [
            r for r in self.store.rows() + self.store.rows(completed=True) if r["id"] in members
        ]
        done = sum(bool(r["completed_at"]) for r in rows)
        root = QTreeWidgetItem(
            [
                f"总体目标1 · 自动化交易与S2研发（{done}/{len(rows)}）",
                "进行中" if done < len(rows) else "已完成",
                "点击左侧三角展开；完成项保留，可重新打开。",
            ]
        )
        root.setData(0, Qt.ItemDataRole.UserRole, "goal1")
        self.addTopLevelItem(root)
        for category in CATEGORIES:
            group = [r for r in rows if members[r["id"]] == category]
            count = sum(bool(r["completed_at"]) for r in group)
            parent = QTreeWidgetItem(root, [f"{category}（{count}/{len(group)}）", "", ""])
            parent.setData(0, Qt.ItemDataRole.UserRole, "goal1:" + category)
            for r in sorted(group, key=lambda row: not bool(row["completed_at"])):
                item = QTreeWidgetItem(
                    parent,
                    [r["title"], "已完成" if r["completed_at"] else r["progress"], r["detail"]],
                )
                item.setData(0, Qt.ItemDataRole.UserRole, r["id"])
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    0, Qt.CheckState.Checked if r["completed_at"] else Qt.CheckState.Unchecked
                )
                item.setToolTip(2, r["detail"])
            parent.setExpanded(self.store.expanded(parent.data(0, Qt.ItemDataRole.UserRole)))
        root.setExpanded(self.store.expanded("goal1", True))
        self.blockSignals(False)

    def changed(self, item, column):
        if item.childCount() or column != 0:
            return
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if key not in self.store.members():
            return
        self.store.complete(key, item.checkState(0) == Qt.CheckState.Checked)
        QTimer.singleShot(0, self._refresh_after_change)

    def _refresh_after_change(self):
        self.changed_progress.emit()
        self.reload()
