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
NATIVE_WIDGET_KINDS: tuple[str, ...] = ("social", "goal", "counter", "now_playing", "qr")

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

    def _render_card(self, pid: str, handle: str, prefix: str) -> Image.Image:
        w, h = self.width, self.height
        card = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(card)
        rad = max(6, int(h * 0.28))
        bg = overlay.parse_color(self._background, (15, 20, 29, 232))
        draw.rounded_rectangle([1, 1, w - 2, h - 2], radius=rad,
                               fill=bg, outline=(255, 255, 255, 55), width=max(1, h // 48))
        badge_sz = max(16, int(h * 0.62))
        bx = max(8, int(h * 0.22))
        by = (h - badge_sz) // 2
        _draw_platform_glyph(draw, pid, bx, by, badge_sz)

        tx = bx + badge_sz + max(10, int(h * 0.22))
        fg = overlay.parse_color(self._color, (255, 255, 255, 255))
        if prefix:
            f_small = _font(h * 0.22)
            f_big = _font(h * 0.36)
            draw.text((tx, int(h * 0.14)), prefix.upper(), font=f_small, fill=(*fg[:3], 175))
            draw.text((tx, int(h * 0.44)), handle, font=f_big, fill=fg)
        else:
            f_big = _font(h * 0.42)
            bbox = draw.textbbox((0, 0), handle, font=f_big)
            ty = (h - (bbox[3] - bbox[1])) // 2 - bbox[1]
            draw.text((tx, ty), handle, font=f_big, fill=fg)
        return card

    def _build(self, data: dict[str, Any]) -> None:
        handles = self._normalize_handles(data)
        prefix = str(data.get("prefix", "Follow") or "").strip()
        self._interval = max(1.5, min(60.0, float(data.get("interval_s", 5.0) or 5.0)))
        self._cards = [self._render_card(pid, handle, prefix) for pid, handle in handles]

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
        self._apply_data(data or {})
        self._cached_key = ""
        self._cached: np.ndarray | None = None

    def _apply_data(self, data: dict[str, Any]) -> None:
        self._title = str(data.get("title") or "Follower Goal").strip()
        try:
            self._current = max(0.0, float(data.get("current", 45)))
        except (TypeError, ValueError):
            self._current = 0.0
        try:
            self._target = max(1.0, float(data.get("target", 100)))
        except (TypeError, ValueError):
            self._target = 100.0
        self._unit = str(data.get("unit") or "").strip()[:12]
        self._accent = str(data.get("accent") or "#22c55e").strip()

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
            key = f"{self._title}|{self._current}|{self._target}|{self._unit}|{self._accent}|{self._color}|{self._background}|{pulse_step}"
            if key == self._cached_key and self._cached is not None:
                return self._cached

            w, h = self.width, self.height
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            rad = max(6, int(h * 0.22))
            bg = overlay.parse_color(self._background, (15, 20, 29, 232))
            fg = overlay.parse_color(self._color, (255, 255, 255, 255))
            acc = overlay.parse_color(self._accent, (34, 197, 94, 255))
            border_alpha = 180 if ratio >= 1.0 else 65
            border_col = (*acc[:3], border_alpha) if ratio >= 1.0 else (255, 255, 255, 65)
            draw.rounded_rectangle([1, 1, w - 2, h - 2], radius=rad,
                                   fill=bg, outline=border_col, width=max(1, h // 42))

            pad_x = max(10, int(w * 0.035))
            f_title = _font(h * 0.28)
            f_num = _font(h * 0.28)
            pct = int(round(ratio * 100))
            unit = f" {self._unit}" if self._unit else ""
            right_txt = f"{self._fmt(self._current)} / {self._fmt(self._target)}{unit}  ({pct}%)"
            draw.text((pad_x, int(h * 0.14)), self._title, font=f_title, fill=fg)
            rb = draw.textbbox((0, 0), right_txt, font=f_num)
            draw.text((w - pad_x - (rb[2] - rb[0]), int(h * 0.14)), right_txt,
                      font=f_num, fill=(*acc[:3], 255))

            bar_y0 = int(h * 0.56)
            bar_h = max(8, int(h * 0.26))
            bar_rad = max(3, bar_h // 2)
            draw.rounded_rectangle([pad_x, bar_y0, w - pad_x, bar_y0 + bar_h],
                                   radius=bar_rad, fill=(255, 255, 255, 36))
            fill_w = int((w - 2 * pad_x) * ratio)
            if fill_w >= 4:
                fill_col = acc
                if ratio >= 1.0:
                    boost = int(28 * (0.5 + 0.5 * math.sin(pulse_step * math.pi / 6.0)))
                    fill_col = (min(255, acc[0] + boost), min(255, acc[1] + boost),
                                min(255, acc[2] + boost), 255)
                draw.rounded_rectangle([pad_x, bar_y0, pad_x + fill_w, bar_y0 + bar_h],
                                       radius=bar_rad, fill=fill_col)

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
        val_a = int(data.get("value_a", 0) or 0)
        label_b = str(data.get("label_b") or "Losses").strip()
        val_b = int(data.get("value_b", 0) or 0)
        acc_a = overlay.parse_color(str(data.get("accent_a") or "#38bdf8"), (56, 189, 248, 255))
        acc_b = overlay.parse_color(str(data.get("accent_b") or "#f43f5e"), (244, 63, 94, 255))
        bg = overlay.parse_color(self._background, (15, 20, 29, 232))
        fg = overlay.parse_color(self._color, (255, 255, 255, 255))

        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rad = max(6, int(h * 0.22))
        draw.rounded_rectangle([1, 1, w - 2, h - 2], radius=rad,
                               fill=bg, outline=(255, 255, 255, 58), width=max(1, h // 42))

        if mode == "versus":
            mid = w // 2
            # Colored side accents
            bar = max(4, int(w * 0.022))
            draw.rounded_rectangle([2, 6, 2 + bar, h - 7], radius=2, fill=acc_a)
            draw.rounded_rectangle([w - 3 - bar, 6, w - 3, h - 7], radius=2, fill=acc_b)
            draw.line([(mid, int(h * 0.18)), (mid, int(h * 0.82))], fill=(255, 255, 255, 50), width=2)
            f_lbl = _font(h * 0.22)
            f_val = _font(h * 0.46)
            for cx, lbl, val, acc in (
                (mid // 2, label_a, str(val_a), acc_a),
                (mid + mid // 2, label_b, str(val_b), acc_b),
            ):
                lb = draw.textbbox((0, 0), lbl.upper(), font=f_lbl)
                draw.text((cx - (lb[2] - lb[0]) // 2, int(h * 0.12)),
                          lbl.upper(), font=f_lbl, fill=(*fg[:3], 185))
                vb = draw.textbbox((0, 0), val, font=f_val)
                draw.text((cx - (vb[2] - vb[0]) // 2, int(h * 0.38)),
                          val, font=f_val, fill=acc)
        else:
            pad = max(10, int(w * 0.06))
            bar = max(4, int(w * 0.025))
            draw.rounded_rectangle([2, 6, 2 + bar, h - 7], radius=2, fill=acc_a)
            f_lbl = _font(h * 0.26)
            f_val = _font(h * 0.54)
            lb = draw.textbbox((0, 0), label_a.upper(), font=f_lbl)
            draw.text((pad + bar, (h - (lb[3] - lb[1])) // 2 - lb[1]),
                      label_a.upper(), font=f_lbl, fill=(*fg[:3], 210))
            vtxt = str(val_a)
            vb = draw.textbbox((0, 0), vtxt, font=f_val)
            draw.text((w - pad - (vb[2] - vb[0]), (h - (vb[3] - vb[1])) // 2 - vb[1]),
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
        self._source = "auto"
        self._manual_title = ""
        self._manual_artist = ""
        self._accent = "#a855f7"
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
        self._show_bars = bool(data.get("show_bars", True))
        if data.get("fallback_track"):
            self._fallback_track = str(data["fallback_track"])

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})
            self._last_poll = 0.0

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
            draw = ImageDraw.Draw(img)
            rad = max(6, int(h * 0.24))
            bg = overlay.parse_color(self._background, (15, 20, 29, 232))
            fg = overlay.parse_color(self._color, (255, 255, 255, 255))
            acc = overlay.parse_color(self._accent, (168, 85, 247, 255))
            draw.rounded_rectangle([1, 1, w - 2, h - 2], radius=rad,
                                   fill=bg, outline=(*acc[:3], 130), width=max(1, h // 44))

            tx = max(12, int(h * 0.24))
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
