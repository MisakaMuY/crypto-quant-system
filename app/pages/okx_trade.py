"""OKX-App-style real-time dynamic K-line chart (WebSocket + smooth tick animation), checkable quant overlays,
quantitative behavior forecasting (量化行为预测), manual order ticket, and official toolkit status."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QWheelEvent,
)
from PySide6.QtNetwork import QNetworkProxy
from PySide6.QtWebSockets import QWebSocket
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.chart_indicators import ChartIndicators, compute_chart_indicators
from app.dialogs import ask_confirm, show_notice
from app.expandable import attach_expand_button, install_splitter_drag_collapse
from app.info import InfoButton, explained
from app.perf_engine import recommended_chart_interval_ms
from app.quant_forecast import QuantForecast, build_quant_forecast
from app.spinner import SpinnerWidget
from app.terms_cn import fmt_regime
from app.theme import get_theme_tokens, is_light_theme
from app.toolkit_service import OFFICIAL_URL, local_status
from app.ui_settings import load_ui_settings
from data.catalog_optimizer import TIER1_MAINSTREAM_SYMBOLS
from strategies_v2.base import MarketContext
from trader.adaptive_exit import estimate_smart_exit_for_manual_order
from trader.adaptive_leverage import compute_smart_leverage
from trader.adaptive_selector import profile_coin
from trader.config import DEFAULT_SETTINGS_PATH, TraderSettings
from trader.generation_manager import GenerationManager
from trader.okx_client import DEFAULT_ENV_PATH, TIMEFRAME_TO_BAR, OkxClient, load_env, resolve_proxy
from trader.risk import InstrumentSpec
from trader.store import ManagedTrade
from trader.trading_modes import apply_mode_to_generation, get_trading_mode
from validation_core.contracts import Bar

_GPU_CHART_ENABLED = False
# Native QWidget + DWM compositing avoids Windows 11 frameless QOpenGLWidget HWND
# surface recreation (which briefly flashed the desktop when opening the K-line page).
_ChartBase = QWidget

OKX_TRADE_STYLE = ""

MAIN_INDICATORS: tuple[tuple[str, str, bool], ...] = (
    ("MA", "MA 均线", True),
    ("EMA", "EMA 指数均线", False),
    ("BOLL", "BOLL 布林带", False),
    ("SAR", "SAR 转向点", False),
    ("VWAP", "VWAP 均价", False),
    ("SR", "撑压线", False),
    ("SUPERTREND", "超级趋势", False),
    ("CHAN", "缠论笔/中枢", False),
    ("POSITION", "仓位/止盈止损", True),
)

SUB_INDICATORS: tuple[tuple[str, str, bool], ...] = (
    ("VOL", "VOL 成交量", True),
    ("MACD", "MACD", False),
    ("RSI", "RSI", False),
    ("KDJ", "KDJ", False),
)

TIMEFRAMES: tuple[tuple[str, str], ...] = (
    ("1s", "1秒"),
    ("1m", "1分"),
    ("5m", "5分"),
    ("15m", "15分"),
    ("30m", "30分"),
    ("1h", "1时"),
    ("4h", "4时"),
    ("1d", "日线"),
)


def _fmt_price(price: float) -> str:
    ap = abs(price)
    if ap == 0:
        return "0"
    if ap >= 1000:
        return f"{price:.2f}"
    if ap >= 10:
        return f"{price:.3f}"
    if ap >= 1:
        return f"{price:.4f}"
    if ap >= 0.01:
        return f"{price:.6f}"
    return f"{price:.8f}"


def _fmt_vol(val: float) -> str:
    av = abs(val)
    if av >= 1e9:
        return f"{val / 1e9:.2f}B"
    if av >= 1e6:
        return f"{val / 1e6:.2f}M"
    if av >= 1e3:
        return f"{val / 1e3:.2f}K"
    return f"{val:.2f}"


class CandleChartWidget(_ChartBase):
    """Exchange-grade interactive real-time candlestick chart with GPU OpenGL MSAA, indicators & quant forecast."""

    def __init__(self) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMinimumHeight(420)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        self.bars: list[tuple[float, float, float, float]] = []
        self._raw_bars: list[Bar] = []
        self.indicators: ChartIndicators | None = None
        self.inst_id: str = ""
        self.timeframe: str = "5m"
        self.last_price: float | None = None
        self.mark_price: float | None = None
        self.position_lines: list[dict[str, Any]] = []
        self.forecast: QuantForecast | None = None
        self.forecast_enabled: bool = False

        # Smooth exchange-style animation state (30fps lerp + pulse + flash)
        self._display_price: float | None = None
        self._tick_flash_dir: int = 0  # +1 green flash, -1 red flash, 0 none
        self._tick_flash_alpha: float = 0.0
        self._pulse_phase: float = 0.0
        self._last_ind_recompute_ts: float = 0.0

        self.enabled_main: set[str] = {k for k, _, d in MAIN_INDICATORS if d}
        self.enabled_sub: set[str] = {k for k, _, d in SUB_INDICATORS if d}

        self.visible_count: int = 80
        self.right_offset: int = 0
        self._hover_pos: QPointF | None = None
        self._dragging: bool = False
        self._drag_last_x: float = 0.0
        self._drag_accum: float = 0.0

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(max(33, recommended_chart_interval_ms()))
        self._anim_timer.timeout.connect(self._on_anim_tick)
        self._perf_tick_counter: int = 0

    def sync_perf_interval(self) -> None:
        target = max(33, recommended_chart_interval_ms())
        if self._anim_timer.interval() != target:
            self._anim_timer.setInterval(target)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.sync_perf_interval()
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def hideEvent(self, event) -> None:
        self._anim_timer.stop()
        super().hideEvent(event)

    def _on_anim_tick(self) -> None:
        if not self.isVisible() or self.indicators is None:
            return
        self._perf_tick_counter += 1
        if self._perf_tick_counter >= 120:
            self._perf_tick_counter = 0
            self.sync_perf_interval()
        dirty = False
        self._pulse_phase = (self._pulse_phase + 0.14) % (math.pi * 2.0)
        if self.right_offset == 0:
            dirty = True
        if self.last_price is not None:
            if self._display_price is None:
                self._display_price = self.last_price
                dirty = True
            else:
                diff = self.last_price - self._display_price
                if abs(diff) > max(abs(self.last_price) * 1e-7, 1e-9):
                    self._display_price += diff * 0.36
                    dirty = True
                elif self._display_price != self.last_price:
                    self._display_price = self.last_price
                    dirty = True
        if self._tick_flash_alpha > 0.0:
            self._tick_flash_alpha = max(0.0, self._tick_flash_alpha - 0.08)
            dirty = True
        if dirty:
            self.update()

    def set_data(
        self,
        inst_id: str,
        timeframe: str,
        bars: tuple[Bar, ...] | list[Bar],
        *,
        funding_rate: float = 0.0,
        last_price: float | None = None,
        mark_price: float | None = None,
        position_lines: list[dict[str, Any]] | None = None,
    ) -> None:
        prev_inst = self.inst_id
        prev_px = self.last_price
        self.inst_id = inst_id
        self.timeframe = timeframe
        self._raw_bars = list(bars)
        self.bars = [(float(b.open), float(b.high), float(b.low), float(b.close)) for b in bars]
        self.indicators = compute_chart_indicators(inst_id, bars, funding_rate=funding_rate) if bars else None
        self._last_ind_recompute_ts = time.monotonic()
        new_px = last_price if last_price is not None else (self.bars[-1][3] if self.bars else None)
        if prev_inst != inst_id or self._display_price is None:
            self._display_price = new_px
            self._tick_flash_alpha = 0.0
        elif prev_px is not None and new_px is not None and new_px != prev_px:
            self._tick_flash_dir = 1 if new_px > prev_px else -1
            self._tick_flash_alpha = 1.0
        self.last_price = new_px
        self.mark_price = mark_price
        if position_lines is not None:
            self.position_lines = position_lines
        max_off = max(0, len(self.bars) - 10)
        self.right_offset = min(self.right_offset, max_off)
        self.update()

    def apply_live_tick(
        self,
        price: float,
        *,
        bar_ts_ms: int | None = None,
        bar_open: float | None = None,
        bar_high: float | None = None,
        bar_low: float | None = None,
        bar_vol: float | None = None,
        funding_rate: float = 0.0,
    ) -> None:
        """Apply a sub-second live tick directly onto the latest candle and recalculate indicators smoothly."""
        if not self._raw_bars or price <= 0:
            return
        prev_px = self.last_price
        if prev_px is not None and price != prev_px:
            self._tick_flash_dir = 1 if price > prev_px else -1
            self._tick_flash_alpha = 1.0
        self.last_price = price

        last_b = self._raw_bars[-1]
        step_ms = TIMEFRAME_TO_BAR.get(self.timeframe, ("5m", 300_000))[1]
        px_dec = Decimal(f"{price:.10g}")
        appended = False

        if bar_ts_ms is not None and bar_ts_ms > last_b.start_ms:
            o = Decimal(f"{bar_open:.10g}") if bar_open else px_dec
            hi = max(Decimal(f"{bar_high:.10g}") if bar_high else px_dec, o, px_dec)
            lo = min(Decimal(f"{bar_low:.10g}") if bar_low else px_dec, o, px_dec)
            vol = Decimal(f"{bar_vol:.6f}") if bar_vol is not None else Decimal("0")
            new_bar = Bar(
                start_ms=bar_ts_ms,
                end_ms=bar_ts_ms + step_ms,
                open=o,
                high=hi,
                low=lo,
                close=px_dec,
                volume=max(Decimal("0"), vol),
                available_at_ms=None,
            )
            self._raw_bars.append(new_bar)
            if len(self._raw_bars) > 220:
                self._raw_bars = self._raw_bars[-220:]
            appended = True
        else:
            o = Decimal(f"{bar_open:.10g}") if (bar_open and bar_ts_ms == last_b.start_ms) else last_b.open
            hi = max(last_b.high, Decimal(f"{bar_high:.10g}") if bar_high else px_dec, o, px_dec)
            lo = min(last_b.low, Decimal(f"{bar_low:.10g}") if bar_low else px_dec, o, px_dec)
            vol = Decimal(f"{bar_vol:.6f}") if bar_vol is not None else (last_b.volume or Decimal("0"))
            self._raw_bars[-1] = Bar(
                start_ms=last_b.start_ms,
                end_ms=last_b.end_ms,
                open=o,
                high=hi,
                low=lo,
                close=px_dec,
                volume=max(Decimal("0"), vol),
                available_at_ms=None,
            )

        cur_b = self._raw_bars[-1]
        latest_ohlc = (float(cur_b.open), float(cur_b.high), float(cur_b.low), float(cur_b.close))
        now_m = time.monotonic()
        if appended or self.indicators is None or not self.bars or (now_m - self._last_ind_recompute_ts) >= 1.0:
            self.bars = [(float(b.open), float(b.high), float(b.low), float(b.close)) for b in self._raw_bars]
            self.indicators = compute_chart_indicators(self.inst_id, self._raw_bars, funding_rate=funding_rate)
            self._last_ind_recompute_ts = now_m
        else:
            self.bars[-1] = latest_ohlc
            ind = self.indicators
            if len(ind.close) > 0:
                ind.open[-1] = latest_ohlc[0]
                ind.high[-1] = latest_ohlc[1]
                ind.low[-1] = latest_ohlc[2]
                ind.close[-1] = latest_ohlc[3]
                ind.volume[-1] = float(cur_b.volume or 0)
        self.update()

    def set_forecast(self, forecast: QuantForecast | None, *, enabled: bool) -> None:
        self.forecast = forecast
        self.forecast_enabled = enabled
        self.update()

    def set_main_indicator(self, key: str, enabled: bool) -> None:
        if enabled:
            self.enabled_main.add(key)
        else:
            self.enabled_main.discard(key)
        self.update()

    def set_sub_indicator(self, key: str, enabled: bool) -> None:
        if enabled:
            self.enabled_sub.add(key)
        else:
            self.enabled_sub.discard(key)
        self.update()

    def _visible_slice(self) -> tuple[int, int]:
        n = len(self.bars)
        if n == 0:
            return 0, 0
        cnt = max(20, min(self.visible_count, n))
        end = max(cnt, n - self.right_offset)
        end = min(n, end)
        start = max(0, end - cnt)
        return start, end

    def _countdown_text(self) -> str:
        if self.indicators is None or len(self.indicators.end_ms) == 0:
            return ""
        end_ms = int(self.indicators.end_ms[-1])
        now_ms = int(time.time() * 1000)
        if self.timeframe == "1s":
            rem_ms = max(0, end_ms - now_ms)
            return f"{rem_ms / 1000.0:.1f}s"
        rem_sec = max(0, int((end_ms - now_ms) // 1000))
        hrs = rem_sec // 3600
        mins = (rem_sec % 3600) // 60
        secs = rem_sec % 60
        if hrs > 0:
            return f"{hrs:02d}:{mins:02d}:{secs:02d}"
        return f"{mins:02d}:{secs:02d}"

    # ---------- Mouse Interaction (Crosshair / Zoom / Pan) ----------

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.bars:
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 0.86 if delta > 0 else 1.16
        new_cnt = int(round(self.visible_count * factor))
        self.visible_count = max(24, min(min(220, max(24, len(self.bars))), new_cnt))
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_last_x = event.position().x()
            self._drag_accum = 0.0
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseDoubleClickEvent(self, _event: QMouseEvent) -> None:
        self.right_offset = 0
        self.visible_count = 80
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        self._hover_pos = pos
        if self._dragging and self.bars:
            dx = pos.x() - self._drag_last_x
            self._drag_last_x = pos.x()
            start, end = self._visible_slice()
            plot_w = max(1, self.width() - 96)
            step = plot_w / max(1, end - start)
            self._drag_accum += dx / max(1.0, step)
            shift = int(self._drag_accum)
            if shift != 0:
                self._drag_accum -= shift
                max_off = max(0, len(self.bars) - min(self.visible_count, len(self.bars)))
                self.right_offset = max(0, min(max_off, self.right_offset + shift))
        self.update()

    def leaveEvent(self, _event) -> None:
        self._hover_pos = None
        self.update()

    # ---------- Painting ----------

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w_all, h_all = self.width(), self.height()
        t = get_theme_tokens()
        light = is_light_theme()
        bg_col = QColor(t["bg"])
        border_col = QColor(t["border"])
        muted_col = QColor(t["muted"])
        grid_col = QColor("#E8EDF3" if light else "#131620")
        axis_col = QColor("#475569" if light else "#6E7789")
        sub_div_col = QColor("#E2E8F0" if light else "#1E2430")
        cross_col = QColor("#64748B" if light else "#8c95a6")
        pill_bg_col = QColor("#334155" if light else "#363c48")
        tip_bg = QColor(255, 255, 255, 244) if light else QColor(12, 15, 22, 242)
        tip_border = QColor("#CBD5E1" if light else "#2D3548")
        tip_text = QColor("#0F172A" if light else "#D6DAE0")
        ext_col = QColor("#334155" if light else "#d6dae0")
        fc_zone_col = QColor(124, 58, 237, 10 if light else 14)
        fc_line_col = QColor("#6D28D9" if light else "#a78bfa")
        zs_label_col = QColor("#5B21B6" if light else "#c4b5fd")
        pos_tag_bg = QColor(248, 250, 252, 232) if light else QColor(20, 23, 28, 220)

        p.fillRect(self.rect(), bg_col)
        p.setPen(border_col)
        p.drawRect(0, 0, w_all - 1, h_all - 1)

        if self.indicators is None or len(self.indicators.close) == 0:
            p.setPen(muted_col)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "正在连接欧易实时动态 K 线...")
            return

        ind = self.indicators
        start, end = self._visible_slice()
        count = max(1, end - start)

        show_forecast = (
            self.forecast_enabled
            and self.forecast is not None
            and self.forecast.inst_id == self.inst_id
            and self.right_offset == 0
        )
        future_slots = self.forecast.horizon_bars + 2 if (show_forecast and self.forecast is not None) else 0

        axis_r = 90
        time_h = 22
        pad_l = 8
        plot_l = pad_l
        plot_r = max(plot_l + 60, w_all - axis_r)
        plot_w = plot_r - plot_l

        active_subs = [k for k, _, _ in SUB_INDICATORS if k in self.enabled_sub]
        usable_h = max(120, h_all - time_h)
        sub_count = len(active_subs)
        sub_h = int(min(105, max(62, usable_h * 0.19))) if sub_count > 0 else 0
        if sub_count * sub_h > usable_h * 0.52:
            sub_h = int((usable_h * 0.52) / sub_count)
        main_top = 4
        main_h = max(140, usable_h - sub_count * sub_h - 4)
        main_bot = main_top + main_h

        total_slots = count + future_slots
        step = plot_w / max(1, total_slots)

        def x_of(global_idx: int) -> float:
            return plot_l + (global_idx - start + 0.5) * step

        # Live smoothed price for the latest bar
        live_px = (
            self._display_price
            if self._display_price is not None
            else (self.last_price if self.last_price is not None else float(ind.close[-1]))
        )

        # Hovered bar index
        hover_idx = end - 1
        hover_in_plot = False
        if self._hover_pos is not None and plot_l <= self._hover_pos.x() <= plot_r:
            rel = int((self._hover_pos.x() - plot_l) / max(0.001, step))
            if 0 <= rel < count:
                hover_idx = max(start, min(end - 1, start + rel))
                hover_in_plot = True

        # ---- Main Chart Price Range ----
        vis_hi = max(float(np.max(ind.high[start:end])), live_px)
        vis_lo = min(float(np.min(ind.low[start:end])), live_px)

        if "BOLL" in self.enabled_main:
            bu = ind.boll_upper[start:end]
            bl = ind.boll_lower[start:end]
            if np.any(np.isfinite(bu)):
                vis_hi = max(vis_hi, float(np.nanmax(bu)))
            if np.any(np.isfinite(bl)):
                vis_lo = min(vis_lo, float(np.nanmin(bl)))
        if "POSITION" in self.enabled_main:
            span_raw = max(vis_hi - vis_lo, vis_hi * 0.002)
            for pl in self.position_lines:
                pv = float(pl["price"])
                if vis_lo - span_raw * 1.5 <= pv <= vis_hi + span_raw * 1.5:
                    vis_hi = max(vis_hi, pv)
                    vis_lo = min(vis_lo, pv)
        if show_forecast and self.forecast is not None:
            vis_hi = max(vis_hi, max(self.forecast.upper_band))
            vis_lo = min(vis_lo, min(self.forecast.lower_band))

        raw_span = vis_hi - vis_lo
        if raw_span <= 0:
            raw_span = max(vis_hi * 0.01, 1e-6)
        p_max = vis_hi + raw_span * 0.10
        p_min = vis_lo - raw_span * 0.08
        p_span = max(p_max - p_min, 1e-12)

        legend_top_pad = 22
        candle_top = main_top + legend_top_pad
        candle_h = max(40, main_h - legend_top_pad - 8)

        def y_of(price: float) -> float:
            return candle_top + (p_max - price) / p_span * candle_h

        # ---- Future Forecast Zone Background ----
        if show_forecast and self.forecast is not None:
            x_now = x_of(end - 1) + step * 0.55
            p.fillRect(QRectF(x_now, main_top, max(0.0, plot_r - x_now), main_h), fc_zone_col)
            p.setPen(QPen(QColor(139, 92, 246, 120), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x_now, main_top), QPointF(x_now, main_bot))
            p.setFont(QFont("Microsoft YaHei UI", 8))
            p.setPen(fc_line_col)
            hdr_x = min(int(x_now + 6), max(plot_l + 6, plot_r - 190))
            p.drawText(hdr_x, main_top + 15, f"未来 {self.forecast.horizon_bars} 根K线预测区 →")

        # ---- Grid & Right Price Axis ----
        p.setFont(QFont("Consolas", 9))
        grid_pen = QPen(grid_col, 1)
        axis_pen = QPen(axis_col, 1)
        p.setPen(QPen(border_col, 1))
        p.drawLine(plot_r, 0, plot_r, h_all - time_h)

        for i in range(5):
            frac = i / 4.0
            yy = candle_top + frac * candle_h
            val = p_max - frac * p_span
            p.setPen(grid_pen)
            p.drawLine(plot_l, int(yy), plot_r, int(yy))
            p.setPen(axis_pen)
            p.drawText(plot_r + 6, int(yy + 4), _fmt_price(val))

        time_ticks = max(4, min(7, plot_w // 125))
        tick_step = max(1, count // time_ticks)
        axis_fmt = "%H:%M:%S" if self.timeframe == "1s" else "%m-%d %H:%M"
        for i in range(start, end, tick_step):
            xx = int(x_of(i))
            p.setPen(grid_pen)
            p.drawLine(xx, main_top, xx, h_all - time_h)
            dt_str = datetime.fromtimestamp(int(ind.ts_ms[i]) / 1000.0).strftime(axis_fmt)
            p.setPen(axis_pen)
            p.drawText(max(2, xx - 34), h_all - 6, dt_str)

        # ---- Chan Theory Zhongshu Boxes ----
        if "CHAN" in self.enabled_main and ind.chan is not None:
            for zs in ind.chan.zhongshus:
                if zs.start_stroke_idx >= len(ind.chan.strokes) or zs.end_stroke_idx >= len(ind.chan.strokes):
                    continue
                i0 = ind.chan.strokes[zs.start_stroke_idx].start.raw_idx
                i1 = ind.chan.strokes[zs.end_stroke_idx].end.raw_idx
                if i1 < start or i0 >= end:
                    continue
                x0 = max(float(plot_l), x_of(max(start, i0)))
                x1 = min(float(plot_r), x_of(min(end - 1, i1)))
                y_zg = y_of(zs.zg)
                y_zd = y_of(zs.zd)
                rect = QRectF(x0, min(y_zg, y_zd), max(2.0, x1 - x0), max(2.0, abs(y_zd - y_zg)))
                p.fillRect(rect, QColor(139, 92, 246, 30 if light else 38))
                p.setPen(QPen(fc_line_col, 1, Qt.PenStyle.DashLine))
                p.drawRect(rect)
                p.setPen(zs_label_col)
                p.drawText(int(x0) + 3, int(min(y_zg, y_zd)) - 2, f"中枢 ZG:{_fmt_price(zs.zg)} ZD:{_fmt_price(zs.zd)}")

        # ---- BOLL Band Fill & Lines ----
        if "BOLL" in self.enabled_main:
            self._draw_band_fill(p, ind.boll_upper, ind.boll_lower, start, end, x_of, y_of, QColor(56, 189, 248, 22))
            self._draw_line(p, ind.boll_upper, start, end, x_of, y_of, QColor("#d97706" if light else "#f59e0b"), 1.2)
            self._draw_line(p, ind.boll_mid, start, end, x_of, y_of, QColor("#475569" if light else "#d4d8df"), 1.2)
            self._draw_line(p, ind.boll_lower, start, end, x_of, y_of, QColor("#0284c7" if light else "#38bdf8"), 1.2)

        # ---- Auto Support & Resistance Lines ----
        if "SR" in self.enabled_main:
            for lv in ind.resistance_levels:
                if p_min <= lv <= p_max:
                    yy = y_of(lv)
                    p.setPen(QPen(QColor("#ef4444"), 1, Qt.PenStyle.DashLine))
                    p.drawLine(plot_l, int(yy), plot_r, int(yy))
                    self._draw_right_tag(
                        p,
                        plot_r,
                        yy,
                        f"阻 {_fmt_price(lv)}",
                        QColor("#FEE2E2" if light else "#5c2020"),
                        QColor("#B91C1C" if light else "#fca5a5"),
                    )
            for lv in ind.support_levels:
                if p_min <= lv <= p_max:
                    yy = y_of(lv)
                    p.setPen(QPen(QColor("#22c55e"), 1, Qt.PenStyle.DashLine))
                    p.drawLine(plot_l, int(yy), plot_r, int(yy))
                    self._draw_right_tag(
                        p,
                        plot_r,
                        yy,
                        f"撑 {_fmt_price(lv)}",
                        QColor("#DCFCE7" if light else "#184834"),
                        QColor("#15803D" if light else "#86efac"),
                    )

        # ---- Candlesticks (with smoothed live close on the rightmost candle!) ----
        bw = max(2.0, min(14.0, step * 0.66))
        hi_idx = start + int(np.argmax(ind.high[start:end]))
        lo_idx = start + int(np.argmin(ind.low[start:end]))
        last_global = len(ind.close) - 1
        for i in range(start, end):
            o = float(ind.open[i])
            c = live_px if (i == last_global and self.right_offset == 0) else float(ind.close[i])
            hi = max(float(ind.high[i]), c)
            lo = min(float(ind.low[i]), c)
            up = c >= o
            col = QColor("#26a17b" if up else "#e05252")
            cx = x_of(i)
            p.setPen(QPen(col, 1))
            p.drawLine(QPointF(cx, y_of(hi)), QPointF(cx, y_of(lo)))
            yo, yc = y_of(o), y_of(c)
            top = min(yo, yc)
            bh = max(1.5, abs(yc - yo))
            p.fillRect(QRectF(cx - bw / 2.0, top, bw, bh), col)

        # Visible High / Low callouts
        p.setFont(QFont("Consolas", 8))
        for idx_ext, px_ext, is_hi in ((hi_idx, float(ind.high[hi_idx]), True), (lo_idx, float(ind.low[lo_idx]), False)):
            ex = x_of(idx_ext)
            ey = y_of(px_ext)
            txt = _fmt_price(px_ext)
            p.setPen(ext_col)
            go_left = ex > plot_l + plot_w * 0.62
            if go_left:
                p.drawLine(QPointF(ex, ey), QPointF(ex - 14, ey))
                p.drawText(int(ex - 16 - len(txt) * 6), int(ey + (3 if is_hi else 4)), txt)
            else:
                p.drawLine(QPointF(ex, ey), QPointF(ex + 14, ey))
                p.drawText(int(ex + 16), int(ey + (3 if is_hi else 4)), txt)

        # ---- Main Indicator Lines ----
        if "MA" in self.enabled_main:
            self._draw_line(p, ind.ma5, start, end, x_of, y_of, QColor("#f0b90b"), 1.3)
            self._draw_line(p, ind.ma10, start, end, x_of, y_of, QColor("#e85d9e"), 1.3)
            self._draw_line(p, ind.ma20, start, end, x_of, y_of, QColor("#38bdf8"), 1.3)
            self._draw_line(p, ind.ma60, start, end, x_of, y_of, QColor("#a78bfa"), 1.2)

        if "EMA" in self.enabled_main:
            self._draw_line(p, ind.ema7, start, end, x_of, y_of, QColor("#fbbf24"), 1.3)
            self._draw_line(p, ind.ema25, start, end, x_of, y_of, QColor("#c084fc"), 1.3)
            self._draw_line(p, ind.ema99, start, end, x_of, y_of, QColor("#60a5fa"), 1.3)

        if "VWAP" in self.enabled_main:
            self._draw_line(p, ind.vwap, start, end, x_of, y_of, QColor("#22d3ee"), 1.4, dashed=True)

        if "SAR" in self.enabled_main:
            for i in range(start, end):
                sv = ind.sar[i]
                if not math.isfinite(sv):
                    continue
                col = QColor("#3bd198" if ind.sar_dir[i] > 0 else "#f06565")
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(x_of(i), y_of(sv)), 2.2, 2.2)
            p.setBrush(Qt.BrushStyle.NoBrush)

        if "SUPERTREND" in self.enabled_main:
            for i in range(start + 1, end):
                v0, v1 = ind.supertrend[i - 1], ind.supertrend[i]
                if not (math.isfinite(v0) and math.isfinite(v1)):
                    continue
                if ind.supertrend_dir[i] != ind.supertrend_dir[i - 1]:
                    continue
                col = QColor("#22c55e" if ind.supertrend_dir[i] > 0 else "#ef4444")
                p.setPen(QPen(col, 1.8))
                p.drawLine(QPointF(x_of(i - 1), y_of(v0)), QPointF(x_of(i), y_of(v1)))

        if "CHAN" in self.enabled_main and ind.chan is not None:
            p.setPen(QPen(QColor("#facc15"), 1.7))
            for st in ind.chan.strokes:
                i0, i1 = st.start.raw_idx, st.end.raw_idx
                if i1 < start or i0 >= end:
                    continue
                p.drawLine(QPointF(x_of(i0), y_of(st.start.price)), QPointF(x_of(i1), y_of(st.end.price)))
            if ind.chan.bs_point != "NONE" and ind.chan.strokes:
                last_f = ind.chan.strokes[-1].end
                if start <= last_f.raw_idx < end:
                    is_buy = ind.chan.bs_point.endswith("B")
                    bx, by = x_of(last_f.raw_idx), y_of(last_f.price)
                    bg = QColor("#15803d" if is_buy else "#b91c1c")
                    p.fillRect(QRectF(bx - 16, by + (6 if is_buy else -22), 32, 16), bg)
                    p.setPen(QColor("#ffffff"))
                    p.drawText(int(bx - 11), int(by + (18 if is_buy else -10)), ind.chan.bs_point)

        # ---- Quantitative Behavior Forecast Overlay (Probability Cone + Expected Path + Target Tag) ----
        if show_forecast and self.forecast is not None:
            self._draw_quant_forecast(p, self.forecast, end - 1, live_px, plot_r, candle_top, x_of, y_of)

        # ---- Position / SL / TP Horizontal Lines ----
        if "POSITION" in self.enabled_main:
            for pl in self.position_lines:
                pv = float(pl["price"])
                if not (p_min <= pv <= p_max):
                    continue
                yy = y_of(pv)
                col = QColor(pl["color"])
                p.setPen(QPen(col, 1.2, Qt.PenStyle.DashDotLine))
                p.drawLine(plot_l, int(yy), plot_r, int(yy))
                tag = f"{pl['label']} {_fmt_price(pv)}"
                p.setFont(QFont("Microsoft YaHei UI", 8, QFont.Weight.Bold))
                tw = len(tag) * 7 + 12
                p.fillRect(QRectF(plot_l + 6, yy - 15, tw, 15), pos_tag_bg)
                p.setPen(col)
                p.drawText(plot_l + 10, int(yy - 4), tag)

        # ---- Live Current Price Line + Pulsing Live Beacon Dot + Flash Price Pill ----
        cur_up = live_px >= float(ind.open[-1])
        live_col = QColor("#26a17b" if cur_up else "#e05252")
        if self._tick_flash_alpha > 0.05:
            flash_c = QColor("#34d399" if self._tick_flash_dir > 0 else "#f87171")
            live_col = QColor(
                int(live_col.red() + (flash_c.red() - live_col.red()) * self._tick_flash_alpha),
                int(live_col.green() + (flash_c.green() - live_col.green()) * self._tick_flash_alpha),
                int(live_col.blue() + (flash_c.blue() - live_col.blue()) * self._tick_flash_alpha),
            )
        if p_min <= live_px <= p_max:
            ly = y_of(live_px)
            p.setPen(QPen(live_col, 1.1, Qt.PenStyle.DashLine))
            p.drawLine(plot_l, int(ly), plot_r, int(ly))

            # Animated pulsing live beacon at the tip of the rightmost candle
            if self.right_offset == 0:
                tip_x = x_of(end - 1)
                pulse_r = 4.0 + 5.5 * (0.5 + 0.5 * math.sin(self._pulse_phase))
                halo_a = int(110 * (1.0 - (pulse_r - 4.0) / 6.0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(live_col.red(), live_col.green(), live_col.blue(), max(20, halo_a)))
                p.drawEllipse(QPointF(tip_x, ly), pulse_r, pulse_r)
                p.setBrush(live_col)
                p.drawEllipse(QPointF(tip_x, ly), 3.0, 3.0)
                p.setBrush(Qt.BrushStyle.NoBrush)

            cd = self._countdown_text()
            pill_h = 30 if cd else 18
            pill_rect = QRectF(plot_r + 2, ly - pill_h / 2.0, axis_r - 4, pill_h)
            p.fillRect(pill_rect, live_col)
            p.setPen(QColor("#ffffff"))
            p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            p.drawText(int(plot_r + 5), int(ly - (2 if cd else -4)), _fmt_price(live_px))
            if cd:
                p.setFont(QFont("Consolas", 8))
                p.drawText(int(plot_r + 5), int(ly + 11), cd)

        # ---- Top-Left Main Indicator Legend Strip ----
        self._draw_main_legend(p, ind, hover_idx, plot_l + 6, main_top + 15)

        # ---- Sub-Charts ----
        cur_top = main_bot
        for sub_key in active_subs:
            p.setPen(QPen(sub_div_col, 1))
            p.drawLine(0, cur_top, w_all, cur_top)
            if sub_key == "VOL":
                self._draw_sub_vol(p, ind, start, end, hover_idx, plot_l, plot_r, cur_top, sub_h, x_of, bw)
            elif sub_key == "MACD":
                self._draw_sub_macd(p, ind, start, end, hover_idx, plot_l, plot_r, cur_top, sub_h, x_of, bw)
            elif sub_key == "RSI":
                self._draw_sub_rsi(p, ind, start, end, hover_idx, plot_l, plot_r, cur_top, sub_h, x_of)
            elif sub_key == "KDJ":
                self._draw_sub_kdj(p, ind, start, end, hover_idx, plot_l, plot_r, cur_top, sub_h, x_of)
            cur_top += sub_h

        p.setPen(QPen(sub_div_col, 1))
        p.drawLine(0, h_all - time_h, w_all, h_all - time_h)

        # ---- Interactive Crosshair & Hover Tooltip ----
        if hover_in_plot and self._hover_pos is not None:
            hx = x_of(hover_idx)
            hy = self._hover_pos.y()
            p.setPen(QPen(cross_col, 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(hx, main_top), QPointF(hx, h_all - time_h))
            if main_top <= hy <= main_bot:
                p.drawLine(QPointF(plot_l, hy), QPointF(plot_r, hy))
                h_price = p_max - ((hy - candle_top) / max(1.0, candle_h)) * p_span
                self._draw_right_tag(p, plot_r, hy, _fmt_price(h_price), pill_bg_col, QColor("#ffffff"))

            hover_dt = datetime.fromtimestamp(int(ind.ts_ms[hover_idx]) / 1000.0)
            if self.timeframe == "1s":
                h_pill = hover_dt.strftime("%H:%M:%S")
                h_dt = hover_dt.strftime("%m-%d %H:%M:%S")
            else:
                h_pill = hover_dt.strftime("%m-%d %H:%M")
                h_dt = h_pill
            tx = max(2.0, min(plot_r - 84.0, hx - 42.0))
            p.fillRect(QRectF(tx, h_all - time_h + 1, 84, time_h - 2), pill_bg_col)
            p.setPen(QColor("#ffffff"))
            p.setFont(QFont("Consolas", 8))
            p.drawText(int(tx + 5), h_all - 6, h_pill)

            o = float(ind.open[hover_idx])
            hi = float(ind.high[hover_idx])
            lo = float(ind.low[hover_idx])
            c = live_px if (hover_idx == last_global and self.right_offset == 0) else float(ind.close[hover_idx])
            v = float(ind.volume[hover_idx])
            chg_pct = ((c - o) / o * 100.0) if o > 0 else 0.0
            amp_pct = ((hi - lo) / lo * 100.0) if lo > 0 else 0.0
            lines = [
                f"时间: {h_dt}",
                f"开: {_fmt_price(o)}   高: {_fmt_price(hi)}",
                f"低: {_fmt_price(lo)}   收: {_fmt_price(c)}",
                f"涨跌: {chg_pct:+.2f}%   振幅: {amp_pct:.2f}%",
                f"成交量: {_fmt_vol(v)}",
            ]
            box_w, box_h = 228, 88
            bx = plot_l + 10 if hx > plot_l + plot_w * 0.42 else plot_r - box_w - 10
            by = candle_top + 6
            p.fillRect(QRectF(bx, by, box_w, box_h), tip_bg)
            p.setPen(QPen(tip_border, 1))
            p.drawRect(QRectF(bx, by, box_w, box_h))
            p.setFont(QFont("Consolas", 8))
            for idx_l, txt in enumerate(lines):
                col = tip_text
                if idx_l == 3:
                    col = QColor(("#059669" if light else "#3bd198") if chg_pct >= 0 else ("#DC2626" if light else "#f06565"))
                p.setPen(col)
                p.drawText(int(bx + 8), int(by + 16 + idx_l * 16), txt)

    def _draw_quant_forecast(
        self,
        p: QPainter,
        fc: QuantForecast,
        last_idx: int,
        anchor_px: float,
        plot_r: int,
        candle_top: int,
        x_of,
        y_of,
    ) -> None:
        # Build points starting smoothly from live anchor price
        x0 = x_of(last_idx)
        y0 = y_of(anchor_px)
        pts_exp = [QPointF(x0, y0)]
        pts_up = [QPointF(x0, y0)]
        pts_lo = [QPointF(x0, y0)]
        for i in range(fc.horizon_bars):
            xx = x_of(last_idx + i + 1)
            pts_exp.append(QPointF(xx, y_of(fc.expected_path[i])))
            pts_up.append(QPointF(xx, y_of(fc.upper_band[i])))
            pts_lo.append(QPointF(xx, y_of(fc.lower_band[i])))

        light = is_light_theme()
        if fc.bias_score >= 0.16:
            line_col = QColor("#059669" if light else "#34d399")
            cone_col = QColor(16, 185, 129, 34)
            edge_col = QColor(16, 185, 129, 95)
        elif fc.bias_score <= -0.16:
            line_col = QColor("#db2777" if light else "#f472b6")
            cone_col = QColor(244, 114, 182, 34)
            edge_col = QColor(244, 114, 182, 95)
        else:
            line_col = QColor("#6D28D9" if light else "#a78bfa")
            cone_col = QColor(167, 139, 250, 34)
            edge_col = QColor(167, 139, 250, 95)

        # Shaded ATR uncertainty cone
        cone = QPainterPath()
        cone.moveTo(pts_up[0])
        for pt in pts_up[1:]:
            cone.lineTo(pt)
        for pt in reversed(pts_lo):
            cone.lineTo(pt)
        cone.closeSubpath()
        p.fillPath(cone, cone_col)

        # Cone boundary lines
        p.setPen(QPen(edge_col, 1.0, Qt.PenStyle.DotLine))
        for arr_pts in (pts_up, pts_lo):
            path_e = QPainterPath()
            path_e.moveTo(arr_pts[0])
            for pt in arr_pts[1:]:
                path_e.lineTo(pt)
            p.drawPath(path_e)

        # Main projected path curve
        path_m = QPainterPath()
        path_m.moveTo(pts_exp[0])
        for pt in pts_exp[1:]:
            path_m.lineTo(pt)
        p.setPen(QPen(line_col, 2.2, Qt.PenStyle.DashLine))
        p.drawPath(path_m)

        # End target marker & right-axis target pill
        end_pt = pts_exp[-1]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(line_col)
        p.drawEllipse(end_pt, 4.0, 4.0)
        p.setBrush(edge_col)
        p.drawEllipse(pts_up[-1], 2.5, 2.5)
        p.drawEllipse(pts_lo[-1], 2.5, 2.5)
        p.setBrush(Qt.BrushStyle.NoBrush)

        self._draw_right_tag(
            p,
            plot_r,
            end_pt.y(),
            f"目标 {_fmt_price(fc.target_price)}",
            QColor("#EDE9FE" if light else "#2b2250"),
            QColor("#5B21B6" if light else "#e9d5ff"),
        )

        # Floating intuitive forecast HUD card (clipped & elided, never overlaps corner buttons)
        badge_w = min(312, max(236, int(plot_r - 24)))
        badge_h = 104
        bx = max(12.0, float(plot_r) - badge_w - 12.0)
        by = float(candle_top) + 32.0
        badge_rect = QRectF(bx, by, float(badge_w), float(badge_h))
        card_bg = QColor(248, 250, 252, 244) if light else QColor(12, 15, 24, 240)
        border_c = QColor("#7C3AED" if light else "#6d4aff")

        p.save()
        p.setClipRect(badge_rect.adjusted(-1, -1, 1, 1))
        p.setBrush(card_bg)
        p.setPen(QPen(border_c, 1.1))
        p.drawRoundedRect(badge_rect, 8, 8)
        # Subtle top header wash inside card
        p.fillRect(
            QRectF(bx + 1, by + 1, badge_w - 2, 23),
            QColor(139, 92, 246, 26) if light else QColor(109, 74, 255, 38),
        )

        pool_lbl = f"候选币·同步Top-{fc.top_k}" if fc.in_candidate_pool else f"现场择策·Top-{fc.top_k}"
        if fc.bias_score >= 0.16:
            plain_hint = "解读：多头动量占优，预计震荡上行，可关注回踩支撑区低吸"
        elif fc.bias_score <= -0.16:
            plain_hint = "解读：空头压力占优，预计震荡回落，注意逢高减仓防护"
        else:
            plain_hint = "解读：多空均衡（波动极小），属横盘震荡，宜观望等突破"

        max_w = int(badge_w - 18)
        f_bold = QFont("Microsoft YaHei UI", 8, QFont.Weight.Bold)
        f_reg = QFont("Microsoft YaHei UI", 8)
        fm_bold = QFontMetrics(f_bold)
        fm_reg = QFontMetrics(f_reg)

        p.setFont(f_bold)
        p.setPen(QColor("#4C1D95" if light else "#ddd6fe"))
        hdr_txt = fm_bold.elidedText(
            f"🔮 量化行为预测 · 未来 {fc.horizon_bars} 根 ({pool_lbl})",
            Qt.TextElideMode.ElideRight,
            max_w,
        )
        p.drawText(int(bx + 9), int(by + 16), hdr_txt)

        p.setPen(line_col)
        line1 = fm_bold.elidedText(
            f"方向：{fc.direction}  |  目标：{_fmt_price(fc.target_price)} ({fc.expected_change_pct:+.2f}%)  |  置信 {fc.confidence:.0f}%",
            Qt.TextElideMode.ElideRight,
            max_w,
        )
        p.drawText(int(bx + 9), int(by + 36), line1)

        p.setFont(f_reg)
        p.setPen(QColor("#334155" if light else "#cbd5e1"))
        line2 = fm_reg.elidedText(
            f"预计区间：支撑 {_fmt_price(fc.lower_band[-1])}  ~  压力 {_fmt_price(fc.upper_band[-1])}",
            Qt.TextElideMode.ElideRight,
            max_w,
        )
        p.drawText(int(bx + 9), int(by + 55), line2)

        p.setPen(QColor("#0F172A" if light else "#f1f5f9"))
        line3 = fm_reg.elidedText(plain_hint, Qt.TextElideMode.ElideRight, max_w)
        p.drawText(int(bx + 9), int(by + 74), line3)

        p.setPen(QColor("#64748B" if light else "#94a3b8"))
        strat_raw = "、".join(fc.selected_names[:3]) or "量化综合结构"
        line4 = fm_reg.elidedText(f"依据策略：{strat_raw}", Qt.TextElideMode.ElideRight, max_w)
        p.drawText(int(bx + 9), int(by + 93), line4)
        p.restore()

    def _draw_right_tag(self, p: QPainter, plot_r: int, y: float, text: str, bg: QColor, fg: QColor) -> None:
        p.fillRect(QRectF(plot_r + 2, y - 9, 86, 18), bg)
        p.setPen(fg)
        p.setFont(QFont("Consolas", 8))
        p.drawText(plot_r + 5, int(y + 4), text)

    def _draw_line(
        self,
        p: QPainter,
        arr: np.ndarray,
        start: int,
        end: int,
        x_of,
        y_of,
        color: QColor,
        width: float = 1.2,
        dashed: bool = False,
    ) -> None:
        pen = QPen(color, width, Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine)
        p.setPen(pen)
        path = QPainterPath()
        started = False
        for i in range(start, end):
            v = float(arr[i])
            if not math.isfinite(v):
                started = False
                continue
            pt = QPointF(x_of(i), y_of(v))
            if not started:
                path.moveTo(pt)
                started = True
            else:
                path.lineTo(pt)
        p.drawPath(path)

    def _draw_band_fill(
        self, p: QPainter, upper: np.ndarray, lower: np.ndarray, start: int, end: int, x_of, y_of, color: QColor
    ) -> None:
        pts_u: list[QPointF] = []
        pts_l: list[QPointF] = []
        for i in range(start, end):
            u, lo = float(upper[i]), float(lower[i])
            if math.isfinite(u) and math.isfinite(lo):
                pts_u.append(QPointF(x_of(i), y_of(u)))
                pts_l.append(QPointF(x_of(i), y_of(lo)))
        if len(pts_u) < 2:
            return
        path = QPainterPath()
        path.moveTo(pts_u[0])
        for pt in pts_u[1:]:
            path.lineTo(pt)
        for pt in reversed(pts_l):
            path.lineTo(pt)
        path.closeSubpath()
        p.fillPath(path, color)

    def _draw_main_legend(self, p: QPainter, ind: ChartIndicators, idx: int, x0: int, y0: int) -> None:
        p.setFont(QFont("Consolas", 9))
        items: list[tuple[str, QColor]] = []
        if "MA" in self.enabled_main:
            for name, arr, col in (
                ("MA5", ind.ma5, "#f0b90b"),
                ("MA10", ind.ma10, "#e85d9e"),
                ("MA20", ind.ma20, "#38bdf8"),
                ("MA60", ind.ma60, "#a78bfa"),
            ):
                if math.isfinite(arr[idx]):
                    items.append((f"{name}:{_fmt_price(float(arr[idx]))}", QColor(col)))
        if "EMA" in self.enabled_main:
            for name, arr, col in (
                ("EMA7", ind.ema7, "#fbbf24"),
                ("EMA25", ind.ema25, "#c084fc"),
                ("EMA99", ind.ema99, "#60a5fa"),
            ):
                if math.isfinite(arr[idx]):
                    items.append((f"{name}:{_fmt_price(float(arr[idx]))}", QColor(col)))
        if "BOLL" in self.enabled_main and math.isfinite(ind.boll_mid[idx]):
            mb_col = "#475569" if is_light_theme() else "#d4d8df"
            items.append((f"UP:{_fmt_price(float(ind.boll_upper[idx]))}", QColor("#d97706" if is_light_theme() else "#f59e0b")))
            items.append((f"MB:{_fmt_price(float(ind.boll_mid[idx]))}", QColor(mb_col)))
            items.append((f"DN:{_fmt_price(float(ind.boll_lower[idx]))}", QColor("#0284c7" if is_light_theme() else "#38bdf8")))
        if "VWAP" in self.enabled_main and math.isfinite(ind.vwap[idx]):
            items.append((f"VWAP:{_fmt_price(float(ind.vwap[idx]))}", QColor("#22d3ee")))
        if "SUPERTREND" in self.enabled_main and math.isfinite(ind.supertrend[idx]):
            col = "#22c55e" if ind.supertrend_dir[idx] > 0 else "#ef4444"
            items.append((f"ST:{_fmt_price(float(ind.supertrend[idx]))}", QColor(col)))
        if "SAR" in self.enabled_main and math.isfinite(ind.sar[idx]):
            items.append(
                (f"SAR:{_fmt_price(float(ind.sar[idx]))}", QColor("#3bd198" if ind.sar_dir[idx] > 0 else "#f06565"))
            )

        cur_x = x0
        max_x = self.width() - 104
        for txt, col in items:
            w_txt = len(txt) * 7 + 10
            if cur_x + w_txt > max_x:
                break
            p.setPen(col)
            p.drawText(cur_x, y0, txt)
            cur_x += w_txt

    def _draw_sub_vol(
        self, p: QPainter, ind: ChartIndicators, start: int, end: int, idx: int, plot_l: int, plot_r: int, top: int, h: int, x_of, bw: float
    ) -> None:
        inner_top = top + 18
        inner_h = max(20, h - 22)
        vmax = max(1e-9, float(np.max(ind.volume[start:end])))

        def y_v(v: float) -> float:
            return inner_top + (1.0 - v / vmax) * inner_h

        for i in range(start, end):
            up = float(ind.close[i]) >= float(ind.open[i])
            col = QColor(38, 161, 123, 185) if up else QColor(224, 82, 82, 185)
            v = float(ind.volume[i])
            yy = y_v(v)
            p.fillRect(QRectF(x_of(i) - bw / 2.0, yy, bw, max(1.0, inner_top + inner_h - yy)), col)

        self._draw_line(p, ind.vol_ma5, start, end, x_of, y_v, QColor("#f0b90b"), 1.0)
        self._draw_line(p, ind.vol_ma10, start, end, x_of, y_v, QColor("#e85d9e"), 1.0)

        p.setFont(QFont("Consolas", 8))
        light = is_light_theme()
        sub_txt = QColor("#475569" if light else "#9ea4ad")
        sub_axis = QColor("#64748B" if light else "#7e8694")
        p.setPen(sub_txt)
        p.drawText(plot_l + 6, top + 13, f"VOL: {_fmt_vol(float(ind.volume[idx]))}")
        if math.isfinite(ind.vol_ma5[idx]):
            p.setPen(QColor("#d97706" if light else "#f0b90b"))
            p.drawText(plot_l + 115, top + 13, f"MA5: {_fmt_vol(float(ind.vol_ma5[idx]))}")
        if math.isfinite(ind.vol_ma10[idx]):
            p.setPen(QColor("#db2777" if light else "#e85d9e"))
            p.drawText(plot_l + 215, top + 13, f"MA10: {_fmt_vol(float(ind.vol_ma10[idx]))}")
        p.setPen(sub_axis)
        p.drawText(plot_r + 6, inner_top + 8, _fmt_vol(vmax))
        p.drawText(plot_r + 6, inner_top + inner_h, "0")

    def _draw_sub_macd(
        self, p: QPainter, ind: ChartIndicators, start: int, end: int, idx: int, plot_l: int, plot_r: int, top: int, h: int, x_of, bw: float
    ) -> None:
        inner_top = top + 18
        inner_h = max(20, h - 22)
        vals = np.concatenate([ind.macd_dif[start:end], ind.macd_dea[start:end], ind.macd_hist[start:end]])
        finite = vals[np.isfinite(vals)]
        bound = max(1e-9, float(np.max(np.abs(finite))) * 1.15) if len(finite) else 1.0
        light = is_light_theme()

        def y_m(v: float) -> float:
            return inner_top + (bound - v) / (2.0 * bound) * inner_h

        y0 = y_m(0.0)
        p.setPen(QPen(QColor("#D5DCE6" if light else "#2c313b"), 1, Qt.PenStyle.DashLine))
        p.drawLine(plot_l, int(y0), plot_r, int(y0))

        for i in range(start, end):
            hv = float(ind.macd_hist[i])
            if not math.isfinite(hv):
                continue
            col = QColor(38, 161, 123, 190) if hv >= 0 else QColor(224, 82, 82, 190)
            yy = y_m(hv)
            p.fillRect(QRectF(x_of(i) - bw * 0.4, min(y0, yy), max(1.5, bw * 0.8), max(1.0, abs(yy - y0))), col)

        self._draw_line(p, ind.macd_dif, start, end, x_of, y_m, QColor("#d97706" if light else "#f0b90b"), 1.2)
        self._draw_line(p, ind.macd_dea, start, end, x_of, y_m, QColor("#0284c7" if light else "#38bdf8"), 1.2)

        p.setFont(QFont("Consolas", 8))
        p.setPen(QColor("#475569" if light else "#9ea4ad"))
        p.drawText(plot_l + 6, top + 13, "MACD(12,26,9)")
        p.setPen(QColor("#d97706" if light else "#f0b90b"))
        p.drawText(plot_l + 104, top + 13, f"DIF:{ind.macd_dif[idx]:+.4f}")
        p.setPen(QColor("#0284c7" if light else "#38bdf8"))
        p.drawText(plot_l + 198, top + 13, f"DEA:{ind.macd_dea[idx]:+.4f}")
        p.setPen(QColor(("#059669" if light else "#3bd198") if ind.macd_hist[idx] >= 0 else ("#DC2626" if light else "#f06565")))
        p.drawText(plot_l + 292, top + 13, f"HIST:{ind.macd_hist[idx]:+.4f}")
        p.setPen(QColor("#64748B" if light else "#7e8694"))
        p.drawText(plot_r + 6, inner_top + 8, f"{bound:.3g}")
        p.drawText(plot_r + 6, inner_top + inner_h, f"{-bound:.3g}")

    def _draw_sub_rsi(
        self, p: QPainter, ind: ChartIndicators, start: int, end: int, idx: int, plot_l: int, plot_r: int, top: int, h: int, x_of
    ) -> None:
        inner_top = top + 18
        inner_h = max(20, h - 22)
        light = is_light_theme()

        def y_r(v: float) -> float:
            return inner_top + (100.0 - v) / 100.0 * inner_h

        for ref in (70.0, 50.0, 30.0):
            yy = y_r(ref)
            p.setPen(QPen(QColor("#D5DCE6" if light else "#2c313b"), 1, Qt.PenStyle.DashLine))
            p.drawLine(plot_l, int(yy), plot_r, int(yy))
        self._draw_line(p, ind.rsi6, start, end, x_of, y_r, QColor("#d97706" if light else "#f0b90b"), 1.2)
        self._draw_line(p, ind.rsi12, start, end, x_of, y_r, QColor("#db2777" if light else "#e85d9e"), 1.2)
        self._draw_line(p, ind.rsi24, start, end, x_of, y_r, QColor("#0284c7" if light else "#38bdf8"), 1.2)

        p.setFont(QFont("Consolas", 8))
        p.setPen(QColor("#d97706" if light else "#f0b90b"))
        p.drawText(plot_l + 6, top + 13, f"RSI6:{ind.rsi6[idx]:.1f}" if math.isfinite(ind.rsi6[idx]) else "RSI6:—")
        p.setPen(QColor("#db2777" if light else "#e85d9e"))
        p.drawText(plot_l + 82, top + 13, f"RSI12:{ind.rsi12[idx]:.1f}" if math.isfinite(ind.rsi12[idx]) else "RSI12:—")
        p.setPen(QColor("#0284c7" if light else "#38bdf8"))
        p.drawText(plot_l + 166, top + 13, f"RSI24:{ind.rsi24[idx]:.1f}" if math.isfinite(ind.rsi24[idx]) else "RSI24:—")
        p.setPen(QColor("#64748B" if light else "#7e8694"))
        p.drawText(plot_r + 6, int(y_r(70.0) + 3), "70")
        p.drawText(plot_r + 6, int(y_r(30.0) + 3), "30")

    def _draw_sub_kdj(
        self, p: QPainter, ind: ChartIndicators, start: int, end: int, idx: int, plot_l: int, plot_r: int, top: int, h: int, x_of
    ) -> None:
        inner_top = top + 18
        inner_h = max(20, h - 22)
        light = is_light_theme()

        def y_k(v: float) -> float:
            clamped = max(-10.0, min(110.0, v))
            return inner_top + (110.0 - clamped) / 120.0 * inner_h

        for ref in (80.0, 20.0):
            yy = y_k(ref)
            p.setPen(QPen(QColor("#D5DCE6" if light else "#2c313b"), 1, Qt.PenStyle.DashLine))
            p.drawLine(plot_l, int(yy), plot_r, int(yy))
        self._draw_line(p, ind.kdj_k, start, end, x_of, y_k, QColor("#d97706" if light else "#f0b90b"), 1.2)
        self._draw_line(p, ind.kdj_d, start, end, x_of, y_k, QColor("#0284c7" if light else "#38bdf8"), 1.2)
        self._draw_line(p, ind.kdj_j, start, end, x_of, y_k, QColor("#db2777" if light else "#e85d9e"), 1.2)

        p.setFont(QFont("Consolas", 8))
        p.setPen(QColor("#d97706" if light else "#f0b90b"))
        p.drawText(plot_l + 6, top + 13, f"K:{ind.kdj_k[idx]:.1f}")
        p.setPen(QColor("#0284c7" if light else "#38bdf8"))
        p.drawText(plot_l + 66, top + 13, f"D:{ind.kdj_d[idx]:.1f}")
        p.setPen(QColor("#db2777" if light else "#e85d9e"))
        p.drawText(plot_l + 126, top + 13, f"J:{ind.kdj_j[idx]:.1f}")
        p.setPen(QColor("#64748B" if light else "#7e8694"))
        p.drawText(plot_r + 6, int(y_k(80.0) + 3), "80")
        p.drawText(plot_r + 6, int(y_k(20.0) + 3), "20")


class _Sig(QObject):
    done = Signal(str, object)
    fail = Signal(str, str)


class _Job(QRunnable):
    def __init__(self, tag: str, fn, sig: _Sig) -> None:
        super().__init__()
        self.tag, self.fn, self.sig = tag, fn, sig

    def run(self) -> None:
        try:
            res = self.fn()
            try:
                self.sig.done.emit(self.tag, res)
            except RuntimeError:
                pass
        except Exception as exc:  # noqa: BLE001
            try:
                self.sig.fail.emit(self.tag, str(exc))
            except RuntimeError:
                pass


class OkxTradePage(QWidget):
    """Real-time WebSocket/fast-tick OKX K-line + checkable overlays + Quant Behavior Forecast + manual order."""

    def __init__(
        self,
        env_path: Path = DEFAULT_ENV_PATH,
        *,
        engine_provider: Callable[[], Any] | None = None,
        settings_path: Path = DEFAULT_SETTINGS_PATH,
    ) -> None:
        super().__init__()
        self.env_path = env_path
        self.settings_path = settings_path
        self._engine_provider = engine_provider
        self.setObjectName("OkxTradePage")

        self._sig = _Sig()
        self._sig.done.connect(self._on_done)
        self._sig.fail.connect(self._on_fail)

        def_tf = load_ui_settings().default_timeframe
        self._current_tf: str = def_tf if def_tf in TIMEFRAME_TO_BAR else "5m"
        self._fetching_market: bool = False
        self._fetching_tick: bool = False
        self._loaded_once: bool = False
        self._fetch_seq: int = 0
        self._forecast_seq: int = 0
        self._last_funding: float = 0.0
        self._last_price_val: float | None = None
        self._cached_bars: tuple[Bar, ...] = ()
        self._last_quant_strip_ts: float = 0.0
        self._cached_proxy: str = resolve_proxy(load_env(self.env_path))

        # Persistent reused OkxClient per mode (huge speedup — avoids repeated TLS handshakes!)
        self._clients: dict[str, OkxClient] = {}

        # Native local WebSockets to OKX streams (public=tickers, business=candle*; zero AI tokens!)
        self._ws: QWebSocket | None = None
        self._ws_connected: bool = False
        self._ws_biz: QWebSocket | None = None
        self._ws_biz_connected: bool = False
        self._ws_sub_key: tuple[str, str, str] | None = None

        self._build_ui()

        # Fast fallback tick timer (1.0s when WS not connected; 6s metadata sync when WS IS connected)
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._poll_fast_tick)

        self._meta_timer = QTimer(self)
        self._meta_timer.setInterval(8000)
        self._meta_timer.timeout.connect(self._poll_metadata)

        self._flash_reset_timer = QTimer(self)
        self._flash_reset_timer.setSingleShot(True)
        self._flash_reset_timer.timeout.connect(self._clear_price_flash)

    def _get_client(self, mode: str) -> OkxClient:
        c = self._clients.get(mode)
        if c is None:
            c = OkxClient(mode=mode, env_path=self.env_path)
            self._clients[mode] = c
        return c

    def _configure_ws_proxy(self, ws: QWebSocket) -> None:
        proxy_url = self._cached_proxy
        if proxy_url:
            parsed = urlparse(proxy_url)
            if parsed.hostname and parsed.port:
                ptype = (
                    QNetworkProxy.ProxyType.Socks5Proxy
                    if parsed.scheme.startswith("socks")
                    else QNetworkProxy.ProxyType.HttpProxy
                )
                ws.setProxy(QNetworkProxy(ptype, parsed.hostname, parsed.port))

    def _close_ws(self) -> None:
        self._ws_connected = False
        self._ws_biz_connected = False
        self._ws_sub_key = None
        for attr in ("_ws", "_ws_biz"):
            sock = getattr(self, attr, None)
            if sock is not None:
                try:
                    sock.abort()
                    sock.deleteLater()
                except Exception:  # noqa: BLE001
                    pass
                setattr(self, attr, None)

    def _ensure_ws(self) -> None:
        if not self.isVisible() or not self.chk_realtime.isChecked():
            self._close_ws()
            return
        mode = self.cb_mode.currentData() or "demo"
        inst_id = self.cb_symbol.currentText().strip().upper()
        tf = self._current_tf
        if not inst_id or "-" not in inst_id:
            return
        target_key = (mode, inst_id, tf)
        if self._ws is not None and self._ws_biz is not None and self._ws_sub_key == target_key:
            return
        self._close_ws()
        self._ws_sub_key = target_key

        ws_pub = QWebSocket()
        self._configure_ws_proxy(ws_pub)
        ws_pub.connected.connect(self._on_ws_connected)
        ws_pub.disconnected.connect(self._on_ws_disconnected)
        ws_pub.textMessageReceived.connect(self._on_ws_message)
        self._ws = ws_pub

        ws_biz = QWebSocket()
        self._configure_ws_proxy(ws_biz)
        ws_biz.connected.connect(self._on_ws_biz_connected)
        ws_biz.disconnected.connect(self._on_ws_biz_disconnected)
        ws_biz.textMessageReceived.connect(self._on_ws_message)
        self._ws_biz = ws_biz

        pub_url = (
            "wss://wspap.okx.com:8443/ws/v5/public?brokerId=9999"
            if mode == "demo"
            else "wss://ws.okx.com:8443/ws/v5/public"
        )
        biz_url = (
            "wss://wspap.okx.com:8443/ws/v5/business?brokerId=9999"
            if mode == "demo"
            else "wss://ws.okx.com:8443/ws/v5/business"
        )
        ws_pub.open(QUrl(pub_url))
        ws_biz.open(QUrl(biz_url))

    def _on_ws_connected(self) -> None:
        self._ws_connected = True
        if self._ws is None or self._ws_sub_key is None:
            return
        _, inst_id, _ = self._ws_sub_key
        sub_msg = json.dumps(
            {
                "op": "subscribe",
                "args": [{"channel": "tickers", "instId": inst_id}],
            }
        )
        self._ws.sendTextMessage(sub_msg)

    def _on_ws_disconnected(self) -> None:
        self._ws_connected = False

    def _on_ws_biz_connected(self) -> None:
        self._ws_biz_connected = True
        if self._ws_biz is None or self._ws_sub_key is None:
            return
        _, inst_id, tf = self._ws_sub_key
        bar_str = TIMEFRAME_TO_BAR.get(tf, ("5m", 300_000))[0]
        sub_msg = json.dumps(
            {
                "op": "subscribe",
                "args": [{"channel": f"candle{bar_str}", "instId": inst_id}],
            }
        )
        self._ws_biz.sendTextMessage(sub_msg)

    def _on_ws_biz_disconnected(self) -> None:
        self._ws_biz_connected = False

    def _on_ws_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except Exception:  # noqa: BLE001
            return
        arg = msg.get("arg")
        data = msg.get("data")
        if not isinstance(arg, dict) or not data:
            return
        inst_id = str(arg.get("instId", "")).upper()
        if inst_id != self.cb_symbol.currentText().strip().upper():
            return
        ch = str(arg.get("channel", ""))
        row = data[0]
        if ch == "tickers" and isinstance(row, dict):
            last_f = float(row.get("last") or 0)
            open24 = float(row.get("open24h") or last_f)
            if last_f <= 0:
                return
            chg = ((last_f - open24) / open24 * 100.0) if open24 > 0 else 0.0
            vol_usdt = float(row.get("volCcy24h") or 0) * last_f
            self._update_price_banner(
                last_f,
                chg,
                high24=float(row.get("high24h") or last_f),
                low24=float(row.get("low24h") or last_f),
                vol_usdt=vol_usdt,
                source_tag="WS 实时",
            )
            roll_ts: int | None = None
            if self._current_tf == "1s" and self.chart._raw_bars:
                now_sec_ms = (int(time.time() * 1000) // 1000) * 1000
                if now_sec_ms >= self.chart._raw_bars[-1].end_ms:
                    roll_ts = now_sec_ms
            self.chart.apply_live_tick(last_f, bar_ts_ms=roll_ts, funding_rate=self._last_funding)
            self._update_quant_strip()
        elif ch.startswith("candle") and isinstance(row, list) and len(row) >= 6:
            expect_bar = TIMEFRAME_TO_BAR.get(self._current_tf, ("5m", 300_000))[0]
            if ch != f"candle{expect_bar}":
                return
            ts_ms = int(row[0])
            o_f, h_f, l_f, c_f = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            vol_f = float(row[6] if len(row) > 6 and row[6] else row[5])
            self.chart.apply_live_tick(
                c_f,
                bar_ts_ms=ts_ms,
                bar_open=o_f,
                bar_high=h_f,
                bar_low=l_f,
                bar_vol=vol_f,
                funding_rate=self._last_funding,
            )
            self._cached_bars = tuple(self.chart._raw_bars)
            self._update_quant_strip()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_forecast_candidate_controls()
        if not self._loaded_once:
            self._loaded_once = True
            self._load_market()
        else:
            cur_gid = GenerationManager().get_active_generation_id()
            if getattr(self, "_last_forecast_gen_id", "") and cur_gid != self._last_forecast_gen_id:
                self.on_generation_updated(cur_gid)
        if self.chk_realtime.isChecked():
            self._tick_timer.start()
            self._meta_timer.start()
            self._ensure_ws()

    def on_generation_updated(self, gen_id: str | None = None) -> None:
        """Immediately refresh K-line behavior forecast & smart-exit calibration when generation evolves."""
        self._last_forecast_gen_id = gen_id or GenerationManager().get_active_generation_id()
        self._sync_forecast_candidate_controls()
        if self.btn_forecast.isChecked() and self._loaded_once:
            self._trigger_quant_forecast()

    def hideEvent(self, event) -> None:
        self._tick_timer.stop()
        self._meta_timer.stop()
        self._close_ws()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._tick_timer.stop()
        self._meta_timer.stop()
        self._close_ws()
        for c in self._clients.values():
            c.close()
        self._clients.clear()
        super().closeEvent(event)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # ---- Row 1: Top Controls ----
        bar = QFrame()
        bar.setObjectName("TopBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 7, 10, 7)
        bl.setSpacing(8)

        self.cb_mode = QComboBox()
        self.cb_mode.addItem("模拟盘 (Demo)", "demo")
        self.cb_mode.addItem("实盘 (Live)", "live")
        self.cb_mode.currentIndexChanged.connect(lambda _i: self._on_symbol_or_tf_changed())
        bl.addWidget(self.cb_mode)

        self.cb_symbol = QComboBox()
        self.cb_symbol.setEditable(True)
        self.cb_symbol.setMinimumWidth(155)
        self.cb_symbol.addItems(
            [
                "BTC-USDT-SWAP",
                "ETH-USDT-SWAP",
                "SOL-USDT-SWAP",
                "DOGE-USDT-SWAP",
                "XRP-USDT-SWAP",
                "PEPE-USDT-SWAP",
                "BNB-USDT-SWAP",
                "SUI-USDT-SWAP",
                "AAVE-USDT-SWAP",
                "NEAR-USDT-SWAP",
            ]
        )
        self.cb_symbol.currentTextChanged.connect(lambda _t: self._on_symbol_or_tf_changed())
        bl.addWidget(self.cb_symbol)

        self.tf_group = QButtonGroup(self)
        self.tf_group.setExclusive(True)
        self.tf_buttons: dict[str, QPushButton] = {}
        for tf_key, tf_label in TIMEFRAMES:
            b = QPushButton(tf_label)
            b.setObjectName("TfBtn")
            b.setCheckable(True)
            if tf_key == self._current_tf:
                b.setChecked(True)
            b.clicked.connect(lambda checked=False, k=tf_key: self._select_timeframe(k))
            self.tf_group.addButton(b)
            self.tf_buttons[tf_key] = b
            bl.addWidget(b)

        bl.addStretch(1)

        self.chk_realtime = QCheckBox("● 实时推送")
        self.chk_realtime.setObjectName("LiveToggle")
        self.chk_realtime.setToolTip("直连欧易本机 WebSocket 实时行情（仅消耗本机网络与内存，不消耗 AI Token）")
        self.chk_realtime.setChecked(True)
        self.chk_realtime.toggled.connect(self._on_realtime_toggled)
        bl.addWidget(self.chk_realtime)

        self.btn_refresh = QPushButton("刷新行情")
        self.btn_refresh.clicked.connect(lambda: self._load_market(force=True))
        bl.addWidget(self.btn_refresh)
        root.addWidget(bar)

        # ---- Row 2: Exchange-Style Market Ticker + 「量化行为预测」 Toggle right next to 实时状态! ----
        ticker_bar = QFrame()
        ticker_bar.setObjectName("TickerBar")
        tl = QHBoxLayout(ticker_bar)
        tl.setContentsMargins(12, 7, 12, 7)
        tl.setSpacing(14)

        self.lbl_price = QLabel("—")
        self.lbl_price.setObjectName("PriceMain")
        tl.addWidget(self.lbl_price)
        self.lbl_ticker = self.lbl_price

        self.lbl_chg = QLabel("24h —")
        self.lbl_chg.setObjectName("SubVal")
        tl.addWidget(self.lbl_chg)

        self.kv_mark = self._kv_label("标记价格", "—")
        self.kv_high = self._kv_label("24h最高", "—")
        self.kv_low = self._kv_label("24h最低", "—")
        self.kv_vol = self._kv_label("24h成交额", "—")
        self.kv_fund = self._kv_label("资金费率", "—")
        self.kv_updated = self._kv_label("实时状态", "连接中...")
        for box, _ in (self.kv_mark, self.kv_high, self.kv_low, self.kv_vol, self.kv_fund, self.kv_updated):
            tl.addWidget(box)

        # ---- Right beside 实时状态: 量化行为预测 Toggle + Adjustable Top-K + Loading Spinner ----
        sep_fc = QFrame()
        sep_fc.setObjectName("TickerSep")
        sep_fc.setFixedSize(1, 26)
        tl.addWidget(sep_fc)

        self.btn_forecast = QPushButton("🔮 量化行为预测：关")
        self.btn_forecast.setObjectName("ForecastBtn")
        self.btn_forecast.setCheckable(True)
        self.btn_forecast.setToolTip(
            "开启后：基于当前币种动态选出的策略与支撑阻力，在 K 线右侧预测未来 18 根 K 线路径与波动上下轨"
        )
        self.btn_forecast.toggled.connect(self._on_forecast_toggled)
        tl.addWidget(self.btn_forecast)

        self.sp_forecast_k = QSpinBox()
        self.sp_forecast_k.setRange(0, 8)
        self.sp_forecast_k.setSpecialValueText("自动动态")
        self.sp_forecast_k.setValue(0)
        self.sp_forecast_k.setPrefix("择策 ")
        self.sp_forecast_k.setSuffix(" 个")
        self.sp_forecast_k.setFixedWidth(104)
        self.sp_forecast_k.valueChanged.connect(self._on_forecast_k_changed)
        tl.addWidget(
            explained(
                self.sp_forecast_k,
                "量化行为预测说明",
                "开启「量化行为预测」后，图表右侧紫色阴影区会画出未来 18 根 K 线的预计中心路径、置信度与上轨压力/下轨支撑区间。\n"
                "举例：当显示「偏多 ↑ · 目标 96,500 (+1.4%) · 置信 76%」且依据是缠论三买 + 趋势突破时，代表当前入选策略共识看多到 96,500 附近。",
            )
        )

        self.forecast_spinner = SpinnerWidget(ticker_bar, size=18, color="#a78bfa", line_width=2.4)
        self.forecast_spinner.setVisible(False)
        tl.addWidget(self.forecast_spinner)

        self.forecast_progress = QProgressBar()
        self.forecast_progress.setObjectName("ForecastProg")
        self.forecast_progress.setTextVisible(False)
        self.forecast_progress.setRange(0, 0)
        self.forecast_progress.setFixedWidth(74)
        self.forecast_progress.setVisible(False)
        tl.addWidget(self.forecast_progress)

        self.lbl_forecast_tag = QLabel("")
        self.lbl_forecast_tag.setObjectName("ForecastTag")
        tl.addWidget(self.lbl_forecast_tag)

        tl.addStretch(1)
        self._ticker_bar = ticker_bar
        root.addWidget(ticker_bar)

        # ---- Row 3: Quantitative Telemetry Strip ----
        quant_bar = QFrame()
        quant_bar.setObjectName("QuantBar")
        ql = QHBoxLayout(quant_bar)
        ql.setContentsMargins(10, 6, 10, 6)
        ql.setSpacing(8)

        ql.addWidget(QLabel("量化信息:"))
        ql.addWidget(
            InfoButton(
                "顶部量化实时指标条",
                "综合计算当前 K 线的行情分类 (TREND 趋势 / RANGE 震荡)、ATR 波幅、ADX 趋势强度、RSI 强弱与缠论买卖点。\n"
                "举例：ADX(14)=32 且 RSI=58 偏多，代表处于健康多头趋势且尚未严重超买。",
                quant_bar,
            )
        )
        self.q_regime = self._quant_chip("行情: —")
        self.q_bias = self._quant_chip("偏向: —")
        self.q_atr = self._quant_chip("ATR(14): —")
        self.q_adx = self._quant_chip("ADX(14): —")
        self.q_rsi = self._quant_chip("RSI(14): —")
        self.q_boll = self._quant_chip("BOLL宽: —")
        self.q_chan = self._quant_chip("缠论: —")
        self.q_sr = self._quant_chip("撑/压: —")
        for chip in (self.q_regime, self.q_bias, self.q_atr, self.q_adx, self.q_rsi, self.q_boll, self.q_chan, self.q_sr):
            ql.addWidget(chip)
        ql.addStretch(1)
        root.addWidget(quant_bar)

        # ---- Main Split (+ Right Collapsible Drawer for Manual Order) ----
        work_row = QHBoxLayout()
        work_row.setContentsMargins(0, 0, 0, 0)
        work_row.setSpacing(6)

        self.order_collapsed = False
        self._saved_order_split_sizes: list[int] = [860, 340]

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(8)
        split.setChildrenCollapsible(False)
        self.main_split = split
        left = QWidget()
        left.setMinimumWidth(540)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 4, 0)
        ll.setSpacing(8)

        self.chart_card = QFrame()
        self.chart_card.setObjectName("ChartCard")
        chart_lay = QVBoxLayout(self.chart_card)
        chart_lay.setContentsMargins(0, 0, 0, 0)
        chart_lay.setSpacing(0)
        self.chart = CandleChartWidget()
        chart_lay.addWidget(self.chart)
        attach_expand_button(
            self.chart,
            title="实时动态 K 线与量化行为预测",
            corner_inset=(96, 4),
            extra_widget=self._ticker_bar,
        )
        ll.addWidget(self.chart_card, 1)

        # ---- Checkable Indicator Bar ----
        ind_bar = QFrame()
        ind_bar.setObjectName("IndBar")
        iv = QVBoxLayout(ind_bar)
        iv.setContentsMargins(10, 6, 10, 6)
        iv.setSpacing(4)

        row_main = QHBoxLayout()
        row_main.setSpacing(6)
        lbl_m = QLabel("主图线:")
        lbl_m.setObjectName("SubKey")
        row_main.addWidget(lbl_m)
        self.main_ind_checks: dict[str, QCheckBox] = {}
        for key, label, default_on in MAIN_INDICATORS:
            chk = QCheckBox(label)
            chk.setObjectName("IndCheck")
            chk.setChecked(default_on)
            chk.toggled.connect(lambda checked, k=key: self.chart.set_main_indicator(k, checked))
            self.main_ind_checks[key] = chk
            row_main.addWidget(chk)
        row_main.addStretch(1)
        iv.addLayout(row_main)

        row_sub = QHBoxLayout()
        row_sub.setSpacing(6)
        lbl_s = QLabel("附图指标:")
        lbl_s.setObjectName("SubKey")
        row_sub.addWidget(lbl_s)
        self.sub_ind_checks: dict[str, QCheckBox] = {}
        for key, label, default_on in SUB_INDICATORS:
            chk = QCheckBox(label)
            chk.setObjectName("IndCheck")
            chk.setChecked(default_on)
            chk.toggled.connect(lambda checked, k=key: self.chart.set_sub_indicator(k, checked))
            self.sub_ind_checks[key] = chk
            row_sub.addWidget(chk)
        row_sub.addStretch(1)
        hint = QLabel("滚轮缩放 · 拖动平移 · 双击回最新")
        hint.setObjectName("SubKey")
        row_sub.addWidget(hint)
        iv.addLayout(row_sub)
        ll.addWidget(ind_bar)

        # ---- Official OKX Toolkit Bar ----
        g_kit = QGroupBox("OKX 官方 Agent Trade Kit 状态")
        lk = QHBoxLayout(g_kit)
        self.lbl_kit = QLabel("点击右侧检查本机 OKX CLI 与官方 Skills 状态")
        self.lbl_kit.setWordWrap(True)
        lk.addWidget(self.lbl_kit, 1)
        btn_kit = QPushButton("检查官方 CLI")
        btn_kit.clicked.connect(self._check_kit)
        lk.addWidget(btn_kit)
        btn_repo = QPushButton("官方仓库")
        btn_repo.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(OFFICIAL_URL)))
        lk.addWidget(btn_repo)
        attach_expand_button(g_kit, title="OKX 官方 Agent Trade Kit 状态")
        ll.addWidget(g_kit)
        split.addWidget(left)

        # ---- Right: Manual Order Ticket (drag divider right past threshold to collapse) ----
        g_order = QGroupBox("手动下单（与欧易 App 对齐 · 右拖边界可收起）")
        g_order.setMinimumWidth(330)
        self.right_order_container = g_order
        fo = QFormLayout(g_order)
        fo.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self._order_form = fo
        self.cb_side = QComboBox()
        self.cb_side.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_side.addItem("买入开多 (LONG)", "LONG")
        self.cb_side.addItem("卖出开空 (SHORT)", "SHORT")
        self.cb_side.currentIndexChanged.connect(self._update_smart_exit_preview)
        fo.addRow(
            "方向",
            explained(
                self.cb_side,
                "手动开仓方向",
                "买入开多 (LONG)：看涨做多；卖出开空 (SHORT)：看跌做空。\n"
                "举例：BTC 现价 60,000U 看涨时选「买入开多 (LONG)」。",
            ),
        )

        self.cb_mgn = QComboBox()
        self.cb_mgn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_mgn.addItem("逐仓 (Isolated)", "isolated")
        self.cb_mgn.addItem("全仓 (Cross)", "cross")
        fo.addRow(
            "保证金模式",
            explained(
                self.cb_mgn,
                "逐仓 vs 全仓",
                "逐仓将爆仓损失限制在当前仓位保证金内；全仓共用账户全部可用保证金。\n"
                "举例：新手手动单推荐选「逐仓 (Isolated)」隔离风险。",
            ),
        )

        self.cb_lev_mode = QComboBox()
        self.cb_lev_mode.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_lev_mode.addItem("智能动态杠杆 (不超过上限)", "dynamic")
        self.cb_lev_mode.addItem("固定杠杆 (严格按设定)", "fixed")
        self.cb_lev_mode.currentIndexChanged.connect(self._sync_order_lev_mode_ui)
        fo.addRow(
            "杠杆模式",
            explained(
                self.cb_lev_mode,
                "手动单：智能动态杠杆 vs 固定杠杆",
                "• 智能动态杠杆：下方倍数作为「最高杠杆上限」，下单前结合当前 ATR 波动率、行情状态与止损强平安全线自动选择 ≤ 上限的最佳倍数；\n"
                "• 固定杠杆：严格按下方倍数开单，不自动调整。",
            ),
        )

        self.lbl_lev_field = QLabel("最高杠杆上限")
        self.sp_lev = QSpinBox()
        self.sp_lev.setRange(1, 100)
        self.sp_lev.setValue(3)
        self.sp_lev.setSuffix(" x")
        self.sp_lev.valueChanged.connect(self._update_leverage_preview)
        fo.addRow(
            self.lbl_lev_field,
            explained(
                self.sp_lev,
                "手动下单杠杆倍数 / 上限",
                "动态模式下为最高允许杠杆上限；固定模式下为严格执行倍数。下单前自动向欧易同步设置该合约杠杆。\n"
                "举例：投入 50U 保证金配 5x 杠杆，实际控制约 250U 仓位。",
            ),
        )

        self.lbl_lev_preview = QLabel("智能杠杆预估：加载行情后自动测算")
        self.lbl_lev_preview.setObjectName("CardBody")
        self.lbl_lev_preview.setWordWrap(True)
        fo.addRow(self.lbl_lev_preview)

        self.cb_otype = QComboBox()
        self.cb_otype.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cb_otype.addItem("市价委托 (Market)", "market")
        self.cb_otype.addItem("限价委托 (Limit)", "limit")
        fo.addRow(
            "委托类型",
            explained(
                self.cb_otype,
                "市价 vs 限价委托",
                "市价按当前盘口立即成交；限价需在下方填目标价，行情达到后成交。\n"
                "举例：想等回调到 59,000 再买，选「限价委托」并在委托价格填入 59000。",
            ),
        )

        self.ed_price = QLineEdit()
        self.ed_price.setPlaceholderText("限价单填写委托价（市价留空）")
        fo.addRow("委托价格", self.ed_price)

        self.sp_qty = QDoubleSpinBox()
        self.sp_qty.setDecimals(4)
        self.sp_qty.setRange(0.0001, 1_000_000.0)
        self.sp_qty.setValue(0.01)
        fo.addRow(
            "委托张数 (sz)",
            explained(
                self.sp_qty,
                "合约委托张数 (sz)",
                "向欧易提交的合约张数；不同币种每张面值不同（如 BTC 永续通常 1 张 = 0.01 BTC）。\n"
                "举例：BTC 报 60,000U 时下 1 张 BTC-USDT-SWAP 约等于 600U 名义价值。",
            ),
        )

        self.chk_smart_exit = QCheckBox("启用智能止盈止损（自动测算SL/TP）")
        self.chk_smart_exit.setChecked(False)
        self.chk_smart_exit.toggled.connect(self._sync_order_exit_mode_ui)
        fo.addRow(
            "止盈止损模式",
            explained(
                self.chk_smart_exit,
                "手动单接入智能止盈止损",
                "勾选后系统自动按当前 5m 波动与支撑压力位测算止损/止盈，并在成交后接管移动保本 (+0.8R) 与追踪止盈 (+1.1R)。\n"
                "举例：开多后价格顺利上涨 +0.8R，后台引擎会自动帮你把止损推到保本位之上。",
            ),
        )

        self.lbl_smart_exit_preview = QLabel(
            "智能止盈止损：下单时将按 5m 行情自动测算自适应 SL/TP，并接入保本锁与 ATR 追踪。"
        )
        self.lbl_smart_exit_preview.setObjectName("CardBody")
        self.lbl_smart_exit_preview.setWordWrap(True)
        fo.addRow(self.lbl_smart_exit_preview)

        self.ed_sl = QLineEdit()
        self.ed_sl.setPlaceholderText("可选：填止损价（留空按下方%）")
        self._row_ed_sl = explained(
            self.ed_sl,
            "手动止损价 (SL)",
            "直接填入绝对触发价；留空则会按下方「手动止损 %」自动换算。\n"
            "举例：60,000U 开多，填 59,100 即跌破该价自动市价止损。",
        )
        fo.addRow("止损价 (SL)", self._row_ed_sl)

        self.ed_tp = QLineEdit()
        self.ed_tp.setPlaceholderText("可选：填止盈价（留空按下方%）")
        self._row_ed_tp = explained(
            self.ed_tp,
            "手动止盈价 (TP)",
            "直接填入绝对止盈目标价；留空则会按下方「手动止盈 %」自动换算。\n"
            "举例：60,000U 开多，填 62,000 即涨到该价自动平仓落袋。",
        )
        fo.addRow("止盈价 (TP)", self._row_ed_tp)

        self.sp_manual_sl_pct = QDoubleSpinBox()
        self.sp_manual_sl_pct.setRange(0.0, 50.0)
        self.sp_manual_sl_pct.setDecimals(2)
        self.sp_manual_sl_pct.setSingleStep(0.25)
        self.sp_manual_sl_pct.setValue(0.0)
        self.sp_manual_sl_pct.setSuffix(" %")
        self.sp_manual_sl_pct.setSpecialValueText("不按%计算")
        self.sp_manual_sl_pct.valueChanged.connect(self._update_smart_exit_preview)
        self._row_sl_pct = explained(
            self.sp_manual_sl_pct,
            "按百分比计算止损 (%)",
            "当上方止损价留空时，按当前最新价偏离该百分比自动生成止损单。\n"
            "举例：现价 2000U 开多设 1.50%，自动挂 2000 × (1 - 1.5%) = 1970U 止损。",
        )
        fo.addRow("手动止损 %", self._row_sl_pct)

        self.sp_manual_tp_pct = QDoubleSpinBox()
        self.sp_manual_tp_pct.setRange(0.0, 200.0)
        self.sp_manual_tp_pct.setDecimals(2)
        self.sp_manual_tp_pct.setSingleStep(0.50)
        self.sp_manual_tp_pct.setValue(0.0)
        self.sp_manual_tp_pct.setSuffix(" %")
        self.sp_manual_tp_pct.setSpecialValueText("不按%计算")
        self.sp_manual_tp_pct.valueChanged.connect(self._update_smart_exit_preview)
        self._row_tp_pct = explained(
            self.sp_manual_tp_pct,
            "按百分比计算止盈 (%)",
            "当上方止盈价留空时，按当前最新价偏离该百分比自动生成止盈单。\n"
            "举例：现价 2000U 开多设 3.00%，自动挂 2000 × (1 + 3%) = 2060U 止盈。",
        )
        fo.addRow("手动止盈 %", self._row_tp_pct)

        self.btn_submit = QPushButton("提交订单到欧易")
        self.btn_submit.setObjectName("StartBtn")
        self.btn_submit.clicked.connect(self._submit_order)
        fo.addRow(self.btn_submit)

        self.lbl_order_status = QLabel("就绪 · 下单后可在「自动交易」页实时查看持仓和委托")
        self.lbl_order_status.setWordWrap(True)
        fo.addRow(self.lbl_order_status)

        attach_expand_button(g_order, title="手动下单（与欧易 App 对齐）")
        self._sync_order_lev_mode_ui()
        self._sync_order_exit_mode_ui()
        split.addWidget(g_order)
        split.setSizes([860, 340])

        # Collapsed right-edge vertical restore handle
        self.collapsed_order_strip = QFrame()
        self.collapsed_order_strip.setObjectName("CollapsedConfigStrip")
        self.collapsed_order_strip.setFixedWidth(34)
        strip_lay = QVBoxLayout(self.collapsed_order_strip)
        strip_lay.setContentsMargins(2, 10, 2, 10)
        strip_lay.setSpacing(6)
        self.btn_expand_order = QToolButton()
        self.btn_expand_order.setObjectName("CollapsedConfigExpandBtn")
        self.btn_expand_order.setText("◀\n展\n开\n下\n单")
        self.btn_expand_order.setToolTip("点击或向左拖出可展开右侧手动下单面板")
        self.btn_expand_order.clicked.connect(lambda: self.toggle_order_panel(False))
        strip_lay.addWidget(self.btn_expand_order)
        strip_lay.addStretch(1)
        self.collapsed_order_strip.setVisible(False)

        install_splitter_drag_collapse(
            split,
            side="right",
            threshold_px=280,
            on_collapse=lambda: self.toggle_order_panel(True),
            collapsed_strip=self.collapsed_order_strip,
            on_expand=lambda: self.toggle_order_panel(False),
        )
        work_row.addWidget(split, 1)
        work_row.addWidget(self.collapsed_order_strip)
        root.addLayout(work_row, 1)

    def toggle_order_panel(self, collapsed: bool | None = None) -> None:
        """Collapse or expand the right manual-order panel into a right-edge handle."""
        target = (not self.order_collapsed) if collapsed is None else bool(collapsed)
        if target and not self.order_collapsed:
            sizes = self.main_split.sizes()
            if len(sizes) >= 2 and sizes[1] > 0:
                self._saved_order_split_sizes = sizes
        self.order_collapsed = target
        self.right_order_container.setVisible(not target)
        self.collapsed_order_strip.setVisible(target)
        if not target and self._saved_order_split_sizes:
            self.main_split.setSizes(self._saved_order_split_sizes)

    @staticmethod
    def _kv_label(title: str, initial: str) -> tuple[QWidget, QLabel]:
        w = QWidget()
        w.setObjectName("KvBox")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(1)
        k = QLabel(title)
        k.setObjectName("SubKey")
        v = QLabel(initial)
        v.setObjectName("SubVal")
        lay.addWidget(k)
        lay.addWidget(v)
        return w, v

    @staticmethod
    def _quant_chip(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("QuantChip")
        return lbl

    # ---------- Candidate Pool & Quant Behavior Forecast ----------

    def _candidate_info(self, inst_id: str) -> tuple[bool, int, tuple[str, ...] | None]:
        sym = inst_id.strip().upper()
        engine = self._engine_provider() if self._engine_provider else None
        if engine is not None:
            universe = {s.upper() for s in engine.candidate_universe()}
            preselected = engine.selected_strategy_ids(sym)
            settings_k = engine.settings.adaptive_top_k
        else:
            try:
                settings = TraderSettings.load(self.settings_path)
            except Exception:  # noqa: BLE001
                settings = TraderSettings()
            universe = {s.upper() for s in settings.fixed_symbols}
            preselected = None
            settings_k = settings.adaptive_top_k
        in_pool = sym in universe
        return in_pool, settings_k, preselected

    def _sync_forecast_candidate_controls(self) -> None:
        inst_id = self.cb_symbol.currentText().strip().upper()
        in_pool, settings_k, _ = self._candidate_info(inst_id)
        k_label = "自动动态" if settings_k <= 0 else f"Top-{settings_k}"
        if in_pool:
            self.sp_forecast_k.blockSignals(True)
            self.sp_forecast_k.setValue(max(0, min(8, settings_k)))
            self.sp_forecast_k.blockSignals(False)
            self.sp_forecast_k.setEnabled(False)
            self.sp_forecast_k.setToolTip(f"当前币已在候选池中，已自动与模拟设置同步（{k_label}）")
            if self.btn_forecast.isChecked() and self.chart.forecast is None:
                self.lbl_forecast_tag.setText(f"候选币 · 同步 {k_label}")
        else:
            self.sp_forecast_k.setEnabled(True)
            self.sp_forecast_k.setToolTip("当前币未在候选池，可自由调节智能择策数量（0=自动动态，1~8=固定Top-K）")
            cur_k = self.sp_forecast_k.value()
            cur_lbl = "自动动态" if cur_k <= 0 else f"Top-{cur_k}"
            if self.btn_forecast.isChecked() and self.chart.forecast is None:
                self.lbl_forecast_tag.setText(f"非候选币 · 现场择策 {cur_lbl}")

    def _on_forecast_toggled(self, checked: bool) -> None:
        self.btn_forecast.setText("🔮 量化行为预测：开" if checked else "🔮 量化行为预测：关")
        self._sync_forecast_candidate_controls()
        if not checked:
            self.forecast_spinner.stop()
            self.forecast_progress.setVisible(False)
            self.lbl_forecast_tag.setText("")
            self.chart.set_forecast(None, enabled=False)
            return
        self._trigger_quant_forecast()

    def _on_forecast_k_changed(self, _val: int) -> None:
        if self.btn_forecast.isChecked():
            self._trigger_quant_forecast()

    def _trigger_quant_forecast(self) -> None:
        if not self.btn_forecast.isChecked():
            return
        inst_id = self.cb_symbol.currentText().strip().upper()
        if not inst_id:
            return
        in_pool, settings_k, preselected = self._candidate_info(inst_id)
        use_k = settings_k if in_pool else self.sp_forecast_k.value()
        bars_snapshot = tuple(self.chart._raw_bars) if self.chart._raw_bars else self._cached_bars
        mode = self.cb_mode.currentData() or "demo"
        tf = self._current_tf
        fr = self._last_funding

        self._forecast_seq += 1
        seq = self._forecast_seq
        self.forecast_spinner.start()
        self.forecast_progress.setVisible(True)
        k_desc = "自动动态" if use_k <= 0 else f"Top-{use_k}"
        self.lbl_forecast_tag.setText(
            f"正在分析{'候选币' if in_pool else '非候选币'} ({k_desc})..."
        )

        def task():
            use_bars = bars_snapshot
            if len(use_bars) < 120:
                c = self._get_client(mode)
                use_bars = c.fetch_live_bars(inst_id, tf, limit=200)
            active_gen = GenerationManager().get_generation()
            try:
                tcfg = TraderSettings.load(self.settings_path)
            except Exception:  # noqa: BLE001
                tcfg = TraderSettings()
            mode_spec = get_trading_mode(tcfg.trading_mode)
            eff_gen = apply_mode_to_generation(active_gen, mode_spec.mode_id)
            fc = build_quant_forecast(
                inst_id,
                use_bars,
                funding_rate=fr,
                top_k=use_k,
                in_candidate_pool=in_pool,
                preselected_ids=preselected,
                horizon_bars=mode_spec.forecast_horizon_bars,
                generation=eff_gen,
            )
            return {"seq": seq, "forecast": fc}

        self._run_bg("forecast", task)

    # ---------- Market Data & Real-Time Polling ----------

    def _select_timeframe(self, tf_key: str) -> None:
        if tf_key not in TIMEFRAME_TO_BAR:
            return
        self._current_tf = tf_key
        self.chart.right_offset = 0
        self._on_symbol_or_tf_changed()

    def _on_symbol_or_tf_changed(self) -> None:
        sym = self.cb_symbol.currentText().strip().upper()
        if not sym or "-" not in sym:
            return
        self.chart.right_offset = 0
        self.chart.set_forecast(None, enabled=self.btn_forecast.isChecked())
        self._sync_forecast_candidate_controls()
        self._load_market(force=True)
        if self.chk_realtime.isChecked() and self.isVisible():
            self._ensure_ws()

    def _on_realtime_toggled(self, checked: bool) -> None:
        if checked and self.isVisible():
            self._tick_timer.start()
            self._meta_timer.start()
            self._ensure_ws()
            self._poll_fast_tick()
        else:
            self._tick_timer.stop()
            self._meta_timer.stop()
            self._close_ws()
            self.kv_updated[1].setText("已暂停")
            self.kv_updated[1].setStyleSheet("color: #9ea4ad;")

    def _poll_fast_tick(self) -> None:
        if not self.isVisible() or not self.chk_realtime.isChecked():
            return
        if self._ws_connected and self._ws_biz_connected:
            # Both public tickers and business candle streams are live; skip REST fallback
            return
        if self._fetching_tick or self._fetching_market or not self.chart._raw_bars:
            return
        inst_id = self.cb_symbol.currentText().strip().upper()
        mode = self.cb_mode.currentData() or "demo"
        tf = self._current_tf
        if not inst_id:
            return
        self._fetching_tick = True

        def task():
            c = self._get_client(mode)
            tk = c.fetch_ticker(inst_id)
            latest_bars = c.fetch_live_bars(inst_id, tf, limit=2)
            return {"inst_id": inst_id, "ticker": tk, "latest": latest_bars}

        self._run_bg("fast_tick", task)

    def _poll_metadata(self) -> None:
        if not self.isVisible() or not self.chk_realtime.isChecked():
            return
        if not (self._ws_connected or self._ws_biz_connected):
            return
        self._load_market(silent=True)

    def _run_bg(self, tag: str, fn) -> None:
        QThreadPool.globalInstance().start(_Job(tag, fn, self._sig))

    def _load_market(self, *, silent: bool = False, force: bool = False) -> None:
        if self._fetching_market and not force:
            return
        inst_id = self.cb_symbol.currentText().strip().upper()
        if not inst_id:
            return
        tf = self._current_tf
        mode = self.cb_mode.currentData() or "demo"
        self._fetching_market = True
        self._fetch_seq += 1
        seq = self._fetch_seq
        if not silent:
            self.btn_refresh.setEnabled(False)
            self.kv_updated[1].setText("同步中...")

        def task():
            c = self._get_client(mode)
            tk = c.fetch_ticker(inst_id)
            fr = c.fetch_funding_rate(inst_id)
            try:
                mark_px = c.fetch_mark_price(inst_id)
            except Exception:  # noqa: BLE001
                mark_px = tk["last"]
            bars = c.fetch_live_bars(inst_id, tf, limit=180)
            pos_lines: list[dict[str, Any]] = []
            if c.has_credentials():
                try:
                    positions = c.fetch_positions(inst_id)
                    for pos in positions:
                        side_cn = "多仓均价" if pos["side"] == "LONG" else "空仓均价"
                        pos_lines.append({"label": side_cn, "price": float(pos["avgPx"]), "color": "#38bdf8"})
                    algos = c.fetch_algo_orders(inst_id)
                    for a in algos:
                        if a.get("tpTriggerPx"):
                            pos_lines.append({"label": "止盈 TP", "price": float(a["tpTriggerPx"]), "color": "#3bd198"})
                        if a.get("slTriggerPx"):
                            pos_lines.append({"label": "止损 SL", "price": float(a["slTriggerPx"]), "color": "#f06565"})
                except Exception:  # noqa: BLE001
                    pass
            return {
                "seq": seq,
                "silent": silent,
                "inst_id": inst_id,
                "tf": tf,
                "ticker": tk,
                "mark": mark_px,
                "funding": fr,
                "bars": bars,
                "pos_lines": pos_lines,
            }

        self._run_bg("market", task)

    def _check_kit(self) -> None:
        self._run_bg("kit", local_status)

    def _sync_order_exit_mode_ui(self, *_args: object) -> None:
        use_smart = self.chk_smart_exit.isChecked()
        self._order_form.setRowVisible(self.lbl_smart_exit_preview, use_smart)
        for row_w, w in (
            (self._row_ed_sl, self.ed_sl),
            (self._row_ed_tp, self.ed_tp),
            (self._row_sl_pct, self.sp_manual_sl_pct),
            (self._row_tp_pct, self.sp_manual_tp_pct),
        ):
            self._order_form.setRowVisible(row_w, not use_smart)
            w.setEnabled(not use_smart)
        self._update_smart_exit_preview()

    def _update_smart_exit_preview(self, *_args: object) -> None:
        side = str(self.cb_side.currentData() or "LONG")
        ref = self._last_price_val
        if not self.chk_smart_exit.isChecked():
            sl_pct = float(self.sp_manual_sl_pct.value())
            tp_pct = float(self.sp_manual_tp_pct.value())
            dir_f = 1.0 if side == "LONG" else -1.0
            if ref is not None and ref > 0 and sl_pct > 0:
                est_sl = ref * (1.0 - dir_f * sl_pct / 100.0)
                self.ed_sl.setPlaceholderText(f"按 {sl_pct:.2f}% 约 {_fmt_price(est_sl)}")
            else:
                self.ed_sl.setPlaceholderText("可选：填止损价（留空按下方%）")
            if ref is not None and ref > 0 and tp_pct > 0:
                est_tp = ref * (1.0 + dir_f * tp_pct / 100.0)
                self.ed_tp.setPlaceholderText(f"按 {tp_pct:.2f}% 约 {_fmt_price(est_tp)}")
            else:
                self.ed_tp.setPlaceholderText("可选：填止盈价（留空按下方%）")
            return

        bars_5m = self._cached_bars if len(self._cached_bars) >= 40 else tuple(self.chart._raw_bars)
        tf_now = self._current_tf or self.chart.timeframe
        ref_f = (
            float(ref)
            if (ref is not None and ref > 0)
            else (float(bars_5m[-1].close) if bars_5m else 0.0)
        )
        if tf_now != "5m" or len(bars_5m) < 40 or ref_f <= 0:
            self.lbl_smart_exit_preview.setText(
                "智能止盈止损：下单时将按 5m 行情自动测算自适应 SL/TP，并接入保本锁与 ATR 追踪。"
            )
            return

        inst_id = self.cb_symbol.currentText().strip().upper() or "BTC-USDT-SWAP"
        if ref_f >= 1000:
            tick = Decimal("0.1")
        elif ref_f >= 10:
            tick = Decimal("0.001")
        elif ref_f >= 0.5:
            tick = Decimal("0.0001")
        else:
            tick = Decimal("0.000001")
        spec = InstrumentSpec(
            inst_id=inst_id,
            ct_val=Decimal("1"),
            ct_mult=Decimal("1"),
            lot_sz=Decimal("0.01"),
            min_sz=Decimal("0.01"),
            tick_sz=tick,
        )
        try:
            cfg = TraderSettings.load(self.settings_path)
        except Exception:  # noqa: BLE001
            cfg = TraderSettings()
        try:
            cal = estimate_smart_exit_for_manual_order(
                inst_id=inst_id,
                side=side,
                entry_price=Decimal(f"{ref_f:.8f}"),
                bars_5m=bars_5m,
                spec=spec,
                settings=cfg,
                funding_rate=self._last_funding,
            )
            self.lbl_smart_exit_preview.setText(
                f"智能测算参考 ({side})：止损 SL≈{_fmt_price(float(cal.stop_price))} · "
                f"止盈 TP≈{_fmt_price(float(cal.take_profit_price))} ({cal.target_r}R)\n"
                f"{cal.reason}"
            )
        except Exception:  # noqa: BLE001
            self.lbl_smart_exit_preview.setText(
                "智能止盈止损：下单时将按 5m 行情自动测算自适应 SL/TP，并接入保本锁与 ATR 追踪。"
            )
        self._update_leverage_preview()

    def _sync_order_lev_mode_ui(self) -> None:
        is_dyn = (self.cb_lev_mode.currentData() or "dynamic") == "dynamic"
        self.lbl_lev_field.setText("最高杠杆上限" if is_dyn else "固定杠杆倍数")
        self.lbl_lev_preview.setVisible(is_dyn)
        self._update_leverage_preview()

    def _update_leverage_preview(self) -> None:
        if not hasattr(self, "lbl_lev_preview"):
            return
        lev_mode = str(self.cb_lev_mode.currentData() or "dynamic")
        max_lev = int(self.sp_lev.value())
        if lev_mode == "fixed":
            self.lbl_lev_preview.setText(f"固定杠杆：严格按 {max_lev}x 下单")
            return
        ind = self.chart.indicators
        inst_id = self.cb_symbol.currentText().strip().upper()
        ref_f = self._last_price_val or (self.chart.bars[-1][3] if self.chart.bars else 0.0)
        if ind is None or ref_f <= 0:
            self.lbl_lev_preview.setText(f"智能动态杠杆：最高 ≤ {max_lev}x（加载行情后显示推荐倍数）")
            return
        s = ind.summary
        stop_f: float | None = None
        try:
            if self.ed_sl.text().strip():
                stop_f = float(self.ed_sl.text().strip())
            elif float(self.sp_manual_sl_pct.value()) > 0:
                dir_f = 1.0 if self.cb_side.currentData() == "LONG" else -1.0
                stop_f = ref_f * (1.0 - dir_f * float(self.sp_manual_sl_pct.value()) / 100.0)
        except Exception:  # noqa: BLE001
            stop_f = None
        sym_bin = inst_id.replace("-USDT-SWAP", "USDT").replace("-", "")
        tier = "TIER1_MAINSTREAM" if sym_bin in TIER1_MAINSTREAM_SYMBOLS else "TIER2_ACTIVE_PERP"
        try:
            gen = GenerationManager().get_generation()
        except Exception:  # noqa: BLE001
            gen = None
        ldec = compute_smart_leverage(
            max_leverage=max_lev,
            leverage_mode="dynamic",
            entry_price=ref_f,
            stop_price=stop_f,
            atr_pct=float(s.atr_pct),
            regime=s.regime,
            confidence=0.65,
            tier=tier,
            margin_mode=str(self.cb_mgn.currentData() or "isolated"),
            generation=gen,
        )
        self.lbl_lev_preview.setText(f"智能推荐：{ldec.reason_cn}")

    def _submit_order(self) -> None:
        mode = self.cb_mode.currentData()
        inst_id = self.cb_symbol.currentText().strip().upper()
        side = self.cb_side.currentData()
        mgn = self.cb_mgn.currentData()
        lev_mode = str(self.cb_lev_mode.currentData() or "dynamic")
        max_lev = int(self.sp_lev.value())
        otype = self.cb_otype.currentData()
        qty = Decimal(str(self.sp_qty.value()))
        try:
            px = Decimal(self.ed_price.text().strip()) if self.ed_price.text().strip() else None
            sl = Decimal(self.ed_sl.text().strip()) if self.ed_sl.text().strip() else None
            tp = Decimal(self.ed_tp.text().strip()) if self.ed_tp.text().strip() else None
        except Exception:  # noqa: BLE001
            show_notice(self, "参数错误", "委托价、止损价或止盈价必须为有效数字。", tone="danger")
            return

        use_smart = self.chk_smart_exit.isChecked()
        manual_sl_pct = float(self.sp_manual_sl_pct.value())
        manual_tp_pct = float(self.sp_manual_tp_pct.value())

        if mode == "live":
            exit_hint = "智能止盈止损" if use_smart else "手动止盈止损"
            lev_hint = f"智能动态≤{max_lev}x" if lev_mode == "dynamic" else f"固定{max_lev}x"
            if not ask_confirm(
                self,
                "实盘下单确认",
                f"确认在【实盘真实账户】提交订单？\n{inst_id}  {side}  {qty} 张  {lev_hint}  {mgn}  ({exit_hint})",
                confirm_text="确认实盘下单",
                cancel_text="取消",
                tone="danger",
                danger_confirm=True,
            ):
                return

        self.btn_submit.setEnabled(False)
        self.lbl_order_status.setText("正在提交订单...")

        def task():
            c = self._get_client(mode)
            summary = c.test_connection()
            if not summary.connected:
                raise RuntimeError(summary.error)
            spec = c.get_spec(inst_id)
            eff_sl = sl
            eff_tp = tp
            smart_reason = ""
            trail_atr_mult = 1.0
            ref_px: Decimal | None = None
            bars_5m: tuple[Bar, ...] = ()

            if use_smart:
                ref_px = px if (otype == "limit" and px is not None and px > 0) else c.fetch_mark_price(inst_id)
                bars_5m = c.fetch_closed_bars(inst_id, "5m", 240)
                try:
                    fr = float(c.fetch_funding_rate(inst_id))
                except Exception:  # noqa: BLE001
                    fr = 0.0
                try:
                    cfg = TraderSettings.load(self.settings_path)
                except Exception:  # noqa: BLE001
                    cfg = TraderSettings()
                try:
                    eff_gen = apply_mode_to_generation(GenerationManager().get_generation(), cfg.trading_mode)
                except Exception:  # noqa: BLE001
                    eff_gen = None
                cal = estimate_smart_exit_for_manual_order(
                    inst_id=inst_id,
                    side=side,
                    entry_price=ref_px,
                    bars_5m=bars_5m,
                    spec=spec,
                    settings=cfg,
                    funding_rate=fr,
                    generation=eff_gen,
                )
                eff_sl = cal.stop_price
                eff_tp = cal.take_profit_price
                trail_atr_mult = cal.trail_atr_mult
                smart_reason = cal.reason
            elif (eff_sl is None and manual_sl_pct > 0) or (eff_tp is None and manual_tp_pct > 0):
                ref_px = px if (otype == "limit" and px is not None and px > 0) else c.fetch_mark_price(inst_id)
                dir_d = Decimal("1") if side == "LONG" else Decimal("-1")
                if eff_sl is None and manual_sl_pct > 0:
                    eff_sl = spec.round_price(ref_px * (Decimal("1") - dir_d * Decimal(str(manual_sl_pct)) / Decimal("100")))
                if eff_tp is None and manual_tp_pct > 0:
                    eff_tp = spec.round_price(ref_px * (Decimal("1") + dir_d * Decimal(str(manual_tp_pct)) / Decimal("100")))

            eff_lev = max_lev
            lev_reason = f"固定杠杆 {max_lev}x"
            if lev_mode == "dynamic":
                if ref_px is None or ref_px <= 0:
                    ref_px = px if (otype == "limit" and px is not None and px > 0) else c.fetch_mark_price(inst_id)
                if not bars_5m:
                    bars_5m = self._cached_bars if (self._cached_bars and len(self._cached_bars) >= 40) else c.fetch_closed_bars(inst_id, "5m", 120)
                atr_pct_val = 0.45
                reg_val = "TRANSITION"
                if len(bars_5m) >= 30:
                    prof = profile_coin(MarketContext.from_bars(inst_id, bars_5m))
                    atr_pct_val = float(prof.atr_pct)
                    reg_val = prof.primary_regime
                sym_bin = inst_id.replace("-USDT-SWAP", "USDT").replace("-", "")
                coin_tier = "TIER1_MAINSTREAM" if sym_bin in TIER1_MAINSTREAM_SYMBOLS else "TIER2_ACTIVE_PERP"
                try:
                    gen = GenerationManager().get_generation()
                except Exception:  # noqa: BLE001
                    gen = None
                ldec = compute_smart_leverage(
                    max_leverage=max_lev,
                    leverage_mode="dynamic",
                    entry_price=float(ref_px or 0),
                    stop_price=float(eff_sl) if eff_sl is not None else None,
                    atr_pct=atr_pct_val,
                    regime=reg_val,
                    confidence=0.65,
                    tier=coin_tier,
                    margin_mode=mgn,
                    generation=gen,
                )
                eff_lev = ldec.leverage
                lev_reason = ldec.reason_cn

            pos_side = c.resolve_pos_side(side, "auto")
            c.set_leverage(inst_id, eff_lev, margin_mode=mgn, pos_side=pos_side)
            placed = c.place_order(
                inst_id=inst_id,
                side=side,
                qty=qty,
                order_type=otype,
                price=px,
                margin_mode=mgn,
                pos_mode="auto",
                stop_loss=eff_sl,
                take_profit=eff_tp,
            )

            if (use_smart or lev_mode == "dynamic") and self._engine_provider is not None:
                try:
                    engine = self._engine_provider()
                    if engine is not None and getattr(engine.settings, "mode", None) == mode:
                        now_ms = int(time.time() * 1000)
                        entry_p = ref_px or Decimal("0")
                        engine.store.create_trade(
                            ManagedTrade(
                                id=0,
                                mode=mode,
                                inst_id=inst_id,
                                side=side,
                                pos_side=pos_side,
                                margin_mode=mgn,
                                leverage=eff_lev,
                                strategy_id="MANUAL_SMART_EXIT" if use_smart else "MANUAL_ORDER",
                                status="OPEN" if otype == "market" else "PENDING_ENTRY",
                                entry_ord_id=str(placed.get("ordId", "")),
                                qty=qty,
                                entry_price=entry_p,
                                stop_price=eff_sl,
                                take_profit_price=eff_tp,
                                opened_ms=now_ms,
                                valid_until_ms=now_ms + 3_600_000,
                                hold_ms=0,
                                stagnation_ms=None,
                                stagnation_min_r=None,
                                signal_exit=None,
                                peak_price=entry_p,
                                trail_atr_mult=trail_atr_mult,
                                exit_mode="SMART_ADAPTIVE" if use_smart else "MANUAL_ORDER",
                                leverage_mode=lev_mode,
                                max_leverage=max_lev,
                            )
                        )
                except Exception:  # noqa: BLE001
                    pass

            return placed | {
                "smart_exit": use_smart,
                "sl": str(eff_sl) if eff_sl is not None else "",
                "tp": str(eff_tp) if eff_tp is not None else "",
                "smart_reason": smart_reason,
                "leverage_mode": lev_mode,
                "used_leverage": eff_lev,
                "max_leverage": max_lev,
                "leverage_reason": lev_reason,
            }

        self._run_bg("order", task)

    def _clear_price_flash(self) -> None:
        col = "#3bd198" if self.lbl_chg.text().startswith("+") else "#f06565"
        self.lbl_price.setStyleSheet(f"color: {col}; background: transparent;")

    def _update_price_banner(
        self,
        last_f: float,
        chg: float,
        *,
        high24: float | None = None,
        low24: float | None = None,
        vol_usdt: float | None = None,
        source_tag: str = "实时",
    ) -> None:
        col = "#3bd198" if chg >= 0 else "#f06565"
        bg = "transparent"
        if self._last_price_val is not None and last_f != self._last_price_val:
            bg = "rgba(59, 209, 152, 0.22)" if last_f > self._last_price_val else "rgba(240, 101, 101, 0.22)"
            self._flash_reset_timer.start(260)
        self._last_price_val = last_f

        self.lbl_price.setText(_fmt_price(last_f))
        self.lbl_price.setStyleSheet(f"color: {col}; background: {bg};")
        self.lbl_chg.setText(f"{chg:+.2f}%")
        self.lbl_chg.setStyleSheet(f"color: {col}; font-size: 13px; font-weight: 700;")
        if high24 is not None:
            self.kv_high[1].setText(_fmt_price(high24))
        if low24 is not None:
            self.kv_low[1].setText(_fmt_price(low24))
        if vol_usdt is not None:
            self.kv_vol[1].setText(f"{_fmt_vol(vol_usdt)} USDT")
        self.kv_updated[1].setText(f"● {source_tag} {datetime.now().strftime('%H:%M:%S')}")
        self.kv_updated[1].setStyleSheet("color: #3bd198;")

    def _update_quant_strip(self, *, force: bool = False) -> None:
        now_m = time.monotonic()
        if not force and (now_m - self._last_quant_strip_ts) < 0.4:
            return
        self._last_quant_strip_ts = now_m
        ind = self.chart.indicators
        if ind is None:
            return
        s = ind.summary
        self.q_regime.setText(f"行情: {fmt_regime(s.regime)}")
        light = is_light_theme()
        neutral_col = get_theme_tokens()["text"]
        up_col = "#059669" if light else "#3bd198"
        dn_col = "#DC2626" if light else "#f06565"
        bias_col = up_col if "多" in s.trend_bias else (dn_col if "空" in s.trend_bias else neutral_col)
        self.q_bias.setText(f"偏向: {s.trend_bias}")
        self.q_bias.setStyleSheet(f"color: {bias_col};")
        self.q_atr.setText(f"ATR(14): {_fmt_price(s.atr14)} ({s.atr_pct:.2f}%)")
        self.q_adx.setText(f"ADX(14): {s.adx14:.1f}")
        rsi_tag = "超买" if s.rsi14 >= 70 else ("超卖" if s.rsi14 <= 30 else "中性")
        self.q_rsi.setText(f"RSI(14): {s.rsi14:.1f} ({rsi_tag})")
        self.q_boll.setText(f"BOLL宽: {s.boll_width_pct:.2f}%")
        self.q_chan.setText(f"缠论: {s.chan_text}")
        sup_s = _fmt_price(s.nearest_support) if s.nearest_support is not None else "—"
        res_s = _fmt_price(s.nearest_resistance) if s.nearest_resistance is not None else "—"
        self.q_sr.setText(f"撑 {sup_s} / 压 {res_s}")

    def _on_done(self, tag: str, res: object) -> None:
        if tag == "market" and isinstance(res, dict):
            self._fetching_market = False
            self.btn_refresh.setEnabled(True)
            if res.get("seq", 0) < self._fetch_seq:
                return
            tk = res["ticker"]
            last_f = float(tk["last"])
            mark_f = float(res["mark"])
            chg = float(tk["change_pct"])
            self._last_funding = float(res["funding"])
            fr_pct = self._last_funding * 100.0
            vol_usdt = float(tk["volCcy24h"]) * last_f

            self._update_price_banner(
                last_f,
                chg,
                high24=float(tk["high24h"]),
                low24=float(tk["low24h"]),
                vol_usdt=vol_usdt,
                source_tag="WS 实时" if (self._ws_connected or self._ws_biz_connected) else "实时",
            )
            self.kv_mark[1].setText(_fmt_price(mark_f))
            self.kv_fund[1].setText(f"{fr_pct:+.4f}%")

            rest_bars = tuple(res["bars"])
            keep_ws_1s = (
                bool(res.get("silent"))
                and res.get("tf") == "1s"
                and self._ws_biz_connected
                and self.chart.inst_id == res["inst_id"]
                and self.chart.timeframe == "1s"
                and bool(self.chart._raw_bars)
                and bool(rest_bars)
                and rest_bars[-1].end_ms < self.chart._raw_bars[-1].end_ms
            )
            if keep_ws_1s:
                self.chart.mark_price = mark_f
                self.chart.position_lines = res.get("pos_lines", [])
                self.chart.update()
            else:
                self._cached_bars = rest_bars
                self.chart.set_data(
                    res["inst_id"],
                    res["tf"],
                    rest_bars,
                    funding_rate=self._last_funding,
                    last_price=last_f,
                    mark_price=mark_f,
                    position_lines=res.get("pos_lines", []),
                )
                self._update_quant_strip(force=True)
                self._update_smart_exit_preview()
            if self.btn_forecast.isChecked() and (
                self.chart.forecast is None or self.chart.forecast.inst_id != res["inst_id"]
            ):
                self._trigger_quant_forecast()
        elif tag == "fast_tick" and isinstance(res, dict):
            self._fetching_tick = False
            if res.get("inst_id") != self.cb_symbol.currentText().strip().upper():
                return
            tk = res["ticker"]
            last_f = float(tk["last"])
            chg = float(tk["change_pct"])
            vol_usdt = float(tk["volCcy24h"]) * last_f
            self._update_price_banner(
                last_f,
                chg,
                high24=float(tk["high24h"]),
                low24=float(tk["low24h"]),
                vol_usdt=vol_usdt,
                source_tag="实时",
            )
            latest = res.get("latest") or ()
            if latest:
                lb = latest[-1]
                cur_last = self.chart._raw_bars[-1] if self.chart._raw_bars else None
                if cur_last is not None and lb.start_ms < cur_last.start_ms:
                    self.chart.apply_live_tick(last_f, funding_rate=self._last_funding)
                else:
                    self.chart.apply_live_tick(
                        last_f,
                        bar_ts_ms=lb.start_ms,
                        bar_open=float(lb.open),
                        bar_high=max(float(lb.high), last_f),
                        bar_low=min(float(lb.low), last_f),
                        bar_vol=float(lb.volume or 0),
                        funding_rate=self._last_funding,
                    )
            else:
                self.chart.apply_live_tick(last_f, funding_rate=self._last_funding)
            self._update_quant_strip()
        elif tag == "forecast" and isinstance(res, dict):
            if res.get("seq", 0) < self._forecast_seq:
                return
            self.forecast_spinner.stop()
            self.forecast_progress.setVisible(False)
            if not self.btn_forecast.isChecked():
                return
            fc: QuantForecast = res["forecast"]
            self._last_forecast_gen_id = fc.generation_id or GenerationManager().get_active_generation_id()
            self.chart.set_forecast(fc, enabled=True)
            gen_tag = f"Gen-{fc.generation_id.replace('gen_', '')}" if fc.generation_id else "Gen-2"
            self.lbl_forecast_tag.setText(f"[{gen_tag}] {fc.direction} {fc.expected_change_pct:+.2f}% · Top-{fc.top_k}")
        elif tag == "kit" and isinstance(res, dict):
            self.lbl_kit.setText(f"CLI: {res.get('version')} | 已安装 Skills: {len(res.get('skills', {}))} 个")
        elif tag == "order" and isinstance(res, dict):
            self.btn_submit.setEnabled(True)
            mode_tag = "智能止盈止损" if res.get("smart_exit") else "手动设置"
            lev_tag = res.get("leverage_reason") or f"{res.get('used_leverage', '')}x"
            sl_s = res.get("sl") or "无"
            tp_s = res.get("tp") or "无"
            self.lbl_order_status.setText(
                f"下单成功！ordId={res['ordId']} | {res['instId']} {res['side']} {res['qty']}张\n"
                f"杠杆：{lev_tag}\n"
                f"[{mode_tag}] SL={sl_s} | TP={tp_s}"
            )
            self._load_market(force=True)

    def _on_fail(self, tag: str, err: str) -> None:
        if tag == "market":
            self._fetching_market = False
            self.btn_refresh.setEnabled(True)
            self.kv_updated[1].setText(f"读取失败: {err[:28]}")
            self.kv_updated[1].setStyleSheet("color: #f06565;")
        elif tag == "fast_tick":
            self._fetching_tick = False
        elif tag == "forecast":
            self.forecast_spinner.stop()
            self.forecast_progress.setVisible(False)
            self.lbl_forecast_tag.setText(f"预测失败: {err[:26]}")
        elif tag == "order":
            self.btn_submit.setEnabled(True)
            self.lbl_order_status.setText(f"下单失败: {err}")
            show_notice(self, "下单失败", err, tone="danger")
