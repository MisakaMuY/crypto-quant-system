"""Obsidian Quant Design System: 3 hot-swappable dark themes, complete QPalette & ComboBox white-popup fix."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QRect, QSize, QStandardPaths, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)

from app.branding import ASSETS

THEMES: dict[str, dict[str, str]] = {
    "obsidian_pure": {
        "name": "极黑曜石",
        "subtitle": "极致纯黑基底 · 银白高对比",
        "bg": "#030305",
        "sidebar": "#060608",
        "card": "#0B0B0E",
        "surface": "#111116",
        "surface_hover": "#191922",
        "popup": "#09090C",
        "th_bg": "#08080B",
        "row_alt": "#08080B",
        "border": "#1A1A22",
        "border_strong": "#2A2A36",
        "text": "#F3F4F6",
        "muted": "#8E95A5",
        "faint": "#596070",
        "accent": "#E2E8F0",
        "accent_fg": "#050608",
        "accent_hover": "#FFFFFF",
        "accent_soft": "rgba(226, 232, 240, 0.13)",
        "accent_border": "#64748B",
        "accent_text": "#F8FAFC",
        "sel_bg": "#1E2029",
        "editor_bg": "#050508",
        "editor_fg": "#D5DCE8",
        "is_light": "0",
    },
    "obsidian_emerald": {
        "name": "曜石翡翠",
        "subtitle": "深邃纯黑基底 · 翡翠青绿高光（默认）",
        "bg": "#040507",
        "sidebar": "#07080B",
        "card": "#0C0E12",
        "surface": "#12151C",
        "surface_hover": "#1A1F29",
        "popup": "#090B0F",
        "th_bg": "#090B0E",
        "row_alt": "#090B0F",
        "border": "#181C24",
        "border_strong": "#262D3B",
        "text": "#EFF2F7",
        "muted": "#8A93A4",
        "faint": "#576072",
        "accent": "#34D399",
        "accent_fg": "#03150E",
        "accent_hover": "#4ADE80",
        "accent_soft": "rgba(52, 211, 153, 0.14)",
        "accent_border": "#26785B",
        "accent_text": "#6EE7B7",
        "sel_bg": "#112921",
        "editor_bg": "#050609",
        "editor_fg": "#D2DAE6",
        "is_light": "0",
    },
    "obsidian_indigo": {
        "name": "曜石蓝紫",
        "subtitle": "深邃纯黑基底 · 冷调星云蓝紫高光",
        "bg": "#040508",
        "sidebar": "#07080D",
        "card": "#0C0E15",
        "surface": "#131621",
        "surface_hover": "#1C2030",
        "popup": "#0A0B11",
        "th_bg": "#090B11",
        "row_alt": "#090B11",
        "border": "#1A1D2B",
        "border_strong": "#2A2F45",
        "text": "#EFF2F7",
        "muted": "#8A93A8",
        "faint": "#586077",
        "accent": "#818CF8",
        "accent_fg": "#070812",
        "accent_hover": "#A5B4FC",
        "accent_soft": "rgba(129, 140, 248, 0.16)",
        "accent_border": "#5861C4",
        "accent_text": "#C7D2FE",
        "sel_bg": "#1A1E3B",
        "editor_bg": "#05060B",
        "editor_fg": "#D2DAE6",
        "is_light": "0",
    },
    "alabaster_light": {
        "name": "极简纯白",
        "subtitle": "纯净亮白基底 · 深墨字体与细框线",
        "bg": "#FFFFFF",
        "sidebar": "#F6F7F9",
        "card": "#FFFFFF",
        "surface": "#F1F3F6",
        "surface_hover": "#E5E9EF",
        "popup": "#FFFFFF",
        "th_bg": "#F6F8FA",
        "row_alt": "#FAFBFD",
        "border": "#E2E6ED",
        "border_strong": "#C5CDD9",
        "text": "#111827",
        "muted": "#4B5563",
        "faint": "#6B7280",
        "accent": "#0F766E",
        "accent_fg": "#FFFFFF",
        "accent_hover": "#0D9488",
        "accent_soft": "rgba(15, 118, 110, 0.10)",
        "accent_border": "#14B8A6",
        "accent_text": "#0F766E",
        "sel_bg": "#E6F4F1",
        "editor_bg": "#F8FAFC",
        "editor_fg": "#1E293B",
        "is_light": "1",
    },
}

_ACTIVE_THEME_ID = "obsidian_emerald"
_THEME_GENERATION = 0
COLORS = dict(THEMES[_ACTIVE_THEME_ID])


def active_theme_id() -> str:
    return _ACTIVE_THEME_ID


def get_theme_tokens(theme_id: str | None = None) -> dict[str, str]:
    tid = theme_id if (theme_id and theme_id in THEMES) else _ACTIVE_THEME_ID
    return dict(THEMES[tid])


def is_light_theme(theme_id: str | None = None) -> bool:
    return get_theme_tokens(theme_id).get("is_light") == "1"


def tinted_svg_icon(svg_path: Path, color: str | None = None, size: int = 20) -> QIcon:
    """Render an SVG icon and recolor its strokes cleanly for dark or light themes."""
    if not svg_path.is_file():
        return QIcon()
    src = QIcon(str(svg_path)).pixmap(size * 2, size * 2)
    if src.isNull():
        return QIcon(str(svg_path))
    fill_col = QColor(color or ("#334155" if is_light_theme() else "#94A3B8"))
    tinted = QPixmap(src.size())
    tinted.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tinted)
    painter.drawPixmap(0, 0, src)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(tinted.rect(), fill_col)
    painter.end()
    tinted.setDevicePixelRatio(2.0)
    return QIcon(tinted)


def build_dark_palette(tokens: dict[str, str] | None = None) -> QPalette:
    """Explicit dark QPalette covering every role so Windows Qt6 never falls back to white Base."""
    t = tokens or get_theme_tokens()
    pal = QPalette()
    bg = QColor(t["bg"])
    sidebar = QColor(t["sidebar"])
    surface = QColor(t["surface"])
    text = QColor(t["text"])
    muted = QColor(t["muted"])
    faint = QColor(t["faint"])
    border = QColor(t["border_strong"])
    sel_bg = QColor(t["sel_bg"])
    accent_text = QColor(t["accent_text"])
    popup = QColor(t["popup"])

    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        pal.setColor(group, QPalette.ColorRole.Window, bg)
        pal.setColor(group, QPalette.ColorRole.WindowText, text)
        pal.setColor(group, QPalette.ColorRole.Base, popup)
        pal.setColor(group, QPalette.ColorRole.AlternateBase, sidebar)
        pal.setColor(group, QPalette.ColorRole.ToolTipBase, QColor(t["card"]))
        pal.setColor(group, QPalette.ColorRole.ToolTipText, text)
        pal.setColor(group, QPalette.ColorRole.PlaceholderText, faint)
        pal.setColor(group, QPalette.ColorRole.Text, text)
        pal.setColor(group, QPalette.ColorRole.Button, surface)
        pal.setColor(group, QPalette.ColorRole.ButtonText, text)
        pal.setColor(group, QPalette.ColorRole.BrightText, QColor("#000000" if t.get("is_light") == "1" else "#FFFFFF"))
        pal.setColor(group, QPalette.ColorRole.Light, QColor(t["surface_hover"]))
        pal.setColor(group, QPalette.ColorRole.Midlight, surface)
        pal.setColor(group, QPalette.ColorRole.Mid, border)
        pal.setColor(group, QPalette.ColorRole.Dark, sidebar)
        pal.setColor(group, QPalette.ColorRole.Shadow, QColor("#CBD5E1" if t.get("is_light") == "1" else "#020305"))
        pal.setColor(group, QPalette.ColorRole.Highlight, sel_bg)
        pal.setColor(group, QPalette.ColorRole.HighlightedText, accent_text)
        pal.setColor(group, QPalette.ColorRole.Link, accent_text)
        pal.setColor(group, QPalette.ColorRole.LinkVisited, muted)

    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, faint)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, faint)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, faint)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, sidebar)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Window, bg)
    return pal


class DarkComboBoxDelegate(QStyledItemDelegate):
    """Owner-drawn dropdown item delegate preventing Windows Qt6 white-popup rendering glitches."""

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        sz = super().sizeHint(option, index)
        return QSize(sz.width(), max(sz.height(), 30))

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        t = get_theme_tokens()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = option.rect
        painter.fillRect(rect, QColor(t["popup"]))

        state = option.state
        selected = bool(state & QStyle.StateFlag.State_Selected)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)
        enabled = bool(state & QStyle.StateFlag.State_Enabled)

        if selected or hovered:
            pill = QRect(rect.left() + 4, rect.top() + 2, max(8, rect.width() - 8), max(8, rect.height() - 4))
            bg = QColor(t["sel_bg"] if selected else t["surface_hover"])
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(pill, 6, 6)

        if not enabled:
            fg = QColor(t["faint"])
        elif selected:
            fg = QColor(t["accent_text"])
        else:
            fg = QColor(t["text"])

        painter.setPen(fg)
        font = option.font
        if selected:
            font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)

        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        text_rect = rect.adjusted(12, 0, -12, 0)
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextSingleLine,
            text,
        )
        painter.restore()


_COMBO_WATCH_EVENTS = frozenset(
    {
        QEvent.Type.Polish,
        QEvent.Type.Show,
        QEvent.Type.MouseButtonPress,
        QEvent.Type.FocusIn,
    }
)


class ComboDarkPopupFix(QObject):
    """Application-wide filter attaching DarkComboBoxDelegate & theme QPalette to every QComboBox popup."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._in_fix = False

    def fix_combo(self, combo: QComboBox) -> None:
        if self._in_fix:
            return
        if combo.property("_obsidian_combo_ver") == _THEME_GENERATION and isinstance(
            combo.itemDelegate(), DarkComboBoxDelegate
        ):
            return
        self._in_fix = True
        try:
            t = get_theme_tokens()
            pal = build_dark_palette(t)
            if not isinstance(combo.itemDelegate(), DarkComboBoxDelegate):
                combo.setItemDelegate(DarkComboBoxDelegate(combo))
            combo.setPalette(pal)

            view = combo.view()
            if view is not None:
                view.setPalette(pal)
                view.setAutoFillBackground(True)
                vp = view.viewport()
                if vp is not None:
                    vp.setPalette(pal)
                    vp.setAutoFillBackground(True)
                view.setStyleSheet(
                    f"QAbstractItemView {{"
                    f" background: {t['popup']}; color: {t['text']};"
                    f" border: 1px solid {t['border_strong']}; border-radius: 8px;"
                    f" padding: 4px; outline: none;"
                    f" selection-background-color: {t['sel_bg']}; selection-color: {t['accent_text']};"
                    f"}}"
                )
                container = view.parentWidget()
                if container is not None and container is not combo and isinstance(container, QFrame):
                    container.setPalette(pal)
                    container.setAutoFillBackground(True)
                    container.setStyleSheet(
                        f"background: {t['popup']}; color: {t['text']}; border: 1px solid {t['border_strong']};"
                    )
            combo.setProperty("_obsidian_combo_ver", _THEME_GENERATION)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._in_fix = False

    def eventFilter(self, obj: Any, event: QEvent) -> bool:
        etype = event.type()
        if etype not in _COMBO_WATCH_EVENTS:
            return False
        if isinstance(obj, QComboBox):
            self.fix_combo(obj)
        elif (
            etype == QEvent.Type.Show
            and isinstance(obj, QFrame)
            and obj.metaObject().className() == "QComboBoxPrivateContainer"
        ):
            t = get_theme_tokens()
            obj.setPalette(build_dark_palette(t))
            obj.setAutoFillBackground(True)
            obj.setStyleSheet(
                f"background: {t['popup']}; color: {t['text']}; border: 1px solid {t['border_strong']};"
            )
            parent_combo = obj.parent()
            if isinstance(parent_combo, QComboBox):
                self.fix_combo(parent_combo)
        return False


def compile_stylesheet(theme_id: str | None = None) -> str:
    t = get_theme_tokens(theme_id)
    light = is_light_theme(theme_id)
    down = (ASSETS / "chevron-down.svg").as_posix()
    up = (ASSETS / "chevron-up.svg").as_posix()
    check = (ASSETS / ("check-light.svg" if light else "check.svg")).as_posix()

    nav_hover = "rgba(15, 23, 42, 0.05)" if light else "rgba(255, 255, 255, 0.04)"
    tab_hover = "rgba(15, 23, 42, 0.04)" if light else "rgba(255, 255, 255, 0.03)"
    sb_handle = "rgba(100, 116, 139, 0.28)" if light else "rgba(148, 163, 184, 0.24)"
    sb_hover = "rgba(71, 85, 105, 0.48)" if light else "rgba(148, 163, 184, 0.44)"
    live_bg = "#FEE2E2" if light else "#4A1B1E"
    live_fg = "#B91C1C" if light else "#FFB4B4"
    live_border = "#FCA5A5" if light else "#8A3439"
    danger_bg = "#FEE2E2" if light else "#481D20"
    danger_border = "#F87171" if light else "#7C3236"
    danger_fg = "#B91C1C" if light else "#FFB8BC"
    danger_hover_bg = "#FECACA" if light else "#61262A"
    danger_hover_border = "#EF4444" if light else "#9E3F44"
    stop_disabled_bg = "#F1F5F9" if light else "#251618"
    stop_disabled_fg = "#94A3B8" if light else "#6E4A4D"
    stop_disabled_border = "#CBD5E1" if light else "#472226"
    start_disabled_bg = "#E2E8F0" if light else t["surface"]
    start_disabled_fg = "#94A3B8" if light else t["faint"]
    start_disabled_border = "#CBD5E1" if light else t["border"]
    fc_chk_bg = "#EDE9FE" if light else "#221C3F"
    fc_chk_fg = "#5B21B6" if light else "#DDD6FE"
    fc_tag_fg = "#6D28D9" if light else "#C4B5FD"
    saved_badge_bg = "#DCFCE7" if light else "#112921"
    saved_badge_fg = "#15803D" if light else "#6EE7B7"
    unsaved_badge_bg = "#FEF3C7" if light else "#2B2110"
    unsaved_badge_fg = "#B45309" if light else "#F3C168"

    return f"""
/* ==== Obsidian & Alabaster Quant Global Surface & Typography ==== */
QWidget {{
    background: {t["bg"]};
    color: {t["text"]};
}}
QMainWindow, #WindowShell {{
    background: {t["border"]};
}}
QLabel, QCheckBox {{
    background: transparent;
}}
QToolTip {{
    background: {t["card"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 6px;
    padding: 7px 9px;
}}

/* ==== Custom Frameless TitleBar ==== */
QFrame#TitleBar {{
    background: {t["sidebar"]};
    border-bottom: 1px solid {t["border"]};
}}
QFrame#TitleBar QLabel {{
    background: transparent;
    color: {t["muted"]};
    font-size: 12px;
}}
QFrame#TitleBar QLabel#TitleAppName {{
    color: {t["text"]};
    font-size: 12px;
    font-weight: 600;
}}
QFrame#TitleBar QLabel#TitleBreadcrumb {{
    color: {t["muted"]};
    font-size: 12px;
}}
QFrame#TitleBar QLabel#TitleModePill {{
    background: {t["surface"]};
    border: 1px solid {t["border"]};
    border-radius: 10px;
    color: {t["muted"]};
    font-size: 11px;
    padding: 2px 10px;
}}
QFrame#TitleBar QPushButton#TitlePerfBtn {{
    background: {t["card"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 10px;
    color: {t["accent_text"]};
    font-size: 11px;
    font-weight: 600;
    padding: 2px 10px;
    min-height: 18px;
}}
QFrame#TitleBar QPushButton#TitlePerfBtn:hover {{
    background: {t["surface_hover"]};
    border-color: {t["accent_border"]};
    color: {t["text"]};
}}
QFrame#TitleBar QPushButton#TitleSettingsBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    color: {t["muted"]};
    font-size: 12px;
    font-weight: 500;
    padding: 2px 9px;
    min-height: 20px;
}}
QFrame#TitleBar QPushButton#TitleSettingsBtn:hover {{
    background: {t["surface"]};
    border-color: {t["border"]};
    color: {t["text"]};
}}
QFrame#TitleBar QFrame#TitleSep {{
    background: {t["border"]};
    border: none;
}}
QFrame#TitleBar QToolButton#TitleIconBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    color: {t["muted"]};
    font-size: 15px;
    padding: 0px;
}}
QFrame#TitleBar QToolButton#TitleIconBtn:hover {{
    background: {t["surface"]};
    color: {t["text"]};
}}
QFrame#TitleBar QToolButton#TitleIconBtn:disabled {{
    color: {t["faint"]};
}}
QFrame#TitleBar QPushButton#TopNavBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    color: {t["muted"]};
    font-size: 12px;
    font-weight: 500;
    padding: 5px 16px;
    min-height: 22px;
    min-width: 78px;
}}
QFrame#TitleBar QPushButton#TopNavBtn:hover {{
    background: {t["surface"]};
    color: {t["text"]};
}}
QFrame#TitleBar QPushButton#TopNavBtn:checked {{
    background: {t["accent_soft"]};
    color: {t["accent_text"]};
    font-weight: 600;
}}
QFrame#TitleBar QToolButton#WinBtn, QFrame#TitleBar QToolButton#WinCloseBtn {{
    background: transparent;
    border: none;
    border-radius: 0px;
    color: {t["muted"]};
    font-size: 13px;
    padding: 0px;
}}
QFrame#TitleBar QToolButton#WinBtn:hover {{
    background: {t["surface_hover"]};
    color: {t["text"]};
}}
QFrame#TitleBar QToolButton#WinCloseBtn:hover {{
    background: #c42b1c;
    color: #ffffff;
}}

/* ==== Collapsible Sidebar & Navigation ==== */
#Sidebar {{
    background: {t["sidebar"]};
    border-right: 1px solid {t["border"]};
}}
#Sidebar QLabel, #Nav {{
    background: transparent;
}}
#Brand {{
    font-size: 16px;
    font-weight: 700;
    color: {t["text"]};
}}
#BrandSub {{
    color: {t["faint"]};
    font-size: 11px;
}}
#Nav {{
    border: none;
    outline: none;
}}
#Nav::item {{
    min-height: 32px;
    padding: 8px 14px;
    margin: 3px 0;
    border-radius: 8px;
    color: {t["muted"]};
}}
#Nav::item:hover {{
    background: {nav_hover};
    color: {t["text"]};
}}
#Nav::item:selected {{
    background: {t["accent_soft"]};
    border-left: 3px solid {t["accent"]};
    color: {t["text"]};
    font-weight: 600;
}}

/* ==== Status Bar ==== */
QStatusBar {{
    background: {t["sidebar"]};
    border-top: 1px solid {t["border"]};
}}
QStatusBar::item {{
    border: none;
}}
#ModeLabel {{
    background: transparent;
    color: {t["muted"]};
    padding: 2px 10px;
    font-size: 11px;
}}

/* ==== Headings & Cards ==== */
#PageTitle {{
    font-size: 22px;
    font-weight: 700;
    color: {t["text"]};
}}
#PageDesc, #CardBody {{
    color: {t["muted"]};
}}
#Card, QGroupBox, QFrame#ChartCard {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 10px;
}}
QGroupBox {{
    margin-top: 14px;
    padding: 14px 12px 10px 12px;
    font-weight: 600;
    color: {t["text"]};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    background: {t["card"]};
    color: {t["muted"]};
}}
#Card QLabel, #Card QScrollArea, #Card QCheckBox {{
    background: transparent;
}}
#CardTitle {{
    font-size: 16px;
    font-weight: 600;
    color: {t["text"]};
}}
#Notice {{
    color: {t["muted"]};
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 8px;
    padding: 8px 12px;
}}
#ResultValue {{
    background: transparent;
}}
QCheckBox#HighlightCheck {{
    color: {t["accent_text"]};
    font-weight: 700;
}}

/* ==== Buttons ==== */
QPushButton {{
    background: {t["surface"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 7px;
    padding: 6px 10px;
    min-height: 22px;
    font-weight: 600;
}}
QPushButton:hover {{
    background: {t["surface_hover"]};
    border-color: {t["faint"]};
}}
QPushButton:pressed {{
    background: {t["card"]};
}}
QPushButton:focus {{
    border-color: {t["accent"]};
}}
QPushButton:disabled {{
    color: {t["faint"]};
    background: {t["card"]};
    border-color: {t["border"]};
}}
#PrimaryButton {{
    background: {t["accent"]};
    color: {t["accent_fg"]};
    border: none;
    border-radius: 8px;
    padding: 8px 18px;
    font-weight: 700;
}}
#PrimaryButton:hover {{
    background: {t["accent_hover"]};
}}
#PrimaryButton:disabled {{
    background: {t["border"]};
    color: {t["faint"]};
}}
#SecondaryButton {{
    background: {t["card"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 7px;
    padding: 6px 11px;
}}
#SecondaryButton:hover {{
    background: {t["surface"]};
    border-color: {t["muted"]};
}}

/* ==== Inputs, SpinBoxes & Themed Popups ==== */
QLineEdit, QSpinBox, QDoubleSpinBox, QDateTimeEdit,
#Card QLineEdit, #Card QSpinBox, #Card QDoubleSpinBox, #Card QDateTimeEdit {{
    background: {t["popup"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 6px;
    min-height: 26px;
    padding: 5px 28px 5px 10px;
    selection-background-color: {t["sel_bg"]};
    selection-color: {t["accent_text"]};
}}
QComboBox, #Card QComboBox {{
    background: {t["popup"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 6px;
    min-height: 26px;
    padding: 4px 4px 4px 10px;
    selection-background-color: {t["sel_bg"]};
    selection-color: {t["accent_text"]};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateTimeEdit:focus,
#Card QLineEdit:focus, #Card QComboBox:focus, #Card QSpinBox:focus,
#Card QDoubleSpinBox:focus, #Card QDateTimeEdit:focus {{
    border-color: {t["accent"]};
}}
QComboBox:hover {{
    border-color: {t["faint"]};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border: none;
}}
QComboBox::down-arrow {{
    image: url("{down}");
    width: 13px;
    height: 13px;
}}
QComboBox QAbstractItemView {{
    background: {t["popup"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 8px;
    padding: 4px;
    outline: none;
    selection-background-color: {t["sel_bg"]};
    selection-color: {t["accent_text"]};
}}
QComboBox QAbstractItemView::item {{
    min-height: 28px;
    padding: 4px 10px;
    color: {t["text"]};
    background: {t["popup"]};
}}
QComboBox QAbstractItemView::item:hover {{
    background: {t["surface_hover"]};
    color: {t["text"]};
}}
QComboBox QAbstractItemView::item:selected {{
    background: {t["sel_bg"]};
    color: {t["accent_text"]};
}}
QAbstractSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 24px;
    border-left: 1px solid {t["border"]};
    border-top-right-radius: 6px;
    background: {t["surface"]};
}}
QAbstractSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 24px;
    border-left: 1px solid {t["border"]};
    border-bottom-right-radius: 6px;
    background: {t["surface"]};
}}
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{
    background: {t["surface_hover"]};
}}
QAbstractSpinBox::up-arrow {{
    image: url("{up}");
    width: 11px;
    height: 11px;
}}
QAbstractSpinBox::down-arrow {{
    image: url("{down}");
    width: 11px;
    height: 11px;
}}
QPlainTextEdit, QTextEdit {{
    background: {t["editor_bg"]};
    color: {t["editor_fg"]};
    border: 1px solid {t["border"]};
    border-radius: 8px;
    padding: 8px;
    selection-background-color: {t["sel_bg"]};
    font-family: Consolas, monospace;
    font-size: 12px;
}}
#Editor:focus {{
    border-color: {t["accent"]};
}}
QCheckBox {{
    spacing: 8px;
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border: 1px solid {t["border_strong"]};
    border-radius: 4px;
    background: {t["popup"]};
}}
QCheckBox::indicator:hover {{
    border-color: {t["muted"]};
}}
QCheckBox::indicator:checked {{
    background: {t["accent"]};
    border-color: {t["accent"]};
    image: url("{check}");
}}

/* ==== Hairline Modern Tables & Tree ==== */
QTableWidget, QTreeWidget {{
    background: {t["card"]};
    color: {t["text"]};
    border: 1px solid {t["border"]};
    border-radius: 8px;
    alternate-background-color: {t["row_alt"]};
    selection-background-color: {t["sel_bg"]};
    selection-color: {t["text"]};
    show-decoration-selected: 1;
}}
QTableWidget {{
    gridline-color: transparent;
}}
QTableWidget::item {{
    padding: 5px 8px;
    border-bottom: 1px solid {t["border"]};
}}
QTreeWidget::item {{
    padding: 5px 8px;
}}
QHeaderView::section {{
    background: {t["th_bg"]};
    color: {t["muted"]};
    font-weight: 600;
    font-size: 12px;
    border: none;
    border-bottom: 1px solid {t["border"]};
    padding: 7px 8px;
}}
QTableCornerButton::section {{
    background: {t["th_bg"]};
    border: none;
    border-bottom: 1px solid {t["border"]};
}}

/* ==== Tabs ==== */
QTabWidget::pane {{
    border: 1px solid {t["border"]};
    border-radius: 8px;
    background: {t["card"]};
}}
QTabBar::tab {{
    background: transparent;
    color: {t["muted"]};
    padding: 8px 15px;
    margin-right: 4px;
    border: none;
    border-bottom: 2px solid transparent;
    font-weight: 600;
}}
QTabBar::tab:hover:!selected {{
    color: {t["text"]};
    background: {tab_hover};
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
}}
QTabBar::tab:selected {{
    color: {t["accent_text"]};
    border-bottom: 2px solid {t["accent"]};
}}

/* ==== Minimal 7px Translucent Scrollbars & Splitters ==== */
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0;
}}
QScrollBar::handle:vertical {{
    background: {sb_handle};
    border-radius: 3px;
    min-height: 26px;
}}
QScrollBar::handle:vertical:hover {{
    background: {sb_hover};
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 7px;
    margin: 0 2px;
}}
QScrollBar::handle:horizontal {{
    background: {sb_handle};
    border-radius: 3px;
    min-width: 26px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {sb_hover};
}}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    height: 0;
    width: 0;
    background: transparent;
}}
QScrollArea {{
    border: none;
    background: transparent;
}}
QSplitter::handle {{
    background: {t["border"]};
}}
QSplitter::handle:hover {{
    background: {t["accent_border"]};
}}

/* ==== Menus ==== */
QMenu {{
    background: {t["popup"]};
    color: {t["text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 8px;
    padding: 5px;
    font-size: 12px;
}}
QMenu::item {{
    padding: 6px 16px;
    border-radius: 5px;
}}
QMenu::item:selected {{
    background: {t["sel_bg"]};
    color: {t["accent_text"]};
}}
QMenu::separator {{
    height: 1px;
    background: {t["border"]};
    margin: 4px 8px;
}}

/* ==== AutoTrader & Research & SelectorLab Page Overrides ==== */
#AutoTrader, #AutoTrader QWidget {{
    font-size: 13px;
}}
#AutoTrader QFrame#TopBar {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 10px;
}}
#AutoTrader QFrame#TopBar QLabel,
#AutoTrader QFrame#TopBar QWidget#MetricBox {{
    background: transparent;
}}
#AutoTrader QLabel#MetricVal {{
    font-size: 16px;
    font-weight: 700;
    color: {t["text"]};
}}
#AutoTrader QLabel#MetricKey {{
    font-size: 11px;
    color: {t["muted"]};
}}
#AutoTrader QLabel#BadgeDemo {{
    background: {t["sel_bg"]};
    color: {t["accent_text"]};
    border: 1px solid {t["accent_border"]};
    border-radius: 8px;
    padding: 4px 10px;
    font-weight: 600;
}}
#AutoTrader QLabel#BadgeLive {{
    background: {live_bg};
    color: {live_fg};
    border: 1px solid {live_border};
    border-radius: 8px;
    padding: 4px 10px;
    font-weight: 700;
}}
#AutoTrader QFrame#TopBar QPushButton#StartBtn,
#AutoTrader QPushButton#StartBtn {{
    background: {t["accent"]};
    border: 1px solid {t["accent"]};
    color: {t["accent_fg"]};
    font-weight: 700;
    padding: 6px 14px;
}}
#AutoTrader QFrame#TopBar QPushButton#StartBtn:hover,
#AutoTrader QPushButton#StartBtn:hover {{
    background: {t["accent_hover"]};
    border-color: {t["accent_hover"]};
}}
#AutoTrader QFrame#TopBar QPushButton#StartBtn:disabled,
#AutoTrader QPushButton#StartBtn:disabled {{
    background: {start_disabled_bg};
    border-color: {start_disabled_border};
    color: {start_disabled_fg};
}}
#AutoTrader QFrame#TopBar QPushButton#StartBtn[state="starting"],
#AutoTrader QFrame#TopBar QPushButton#StartBtn[state="starting"]:disabled,
#AutoTrader QPushButton#StartBtn[state="starting"],
#AutoTrader QPushButton#StartBtn[state="starting"]:disabled {{
    background: {t["sel_bg"]};
    border-color: {t["accent_border"]};
    color: {t["accent_text"]};
}}
#AutoTrader QFrame#TopBar QPushButton#StartBtn[state="running"],
#AutoTrader QFrame#TopBar QPushButton#StartBtn[state="running"]:disabled,
#AutoTrader QPushButton#StartBtn[state="running"],
#AutoTrader QPushButton#StartBtn[state="running"]:disabled {{
    background: {t["sel_bg"]};
    border-color: {t["accent"]};
    color: {t["accent_text"]};
}}
#AutoTrader QPushButton#SaveBtn[saved="true"] {{
    background: {t["sel_bg"]};
    border-color: {t["accent_border"]};
    color: {t["accent_text"]};
}}
#AutoTrader QPushButton#SaveBtn[saved="true"]:hover {{
    background: {t["surface_hover"]};
    border-color: {t["accent"]};
}}
#AutoTrader QFrame#TopBar QPushButton#StopBtn,
#AutoTrader QPushButton#StopBtn {{
    background: #C4363A;
    border: 1px solid #DC484C;
    color: #FFFFFF;
    font-weight: 700;
    padding: 6px 12px;
}}
#AutoTrader QFrame#TopBar QPushButton#StopBtn:hover,
#AutoTrader QPushButton#StopBtn:hover {{
    background: #D94348;
}}
#AutoTrader QFrame#TopBar QPushButton#StopBtn:disabled,
#AutoTrader QPushButton#StopBtn:disabled {{
    background: {stop_disabled_bg};
    border-color: {stop_disabled_border};
    color: {stop_disabled_fg};
}}
#AutoTrader QPushButton#DangerSmall {{
    background: {danger_bg};
    border: 1px solid {danger_border};
    color: {danger_fg};
    padding: 0px 8px;
    border-radius: 6px;
}}
#AutoTrader QPushButton#DangerSmall:hover {{
    background: {danger_hover_bg};
    border-color: {danger_hover_border};
}}
#AutoTrader QProgressBar#ScanProgress {{
    background: {t["bg"]};
    border: 1px solid {t["border"]};
    border-radius: 4px;
    max-height: 7px;
    text-align: center;
}}
#AutoTrader QProgressBar#ScanProgress::chunk {{
    background: {t["accent"]};
    border-radius: 3px;
}}
#AutoTrader QFrame#ScanLoadingCard, #AutoTrader QFrame#ScanFooter {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 10px;
}}
#AutoTrader QFrame#AdaptiveCard {{
    background: {t["surface"]};
    border: 1px solid {t["accent_border"]};
    border-radius: 8px;
}}
#AutoTrader QLabel#AdaptiveTitle {{
    color: {t["accent_text"]};
    font-size: 12.5px;
    font-weight: 700;
}}
#AutoTrader QLabel#AdaptiveBody {{
    color: {t["muted"]};
    font-size: 11.5px;
}}
#AutoTrader QLabel#ScanLoadingText {{
    font-size: 13.5px;
    font-weight: 600;
    color: {t["text"]};
}}
#AutoTrader QLabel#ScanProgressText {{
    color: {t["muted"]};
    font-size: 12px;
}}
#AutoTrader QPlainTextEdit {{
    background: {t["editor_bg"]};
    color: {t["editor_fg"]};
    border: none;
}}
#AutoTrader QTableWidget {{
    border: none;
}}
#AutoTrader QTableWidget::item {{
    padding: 5px 7px;
}}

/* ==== Collapsible Pre-Launch Config Drawer ==== */
QFrame#ConfigHeaderBar {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 9px;
}}
QFrame#ConfigHeaderBar QLabel {{
    background: transparent;
}}
QLabel#ConfigStateBadge[saved="true"] {{
    background: {saved_badge_bg};
    color: {saved_badge_fg};
    border-radius: 6px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#ConfigStateBadge[saved="false"] {{
    background: {unsaved_badge_bg};
    color: {unsaved_badge_fg};
    border-radius: 6px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 600;
}}
QToolButton#ConfigCollapseBtn {{
    background: {t["surface"]};
    color: {t["muted"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 11.5px;
    font-weight: 600;
}}
QToolButton#ConfigCollapseBtn:hover {{
    background: {t["surface_hover"]};
    color: {t["text"]};
    border-color: {t["accent_border"]};
}}
QFrame#CollapsedConfigStrip {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 9px;
}}
QToolButton#CollapsedConfigExpandBtn {{
    background: transparent;
    color: {t["muted"]};
    border: none;
    border-radius: 7px;
    font-size: 12px;
    font-weight: 600;
    padding: 8px 2px;
}}
QToolButton#CollapsedConfigExpandBtn:hover {{
    background: {t["surface_hover"]};
    color: {t["accent_text"]};
}}

/* ==== Universal Corner Expand Overlay & Expanded Modal ==== */
QToolButton#ExpandCornerBtn {{
    background: {t["surface"]};
    color: {t["muted"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 6px;
    padding: 0px;
}}
QToolButton#ExpandCornerBtn:hover {{
    background: {t["surface_hover"]};
    border-color: {t["accent_border"]};
    color: {t["text"]};
}}
QDialog#ExpandDialog {{
    background: {t["sidebar"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 12px;
}}
QWidget#ExpandHost, QScrollArea#ExpandScroll, QFrame#ExpandFooter {{
    background: {t["sidebar"]};
    border: none;
}}
QToolButton#InfoCircleBtn {{
    background: {t["surface"]};
    color: {t["accent_text"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 9px;
    font-size: 11px;
    font-weight: 700;
    padding: 0px;
}}
QToolButton#InfoCircleBtn:hover {{
    background: {t["surface_hover"]};
    border-color: {t["accent_border"]};
    color: {t["text"]};
}}
QFrame#ExpandHeader {{
    background: {t["bg"]};
    border-bottom: 1px solid {t["border"]};
    border-top-left-radius: 11px;
    border-top-right-radius: 11px;
}}
QFrame#ExpandHeader QLabel {{
    background: transparent;
    color: {t["text"]};
}}
QFrame#ExpandHeader QToolButton#WinBtn, QFrame#ExpandHeader QToolButton#WinCloseBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    color: {t["muted"]};
    font-size: 12.5px;
    padding: 0px;
}}
QFrame#ExpandHeader QToolButton#WinBtn:hover {{
    background: {t["surface_hover"]};
    color: {t["text"]};
}}
QFrame#ExpandHeader QToolButton#WinCloseBtn:hover {{
    background: #c42b1c;
    color: #ffffff;
}}
QFrame#ExpandPlaceholder {{
    background: {t["card"]};
    border: 1px dashed {t["border_strong"]};
    border-radius: 10px;
}}
QFrame#ExpandPlaceholder QLabel {{
    background: transparent;
    color: {t["muted"]};
}}

/* ==== OkxTradePage Market & K-Line Shell ==== */
#OkxTradePage, #OkxTradePage QWidget {{
    font-size: 13px;
}}
#OkxTradePage QFrame#TopBar, #OkxTradePage QFrame#TickerBar,
#OkxTradePage QFrame#QuantBar, #OkxTradePage QFrame#IndBar {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 9px;
}}
#OkxTradePage QFrame#TickerBar QLabel,
#OkxTradePage QFrame#TickerBar QCheckBox,
#OkxTradePage QFrame#TickerBar QWidget#KvBox,
#OkxTradePage QFrame#QuantBar QLabel,
#OkxTradePage QFrame#QuantBar QWidget#KvBox,
#OkxTradePage QFrame#TopBar QLabel,
#OkxTradePage QFrame#TopBar QCheckBox,
#OkxTradePage QFrame#IndBar QLabel,
#OkxTradePage QFrame#IndBar QCheckBox {{
    background: transparent;
}}
#OkxTradePage QFrame#TickerSep {{
    background: {t["border_strong"]};
    border: none;
}}
#OkxTradePage QLabel#ForecastTag {{
    color: {fc_tag_fg};
    font-size: 11.5px;
    font-weight: 600;
}}
#OkxTradePage QPushButton {{
    padding: 5px 11px;
}}
#OkxTradePage QPushButton#StartBtn {{
    background: {t["accent"]};
    border-color: {t["accent"]};
    color: {t["accent_fg"]};
    padding: 7px 14px;
    font-weight: 700;
}}
#OkxTradePage QPushButton#StartBtn:hover {{
    background: {t["accent_hover"]};
}}
#OkxTradePage QPushButton#TfBtn {{
    background: transparent;
    color: {t["muted"]};
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 4px 9px;
    font-size: 12px;
    min-height: 18px;
}}
#OkxTradePage QPushButton#TfBtn:hover {{
    color: {t["text"]};
    background: {t["surface"]};
}}
#OkxTradePage QPushButton#TfBtn:checked {{
    background: {t["sel_bg"]};
    color: {t["accent_text"]};
    border-color: {t["accent_border"]};
}}
#OkxTradePage QPushButton#ForecastBtn {{
    background: {t["surface"]};
    color: {t["muted"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 7px;
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 700;
}}
#OkxTradePage QPushButton#ForecastBtn:hover {{
    background: {t["surface_hover"]};
    border-color: #7c6cf0;
    color: {t["text"]};
}}
#OkxTradePage QPushButton#ForecastBtn:checked {{
    background: {fc_chk_bg};
    color: {fc_chk_fg};
    border: 1px solid #8b5cf6;
}}
#OkxTradePage QCheckBox#IndCheck {{
    spacing: 4px;
    padding: 3px 7px;
    border-radius: 5px;
    color: {t["muted"]};
    font-size: 12px;
    font-weight: 600;
}}
#OkxTradePage QCheckBox#IndCheck:checked {{
    background: {t["sel_bg"]};
    color: {t["accent_text"]};
    border: 1px solid {t["accent_border"]};
}}
#OkxTradePage QCheckBox#LiveToggle {{
    color: {t["accent_text"]};
    font-weight: 600;
    font-size: 12px;
}}
#OkxTradePage QLabel#PriceMain {{
    font-size: 20px;
    font-weight: 700;
    padding: 2px 6px;
    border-radius: 6px;
}}
#OkxTradePage QLabel#SubKey {{
    font-size: 11px;
    color: {t["muted"]};
}}
#OkxTradePage QLabel#SubVal {{
    font-size: 12px;
    font-weight: 600;
    color: {t["text"]};
}}
#OkxTradePage QLabel#QuantChip {{
    background: {t["bg"]};
    border: 1px solid {t["border"]};
    border-radius: 5px;
    padding: 3px 8px;
    font-size: 12px;
    color: {t["text"]};
}}
#OkxTradePage QProgressBar#ForecastProg {{
    background: {t["bg"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 4px;
    max-height: 7px;
}}
#OkxTradePage QProgressBar#ForecastProg::chunk {{
    background: #8b5cf6;
    border-radius: 3px;
}}

/* ==== Connection Indicator Card ==== */
#ConnCard {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 10px;
}}
#ConnCard QToolButton#ConnRefreshBtn {{
    background: {t["surface"]};
    color: {t["muted"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 5px;
    font-size: 13px;
    padding: 0px;
}}
#ConnCard QToolButton#ConnRefreshBtn:hover {{
    background: {t["surface_hover"]};
    color: {t["accent_text"]};
    border-color: {t["accent"]};
}}
#ConnCard QToolButton#ConnRefreshBtn:disabled {{
    color: {t["faint"]};
    border-color: {t["border"]};
}}
#ConnCard QLabel#ConnDetail {{
    color: {t["muted"]};
    font-size: 11px;
}}

/* ==== Frameless Settings Dialog ==== */
QDialog#SettingsDialog {{
    background: {t["sidebar"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 12px;
}}
QFrame#SettingsHeader {{
    background: {t["bg"]};
    border-bottom: 1px solid {t["border"]};
    border-top-left-radius: 11px;
    border-top-right-radius: 11px;
}}
QListWidget#SettingsNav {{
    background: {t["bg"]};
    border: none;
    border-right: 1px solid {t["border"]};
    border-bottom-left-radius: 11px;
    padding: 10px 8px;
    outline: none;
}}
QListWidget#SettingsNav::item {{
    padding: 9px 12px;
    margin: 2px 0;
    border-radius: 7px;
    color: {t["muted"]};
    font-weight: 500;
}}
QListWidget#SettingsNav::item:hover {{
    background: {t["card"]};
    color: {t["text"]};
}}
QListWidget#SettingsNav::item:selected {{
    background: {t["accent_soft"]};
    border-left: 3px solid {t["accent"]};
    color: {t["text"]};
    font-weight: 600;
}}
QFrame#SettingsCard {{
    background: {t["card"]};
    border: 1px solid {t["border"]};
    border-radius: 10px;
}}
QPushButton#ThemeSwatchBtn {{
    background: {t["bg"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 9px;
    padding: 10px 10px;
    text-align: left;
    color: {t["text"]};
}}
QPushButton#ThemeSwatchBtn:hover {{
    border-color: {t["muted"]};
    background: {t["surface"]};
}}
QPushButton#ThemeSwatchBtn:checked {{
    background: {t["sel_bg"]};
    border: 1px solid {t["accent"]};
    color: {t["accent_text"]};
}}
QLabel#ThemeSwatchSub {{
    font-size: 10.5px;
    color: {t["muted"]};
}}
"""


STYLESHEET = compile_stylesheet(_ACTIVE_THEME_ID)


def _refresh_existing_combos(app: QApplication, fixer: ComboDarkPopupFix) -> None:
    for w in app.allWidgets():
        if isinstance(w, QComboBox):
            fixer.fix_combo(w)
            w.update()


def ensure_dark_combobox_fix(app: QApplication) -> ComboDarkPopupFix:
    fixer = getattr(app, "_combo_dark_fix", None)
    if fixer is None:
        fixer = ComboDarkPopupFix(app)
        app._combo_dark_fix = fixer  # type: ignore[attr-defined]
        app.installEventFilter(fixer)
    return fixer


_FONT_CHECKED = False


def apply_theme(app: QApplication, *, theme_id: str | None = None, scale: int | None = None) -> None:
    global _ACTIVE_THEME_ID, _THEME_GENERATION, STYLESHEET, _FONT_CHECKED
    if theme_id is None:
        try:
            from app.ui_settings import load_ui_settings

            theme_id = load_ui_settings().theme_id
        except Exception:  # noqa: BLE001
            theme_id = _ACTIVE_THEME_ID
    if theme_id not in THEMES:
        theme_id = "obsidian_emerald"

    _ACTIVE_THEME_ID = theme_id
    _THEME_GENERATION += 1
    COLORS.clear()
    COLORS.update(THEMES[theme_id])

    cur_style = app.style()
    if cur_style is None or cur_style.objectName().lower() != "fusion":
        app.setStyle("Fusion")
    if not _FONT_CHECKED:
        _FONT_CHECKED = True
        if "Microsoft YaHei UI" not in QFontDatabase.families():
            for folder in QStandardPaths.standardLocations(QStandardPaths.StandardLocation.FontsLocation):
                font_file = Path(folder) / "msyh.ttc"
                if font_file.is_file():
                    QFontDatabase.addApplicationFont(str(font_file))
    font = QFont("Microsoft YaHei UI", 10)

    tokens = get_theme_tokens(theme_id)
    app.setPalette(build_dark_palette(tokens))

    qss = compile_stylesheet(theme_id)
    STYLESHEET = qss

    from app.layout_controls import install_zoom

    if hasattr(app, "_workspace_zoom"):
        app._workspace_zoom.base_font = QFont(font)  # type: ignore[attr-defined]
        app._workspace_zoom.update_base_style(qss, scale=scale)  # type: ignore[attr-defined]
    else:
        if app.font() != font:
            app.setFont(font)
        app.setStyleSheet(qss)
        install_zoom(app)
        if scale is not None and scale != 100:
            app._workspace_zoom.set_scale(scale)  # type: ignore[attr-defined]

    fixer = ensure_dark_combobox_fix(app)
    _refresh_existing_combos(app, fixer)
    for w in app.topLevelWidgets():
        if hasattr(w, "refresh_theme_assets"):
            try:
                w.refresh_theme_assets()
            except Exception:  # noqa: BLE001
                pass
        else:
            w.update()
