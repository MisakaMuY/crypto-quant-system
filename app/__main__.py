"""程序入口：python -m app [--page auto_trader]"""

import argparse
import multiprocessing
import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app import APP_NAME
from app.branding import app_icon
from app.main_window import MainWindow
from app.perf_engine import configure_qt_gpu_before_app, sync_thread_pool
from app.theme import apply_theme
from app.ui_settings import load_ui_settings
from exchange.okx import ENV_FILE
from trader.compute_pool import shutdown_process_pool


def main() -> int:
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(prog="python -m app")
    parser.add_argument("--page", help="启动后直接打开的页面，例如 auto_trader（自动交易）")
    parser.add_argument("--env-file", type=Path, default=ENV_FILE, help="本机模拟账户设置文件")
    parser.add_argument(
        "--auto-start",
        action="store_true",
        help="启动后自动开启模拟盘自动交易（仅限 demo 模式生效）",
    )
    args, qt_args = parser.parse_known_args()  # 其余参数留给 Qt

    if (
        sys.platform == "win32"
        and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen"
        and "-platform" not in qt_args
    ):
        qt_args = [*qt_args, "-platform", "windows:darkmode=2"]

    ui_cfg = load_ui_settings()
    configure_qt_gpu_before_app()
    qt_app = QApplication([sys.argv[0], *qt_args])
    qt_app.setApplicationName(APP_NAME)
    qt_app.setWindowIcon(app_icon())
    # Dynamic concurrency bounded by adaptive hardware profile (always leaves OS headroom)
    sync_thread_pool()
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CryptoQuantSystem.Desktop")
    apply_theme(qt_app, theme_id=ui_cfg.theme_id, scale=ui_cfg.ui_scale)

    start_page = args.page or ui_cfg.start_page
    window = MainWindow(start_page=start_page, env_path=args.env_file, lazy_pages=True)
    anim_overlay = (
        window.play_startup_animation()
        if ui_cfg.startup_animation_enabled and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen"
        else None
    )
    window.show()
    if anim_overlay is not None:
        anim_overlay.start()
        anim_overlay.raise_()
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
    try:
        return qt_app.exec()
    finally:
        shutdown_process_pool()


if __name__ == "__main__":
    sys.exit(main())
