"""Persistent UI theme, workspace preferences, and quick-maintenance helpers."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

VALID_THEMES = ("obsidian_pure", "obsidian_emerald", "obsidian_indigo", "alabaster_light")
VALID_SCALES = (90, 100, 110, 120)
VALID_START_PAGES = ("auto_trader", "okx_trade", "selector_lab", "batch", "research", "data")
VALID_TIMEFRAMES = ("1s", "1m", "5m", "15m", "1h")
VALID_CLOSE_ACTIONS = ("ask", "tray", "quit")
DEFAULT_NAV_ORDER: tuple[str, ...] = ("auto_trader", "selector_lab", "okx_trade", "batch")


def settings_dir() -> Path:
    if env_dir := os.environ.get("CRYPTOQUANT_SETTINGS_DIR"):
        return Path(env_dir)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "Settings"
    return REPO_ROOT / "config"


def runtime_dir() -> Path:
    if env_dir := os.environ.get("CRYPTOQUANT_RUNTIME_DIR"):
        return Path(env_dir)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "Runtime"
    return REPO_ROOT / "data_runtime"


def logs_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "Logs"
    return REPO_ROOT / "data_runtime"


def ui_settings_path() -> Path:
    return settings_dir() / "ui_settings.json"


@dataclass
class UiSettings:
    theme_id: str = "obsidian_emerald"
    ui_scale: int = 100
    start_page: str = "auto_trader"
    default_timeframe: str = "5m"
    skip_demo_confirm: bool = False
    close_action: str = "ask"
    gpu_chart_enabled: bool = True
    startup_animation_enabled: bool = True
    upgrade_antigravity_window: str = "量策技术升级"
    nav_order: list[str] = field(default_factory=lambda: list(DEFAULT_NAV_ORDER))

    def sanitized(self) -> UiSettings:
        theme = self.theme_id if self.theme_id in VALID_THEMES else "obsidian_emerald"
        try:
            scale_val = int(self.ui_scale)
        except Exception:  # noqa: BLE001
            scale_val = 100
        scale = min(VALID_SCALES, key=lambda s: abs(s - scale_val))
        start = self.start_page if self.start_page in VALID_START_PAGES else "auto_trader"
        tf = self.default_timeframe if self.default_timeframe in VALID_TIMEFRAMES else "5m"
        close_act = self.close_action if self.close_action in VALID_CLOSE_ACTIONS else "ask"
        agy_win = str(self.upgrade_antigravity_window or "").strip() or "量策技术升级"
        clean_nav: list[str] = []
        raw_nav = self.nav_order if isinstance(self.nav_order, (list, tuple)) else ()
        for k in raw_nav:
            ks = str(k or "").strip()
            if ks in DEFAULT_NAV_ORDER and ks not in clean_nav:
                clean_nav.append(ks)
        for k in DEFAULT_NAV_ORDER:
            if k not in clean_nav:
                clean_nav.append(k)
        return UiSettings(
            theme_id=theme,
            ui_scale=scale,
            start_page=start,
            default_timeframe=tf,
            skip_demo_confirm=bool(self.skip_demo_confirm),
            close_action=close_act,
            gpu_chart_enabled=bool(self.gpu_chart_enabled),
            startup_animation_enabled=bool(self.startup_animation_enabled),
            upgrade_antigravity_window=agy_win,
            nav_order=clean_nav,
        )


def load_ui_settings() -> UiSettings:
    p = ui_settings_path()
    try:
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                fields = UiSettings.__dataclass_fields__.keys()
                filtered = {k: v for k, v in raw.items() if k in fields}
                return UiSettings(**filtered).sanitized()
    except Exception:  # noqa: BLE001
        pass
    return UiSettings()


def save_ui_settings(settings: UiSettings) -> UiSettings:
    clean = settings.sanitized()
    p = ui_settings_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(asdict(clean), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return clean
