from PySide6.QtGui import QIcon

from app.branding import ASSETS, app_icon
from app.main_window import MainWindow


def test_icon_has_requested_white_background_and_five_black_squares(qapp):
    image = app_icon().pixmap(128, 128).toImage()
    assert image.pixelColor(64, 12).name() == "#ffffff"
    for x, y in [(38, 38), (90, 38), (64, 64), (38, 90), (90, 90)]:
        assert image.pixelColor(x, y).name() == "#000000"
    assert image.pixelColor(64, 38).name() == "#ffffff"
    assert not QIcon(str(ASSETS / "app-icon.ico")).isNull()


def test_window_uses_application_icon(qapp):
    window = MainWindow(start_page="todos")
    assert not window.windowIcon().isNull()
