from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QPushButton, QWidget

from app.pages.okx_toolkit import ToolkitPage


class Controller(QWidget):
    mode_changed = Signal(str)
    calls = []

    def __init__(self, *, env_path):
        super().__init__()
        self.calls.append(env_path)
        self.toolkit_button = QPushButton(self)
        self.exchange_mode = QComboBox(self)
        self.exchange_mode.addItems(["demo", "live"])
        self._check_process = None
        self._resume_process = None


def test_auto_uses_one_persistent_controller_and_the_selected_credentials(
    qapp, monkeypatch, tmp_path
):
    import app.pages.okx_trading as module

    Controller.calls = []
    monkeypatch.setattr(module, "OkxTradingPage", Controller)
    path = tmp_path / "chosen.env"
    page = ToolkitPage(env_path=path, start_auto=True)
    assert page.nav.currentRow() == 0
    assert page.automation is not None and Controller.calls == [path]
    first = page.automation
    for _ in range(3):
        page.nav.setCurrentRow(2)
        page.nav.setCurrentRow(0)
    assert page.automation is first and Controller.calls == [path]
    page.mode.setCurrentIndex(1)
    assert first.exchange_mode.currentIndex() == 1
    first.exchange_mode.setCurrentIndex(0)
    assert page.mode.currentIndex() == 0


def test_environment_cannot_change_during_account_or_resume_query(qapp, monkeypatch):
    import app.pages.okx_trading as module

    monkeypatch.setattr(module, "OkxTradingPage", Controller)
    page = ToolkitPage(start_auto=True)
    for field in ("_check_process", "_resume_process"):
        setattr(page.automation, field, object())
        page.mode.setCurrentIndex(1)
        assert page.mode.currentIndex() == page.automation.exchange_mode.currentIndex() == 0
        setattr(page.automation, field, None)
    page.mode.setCurrentIndex(1)
    assert page.mode.currentIndex() == page.automation.exchange_mode.currentIndex() == 1


def test_overview_is_lazy_and_live_selection_precedes_controller_creation(qapp, monkeypatch):
    import app.pages.okx_trading as module

    monkeypatch.setattr(module, "OkxTradingPage", Controller)
    page = ToolkitPage()
    assert page.automation is None
    page.mode.setCurrentIndex(1)
    page.nav.setCurrentRow(0)
    assert page.automation.exchange_mode.currentIndex() == 1
