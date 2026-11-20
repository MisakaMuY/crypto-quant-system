"""OKX-App-style real-time dynamic K-line chart, checkable quant overlays, manual order ticket, and toolkit status."""

from __future__ import annotations

import math
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QMouseEvent, QPainter, QPainterPath, QPen, QWheelEvent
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
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.chart_indicators import ChartIndicators, compute_chart_indicators
from app.toolkit_service import OFFICIAL_URL, local_status
from trader.okx_client import DEFAULT_ENV_PATH, TIMEFRAME_TO_BAR, OkxClient
from validation_core.contracts import Bar

OKX_TRADE_STYLE = """
#OkxTradePage, #OkxTradePage QWidget { background: #181a1d; color: #eceeef; font-size: 13px; }
#OkxTradePage QFrame#TopBar, #OkxTradePage QFrame#TickerBar, #OkxTradePage QFrame#QuantBar,
#OkxTradePage QFrame#IndBar {
    background: #202328; border: 1px solid #30343c; border-radius: 8px;
}
#OkxTradePage QGroupBox {
    background: #202328; border: 1px solid #30343c; border-radius: 10px;
    margin-top: 12px; padding: 14px 12px 10px 12px; font-weight: 600; color: #d6dae0;
}
#OkxTradePage QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }
#OkxTradePage QPushButton {
    background: #2b2f37; color: #eceeef; border: 1px solid #404550; border-radius: 6px;
    padding: 5px 11px; font-weight: 600;
}
#OkxTradePage QPushButton:hover { background: #373c46; border-color: #606776; }
#OkxTradePage QPushButton:disabled { background: #23262b; color: #6e747e; border-color: #30343c; }
#OkxTradePage QPushButton#StartBtn { background: #1d8f68; border-color: #25a87b; color: #ffffff; padding: 7px 14px; }
#OkxTradePage QPushButton#StartBtn:hover { background: #23a478; }
#OkxTradePage QPushButton#TfBtn {
    background: transparent; color: #9ea4ad; border: 1px solid transparent; border-radius: 5px;
    padding: 4px 9px; font-weight: 600; font-size: 12px;
}
#OkxTradePage QPushButton#TfBtn:hover { color: #ffffff; background: #2b2f37; }
#OkxTradePage QPushButton#TfBtn:checked {
    background: #2c313a; color: #ffffff; border-color: #4f5766;
}
#OkxTradePage QCheckBox#IndCheck {
    spacing: 4px; padding: 3px 7px; border-radius: 5px; color: #9ea4ad; font-size: 12px; font-weight: 600;
}
#OkxTradePage QCheckBox#IndCheck:checked {
    background: #24362e; color: #7ee2b8; border: 1px solid #2b6b50;
}
#OkxTradePage QCheckBox#LiveToggle { color: #7ee2b8; font-weight: 600; font-size: 12px; }
#OkxTradePage QLineEdit, #OkxTradePage QComboBox, #OkxTradePage QSpinBox, #OkxTradePage QDoubleSpinBox {
    background: #15171a; color: #eceeef; border: 1px solid #3b3f48; border-radius: 6px; padding: 5px 8px;
}
#OkxTradePage QLabel#PriceMain { font-size: 20px; font-weight: 700; }
#OkxTradePage QLabel#SubKey { font-size: 11px; color: #8c939e; }
#OkxTradePage QLabel#SubVal { font-size: 12px; font-weight: 600; color: #e2e6ec; }
#OkxTradePage QLabel#QuantChip {
    background: #17191d; border: 1px solid #2e323a; border-radius: 5px;
    padding: 3px 8px; font-size: 12px; color: #d4d9e1;
}
"""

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


class CandleChartWidget(QWidget):
    """Exchange-grade interactive real-time candlestick chart with indicators & quant overlays."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(420)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        self.bars: list[tuple[float, float, float, float]] = []
        self.indicators: ChartIndicators | None = None
        self.inst_id: str = ""
        self.timeframe: str = "5m"
        self.last_price: float | None = None
        self.mark_price: float | None = None
        self.position_lines: list[dict[str, Any]] = []  # [{"label", "price", "color"}]

        self.enabled_main: set[str] = {k for k, _, d in MAIN_INDICATORS if d}
        self.enabled_sub: set[str] = {k for k, _, d in SUB_INDICATORS if d}

        self.visible_count: int = 80
        self.right_offset: int = 0
        self._hover_pos: QPointF | None = None
        self._dragging: bool = False
        self._drag_last_x: float = 0.0
        self._drag_accum: float = 0.0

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
        self.inst_id = inst_id
        self.timeframe = timeframe
        self.bars = [(float(b.open), float(b.high), float(b.low), float(b.close)) for b in bars]
        self.indicators = compute_chart_indicators(inst_id, bars, funding_rate=funding_rate) if bars else None
        self.last_price = last_price if last_price is not None else (self.bars[-1][3] if self.bars else None)
        self.mark_price = mark_price
        if position_lines is not None:
            self.position_lines = position_lines
        max_off = max(0, len(self.bars) - 10)
        self.right_offset = min(self.right_offset, max_off)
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
        rem_sec = max(0, int((end_ms - int(time.time() * 1000)) // 1000))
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
        p.fillRect(self.rect(), QColor("#121417"))
        p.setPen(QColor("#2c3038"))
        p.drawRect(0, 0, w_all - 1, h_all - 1)

        if self.indicators is None or len(self.indicators.close) == 0:
            p.setPen(QColor("#8e949d"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "正在加载欧易实时动态 K 线...")
            return

        ind = self.indicators
        start, end = self._visible_slice()
        count = max(1, end - start)

        axis_r = 86
        time_h = 22
        pad_l = 8
        plot_l = pad_l
        plot_r = max(plot_l + 60, w_all - axis_r)
        plot_w = plot_r - plot_l

        # Active sub-panels in stable display order
        active_subs = [k for k, _, _ in SUB_INDICATORS if k in self.enabled_sub]
        usable_h = max(120, h_all - time_h)
        sub_count = len(active_subs)
        sub_h = int(min(105, max(62, usable_h * 0.19))) if sub_count > 0 else 0
        if sub_count * sub_h > usable_h * 0.52:
            sub_h = int((usable_h * 0.52) / sub_count)
        main_top = 4
        main_h = max(140, usable_h - sub_count * sub_h - 4)
        main_bot = main_top + main_h

        step = plot_w / count

        def x_of(global_idx: int) -> float:
            return plot_l + (global_idx - start + 0.5) * step

        # Hovered bar index (defaults to latest visible bar for legend display)
        hover_idx = end - 1
        hover_in_plot = False
        if self._hover_pos is not None and plot_l <= self._hover_pos.x() <= plot_r:
            rel = int((self._hover_pos.x() - plot_l) / max(0.001, step))
            hover_idx = max(start, min(end - 1, start + rel))
            hover_in_plot = True

        # ---- Main Chart Price Range ----
        vis_hi = float(np.max(ind.high[start:end]))
        vis_lo = float(np.min(ind.low[start:end]))

        # Expand slightly if BOLL / SuperTrend / Position lines are close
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

        # ---- Grid & Right Price Axis ----
        font_axis = QFont("Consolas", 9)
        p.setFont(font_axis)
        grid_pen = QPen(QColor("#1e2229"), 1)
        axis_pen = QPen(QColor("#7e8694"), 1)
        p.setPen(QPen(QColor("#262b33"), 1))
        p.drawLine(plot_r, 0, plot_r, h_all - time_h)

        for i in range(5):
            frac = i / 4.0
            yy = candle_top + frac * candle_h
            val = p_max - frac * p_span
            p.setPen(grid_pen)
            p.drawLine(plot_l, int(yy), plot_r, int(yy))
            p.setPen(axis_pen)
            p.drawText(plot_r + 6, int(yy + 4), _fmt_price(val))

        # Vertical time grid lines
        time_ticks = max(4, min(7, plot_w // 120))
        tick_step = max(1, count // time_ticks)
        for i in range(start, end, tick_step):
            xx = int(x_of(i))
            p.setPen(grid_pen)
            p.drawLine(xx, main_top, xx, h_all - time_h)
            dt_str = datetime.fromtimestamp(int(ind.ts_ms[i]) / 1000.0).strftime("%m-%d %H:%M")
            p.setPen(axis_pen)
            p.drawText(max(2, xx - 34), h_all - 6, dt_str)

        # ---- Chan Theory Zhongshu Boxes (drawn behind candles) ----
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
                p.fillRect(rect, QColor(139, 92, 246, 38))
                p.setPen(QPen(QColor("#a78bfa"), 1, Qt.PenStyle.DashLine))
                p.drawRect(rect)
                p.setPen(QColor("#c4b5fd"))
                p.drawText(int(x0) + 3, int(min(y_zg, y_zd)) - 2, f"中枢 ZG:{_fmt_price(zs.zg)} ZD:{_fmt_price(zs.zd)}")

        # ---- BOLL Band Fill & Lines ----
        if "BOLL" in self.enabled_main:
            self._draw_band_fill(p, ind.boll_upper, ind.boll_lower, start, end, x_of, y_of, QColor(56, 189, 248, 22))
            self._draw_line(p, ind.boll_upper, start, end, x_of, y_of, QColor("#f59e0b"), 1.2)
            self._draw_line(p, ind.boll_mid, start, end, x_of, y_of, QColor("#d4d8df"), 1.2)
            self._draw_line(p, ind.boll_lower, start, end, x_of, y_of, QColor("#38bdf8"), 1.2)

        # ---- Auto Support & Resistance Lines ----
        if "SR" in self.enabled_main:
            for lv in ind.resistance_levels:
                if p_min <= lv <= p_max:
                    yy = y_of(lv)
                    p.setPen(QPen(QColor("#ef4444"), 1, Qt.PenStyle.DashLine))
                    p.drawLine(plot_l, int(yy), plot_r, int(yy))
                    self._draw_right_tag(p, plot_r, yy, f"阻 {_fmt_price(lv)}", QColor("#5c2020"), QColor("#fca5a5"))
            for lv in ind.support_levels:
                if p_min <= lv <= p_max:
                    yy = y_of(lv)
                    p.setPen(QPen(QColor("#22c55e"), 1, Qt.PenStyle.DashLine))
                    p.drawLine(plot_l, int(yy), plot_r, int(yy))
                    self._draw_right_tag(p, plot_r, yy, f"撑 {_fmt_price(lv)}", QColor("#184834"), QColor("#86efac"))

        # ---- Candlesticks ----
        bw = max(2.0, min(14.0, step * 0.66))
        hi_idx = start + int(np.argmax(ind.high[start:end]))
        lo_idx = start + int(np.argmin(ind.low[start:end]))
        for i in range(start, end):
            o = float(ind.open[i])
            hi = float(ind.high[i])
            lo = float(ind.low[i])
            c = float(ind.close[i])
            up = c >= o
            col = QColor("#26a17b" if up else "#e05252")
            cx = x_of(i)
            p.setPen(QPen(col, 1))
            p.drawLine(QPointF(cx, y_of(hi)), QPointF(cx, y_of(lo)))
            yo, yc = y_of(o), y_of(c)
            top = min(yo, yc)
            bh = max(1.5, abs(yc - yo))
            p.fillRect(QRectF(cx - bw / 2.0, top, bw, bh), col)

        # Visible High / Low callouts (just like OKX App)
        p.setFont(QFont("Consolas", 8))
        for idx_ext, px_ext, is_hi in ((hi_idx, float(ind.high[hi_idx]), True), (lo_idx, float(ind.low[lo_idx]), False)):
            ex = x_of(idx_ext)
            ey = y_of(px_ext)
            txt = _fmt_price(px_ext)
            p.setPen(QColor("#d6dae0"))
            go_left = ex > plot_l + plot_w * 0.65
            if go_left:
                p.drawLine(QPointF(ex, ey), QPointF(ex - 14, ey))
                p.drawText(int(ex - 16 - len(txt) * 6), int(ey + (3 if is_hi else 4)), txt)
            else:
                p.drawLine(QPointF(ex, ey), QPointF(ex + 14, ey))
                p.drawText(int(ex + 16), int(ey + (3 if is_hi else 4)), txt)

        # ---- Main Overlay Lines (drawn over candles) ----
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
                p.fillRect(QRectF(plot_l + 6, yy - 15, tw, 15), QColor(20, 23, 28, 220))
                p.setPen(col)
                p.drawText(plot_l + 10, int(yy - 4), tag)

        # ---- Live Current Price Line + Countdown Pill ----
        cur_px = self.last_price if self.last_price is not None else float(ind.close[-1])
        cur_up = float(ind.close[-1]) >= float(ind.open[-1])
        live_col = QColor("#26a17b" if cur_up else "#e05252")
        if p_min <= cur_px <= p_max:
            ly = y_of(cur_px)
            p.setPen(QPen(live_col, 1, Qt.PenStyle.DashLine))
            p.drawLine(plot_l, int(ly), plot_r, int(ly))
            cd = self._countdown_text()
            pill_h = 30 if cd else 18
            pill_rect = QRectF(plot_r + 2, ly - pill_h / 2.0, axis_r - 4, pill_h)
            p.fillRect(pill_rect, live_col)
            p.setPen(QColor("#ffffff"))
            p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
            p.drawText(int(plot_r + 5), int(ly - (2 if cd else -4)), _fmt_price(cur_px))
            if cd:
                p.setFont(QFont("Consolas", 8))
                p.drawText(int(plot_r + 5), int(ly + 11), cd)

        # ---- Top-Left Main Indicator Legend Strip ----
        self._draw_main_legend(p, ind, hover_idx, plot_l + 6, main_top + 15)

        # ---- Sub-Charts (VOL / MACD / RSI / KDJ) ----
        cur_top = main_bot
        for sub_key in active_subs:
            p.setPen(QPen(QColor("#262b33"), 1))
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

        # Bottom time axis border
        p.setPen(QPen(QColor("#262b33"), 1))
        p.drawLine(0, h_all - time_h, w_all, h_all - time_h)

        # ---- Interactive Crosshair & Hover Tooltip ----
        if hover_in_plot and self._hover_pos is not None:
            hx = x_of(hover_idx)
            hy = self._hover_pos.y()
            cross_pen = QPen(QColor("#8c95a6"), 1, Qt.PenStyle.DashLine)
            p.setPen(cross_pen)
            p.drawLine(QPointF(hx, main_top), QPointF(hx, h_all - time_h))
            if main_top <= hy <= main_bot:
                p.drawLine(QPointF(plot_l, hy), QPointF(plot_r, hy))
                h_price = p_max - ((hy - candle_top) / max(1.0, candle_h)) * p_span
                self._draw_right_tag(p, plot_r, hy, _fmt_price(h_price), QColor("#363c48"), QColor("#ffffff"))

            # Bottom time pill on crosshair
            h_dt = datetime.fromtimestamp(int(ind.ts_ms[hover_idx]) / 1000.0).strftime("%m-%d %H:%M")
            tx = max(2.0, min(plot_r - 84.0, hx - 42.0))
            p.fillRect(QRectF(tx, h_all - time_h + 1, 84, time_h - 2), QColor("#363c48"))
            p.setPen(QColor("#ffffff"))
            p.setFont(QFont("Consolas", 8))
            p.drawText(int(tx + 5), h_all - 6, h_dt)

            # Floating OHLCV tooltip card
            o = float(ind.open[hover_idx])
            hi = float(ind.high[hover_idx])
            lo = float(ind.low[hover_idx])
            c = float(ind.close[hover_idx])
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
            bx = plot_l + 10 if hx > plot_l + plot_w * 0.45 else plot_r - box_w - 10
            by = candle_top + 6
            p.fillRect(QRectF(bx, by, box_w, box_h), QColor(22, 25, 31, 232))
            p.setPen(QPen(QColor("#404652"), 1))
            p.drawRect(QRectF(bx, by, box_w, box_h))
            p.setFont(QFont("Consolas", 8))
            for idx_l, txt in enumerate(lines):
                col = QColor("#d6dae0")
                if idx_l == 3:
                    col = QColor("#3bd198" if chg_pct >= 0 else "#f06565")
                p.setPen(col)
                p.drawText(int(bx + 8), int(by + 16 + idx_l * 16), txt)

    def _draw_right_tag(self, p: QPainter, plot_r: int, y: float, text: str, bg: QColor, fg: QColor) -> None:
        p.fillRect(QRectF(plot_r + 2, y - 9, 82, 18), bg)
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
            items.append((f"UP:{_fmt_price(float(ind.boll_upper[idx]))}", QColor("#f59e0b")))
            items.append((f"MB:{_fmt_price(float(ind.boll_mid[idx]))}", QColor("#d4d8df")))
            items.append((f"DN:{_fmt_price(float(ind.boll_lower[idx]))}", QColor("#38bdf8")))
        if "VWAP" in self.enabled_main and math.isfinite(ind.vwap[idx]):
            items.append((f"VWAP:{_fmt_price(float(ind.vwap[idx]))}", QColor("#22d3ee")))
        if "SUPERTREND" in self.enabled_main and math.isfinite(ind.supertrend[idx]):
            col = "#22c55e" if ind.supertrend_dir[idx] > 0 else "#ef4444"
            items.append((f"ST:{_fmt_price(float(ind.supertrend[idx]))}", QColor(col)))
        if "SAR" in self.enabled_main and math.isfinite(ind.sar[idx]):
            items.append((f"SAR:{_fmt_price(float(ind.sar[idx]))}", QColor("#3bd198" if ind.sar_dir[idx] > 0 else "#f06565")))

        cur_x = x0
        max_x = self.width() - 96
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
        p.setPen(QColor("#9ea4ad"))
        p.drawText(plot_l + 6, top + 13, f"VOL: {_fmt_vol(float(ind.volume[idx]))}")
        if math.isfinite(ind.vol_ma5[idx]):
            p.setPen(QColor("#f0b90b"))
            p.drawText(plot_l + 115, top + 13, f"MA5: {_fmt_vol(float(ind.vol_ma5[idx]))}")
        if math.isfinite(ind.vol_ma10[idx]):
            p.setPen(QColor("#e85d9e"))
            p.drawText(plot_l + 215, top + 13, f"MA10: {_fmt_vol(float(ind.vol_ma10[idx]))}")
        p.setPen(QColor("#7e8694"))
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

        def y_m(v: float) -> float:
            return inner_top + (bound - v) / (2.0 * bound) * inner_h

        y0 = y_m(0.0)
        p.setPen(QPen(QColor("#2c313b"), 1, Qt.PenStyle.DashLine))
        p.drawLine(plot_l, int(y0), plot_r, int(y0))

        for i in range(start, end):
            hv = float(ind.macd_hist[i])
            if not math.isfinite(hv):
                continue
            col = QColor(38, 161, 123, 190) if hv >= 0 else QColor(224, 82, 82, 190)
            yy = y_m(hv)
            p.fillRect(QRectF(x_of(i) - bw * 0.4, min(y0, yy), max(1.5, bw * 0.8), max(1.0, abs(yy - y0))), col)

        self._draw_line(p, ind.macd_dif, start, end, x_of, y_m, QColor("#f0b90b"), 1.2)
        self._draw_line(p, ind.macd_dea, start, end, x_of, y_m, QColor("#38bdf8"), 1.2)

        p.setFont(QFont("Consolas", 8))
        p.setPen(QColor("#9ea4ad"))
        p.drawText(plot_l + 6, top + 13, "MACD(12,26,9)")
        p.setPen(QColor("#f0b90b"))
        p.drawText(plot_l + 104, top + 13, f"DIF:{ind.macd_dif[idx]:+.4f}")
        p.setPen(QColor("#38bdf8"))
        p.drawText(plot_l + 198, top + 13, f"DEA:{ind.macd_dea[idx]:+.4f}")
        p.setPen(QColor("#3bd198" if ind.macd_hist[idx] >= 0 else "#f06565"))
        p.drawText(plot_l + 292, top + 13, f"HIST:{ind.macd_hist[idx]:+.4f}")
        p.setPen(QColor("#7e8694"))
        p.drawText(plot_r + 6, inner_top + 8, f"{bound:.3g}")
        p.drawText(plot_r + 6, inner_top + inner_h, f"{-bound:.3g}")

    def _draw_sub_rsi(
        self, p: QPainter, ind: ChartIndicators, start: int, end: int, idx: int, plot_l: int, plot_r: int, top: int, h: int, x_of
    ) -> None:
        inner_top = top + 18
        inner_h = max(20, h - 22)

        def y_r(v: float) -> float:
            return inner_top + (100.0 - v) / 100.0 * inner_h

        for ref in (70.0, 50.0, 30.0):
            yy = y_r(ref)
            p.setPen(QPen(QColor("#2c313b"), 1, Qt.PenStyle.DashLine))
            p.drawLine(plot_l, int(yy), plot_r, int(yy))
        self._draw_line(p, ind.rsi6, start, end, x_of, y_r, QColor("#f0b90b"), 1.2)
        self._draw_line(p, ind.rsi12, start, end, x_of, y_r, QColor("#e85d9e"), 1.2)
        self._draw_line(p, ind.rsi24, start, end, x_of, y_r, QColor("#38bdf8"), 1.2)

        p.setFont(QFont("Consolas", 8))
        p.setPen(QColor("#f0b90b"))
        p.drawText(plot_l + 6, top + 13, f"RSI6:{ind.rsi6[idx]:.1f}" if math.isfinite(ind.rsi6[idx]) else "RSI6:—")
        p.setPen(QColor("#e85d9e"))
        p.drawText(plot_l + 82, top + 13, f"RSI12:{ind.rsi12[idx]:.1f}" if math.isfinite(ind.rsi12[idx]) else "RSI12:—")
        p.setPen(QColor("#38bdf8"))
        p.drawText(plot_l + 166, top + 13, f"RSI24:{ind.rsi24[idx]:.1f}" if math.isfinite(ind.rsi24[idx]) else "RSI24:—")
        p.setPen(QColor("#7e8694"))
        p.drawText(plot_r + 6, int(y_r(70.0) + 3), "70")
        p.drawText(plot_r + 6, int(y_r(30.0) + 3), "30")

    def _draw_sub_kdj(
        self, p: QPainter, ind: ChartIndicators, start: int, end: int, idx: int, plot_l: int, plot_r: int, top: int, h: int, x_of
    ) -> None:
        inner_top = top + 18
        inner_h = max(20, h - 22)

        def y_k(v: float) -> float:
            clamped = max(-10.0, min(110.0, v))
            return inner_top + (110.0 - clamped) / 120.0 * inner_h

        for ref in (80.0, 20.0):
            yy = y_k(ref)
            p.setPen(QPen(QColor("#2c313b"), 1, Qt.PenStyle.DashLine))
            p.drawLine(plot_l, int(yy), plot_r, int(yy))
        self._draw_line(p, ind.kdj_k, start, end, x_of, y_k, QColor("#f0b90b"), 1.2)
        self._draw_line(p, ind.kdj_d, start, end, x_of, y_k, QColor("#38bdf8"), 1.2)
        self._draw_line(p, ind.kdj_j, start, end, x_of, y_k, QColor("#e85d9e"), 1.2)

        p.setFont(QFont("Consolas", 8))
        p.setPen(QColor("#f0b90b"))
        p.drawText(plot_l + 6, top + 13, f"K:{ind.kdj_k[idx]:.1f}")
        p.setPen(QColor("#38bdf8"))
        p.drawText(plot_l + 66, top + 13, f"D:{ind.kdj_d[idx]:.1f}")
        p.setPen(QColor("#e85d9e"))
        p.drawText(plot_l + 126, top + 13, f"J:{ind.kdj_j[idx]:.1f}")
        p.setPen(QColor("#7e8694"))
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
            self.sig.done.emit(self.tag, self.fn())
        except Exception as exc:  # noqa: BLE001
            self.sig.fail.emit(self.tag, str(exc))


class OkxTradePage(QWidget):
    """Real-time dynamic OKX K-line chart + checkable quant overlays + manual order ticket."""

    def __init__(self, env_path: Path = DEFAULT_ENV_PATH) -> None:
        super().__init__()
        self.env_path = env_path
        self.setObjectName("OkxTradePage")
        self.setStyleSheet(OKX_TRADE_STYLE)

        self._sig = _Sig()
        self._sig.done.connect(self._on_done)
        self._sig.fail.connect(self._on_fail)

        self._current_tf: str = "5m"
        self._fetching_market: bool = False
        self._loaded_once: bool = False
        self._fetch_seq: int = 0

        self._build_ui()

        # Real-time live polling timer (2 seconds while page is visible)
        self._live_timer = QTimer(self)
        self._live_timer.setInterval(2000)
        self._live_timer.timeout.connect(self._poll_live_market)

        # Smooth 1-second timer for candle close countdown repaint
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._tick_countdown)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self._load_market()
        if self.chk_realtime.isChecked():
            self._live_timer.start()
        self._countdown_timer.start()

    def hideEvent(self, event) -> None:
        self._live_timer.stop()
        self._countdown_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._live_timer.stop()
        self._countdown_timer.stop()
        super().closeEvent(event)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # ---- Row 1: Top Controls (Mode, Symbol, Timeframe Pills, Realtime Toggle) ----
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

        # Timeframe selector buttons (matching OKX exchange style)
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

        self.chk_realtime = QCheckBox("● 实时动态 (2s)")
        self.chk_realtime.setObjectName("LiveToggle")
        self.chk_realtime.setChecked(True)
        self.chk_realtime.toggled.connect(self._on_realtime_toggled)
        bl.addWidget(self.chk_realtime)

        self.btn_refresh = QPushButton("刷新行情")
        self.btn_refresh.clicked.connect(self._load_market)
        bl.addWidget(self.btn_refresh)
        root.addWidget(bar)

        # ---- Row 2: Exchange-Style Market Ticker Strip ----
        ticker_bar = QFrame()
        ticker_bar.setObjectName("TickerBar")
        tl = QHBoxLayout(ticker_bar)
        tl.setContentsMargins(12, 7, 12, 7)
        tl.setSpacing(18)

        self.lbl_price = QLabel("—")
        self.lbl_price.setObjectName("PriceMain")
        tl.addWidget(self.lbl_price)

        self.lbl_ticker = self.lbl_price  # compatibility alias
        self.lbl_chg = QLabel("24h —")
        self.lbl_chg.setObjectName("SubVal")
        tl.addWidget(self.lbl_chg)

        self.kv_mark = self._kv_label("标记价格", "—")
        self.kv_high = self._kv_label("24h最高", "—")
        self.kv_low = self._kv_label("24h最低", "—")
        self.kv_vol = self._kv_label("24h成交额", "—")
        self.kv_fund = self._kv_label("资金费率", "—")
        self.kv_updated = self._kv_label("实时状态", "等待连接")
        for box, _ in (self.kv_mark, self.kv_high, self.kv_low, self.kv_vol, self.kv_fund, self.kv_updated):
            tl.addWidget(box)
        tl.addStretch(1)
        root.addWidget(ticker_bar)

        # ---- Row 3: Quantitative Analysis Info Strip ----
        quant_bar = QFrame()
        quant_bar.setObjectName("QuantBar")
        ql = QHBoxLayout(quant_bar)
        ql.setContentsMargins(10, 6, 10, 6)
        ql.setSpacing(8)

        ql.addWidget(QLabel("量化信息:"))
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

        # ---- Main Split: Left (K-line Chart + Indicator Checkboxes + Toolkit) | Right (Manual Order Ticket) ----
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 8, 0)
        ll.setSpacing(8)

        self.chart = CandleChartWidget()
        ll.addWidget(self.chart, 1)

        # ---- Checkable Indicator & Quant Line Selector Bar (like OKX App) ----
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
        ll.addWidget(g_kit)
        split.addWidget(left)

        # ---- Right: Manual Order Ticket ----
        g_order = QGroupBox("手动下单（与欧易 App 对齐）")
        fo = QFormLayout(g_order)
        self.cb_side = QComboBox()
        self.cb_side.addItem("买入开多 (LONG)", "LONG")
        self.cb_side.addItem("卖出开空 (SHORT)", "SHORT")
        fo.addRow("方向", self.cb_side)

        self.cb_mgn = QComboBox()
        self.cb_mgn.addItem("逐仓 (Isolated)", "isolated")
        self.cb_mgn.addItem("全仓 (Cross)", "cross")
        fo.addRow("保证金模式", self.cb_mgn)

        self.sp_lev = QSpinBox()
        self.sp_lev.setRange(1, 100)
        self.sp_lev.setValue(3)
        self.sp_lev.setSuffix(" x")
        fo.addRow("杠杆", self.sp_lev)

        self.cb_otype = QComboBox()
        self.cb_otype.addItem("市价委托 (Market)", "market")
        self.cb_otype.addItem("限价委托 (Limit)", "limit")
        fo.addRow("委托类型", self.cb_otype)

        self.ed_price = QLineEdit()
        self.ed_price.setPlaceholderText("限价单填写委托价（市价留空）")
        fo.addRow("委托价格", self.ed_price)

        self.sp_qty = QDoubleSpinBox()
        self.sp_qty.setDecimals(4)
        self.sp_qty.setRange(0.0001, 1_000_000.0)
        self.sp_qty.setValue(0.01)
        fo.addRow("委托张数 (sz)", self.sp_qty)

        self.ed_sl = QLineEdit()
        self.ed_sl.setPlaceholderText("可选：交易所端止损触发价")
        fo.addRow("止损价 (SL)", self.ed_sl)

        self.ed_tp = QLineEdit()
        self.ed_tp.setPlaceholderText("可选：交易所端止盈触发价")
        fo.addRow("止盈价 (TP)", self.ed_tp)

        self.btn_submit = QPushButton("提交订单到欧易")
        self.btn_submit.setObjectName("StartBtn")
        self.btn_submit.clicked.connect(self._submit_order)
        fo.addRow(self.btn_submit)

        self.lbl_order_status = QLabel("就绪 · 下单后可在「自动交易」页实时查看持仓和委托")
        self.lbl_order_status.setWordWrap(True)
        fo.addRow(self.lbl_order_status)

        split.addWidget(g_order)
        split.setSizes([860, 340])
        root.addWidget(split, 1)

    @staticmethod
    def _kv_label(title: str, initial: str) -> tuple[QWidget, QLabel]:
        w = QWidget()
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
        self._load_market(force=True)

    def _on_realtime_toggled(self, checked: bool) -> None:
        if checked and self.isVisible():
            self._live_timer.start()
            self._poll_live_market()
        else:
            self._live_timer.stop()
            self.kv_updated[1].setText("已暂停")

    def _tick_countdown(self) -> None:
        if self.isVisible() and self.chart.indicators is not None:
            self.chart.update()

    def _poll_live_market(self) -> None:
        if not self.isVisible() or not self.chk_realtime.isChecked():
            return
        if self._fetching_market:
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
        mode = self.cb_mode.currentData()
        self._fetching_market = True
        self._fetch_seq += 1
        seq = self._fetch_seq
        if not silent:
            self.btn_refresh.setEnabled(False)
            self.kv_updated[1].setText("同步中...")

        def task():
            c = OkxClient(mode=mode, env_path=self.env_path)
            try:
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
                            pos_lines.append(
                                {"label": side_cn, "price": float(pos["avgPx"]), "color": "#38bdf8"}
                            )
                        algos = c.fetch_algo_orders(inst_id)
                        for a in algos:
                            if a.get("tpTriggerPx"):
                                pos_lines.append(
                                    {"label": "止盈 TP", "price": float(a["tpTriggerPx"]), "color": "#3bd198"}
                                )
                            if a.get("slTriggerPx"):
                                pos_lines.append(
                                    {"label": "止损 SL", "price": float(a["slTriggerPx"]), "color": "#f06565"}
                                )
                    except Exception:  # noqa: BLE001
                        pass
                return {
                    "seq": seq,
                    "inst_id": inst_id,
                    "tf": tf,
                    "ticker": tk,
                    "mark": mark_px,
                    "funding": fr,
                    "bars": bars,
                    "pos_lines": pos_lines,
                }
            finally:
                c.close()

        self._run_bg("market", task)

    def _check_kit(self) -> None:
        self._run_bg("kit", local_status)

    def _submit_order(self) -> None:
        mode = self.cb_mode.currentData()
        inst_id = self.cb_symbol.currentText().strip().upper()
        side = self.cb_side.currentData()
        mgn = self.cb_mgn.currentData()
        lev = self.sp_lev.value()
        otype = self.cb_otype.currentData()
        qty = Decimal(str(self.sp_qty.value()))
        px = Decimal(self.ed_price.text().strip()) if self.ed_price.text().strip() else None
        sl = Decimal(self.ed_sl.text().strip()) if self.ed_sl.text().strip() else None
        tp = Decimal(self.ed_tp.text().strip()) if self.ed_tp.text().strip() else None

        if mode == "live":
            reply = QMessageBox.warning(
                self,
                "实盘下单确认",
                f"确认在【实盘真实账户】提交订单？\n{inst_id} {side} {qty}张 {lev}x {mgn}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self.btn_submit.setEnabled(False)
        self.lbl_order_status.setText("正在提交订单...")

        def task():
            c = OkxClient(mode=mode, env_path=self.env_path)
            try:
                summary = c.test_connection()
                if not summary.connected:
                    raise RuntimeError(summary.error)
                pos_side = c.resolve_pos_side(side, "auto")
                c.set_leverage(inst_id, lev, margin_mode=mgn, pos_side=pos_side)
                return c.place_order(
                    inst_id=inst_id,
                    side=side,
                    qty=qty,
                    order_type=otype,
                    price=px,
                    margin_mode=mgn,
                    pos_mode="auto",
                    stop_loss=sl,
                    take_profit=tp,
                )
            finally:
                c.close()

        self._run_bg("order", task)

    def _update_quant_strip(self) -> None:
        ind = self.chart.indicators
        if ind is None:
            return
        s = ind.summary
        self.q_regime.setText(f"行情: {s.regime}")
        bias_col = "#3bd198" if "多" in s.trend_bias else ("#f06565" if "空" in s.trend_bias else "#d4d9e1")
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
            fr_pct = float(res["funding"]) * 100.0
            vol_usdt = float(tk["volCcy24h"]) * last_f

            col = "#3bd198" if chg >= 0 else "#f06565"
            self.lbl_price.setText(_fmt_price(last_f))
            self.lbl_price.setStyleSheet(f"color: {col};")
            self.lbl_chg.setText(f"{chg:+.2f}%")
            self.lbl_chg.setStyleSheet(f"color: {col}; font-size: 13px; font-weight: 700;")

            self.kv_mark[1].setText(_fmt_price(mark_f))
            self.kv_high[1].setText(_fmt_price(float(tk["high24h"])))
            self.kv_low[1].setText(_fmt_price(float(tk["low24h"])))
            self.kv_vol[1].setText(f"{_fmt_vol(vol_usdt)} USDT")
            self.kv_fund[1].setText(f"{fr_pct:+.4f}%")
            self.kv_updated[1].setText(f"● 实时 {datetime.now().strftime('%H:%M:%S')}")
            self.kv_updated[1].setStyleSheet("color: #3bd198;")

            self.chart.set_data(
                res["inst_id"],
                res["tf"],
                res["bars"],
                funding_rate=float(res["funding"]),
                last_price=last_f,
                mark_price=mark_f,
                position_lines=res.get("pos_lines", []),
            )
            self._update_quant_strip()
        elif tag == "kit" and isinstance(res, dict):
            self.lbl_kit.setText(f"CLI: {res.get('version')} | 已安装 Skills: {len(res.get('skills', {}))} 个")
        elif tag == "order" and isinstance(res, dict):
            self.btn_submit.setEnabled(True)
            self.lbl_order_status.setText(
                f"下单成功！ordId={res['ordId']} | {res['instId']} {res['side']} {res['qty']}张"
            )
            self._load_market(force=True)

    def _on_fail(self, tag: str, err: str) -> None:
        if tag == "market":
            self._fetching_market = False
            self.btn_refresh.setEnabled(True)
            self.kv_updated[1].setText(f"读取失败: {err[:32]}")
            self.kv_updated[1].setStyleSheet("color: #f06565;")
        elif tag == "order":
            self.btn_submit.setEnabled(True)
            self.lbl_order_status.setText(f"下单失败: {err}")
            QMessageBox.warning(self, "下单失败", err)
