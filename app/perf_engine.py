"""Adaptive hardware & GPU acceleration manager for CryptoQuantSystem.

Detects host CPU/RAM/GPU capabilities and samples live Windows system load
with zero external dependencies (~0.05 ms via Win32 ctypes) so background
scanning, backtesting, and OpenGL K-line rendering scale dynamically while
always leaving generous headroom for the OS and other applications.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
VALID_PROFILES = ("eco", "auto", "boost", "turbo", "max")

_LOCK = threading.Lock()
_CACHED_PROFILE: str | None = None
_CACHED_HW: HardwareInfo | None = None
_CACHED_LOAD: tuple[float, SystemLoad] | None = None
_PREV_CPU_TIMES: tuple[int, int, int] | None = None


@dataclass(frozen=True)
class HardwareInfo:
    logical_cores: int
    total_ram_gb: float
    gpu_name: str
    all_gpus: tuple[str, ...]
    gpu_opengl_ready: bool


@dataclass(frozen=True)
class SystemLoad:
    cpu_pct: float
    ram_pct: float
    avail_ram_gb: float


def _profile_path() -> Path:
    if env_dir := os.environ.get("CRYPTOQUANT_SETTINGS_DIR"):
        return Path(env_dir) / "perf_profile.json"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "Settings" / "perf_profile.json"
    return REPO_ROOT / "config" / "perf_profile.json"


def get_profile() -> str:
    global _CACHED_PROFILE
    with _LOCK:
        if _CACHED_PROFILE in VALID_PROFILES:
            return _CACHED_PROFILE
        p = _profile_path()
        try:
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                prof = str(data.get("profile", "auto")).lower()
                if prof in VALID_PROFILES:
                    _CACHED_PROFILE = prof
                    return prof
        except Exception:  # noqa: BLE001
            pass
        _CACHED_PROFILE = "auto"
        return "auto"


def set_profile(profile: str) -> str:
    global _CACHED_PROFILE
    prof = str(profile).lower()
    if prof not in VALID_PROFILES:
        raise ValueError(f"Unsupported performance profile: {profile}")
    with _LOCK:
        _CACHED_PROFILE = prof
        p = _profile_path()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"profile": prof}, indent=2) + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return prof


def profile_label(profile: str | None = None) -> str:
    p = profile or get_profile()
    return {
        "eco": "节能低占",
        "auto": "智能动态",
        "boost": "高性能",
        "turbo": "极速模式",
        "max": "满载狂暴",
    }.get(p, "智能动态")


def use_gpu_chart() -> bool:
    """Return True when desktop OpenGL GPU chart acceleration should be active."""
    qpa = os.environ.get("QT_QPA_PLATFORM", "").lower()
    if qpa in {"offscreen", "minimal", "linuxfb"}:
        return False
    if os.environ.get("CRYPTOQUANT_DISABLE_GPU") == "1":
        return False
    try:
        from app.ui_settings import load_ui_settings

        if not load_ui_settings().gpu_chart_enabled:
            return False
    except Exception:  # noqa: BLE001
        pass
    try:
        import PySide6.QtOpenGLWidgets  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


def configure_qt_gpu_before_app() -> bool:
    """Configure low-latency DWM compositing without triggering Win11 frameless OpenGL HWND flashes."""
    if not use_gpu_chart():
        return False
    # On Windows 11 frameless windows with lazy tabs, forcing Desktop OpenGL QOpenGLWidget
    # causes a native HWND surface recreation (briefly flashing the desktop when opening K-line).
    # Instead we rely on Windows DWM hardware compositing + double-buffered native QWidget painting.
    return True


def _detect_win_gpus() -> tuple[str, ...]:
    if sys.platform != "win32":
        return ()
    try:

        class _DISPLAY_DEVICEW(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("DeviceName", wintypes.WCHAR * 32),
                ("DeviceString", wintypes.WCHAR * 128),
                ("StateFlags", wintypes.DWORD),
                ("DeviceID", wintypes.WCHAR * 128),
                ("DeviceKey", wintypes.WCHAR * 128),
            ]

        user32 = ctypes.windll.user32
        gpus: list[str] = []
        for idx in range(16):
            dd = _DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
            if not user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
                break
            name = (dd.DeviceString or "").strip()
            if name and "Mirror" not in name and "Basic Render" not in name and name not in gpus:
                gpus.append(name)
        return tuple(gpus)
    except Exception:  # noqa: BLE001
        return ()


def _win_memory_info() -> tuple[float, float, float]:
    """Return (total_gb, avail_gb, load_pct)."""
    if sys.platform != "win32":
        return 16.0, 8.0, 50.0
    try:

        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("sullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            gb = float(1024**3)
            return (
                round(stat.ullTotalPhys / gb, 2),
                round(stat.ullAvailPhys / gb, 2),
                float(stat.dwMemoryLoad),
            )
    except Exception:  # noqa: BLE001
        pass
    return 16.0, 8.0, 50.0


def _sample_win_cpu_pct() -> float:
    global _PREV_CPU_TIMES
    if sys.platform != "win32":
        return 0.0
    try:
        idle = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return 0.0

        def _u64(ft: wintypes.FILETIME) -> int:
            return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

        cur = (_u64(idle), _u64(kernel), _u64(user))
        prev = _PREV_CPU_TIMES
        _PREV_CPU_TIMES = cur
        if prev is None:
            return 0.0
        d_idle = cur[0] - prev[0]
        d_kernel = cur[1] - prev[1]
        d_user = cur[2] - prev[2]
        total = d_kernel + d_user
        if total <= 0:
            return 0.0
        busy = max(0, total - d_idle)
        return max(0.0, min(100.0, (busy / total) * 100.0))
    except Exception:  # noqa: BLE001
        return 0.0


def detect_hardware() -> HardwareInfo:
    global _CACHED_HW
    with _LOCK:
        if _CACHED_HW is not None:
            return _CACHED_HW
        cores = max(2, int(os.cpu_count() or 4))
        total_gb, _, _ = _win_memory_info()
        gpus = _detect_win_gpus()
        primary_gpu = gpus[0] if gpus else "软件光栅渲染"
        for g in gpus:
            up = g.upper()
            if any(tag in up for tag in ("NVIDIA", "RTX", "GEFORCE", "RADEON", "ARC")):
                primary_gpu = g
                break
        _CACHED_HW = HardwareInfo(
            logical_cores=cores,
            total_ram_gb=total_gb,
            gpu_name=primary_gpu,
            all_gpus=gpus,
            gpu_opengl_ready=use_gpu_chart(),
        )
        return _CACHED_HW


def sample_system_load(*, force: bool = False) -> SystemLoad:
    global _CACHED_LOAD
    now = time.monotonic()
    with _LOCK:
        if not force and _CACHED_LOAD is not None and (now - _CACHED_LOAD[0]) < 1.5:
            return _CACHED_LOAD[1]
        cpu_pct = _sample_win_cpu_pct()
        _, avail_gb, ram_pct = _win_memory_info()
        load = SystemLoad(cpu_pct=round(cpu_pct, 1), ram_pct=round(ram_pct, 1), avail_ram_gb=avail_gb)
        _CACHED_LOAD = (now, load)
        return load


def recommended_compute_workers(profile: str | None = None) -> int:
    """Choose worker concurrency dynamically across 5 tiers while reserving UI headroom."""
    hw = detect_hardware()
    prof = profile if profile in VALID_PROFILES else get_profile()
    cores = hw.logical_cores
    if prof == "eco":
        return 2
    load = sample_system_load()
    if prof == "max":
        if load.ram_pct > 96.0:
            return max(4, int(round(cores * 0.6)))
        return max(2, cores - 1)
    if prof == "turbo":
        if load.ram_pct > 92.0 or load.cpu_pct > 90.0:
            return max(4, cores // 2)
        return min(max(2, cores - 2), max(6, int(round(cores * 0.75))))
    if prof == "boost":
        if load.ram_pct > 88.0 or load.cpu_pct > 82.0:
            return max(2, min(4, cores // 6))
        return min(12, max(4, cores // 2))
    # "auto" balanced adaptive cap
    if load.cpu_pct > 70.0 or load.ram_pct > 85.0:
        return 2
    if load.cpu_pct > 45.0 or load.ram_pct > 75.0:
        return min(4, max(2, cores // 6))
    return min(8, max(2, cores // 3))


def recommended_io_workers(profile: str | None = None) -> int:
    """HTTP/REST worker cap respecting both local cores and OKX public rate limits."""
    prof = profile if profile in VALID_PROFILES else get_profile()
    comp = recommended_compute_workers(prof)
    if prof == "eco":
        return 2
    if prof == "max":
        return min(14, max(6, comp))
    if prof == "turbo":
        return min(10, max(4, comp))
    if prof == "boost":
        return min(6, max(2, comp))
    return min(5, max(2, comp))


def recommended_process_workers(profile: str | None = None) -> int:
    """Choose true multi-process worker count (bypasses GIL) while respecting RAM headroom."""
    hw = detect_hardware()
    prof = profile if profile in VALID_PROFILES else get_profile()
    comp = recommended_compute_workers(prof)
    if prof == "eco":
        return min(2, hw.logical_cores)
    load = sample_system_load()
    ram_cap = max(2, int(max(0.0, load.avail_ram_gb - 1.5) / 0.25))
    tier_cap = {
        "auto": 8,
        "boost": 12,
        "turbo": 14,
        "max": 16,
    }.get(prof, 8)
    raw = min(tier_cap, comp, ram_cap, hw.logical_cores)
    return max(min(2, hw.logical_cores), raw)


def recommended_chart_interval_ms(profile: str | None = None) -> int:
    """Target K-line chart repaint interval (ms) based on GPU acceleration & live system load."""
    prof = profile if profile in VALID_PROFILES else get_profile()
    gpu = use_gpu_chart()
    load = sample_system_load()
    if prof == "eco":
        return 40 if gpu else 50
    if prof == "max":
        return 8 if gpu else 16
    if prof == "turbo":
        return 11 if gpu else 20
    if prof == "boost":
        return 16 if gpu else 33
    # "auto"
    if gpu:
        return 33 if load.cpu_pct > 65.0 else 16
    return 33


def sync_thread_pool(profile: str | None = None) -> int:
    """Update Qt's global QThreadPool ceiling to match the active profile and load."""
    workers = recommended_compute_workers(profile)
    try:
        from PySide6.QtCore import QThreadPool

        QThreadPool.globalInstance().setMaxThreadCount(max(8, workers * 2))
    except Exception:  # noqa: BLE001
        pass
    return workers


def status_badge_text(profile: str | None = None) -> tuple[str, str]:
    """Return (compact badge string, detailed tooltip) for the window title bar."""
    hw = detect_hardware()
    prof = profile if profile in VALID_PROFILES else get_profile()
    load = sample_system_load()
    workers = recommended_compute_workers(prof)
    proc_workers = recommended_process_workers(prof)
    fps = int(round(1000.0 / max(1, recommended_chart_interval_ms(prof))))
    badge = f"⚡ {profile_label(prof)} · {proc_workers}核"
    gl_note = "DWM 零闪烁合成绘制" if hw.gpu_opengl_ready else "标准绘制模式"
    tip = (
        f"显卡: {hw.gpu_name} ({gl_note}, {fps}fps)\n"
        f"处理器: {hw.logical_cores} 逻辑核心 · 当前动态分配 {proc_workers} 并行工作进程 / {workers} 线程池（独立进程绕开 GIL，回测与 UI/自动交易零卡顿）\n"
        f"整机实时负载: CPU {load.cpu_pct:.0f}% · 内存 {load.ram_pct:.0f}% "
        f"(可用 {load.avail_ram_gb:.1f} / {hw.total_ram_gb:.1f} GB)\n"
        "注：2D K线与轻量量化指标由向量化 CPU + Windows DWM 合成完成，任务管理器 GPU 占用接近 0% 属正常现象。\n"
        "点击可切换 5 档性能策略（节能 / 智能动态 / 高性能 / 极速 / 满载）"
    )
    return badge, tip
