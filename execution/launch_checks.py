"""Local startup checks. Never change permissions, ledger rows, or orders."""

import os
from pathlib import Path
from uuid import uuid4


class StorageUnavailable(RuntimeError):
    def __init__(self, path: Path, error: OSError):
        self.path = path
        self.winerror = getattr(error, "winerror", None)
        self.errno = error.errno
        super().__init__("LOCAL_LEDGER_NOT_WRITABLE")

    def report(self) -> dict:
        return {
            "ok": False,
            "reason": "LOCAL_LEDGER_NOT_WRITABLE",
            "path": str(self.path),
            "errno": self.errno,
            "winerror": self.winerror,
            "ledger_rows_changed": False,
            "permissions_changed": False,
            "orders_submitted": 0,
        }


def require_writable_storage(folder: Path, database: Path | None = None) -> None:
    """Check an existing DB handle and a uniquely owned sidecar, not DB rows."""
    candidate = database or folder
    probe = None
    owned_probe = False
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if database is not None and database.exists():
            with database.open("r+b"):
                pass
        candidate = folder
        probe = folder / (".storage-check-" + uuid4().hex + ".tmp")
        with probe.open("xb") as stream:
            owned_probe = True
            stream.write(b"storage-check")
            stream.flush()
            os.fsync(stream.fileno())
        # Remove only the fresh exclusive-created test file, never an old file.
        probe.unlink()
        probe = None
    except OSError as exc:
        raise StorageUnavailable(candidate, exc) from exc
    finally:
        if owned_probe and probe is not None and probe.is_file():
            try:
                probe.unlink()
            except OSError:
                pass  # A failed cleanup is not permission to touch old files.


def process_alive(pid: int) -> bool | None:
    """None is unknown (including access denied), never proof of termination."""
    if type(pid) is not int or pid <= 0:
        return None
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION only
    if not handle:
        return False if ctypes.get_last_error() == 87 else None
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None
        return code.value == 259
    finally:
        kernel.CloseHandle(handle)
