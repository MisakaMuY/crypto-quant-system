from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHeaderView,
    QLabel,
    QProgressBar,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from research.delivery_roadmap import progress


class RoadmapPanel(QScrollArea):
    changed = Signal()

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        self.setWidget(content)
        title = QLabel("总流程 · 交付进度")
        title.setObjectName("CardTitle")
        layout.addWidget(title)
        self.bar = QProgressBar()
        layout.addWidget(self.bar)
        self.next_label = QLabel()
        self.next_label.setWordWrap(True)
        layout.addWidget(self.next_label)
        self.dependencies = QLabel()
        self.dependencies.setWordWrap(True)
        layout.addWidget(self.dependencies)
        self.order_label = QLabel()
        self.order_label.setWordWrap(True)
        layout.addWidget(self.order_label)
        note = QLabel(
            "任务比例不代表收益或策略准确率；工程排查由DeepSeek处理。新增范围会改变分母。"
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["阶段 / 事项", "负责人 / 状态"])
        self.tree.setMinimumHeight(320)
        self.tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tree.setVerticalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.tree)
        self.tree.itemChanged.connect(self.checked)
        self.tree.itemExpanded.connect(
            lambda i: store.save_expanded(i.data(0, Qt.ItemDataRole.UserRole), True)
        )
        self.tree.itemCollapsed.connect(
            lambda i: store.save_expanded(i.data(0, Qt.ItemDataRole.UserRole), False)
        )
        self.details = QLabel("选中事项查看负责人、验收范围及前置条件。")
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        self.tree.itemSelectionChanged.connect(self.show_details)
        self.reload()

    def reload(self):
        data = progress(self.store)
        self.bar.setValue(data["percent"])
        self.bar.setFormat(f"{data['done']}/{data['total']} 项 · %p%")
        self.order_label.setText(
            "执行顺序："
            + " → ".join(data["execution_order"])
            + "。G为DeepSeek独立协作，有待办就处理；不占Codex主线顺序。"
        )
        t = data["next"]
        self.next_label.setText(
            "下一步：" + t["title"] if t else "Codex当前无可推进项：检查阶段依赖或等待负责人报告。"
        )
        current = next(
            (s for s in data["stages"] if t and any(x["id"] == t["id"] for x in s["tasks"])), None
        )
        self.dependencies.setText(
            "当前阶段："
            + current["id"]
            + " · "
            + current["title"]
            + "。按顺序推进；等待期间可处理前置已满足的支线。"
            if current
            else "等待前置事项或负责人报告；不代表交易服务状态。"
        )
        self.tree.blockSignals(True)
        self.tree.clear()
        for stage in data["stages"]:
            rank = stage.get("execution_rank")
            prefix = f"{rank}. " if rank else "独立协作 · " if stage["id"] == "G" else "追加 · "
            parent = QTreeWidgetItem(
                self.tree,
                [
                    prefix + stage["id"] + " · " + stage["title"],
                    f"{stage['done']}/{len(stage['tasks'])}",
                ],
            )
            parent.setToolTip(
                0,
                "按主线编号推进；展开查看具体事项。"
                if rank
                else "独立协作，不阻塞可推进的Codex工作。",
            )
            key = "roadmap:" + stage["id"]
            parent.setData(0, Qt.ItemDataRole.UserRole, key)
            for t in sorted(stage["tasks"], key=lambda t: not t["completed"]):
                leaf = QTreeWidgetItem(
                    parent,
                    [
                        t["title"],
                        t["owner"]
                        + " · "
                        + (
                            "已完成"
                            if t["completed"]
                            else "待报告"
                            if t["owner"] == "DeepSeek"
                            else "待处理"
                        ),
                    ],
                )
                leaf.setData(0, Qt.ItemDataRole.UserRole, t["id"])
                leaf.setToolTip(0, t["acceptance"])
                leaf.setFlags(leaf.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                leaf.setCheckState(
                    0, Qt.CheckState.Checked if t["completed"] else Qt.CheckState.Unchecked
                )
            parent.setExpanded(self.store.expanded(key))
        self.tree.blockSignals(False)

    def checked(self, item, column):
        if column or item.childCount():
            return
        self.store.complete(
            item.data(0, Qt.ItemDataRole.UserRole), item.checkState(0) == Qt.CheckState.Checked
        )
        QTimer.singleShot(0, self.changed.emit)

    def show_details(self):
        item = self.tree.currentItem()
        if item:
            self.details.setText(item.toolTip(0) or "展开阶段查看事项；完成需保留证据。")
