"""「历史回溯验证」页面。验证逻辑由 DeepSeek / Codex 设计，接入前只显示占位状态。"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget


class ValidationPage(QWidget):
    def __init__(self) -> None:
        super().__init__()

        title = QLabel("历史回溯验证")
        title.setObjectName("PageTitle")
        desc = QLabel("在历史时间点 T 只用此前的数据做出判断，再用 T 之后的真实行情检验并打分。")
        desc.setObjectName("PageDesc")
        desc.setWordWrap(True)

        self.start_button = QPushButton("开始验证")
        self.start_button.setObjectName("PrimaryButton")
        self.start_button.setEnabled(False)
        self.start_button.setToolTip("验证策略尚未接入")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 40, 48, 40)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(desc)
        layout.addSpacing(28)
        layout.addWidget(self._build_empty_state(), 1)

    def _build_empty_state(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")

        heading = QLabel("等待策略接入")
        heading.setObjectName("CardTitle")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body = QLabel("验证规则正在由 DeepSeek 与 Codex 设计，完成后在这里接入。")
        body.setObjectName("CardBody")
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setWordWrap(True)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(32, 32, 32, 32)
        layout.setSpacing(10)
        layout.addStretch(1)
        layout.addWidget(heading)
        layout.addWidget(body)
        layout.addSpacing(18)
        layout.addWidget(self.start_button, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)
        return card
