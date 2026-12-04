"""Native live broadcast widgets rendered as transparent RGBA overlays.

Each widget implements the same ``frame(t) -> np.ndarray`` + ``reconfigure(...)``
interface used by ``procedural.ProceduralSource``, so every edit (typing text,
incrementing a goal/counter, changing handles, updating Now Playing) applies
instantly on the running canvas with zero pipeline rebuilds.
"""
from __future__ import annotations

import io
import math
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from . import overlay


@dataclass(frozen=True)
class WidgetPreset:
    """Gallery metadata & default placement for a Text or Broadcast Widget."""

    kind: str
    title: str
    subtitle: str
    badge: str
    accent: str
    default_box: tuple[float, float, float, float]
    vertical_box: tuple[float, float, float, float]


WIDGET_CATALOG: tuple[WidgetPreset, ...] = (
    WidgetPreset(
        kind="text",
        title="Rich Text",
        subtitle="Styled title, caption, or callout",
        badge="Aa",
        accent="#38bdf8",
        default_box=(0.04, 0.05, 0.38, 0.13),
        vertical_box=(0.08, 0.06, 0.84, 0.09),
    ),
    WidgetPreset(
        kind="lower_third",
        title="Lower Third",
        subtitle="Animated speaker & topic card",
        badge="LT",
        accent="#f43f5e",
        default_box=(0.04, 0.78, 0.44, 0.14),
        vertical_box=(0.06, 0.78, 0.88, 0.09),
    ),
    WidgetPreset(
        kind="social",
        title="Social Callout",
        subtitle="Rotating @handle brand badges",
        badge="@",
        accent="#FE2C55",
        default_box=(0.04, 0.06, 0.30, 0.10),
        vertical_box=(0.12, 0.12, 0.76, 0.065),
    ),
    WidgetPreset(
        kind="goal",
        title="Goal Bar",
        subtitle="Live follower / sub progress bar",
        badge="%",
        accent="#22c55e",
        default_box=(0.28, 0.04, 0.44, 0.10),
        vertical_box=(0.08, 0.16, 0.84, 0.065),
    ),
    WidgetPreset(
        kind="counter",
        title="Counter / Score",
        subtitle="Live +/- stat or 2-team score",
        badge="#",
        accent="#f59e0b",
        default_box=(0.74, 0.05, 0.22, 0.11),
        vertical_box=(0.20, 0.06, 0.60, 0.065),
    ),
    WidgetPreset(
        kind="now_playing",
        title="Now Playing",
        subtitle="Live Spotify / MPRIS / Music card",
        badge="♪",
        accent="#a855f7",
        default_box=(0.04, 0.83, 0.34, 0.11),
        vertical_box=(0.08, 0.86, 0.84, 0.065),
    ),
    WidgetPreset(
        kind="timer",
        title="Countdown Timer",
        subtitle="Starting soon / break timer",
        badge="05",
        accent="#ef4444",
        default_box=(0.76, 0.05, 0.20, 0.11),
        vertical_box=(0.26, 0.14, 0.48, 0.065),
    ),
    WidgetPreset(
        kind="clock",
        title="Live Clock",
        subtitle="Real-time clock badge",
        badge="12",
        accent="#0ea5e9",
        default_box=(0.78, 0.05, 0.18, 0.09),
        vertical_box=(0.30, 0.05, 0.40, 0.05),
    ),
    WidgetPreset(
        kind="ticker",
        title="News Ticker",
        subtitle="Smooth scrolling announcement bar",
        badge=">>",
        accent="#6366f1",
        default_box=(0.0, 0.91, 1.0, 0.08),
        vertical_box=(0.0, 0.92, 1.0, 0.05),
    ),
    WidgetPreset(
        kind="qr",
        title="QR Code Card",
        subtitle="Scannable link / tip / Discord QR",
        badge="QR",
        accent="#e2e8f0",
        default_box=(0.80, 0.66, 0.17, 0.29),
        vertical_box=(0.66, 0.72, 0.28, 0.20),
    ),
    WidgetPreset(
        kind="alert_banner",
        title="Celebration Alert",
        subtitle="Animated New Year / event banner",
        badge="★",
        accent="#facc15",
        default_box=(0.24, 0.08, 0.52, 0.14),
        vertical_box=(0.06, 0.12, 0.88, 0.085),
    ),
    WidgetPreset(
        kind="live_badge",
        title="Live Status Pill",
        subtitle="Pulsing LIVE / ON AIR status badge",
        badge="●",
        accent="#f43f5e",
        default_box=(0.04, 0.05, 0.18, 0.075),
        vertical_box=(0.06, 0.05, 0.38, 0.048),
    ),
    WidgetPreset(
        kind="visualizer",
        title="Cava Visualizer",
        subtitle="Audio-reactive Cava bars, wave & rings",
        badge="ılı",
        accent="#22d3ee",
        default_box=(0.28, 0.78, 0.44, 0.15),
        vertical_box=(0.08, 0.80, 0.84, 0.10),
    ),
    WidgetPreset(
        kind="disco_ball",
        title="Disco Globe",
        subtitle="Audio-reactive spinning mirror ball & lights",
        badge="✦",
        accent="#facc15",
        default_box=(0.74, 0.02, 0.22, 0.36),
        vertical_box=(0.64, 0.03, 0.32, 0.20),
    ),
    WidgetPreset(
        kind="countdown_banner",
        title="Event Countdown",
        subtitle="New Year / event flip-tile timer",
        badge="NY",
        accent="#f59e0b",
        default_box=(0.26, 0.05, 0.48, 0.15),
        vertical_box=(0.06, 0.10, 0.88, 0.095),
    ),
    WidgetPreset(
        kind="neon_sign",
        title="Neon Tube Sign",
        subtitle="Audio-reactive glowing neon wall sign",
        badge="⚡",
        accent="#ff2e93",
        default_box=(0.04, 0.04, 0.34, 0.13),
        vertical_box=(0.10, 0.08, 0.80, 0.08),
    ),
    WidgetPreset(
        kind="vinyl_deck",
        title="DJ Vinyl Deck",
        subtitle="Spinning vinyl turntable synced to Music",
        badge="◎",
        accent="#22d3ee",
        default_box=(0.03, 0.62, 0.22, 0.35),
        vertical_box=(0.05, 0.72, 0.32, 0.20),
    ),
    WidgetPreset(
        kind="beat_ring",
        title="Beat Halo Ring",
        subtitle="Audio-reactive neon LED halo frame",
        badge="◯",
        accent="#a855f7",
        default_box=(0.35, 0.20, 0.30, 0.52),
        vertical_box=(0.18, 0.28, 0.64, 0.36),
    ),
    WidgetPreset(
        kind="vu_meter",
        title="Club VU Meter",
        subtitle="Stereo analog needle & peak LED deck",
        badge="VU",
        accent="#22c55e",
        default_box=(0.68, 0.78, 0.28, 0.17),
        vertical_box=(0.12, 0.80, 0.76, 0.11),
    ),
    WidgetPreset(
        kind="hype_meter",
        title="Party Hype Gauge",
        subtitle="Audio-reactive party energy & flame meter",
        badge="🔥",
        accent="#f97316",
        default_box=(0.04, 0.28, 0.11, 0.46),
        vertical_box=(0.82, 0.30, 0.14, 0.34),
    ),
    WidgetPreset(
        kind="web",
        title="Web Widget",
        subtitle="StreamElements / TikFinity / chat",
        badge="</>",
        accent="#14b8a6",
        default_box=(0.66, 0.14, 0.30, 0.64),
        vertical_box=(0.06, 0.54, 0.88, 0.34),
    ),
)

WIDGET_KINDS: tuple[str, ...] = tuple(w.kind for w in WIDGET_CATALOG)
NATIVE_WIDGET_KINDS: tuple[str, ...] = (
    "social", "goal", "counter", "now_playing", "qr",
    "alert_banner", "live_badge", "visualizer", "disco_ball", "countdown_banner",
    "neon_sign", "vinyl_deck", "beat_ring", "vu_meter", "hype_meter", "karaoke",
    "millionaire",
)

AUDIO_REACTIVE_SOURCES: dict[str, str] = {
    "auto": "Auto (live audio or ambient)",
    "master": "Master mix",
    "media": "Music player",
    "mic": "Microphone",
    "desktop": "Desktop audio",
    "demo": "Ambient demo",
}

WIDGET_SHAPES: dict[str, str] = {
    "rounded": "Rounded card",
    "pill": "Pill / capsule",
    "cut": "Cyber cut (chamfered)",
    "slant": "Broadcast slant",
    "glass": "Frosted glass",
    "neon": "Neon glow",
    "minimal": "Minimal / floating",
}

WIDGET_COLOR_THEMES: dict[str, dict[str, str]] = {
    "obsidian": {
        "label": "Obsidian Sky",
        "color": "#ffffff",
        "background": "#0f141de6",
        "accent": "#38bdf8",
        "accent2": "#0ea5e9",
    },
    "new_year": {
        "label": "New Year Gold",
        "color": "#fffbeb",
        "background": "#120d07eb",
        "accent": "#facc15",
        "accent2": "#f59e0b",
    },
    "neon_pulse": {
        "label": "Neon Pulse",
        "color": "#ffffff",
        "background": "#101018eb",
        "accent": "#fe2c55",
        "accent2": "#25f4ee",
    },
    "cyber": {
        "label": "Cyber Magenta",
        "color": "#fdf4ff",
        "background": "#130a24eb",
        "accent": "#e879f9",
        "accent2": "#22d3ee",
    },
    "emerald": {
        "label": "Emerald Mint",
        "color": "#ecfdf5",
        "background": "#091815eb",
        "accent": "#34d399",
        "accent2": "#10b981",
    },
    "crimson": {
        "label": "Crimson Live",
        "color": "#fff1f2",
        "background": "#1a0b10eb",
        "accent": "#f43f5e",
        "accent2": "#fb7185",
    },
    "royal": {
        "label": "Royal Violet",
        "color": "#f5f3ff",
        "background": "#120e24eb",
        "accent": "#a855f7",
        "accent2": "#6366f1",
    },
    "frost": {
        "label": "Frosted Light",
        "color": "#0f172a",
        "background": "#f8fafce6",
        "accent": "#2563eb",
        "accent2": "#0ea5e9",
    },
}

WEB_WIDGET_PRESETS: dict[str, tuple[str, str]] = {
    "Transparent chat box": (
        "body, html { background: transparent !important; overflow: hidden !important; }",
        "Strips page background for StreamElements / Streamlabs / TikFinity chat overlays.",
    ),
    "Alert box (clean)": (
        "body, html { background: transparent !important; margin: 0 !important; }",
        "Transparent full-bleed alert overlay.",
    ),
    "TikTok LIVE overlay": (
        "body, html { background: transparent !important; font-family: sans-serif !important; }",
        "Clean transparent container for TikFinity / StreamToEarn widgets.",
    ),
}


def _font(pixels: float, family: str = "", *, bold: bool = True, italic: bool = False):
    return overlay._load_font(max(8, int(round(pixels))), family, bold=bold, italic=italic)


def _norm_shape(value: Any, default: str = "rounded") -> str:
    shape = str(value or default).strip().lower()
    return shape if shape in WIDGET_SHAPES else default


def _lerp_rgb(c1: tuple[int, int, int, int], c2: tuple[int, int, int, int], frac: float) -> tuple[int, int, int]:
    f = max(0.0, min(1.0, float(frac)))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * f)),
        int(round(c1[1] + (c2[1] - c1[1]) * f)),
        int(round(c1[2] + (c2[2] - c1[2]) * f)),
    )


def _bg_with_opacity(
    bg_hex: str,
    bg_opacity: Any = None,
    default_rgba: tuple[int, int, int, int] = (15, 20, 29, 148),
) -> tuple[int, int, int, int]:
    """Parse card background color and apply explicit ``bg_opacity`` (0..100%) if set."""
    rgba = overlay.parse_color(bg_hex, default_rgba)
    if bg_opacity is None:
        return rgba
    try:
        pct = max(0.0, min(100.0, float(bg_opacity)))
    except (TypeError, ValueError):
        return rgba
    return (rgba[0], rgba[1], rgba[2], int(round(255.0 * pct / 100.0)))


def _draw_text_crisp(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    *,
    font,
    fill: tuple[int, int, int, int],
    soft_shadow: bool = True,
) -> None:
    """Draw text with a subtle drop-shadow so transparent widgets stay readable on live video."""
    if soft_shadow and text:
        sx, sy = xy
        draw.text((sx + 1.5, sy + 1.5), text, font=font, fill=(0, 0, 0, min(195, fill[3])))
    draw.text(xy, text, font=font, fill=fill)


class _AudioReactiveState:
    """Shared real-time audio energy & beat-kick tracker for Cava & Disco Globe widgets."""

    AUDIO_STALE_S = 0.65

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._channels: dict[str, tuple[float, float, float]] = {}
        self._smooth_energy: float = 0.0
        self._avg_energy: float = 0.12
        self._beat_kick: float = 0.0
        self._last_sample_t: float = -1.0

    def push_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        ch = (channel or "master").strip().lower()
        with self._lock:
            self._channels[ch] = (float(peak_db), float(rms_db), time.monotonic())

    @staticmethod
    def _db_to_energy(db: float) -> float:
        # Map -54 dB .. -2 dB smoothly to 0.0 .. 1.0 with musical perceptual curve
        if db <= -56.0:
            return 0.0
        norm = max(0.0, min(1.0, (db + 54.0) / 52.0))
        return norm ** 1.25

    def sample(self, t: float, source_mode: str = "auto", reactivity: float = 1.0) -> tuple[float, float, bool]:
        """Return ``(energy_0_1, beat_kick_0_1, is_live_audio)``."""
        mode = (source_mode or "auto").strip().lower()
        sens = max(0.3, min(2.5, float(reactivity)))
        now = time.monotonic()

        live_energy = -1.0
        if mode != "demo":
            candidates = ("media", "master", "mic", "desktop") if mode == "auto" else (mode,)
            with self._lock:
                snapshot = dict(self._channels)
            for ch in candidates:
                entry = snapshot.get(ch)
                if entry is None:
                    continue
                peak_db, rms_db, when = entry
                if now - when > self.AUDIO_STALE_S:
                    continue
                e_peak = self._db_to_energy(peak_db)
                e_rms = self._db_to_energy(rms_db)
                e = max(e_peak * 0.72 + e_rms * 0.28, e_peak * 0.85)
                if e > 0.015:
                    live_energy = max(live_energy, min(1.0, e * sens))
                    if mode != "auto":
                        break

        if live_energy >= 0.0:
            is_live = True
            target = live_energy
        elif mode in ("auto", "demo"):
            is_live = False
            # Gentle musical ambient fallback when no live audio is playing
            beat_wave = (0.5 + 0.5 * math.sin(t * 4.2)) ** 2.6
            groove = 0.24 + 0.26 * abs(math.sin(t * 2.1)) + 0.28 * beat_wave
            target = max(0.08, min(0.88, groove * min(1.3, sens)))
        else:
            is_live = True
            target = 0.0

        # Smooth fast attack / musical decay + transient beat kick
        dt = 0.04 if self._last_sample_t < 0 else max(0.005, min(0.2, abs(t - self._last_sample_t)))
        self._last_sample_t = t
        if target > self._smooth_energy:
            self._smooth_energy += (target - self._smooth_energy) * min(1.0, dt * 24.0)
        else:
            self._smooth_energy += (target - self._smooth_energy) * min(1.0, dt * 8.5)

        delta = max(0.0, target - self._avg_energy)
        self._avg_energy += (target - self._avg_energy) * min(1.0, dt * 2.8)
        kick_in = min(1.0, delta * 2.8)
        if kick_in > self._beat_kick:
            self._beat_kick = kick_in
        else:
            self._beat_kick = max(0.0, self._beat_kick - dt * 3.8)
        return max(0.0, min(1.0, self._smooth_energy)), max(0.0, min(1.0, self._beat_kick)), is_live


def _draw_widget_card(
    draw: ImageDraw.ImageDraw,
    w: int,
    h: int,
    shape: str,
    bg: tuple[int, int, int, int],
    accent: tuple[int, int, int, int],
    *,
    accent2: tuple[int, int, int, int] | None = None,
    pulse: float = 0.0,
) -> tuple[int, int]:
    """Draw a broadcast widget shell in one of ``WIDGET_SHAPES``.

    Honors ``bg[3]`` (background opacity 0..255) smoothly so users can blend
    widgets from 0% completely transparent (native to the video) up to 100%
    solid broadcast cards. Returns ``(pad_left, pad_right)`` safe margins.
    """
    shape = _norm_shape(shape)
    acc2 = accent2 or accent
    stroke = max(1, h // 42)
    glow_boost = max(0.0, min(1.0, float(pulse)))
    alpha_frac = max(0.0, min(1.0, bg[3] / 255.0))

    # Fully transparent (0% background opacity): float natively on the video!
    if bg[3] <= 2:
        if shape == "neon":
            rad = max(8, int(h * 0.22))
            draw.rounded_rectangle([2, 2, w - 3, h - 3], radius=rad,
                                   outline=(*accent[:3], int(155 + 85 * glow_boost)),
                                   width=max(2, stroke))
            inset = max(12, int(h * 0.22))
            return inset, inset
        if shape == "cut":
            chamfer = max(8, min(int(h * 0.28), w // 6))
            draw.line([(2, chamfer + 2), (chamfer + 2, 2)], fill=(*accent[:3], 225), width=max(2, stroke + 1))
            draw.line([(w - chamfer - 3, h - 3), (w - 3, h - chamfer - 3)],
                      fill=(*acc2[:3], 225), width=max(2, stroke + 1))
            inset = max(10, chamfer + 4)
            return inset, inset
        if shape == "slant":
            skew = max(10, min(int(h * 0.30), w // 7))
            stripe_w = max(5, int(h * 0.10))
            stripe = [(skew, 2), (skew + stripe_w, 2), (2 + stripe_w, h - 3), (2, h - 3)]
            draw.polygon(stripe, fill=(*accent[:3], 230))
            return skew + stripe_w + 6, skew + 8
        pad = max(8, int(h * 0.16))
        return pad, pad

    if shape == "minimal":
        bar_h = max(3, int(h * 0.055))
        pad = max(8, int(h * 0.16))
        if bg[3] > 10:
            draw.rounded_rectangle([2, 2, w - 3, h - 3], radius=max(6, int(h * 0.20)),
                                   fill=(bg[0], bg[1], bg[2], int(bg[3] * 0.55)))
        draw.rounded_rectangle([pad, h - bar_h - 2, w - pad, h - 2], radius=max(2, bar_h // 2),
                               fill=(*accent[:3], int(185 + 65 * glow_boost)))
        return pad, pad

    if shape == "pill":
        rad = max(6, h // 2)
        border_a = int((110 + 95 * glow_boost) * max(0.35, alpha_frac))
        draw.rounded_rectangle([2, 2, w - 3, h - 3], radius=rad,
                               fill=bg, outline=(*accent[:3], border_a),
                               width=max(2, stroke))
        hl_pad = max(rad // 2, 10)
        if w - 2 * hl_pad > 8:
            hl_rgb = _lerp_rgb(bg, (255, 255, 255, 255), 0.28)
            draw.line([(hl_pad, 4), (w - hl_pad, 4)], fill=(*hl_rgb, min(255, bg[3] + 35)), width=1)
        inset = max(12, int(h * 0.34))
        return inset, inset

    if shape == "cut":
        chamfer = max(8, min(int(h * 0.28), w // 6))
        pts = [
            (chamfer, 2), (w - 3, 2), (w - 3, h - chamfer - 2),
            (w - chamfer - 3, h - 3), (2, h - 3), (2, chamfer),
        ]
        border_a = int((130 + 90 * glow_boost) * max(0.40, alpha_frac))
        draw.polygon(pts, fill=bg, outline=(*accent[:3], border_a))
        draw.line([(2, chamfer + 2), (chamfer + 2, 2)], fill=(*accent[:3], 245), width=max(2, stroke + 1))
        draw.line([(w - chamfer - 3, h - 3), (w - 3, h - chamfer - 3)],
                  fill=(*acc2[:3], 245), width=max(2, stroke + 1))
        inset = max(10, chamfer + 4)
        return inset, inset

    if shape == "slant":
        skew = max(10, min(int(h * 0.30), w // 7))
        pts = [(skew, 2), (w - 3, 2), (w - skew - 3, h - 3), (2, h - 3)]
        border_a = int((125 + 85 * glow_boost) * max(0.40, alpha_frac))
        draw.polygon(pts, fill=bg, outline=(*accent[:3], border_a))
        stripe_w = max(5, int(h * 0.11))
        stripe = [(skew, 2), (skew + stripe_w, 2), (2 + stripe_w, h - 3), (2, h - 3)]
        draw.polygon(stripe, fill=(*accent[:3], 245))
        return skew + stripe_w + 6, skew + 8

    if shape == "glass":
        rad = max(8, int(h * 0.24))
        # Soft translucent video-native glass that respects bg_opacity cleanly
        glass_a = int(bg[3] * 0.72)
        glass_bg = (bg[0], bg[1], bg[2], glass_a)
        rim_a = max(48, int(135 * max(0.35, alpha_frac)))
        draw.rounded_rectangle([2, 2, w - 3, h - 3], radius=rad,
                               fill=glass_bg, outline=(255, 255, 255, rim_a), width=max(1, stroke))
        # Blended upper frost sheen (never overwrites alpha with dark holes!)
        sheen_h = max(4, int(h * 0.38))
        sheen_rgb = _lerp_rgb(bg, (255, 255, 255, 255), 0.16)
        draw.rounded_rectangle([4, 4, w - 5, sheen_h], radius=max(4, rad - 2),
                               fill=(*sheen_rgb, min(230, glass_a + 18)))
        pad = max(12, int(h * 0.24))
        draw.line([(pad, h - 4), (w - pad, h - 4)], fill=(*accent[:3], 210), width=max(2, stroke))
        return pad, pad

    if shape == "neon":
        rad = max(8, int(h * 0.22))
        for expand, alpha in ((0, int(52 + 40 * glow_boost)), (2, int(115 + 70 * glow_boost))):
            draw.rounded_rectangle([1 + expand, 1 + expand, w - 2 - expand, h - 2 - expand],
                                   radius=max(4, rad - expand),
                                   outline=(*accent[:3], alpha), width=max(2, stroke + 1))
        draw.rounded_rectangle([4, 4, w - 5, h - 5], radius=max(4, rad - 3),
                               fill=bg, outline=(*acc2[:3], 235), width=max(1, stroke))
        inset = max(12, int(h * 0.22))
        return inset, inset

    # Default: "rounded"
    rad = max(6, int(h * 0.24))
    border_col = (
        (*accent[:3], int((95 + 115 * glow_boost) * max(0.35, alpha_frac)))
        if glow_boost > 0.05
        else (255, 255, 255, int(75 * max(0.35, alpha_frac)))
    )
    draw.rounded_rectangle([1, 1, w - 2, h - 2], radius=rad,
                           fill=bg, outline=border_col, width=stroke)
    inset = max(10, int(h * 0.20))
    return inset, inset


def _draw_platform_glyph(draw: ImageDraw.ImageDraw, pid: str, x: int, y: int, size: int) -> None:
    """Draw a compact rounded brand badge for SocialCallout inside PIL."""
    colors = {
        "youtube": ("#FF0000", "▶", "#ffffff"),
        "twitch": ("#9146FF", "TW", "#ffffff"),
        "tiktok": ("#111318", "♪", "#ffffff"),
        "kick": ("#0B0E0F", "K", "#53FC18"),
        "instagram": ("#E1306C", "IG", "#ffffff"),
        "x": ("#0F1419", "X", "#ffffff"),
        "facebook": ("#1877F2", "f", "#ffffff"),
        "rumble": ("#85C742", "R", "#ffffff"),
    }
    bg_hex, glyph, fg_hex = colors.get((pid or "").lower(), ("#38bdf8", "@", "#0b0d12"))
    rad = max(4, int(size * 0.24))
    if (pid or "").lower() == "tiktok":
        draw.rounded_rectangle([x - 2, y - 1, x + size - 2, y + size - 1], radius=rad,
                               fill=overlay.parse_color("#25F4EE"))
        draw.rounded_rectangle([x + 2, y + 1, x + size + 2, y + size + 1], radius=rad,
                               fill=overlay.parse_color("#FE2C55"))
    draw.rounded_rectangle([x, y, x + size, y + size], radius=rad,
                           fill=overlay.parse_color(bg_hex))
    font = _font(size * (0.48 if len(glyph) > 1 else 0.58))
    bbox = draw.textbbox((0, 0), glyph, font=font)
    tx = x + (size - (bbox[2] - bbox[0])) // 2 - bbox[0]
    ty = y + (size - (bbox[3] - bbox[1])) // 2 - bbox[1]
    draw.text((tx, ty), glyph, font=font, fill=overlay.parse_color(fg_hex))


# ------------------------------------------------------------------ Rich Text
class RichTextOverlay:
    """Live-reconfigurable rich text generator (cached RGBA frame, zero rebuilds)."""

    label = "Rich text"

    def __init__(self, width: int, height: int, layer, canvas_h: int | None = None) -> None:
        self._lock = threading.Lock()
        self.width = max(8, int(width))
        self.height = max(8, int(height))
        self._canvas_h = max(8, int(canvas_h or height))
        self._frame = self._render(layer)

    def _render(self, layer) -> np.ndarray:
        img = overlay.render_text_image(
            layer.source or layer.name,
            self.width,
            self.height,
            font_size=max(8, int(float(getattr(layer, "font_size", 0.05)) * self._canvas_h)),
            color=getattr(layer, "color", "#ffffff"),
            background=getattr(layer, "background", "#101418cc"),
            style=getattr(layer, "style", "badge"),
            font_family=getattr(layer, "font_family", ""),
            font_bold=bool(getattr(layer, "font_bold", True)),
            font_italic=bool(getattr(layer, "font_italic", False)),
            text_align=getattr(layer, "text_align", "center"),
            stroke_width=int(getattr(layer, "stroke_width", 0)),
            stroke_color=getattr(layer, "stroke_color", "#000000"),
            shadow=bool(getattr(layer, "shadow", True)),
        )
        return np.asarray(img, dtype=np.uint8)

    def reconfigure(self, layer) -> None:
        arr = self._render(layer)
        with self._lock:
            self._frame = arr

    def frame(self, _t: float) -> np.ndarray:
        with self._lock:
            return self._frame


# -------------------------------------------------------------- Social Callout
class SocialCallout:
    """Rotating (or static) social handle pill with brand badges."""

    label = "Social callout"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#ffffff", background: str = "#0f141de6") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(16, int(width)), max(16, int(height))
        self._cards: list[Image.Image] = []
        self._interval = 5.0
        self._color = color
        self._background = background
        self._build(data or {})

    @staticmethod
    def _normalize_handles(data: dict[str, Any]) -> list[tuple[str, str]]:
        raw = data.get("handles")
        out: list[tuple[str, str]] = []
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, dict):
                    pid = str(entry.get("platform") or "tiktok").strip().lower()
                    handle = str(entry.get("handle") or "").strip()
                    if handle:
                        out.append((pid, handle))
        if not out:
            out = [("tiktok", "@yourhandle"), ("youtube", "@yourchannel"), ("twitch", "yourchannel")]
        return out

    def _render_card(self, pid: str, handle: str, prefix: str, shape: str, accent: str,
                     bg_opacity: Any = None) -> Image.Image:
        w, h = self.width, self.height
        card = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(card, "RGBA")
        bg = _bg_with_opacity(self._background, bg_opacity, (15, 20, 29, 150))
        acc = overlay.parse_color(accent, (254, 44, 85, 255))
        pad_l, _pad_r = _draw_widget_card(draw, w, h, shape, bg, acc)
        badge_sz = max(16, int(h * 0.60))
        bx = max(8, pad_l)
        by = (h - badge_sz) // 2
        _draw_platform_glyph(draw, pid, bx, by, badge_sz)

        tx = bx + badge_sz + max(10, int(h * 0.20))
        fg = overlay.parse_color(self._color, (255, 255, 255, 255))
        shadow = bg[3] < 160
        if prefix:
            f_small = _font(h * 0.22)
            f_big = _font(h * 0.36)
            _draw_text_crisp(draw, (tx, int(h * 0.14)), prefix.upper(), font=f_small, fill=(*fg[:3], 205), soft_shadow=shadow)
            _draw_text_crisp(draw, (tx, int(h * 0.44)), handle, font=f_big, fill=fg, soft_shadow=shadow)
        else:
            f_big = _font(h * 0.42)
            bbox = draw.textbbox((0, 0), handle, font=f_big)
            ty = (h - (bbox[3] - bbox[1])) // 2 - bbox[1]
            _draw_text_crisp(draw, (tx, ty), handle, font=f_big, fill=fg, soft_shadow=shadow)
        return card

    def _build(self, data: dict[str, Any]) -> None:
        handles = self._normalize_handles(data)
        prefix = str(data.get("prefix", "Follow") or "").strip()
        shape = _norm_shape(data.get("shape"), "rounded")
        accent = str(data.get("accent") or "#FE2C55").strip()
        bg_opacity = data.get("bg_opacity")
        try:
            iv = float(data.get("interval_s", 5.0) or 5.0)
            self._interval = max(1.5, min(60.0, iv if math.isfinite(iv) else 5.0))
        except (TypeError, ValueError):
            self._interval = 5.0
        self._cards = [
            self._render_card(pid, handle, prefix, shape, accent, bg_opacity)
            for pid, handle in handles
        ]

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._build(data or {})

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            n = len(self._cards)
            if n == 1:
                return np.asarray(self._cards[0], dtype=np.uint8)
            slot = t / self._interval
            idx = int(slot) % n
            local = slot - int(slot)
            card = self._cards[idx]
            # Crisp 0.35s ease-in slide at the start of each rotation slot
            slide_frac = min(1.0, (local * self._interval) / 0.35)
            if slide_frac >= 1.0:
                return np.asarray(card, dtype=np.uint8)
            eased = 1.0 - (1.0 - slide_frac) ** 3
            dy = int((1.0 - eased) * self.height * 0.55)
            out = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
            out.paste(card, (0, dy), card)
            return np.asarray(out, dtype=np.uint8)


# ------------------------------------------------------------------ Goal Bar
class GoalBar:
    """Animated live goal / progress bar widget (e.g. Follower Goal 82 / 100)."""

    label = "Goal bar"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#ffffff", background: str = "#0f141de6") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(24, int(width)), max(16, int(height))
        self._color = color
        self._background = background
        self._title = "Follower Goal"
        self._current = 45.0
        self._target = 100.0
        self._unit = ""
        self._accent = "#22c55e"
        self._shape = "rounded"
        self._bg_opacity: Any = None
        self._apply_data(data or {})
        self._cached_key = ""
        self._cached: np.ndarray | None = None

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._title = str(data.get("title") or "Follower Goal").strip()
        try:
            cur = float(data.get("current", 45))
            self._current = max(0.0, cur) if math.isfinite(cur) else 0.0
        except (TypeError, ValueError):
            self._current = 0.0
        try:
            tgt = float(data.get("target", 100))
            self._target = max(1.0, tgt) if math.isfinite(tgt) else 100.0
        except (TypeError, ValueError):
            self._target = 100.0
        self._unit = str(data.get("unit") or "").strip()[:12]
        self._accent = str(data.get("accent") or "#22c55e").strip()
        self._shape = _norm_shape(data.get("shape"), "rounded")
        self._bg_opacity = data.get("bg_opacity")

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})
            self._cached_key = ""

    def _fmt(self, value: float) -> str:
        return str(int(round(value))) if abs(value - round(value)) < 1e-6 else f"{value:.1f}"

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            ratio = max(0.0, min(1.0, self._current / max(1.0, self._target)))
            pulse_step = int((t * 6) % 12) if ratio >= 1.0 else 0
            sheen_step = int((t * 8) % 24) if ratio > 0.02 else 0
            key = (
                f"{self._title}|{self._current}|{self._target}|{self._unit}|"
                f"{self._accent}|{self._shape}|{self._bg_opacity}|{self._color}|{self._background}|{pulse_step}|{sheen_step}"
            )
            if key == self._cached_key and self._cached is not None:
                return self._cached

            w, h = self.width, self.height
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img, "RGBA")
            bg = _bg_with_opacity(self._background, self._bg_opacity, (15, 20, 29, 150))
            fg = overlay.parse_color(self._color, (255, 255, 255, 255))
            acc = overlay.parse_color(self._accent, (34, 197, 94, 255))
            pulse = 0.5 + 0.5 * math.sin(pulse_step * math.pi / 6.0) if ratio >= 1.0 else 0.0
            pad_l, pad_r = _draw_widget_card(draw, w, h, self._shape, bg, acc, pulse=pulse)
            pad_x = min(max(2, w // 2 - 4), max(pad_l, pad_r, int(w * 0.035)))

            pct = int(round(ratio * 100))
            unit = f" {self._unit}" if self._unit else ""
            right_txt = f"{self._fmt(self._current)} / {self._fmt(self._target)}{unit}  ({pct}%)"
            avail_txt = max(40, w - 2 * pad_x - 28)
            font_px = h * 0.25
            f_title = _font(font_px)
            f_num = _font(font_px)
            lb = draw.textbbox((0, 0), self._title, font=f_title)
            rb = draw.textbbox((0, 0), right_txt, font=f_num)
            total_tw = (lb[2] - lb[0]) + (rb[2] - rb[0])
            if total_tw > avail_txt and total_tw > 0:
                font_px = max(10.0, font_px * (avail_txt / total_tw))
                f_title = _font(font_px)
                f_num = _font(font_px)
                rb = draw.textbbox((0, 0), right_txt, font=f_num)
            shadow = bg[3] < 160
            _draw_text_crisp(draw, (pad_x, int(h * 0.16)), self._title, font=f_title, fill=fg, soft_shadow=shadow)
            _draw_text_crisp(draw, (w - pad_x - (rb[2] - rb[0]), int(h * 0.16)), right_txt,
                             font=f_num, fill=(*acc[:3], 255), soft_shadow=shadow)

            bar_y0 = int(h * 0.56)
            bar_h = max(8, int(h * 0.25))
            bar_rad = max(3, bar_h // 2)
            draw.rounded_rectangle([pad_x, bar_y0, w - pad_x, bar_y0 + bar_h],
                                   radius=bar_rad, fill=(255, 255, 255, 36))
            fill_w = int((w - 2 * pad_x) * ratio)
            if fill_w >= 4:
                fill_col = acc
                if ratio >= 1.0:
                    boost = int(28 * pulse)
                    fill_col = (min(255, acc[0] + boost), min(255, acc[1] + boost),
                                min(255, acc[2] + boost), 255)
                draw.rounded_rectangle([pad_x, bar_y0, pad_x + fill_w, bar_y0 + bar_h],
                                       radius=bar_rad, fill=fill_col)
                # Animated glossy sheen gliding across the filled bar
                if fill_w > 24:
                    sx = pad_x + int((sheen_step / 24.0) * (fill_w - 16))
                    sw = min(22, fill_w // 4)
                    sheen_rgb = _lerp_rgb(fill_col, (255, 255, 255, 255), 0.42)
                    draw.rounded_rectangle(
                        [sx, bar_y0 + 1, min(pad_x + fill_w - 1, sx + sw), bar_y0 + bar_h - 1],
                        radius=max(2, bar_rad - 1), fill=(*sheen_rgb, 255))

            self._cached = np.asarray(img, dtype=np.uint8)
            self._cached_key = key
            return self._cached


# ----------------------------------------------------------- Counter / Score
class CounterWidget:
    """Live single counter ('Deaths: 12') or 2-team scoreboard ('Home 3 — 2 Away')."""

    label = "Counter"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#ffffff", background: str = "#0f141de6") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(24, int(width)), max(16, int(height))
        self._color = color
        self._background = background
        self._frame = self._render(data or {})

    def _render(self, data: dict[str, Any]) -> np.ndarray:
        w, h = self.width, self.height
        mode = str(data.get("mode") or "single").strip().lower()
        label_a = str(data.get("label_a") or "Wins").strip()
        try:
            val_a = int(data.get("value_a", 0) or 0)
        except (TypeError, ValueError):
            val_a = 0
        label_b = str(data.get("label_b") or "Losses").strip()
        try:
            val_b = int(data.get("value_b", 0) or 0)
        except (TypeError, ValueError):
            val_b = 0
        acc_a = overlay.parse_color(str(data.get("accent_a") or "#38bdf8"), (56, 189, 248, 255))
        acc_b = overlay.parse_color(str(data.get("accent_b") or "#f43f5e"), (244, 63, 94, 255))
        shape = _norm_shape(data.get("shape"), "rounded")
        bg = _bg_with_opacity(self._background, data.get("bg_opacity"), (15, 20, 29, 150))
        fg = overlay.parse_color(self._color, (255, 255, 255, 255))

        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")
        pad_l, pad_r = _draw_widget_card(draw, w, h, shape, bg, acc_a, accent2=acc_b)

        if mode == "versus":
            mid = w // 2
            if shape == "rounded":
                bar = max(4, int(w * 0.022))
                draw.rounded_rectangle([2, 6, 2 + bar, h - 7], radius=2, fill=acc_a)
                draw.rounded_rectangle([w - 3 - bar, 6, w - 3, h - 7], radius=2, fill=acc_b)
            draw.line([(mid, int(h * 0.18)), (mid, int(h * 0.82))], fill=(255, 255, 255, 50), width=2)
            f_lbl = _font(h * 0.22)
            f_val = _font(h * 0.45)
            for cx, lbl, val, acc in (
                (pad_l + (mid - pad_l) // 2, label_a, str(val_a), acc_a),
                (mid + (w - pad_r - mid) // 2, label_b, str(val_b), acc_b),
            ):
                lb = draw.textbbox((0, 0), lbl.upper(), font=f_lbl)
                draw.text((cx - (lb[2] - lb[0]) // 2, int(h * 0.12)),
                          lbl.upper(), font=f_lbl, fill=(*fg[:3], 185))
                vb = draw.textbbox((0, 0), val, font=f_val)
                draw.text((cx - (vb[2] - vb[0]) // 2, int(h * 0.38)),
                          val, font=f_val, fill=acc)
        else:
            pad_left = max(pad_l, int(w * 0.06))
            pad_right = max(pad_r, int(w * 0.06))
            extra = 0
            if shape == "rounded":
                bar = max(4, int(w * 0.025))
                draw.rounded_rectangle([2, 6, 2 + bar, h - 7], radius=2, fill=acc_a)
                extra = bar
            f_lbl = _font(h * 0.25)
            f_val = _font(h * 0.52)
            lb = draw.textbbox((0, 0), label_a.upper(), font=f_lbl)
            draw.text((pad_left + extra, (h - (lb[3] - lb[1])) // 2 - lb[1]),
                      label_a.upper(), font=f_lbl, fill=(*fg[:3], 210))
            vtxt = str(val_a)
            vb = draw.textbbox((0, 0), vtxt, font=f_val)
            draw.text((w - pad_right - (vb[2] - vb[0]), (h - (vb[3] - vb[1])) // 2 - vb[1]),
                      vtxt, font=f_val, fill=acc_a)
        return np.asarray(img, dtype=np.uint8)

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._frame = self._render(data or {})

    def frame(self, _t: float) -> np.ndarray:
        with self._lock:
            return self._frame


# --------------------------------------------------------------- Now Playing
def read_mpris_track() -> tuple[str, str]:
    """Read ``(title, artist)`` from the first active Linux MPRIS media player, or ``("", "")``."""
    if shutil.which("playerctl"):
        try:
            proc = subprocess.run(
                ["playerctl", "metadata", "--format", "{{title}}\t{{artist}}"],
                capture_output=True, text=True, timeout=0.6,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                title, _, artist = proc.stdout.strip().partition("\t")
                if title.strip():
                    return title.strip(), artist.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        names_res = bus.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "ListNames", None, GLib.VariantType("(as)"),
            Gio.DBusCallFlags.NONE, 300, None,
        )
        players = [n for n in names_res.unpack()[0] if n.startswith("org.mpris.MediaPlayer2.")]
        for name in players:
            meta_res = bus.call_sync(
                name, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties",
                "Get", GLib.Variant("(ss)", ("org.mpris.MediaPlayer2.Player", "Metadata")),
                GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 300, None,
            )
            meta = meta_res.unpack()[0]
            if isinstance(meta, dict):
                title = str(meta.get("xesam:title") or "").strip()
                artists = meta.get("xesam:artist")
                artist = ", ".join(str(a) for a in artists) if isinstance(artists, (list, tuple)) else str(artists or "")
                if title:
                    return title, artist.strip()
    except Exception:  # noqa: BLE001 - D-Bus or MPRIS optional
        pass
    return "", ""


class NowPlayingWidget:
    """Live Now Playing track card (MPRIS / AnyCam Music / manual) with equalizer bars."""

    label = "Now playing"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#ffffff", background: str = "#0f141de6",
                 fallback_track: str = "") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(24, int(width)), max(16, int(height))
        self._color = color
        self._background = background
        self._fallback_track = fallback_track
        self._music_title = ""
        self._music_artist = ""
        self._source = "auto"
        self._manual_title = ""
        self._manual_artist = ""
        self._accent = "#a855f7"
        self._shape = "rounded"
        self._bg_opacity: Any = None
        self._show_bars = True
        self._mpris_title = ""
        self._mpris_artist = ""
        self._last_poll = 0.0
        self._polling = False
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._source = str(data.get("source") or "auto").strip().lower()
        self._manual_title = str(data.get("title") or "").strip()
        self._manual_artist = str(data.get("artist") or "").strip()
        self._accent = str(data.get("accent") or "#a855f7").strip()
        self._shape = _norm_shape(data.get("shape"), "rounded")
        self._bg_opacity = data.get("bg_opacity")
        self._show_bars = bool(data.get("show_bars", True))
        if data.get("fallback_track"):
            self._fallback_track = str(data["fallback_track"])

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})
            self._last_poll = 0.0

    def set_music_track(self, title: str, artist: str = "") -> None:
        """Push live track metadata from AnyCam's MusicPlayer without rebuilding."""
        with self._lock:
            self._music_title = (title or "").strip()
            self._music_artist = (artist or "").strip()

    def _start_mpris_poll_async(self) -> None:
        def _worker() -> None:
            try:
                title, artist = read_mpris_track()
            except Exception:  # noqa: BLE001
                title, artist = "", ""
            with self._lock:
                self._mpris_title = title
                self._mpris_artist = artist
                self._polling = False

        threading.Thread(target=_worker, name="anycam-mpris-poll", daemon=True).start()

    def _poll_if_due(self) -> tuple[str, str]:
        if self._source == "manual" or self._manual_title:
            return self._manual_title or "No track playing", self._manual_artist
        now = time.monotonic()
        if self._source in ("auto", "mpris") and not self._polling and now - self._last_poll >= 2.5:
            self._last_poll = now
            self._polling = True
            self._start_mpris_poll_async()
        if self._mpris_title and self._source in ("auto", "mpris"):
            return self._mpris_title, self._mpris_artist
        if self._source in ("auto", "music") and self._music_title:
            return self._music_title, self._music_artist or "AnyCam Music"
        if self._source in ("auto", "music") and self._fallback_track:
            return Path(self._fallback_track).stem, "AnyCam Music"
        if self._source == "mpris":
            return "Waiting for MPRIS…", "Spotify / Firefox / VLC"
        return "Waiting for music…", "Spotify / MPRIS / AnyCam"

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            title, artist = self._poll_if_due()
            w, h = self.width, self.height
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img, "RGBA")
            bg = _bg_with_opacity(self._background, self._bg_opacity, (15, 20, 29, 150))
            fg = overlay.parse_color(self._color, (255, 255, 255, 255))
            acc = overlay.parse_color(self._accent, (168, 85, 247, 255))
            pad_l, _pad_r = _draw_widget_card(draw, w, h, self._shape, bg, acc)

            tx = max(12, pad_l)
            if self._show_bars:
                box_s = max(20, int(h * 0.56))
                by0 = (h - box_s) // 2
                draw.rounded_rectangle([tx, by0, tx + box_s, by0 + box_s],
                                       radius=max(4, box_s // 5), fill=(*acc[:3], 42))
                bars = 4
                bw = max(3, int((box_s - 10) / (bars * 1.6)))
                gap = max(2, bw // 2)
                total_w = bars * bw + (bars - 1) * gap
                bx0 = tx + (box_s - total_w) // 2
                for i in range(bars):
                    level = 0.25 + 0.75 * abs(math.sin(t * (3.2 + i * 0.9) + i * 1.3))
                    bh = max(3, int((box_s - 8) * level))
                    x0 = bx0 + i * (bw + gap)
                    y0 = by0 + box_s - 4 - bh
                    draw.rounded_rectangle([x0, y0, x0 + bw, by0 + box_s - 4], radius=1, fill=acc)
                tx += box_s + max(10, int(h * 0.20))

            f_eyebrow = _font(h * 0.18)
            f_title = _font(h * 0.30)
            f_artist = _font(h * 0.21)
            draw.text((tx, int(h * 0.10)), "NOW PLAYING", font=f_eyebrow, fill=acc)
            draw.text((tx, int(h * 0.33)), title[:44], font=f_title, fill=fg)
            if artist:
                draw.text((tx, int(h * 0.67)), artist[:48], font=f_artist, fill=(*fg[:3], 180))
            return np.asarray(img, dtype=np.uint8)


# --------------------------------------------------------------- QR Code Card
def _render_qr_matrix(payload: str) -> Image.Image | None:
    """Render a crisp monochrome QR PIL image via segno (preferred) or qrencode."""
    text = (payload or "").strip() or "https://github.com/GeneticxCln/anycam"
    try:
        import segno

        qr = segno.make(text, error="m")
        buf = io.BytesIO()
        qr.save(buf, kind="png", scale=6, border=2, dark="#0b0d12", light="#ffffff")
        buf.seek(0)
        return Image.open(buf).convert("RGBA")
    except Exception:  # noqa: BLE001
        pass
    if shutil.which("qrencode"):
        try:
            proc = subprocess.run(
                ["qrencode", "-o", "-", "-s", "6", "-m", "2", text],
                capture_output=True, timeout=2.0,
            )
            if proc.returncode == 0 and proc.stdout:
                return Image.open(io.BytesIO(proc.stdout)).convert("RGBA")
        except (OSError, subprocess.SubprocessError):
            pass
    return None


class QrWidget:
    """Scannable on-screen QR code card with caption."""

    label = "QR code"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#0b0d12", background: str = "#ffffffee") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(48, int(width)), max(48, int(height))
        self._color = color
        self._background = background
        self._frame = self._render(data or {})

    def _render(self, data: dict[str, Any]) -> np.ndarray:
        w, h = self.width, self.height
        url = str(data.get("url") or "https://github.com/GeneticxCln/anycam").strip()
        caption = str(data.get("caption") or "Scan link").strip()
        light_card = bool(data.get("light_card", True))
        bg = (255, 255, 255, 242) if light_card else (15, 20, 29, 240)
        fg = (11, 13, 18, 255) if light_card else (241, 245, 249, 255)

        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rad = max(8, int(min(w, h) * 0.08))
        draw.rounded_rectangle([1, 1, w - 2, h - 2], radius=rad,
                               fill=bg, outline=(148, 163, 184, 110), width=2)

        cap_h = int(h * 0.18) if caption else 0
        pad = max(6, int(min(w, h) * 0.06))
        qr_side = max(24, min(w - 2 * pad, h - 2 * pad - cap_h))
        qr_img = _render_qr_matrix(url)
        qx = (w - qr_side) // 2
        qy = pad
        if qr_img is not None:
            qr_resized = qr_img.resize((qr_side, qr_side), Image.NEAREST)
            img.paste(qr_resized, (qx, qy), qr_resized)
        else:
            draw.rounded_rectangle([qx, qy, qx + qr_side, qy + qr_side], radius=6,
                                   outline=(100, 116, 139, 200), width=2)
            f_fb = _font(max(10, qr_side * 0.14))
            draw.text((qx + 8, qy + qr_side // 2 - 8), "QR", font=f_fb, fill=fg)

        if caption:
            f_cap = _font(max(10, cap_h * 0.52))
            cb = draw.textbbox((0, 0), caption, font=f_cap)
            cx = (w - (cb[2] - cb[0])) // 2 - cb[0]
            cy = qy + qr_side + max(2, (h - (qy + qr_side) - (cb[3] - cb[1])) // 2) - cb[1]
            draw.text((cx, cy), caption, font=f_cap, fill=fg)
        return np.asarray(img, dtype=np.uint8)

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._frame = self._render(data or {})

    def frame(self, _t: float) -> np.ndarray:
        with self._lock:
            return self._frame


# ----------------------------------------------------------- Celebration Alert
class AlertBannerWidget:
    """Animated celebration / event alert banner with spring entrance & sparkles."""

    label = "Celebration alert"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#fffbeb", background: str = "#120d07eb") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(32, int(width)), max(20, int(height))
        self._color = color
        self._background = background
        self._title = "HAPPY NEW YEAR!"
        self._subtitle = "Welcome to the Celebration Stream"
        self._icon = "★"
        self._shape = "cut"
        self._bg_opacity: Any = None
        self._accent = "#facc15"
        self._accent2 = "#f59e0b"
        self._sparkles = True
        self._origin: float | None = None
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._title = str(data.get("title") or "HAPPY NEW YEAR!").strip()
        self._subtitle = str(data.get("subtitle") or "").strip()
        self._icon = str(data.get("icon") or "★").strip()[:3] or "★"
        self._shape = _norm_shape(data.get("shape"), "cut")
        self._bg_opacity = data.get("bg_opacity")
        self._accent = str(data.get("accent") or "#facc15").strip()
        self._accent2 = str(data.get("accent2") or "#f59e0b").strip()
        self._sparkles = bool(data.get("sparkles", True))

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def restart(self) -> None:
        with self._lock:
            self._origin = None

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            if self._origin is None:
                self._origin = float(t)
            elapsed = max(0.0, float(t) - self._origin)
            w, h = self.width, self.height
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img, "RGBA")

            bg = _bg_with_opacity(self._background, self._bg_opacity, (18, 13, 7, 165))
            fg = overlay.parse_color(self._color, (255, 251, 235, 255))
            acc = overlay.parse_color(self._accent, (250, 204, 21, 255))
            acc2 = overlay.parse_color(self._accent2, (245, 158, 11, 255))

            pulse = 0.5 + 0.5 * math.sin(t * 3.8)
            pad_l, pad_r = _draw_widget_card(draw, w, h, self._shape, bg, acc, accent2=acc2, pulse=pulse)

            # Animated luminous icon medallion on the left
            med = max(18, int(h * 0.56))
            mx = max(10, pad_l)
            my = (h - med) // 2
            cx, cy = mx + med // 2, my + med // 2
            halo_r = med * (0.54 + 0.08 * pulse)
            draw.ellipse([cx - halo_r, cy - halo_r, cx + halo_r, cy + halo_r],
                         fill=(*acc[:3], int(65 + 45 * pulse)))
            draw.ellipse([mx, my, mx + med, my + med], fill=acc, outline=(255, 255, 255, 190), width=max(1, h // 48))
            f_icon = _font(med * 0.56)
            ib = draw.textbbox((0, 0), self._icon, font=f_icon)
            draw.text((cx - (ib[2] - ib[0]) // 2 - ib[0], cy - (ib[3] - ib[1]) // 2 - ib[1]),
                      self._icon, font=f_icon, fill=(15, 18, 26, 255))

            # Text stack (auto-fitted to available card width so headlines never clip)
            tx = mx + med + max(10, int(h * 0.18))
            avail_w = max(48, w - tx - max(12, pad_r) - 10)
            title_txt = self._title[:44]
            if self._subtitle:
                t_px = h * 0.30
                f_title = _font(t_px)
                tb = draw.textbbox((0, 0), title_txt, font=f_title)
                if tb[2] - tb[0] > avail_w:
                    t_px = max(12.0, t_px * (avail_w / max(1, tb[2] - tb[0])))
                    f_title = _font(t_px)
                s_px = h * 0.20
                f_sub = _font(s_px, bold=False)
                sub_txt = self._subtitle[:56]
                sb = draw.textbbox((0, 0), sub_txt, font=f_sub)
                if sb[2] - sb[0] > avail_w:
                    s_px = max(10.0, s_px * (avail_w / max(1, sb[2] - sb[0])))
                    f_sub = _font(s_px, bold=False)
                draw.text((tx, int(h * 0.17)), title_txt, font=f_title, fill=fg)
                draw.text((tx, int(h * 0.56)), sub_txt, font=f_sub, fill=(*acc[:3], 240))
            else:
                t_px = h * 0.36
                f_title = _font(t_px)
                tb = draw.textbbox((0, 0), title_txt, font=f_title)
                if tb[2] - tb[0] > avail_w:
                    t_px = max(12.0, t_px * (avail_w / max(1, tb[2] - tb[0])))
                    f_title = _font(t_px)
                    tb = draw.textbbox((0, 0), title_txt, font=f_title)
                draw.text((tx, (h - (tb[3] - tb[1])) // 2 - tb[1]),
                          title_txt, font=f_title, fill=fg)

            # Animated floating sparkles & celebration burst stars on right side
            if self._sparkles:
                spark_x0 = max(tx + 40, int(w * 0.68))
                spark_x1 = max(spark_x0 + 12, w - pad_r - 8)
                for i in range(9):
                    phase = (t * (0.9 + (i % 3) * 0.35) + i * 0.41) % 1.0
                    sx = spark_x0 + ((i * 37) % 100) / 100.0 * (spark_x1 - spark_x0)
                    sy = h * (0.82 - phase * 0.68) + math.sin(t * 4.0 + i) * h * 0.04
                    fade = math.sin(phase * math.pi)
                    sr = max(2.0, h * (0.042 + 0.025 * fade))
                    sc = acc if i % 2 == 0 else acc2
                    a = int(235 * fade)
                    # Crisp 4-point diamond star
                    pts = [(sx, sy - sr), (sx + sr * 0.42, sy), (sx, sy + sr), (sx - sr * 0.42, sy)]
                    draw.polygon(pts, fill=(*sc[:3], a))
                    pts_h = [(sx - sr, sy), (sx, sy - sr * 0.42), (sx + sr, sy), (sx, sy + sr * 0.42)]
                    draw.polygon(pts_h, fill=(255, 255, 255, int(a * 0.85)))

            # Crisp 0.38s spring entrance slide when shown or replayed
            if elapsed < 0.38:
                frac = elapsed / 0.38
                eased = 1.0 - (1.0 - frac) ** 3
                dy = int((1.0 - eased) * h * 0.55)
                out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                out.paste(img, (0, dy), img)
                return np.asarray(out, dtype=np.uint8)
            return np.asarray(img, dtype=np.uint8)


# ------------------------------------------------------------ Live Status Pill
class LiveBadgeWidget:
    """Animated LIVE / ON AIR / REC broadcast badge with pulsing radar beacon."""

    label = "Live status pill"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#fff1f2", background: str = "#1a0b10eb") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(32, int(width)), max(18, int(height))
        self._color = color
        self._background = background
        self._label = "LIVE"
        self._detail = "ON AIR"
        self._shape = "pill"
        self._bg_opacity: Any = None
        self._accent = "#f43f5e"
        self._accent2 = "#fb7185"
        self._pulse_speed = 1.2
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._label = str(data.get("label") or "LIVE").strip()[:16] or "LIVE"
        self._detail = str(data.get("detail") or "").strip()[:20]
        self._shape = _norm_shape(data.get("shape"), "pill")
        self._bg_opacity = data.get("bg_opacity")
        self._accent = str(data.get("accent") or "#f43f5e").strip()
        self._accent2 = str(data.get("accent2") or "#fb7185").strip()
        try:
            self._pulse_speed = max(0.3, min(4.0, float(data.get("pulse_speed", 1.2) or 1.2)))
        except (TypeError, ValueError):
            self._pulse_speed = 1.2

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            w, h = self.width, self.height
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img, "RGBA")

            bg = _bg_with_opacity(self._background, self._bg_opacity, (26, 11, 16, 165))
            fg = overlay.parse_color(self._color, (255, 241, 242, 255))
            acc = overlay.parse_color(self._accent, (244, 63, 94, 255))
            acc2 = overlay.parse_color(self._accent2, (251, 113, 133, 255))

            cycle = (t * self._pulse_speed) % 1.0
            glow = 0.5 + 0.5 * math.sin(t * self._pulse_speed * math.tau)
            pad_l, pad_r = _draw_widget_card(draw, w, h, self._shape, bg, acc, accent2=acc2, pulse=glow)

            # Pulsing radar beacon dot
            dot_r = max(4.0, h * 0.145)
            cx = max(pad_l + int(dot_r * 1.4), int(h * 0.44))
            cy = h * 0.5
            ring_r = dot_r * (1.0 + cycle * 1.55)
            ring_a = int(200 * (1.0 - cycle))
            draw.ellipse([cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r],
                         outline=(*acc[:3], ring_a), width=max(2, int(h * 0.04)))
            draw.ellipse([cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r], fill=acc)
            hi = dot_r * 0.38
            draw.ellipse([cx - hi - 1, cy - hi - 1, cx + hi - 1, cy + hi - 1],
                         fill=(255, 255, 255, 185))

            tx = int(cx + dot_r * 2.1)
            f_main = _font(h * 0.42)
            mb = draw.textbbox((0, 0), self._label, font=f_main)
            mw = mb[2] - mb[0]
            draw.text((tx, (h - (mb[3] - mb[1])) // 2 - mb[1]),
                      self._label, font=f_main, fill=fg)

            if self._detail:
                sep_x = tx + mw + max(8, int(h * 0.22))
                if sep_x < w - pad_r - 24:
                    draw.line([(sep_x, int(h * 0.25)), (sep_x, int(h * 0.75))],
                              fill=(255, 255, 255, 72), width=max(1, h // 32))
                    f_det = _font(h * 0.27, bold=False)
                    db = draw.textbbox((0, 0), self._detail, font=f_det)
                    draw.text((sep_x + max(7, int(h * 0.18)), (h - (db[3] - db[1])) // 2 - db[1]),
                              self._detail, font=f_det, fill=(*acc2[:3], 240))

            # Subtle diagonal gloss sheen sweeping across every 2.8 seconds (alpha-composited)
            sheen_t = (t * 0.36) % 1.0
            if sheen_t < 0.35:
                sheen_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                sdraw = ImageDraw.Draw(sheen_layer)
                sx = int((sheen_t / 0.35) * (w + h)) - h // 2
                sw = max(8, int(h * 0.32))
                poly = [(sx, 4), (sx + sw, 4), (sx + sw - h // 3, h - 5), (sx - h // 3, h - 5)]
                sdraw.polygon(poly, fill=(255, 255, 255, 42))
                # Clip sheen cleanly inside the card's existing silhouette
                card_a = img.getchannel("A")
                sheen_a = sheen_layer.getchannel("A")
                sheen_layer.putalpha(Image.fromarray(np.minimum(np.asarray(card_a), np.asarray(sheen_a))))
                img.alpha_composite(sheen_layer)
            return np.asarray(img, dtype=np.uint8)


# ----------------------------------------------------------- Wave / Cava Visualizer
VISUALIZER_MODES: dict[str, str] = {
    "cava": "Cava reactive bars",
    "bars": "Spectrum bars",
    "mirror": "Mirrored equalizer",
    "wave": "Neon ribbon wave",
    "rings": "Pulse rings",
}


class VisualizerWidget:
    """Audio-reactive Cava-style spectrum / waveform widget with dual colors & bg opacity."""

    label = "Cava visualizer"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#ffffff", background: str = "#0f141d00") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(32, int(width)), max(24, int(height))
        self._color = color
        self._background = background
        self._mode = "cava"
        self._shape = "minimal"
        self._bg_opacity: Any = None
        self._accent = "#22d3ee"
        self._accent2 = "#e879f9"
        self._bars = 22
        self._speed = 1.0
        self._audio_source = "auto"
        self._reactivity = 1.25
        self._caption = ""
        self._audio = _AudioReactiveState()
        self._cava_levels: list[float] = []
        self._cava_peaks: list[float] = []
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        mode = str(data.get("mode") or "cava").strip().lower()
        self._mode = mode if mode in VISUALIZER_MODES else "cava"
        self._shape = _norm_shape(data.get("shape"), "minimal")
        self._bg_opacity = data.get("bg_opacity")
        self._accent = str(data.get("accent") or "#22d3ee").strip()
        self._accent2 = str(data.get("accent2") or "#e879f9").strip()
        try:
            self._bars = max(8, min(40, int(data.get("bars", 22) or 22)))
        except (TypeError, ValueError):
            self._bars = 22
        try:
            self._speed = max(0.3, min(3.0, float(data.get("speed", 1.0) or 1.0)))
        except (TypeError, ValueError):
            self._speed = 1.0
        src = str(data.get("audio_source") or "auto").strip().lower()
        self._audio_source = src if src in AUDIO_REACTIVE_SOURCES else "auto"
        try:
            self._reactivity = max(0.3, min(2.5, float(data.get("reactivity", 1.25) or 1.25)))
        except (TypeError, ValueError):
            self._reactivity = 1.25
        self._caption = str(data.get("caption") or "").strip()[:36]

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        """Feed live audio meter levels from the engine so bars react to music/mic."""
        with self._lock:
            self._audio.push_level(channel, peak_db, rms_db)

    def _band_target(self, idx: int, total: int, t: float, energy: float, kick: float, is_live: bool) -> float:
        x = idx / max(1, total - 1)
        tt = t * self._speed
        # Musical bass-heavy to treble frequency contour (Cava signature arc)
        arch = 0.55 + 0.45 * math.sin(x * math.pi)
        bass_boost = (1.0 - x) ** 1.6 * kick * 0.48
        ripple = (
            0.46 * abs(math.sin(tt * (3.1 + 1.8 * energy) + idx * 0.58))
            + 0.34 * abs(math.cos(tt * (5.2 + 2.2 * energy) - idx * 0.91))
            + 0.20 * abs(math.sin(tt * (8.4 + 2.5 * energy) + idx * 1.45))
        )
        if is_live:
            val = energy * (0.35 + 0.78 * ripple) * arch + bass_boost
            return max(0.04, min(0.98, val))
        return max(0.08, min(0.98, (0.18 + 0.82 * energy) * ripple * arch + bass_boost * 0.5))

    def _cava_step(self, n: int, t: float, energy: float, kick: float, is_live: bool) -> tuple[list[float], list[float]]:
        if len(self._cava_levels) != n:
            self._cava_levels = [0.08] * n
            self._cava_peaks = [0.10] * n
        for i in range(n):
            target = self._band_target(i, n, t, energy, kick, is_live)
            cur = self._cava_levels[i]
            # Cava-style snappy rise and silky gravity decay
            cur = cur + (target - cur) * (0.62 if target > cur else 0.28)
            self._cava_levels[i] = cur
            pk = self._cava_peaks[i]
            self._cava_peaks[i] = max(cur, max(0.04, pk - 0.032))
        return self._cava_levels, self._cava_peaks

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            w, h = self.width, self.height
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img, "RGBA")

            bg = _bg_with_opacity(self._background, self._bg_opacity, (15, 20, 29, 0))
            fg = overlay.parse_color(self._color, (255, 255, 255, 255))
            acc = overlay.parse_color(self._accent, (34, 211, 238, 255))
            acc2 = overlay.parse_color(self._accent2, (232, 121, 249, 255))

            energy, kick, is_live = self._audio.sample(t, self._audio_source, self._reactivity)
            pulse = min(1.0, energy * 0.7 + kick * 0.6)
            pad_l, pad_r = _draw_widget_card(draw, w, h, self._shape, bg, acc, accent2=acc2, pulse=pulse)

            top_y = int(h * (0.26 if self._caption else 0.12))
            bot_y = int(h * 0.88)
            usable_h = max(8, bot_y - top_y)
            x0 = max(8, pad_l)
            x1 = max(x0 + 20, w - max(8, pad_r))
            usable_w = x1 - x0

            if self._caption:
                f_cap = _font(h * 0.17)
                _draw_text_crisp(draw, (x0, int(h * 0.06)), self._caption.upper(),
                                 font=f_cap, fill=(*fg[:3], 225), soft_shadow=bg[3] < 160)

            if self._mode in ("cava", "bars"):
                n = self._bars
                slot = usable_w / n
                bw = max(3, int(slot * (0.72 if self._mode == "cava" else 0.66)))
                rad = max(2, bw // (2 if self._mode == "cava" else 3))
                levels, peaks = self._cava_step(n, t, energy, kick, is_live)
                for i in range(n):
                    lvl = levels[i]
                    bh = max(3, int(usable_h * lvl))
                    bx = int(x0 + i * slot + (slot - bw) * 0.5)
                    col = _lerp_rgb(acc, acc2, i / max(1, n - 1))
                    if self._mode == "cava" and bh >= 10:
                        # Subtle vertical brightness gradient (brighter crown on loud bars)
                        mid_y = bot_y - bh // 2
                        top_col = _lerp_rgb((*col, 255), (255, 255, 255, 255), 0.25 + 0.25 * kick)
                        draw.rounded_rectangle([bx, bot_y - bh, bx + bw, bot_y], radius=rad, fill=(*col, 238))
                        draw.rounded_rectangle([bx, bot_y - bh, bx + bw, mid_y], radius=rad, fill=(*top_col, 245))
                    else:
                        draw.rounded_rectangle([bx, bot_y - bh, bx + bw, bot_y], radius=rad, fill=(*col, 240))
                    # Gravity-falling Cava peak cap
                    py = bot_y - int(usable_h * min(1.0, peaks[i] + 0.04))
                    cap_h = max(2, min(4, int(h * 0.028)))
                    draw.rounded_rectangle([bx, max(top_y, py - cap_h), bx + bw, max(top_y + 2, py)],
                                           radius=1, fill=(255, 255, 255, 235))
            elif self._mode == "mirror":
                n = self._bars
                slot = usable_w / n
                bw = max(3, int(slot * 0.66))
                mid_y = (top_y + bot_y) // 2
                half_max = max(4, usable_h // 2)
                levels, _peaks = self._cava_step(n, t, energy, kick, is_live)
                for i in range(n):
                    lvl = levels[i]
                    hh = max(3, int(half_max * lvl))
                    bx = int(x0 + i * slot + (slot - bw) * 0.5)
                    col = _lerp_rgb(acc, acc2, abs(i / max(1, n - 1) * 2.0 - 1.0))
                    draw.rounded_rectangle([bx, mid_y - hh, bx + bw, mid_y + hh],
                                           radius=max(2, bw // 2), fill=(*col, 240))
            elif self._mode == "wave":
                mid_y = (top_y + bot_y) * 0.5
                steps = 44
                tt = t * self._speed
                amp_boost = 0.45 + 0.85 * energy + 0.35 * kick
                for phase, amp_s, col, lw_s in (
                    (0.0, 0.38, acc, 0.045),
                    (1.3, 0.29, acc2, 0.036),
                    (2.6, 0.19, (255, 255, 255, 225), 0.022),
                ):
                    pts = []
                    for s in range(steps + 1):
                        frac = s / steps
                        px = x0 + frac * usable_w
                        env = math.sin(frac * math.pi)
                        wy = (
                            math.sin(frac * math.tau * 2.2 + tt * 4.2 + phase) * 0.65
                            + math.cos(frac * math.tau * 4.1 - tt * 6.0 + phase) * 0.35
                        )
                        pts.append((px, mid_y + wy * usable_h * amp_s * amp_boost * env))
                    draw.line(pts, fill=(col[0], col[1], col[2], 235), width=max(2, int(h * lw_s)))
            else:  # "rings"
                cx = (x0 + x1) * 0.5
                cy = (top_y + bot_y) * 0.5
                max_r = min(usable_w, usable_h) * 0.48
                rings = 6
                levels, _peaks = self._cava_step(rings, t, energy, kick, is_live)
                for i in range(rings):
                    lvl = levels[i]
                    r = max(4.0, max_r * ((i + 1) / rings) * (0.64 + 0.36 * lvl + 0.08 * kick))
                    col = _lerp_rgb(acc, acc2, i / max(1, rings - 1))
                    draw.ellipse([cx - r, cy - r, cx + r, cy + r],
                                 outline=(*col, int(240 - i * 24)), width=max(2, int(h * 0.032)))
            return np.asarray(img, dtype=np.uint8)


# ------------------------------------------------------- Audio-Reactive Disco Globe
class DiscoBallWidget:
    """Audio-reactive spinning 3D mirror disco globe with pulsing volumetric light rays."""

    label = "Disco globe"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#ffffff", background: str = "#0f141d00") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(48, int(width)), max(48, int(height))
        self._color = color
        self._background = background
        self._shape = "minimal"
        self._bg_opacity: Any = 0
        self._accent = "#22d3ee"
        self._accent2 = "#f43f5e"
        self._audio_source = "auto"
        self._reactivity = 1.3
        self._spin_speed = 1.0
        self._light_rays = True
        self._audio = _AudioReactiveState()
        self._spin_phase = 0.0
        self._last_t = -1.0
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._shape = _norm_shape(data.get("shape"), "minimal")
        self._bg_opacity = data.get("bg_opacity", 0)
        self._accent = str(data.get("accent") or "#22d3ee").strip()
        self._accent2 = str(data.get("accent2") or "#f43f5e").strip()
        src = str(data.get("audio_source") or "auto").strip().lower()
        self._audio_source = src if src in AUDIO_REACTIVE_SOURCES else "auto"
        try:
            self._reactivity = max(0.3, min(2.5, float(data.get("reactivity", 1.3) or 1.3)))
        except (TypeError, ValueError):
            self._reactivity = 1.3
        try:
            self._spin_speed = max(0.2, min(3.0, float(data.get("spin_speed", 1.0) or 1.0)))
        except (TypeError, ValueError):
            self._spin_speed = 1.0
        self._light_rays = bool(data.get("light_rays", True))

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        """Feed live audio meter levels from the engine so lights & glints pulse to music."""
        with self._lock:
            self._audio.push_level(channel, peak_db, rms_db)

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            w, h = self.width, self.height
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)

            bg = _bg_with_opacity(self._background, self._bg_opacity, (15, 20, 29, 0))
            acc = overlay.parse_color(self._accent, (34, 211, 238, 255))
            acc2 = overlay.parse_color(self._accent2, (244, 63, 94, 255))
            gold = (255, 224, 110, 255)

            energy, kick, _is_live = self._audio.sample(t, self._audio_source, self._reactivity)
            pulse = min(1.0, energy * 0.65 + kick * 0.65)

            # Optional card shell (completely transparent by default so globe floats over video!)
            if bg[3] > 2 or self._shape in ("neon", "cut"):
                _draw_widget_card(draw, w, h, self._shape, bg, acc, accent2=acc2, pulse=pulse)

            # Advance spin smoothly + brief beat acceleration kick
            dt = 0.04 if self._last_t < 0 else max(0.0, min(0.15, abs(t - self._last_t)))
            self._last_t = t
            self._spin_phase += dt * (self._spin_speed * 0.95 + kick * 0.75)
            spin = self._spin_phase

            # Globe geometry: hanging near upper-center so rays fan wide around it
            side = min(w, h)
            rad = max(14.0, side * (0.275 + 0.022 * kick))
            cx = w * 0.5
            cy = max(rad + h * 0.14, h * 0.44)

            # 1. Soft radial aura + volumetric reactive light rays (layered & blended cleanly!)
            if self._light_rays:
                halo_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                hdraw = ImageDraw.Draw(halo_layer)
                halo_col = _lerp_rgb(acc, acc2, 0.5 + 0.5 * math.sin(t * 2.0))
                # Soft feathered radial glow behind globe (outer -> inner, no hard circle edge!)
                for mult, alpha_s in ((1.62, 16), (1.38, 28), (1.18, 44)):
                    hr = rad * (mult + 0.12 * pulse)
                    hdraw.ellipse([cx - hr, cy - hr, cx + hr, cy + hr],
                                  fill=(*halo_col, int(alpha_s * (0.65 + 0.75 * pulse))))
                img.alpha_composite(halo_layer)

                rays_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                rdraw = ImageDraw.Draw(rays_layer)
                ray_palette = (acc[:3], acc2[:3], gold[:3], (192, 132, 252))
                n_rays = 10
                max_len = min(w, h) * (0.44 + 0.16 * energy + 0.10 * kick)
                for i in range(n_rays):
                    ang = spin * (0.65 if i % 2 == 0 else -0.45) + i * (math.tau / n_rays)
                    spread = 0.052 + 0.035 * energy + 0.024 * kick
                    col = ray_palette[i % len(ray_palette)]
                    rlen = max_len * (0.76 + 0.24 * abs(math.sin(t * 2.8 + i * 1.3)))
                    x1 = cx + math.cos(ang - spread) * rlen
                    y1 = cy + math.sin(ang - spread) * rlen
                    x2 = cx + math.cos(ang + spread) * rlen
                    y2 = cy + math.sin(ang + spread) * rlen
                    xm = cx + math.cos(ang) * rlen * 0.90
                    ym = cy + math.sin(ang) * rlen * 0.90
                    ra = int(28 + 46 * energy + 34 * kick)
                    rdraw.polygon([(cx, cy), (x1, y1), (x2, y2)], fill=(col[0], col[1], col[2], min(130, ra)))
                    rdraw.line([(cx, cy), (xm, ym)],
                               fill=(255, 255, 255, min(185, int(ra * 1.35))), width=max(1, int(side * 0.006)))
                img.alpha_composite(rays_layer)
                draw = ImageDraw.Draw(img)

            # 2. Hanging silver ceiling stem & cap
            stem_w = max(2, int(side * 0.018))
            draw.line([(cx, 0), (cx, cy - rad + 2)], fill=(215, 224, 236, 220), width=stem_w)
            cap_w = rad * 0.28
            cap_h = max(3.0, rad * 0.12)
            draw.rounded_rectangle(
                [cx - cap_w, cy - rad - cap_h * 0.5, cx + cap_w, cy - rad + cap_h * 0.6],
                radius=max(2, int(cap_h * 0.4)),
                fill=(185, 198, 214, 245), outline=(255, 255, 255, 200), width=1,
            )

            # 3. Dark metallic sphere core
            draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad],
                         fill=(26, 30, 42, 250), outline=(225, 235, 248, 175), width=max(1, int(side * 0.01)))

            # 4. 3D spherical mirror tile mosaic with dual-color reactive specular reflections
            lat_bands = 9
            lon_slices = 18
            # Rotating light directions for dynamic shimmer
            l1x, l1y, l1z = math.cos(t * 1.4) * 0.65, -0.45, 0.62
            l2x, l2y, l2z = -math.cos(t * 1.1) * 0.65, 0.35, 0.66
            bright_glints: list[tuple[float, float, tuple[int, int, int], float]] = []

            for b in range(lat_bands):
                lat0 = -math.pi * 0.44 + (b / lat_bands) * (math.pi * 0.88)
                lat1 = -math.pi * 0.44 + ((b + 1) / lat_bands) * (math.pi * 0.88)
                lat_m = 0.5 * (lat0 + lat1)
                clat_m = math.cos(lat_m)
                slat_m = math.sin(lat_m)
                # Slightly fewer tiles near poles for crisp square mirror facets
                cols_n = max(8, int(round(lon_slices * max(0.35, clat_m))))
                dlon = math.tau / cols_n
                for c in range(cols_n):
                    lon0 = spin + c * dlon + (b % 2) * (dlon * 0.5)
                    lon1 = lon0 + dlon * 0.86
                    lon_m = 0.5 * (lon0 + lon1)
                    nz = clat_m * math.cos(lon_m)
                    if nz <= 0.08:
                        continue
                    nx = clat_m * math.sin(lon_m)
                    ny = slat_m

                    # Project 4 corners of this curved mirror tile onto 2D disc
                    lat_a = lat0 + (lat1 - lat0) * 0.08
                    lat_b = lat1 - (lat1 - lat0) * 0.08
                    pts = []
                    for lt, ln in ((lat_a, lon0), (lat_a, lon1), (lat_b, lon1), (lat_b, lon0)):
                        px = cx + rad * math.cos(lt) * math.sin(ln)
                        py = cy + rad * math.sin(lt)
                        pts.append((px, py))

                    # Base chrome shading + colored spotlight reflections + white specular flash
                    base_lum = 48 + int(95 * (nz ** 0.75))
                    dot1 = max(0.0, nx * l1x + ny * l1y + nz * l1z)
                    dot2 = max(0.0, nx * l2x + ny * l2y + nz * l2z)
                    spec1 = (dot1 ** 3.2) * (0.55 + 0.85 * energy + 0.55 * kick)
                    spec2 = (dot2 ** 3.2) * (0.55 + 0.85 * energy + 0.55 * kick)
                    hot = (max(dot1, dot2) ** 7.0) * (0.4 + 0.9 * pulse)

                    # Deterministic mirror sparkle per tile
                    tw = abs(math.sin(spin * 3.0 + b * 4.1 + c * 2.7))
                    spark = 0.55 * pulse if tw > 0.92 else 0.0

                    r_c = min(255, int(base_lum + acc[0] * spec1 + acc2[0] * spec2 + 255 * (hot + spark)))
                    g_c = min(255, int(base_lum + acc[1] * spec1 + acc2[1] * spec2 + 255 * (hot + spark)))
                    b_c = min(255, int(base_lum + 8 + acc[2] * spec1 + acc2[2] * spec2 + 255 * (hot + spark)))
                    draw.polygon(pts, fill=(r_c, g_c, b_c, 250))

                    if hot + spark > 0.62 and len(bright_glints) < 7:
                        gx = cx + rad * nx
                        gy = cy + rad * ny
                        bright_glints.append((gx, gy, (r_c, g_c, b_c), min(1.0, hot + spark)))

            # 5. Crisp 4-point star glints on brightest mirror facets & orbiting disco spots
            glint_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            gdraw = ImageDraw.Draw(glint_layer)
            for gx, gy, gcol, intensity in bright_glints:
                sr = max(3.5, rad * (0.09 + 0.11 * intensity + 0.08 * kick))
                a = int(220 * min(1.0, intensity))
                gdraw.polygon([(gx, gy - sr), (gx + sr * 0.20, gy), (gx, gy + sr), (gx - sr * 0.20, gy)],
                              fill=(255, 255, 255, a))
                gdraw.polygon([(gx - sr, gy), (gx, gy - sr * 0.20), (gx + sr, gy), (gx, gy + sr * 0.20)],
                              fill=(255, 255, 255, a))
                gdraw.ellipse([gx - sr * 0.22, gy - sr * 0.22, gx + sr * 0.22, gy + sr * 0.22],
                              fill=(gcol[0], gcol[1], gcol[2], min(220, a)))

            # Dancing colored light spots orbiting outside the globe on music energy
            for s in range(10):
                ang = spin * (0.9 if s % 2 == 0 else -0.7) + s * (math.tau / 10.0)
                dist = rad * (1.28 + 0.42 * ((s * 0.37 + t * 0.4) % 1.0) + 0.22 * energy)
                sx = cx + math.cos(ang) * dist
                sy = cy + math.sin(ang) * dist
                if not (4 <= sx <= w - 4 and 4 <= sy <= h - 4):
                    continue
                tw = 0.4 + 0.6 * abs(math.sin(t * 5.0 + s * 1.7))
                sr = max(2.2, side * (0.016 + 0.018 * energy + 0.012 * kick) * tw)
                scol = acc[:3] if s % 3 == 0 else (acc2[:3] if s % 3 == 1 else gold[:3])
                gdraw.ellipse([sx - sr, sy - sr, sx + sr, sy + sr],
                              fill=(scol[0], scol[1], scol[2], int((140 + 100 * pulse) * tw)))

            img.alpha_composite(glint_layer)
            return np.asarray(img, dtype=np.uint8)


# ----------------------------------------------------------- Event Countdown
class EventCountdownWidget:
    """Animated New Year / Event countdown banner with flip-style tiles & celebration burst."""

    label = "Event countdown"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#fffbeb", background: str = "#120d07eb") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(48, int(width)), max(28, int(height))
        self._color = color
        self._background = background
        self._title = "NEW YEAR COUNTDOWN"
        self._duration = 300.0
        self._finish_text = "HAPPY NEW YEAR!"
        self._shape = "neon"
        self._bg_opacity: Any = None
        self._accent = "#facc15"
        self._accent2 = "#f59e0b"
        self._origin: float | None = None
        self._last_t = 0.0
        self._paused = False
        self._paused_at = 0.0
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._title = str(data.get("title") or "NEW YEAR COUNTDOWN").strip()[:40]
        try:
            dur = float(data.get("duration_s", 300) or 300)
        except (TypeError, ValueError):
            dur = 300.0
        self._duration = max(0.0, min(86400.0 * 9, dur))
        self._finish_text = str(data.get("finish_text") or "HAPPY NEW YEAR!").strip()[:40]
        self._shape = _norm_shape(data.get("shape"), "neon")
        self._bg_opacity = data.get("bg_opacity")
        self._accent = str(data.get("accent") or "#facc15").strip()
        self._accent2 = str(data.get("accent2") or "#f59e0b").strip()

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            old_dur = self._duration
            self._color = color
            self._background = background
            self._apply_data(data or {})
            if abs(self._duration - old_dur) > 0.5:
                self._origin = None
                self._paused = False

    def restart(self) -> None:
        with self._lock:
            self._origin = None
            self._paused = False
            self._paused_at = 0.0

    def toggle_pause(self) -> bool:
        with self._lock:
            if self._paused:
                self._paused = False
                self._origin = self._last_t - self._paused_at
            else:
                self._paused = True
                origin = self._last_t if self._origin is None else self._origin
                self._paused_at = max(0.0, self._last_t - origin)
            return self._paused

    def add_seconds(self, delta: float) -> None:
        with self._lock:
            self._duration = max(0.0, self._duration + float(delta))

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            self._last_t = float(t)
            if self._origin is None:
                self._origin = float(t)
            elapsed = self._paused_at if self._paused else max(0.0, float(t) - self._origin)
            remaining = max(0.0, self._duration - elapsed)
            finished = remaining <= 0.05

            w, h = self.width, self.height
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img, "RGBA")

            bg = _bg_with_opacity(self._background, self._bg_opacity, (18, 13, 7, 165))
            fg = overlay.parse_color(self._color, (255, 251, 235, 255))
            acc = overlay.parse_color(self._accent, (250, 204, 21, 255))
            acc2 = overlay.parse_color(self._accent2, (245, 158, 11, 255))

            pulse = 0.5 + 0.5 * math.sin(t * (7.0 if finished else 3.0))
            pad_l, pad_r = _draw_widget_card(draw, w, h, self._shape, bg, acc, accent2=acc2, pulse=pulse)

            # Event title eyebrow at top center
            f_title = _font(h * 0.17)
            tb = draw.textbbox((0, 0), self._title.upper(), font=f_title)
            draw.text(((w - (tb[2] - tb[0])) // 2, int(h * 0.10)),
                      self._title.upper(), font=f_title, fill=(*acc[:3], 245))

            if finished:
                f_fin = _font(h * 0.36)
                fb = draw.textbbox((0, 0), self._finish_text, font=f_fin)
                draw.text(((w - (fb[2] - fb[0])) // 2 - fb[0], int(h * 0.42)),
                          self._finish_text, font=f_fin, fill=fg)
                # Celebratory firework-style sparkles around the finished banner!
                for i in range(14):
                    ang = i / 14.0 * math.tau + t * 1.4
                    rad = min(w, h) * (0.28 + 0.16 * ((t * 1.5 + i * 0.2) % 1.0))
                    sx = w * 0.5 + math.cos(ang) * rad * 1.45
                    sy = h * 0.55 + math.sin(ang) * rad * 0.55
                    sr = max(2.5, h * 0.045)
                    col = acc if i % 2 == 0 else acc2
                    draw.polygon([(sx, sy - sr), (sx + sr * 0.4, sy), (sx, sy + sr), (sx - sr * 0.4, sy)],
                                 fill=(*col[:3], 235))
            else:
                total_sec = int(math.ceil(remaining))
                hours, rem = divmod(total_sec, 3600)
                mins, secs = divmod(rem, 60)
                if hours > 0:
                    groups = [(f"{hours:02d}", "HRS"), (f"{mins:02d}", "MIN"), (f"{secs:02d}", "SEC")]
                else:
                    groups = [(f"{mins:02d}", "MIN"), (f"{secs:02d}", "SEC")]

                n = len(groups)
                avail_w = max(40, w - pad_l - pad_r - 12)
                tile_w = min(int(h * 0.72), int(avail_w / (n * 1.32)))
                gap = max(10, int(tile_w * 0.32))
                total_w = n * tile_w + (n - 1) * gap
                start_x = (w - total_w) // 2
                tile_y0 = int(h * 0.32)
                tile_h = int(h * 0.54)
                f_dig = _font(tile_h * 0.62)
                f_unit = _font(h * 0.12, bold=False)

                for i, (digits, unit) in enumerate(groups):
                    tx = start_x + i * (tile_w + gap)
                    draw.rounded_rectangle([tx, tile_y0, tx + tile_w, tile_y0 + tile_h],
                                           radius=max(4, tile_h // 6),
                                           fill=(255, 255, 255, 22), outline=(*acc[:3], 155), width=max(1, h // 48))
                    # Flip-clock center split hairline
                    mid_tile = tile_y0 + tile_h // 2
                    draw.line([(tx + 2, mid_tile), (tx + tile_w - 2, mid_tile)],
                              fill=(0, 0, 0, 110), width=1)
                    db = draw.textbbox((0, 0), digits, font=f_dig)
                    draw.text((tx + (tile_w - (db[2] - db[0])) // 2 - db[0],
                               tile_y0 + (tile_h - (db[3] - db[1])) // 2 - db[1] - int(tile_h * 0.06)),
                              digits, font=f_dig, fill=fg)
                    ub = draw.textbbox((0, 0), unit, font=f_unit)
                    draw.text((tx + (tile_w - (ub[2] - ub[0])) // 2, tile_y0 + tile_h - int(h * 0.14)),
                              unit, font=f_unit, fill=(*acc2[:3], 220))
                    # Blinking colon separator between tiles
                    if i < n - 1:
                        col_a = 240 if int(t * 2) % 2 == 0 else 80
                        cx = tx + tile_w + gap // 2
                        cr = max(2, int(h * 0.028))
                        for dy in (-tile_h * 0.16, tile_h * 0.16):
                            draw.ellipse([cx - cr, mid_tile + dy - cr, cx + cr, mid_tile + dy + cr],
                                         fill=(*acc[:3], col_a))

            return np.asarray(img, dtype=np.uint8)


# --------------------------------------------------------------- Neon Tube Sign
class NeonSignWidget:
    """Realistic glowing & flickering neon tube sign floating natively over video."""

    label = "Neon tube sign"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#fff5fb", background: str = "#0f141d00") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(48, int(width)), max(28, int(height))
        self._color = color
        self._background = background
        self._text = "PARTY LIVE"
        self._subtitle = ""
        self._shape = "neon"
        self._bg_opacity: Any = 0
        self._accent = "#ff2e93"
        self._accent2 = "#22d3ee"
        self._flicker = True
        self._audio_source = "auto"
        self._reactivity = 1.25
        self._audio = _AudioReactiveState()
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._text = str(data.get("text") or "PARTY LIVE").strip()[:32] or "PARTY LIVE"
        self._subtitle = str(data.get("subtitle") or "").strip()[:36]
        self._shape = _norm_shape(data.get("shape"), "neon")
        self._bg_opacity = data.get("bg_opacity", 0)
        self._accent = str(data.get("accent") or "#ff2e93").strip()
        self._accent2 = str(data.get("accent2") or "#22d3ee").strip()
        self._flicker = bool(data.get("flicker", True))
        src = str(data.get("audio_source") or "auto").strip().lower()
        self._audio_source = src if src in AUDIO_REACTIVE_SOURCES else "auto"
        try:
            self._reactivity = max(0.3, min(2.5, float(data.get("reactivity", 1.25) or 1.25)))
        except (TypeError, ValueError):
            self._reactivity = 1.25

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.push_level(channel, peak_db, rms_db)

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def frame(self, t: float) -> np.ndarray:
        from PIL import ImageFilter

        with self._lock:
            w, h = self.width, self.height
            energy, punch, _live = self._audio.sample(t, self._audio_source, self._reactivity)
            # Authentic occasional neon tube micro-flicker + continuous gas-discharge breathing
            flick = 1.0
            if self._flicker:
                fmod = (t * 0.7) % 4.3
                if 3.92 < fmod < 3.97 or 4.02 < fmod < 4.05:
                    flick = 0.55
            breathe = 0.84 + 0.16 * math.sin(t * 4.6)
            glow_mult = min(1.25, (0.68 + 0.36 * energy + 0.28 * punch) * flick) * breathe

            bg = _bg_with_opacity(self._background, self._bg_opacity, (15, 20, 29, 0))
            fg = overlay.parse_color(self._color, (255, 245, 251, 255))
            acc = overlay.parse_color(self._accent, (255, 46, 147, 255))
            acc2 = overlay.parse_color(self._accent2, (34, 211, 238, 255))

            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            if bg[3] > 0:
                draw_bg = ImageDraw.Draw(img, "RGBA")
                _draw_widget_card(draw_bg, w, h, self._shape, bg, acc, accent2=acc2, pulse=energy)

            # Multi-pass neon glow layer (frame + glowing text halo)
            glow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            gd = ImageDraw.Draw(glow_layer)
            pad = max(6, int(min(w, h) * 0.10))
            rad = max(6, int(h * 0.22))
            tube_w = max(2, int(h * 0.042))
            gd.rounded_rectangle(
                [pad, pad, w - pad - 1, h - pad - 1],
                radius=rad,
                outline=(*acc[:3], min(255, int(198 * glow_mult))),
                width=tube_w + 3,
            )
            # Subtle traveling highlight glint chasing the top/bottom neon tube edge
            glint_x = pad + rad + ((t * 0.45) % 1.0) * max(4.0, (w - 2 * (pad + rad)))
            glint_r = max(3.0, tube_w * 1.45)
            gd.ellipse([glint_x - glint_r, pad - glint_r * 0.55,
                        glint_x + glint_r, pad + glint_r * 0.55],
                       fill=(*acc2[:3], min(255, int(205 * flick))))
            gd.ellipse([w - glint_x - glint_r, h - pad - 1 - glint_r * 0.55,
                        w - glint_x + glint_r, h - pad - 1 + glint_r * 0.55],
                       fill=(*acc2[:3], min(255, int(205 * flick))))

            f_main = _font(h * (0.36 if self._subtitle else 0.46))
            tb = gd.textbbox((0, 0), self._text, font=f_main)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            # Auto-shrink slightly if long text exceeds box
            if tw > w - pad * 3:
                scale = (w - pad * 3) / max(1.0, float(tw))
                f_main = _font(max(10.0, h * (0.36 if self._subtitle else 0.46) * scale))
                tb = gd.textbbox((0, 0), self._text, font=f_main)
                tw, th = tb[2] - tb[0], tb[3] - tb[1]
            tx = (w - tw) // 2 - tb[0]
            ty = int((h * (0.40 if self._subtitle else 0.50)) - th / 2) - tb[1]
            gd.text((tx, ty), self._text, font=f_main,
                    fill=(*acc[:3], min(255, int(205 * glow_mult))))
            if self._subtitle:
                f_sub = _font(h * 0.19, bold=False)
                sb = gd.textbbox((0, 0), self._subtitle, font=f_sub)
                sx = (w - (sb[2] - sb[0])) // 2 - sb[0]
                sy = int(h * 0.72) - (sb[3] - sb[1]) // 2 - sb[1]
                gd.text((sx, sy), self._subtitle, font=f_sub,
                        fill=(*acc2[:3], min(255, int(195 * glow_mult))))

            blurred = glow_layer.filter(ImageFilter.GaussianBlur(max(2.5, min(9.0, h * 0.085))))
            img.alpha_composite(blurred)
            img.alpha_composite(glow_layer)

            # Crisp white-hot glass core on top
            core = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            cd = ImageDraw.Draw(core)
            cd.rounded_rectangle(
                [pad, pad, w - pad - 1, h - pad - 1],
                radius=rad,
                outline=(*fg[:3], min(255, int(215 * flick))),
                width=max(1, tube_w // 2),
            )
            cd.text((tx, ty), self._text, font=f_main, fill=(*fg[:3], min(255, int(250 * flick))))
            if self._subtitle:
                cd.text((sx, sy), self._subtitle, font=f_sub,
                        fill=(255, 255, 255, min(255, int(210 * flick))))
            img.alpha_composite(core)
            return np.asarray(img, dtype=np.uint8)


# --------------------------------------------------------------- DJ Vinyl Deck
class VinylDeckWidget:
    """Spinning 3D DJ vinyl turntable synced to live audio & Studio Music Player."""

    label = "DJ vinyl deck"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#ffffff", background: str = "#0f141d00") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(48, int(width)), max(48, int(height))
        self._color = color
        self._background = background
        self._label_text = "DJ LIVE"
        self._track_title = ""
        self._track_artist = ""
        self._shape = "minimal"
        self._bg_opacity: Any = 0
        self._accent = "#22d3ee"
        self._accent2 = "#f43f5e"
        self._spin_speed = 1.0
        self._audio_source = "auto"
        self._reactivity = 1.3
        self._audio = _AudioReactiveState()
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._label_text = str(data.get("label") or "DJ LIVE").strip()[:18] or "DJ LIVE"
        self._shape = _norm_shape(data.get("shape"), "minimal")
        self._bg_opacity = data.get("bg_opacity", 0)
        self._accent = str(data.get("accent") or "#22d3ee").strip()
        self._accent2 = str(data.get("accent2") or "#f43f5e").strip()
        src = str(data.get("audio_source") or "auto").strip().lower()
        self._audio_source = src if src in AUDIO_REACTIVE_SOURCES else "auto"
        try:
            self._spin_speed = max(0.2, min(3.0, float(data.get("spin_speed", 1.0) or 1.0)))
        except (TypeError, ValueError):
            self._spin_speed = 1.0
        try:
            self._reactivity = max(0.3, min(2.5, float(data.get("reactivity", 1.3) or 1.3)))
        except (TypeError, ValueError):
            self._reactivity = 1.3

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.push_level(channel, peak_db, rms_db)

    def set_music_track(self, title: str, artist: str) -> None:
        with self._lock:
            self._track_title = (title or "").strip()
            self._track_artist = (artist or "").strip()

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            w, h = self.width, self.height
            energy, punch, _live = self._audio.sample(t, self._audio_source, self._reactivity)
            bg = _bg_with_opacity(self._background, self._bg_opacity, (15, 20, 29, 0))
            fg = overlay.parse_color(self._color, (255, 255, 255, 255))
            acc = overlay.parse_color(self._accent, (34, 211, 238, 255))
            acc2 = overlay.parse_color(self._accent2, (244, 63, 94, 255))

            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            if bg[3] > 0:
                _draw_widget_card(ImageDraw.Draw(img, "RGBA"), w, h, self._shape, bg, acc,
                                  accent2=acc2, pulse=energy)

            cx = w * 0.47
            cy = h * 0.48
            rad = min(w * 0.41, h * 0.40)

            # Audio-reactive neon platter rim halo (alpha-composited)
            halo = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            hd = ImageDraw.Draw(halo)
            hr = rad * (1.06 + 0.08 * punch)
            hd.ellipse([cx - hr, cy - hr, cx + hr, cy + hr],
                       outline=(*acc[:3], min(255, int(130 + 115 * energy))), width=max(3, int(rad * 0.07)))
            img.alpha_composite(halo)

            draw = ImageDraw.Draw(img)
            # Outer brushed-metal platter + strobe dots
            pr = rad * 1.03
            draw.ellipse([cx - pr, cy - pr, cx + pr, cy + pr], fill=(28, 34, 46, 240),
                         outline=(180, 195, 215, 160), width=max(1, int(rad * 0.025)))
            spin = t * 2.1 * self._spin_speed
            for i in range(24):
                ang = (i / 24.0) * math.tau + spin
                dx = cx + math.cos(ang) * (rad * 0.995)
                dy = cy + math.sin(ang) * (rad * 0.995)
                dr = max(1.5, rad * 0.018)
                col = acc if i % 2 == 0 else acc2
                draw.ellipse([dx - dr, dy - dr, dx + dr, dy + dr],
                             fill=(*col[:3], min(255, int(145 + 110 * energy))))

            # Black vinyl disc + concentric grooves
            draw.ellipse([cx - rad * 0.94, cy - rad * 0.94, cx + rad * 0.94, cy + rad * 0.94],
                         fill=(14, 16, 22, 250))
            for g in range(6):
                gr = rad * (0.42 + g * 0.085)
                col = _lerp_rgb((36, 40, 52), acc[:3], 0.16 + 0.24 * energy)
                draw.ellipse([cx - gr, cy - gr, cx + gr, cy + gr], outline=(*col, 160), width=1)

            # Rotating glossy sheen wedges on the vinyl surface
            sheen = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            sd = ImageDraw.Draw(sheen)
            for base_a in (0.45, 0.45 + math.pi):
                a0 = math.degrees(base_a + math.sin(spin * 0.5) * 0.18)
                sd.pieslice([cx - rad * 0.92, cy - rad * 0.92, cx + rad * 0.92, cy + rad * 0.92],
                            start=a0, end=a0 + 26, fill=(255, 255, 255, int(36 + 30 * energy)))
            img.alpha_composite(sheen)
            draw = ImageDraw.Draw(img)

            # Spinning center record label
            lr = rad * 0.34
            draw.ellipse([cx - lr, cy - lr, cx + lr, cy + lr],
                         fill=(*acc2[:3], 245), outline=(*acc[:3], 220), width=max(2, int(rad * 0.03)))
            # Rotating index stripe on label so spin is unmistakable
            ix = cx + math.cos(spin) * (lr * 0.78)
            iy = cy + math.sin(spin) * (lr * 0.78)
            draw.line([(cx, cy), (ix, iy)], fill=(255, 255, 255, 190), width=max(2, int(rad * 0.04)))
            sr = max(3.0, rad * 0.065)
            draw.ellipse([cx - sr, cy - sr, cx + sr, cy + sr], fill=(220, 230, 240, 255))

            # Pivoted metallic DJ tonearm on the right side
            piv_x, piv_y = cx + rad * 0.98, cy - rad * 0.68
            tip_x = cx + rad * (0.58 + 0.03 * math.sin(t * 2.0))
            tip_y = cy + rad * (0.36 + 0.04 * punch)
            pr_piv = max(5.0, rad * 0.11)
            draw.ellipse([piv_x - pr_piv, piv_y - pr_piv, piv_x + pr_piv, piv_y + pr_piv],
                         fill=(140, 152, 170, 245), outline=(255, 255, 255, 180), width=2)
            draw.line([(piv_x, piv_y), (tip_x, tip_y)], fill=(215, 224, 238, 245),
                      width=max(3, int(rad * 0.055)))
            draw.ellipse([tip_x - 4, tip_y - 4, tip_x + 4, tip_y + 4], fill=(*acc[:3], 255))

            # Optional caption pill at bottom (synced track title or DJ label)
            caption = (self._track_title or self._label_text)[:22]
            if caption:
                f_cap = _font(max(10.0, h * 0.082))
                cb = draw.textbbox((0, 0), caption, font=f_cap)
                cw = cb[2] - cb[0]
                tx = int((w - cw) / 2) - cb[0]
                ty = int(h - (cb[3] - cb[1]) - h * 0.03) - cb[1]
                draw.text((tx + 1, ty + 1), caption, font=f_cap, fill=(0, 0, 0, 190))
                draw.text((tx, ty), caption, font=f_cap, fill=fg)
            return np.asarray(img, dtype=np.uint8)


# --------------------------------------------------------------- Beat Halo Ring
class BeatRingWidget:
    """Audio-reactive neon LED halo frame designed to surround a webcam or logo."""

    label = "Beat halo ring"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#ffffff", background: str = "#0f141d00") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(48, int(width)), max(48, int(height))
        self._color = color
        self._background = background
        self._ring_style = "circle"   # "circle" | "hex" | "frame"
        self._shape = "minimal"
        self._bg_opacity: Any = 0
        self._accent = "#a855f7"
        self._accent2 = "#22d3ee"
        self._ticks = 36
        self._audio_source = "auto"
        self._reactivity = 1.35
        self._audio = _AudioReactiveState()
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        rs = str(data.get("ring_style") or "circle").strip().lower()
        self._ring_style = rs if rs in ("circle", "hex", "frame") else "circle"
        self._shape = _norm_shape(data.get("shape"), "minimal")
        self._bg_opacity = data.get("bg_opacity", 0)
        self._accent = str(data.get("accent") or "#a855f7").strip()
        self._accent2 = str(data.get("accent2") or "#22d3ee").strip()
        src = str(data.get("audio_source") or "auto").strip().lower()
        self._audio_source = src if src in AUDIO_REACTIVE_SOURCES else "auto"
        try:
            self._reactivity = max(0.3, min(2.5, float(data.get("reactivity", 1.35) or 1.35)))
        except (TypeError, ValueError):
            self._reactivity = 1.35

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.push_level(channel, peak_db, rms_db)

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            w, h = self.width, self.height
            energy, punch, _live = self._audio.sample(t, self._audio_source, self._reactivity)
            acc = overlay.parse_color(self._accent, (168, 85, 247, 255))
            acc2 = overlay.parse_color(self._accent2, (34, 211, 238, 255))

            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            cx, cy = w * 0.5, h * 0.5
            lw = max(3, int(min(w, h) * (0.022 + 0.014 * punch)))

            if self._ring_style == "frame":
                pad = max(8, int(min(w, h) * 0.06))
                rad = max(8, int(min(w, h) * 0.12))
                draw.rounded_rectangle([pad, pad, w - pad - 1, h - pad - 1], radius=rad,
                                       outline=(*acc[:3], min(255, int(135 + 115 * energy))), width=lw + 4)
                draw.rounded_rectangle([pad, pad, w - pad - 1, h - pad - 1], radius=rad,
                                       outline=(*acc2[:3], 240), width=max(2, lw // 2))
                return np.asarray(img, dtype=np.uint8)

            base_r = min(w, h) * 0.36
            if self._ring_style == "hex":
                pts = [
                    (cx + math.cos(i * math.tau / 6.0 + t * 0.35) * base_r,
                     cy + math.sin(i * math.tau / 6.0 + t * 0.35) * base_r)
                    for i in range(6)
                ]
                draw.polygon(pts, outline=(*acc[:3], min(255, int(165 + 90 * punch))), width=lw + 3)
                draw.polygon(pts, outline=(255, 255, 255, 210), width=max(1, lw // 2))
            else:
                draw.ellipse([cx - base_r, cy - base_r, cx + base_r, cy + base_r],
                             outline=(*acc[:3], min(255, int(165 + 90 * punch))), width=lw + 2)
                draw.ellipse([cx - base_r, cy - base_r, cx + base_r, cy + base_r],
                             outline=(255, 255, 255, 195), width=max(1, lw // 2))

            # Radial audio-reactive spectrum ticks around the ring!
            for i in range(self._ticks):
                ang = (i / self._ticks) * math.tau + t * 0.45
                wave = 0.25 + 0.75 * abs(math.sin(ang * 3.0 - t * 4.5 + i * 0.3))
                tick_len = min(w, h) * (0.03 + 0.095 * wave * (0.45 + 0.95 * energy + 0.65 * punch))
                r0 = base_r + lw * 0.6
                r1 = r0 + tick_len
                frac = (i / self._ticks + t * 0.15) % 1.0
                rgb = _lerp_rgb(acc[:3], acc2[:3], 0.5 + 0.5 * math.sin(frac * math.tau))
                draw.line(
                    [(cx + math.cos(ang) * r0, cy + math.sin(ang) * r0),
                     (cx + math.cos(ang) * r1, cy + math.sin(ang) * r1)],
                    fill=(*rgb, min(255, int(170 + 85 * energy))),
                    width=max(2, int(min(w, h) * 0.015)),
                )
            return np.asarray(img, dtype=np.uint8)


# --------------------------------------------------------------- Club VU Meter
class VuMeterWidget:
    """Glowing club stereo analog VU needle & segmented LED peak meter."""

    label = "Club VU meter"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#f8fafc", background: str = "#0f141d99") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(80, int(width)), max(48, int(height))
        self._color = color
        self._background = background
        self._title = "VU METER"
        self._shape = "glass"
        self._bg_opacity: Any = 55
        self._accent = "#22c55e"
        self._accent2 = "#f43f5e"
        self._audio_source = "auto"
        self._reactivity = 1.25
        self._audio = _AudioReactiveState()
        self._peak_hold = 0.0
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._title = str(data.get("title") or "VU METER").strip()[:20]
        self._shape = _norm_shape(data.get("shape"), "glass")
        self._bg_opacity = data.get("bg_opacity", 55)
        self._accent = str(data.get("accent") or "#22c55e").strip()
        self._accent2 = str(data.get("accent2") or "#f43f5e").strip()
        src = str(data.get("audio_source") or "auto").strip().lower()
        self._audio_source = src if src in AUDIO_REACTIVE_SOURCES else "auto"
        try:
            self._reactivity = max(0.3, min(2.5, float(data.get("reactivity", 1.25) or 1.25)))
        except (TypeError, ValueError):
            self._reactivity = 1.25

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.push_level(channel, peak_db, rms_db)

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            w, h = self.width, self.height
            energy, punch, _live = self._audio.sample(t, self._audio_source, self._reactivity)
            level = max(0.04, min(1.0, energy * 0.85 + punch * 0.38))
            self._peak_hold = max(level, self._peak_hold * 0.94)

            bg = _bg_with_opacity(self._background, self._bg_opacity, (15, 20, 29, 140))
            fg = overlay.parse_color(self._color, (248, 250, 252, 255))
            acc = overlay.parse_color(self._accent, (34, 197, 94, 255))
            acc2 = overlay.parse_color(self._accent2, (244, 63, 94, 255))

            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img, "RGBA")
            _draw_widget_card(draw, w, h, self._shape, bg, acc, accent2=acc2, pulse=level)

            # Analog arc scale centered at bottom
            cx = w * 0.5
            cy = h * 0.90
            arc_r = min(w * 0.40, h * 0.68)
            n_segs = 18
            for i in range(n_segs):
                frac = i / (n_segs - 1)
                ang = math.pi + 0.35 + frac * (math.pi - 0.70)
                lit = frac <= level + 0.02
                is_peak = abs(frac - self._peak_hold) < (1.0 / n_segs)
                col = acc[:3] if frac < 0.65 else ((250, 204, 21) if frac < 0.84 else acc2[:3])
                alpha = 245 if (lit or is_peak) else 58
                r0 = arc_r * 0.82
                r1 = arc_r * (1.04 if lit else 0.96)
                draw.line(
                    [(cx + math.cos(ang) * r0, cy + math.sin(ang) * r0),
                     (cx + math.cos(ang) * r1, cy + math.sin(ang) * r1)],
                    fill=(*col, alpha),
                    width=max(2, int(arc_r * 0.085)),
                )

            # Sweeping glowing analog needle
            needle_ang = math.pi + 0.35 + level * (math.pi - 0.70)
            nx = cx + math.cos(needle_ang) * (arc_r * 0.96)
            ny = cy + math.sin(needle_ang) * (arc_r * 0.96)
            draw.line([(cx, cy), (nx, ny)], fill=(*acc2[:3], 170), width=max(4, int(h * 0.045)))
            draw.line([(cx, cy), (nx, ny)], fill=(255, 255, 255, 245), width=max(2, int(h * 0.02)))
            pr = max(4.0, h * 0.07)
            draw.ellipse([cx - pr, cy - pr, cx + pr, cy + pr], fill=(220, 230, 242, 255))

            if self._title:
                f_lbl = _font(max(9.0, h * 0.14))
                tb = draw.textbbox((0, 0), self._title, font=f_lbl)
                draw.text(((w - (tb[2] - tb[0])) // 2 - tb[0], int(h * 0.50)),
                          self._title, font=f_lbl, fill=(*fg[:3], 220))
            return np.asarray(img, dtype=np.uint8)


# --------------------------------------------------------------- Party Hype Gauge
class HypeMeterWidget:
    """Vertical audio-reactive party energy & flame gauge with manual hype boost."""

    label = "Party hype gauge"

    def __init__(self, width: int, height: int, data: dict[str, Any] | None = None,
                 color: str = "#fff7ed", background: str = "#140c0a99") -> None:
        self._lock = threading.Lock()
        self.width, self.height = max(44, int(width)), max(80, int(height))
        self._color = color
        self._background = background
        self._label = "HYPE"
        self._shape = "pill"
        self._bg_opacity: Any = 45
        self._accent = "#f97316"
        self._accent2 = "#facc15"
        self._boost: float = 0.0
        self._audio_source = "auto"
        self._reactivity = 1.35
        self._audio = _AudioReactiveState()
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._label = str(data.get("label") or "HYPE").strip()[:12] or "HYPE"
        self._shape = _norm_shape(data.get("shape"), "pill")
        self._bg_opacity = data.get("bg_opacity", 45)
        self._accent = str(data.get("accent") or "#f97316").strip()
        self._accent2 = str(data.get("accent2") or "#facc15").strip()
        src = str(data.get("audio_source") or "auto").strip().lower()
        self._audio_source = src if src in AUDIO_REACTIVE_SOURCES else "auto"
        try:
            self._reactivity = max(0.3, min(2.5, float(data.get("reactivity", 1.35) or 1.35)))
        except (TypeError, ValueError):
            self._reactivity = 1.35

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.push_level(channel, peak_db, rms_db)

    def boost(self, amount: float = 0.35) -> None:
        with self._lock:
            self._boost = min(1.0, self._boost + float(amount))

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            w, h = self.width, self.height
            energy, punch, _live = self._audio.sample(t, self._audio_source, self._reactivity)
            self._boost *= 0.96
            fill_level = max(0.08, min(1.0, energy * 0.72 + punch * 0.30 + self._boost))

            bg = _bg_with_opacity(self._background, self._bg_opacity, (20, 12, 10, 120))
            fg = overlay.parse_color(self._color, (255, 247, 237, 255))
            acc = overlay.parse_color(self._accent, (249, 115, 22, 255))
            acc2 = overlay.parse_color(self._accent2, (250, 204, 21, 255))

            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img, "RGBA")
            _draw_widget_card(draw, w, h, self._shape, bg, acc, accent2=acc2, pulse=fill_level)

            # Vertical segmented plasma bar inside the gauge
            pad_x = max(8, int(w * 0.22))
            top_y = int(h * 0.22)
            bot_y = int(h * 0.84)
            bar_h = max(20, bot_y - top_y)
            n_segs = 14
            seg_gap = max(2, int(bar_h * 0.02))
            seg_h = max(3, (bar_h - (n_segs - 1) * seg_gap) // n_segs)
            for i in range(n_segs):
                frac = (i + 1) / n_segs
                sy1 = bot_y - i * (seg_h + seg_gap)
                sy0 = sy1 - seg_h
                lit = frac <= fill_level + 0.04
                col = _lerp_rgb(acc[:3], acc2[:3], frac)
                a = 245 if lit else 42
                draw.rounded_rectangle([pad_x, sy0, w - pad_x, sy1], radius=max(2, seg_h // 2),
                                       fill=(*col, a))

            # Dancing sparks above the active bar crest!
            crest_y = bot_y - int(bar_h * fill_level)
            for sp in range(5):
                phase = (t * 2.4 + sp * 0.23) % 1.0
                sx = w * 0.5 + math.sin(t * 7.0 + sp * 2.1) * (w * 0.22)
                sy = max(4.0, crest_y - phase * (h * 0.14))
                sr = max(2.0, w * 0.055 * (1.0 - phase * 0.5))
                draw.ellipse([sx - sr, sy - sr, sx + sr, sy + sr],
                             fill=(*acc2[:3], int(235 * (1.0 - phase))))

            # Top percentage + bottom HYPE label
            pct_txt = f"{int(round(fill_level * 100))}%"
            f_pct = _font(max(10.0, w * 0.22))
            pb = draw.textbbox((0, 0), pct_txt, font=f_pct)
            draw.text(((w - (pb[2] - pb[0])) // 2 - pb[0], int(h * 0.04)),
                      pct_txt, font=f_pct, fill=(*acc2[:3], 250))
            f_lbl = _font(max(9.0, w * 0.19))
            lb = draw.textbbox((0, 0), self._label, font=f_lbl)
            draw.text(((w - (lb[2] - lb[0])) // 2 - lb[0], int(h * 0.87)),
                      self._label, font=f_lbl, fill=fg)
            return np.asarray(img, dtype=np.uint8)
