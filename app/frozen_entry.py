"""Windows executable entry, including existing subprocess module contracts."""

import json
import os
import runpy
import sys
from pathlib import Path

MODULES = {
    "app",
    "data",
    "execution",
    "execution.background",
    "validation_core",
    "research.collector",
    "research.master_goal",
    "research.multifactor_paper",
    "research.multifactor_regression",
}


def restore_stdio():
    """Windowed bootloader leaves stdio None even for a QProcess pipe."""
    if os.name != "nt":
        return
    import ctypes
    import msvcrt

    kernel = ctypes.windll.kernel32
    kernel.GetStdHandle.restype = ctypes.c_void_p
    for name, number in (("stdout", -11), ("stderr", -12)):
        if getattr(sys, name) is None:
            handle = kernel.GetStdHandle(number)
            if handle and handle != ctypes.c_void_p(-1).value:
                fd = msvcrt.open_osfhandle(handle, os.O_WRONLY)
                stream = os.fdopen(fd, "w", encoding="utf-8", errors="replace", buffering=1)
            else:
                stream = open(os.devnull, "w", encoding="utf-8")
            setattr(sys, name, stream)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    restore_stdio()
    install_settings = {}
    if getattr(sys, "frozen", False):
        settings = Path(sys.executable).parent / "Settings" / "desktop.json"
        if settings.is_file():
            install_settings = json.loads(settings.read_bytes())
            for key, variable in (
                ("history_file", "CRYPTOQUANT_LOCAL_HISTORY"),
                ("research_runs", "CRYPTOQUANT_RUNS_DIR"),
                ("research_locations", "CRYPTOQUANT_RESEARCH_LOCATIONS"),
                ("data_store", "CRYPTOQUANT_DATA_STORE"),
            ):
                if install_settings.get(key):
                    os.environ[variable] = install_settings[key]
    if args[:1] == ["-m"]:
        if len(args) < 2 or args[1] not in MODULES:
            raise ValueError("Unsupported application worker module")
        sys.argv = [args[1], *args[2:]]
        runpy.run_module(args[1], run_name="__main__")
        return 0
    if args[:1] == ["--check-storage"]:
        if len(args) != 2:
            raise ValueError("Storage report path required")
        from execution.launch_checks import StorageUnavailable
        from execution.service import check_startup_storage

        try:
            check_startup_storage()
            report = {"ok": True, "ledger_rows_changed": False, "orders_submitted": 0}
        except StorageUnavailable as exc:
            report = exc.report()
        Path(args[1]).write_text(json.dumps(report, indent=2), encoding="utf-8")
        return 0 if report["ok"] else 1
    if args[:1] == ["--verify-official-public"]:
        if len(args) != 2:
            raise ValueError("Official public report path required")
        from exchange.official import OfficialClient

        client = OfficialClient({}, demo=True, allow_writes=False)
        try:
            stamp = client.fetch_time()
            report = {
                "ok": stamp > 0,
                "transport": client.transport_id,
                "demo": True,
                "public_time_received": stamp > 0,
                "credentials_read": False,
                "orders_submitted": 0,
            }
        except Exception as error:
            from execution.transport_diagnostics import failure_category

            report = {"ok": False, "reason": failure_category(error), "orders_submitted": 0}
        finally:
            client.close()
        Path(args[1]).write_text(json.dumps(report, indent=2), encoding="utf-8")
        return 0 if report["ok"] else 1
    if args[:1] == ["--verify-install"]:
        if len(args) != 2:
            raise ValueError("Installation report path required")
        import shutil
        from hashlib import sha256

        import ccxt
        import pandas
        import pyarrow
        from PySide6.QtWidgets import QApplication

        from app.branding import app_icon
        from app.main_window import MainWindow
        from app.validation import batch, runner
        from exchange.official import RUNTIME
        from research.baseline import load_baseline
        from research.locations import ArchiveLocations

        app = QApplication.instance() or QApplication([])
        window = MainWindow(start_page="todos", lazy_pages=True)
        report = {
            "frozen": bool(getattr(sys, "frozen", False)),
            "baseline": load_baseline()["version"],
            "pages": window.stack.count(),
            "goal_categories": window.stack.currentWidget().goal_tree.topLevelItem(0).childCount(),
            "goal_tasks": len(window.stack.currentWidget().goals.members()),
            "research_archive_aliases": len(ArchiveLocations().entries),
            "historical_attempts": len(batch.list_attempts(runner.RUNS_DIR)),
            "historical_reports": len(batch.list_batches(runner.RUNS_DIR)),
            "icon_loaded": not app_icon().isNull(),
            "close_to_tray": hasattr(window, "tray"),
            "tray_menu": [action.text() for action in window.tray.menu.actions()],
            "connection_indicator": hasattr(window, "connection_indicator"),
            "ccxt": ccxt.__version__,
            "pandas": pandas.__version__,
            "pyarrow": pyarrow.__version__,
            "credentials_read": False,
            "exchange_orders": 0,
            "official_runtime_bundled": RUNTIME.is_file(),
            "official_runtime_hash_valid": RUNTIME.is_file()
            and sha256(RUNTIME.read_bytes()).hexdigest()
            == json.loads(RUNTIME.with_name("SourceLock.json").read_bytes())["artifact_sha256"],
            "node_available": shutil.which("node") is not None,
        }
        Path(args[1]).write_text(json.dumps(report, indent=2), encoding="utf-8")
        app.processEvents()
        window.close()
        return 0
    if "--env-file" not in args and install_settings.get("env_file"):
        args.extend(["--env-file", install_settings["env_file"]])
    sys.argv = [sys.argv[0], *args]
    from app.__main__ import main as gui_main

    return gui_main()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        import traceback

        folder = Path(sys.executable).parent / "Logs"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "startup-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        if "-m" not in sys.argv:
            from PySide6.QtWidgets import QApplication, QMessageBox

            app = QApplication.instance() or QApplication([])
            QMessageBox.critical(
                None, "应用启动失败", f"请查看错误记录：{folder / 'startup-error.log'}"
            )
        raise
