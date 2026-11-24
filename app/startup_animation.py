"""Silky 5-phase startup reveal animation for CryptoQuant."""

from __future__ import annotations

import math

from PySide6.QtCore import QElapsedTimer, QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

TOTAL_DURATION_MS = 3350.0


def _clamp01(val: float) -> float:
    return 0.0 if val <= 0.0 else (1.0 if val >= 1.0 else val)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _ease_out_cubic(t: float) -> float:
    u = 1.0 - _clamp01(t)
    return 1.0 - u * u * u


def _ease_in_out_quint(t: float) -> float:
    x = _clamp01(t)
    if x < 0.5:
        return 16.0 * x * x * x * x * x
    u = -2.0 * x + 2.0
    return 1.0 - (u * u * u * u * u) / 2.0


def _ease_out_back(t: float) -> float:
    x = _clamp01(t)
    c1 = 1.70158
    c3 = c1 + 1.0
    u = x - 1.0
    return 1.0 + c3 * u * u * u + c1 * u * u


class StartupRevealOverlay(QWidget):
    """Frameless in-window animated reveal curtain: corners -> assemble -> glass+title -> dock -> radial reveal."""

    finished = Signal()

    def __init__(self, owner: QWidget, *, duration_ms: float = TOTAL_DURATION_MS, auto_start: bool = True) -> None:
        super().__init__(owner)
        self._owner = owner
        self._duration_ms = max(400.0, float(duration_ms))
        self._elapsed_ms: float = 0.0
        self._clock = QElapsedTimer()
        self._completed = False

        self.setObjectName("StartupRevealOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setGeometry(owner.rect())
        owner.installEventFilter(self)

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._on_tick)

        if auto_start:
            self.start()

    def start(self) -> None:
        self._completed = False
        self._elapsed_ms = 0.0
        self._clock.start()
        self.setGeometry(self._owner.rect())
        self.show()
        self.raise_()
        self._timer.start()
        self.update()

    def set_progress_ms(self, ms: float) -> None:
        """Set explicit animation timestamp (useful for deterministic screenshot/unit tests)."""
        self._elapsed_ms = max(0.0, float(ms))
        self.update()

    def stop_and_finish(self) -> None:
        if self._completed:
            return
        self._completed = True
        self._timer.stop()
        try:
            self._owner.removeEventFilter(self)
        except Exception:  # noqa: BLE001
            pass
        self.hide()
        self.finished.emit()
        self.deleteLater()

    def _on_tick(self) -> None:
        self._elapsed_ms = float(self._clock.elapsed())
        if self._elapsed_ms >= self._duration_ms:
            self.stop_and_finish()
            return
        self.update()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._owner and event.type() == QEvent.Type.Resize:
            self.setGeometry(self._owner.rect())
        return False

    def mousePressEvent(self, event) -> None:  # noqa: N802
        # Clicking lets urgent traders jump straight to the live workspace without waiting
        self.stop_and_finish()
        event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Space, Qt.Key.Key_Return):
            self.stop_and_finish()
            event.accept()
            return
        super().keyPressEvent(event)

    def _target_logo_rect(self, size: QSize) -> QRectF:
        """Locate live top-left sidebar logo coordinates inside owner, or clean fallback."""
        logo = getattr(self._owner, "sidebar_logo", None)
        if logo is not None and logo.isVisibleTo(self._owner) and logo.width() >= 20:
            tl = logo.mapTo(self._owner, QPoint(0, 0))
            if tl.x() >= 0 and tl.y() >= 0:
                return QRectF(float(tl.x()), float(tl.y()), float(logo.width()), float(logo.height()))
        return QRectF(16.0, 56.0, 56.0, 56.0)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.render_frame(painter, QRectF(self.rect()), self._elapsed_ms, self._target_logo_rect(self.size()))
        painter.end()

    @staticmethod
    def render_frame_to_image(ms: float, size: QSize | None = None, owner: QWidget | None = None) -> QImage:
        """Render a single animation frame offscreen cleanly for visual/pixel tests."""
        sz = size or QSize(1280, 800)
        img = QImage(sz, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        target = QRectF(16.0, 56.0, 56.0, 56.0)
        if owner is not None:
            logo = getattr(owner, "sidebar_logo", None)
            if logo is not None and logo.width() >= 20:
                tl = logo.mapTo(owner, QPoint(0, 0))
                target = QRectF(float(max(12, tl.x())), float(max(44, tl.y())), float(logo.width()), float(logo.height()))
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        StartupRevealOverlay.render_frame(p, QRectF(QRect(QPoint(0, 0), sz)), ms, target)
        p.end()
        return img

    @staticmethod
    def _draw_glass_tile(
        p: QPainter,
        rect: QRectF,
        glass_strength: float,
        sheen_pos: float,
        radius_ratio: float = 28.0 / 128.0,
        tile_alpha: float = 1.0,
    ) -> None:
        """Draw the dynamic frosted liquid-glass rounded container behind the 5 squares."""
        rx = rect.width() * radius_ratio
        if glass_strength > 0.01:
            for idx, (spread, alpha) in enumerate(((14.0, 22), (6.0, 34), (2.0, 42))):
                shadow_r = rect.adjusted(-spread * 0.4, -spread * 0.1 + idx * 2.0, spread * 0.4, spread * 0.8 + idx * 2.0)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(15, 23, 42, int(alpha * glass_strength * tile_alpha)))
                p.drawRoundedRect(shadow_r, rx + spread * 0.3, rx + spread * 0.3)

        p.setPen(Qt.PenStyle.NoPen)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, QColor(255, 255, 255, int(252 * tile_alpha)))
        grad.setColorAt(0.55, QColor(246, 249, 252, int((255 - 12 * glass_strength) * tile_alpha)))
        grad.setColorAt(1.0, QColor(235, 241, 248, int((255 - 16 * glass_strength) * tile_alpha)))
        p.setBrush(grad)
        p.drawRoundedRect(rect, rx, rx)

        if glass_strength > 0.01:
            clip_path = QPainterPath()
            clip_path.addRoundedRect(rect, rx, rx)
            p.save()
            p.setClipPath(clip_path)

            # Diagonal specular glass highlight sweep
            sx = rect.left() + rect.width() * sheen_pos
            sheen = QLinearGradient(
                QPointF(sx - rect.width() * 0.45, rect.top()),
                QPointF(sx + rect.width() * 0.45, rect.bottom()),
            )
            sheen.setColorAt(0.0, QColor(255, 255, 255, 0))
            sheen.setColorAt(0.5, QColor(255, 255, 255, int(175 * glass_strength * tile_alpha)))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(rect, sheen)

            # Soft upper frost reflection band
            top_gloss = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.center().y()))
            top_gloss.setColorAt(0.0, QColor(255, 255, 255, int(140 * glass_strength * tile_alpha)))
            top_gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(QRectF(rect.left(), rect.top(), rect.width(), rect.height() * 0.5), top_gloss)
            p.restore()

            p.setBrush(Qt.BrushStyle.NoBrush)
            rim = QPen(QColor(203, 213, 225, int(200 * glass_strength * tile_alpha)), 1.4)
            p.setPen(rim)
            p.drawRoundedRect(rect.adjusted(0.7, 0.7, -0.7, -0.7), rx, rx)

    @staticmethod
    def render_frame(p: QPainter, bounds: QRectF, ms: float, target_rect: QRectF) -> None:
        w = max(100.0, bounds.width())
        h = max(100.0, bounds.height())
        cx = w * 0.5
        cy = h * 0.48

        t = max(0.0, float(ms))
        p5_t = _clamp01((t - 2770.0) / 580.0)
        p5_e = _ease_in_out_quint(p5_t)

        # Anchor origin for Phase 5 radial wavefront
        ox = target_rect.center().x()
        oy = target_rect.center().y()
        max_rad = math.hypot(max(ox, w - ox), max(oy, h - oy)) * 1.06

        p.save()
        # Phases 1..4: Solid white canvas; Phase 5: Circular wavefront opening from top-left logo to bottom-right
        if p5_t > 0.0:
            cur_r = _lerp(target_rect.width() * 0.52, max_rad, p5_e)
            mask = QPainterPath()
            mask.setFillRule(Qt.FillRule.OddEvenFill)
            mask.addRect(bounds)
            mask.addEllipse(QPointF(ox, oy), cur_r, cur_r)
            p.fillPath(mask, QColor("#FFFFFF"))

            # Silky frosted wavefront halo edge gliding over the live theme
            halo = QRadialGradient(ox, oy, cur_r + 18.0)
            inner_stop = max(0.0, (cur_r - 12.0) / max(1.0, cur_r + 18.0))
            mid_stop = max(inner_stop, cur_r / max(1.0, cur_r + 18.0))
            halo.setColorAt(0.0, QColor(255, 255, 255, 0))
            halo.setColorAt(inner_stop, QColor(255, 255, 255, 0))
            halo.setColorAt(mid_stop, QColor(255, 255, 255, int(145 * (1.0 - p5_t * 0.7))))
            halo.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(ox, oy), cur_r + 18.0, cur_r + 18.0)
        else:
            p.fillRect(bounds, QColor("#FFFFFF"))

        # Phase timeline weights
        p1_t = _clamp01(t / 570.0)
        p2_t = _clamp01((t - 570.0) / 760.0)
        p3_t = _clamp01((t - 1330.0) / 820.0)
        p4_t = _clamp01((t - 2150.0) / 620.0)

        p2_e = _ease_in_out_quint(p2_t)
        p3_scale_e = _ease_out_cubic(_clamp01(p3_t / 0.55))
        p4_e = _ease_in_out_quint(p4_t)

        # Logo container center & size across phases
        base_size = min(136.0, min(w, h) * 0.22)
        mid_size = base_size * 0.76
        dock_size = float(target_rect.width())

        if t < 1330.0:
            cur_cx, cur_cy = cx, cy
            cur_size = base_size
        elif t < 2150.0:
            cur_cx, cur_cy = cx, cy
            cur_size = _lerp(base_size, mid_size, p3_scale_e)
        elif t < 2770.0:
            cur_cx = _lerp(cx, ox, p4_e)
            cur_cy = _lerp(cy, oy, p4_e)
            cur_size = _lerp(mid_size, dock_size, p4_e)
        else:
            cur_cx, cur_cy = ox, oy
            cur_size = dock_size

        # Glass material appears smoothly in Phase 3, stays crisp while gliding in Phase 4, fades seamlessly in Phase 5
        glass_strength = (
            _ease_out_cubic(_clamp01((t - 1340.0) / 360.0))
            * (1.0 - 0.85 * p4_e)
            * (1.0 - p5_t)
        )
        sheen_pos = _lerp(-0.4, 1.5, _clamp01((t - 1390.0) / 920.0))
        logo_alpha = 1.0 - _clamp01((t - 2820.0) / 270.0)

        # Draw frosted liquid-glass tile behind assembled icon (once corners converge near center)
        if t >= 1300.0 and logo_alpha > 0.01:
            tile_in = _ease_out_cubic(_clamp01((t - 1300.0) / 280.0))
            cur_rect = QRectF(cur_cx - cur_size * 0.5, cur_cy - cur_size * 0.5, cur_size, cur_size)
            StartupRevealOverlay._draw_glass_tile(
                p,
                cur_rect,
                glass_strength=glass_strength,
                sheen_pos=sheen_pos,
                tile_alpha=logo_alpha * tile_in,
            )

        # 5 Black squares geometry
        pitch = 26.0 / 128.0
        unit_scale = 24.0 / 128.0
        corner_margin_x = max(56.0, min(96.0, w * 0.075))
        corner_margin_y = max(56.0, min(96.0, h * 0.095))
        corner_sq_size = max(28.0, min(42.0, min(w, h) * 0.052))

        corners = (
            (corner_margin_x, corner_margin_y, -pitch, -pitch, 0.0),
            (w - corner_margin_x, corner_margin_y, +pitch, -pitch, 0.12),
            (corner_margin_x, h - corner_margin_y, -pitch, +pitch, 0.24),
            (w - corner_margin_x, h - corner_margin_y, +pitch, +pitch, 0.36),
        )

        block_color = QColor("#09090B")
        if logo_alpha > 0.01:
            # Four corner blocks: materialize at corners -> glide smoothly into assembled logo
            for idx, (kx, ky, dx_r, dy_r, stagger) in enumerate(corners):
                appear_t = _clamp01((p1_t - stagger * 0.45) / 0.55)
                appear_e = _ease_out_back(appear_t)
                alpha_k = _ease_out_cubic(appear_t) * logo_alpha
                if alpha_k <= 0.005:
                    continue

                tx_pos = cur_cx + dx_r * cur_size
                ty_pos = cur_cy + dy_r * cur_size
                # Gentle curved trajectory during Phase 2 inward glide
                arc = math.sin(p2_e * math.pi) * (14.0 if idx in (0, 3) else -14.0) * (1.0 if p2_t < 1.0 else 0.0)
                bx = _lerp(kx, tx_pos, p2_e) + arc
                by = _lerp(ky, ty_pos, p2_e) - arc * 0.45

                assembled_sq = cur_size * unit_scale
                b_size = _lerp(corner_sq_size * appear_e, assembled_sq, p2_e)
                col = QColor(block_color)
                col.setAlpha(int(round(255 * alpha_k)))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawRect(QRectF(bx - b_size * 0.5, by - b_size * 0.5, b_size, b_size))

            # Center 5th square: emerges after corners appear (Phase 2 start), scales cleanly into logo center
            center_t = _clamp01((t - 530.0) / 380.0)
            if center_t > 0.0:
                center_scale = _ease_out_back(center_t)
                c_alpha = _ease_out_cubic(center_t) * logo_alpha
                assembled_sq = cur_size * unit_scale
                start_center_sq = corner_sq_size * 0.92
                c_size = _lerp(start_center_sq, assembled_sq, p2_e) * (center_scale if p2_t < 0.5 else 1.0)
                col = QColor(block_color)
                col.setAlpha(int(round(255 * c_alpha)))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawRect(QRectF(cur_cx - c_size * 0.5, cur_cy - c_size * 0.5, c_size, c_size))

        # Brand wordmark "CryptoQuant" in bold below assembled glass icon (Phase 3 fade-in -> fade-out before dock)
        if 1370.0 <= t <= 2320.0:
            if t < 1730.0:
                txt_alpha = _ease_out_cubic((t - 1370.0) / 360.0)
                y_shift = _lerp(12.0, 0.0, txt_alpha)
            elif t <= 1960.0:
                txt_alpha = 1.0
                y_shift = 0.0
            else:
                fade_out = _clamp01((t - 1960.0) / 300.0)
                txt_alpha = 1.0 - _ease_out_cubic(fade_out)
                y_shift = _lerp(0.0, -6.0, fade_out)

            if txt_alpha > 0.01:
                font = QFont("Microsoft YaHei UI", 26, QFont.Weight.Bold)
                font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
                font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
                p.setFont(font)
                tc = QColor("#09090B")
                tc.setAlpha(int(round(255 * txt_alpha)))
                p.setPen(tc)
                txt_rect = QRectF(cx - 260.0, cy + mid_size * 0.5 + 22.0 + y_shift, 520.0, 48.0)
                p.drawText(txt_rect, Qt.AlignmentFlag.AlignCenter, "CryptoQuant")

        p.restore()
