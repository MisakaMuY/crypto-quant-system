"""Windows helper to reliably bring an existing Antigravity desktop window to foreground or launch Antigravity."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

if sys.platform == "win32":
    from ctypes import wintypes

    _SW_SHOWNORMAL = 1
    _SW_SHOW = 5
    _SW_RESTORE = 9
    _GWL_EXSTYLE = -20
    _WS_EX_TOOLWINDOW = 0x00000080
    _DWMWA_CLOAKED = 14
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _ASFW_ANY = 0xFFFFFFFF
    _HWND_TOPMOST = ctypes.c_void_p(-1)
    _HWND_NOTOPMOST = ctypes.c_void_p(-2)
    _SWP_NOSIZE = 0x0001
    _SWP_NOMOVE = 0x0002
    _SWP_SHOWWINDOW = 0x0040
    _VK_MENU = 0x12
    _KEYEVENTF_EXTENDEDKEY = 0x0001
    _KEYEVENTF_KEYUP = 0x0002

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _win32_apis():
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
        user32.AllowSetForegroundWindow.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.SwitchToThisWindow.restype = None
        user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
        user32.keybd_event.restype = None

        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        dwmapi = None
        try:
            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        except Exception:  # noqa: BLE001
            dwmapi = None

        return user32, kernel32, dwmapi


def find_antigravity_exe() -> Path | None:
    """Locate Antigravity.exe on Windows via standard install path or HKCU URL handler."""
    if sys.platform != "win32":
        return None
    local_app = os.environ.get("LOCALAPPDATA")
    candidates: list[Path] = []
    if local_app:
        candidates.append(Path(local_app) / "Programs" / "Antigravity" / "Antigravity.exe")
    candidates.append(Path.home() / "AppData" / "Local" / "Programs" / "Antigravity" / "Antigravity.exe")
    for p in candidates:
        if p.is_file():
            return p

    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\antigravity\shell\open\command") as key:
            cmd, _ = winreg.QueryValueEx(key, "")
            if isinstance(cmd, str):
                cleaned = cmd.strip()
                if cleaned.startswith('"'):
                    exe_str = cleaned.split('"', 2)[1]
                else:
                    exe_str = cleaned.split(" ", 1)[0]
                p = Path(exe_str)
                if p.is_file():
                    return p
    except Exception:  # noqa: BLE001
        pass
    return None


def _process_basename(kernel32, pid: int) -> str:
    if pid <= 0:
        return ""
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name.lower()
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _is_window_cloaked(dwmapi, hwnd: int) -> bool:
    if dwmapi is None:
        return False
    try:
        cloaked = wintypes.DWORD(0)
        hr = dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        return hr == 0 and cloaked.value != 0
    except Exception:  # noqa: BLE001
        return False


def _find_matching_antigravity_hwnd(target_hint: str) -> tuple[int, str]:
    """Find best visible Antigravity top-level HWND matching `target_hint` (with exe-name + size filtering)."""
    if sys.platform != "win32":
        return 0, ""

    user32, kernel32, dwmapi = _win32_apis()
    hint_l = (target_hint or "").strip().lower()
    # (priority, -area, hwnd, title) — smaller priority wins
    candidates: list[tuple[int, int, int, str]] = []
    pid_name_cache: dict[int, str] = {}

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if _is_window_cloaked(dwmapi, hwnd):
            return True
        ex_style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if ex_style & _WS_EX_TOOLWINDOW:
            return True

        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True

        iconic = bool(user32.IsIconic(hwnd))
        rect = wintypes.RECT()
        area = 0
        if not iconic:
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            # Skip invisible/zero-size Electron helper top-level windows
            if w < 200 or h < 120:
                return True
            area = w * h

        pid_dw = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_dw))
        pid = int(pid_dw.value)
        if pid not in pid_name_cache:
            pid_name_cache[pid] = _process_basename(kernel32, pid)
        is_agy_proc = pid_name_cache[pid] == "antigravity.exe"

        tl = title.lower()
        has_hint = bool(hint_l and hint_l in tl)
        has_agy_title = "antigravity" in tl

        if is_agy_proc and has_hint:
            prio = 0
        elif has_hint and has_agy_title:
            prio = 1
        elif is_agy_proc and has_agy_title:
            prio = 2 if not iconic else 3
        elif is_agy_proc:
            prio = 4 if not iconic else 5
        elif has_agy_title:
            prio = 6
        else:
            return True

        candidates.append((prio, -area, int(hwnd), title))
        return True

    cb_ref = _WNDENUMPROC(_cb)
    user32.EnumWindows(cb_ref, 0)
    if not candidates:
        return 0, ""
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, best_hwnd, best_title = candidates[0]
    return best_hwnd, best_title


def _is_hwnd_foreground(user32, hwnd: int) -> bool:
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    if int(fg) == int(hwnd):
        return True
    fg_pid = wintypes.DWORD(0)
    tgt_pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid))
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(tgt_pid))
    return fg_pid.value != 0 and fg_pid.value == tgt_pid.value


def _activate_hwnd(hwnd: int) -> bool:
    """Reliably bring `hwnd` to the Windows foreground, bypassing Foreground Lock Timeout."""
    if sys.platform != "win32" or not hwnd:
        return False

    user32, kernel32, _ = _win32_apis()
    user32.AllowSetForegroundWindow(_ASFW_ANY)

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW_RESTORE)
    else:
        user32.ShowWindow(hwnd, _SW_SHOW)

    cur_tid = int(kernel32.GetCurrentThreadId())
    fg_hwnd = user32.GetForegroundWindow()
    fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
    tgt_tid = int(user32.GetWindowThreadProcessId(hwnd, None))

    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))

        flags = _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW
        user32.SetWindowPos(hwnd, _HWND_TOPMOST, 0, 0, 0, 0, flags)
        user32.SetWindowPos(hwnd, _HWND_NOTOPMOST, 0, 0, 0, 0, flags)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SwitchToThisWindow(hwnd, True)
    finally:
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, tgt_tid, False)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)

    if _is_hwnd_foreground(user32, hwnd):
        return True

    # Final fallback: harmless Alt press/release satisfies Windows foreground lock check
    try:
        user32.keybd_event(_VK_MENU, 0, _KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(_VK_MENU, 0, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP, 0)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SwitchToThisWindow(hwnd, True)
    except Exception:  # noqa: BLE001
        pass
    return _is_hwnd_foreground(user32, hwnd)


def _launch_exe_foreground(exe: Path) -> bool:
    """Launch `exe` with foreground activation rights (avoiding DETACHED_PROCESS)."""
    if sys.platform != "win32":
        return False
    try:
        user32, _, _ = _win32_apis()
        user32.AllowSetForegroundWindow(_ASFW_ANY)
    except Exception:  # noqa: BLE001
        pass

    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_int,
        ]
        shell32.ShellExecuteW.restype = wintypes.HINSTANCE
        rc = shell32.ShellExecuteW(None, "open", str(exe), None, str(exe.parent), _SW_SHOWNORMAL)
        if rc and int(rc) > 32:
            return True
    except Exception:  # noqa: BLE001
        pass

    try:
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=flags)
        return True
    except Exception:  # noqa: BLE001
        return False


def launch_or_focus_antigravity(target_window_hint: str = "量策技术升级") -> tuple[str, str]:
    """Focus an open Antigravity desktop window (preferring `target_window_hint`) or launch Antigravity.exe.

    Returns ``(status, detail)`` where status is ``"focused"``, ``"focus_blocked"``, ``"launched"``, or ``"not_found"``.
    """
    if sys.platform != "win32":
        return "not_found", "仅支持在 Windows 桌面环境自动唤起 Antigravity"

    try:
        hwnd, title = _find_matching_antigravity_hwnd(target_window_hint)
        if hwnd:
            if _activate_hwnd(hwnd):
                return "focused", title
            # Window already exists (Electron single-instance): do NOT spawn a duplicate launcher exe
            return "focus_blocked", f"已检测到窗口「{title}」，但被 Windows 前台焦点锁拦截"
    except Exception:  # noqa: BLE001
        pass

    exe = find_antigravity_exe()
    if exe is not None and _launch_exe_foreground(exe):
        return "launched", str(exe)

    return "not_found", "未在本机找到已安装的 Antigravity 桌面程序"
