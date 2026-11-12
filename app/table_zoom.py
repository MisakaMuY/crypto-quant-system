"""Read-only enlarged views sharing the original table model and its updates."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHeaderView, QLabel, QTableView, QVBoxLayout


def table_zoom(parent, source, title: str, explanation: str):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
    dialog.setSizeGripEnabled(True)
    dialog.resize(1200, 720)
    layout = QVBoxLayout(dialog)
    label = QLabel(explanation)
    label.setWordWrap(True)
    layout.addWidget(label)
    view = QTableView()
    view.setModel(source.model())
    view.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    layout.addWidget(view)
    dialog.table_view = view
    return dialog
