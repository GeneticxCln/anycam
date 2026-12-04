"""Modern broadcast-studio UI primitives: crisp vector icons and segmented LED meters."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QCheckBox, QWidget


def studio_icon(name: str, color: str = "#cbd5e1", size: int = 20) -> QIcon:
    """Render a crisp 2x HiDPI anti-aliased line icon with QPainter."""
    dpr = 2
    px = max(12, int(size)) * dpr
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(dpr)

    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    s = float(size)
    u = s / 24.0  # 24x24 virtual icon grid
    pen = QPen(QColor(color), max(1.4, 1.75 * u))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    def pt(x: float, y: float) -> QPointF:
        return QPointF(x * u, y * u)

    def rect(x: float, y: float, w: float, h: float) -> QRectF:
        return QRectF(x * u, y * u, w * u, h * u)

    if name == "sources":
        # Stacked layers diamond
        top = QPainterPath()
        top.moveTo(pt(12, 3))
        top.lineTo(pt(21, 8))
        top.lineTo(pt(12, 13))
        top.lineTo(pt(3, 8))
        top.closeSubpath()
        p.drawPath(top)
        mid = QPainterPath()
        mid.moveTo(pt(3, 12.5))
        mid.lineTo(pt(12, 17.5))
        mid.lineTo(pt(21, 12.5))
        p.drawPath(mid)
        bot = QPainterPath()
        bot.moveTo(pt(3, 17))
        bot.lineTo(pt(12, 22))
        bot.lineTo(pt(21, 17))
        p.drawPath(bot)
    elif name == "layouts":
        # Split grid layout
        p.drawRoundedRect(rect(3.5, 4, 17, 16), 2.5 * u, 2.5 * u)
        p.drawLine(pt(11, 4), pt(11, 20))
        p.drawLine(pt(11, 12), pt(20.5, 12))
    elif name == "effects":
        # Sparkles
        star = QPainterPath()
        star.moveTo(pt(12, 3))
        star.quadTo(pt(12, 11), pt(20, 12))
        star.quadTo(pt(12, 13), pt(12, 21))
        star.quadTo(pt(12, 13), pt(4, 12))
        star.quadTo(pt(12, 11), pt(12, 3))
        p.drawPath(star)
        p.drawLine(pt(19, 4), pt(19, 7))
        p.drawLine(pt(17.5, 5.5), pt(20.5, 5.5))
        p.drawLine(pt(5.5, 17.5), pt(5.5, 19.5))
        p.drawLine(pt(4.5, 18.5), pt(6.5, 18.5))
    elif name == "stage":
        # Framed backdrop landscape
        p.drawRoundedRect(rect(3, 4.5, 18, 15), 2.5 * u, 2.5 * u)
        p.drawEllipse(rect(7, 8, 2.8, 2.8))
        hill = QPainterPath()
        hill.moveTo(pt(4, 17.5))
        hill.lineTo(pt(9.5, 12.5))
        hill.lineTo(pt(13.5, 16))
        hill.lineTo(pt(16.5, 13))
        hill.lineTo(pt(20.5, 17))
        p.drawPath(hill)
    elif name == "scenes":
        # Clapperboard / scenes deck
        p.drawRoundedRect(rect(3.5, 5, 17, 14), 2.5 * u, 2.5 * u)
        p.drawLine(pt(3.5, 10), pt(20.5, 10))
        p.drawLine(pt(8.5, 5), pt(7, 10))
        p.drawLine(pt(14.5, 5), pt(13, 10))
    elif name == "audio":
        # 3 vertical mixer sliders
        for x, knob_y in ((6.5, 9), (12, 15), (17.5, 10.5)):
            p.drawLine(pt(x, 4), pt(x, knob_y - 2.2))
            p.drawLine(pt(x, knob_y + 2.2), pt(x, 20))
            p.drawEllipse(rect(x - 2, knob_y - 2, 4, 4))
    elif name == "draw":
        # Minimalist pen
        p.drawLine(pt(16.5, 4.5), pt(19.5, 7.5))
        pen_path = QPainterPath()
        pen_path.moveTo(pt(5, 19))
        pen_path.lineTo(pt(6.5, 14.5))
        pen_path.lineTo(pt(16.5, 4.5))
        pen_path.lineTo(pt(19.5, 7.5))
        pen_path.lineTo(pt(9.5, 17.5))
        pen_path.closeSubpath()
        p.drawPath(pen_path)
    elif name == "phone":
        p.drawRoundedRect(rect(6.5, 2.8, 11, 18.4), 2.2 * u, 2.2 * u)
        p.drawLine(pt(10.5, 18.2), pt(13.5, 18.2))
    elif name == "guests":
        # Two-person remote guest silhouette + link dot
        p.drawEllipse(rect(5.5, 4.5, 5.2, 5.2))
        p.drawArc(rect(2.8, 11.2, 10.6, 8.6), 0, 180 * 16)
        p.drawEllipse(rect(13.8, 5.8, 4.4, 4.4))
        p.drawArc(rect(12.2, 11.8, 8.6, 7.6), 0, 180 * 16)
    elif name == "settings":
        # Clean gear
        p.drawEllipse(rect(8.8, 8.8, 6.4, 6.4))
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            x1 = 12 + math.cos(rad) * 6.4
            y1 = 12 + math.sin(rad) * 6.4
            x2 = 12 + math.cos(rad) * 9.2
            y2 = 12 + math.sin(rad) * 9.2
            p.drawLine(pt(x1, y1), pt(x2, y2))
    elif name == "select":
        arrow = QPainterPath()
        arrow.moveTo(pt(5.5, 4.5))
        arrow.lineTo(pt(18.5, 11.5))
        arrow.lineTo(pt(12.2, 13.0))
        arrow.lineTo(pt(9.5, 19.0))
        arrow.closeSubpath()
        p.drawPath(arrow)
    elif name == "crop":
        p.drawLine(pt(7, 3.5), pt(7, 17))
        p.drawLine(pt(7, 17), pt(20.5, 17))
        p.drawLine(pt(3.5, 7), pt(17, 7))
        p.drawLine(pt(17, 7), pt(17, 20.5))
    elif name == "snapshot":
        p.drawRoundedRect(rect(3, 6.5, 18, 13), 2.5 * u, 2.5 * u)
        p.drawEllipse(rect(8.5, 9.5, 7, 7))
        p.drawLine(pt(8.5, 6.5), pt(9.8, 4.2))
        p.drawLine(pt(9.8, 4.2), pt(14.2, 4.2))
        p.drawLine(pt(14.2, 4.2), pt(15.5, 6.5))
    elif name == "multiview":
        p.drawRoundedRect(rect(3.5, 4, 7.2, 7.2), 1.6 * u, 1.6 * u)
        p.drawRoundedRect(rect(13.3, 4, 7.2, 7.2), 1.6 * u, 1.6 * u)
        p.drawRoundedRect(rect(3.5, 13.2, 7.2, 7.2), 1.6 * u, 1.6 * u)
        p.drawRoundedRect(rect(13.3, 13.2, 7.2, 7.2), 1.6 * u, 1.6 * u)
    elif name == "fullscreen":
        for sx, sy, dx, dy in (
            (4, 4, 1, 1), (20, 4, -1, 1), (4, 20, 1, -1), (20, 20, -1, -1)
        ):
            p.drawLine(pt(sx, sy), pt(sx + dx * 4.5, sy))
            p.drawLine(pt(sx, sy), pt(sx, sy + dy * 4.5))
    elif name in ("mic", "mic_off"):
        p.drawRoundedRect(rect(9, 3.5, 6, 10), 3 * u, 3 * u)
        arc = QPainterPath()
        arc.arcMoveTo(rect(6, 7.5, 12, 9), 180)
        arc.arcTo(rect(6, 7.5, 12, 9), 180, 180)
        p.drawPath(arc)
        p.drawLine(pt(12, 16.5), pt(12, 20.5))
        p.drawLine(pt(9, 20.5), pt(15, 20.5))
        if name == "mic_off":
            p.drawLine(pt(4.5, 4.5), pt(19.5, 19.5))
    elif name == "desktop":
        p.drawRoundedRect(rect(3.5, 4.5, 17, 11.5), 2 * u, 2 * u)
        p.drawLine(pt(9, 19.5), pt(15, 19.5))
        p.drawLine(pt(12, 16), pt(12, 19.5))
    elif name == "music":
        p.drawLine(pt(9.5, 17.5), pt(9.5, 6.5))
        p.drawLine(pt(18.5, 15.5), pt(18.5, 4.5))
        p.drawLine(pt(9.5, 6.5), pt(18.5, 4.5))
        p.drawEllipse(rect(5.5, 15.5, 4, 3.6))
        p.drawEllipse(rect(14.5, 13.5, 4, 3.6))
    elif name in ("volume", "volume_off"):
        sp = QPainterPath()
        sp.moveTo(pt(4, 9.5))
        sp.lineTo(pt(8, 9.5))
        sp.lineTo(pt(12.5, 5.5))
        sp.lineTo(pt(12.5, 18.5))
        sp.lineTo(pt(8, 14.5))
        sp.lineTo(pt(4, 14.5))
        sp.closeSubpath()
        p.drawPath(sp)
        if name == "volume":
            w1 = QPainterPath()
            w1.arcMoveTo(rect(13.5, 9, 4, 6), 55)
            w1.arcTo(rect(13.5, 9, 4, 6), 55, -110)
            p.drawPath(w1)
            w2 = QPainterPath()
            w2.arcMoveTo(rect(15, 6.5, 6, 11), 55)
            w2.arcTo(rect(15, 6.5, 6, 11), 55, -110)
            p.drawPath(w2)
        else:
            p.drawLine(pt(15.5, 9.5), pt(20, 14.5))
            p.drawLine(pt(20, 9.5), pt(15.5, 14.5))
    elif name == "play":
        tri = QPainterPath()
        tri.moveTo(pt(7, 5))
        tri.lineTo(pt(19, 12))
        tri.lineTo(pt(7, 19))
        tri.closeSubpath()
        p.drawPath(tri)
    elif name == "stop":
        p.drawRoundedRect(rect(6, 6, 12, 12), 2 * u, 2 * u)
    elif name == "broadcast":
        # Center broadcast dot + concentric radio waves
        p.setBrush(QColor(color))
        p.drawEllipse(rect(10.2, 10.2, 3.6, 3.6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for rad in (5.2, 8.6):
            box = rect(12 - rad, 12 - rad, rad * 2, rad * 2)
            left = QPainterPath()
            left.arcMoveTo(box, 135)
            left.arcTo(box, 135, 90)
            p.drawPath(left)
            right = QPainterPath()
            right.arcMoveTo(box, 45)
            right.arcTo(box, 45, -90)
            p.drawPath(right)
    elif name == "widgets":
        # Rounded widget card with crisp T typography glyph inside
        p.drawRoundedRect(rect(3.2, 4.2, 17.6, 15.6), 3.0 * u, 3.0 * u)
        p.drawLine(pt(8.0, 9.2), pt(16.0, 9.2))
        p.drawLine(pt(12.0, 9.2), pt(12.0, 16.0))
        p.drawLine(pt(9.8, 16.0), pt(14.2, 16.0))
    elif name == "soundboard":
        # 3x3 Stream Deck soundboard pad grid
        for r in range(3):
            for c in range(3):
                p.drawRoundedRect(rect(3.5 + c * 6.1, 3.5 + r * 6.1, 4.6, 4.6), 1.2 * u, 1.2 * u)

    p.end()
    return QIcon(pixmap)


_PLATFORM_BADGE_BG: dict[str, str] = {
    "youtube": "#FF0000",
    "twitch": "#9146FF",
    "tiktok": "#111318",
    "kick": "#0B0E0F",
    "facebook": "#1877F2",
    "instagram": "#E1306C",
    "x": "#0F1419",
    "rumble": "#85C742",
    "custom": "#475569",
}

_STATUS_DOT_COLORS: dict[str, str] = {
    "live": "#22c55e",
    "connecting": "#f59e0b",
    "waiting": "#f59e0b",
    "failed": "#f43f5e",
}


def platform_badge_icon(
    platform_id: str,
    size: int = 18,
    *,
    active: bool = True,
    status: str = "",
) -> QIcon:
    """Render a crisp 2x HiDPI rounded brand badge icon for any streaming platform."""
    pid = (platform_id or "custom").strip().lower()
    dpr = 2
    s = max(14, int(size))
    pixmap = QPixmap(s * dpr, s * dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(dpr)

    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    u = s / 24.0
    bg_hex = _PLATFORM_BADGE_BG.get(pid, _PLATFORM_BADGE_BG["custom"])
    bg = QColor(bg_hex)
    if not active:
        bg.setAlpha(155)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(QRectF(1 * u, 1 * u, 22 * u, 22 * u), 5.5 * u, 5.5 * u)

    def pt(x: float, y: float) -> QPointF:
        return QPointF(x * u, y * u)

    def r(x: float, y: float, w: float, h: float) -> QRectF:
        return QRectF(x * u, y * u, w * u, h * u)

    if pid == "youtube":
        # Crisp white play triangle
        tri = QPainterPath()
        tri.moveTo(pt(9.5, 7.6))
        tri.lineTo(pt(16.8, 12.0))
        tri.lineTo(pt(9.5, 16.4))
        tri.closeSubpath()
        p.setBrush(QColor("#ffffff"))
        p.drawPath(tri)
    elif pid == "twitch":
        # Classic speech-bubble outline + two eyes
        p.setBrush(QColor("#ffffff"))
        bubble = QPainterPath()
        bubble.moveTo(pt(6.2, 5.4))
        bubble.lineTo(pt(18.5, 5.4))
        bubble.lineTo(pt(18.5, 14.2))
        bubble.lineTo(pt(15.2, 17.5))
        bubble.lineTo(pt(11.6, 17.5))
        bubble.lineTo(pt(9.0, 19.6))
        bubble.lineTo(pt(9.0, 17.5))
        bubble.lineTo(pt(6.2, 17.5))
        bubble.closeSubpath()
        p.drawPath(bubble)
        p.setBrush(QColor("#9146FF"))
        p.drawRect(r(10.5, 8.6, 1.7, 4.2))
        p.drawRect(r(14.2, 8.6, 1.7, 4.2))
    elif pid == "tiktok":
        # Dual-tone cyan/magenta + white musical note glyph
        def _draw_note(dx: float, dy: float, col: str) -> None:
            pen = QPen(QColor(col), 2.2 * u)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(pt(13.2 + dx, 6.2 + dy), pt(13.2 + dx, 15.2 + dy))
            hook = QPainterPath()
            hook.moveTo(pt(13.2 + dx, 6.4 + dy))
            hook.quadTo(pt(14.5 + dx, 9.8 + dy), pt(17.6 + dx, 9.8 + dy))
            p.drawPath(hook)
            loop = QPainterPath()
            loop.arcMoveTo(r(7.2 + dx, 12.2 + dy, 6.0, 6.0), 40)
            loop.arcTo(r(7.2 + dx, 12.2 + dy, 6.0, 6.0), 40, 290)
            p.drawPath(loop)

        _draw_note(-0.9, -0.7, "#25F4EE")
        _draw_note(0.9, 0.7, "#FE2C55")
        _draw_note(0.0, 0.0, "#FFFFFF")
    elif pid == "kick":
        # Bold neon-green K block
        pen = QPen(QColor("#53FC18"), 2.7 * u)
        pen.setCapStyle(Qt.PenCapStyle.SquareCap)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        p.setPen(pen)
        p.drawLine(pt(8.2, 6.4), pt(8.2, 17.6))
        p.drawLine(pt(15.8, 6.8), pt(10.2, 12.0))
        p.drawLine(pt(10.2, 12.0), pt(16.0, 17.4))
    elif pid == "facebook":
        font = QFont("Sans", max(7, int(round(s * 0.62))), QFont.Weight.Bold)
        p.setFont(font)
        p.setPen(QColor("#ffffff"))
        p.drawText(QRectF(0, 0.5 * u, s, s), Qt.AlignmentFlag.AlignCenter, "f")
    elif pid == "instagram":
        pen = QPen(QColor("#ffffff"), 1.75 * u)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r(5.8, 5.8, 12.4, 12.4), 3.4 * u, 3.4 * u)
        p.drawEllipse(r(9.0, 9.0, 6.0, 6.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(r(15.2, 7.6, 1.8, 1.8))
    elif pid == "x":
        pen = QPen(QColor("#ffffff"), 2.1 * u)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(pt(7.2, 6.8), pt(16.8, 17.2))
        p.drawLine(pt(16.8, 6.8), pt(7.2, 17.2))
    elif pid == "rumble":
        font = QFont("Sans", max(7, int(round(s * 0.56))), QFont.Weight.Black)
        p.setFont(font)
        p.setPen(QColor("#ffffff"))
        p.drawText(QRectF(0, 0.2 * u, s, s), Qt.AlignmentFlag.AlignCenter, "R")
    else:
        # Custom RTMP/SRT broadcast icon
        pen = QPen(QColor("#ffffff"), 1.7 * u)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(r(10.4, 10.4, 3.2, 3.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for rad in (4.8, 7.8):
            box = r(12 - rad, 12 - rad, rad * 2, rad * 2)
            p1 = QPainterPath()
            p1.arcMoveTo(box, 135)
            p1.arcTo(box, 135, 90)
            p.drawPath(p1)
            p2 = QPainterPath()
            p2.arcMoveTo(box, 45)
            p2.arcTo(box, 45, -90)
            p.drawPath(p2)

    # Optional live-broadcast status dot overlay
    dot_hex = _STATUS_DOT_COLORS.get(status, "")
    if dot_hex:
        p.setPen(Qt.PenStyle.NoPen)
        dot = r(15.5, 15.5, 7.2, 7.2)
        p.setBrush(QColor("#0b0d12"))
        p.drawEllipse(dot.adjusted(-1.0 * u, -1.0 * u, 1.0 * u, 1.0 * u))
        p.setBrush(QColor(dot_hex))
        p.drawEllipse(dot)

    p.end()
    return QIcon(pixmap)


class ToggleSwitch(QCheckBox):
    """Compact studio pill toggle switch (QCheckBox subclass for native API & a11y)."""

    def __init__(self, parent: QWidget | None = None, *, accent: str = "#38bdf8") -> None:
        super().__init__(parent)
        self._accent = QColor(accent)
        self._off_bg = QColor("#334155")
        self._knob = QColor("#ffffff")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(36, 20)

    def set_colors(self, accent: str, off_bg: str = "#334155") -> None:
        self._accent = QColor(accent)
        self._off_bg = QColor(off_bg)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(36, 20)

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        track = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
        rad = track.height() / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        bg = QColor(self._accent if self.isChecked() else self._off_bg)
        if not self.isEnabled():
            bg.setAlpha(110)
        p.setBrush(bg)
        p.drawRoundedRect(track, rad, rad)
        knob_d = track.height() - 4.0
        kx = (track.right() - knob_d - 2.0) if self.isChecked() else (track.left() + 2.0)
        ky = track.top() + 2.0
        p.setBrush(self._knob)
        p.drawEllipse(QRectF(kx, ky, knob_d, knob_d))
        p.end()


class LedMeterWidget(QWidget):
    """Compact broadcast-style segmented horizontal dB LED level meter."""

    SEGMENTS = 12

    def __init__(self, parent: QWidget | None = None, *, segments: int = SEGMENTS) -> None:
        super().__init__(parent)
        self._segments = max(6, int(segments))
        self._db = -60.0
        self._off_color = QColor("#1f2937")
        self._border_color = QColor("#111827")
        self.setMinimumSize(72, 12)
        self.setFixedHeight(12)

    def sizeHint(self) -> QSize:
        return QSize(96, 12)

    def set_theme_colors(self, off_hex: str, border_hex: str) -> None:
        self._off_color = QColor(off_hex)
        self._border_color = QColor(border_hex)
        self.update()

    def setValue(self, value: int) -> None:
        """Accept -60..0 dB (same contract as QProgressBar in AudioPanelMixin)."""
        clamped = max(-60.0, min(0.0, float(value)))
        if abs(clamped - self._db) >= 0.4:
            self._db = clamped
            self.update()

    def value(self) -> int:
        return int(round(self._db))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = self.width()
        h = self.height()
        gap = 2.0
        n = self._segments
        seg_w = max(2.0, (w - gap * (n - 1)) / n)
        seg_h = max(4.0, h - 2.0)
        y = (h - seg_h) / 2.0
        # Map -60..0 dB onto 0..n lit segments
        ratio = max(0.0, min(1.0, (self._db + 60.0) / 60.0))
        lit = int(round(ratio * n)) if self._db > -59.5 else 0

        painter.setPen(Qt.PenStyle.NoPen)
        for idx in range(n):
            x = idx * (seg_w + gap)
            if idx < lit:
                frac = (idx + 1) / n
                if frac <= 0.65:
                    color = QColor("#22c55e")
                elif frac <= 0.85:
                    color = QColor("#facc15")
                else:
                    color = QColor("#f43f5e")
            else:
                color = self._off_color
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(x, y, seg_w, seg_h), 1.8, 1.8)
        painter.end()
