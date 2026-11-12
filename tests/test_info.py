from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.info import InfoButton


def test_explanation_opens_as_dismissible_popup(qapp):
    button = InfoButton("种子", "随机抽样编号，不代表收益。")
    button.show()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert button.popup.isVisible()
    assert QApplication.activePopupWidget() is button.popup
    assert button.popup.windowFlags() & Qt.WindowType.Popup
    QTest.keyClick(button.popup, Qt.Key.Key_Escape)
    assert not button.popup.isVisible()
