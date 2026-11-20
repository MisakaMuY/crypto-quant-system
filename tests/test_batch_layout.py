from app.pages.batch import BatchPage
from app.theme import apply_theme


def test_small_window_keeps_controls_readable_and_log_can_expand(qapp, tmp_path):
    apply_theme(qapp)
    page = BatchPage(runs_dir=tmp_path)
    page.resize(1100, 700)
    page.show()
    qapp.processEvents()
    for control in (page.seed, page.risk_pct, page.count, page.first_month):
        assert control.height() >= control.fontMetrics().height() + 16
    assert page.form_scroll.verticalScrollBar().maximum() > 0
    assert page.form_scroll.horizontalScrollBar().maximum() == 0
    page.pool.setText("D:/long/path/to/research-pool.csv")
    assert page.pool.toolTip() == page.pool.text()
    page.log.setPlainText("old log")
    page.expand_log()
    assert page._expanded_log.toPlainText() == "old log"
    page.log.appendPlainText("new log")
    assert "new log" in page._expanded_log.toPlainText()
    page._log_dialog.close()
    page.expand_log()
    assert "new log" in page._expanded_log.toPlainText()
    page.close()
