"""Managed persistent multi-process compute pool to bypass Python GIL for heavy quant tasks."""

from __future__ import annotations

import atexit
import ctypes
import multiprocessing
import os
import sys
import threading
from concurrent.futures import ProcessPoolExecutor

_POOL_LOCK = threading.Lock()
_POOL: ProcessPoolExecutor | None = None
_POOL_WORKERS: int = 0
_POOL_ENV_SIG: tuple[str, str] = ("", "")

_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000


def is_worker_process() -> bool:
    """Return True when running inside a spawned compute worker process."""
    return (
        os.environ.get("CRYPTOQUANT_IS_WORKER") == "1"
        or multiprocessing.current_process().name != "MainProcess"
    )


def multiprocessing_enabled() -> bool:
    """Return True when multi-process fan-out is allowed in the current process."""
    return os.environ.get("CRYPTOQUANT_DISABLE_MP") != "1" and not is_worker_process()


def _env_signature() -> tuple[str, str]:
    return (
        os.environ.get("CRYPTOQUANT_SETTINGS_DIR", ""),
        os.environ.get("CRYPTOQUANT_RUNTIME_DIR", ""),
    )


def _init_worker() -> None:
    """Configure spawned worker: avoid BLAS oversubscription & prioritize UI/trading responsiveness."""
    os.environ["CRYPTOQUANT_IS_WORKER"] = "1"
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[var] = "1"
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), _BELOW_NORMAL_PRIORITY_CLASS)
        except Exception:  # noqa: BLE001
            pass


def get_process_pool(max_workers: int) -> ProcessPoolExecutor:
    """Return a warm persistent ProcessPoolExecutor sized to ``max_workers``."""
    global _POOL, _POOL_WORKERS, _POOL_ENV_SIG
    w = max(1, int(max_workers))
    env_sig = _env_signature()
    with _POOL_LOCK:
        broken = _POOL is not None and bool(getattr(_POOL, "_broken", False))
        if _POOL is not None and (broken or _POOL_WORKERS != w or _POOL_ENV_SIG != env_sig):
            old = _POOL
            _POOL = None
            _POOL_WORKERS = 0
            try:
                old.shutdown(wait=not broken, cancel_futures=broken)
            except Exception:  # noqa: BLE001
                pass
        if _POOL is None:
            ctx = multiprocessing.get_context("spawn")
            _POOL = ProcessPoolExecutor(
                max_workers=w,
                mp_context=ctx,
                initializer=_init_worker,
            )
            _POOL_WORKERS = w
            _POOL_ENV_SIG = env_sig
        return _POOL


def reset_process_pool() -> None:
    """Discard a broken or errored pool cleanly without blocking on dead workers."""
    global _POOL, _POOL_WORKERS
    with _POOL_LOCK:
        old = _POOL
        _POOL = None
        _POOL_WORKERS = 0
    if old is not None:
        try:
            old.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass


def shutdown_process_pool() -> None:
    """Terminate all active pool workers cleanly on exit."""
    global _POOL, _POOL_WORKERS
    with _POOL_LOCK:
        old = _POOL
        _POOL = None
        _POOL_WORKERS = 0
    if old is not None:
        try:
            old.shutdown(wait=True, cancel_futures=False)
        except Exception:  # noqa: BLE001
            pass


atexit.register(shutdown_process_pool)
