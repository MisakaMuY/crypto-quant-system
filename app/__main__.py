"""程序入口：python -m app [--page relay]"""

import argparse
import sys

from PySide6.QtWidgets import QApplication

from app import APP_NAME
from app.main_window import MainWindow
from app.theme import apply_theme


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app")
    parser.add_argument("--page", help="启动后直接打开的页面，例如 relay（转达板）")
    args, qt_args = parser.parse_known_args()  # 其余参数留给 Qt

    qt_app = QApplication([sys.argv[0], *qt_args])
    qt_app.setApplicationName(APP_NAME)
    apply_theme(qt_app)

    window = MainWindow(start_page=args.page)
    window.show()
    return qt_app.exec()


if __name__ == "__main__":
    sys.exit(main())
