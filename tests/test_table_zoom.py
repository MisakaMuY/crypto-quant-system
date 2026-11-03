from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

from app.table_zoom import table_zoom


def test_zoom_shares_updates_without_enabling_editing(qapp):
    source = QTableWidget(1, 2)
    source.setHorizontalHeaderLabels(["合约", "原因"])
    source.setItem(0, 0, QTableWidgetItem("BTC"))
    dialog = table_zoom(source, source, "候选合约", "不是成交记录")
    assert dialog.table_view.model().data(dialog.table_view.model().index(0, 0)) == "BTC"
    source.setItem(0, 0, QTableWidgetItem("ETH"))
    assert dialog.table_view.model().data(dialog.table_view.model().index(0, 0)) == "ETH"
    source.setRowCount(2)
    assert dialog.table_view.model().rowCount() == 2
    assert dialog.table_view.editTriggers() == dialog.table_view.EditTrigger.NoEditTriggers
