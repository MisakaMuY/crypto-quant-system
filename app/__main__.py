"""程序入口：python -m app [--page relay]"""

import argparse
import os
import sys
from pathlib import Path

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from app import APP_NAME
from app.branding import app_icon
from app.main_window import MainWindow
from app.theme import apply_theme
from exchange.okx import ENV_FILE


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app")
    parser.add_argument("--page", help="启动后直接打开的页面，例如 auto_trader（自动交易）")
    parser.add_argument("--env-file", type=Path, default=ENV_FILE, help="本机模拟账户设置文件")
    parser.add_argument(
        "--auto-start",
        action="store_true",
        help="启动后自动开启模拟盘自动交易（仅限 demo 模式生效）",
    )
    args, qt_args = parser.parse_known_args()  # 其余参数留给 Qt

    qt_app = QApplication([sys.argv[0], *qt_args])
    qt_app.setApplicationName(APP_NAME)
    qt_app.setWindowIcon(app_icon())
    # Keep plenty of background threads so live chart, forecast, and account refreshes never block each other
    QThreadPool.globalInstance().setMaxThreadCount(max(10, (os.cpu_count() or 4) * 2))
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CryptoQuantSystem.Desktop")
    apply_theme(qt_app)

    window = MainWindow(start_page=args.page, env_path=args.env_file, lazy_pages=True)
    window.show()
    if args.auto_start:
        from PySide6.QtCore import QTimer

        def _try_auto_start() -> None:
            page = window.stack.currentWidget()
            if (
                hasattr(page, "settings")
                and getattr(page.settings, "mode", None) == "demo"
                and hasattr(page, "_start_engine")
            ):
                page._start_engine()

        QTimer.singleShot(800, window, _try_auto_start)
    return qt_app.exec()


if __name__ == "__main__":
    sys.exit(main())
