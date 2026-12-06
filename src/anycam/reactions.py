"""Synchronized on-canvas visual reactions for the Studio Soundboard.

Reactions render onto one permanent top-most (``zorder=9999``) compositor pad
owned by ``AnyCamEngine``:

- **Zero idle CPU:** When no bursts are active, the compositor pad sits at
  ``alpha=0.0`` and the feeder thread blocks on a ``threading.Event``.
- **Zero rebuilds:** Triggering any reaction wakes the thread in ``< 1 ms``
  without touching ``scene.layers`` or rebuilding the GStreamer canvas.
- **Composable bursts:** Supports timed bursts of all 40+ ``particles.PRESETS``
  animations, physics-driven **Emoji Explosion Bursts**, elastic broadcast
  **Callout Badges**, and accent-colored **Screen/Edge Flashes** — all able to
  overlap cleanly with smooth ease-in/ease-out envelopes.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
import random
import sys
import threading
import time
import weakref

import gi
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from . import emoji, overlay, particles  # noqa: E402
from .model import SoundboardPad  # noqa: E402

Gst.init(None)

MAX_INTERNAL_WIDTH: int = 800
MAX_ACTIVE_BURSTS: int = 8
DEFAULT_FPS: int = 25

# Map common soundboard emoji characters to bundled Noto PNG fallbacks when
# the exact codepoint is not in AnyCam's curated 173-emoji subset.
_EMOJI_BUNDLED_FALLBACKS: dict[str, str] = {
    "1f3ba": "1f389",  # trumpet -> party popper
    "1f44f": "1f389",  # clapping -> party popper
    "1f64c": "1f389",  # raising hands -> party popper
    "1f941": "1f3b5",  # drum -> music note
    "1f4b8": "1f4b0",  # flying money -> money bag
    "1f622": "1f4a7",  # crying -> droplet
    "1f997": "2728",   # cricket -> sparkles
    "1f300": "1f4ab",  # cyclone/boing -> dizzy star
    "1f923": "1f602",  # rofl -> joy
    "1f4bf": "1f4ab",  # cd -> dizzy star
    "274c": "1f525",   # cross mark -> fire
    "2705": "2b50",    # check mark -> star
    "23f1": "2b50",    # stopwatch -> star
    "1f4ac": "2728",   # speech balloon -> sparkles
    "1f6aa": "1f514",  # door -> bell
    "1f32a": "1f4ab",  # tornado/whoosh -> dizzy star
    "1f50a": "1f3b6",  # speaker -> music notes
}

_SYSTEM_EMOJI_FONTS: tuple[str, ...] = (
    "/usr/share/fonts/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/google-noto-emoji/NotoColorEmoji.ttf",
    "/usr/share/fonts/TTF/NotoColorEmoji.ttf",
)


def internal_size(width: int, height: int) -> tuple[int, int]:
    """Keep reaction canvas crisp while bounding longest edge (~2-4 ms/frame)."""
    w = max(64, int(width))
    h = max(64, int(height))
    longest = max(w, h)
    if longest <= MAX_INTERNAL_WIDTH:
        return (w // 2 * 2, h // 2 * 2)
    scale = MAX_INTERNAL_WIDTH / float(longest)
    sw = max(64, int(round(w * scale))) // 2 * 2
    sh = max(64, int(round(h * scale))) // 2 * 2
    return (sw, sh)


def _emoji_code(text: str) -> str:
    cps = [f"{ord(ch):x}" for ch in text if ord(ch) not in (0xFE0F, 0xFE0E, 0x200D)]
    return "_".join(cps) if cps else ""


def _split_emojis(raw: str) -> list[str]:
    text = (raw or "").strip()
    if not text:
        return []
    tokens = [tok.strip() for tok in text.replace(",", " ").split() if tok.strip()]
    if len(tokens) == 1:
        chars = [ch for ch in tokens[0] if ord(ch) not in (0xFE0F, 0xFE0E, 0x200D)]
        if len(chars) >= 2 and all(ord(ch) > 127 for ch in chars):
            return chars[:4]
    return tokens[:4]


@lru_cache(maxsize=4)
def _find_color_emoji_font() -> str:
    for candidate in _SYSTEM_EMOJI_FONTS:
        if Path(candidate).is_file():
            return candidate
    return ""


@lru_cache(maxsize=256)
def load_emoji_sprite(
    symbol: str,
    px: int,
    accent_rgb: tuple[int, int, int] = (94, 234, 208),
) -> Image.Image:
    """Return an RGBA ``(px, px)`` sprite for ``symbol`` (bundled Noto PNG or crisp fallback)."""
    px = max(16, min(256, int(px)))
    sym = (symbol or "").strip()
    if sym:
        code = _emoji_code(sym)
        pic = emoji.load(code) if code else None
        if pic is None and code and "_" in code:
            pic = emoji.load(code.split("_")[0])
        if pic is not None:
            return pic.resize((px, px), Image.LANCZOS)

        # Try system Noto Color Emoji font (109 px native bitmap strike)
        font_path = _find_color_emoji_font()
        if font_path:
            try:
                efont = ImageFont.truetype(font_path, 109)
                scratch = Image.new("RGBA", (144, 144), (0, 0, 0, 0))
                draw = ImageDraw.Draw(scratch)
                draw.text((72, 72), sym, font=efont, anchor="mm", embedded_color=True)
                bbox = scratch.getbbox()
                if bbox is not None:
                    cropped = scratch.crop(bbox)
                    return cropped.resize((px, px), Image.LANCZOS)
            except Exception:  # noqa: BLE001
                pass

        # Curated bundled Noto PNG semantic fallback before generic glossy medallion
        fb_code = _EMOJI_BUNDLED_FALLBACKS.get(code)
        if fb_code:
            fb_pic = emoji.load(fb_code)
            if fb_pic is not None:
                return fb_pic.resize((px, px), Image.LANCZOS)

    # Final fallback: vibrant glossy circular sparkle medallion in accent color
    s = px * 2
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    r, g, b = accent_rgb
    draw.ellipse([4, 4, s - 5, s - 5], fill=(r, g, b, 225), outline=(255, 255, 255, 240),
                 width=max(2, s // 24))
    c = s / 2.0
    star = [
        (c, s * 0.20), (c + s * 0.09, c - s * 0.09), (s * 0.80, c),
        (c + s * 0.09, c + s * 0.09), (c, s * 0.80), (c - s * 0.09, c + s * 0.09),
        (s * 0.20, c), (c - s * 0.09, c - s * 0.09),
    ]
    draw.polygon(star, fill=(255, 255, 255, 245))
    return img.resize((px, px), Image.LANCZOS)


def _envelope_alpha(elapsed: float, duration: float,
                    fade_in: float = 0.14, fade_out: float = 0.42) -> float:
    if elapsed < 0.0 or elapsed >= duration or duration <= 0.0:
        return 0.0
    fi = min(fade_in, duration * 0.25)
    fo = min(fade_out, duration * 0.40)
    a = 1.0
    if fi > 1e-4 and elapsed < fi:
        u = elapsed / fi
        a = u * u * (3.0 - 2.0 * u)
    rem = duration - elapsed
    if fo > 1e-4 and rem < fo:
        u = max(0.0, rem / fo)
        a = min(a, u * u * (3.0 - 2.0 * u))
    return max(0.0, min(1.0, a))


def _ease_out_back(u: float) -> float:
    c1 = 1.70158
    c3 = c1 + 1.0
    x = max(0.0, min(1.0, u)) - 1.0
    return 1.0 + c3 * x * x * x + c1 * x * x


# ---------------------------------------------------------------------------
# Timed Visual Reaction Renderers
# ---------------------------------------------------------------------------

class PresetReaction:
    """Timed one-shot wrapper around any of AnyCam's 40+ ``particles.PRESETS``."""

    def __init__(self, width: int, height: int, preset: str, duration: float) -> None:
        self.width = width
        self.height = height
        self.duration = max(0.4, float(duration))
        self.preset = (preset or "confetti-cannon").strip()
        gen, (gw, gh) = particles.make(self.preset, width, height)
        self._gen = gen
        self._gw = gw
        self._gh = gh

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        if hasattr(self._gen, "set_audio_level"):
            try:
                self._gen.set_audio_level(channel, peak_db, rms_db)
            except Exception:  # noqa: BLE001
                pass

    def render(self, elapsed: float) -> Image.Image | None:
        alpha = _envelope_alpha(elapsed, self.duration, fade_in=0.12, fade_out=0.48)
        if alpha <= 0.005:
            return None
        arr = self._gen.frame(elapsed)
        if arr is None:
            return None
        img = Image.fromarray(arr, mode="RGBA")
        if (img.width, img.height) != (self.width, self.height):
            img = img.resize((self.width, self.height), Image.BILINEAR)
        if alpha < 0.995:
            r, g, b, a = img.split()
            lut = particles._alpha_lut(alpha)
            img = Image.merge("RGBA", (r, g, b, a.point(lut)))
        return img


@dataclass
class _BurstParticle:
    sprite_idx: int
    x0: float
    y0: float
    vx: float
    vy: float
    gravity: float
    size_px: int
    spin_deg: float
    delay_s: float
    phase: float


class EmojiBurstReaction:
    """Physics-driven emoji burst supporting ``fountain`` (dual cannons), ``rain``, and ``radial``."""

    def __init__(
        self,
        width: int,
        height: int,
        emojis: list[str],
        duration: float,
        *,
        accent_rgb: tuple[int, int, int] = (94, 234, 208),
        count: int = 20,
        motion: str = "fountain",
        seed: int | None = None,
    ) -> None:
        self.width = width
        self.height = height
        self.duration = max(0.4, float(duration))
        self.motion = (motion or "fountain").strip().lower()
        symbols = emojis or ["🎉"]
        rng = random.Random(seed if seed is not None else int(time.monotonic() * 10000) & 0xFFFF)
        base_px = max(28, int(round(min(width, height) * 0.11)))
        self._sprites = [load_emoji_sprite(sym, base_px, accent_rgb) for sym in symbols]
        self._particles: list[_BurstParticle] = []
        n_count = max(6, min(32, int(count)))

        for idx in range(n_count):
            size = max(20, int(round(base_px * rng.uniform(0.62, 1.18))))
            if self.motion == "rain":
                origin_x = width * rng.uniform(0.06, 0.94)
                origin_y = -size * rng.uniform(0.5, 2.2)
                vx = width * rng.uniform(-0.06, 0.06)
                vy = height * rng.uniform(0.32, 0.62)
                gravity = height * rng.uniform(0.10, 0.24)
                delay_s = rng.uniform(0.0, min(0.75, self.duration * 0.35))
                spin_deg = rng.uniform(-90.0, 90.0)
            elif self.motion == "radial":
                origin_x = width * (0.5 + rng.uniform(-0.05, 0.05))
                origin_y = height * (0.5 + rng.uniform(-0.05, 0.05))
                angle = (idx / float(n_count)) * math.tau + rng.uniform(-0.18, 0.18)
                speed = min(width, height) * rng.uniform(0.55, 1.15)
                vx = math.cos(angle) * speed
                vy = math.sin(angle) * speed
                gravity = height * rng.uniform(0.18, 0.35)
                delay_s = rng.uniform(0.0, min(0.16, self.duration * 0.10))
                spin_deg = rng.uniform(-220.0, 220.0)
            else:
                # Dual left+right bottom cannons frame the centered host cleanly
                left_cannon = (idx % 2) == 0
                origin_x = width * (rng.uniform(0.10, 0.28) if left_cannon else rng.uniform(0.72, 0.90))
                origin_y = height * rng.uniform(0.78, 0.96)
                angle = rng.uniform(-math.pi * 0.44, -math.pi * 0.20) if left_cannon else rng.uniform(-math.pi * 0.80, -math.pi * 0.56)
                speed = height * rng.uniform(0.62, 1.20)
                vx = math.cos(angle) * speed * (width / max(1, height)) * 0.72
                vy = math.sin(angle) * speed
                gravity = height * rng.uniform(0.45, 0.78)
                delay_s = rng.uniform(0.0, min(0.35, self.duration * 0.16))
                spin_deg = rng.uniform(-160.0, 160.0)

            self._particles.append(_BurstParticle(
                sprite_idx=idx % len(self._sprites),
                x0=origin_x,
                y0=origin_y,
                vx=vx,
                vy=vy,
                gravity=gravity,
                size_px=size,
                spin_deg=spin_deg,
                delay_s=delay_s,
                phase=rng.uniform(0.0, math.tau),
            ))

    def draw(self, canvas: Image.Image, elapsed: float) -> None:
        if elapsed < 0.0 or elapsed >= self.duration:
            return
        for p in self._particles:
            dt = elapsed - p.delay_s
            if dt <= 0.0:
                continue
            life = max(0.25, self.duration - p.delay_s)
            u = dt / life
            if u >= 1.0:
                continue
            # Pop-in scale + gentle shrink on exit
            pop = min(1.0, _ease_out_back(min(1.0, dt / 0.18)))
            alpha = _envelope_alpha(dt, life, fade_in=0.06, fade_out=0.45)
            if alpha <= 0.01 or pop <= 0.05:
                continue
            x = p.x0 + p.vx * dt + math.sin(dt * 4.5 + p.phase) * self.width * 0.012
            y = p.y0 + p.vy * dt + 0.5 * p.gravity * dt * dt
            px = max(12, int(round(p.size_px * pop)))
            base = self._sprites[p.sprite_idx]
            sprite = base.resize((px, px), Image.BILINEAR) if px != base.width else base
            angle = (p.spin_deg * dt) % 360.0
            if abs(angle) > 2.0:
                sprite = sprite.rotate(angle, resample=Image.BILINEAR, expand=True)
            if alpha < 0.99:
                r, g, b, a = sprite.split()
                sprite = Image.merge("RGBA", (r, g, b, a.point(particles._alpha_lut(alpha))))
            px_x = int(round(x - sprite.width / 2.0))
            px_y = int(round(y - sprite.height / 2.0))
            if (px_x + sprite.width < 0 or px_x >= self.width
                    or px_y + sprite.height < 0 or px_y >= self.height):
                continue
            canvas.alpha_composite(sprite, (px_x, px_y))


class CalloutBadgeReaction:
    """Elastic broadcast-style pop-in pill badge with emoji + crisp text."""

    def __init__(
        self,
        width: int,
        height: int,
        text: str,
        emoji_char: str,
        color_hex: str,
        duration: float,
    ) -> None:
        self.width = width
        self.height = height
        self.duration = max(0.5, float(duration))
        self._rgba = overlay.parse_color(color_hex, (94, 234, 208, 255))
        self._card = self._render_card(text, emoji_char)

    def _render_card(self, text: str, emoji_char: str) -> Image.Image:
        label = (text or "").strip()[:40]
        r, g, b, _a = self._rgba
        short_side = min(self.width, self.height)
        font_px = max(16, int(round(short_side * 0.068)))
        font = overlay._load_font(font_px)
        icon_px = max(24, int(round(font_px * 1.35)))
        icon = load_emoji_sprite(emoji_char, icon_px, (r, g, b)) if emoji_char else None

        probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
        tw, th = 0, font_px
        bbox = (0, 0, 0, font_px)
        max_card_w = int(self.width * 0.86)
        if label:
            bbox = probe.textbbox((0, 0), label, font=font)
            tw = max(1, bbox[2] - bbox[0])
            th = max(1, bbox[3] - bbox[1])
            avail_text_w = max(40, max_card_w - (icon_px if icon is not None else 0) - font_px * 2)
            if tw > avail_text_w:
                font_px = max(12, int(round(font_px * (avail_text_w / float(tw)))))
                font = overlay._load_font(font_px)
                bbox = probe.textbbox((0, 0), label, font=font)
                tw = max(1, bbox[2] - bbox[0])
                th = max(1, bbox[3] - bbox[1])

        pad_x = max(18, int(round(font_px * 0.72)))
        pad_y = max(12, int(round(font_px * 0.42)))
        gap = int(round(font_px * 0.42)) if (icon is not None and label) else 0
        content_w = (icon_px if icon is not None else 0) + gap + tw
        content_h = max(icon_px if icon is not None else 0, th)
        card_w = min(int(self.width * 0.86), content_w + pad_x * 2)
        card_h = content_h + pad_y * 2
        glow_pad = max(10, int(round(font_px * 0.35)))

        full = Image.new("RGBA", (card_w + glow_pad * 2, card_h + glow_pad * 2), (0, 0, 0, 0))
        # Outer colored glow halo
        glow = Image.new("RGBA", full.size, (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        radius = card_h // 2
        gd.rounded_rectangle(
            [glow_pad, glow_pad, glow_pad + card_w, glow_pad + card_h],
            radius=radius,
            fill=(r, g, b, 110),
        )
        glow = glow.filter(ImageFilter.GaussianBlur(max(4, glow_pad // 2)))
        full.alpha_composite(glow)

        # Frosted dark pill with crisp accent border
        draw = ImageDraw.Draw(full)
        draw.rounded_rectangle(
            [glow_pad, glow_pad, glow_pad + card_w, glow_pad + card_h],
            radius=radius,
            fill=(13, 18, 28, 228),
            outline=(r, g, b, 245),
            width=max(2, int(round(font_px * 0.085))),
        )
        # Subtle top glass highlight (pre-blended over dark pill so RGBA doesn't punch an alpha hole)
        draw.rounded_rectangle(
            [glow_pad + 3, glow_pad + 3, glow_pad + card_w - 3, glow_pad + card_h // 2],
            radius=max(4, radius - 3),
            fill=(36, 42, 54, 232),
        )

        cursor_x = glow_pad + pad_x
        if icon is not None:
            iy = glow_pad + (card_h - icon_px) // 2
            full.alpha_composite(icon, (cursor_x, iy))
            cursor_x += icon_px + gap
        if label:
            ty = glow_pad + (card_h - th) // 2 - bbox[1]
            # Crisp drop shadow + white text
            draw.text((cursor_x - bbox[0] + 2, ty + 2), label, font=font, fill=(0, 0, 0, 185))
            draw.text((cursor_x - bbox[0], ty), label, font=font, fill=(255, 255, 255, 255))
        return full

    def draw(self, canvas: Image.Image, elapsed: float) -> None:
        if elapsed < 0.0 or elapsed >= self.duration:
            return
        entry_u = min(1.0, elapsed / 0.28)
        scale = max(0.15, _ease_out_back(entry_u))
        # Subtle energetic hover pulse while visible
        if entry_u >= 1.0:
            scale = 1.0 + 0.025 * math.sin((elapsed - 0.28) * 6.5)
        alpha = _envelope_alpha(elapsed, self.duration, fade_in=0.10, fade_out=0.36)
        if alpha <= 0.01:
            return
        # Slight upward float during exit
        rem = self.duration - elapsed
        exit_shift = 0.0
        if rem < 0.36:
            exit_shift = -self.height * 0.04 * (1.0 - rem / 0.36)

        sw = max(8, int(round(self._card.width * scale)))
        sh = max(8, int(round(self._card.height * scale)))
        card = self._card.resize((sw, sh), Image.BILINEAR) if (sw, sh) != self._card.size else self._card
        if alpha < 0.99:
            r, g, b, a = card.split()
            card = Image.merge("RGBA", (r, g, b, a.point(particles._alpha_lut(alpha))))

        cx = (self.width - card.width) // 2
        cy = int(round(self.height * 0.14 - card.height * 0.15 + exit_shift))
        cy = max(4, min(self.height - card.height - 4, cy))
        canvas.alpha_composite(card, (cx, cy))


class ScreenFlashReaction:
    """Dynamic accent-colored radial edge vignette / flash pulse."""

    def __init__(self, width: int, height: int, color_hex: str, duration: float = 0.75) -> None:
        self.width = width
        self.height = height
        self.duration = max(0.35, float(duration))
        r, g, b, _a = overlay.parse_color(color_hex, (239, 68, 68, 255))
        # Precompute a radial vignette mask once (fast numpy -> PIL)
        ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
        nx = (xs / max(1.0, width - 1.0)) * 2.0 - 1.0
        ny = (ys / max(1.0, height - 1.0)) * 2.0 - 1.0
        dist = np.sqrt(nx * nx + ny * ny)
        # Edge ring + subtle inner tint so the subject stays clearly visible
        ring = np.clip((dist - 0.52) / 0.72, 0.0, 1.0) ** 1.45
        mask = np.clip(0.14 + 0.86 * ring, 0.0, 1.0)
        base = np.zeros((height, width, 4), dtype=np.uint8)
        base[..., 0] = r
        base[..., 1] = g
        base[..., 2] = b
        base[..., 3] = np.clip(mask * 205.0, 0, 255).astype(np.uint8)
        self._base = Image.fromarray(base, mode="RGBA")

    def draw(self, canvas: Image.Image, elapsed: float) -> None:
        if elapsed < 0.0 or elapsed >= self.duration:
            return
        # Fast sharp attack (0.05s) + smooth exponential decay
        if elapsed < 0.055:
            intensity = elapsed / 0.055
        else:
            u = (elapsed - 0.055) / max(0.1, self.duration - 0.055)
            intensity = max(0.0, (1.0 - u) ** 1.85)
        if intensity <= 0.01:
            return
        r, g, b, a = self._base.split()
        flash = Image.merge("RGBA", (r, g, b, a.point(particles._alpha_lut(intensity))))
        canvas.alpha_composite(flash)


class ShockwaveRingReaction:
    """Expanding concentric glowing neon energy shockwave rings from screen center."""

    def __init__(self, width: int, height: int, color_hex: str, duration: float = 1.4) -> None:
        self.width = width
        self.height = height
        self.duration = max(0.45, float(duration))
        r, g, b, _a = overlay.parse_color(color_hex, (239, 68, 68, 255))
        self._rgb = (r, g, b)

    def draw(self, canvas: Image.Image, elapsed: float) -> None:
        if elapsed < 0.0 or elapsed >= self.duration:
            return
        draw = ImageDraw.Draw(canvas)
        cx, cy = self.width // 2, self.height // 2
        max_r = math.hypot(cx, cy) * 1.05
        r, g, b = self._rgb
        for ring_idx, delay in enumerate((0.0, 0.11, 0.24)):
            dt = elapsed - delay
            span = max(0.32, self.duration - delay)
            if dt <= 0.0 or dt >= span:
                continue
            u = dt / span
            # Explosive fast outward expansion with smooth ease-out
            eased = 1.0 - (1.0 - u) ** 2.6
            rad = max(8.0, eased * max_r)
            alpha = int(round(235.0 * ((1.0 - u) ** 1.45) * (1.0 if ring_idx == 0 else 0.72)))
            if alpha <= 4:
                continue
            thickness = max(3, int(round(min(self.width, self.height) * 0.026 * (1.0 - 0.55 * u))))
            # Outer soft accent ring + bright inner core ring
            bbox = [cx - rad, cy - rad, cx + rad, cy + rad]
            draw.ellipse(bbox, outline=(r, g, b, alpha), width=thickness + 4)
            draw.ellipse(bbox, outline=(255, 255, 255, min(255, int(alpha * 0.85))), width=max(2, thickness // 2))


class StampSlamReaction:
    """High-impact tilted TV/comic stamp badge with overshoot slam, shake, and speed lines."""

    def __init__(
        self,
        width: int,
        height: int,
        text: str,
        emoji_char: str,
        color_hex: str,
        duration: float = 1.8,
    ) -> None:
        self.width = width
        self.height = height
        self.duration = max(0.55, float(duration))
        self._rgba = overlay.parse_color(color_hex, (239, 68, 68, 255))
        self._stamp = self._render_stamp(text or "BAM!", emoji_char)

    def _render_stamp(self, text: str, emoji_char: str) -> Image.Image:
        label = (text or "BAM!").strip().upper()[:28]
        r, g, b, _a = self._rgba
        short_side = min(self.width, self.height)
        font_px = max(20, int(round(short_side * 0.095)))
        font = overlay._load_font(font_px)
        icon_px = max(28, int(round(font_px * 1.25)))
        icon = load_emoji_sprite(emoji_char, icon_px, (r, g, b)) if emoji_char else None

        probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
        bbox = probe.textbbox((0, 0), label, font=font)
        tw = max(1, bbox[2] - bbox[0])
        th = max(1, bbox[3] - bbox[1])
        max_card_w = int(self.width * 0.82)
        avail_w = max(48, max_card_w - (icon_px if icon is not None else 0) - font_px * 2)
        if tw > avail_w:
            font_px = max(14, int(round(font_px * (avail_w / float(tw)))))
            font = overlay._load_font(font_px)
            bbox = probe.textbbox((0, 0), label, font=font)
            tw = max(1, bbox[2] - bbox[0])
            th = max(1, bbox[3] - bbox[1])

        pad_x = max(20, int(round(font_px * 0.65)))
        pad_y = max(12, int(round(font_px * 0.36)))
        gap = int(round(font_px * 0.38)) if icon is not None else 0
        card_w = min(max_card_w, (icon_px if icon is not None else 0) + gap + tw + pad_x * 2)
        card_h = max(icon_px if icon is not None else 0, th) + pad_y * 2
        glow_pad = max(14, int(round(font_px * 0.42)))

        full = Image.new("RGBA", (card_w + glow_pad * 2, card_h + glow_pad * 2), (0, 0, 0, 0))
        glow = Image.new("RGBA", full.size, (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.rounded_rectangle([glow_pad, glow_pad, glow_pad + card_w, glow_pad + card_h],
                             radius=16, fill=(r, g, b, 150))
        glow = glow.filter(ImageFilter.GaussianBlur(max(6, glow_pad // 2)))
        full.alpha_composite(glow)

        draw = ImageDraw.Draw(full)
        border_w = max(4, int(round(font_px * 0.14)))
        draw.rounded_rectangle(
            [glow_pad, glow_pad, glow_pad + card_w, glow_pad + card_h],
            radius=14,
            fill=(15, 12, 20, 238),
            outline=(r, g, b, 255),
            width=border_w,
        )
        draw.rounded_rectangle(
            [glow_pad + border_w + 3, glow_pad + border_w + 3,
             glow_pad + card_w - border_w - 3, glow_pad + card_h - border_w - 3],
            radius=9,
            outline=(255, 255, 255, 195),
            width=2,
        )
        cx_cur = glow_pad + pad_x
        if icon is not None:
            full.alpha_composite(icon, (cx_cur, glow_pad + (card_h - icon_px) // 2))
            cx_cur += icon_px + gap
        ty = glow_pad + (card_h - th) // 2 - bbox[1]
        draw.text((cx_cur - bbox[0] + 3, ty + 3), label, font=font, fill=(0, 0, 0, 220))
        draw.text((cx_cur - bbox[0], ty), label, font=font, fill=(255, 255, 255, 255))
        return full.rotate(5.5, resample=Image.BICUBIC, expand=True)

    def draw(self, canvas: Image.Image, elapsed: float) -> None:
        if elapsed < 0.0 or elapsed >= self.duration:
            return
        # Slam in fast from 2.1x -> 0.94x -> 1.0x in the first 150 ms
        if elapsed < 0.11:
            u = elapsed / 0.11
            scale = 2.1 - 1.16 * (u * u)
        elif elapsed < 0.22:
            u = (elapsed - 0.11) / 0.11
            scale = 0.94 + 0.06 * math.sin(u * math.pi * 0.5)
        else:
            scale = 1.0
        alpha = _envelope_alpha(elapsed, self.duration, fade_in=0.05, fade_out=0.32)
        if alpha <= 0.01:
            return

        # Brief impact radial comic speed-lines during the first 0.28s
        if elapsed < 0.28:
            su = 1.0 - elapsed / 0.28
            r, g, b, _a = self._rgba
            draw = ImageDraw.Draw(canvas)
            cx_c, cy_c = self.width // 2, int(self.height * 0.28)
            inner = min(self.width, self.height) * (0.20 + 0.10 * (1.0 - su))
            outer = min(self.width, self.height) * (0.44 + 0.16 * (1.0 - su))
            line_a = int(round(210 * su))
            for k in range(12):
                ang = (k / 12.0) * math.tau + 0.18
                x0 = cx_c + math.cos(ang) * inner
                y0 = cy_c + math.sin(ang) * inner
                x1 = cx_c + math.cos(ang) * outer
                y1 = cy_c + math.sin(ang) * outer
                draw.line([(x0, y0), (x1, y1)], fill=(r, g, b, line_a), width=3)

        # Tiny punch shake right after impact (0.10..0.28s)
        shake_x = 0.0
        shake_y = 0.0
        if 0.09 <= elapsed <= 0.28:
            decay = 1.0 - (elapsed - 0.09) / 0.19
            amp = min(self.width, self.height) * 0.014 * decay
            shake_x = math.sin(elapsed * 95.0) * amp
            shake_y = math.cos(elapsed * 82.0) * amp

        sw = max(12, int(round(self._stamp.width * scale)))
        sh = max(12, int(round(self._stamp.height * scale)))
        pic = self._stamp.resize((sw, sh), Image.BILINEAR) if (sw, sh) != self._stamp.size else self._stamp
        if alpha < 0.99:
            r, g, b, a = pic.split()
            pic = Image.merge("RGBA", (r, g, b, a.point(particles._alpha_lut(alpha))))
        cx = int(round((self.width - pic.width) / 2.0 + shake_x))
        cy = int(round(self.height * 0.24 - pic.height * 0.35 + shake_y))
        cy = max(4, min(self.height - pic.height - 4, cy))
        canvas.alpha_composite(pic, (cx, cy))


# ---------------------------------------------------------------------------
# ReactionController (overlapping timed bursts, pure Python/PIL/NumPy)
# ---------------------------------------------------------------------------

@dataclass
class _ActiveBurst:
    started_at: float
    duration: float
    preset: PresetReaction | None = None
    shockwave: ShockwaveRingReaction | None = None
    emoji_burst: EmojiBurstReaction | None = None
    badge: CalloutBadgeReaction | None = None
    stamp: StampSlamReaction | None = None
    flash: ScreenFlashReaction | None = None


class ReactionController:
    """Manages overlapping timed visual reactions at ``(width, height)``."""

    def __init__(
        self,
        width: int,
        height: int,
        *,
        fps: int = DEFAULT_FPS,
        max_bursts: int = MAX_ACTIVE_BURSTS,
    ) -> None:
        self.width, self.height = internal_size(width, height)
        self.fps = max(5, min(60, int(fps)))
        self._max_bursts = max(1, int(max_bursts))
        self._lock = threading.Lock()
        self._bursts: list[_ActiveBurst] = []
        self._audio_levels: dict[str, tuple[float, float]] = {}
        self._empty_rgba = np.zeros((self.height, self.width, 4), dtype=np.uint8)

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._bursts)

    @property
    def is_active(self) -> bool:
        return self.active_count > 0

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        with self._lock:
            self._audio_levels[channel] = (float(peak_db), float(rms_db))
            for burst in self._bursts:
                if burst.preset is not None:
                    burst.preset.set_audio_level(channel, peak_db, rms_db)

    def clear(self) -> None:
        with self._lock:
            self._bursts.clear()

    def trigger_pad(self, pad: SoundboardPad, *, now: float | None = None) -> bool:
        """Spawn the configured visual reaction for ``pad``. Returns True if active."""
        kind = (pad.reaction_kind or "none").strip().lower()
        if kind == "none":
            return False
        return self.trigger(
            kind=kind,
            preset=pad.reaction_preset,
            emoji_text=pad.reaction_emoji or pad.icon,
            callout_text=pad.reaction_text,
            color=pad.color,
            duration=pad.reaction_duration,
            flash=pad.reaction_flash,
            now=now,
        )

    def trigger(
        self,
        *,
        kind: str,
        preset: str = "",
        emoji_text: str = "",
        callout_text: str = "",
        color: str = "#5eead0",
        duration: float = 2.5,
        flash: bool = False,
        now: float | None = None,
    ) -> bool:
        kind = (kind or "none").strip().lower()
        if kind == "none":
            return False
        dur = max(0.4, min(8.0, float(duration)))
        rgba = overlay.parse_color(color, (94, 234, 208, 255))
        accent_rgb = (rgba[0], rgba[1], rgba[2])
        emojis = _split_emojis(emoji_text)

        preset_rx: PresetReaction | None = None
        shock_rx: ShockwaveRingReaction | None = None
        emoji_rx: EmojiBurstReaction | None = None
        badge_rx: CalloutBadgeReaction | None = None
        stamp_rx: StampSlamReaction | None = None
        flash_rx: ScreenFlashReaction | None = None

        if kind == "preset":
            preset_key = (preset or "confetti-cannon").strip()
            preset_rx = PresetReaction(self.width, self.height, preset_key, dur)
            if emojis:
                emoji_rx = EmojiBurstReaction(
                    self.width, self.height, emojis, min(dur, 2.4),
                    accent_rgb=accent_rgb, count=12, motion="fountain",
                )
            if callout_text.strip():
                badge_rx = CalloutBadgeReaction(
                    self.width, self.height, callout_text, emojis[0] if emojis else "", color, dur
                )
            if flash:
                flash_rx = ScreenFlashReaction(self.width, self.height, color, min(dur, 0.85))
        elif kind in ("emoji-burst", "emoji-rain", "emoji-radial"):
            motion = "rain" if kind == "emoji-rain" else ("radial" if kind == "emoji-radial" else "fountain")
            emoji_rx = EmojiBurstReaction(
                self.width, self.height, emojis or ["🎉"], dur,
                accent_rgb=accent_rgb, count=22, motion=motion,
            )
            if callout_text.strip():
                badge_rx = CalloutBadgeReaction(
                    self.width, self.height, callout_text, emojis[0] if emojis else "", color, dur
                )
            if flash:
                flash_rx = ScreenFlashReaction(self.width, self.height, color, min(dur, 0.85))
        elif kind == "callout-badge":
            badge_rx = CalloutBadgeReaction(
                self.width, self.height, callout_text or "ALERT",
                emojis[0] if emojis else "", color, dur,
            )
            if flash:
                flash_rx = ScreenFlashReaction(self.width, self.height, color, min(dur, 0.85))
        elif kind == "stamp-slam":
            stamp_rx = StampSlamReaction(
                self.width, self.height, callout_text or "BAM!",
                emojis[0] if emojis else "", color, dur,
            )
            if emojis:
                emoji_rx = EmojiBurstReaction(
                    self.width, self.height, emojis, min(dur, 1.8),
                    accent_rgb=accent_rgb, count=10, motion="radial",
                )
            if flash:
                flash_rx = ScreenFlashReaction(self.width, self.height, color, min(dur, 0.85))
        elif kind == "shockwave-ring":
            shock_rx = ShockwaveRingReaction(self.width, self.height, color, min(dur, 1.55))
            if emojis:
                emoji_rx = EmojiBurstReaction(
                    self.width, self.height, emojis, min(dur, 2.0),
                    accent_rgb=accent_rgb, count=16, motion="radial",
                )
            if callout_text.strip():
                badge_rx = CalloutBadgeReaction(
                    self.width, self.height, callout_text, emojis[0] if emojis else "", color, dur
                )
            if flash:
                flash_rx = ScreenFlashReaction(self.width, self.height, color, min(dur, 0.85))
        elif kind == "screen-flash":
            flash_rx = ScreenFlashReaction(self.width, self.height, color, min(dur, 1.15))
            if callout_text.strip() or emojis:
                badge_rx = CalloutBadgeReaction(
                    self.width, self.height, callout_text, emojis[0] if emojis else "", color, dur
                )
            if emojis:
                emoji_rx = EmojiBurstReaction(
                    self.width, self.height, emojis, min(dur, 2.0),
                    accent_rgb=accent_rgb, count=10, motion="fountain",
                )
        else:
            return False

        t0 = time.monotonic() if now is None else float(now)
        burst = _ActiveBurst(
            started_at=t0,
            duration=dur,
            preset=preset_rx,
            shockwave=shock_rx,
            emoji_burst=emoji_rx,
            badge=badge_rx,
            stamp=stamp_rx,
            flash=flash_rx,
        )
        with self._lock:
            if preset_rx is not None:
                for ch, (pk, rms) in self._audio_levels.items():
                    preset_rx.set_audio_level(ch, pk, rms)
            while len(self._bursts) >= self._max_bursts:
                self._bursts.pop(0)
            self._bursts.append(burst)
        return True

    def render_frame(self, now: float | None = None) -> tuple[np.ndarray, bool]:
        """Composite all active bursts into one RGBA array.

        Returns ``(rgba_array, has_more_active)``. When no bursts remain,
        returns the cached all-zero transparent array and ``False``.
        """
        t_now = time.monotonic() if now is None else float(now)
        with self._lock:
            live: list[tuple[_ActiveBurst, float]] = []
            for b in self._bursts:
                elapsed = t_now - b.started_at
                if elapsed < b.duration:
                    live.append((b, max(0.0, elapsed)))
            self._bursts = [b for b, _ in live]

        if not live:
            return self._empty_rgba, False

        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        # Draw in deterministic visual z-order: flashes -> presets -> shockwaves -> emojis -> badges -> stamps
        for b, elapsed in live:
            if b.flash is not None:
                b.flash.draw(canvas, elapsed)
        for b, elapsed in live:
            if b.preset is not None:
                layer = b.preset.render(elapsed)
                if layer is not None:
                    canvas.alpha_composite(layer)
        for b, elapsed in live:
            if b.shockwave is not None:
                b.shockwave.draw(canvas, elapsed)
        for b, elapsed in live:
            if b.emoji_burst is not None:
                b.emoji_burst.draw(canvas, elapsed)
        for b, elapsed in live:
            if b.badge is not None:
                b.badge.draw(canvas, elapsed)
        for b, elapsed in live:
            if b.stamp is not None:
                b.stamp.draw(canvas, elapsed)

        return np.ascontiguousarray(np.asarray(canvas, dtype=np.uint8)), True


# ---------------------------------------------------------------------------
# Zero-Idle-CPU GStreamer Overlay Source (permanent zorder=9999 compositor pad)
# ---------------------------------------------------------------------------

class ReactionOverlaySource:
    """Zero-idle-CPU GStreamer ``appsrc`` driving the permanent reaction overlay pad."""

    def __init__(
        self,
        element_name: str,
        width: int,
        height: int,
        *,
        fps: int = DEFAULT_FPS,
    ) -> None:
        self.controller = ReactionController(width, height, fps=fps)
        self.width = self.controller.width
        self.height = self.controller.height
        self.fps = self.controller.fps

        appsrc = Gst.ElementFactory.make("appsrc", element_name)
        if appsrc is None:
            raise RuntimeError("GStreamer element 'appsrc' is not installed")
        appsrc.set_property("caps", Gst.Caps.from_string(
            f"video/x-raw,format=RGBA,width={self.width},height={self.height},"
            f"framerate={self.fps}/1"
        ))
        appsrc.set_property("format", Gst.Format.TIME)
        appsrc.set_property("is-live", True)
        appsrc.set_property("do-timestamp", True)
        appsrc.set_property("block", False)
        appsrc.set_property("max-buffers", 2)
        appsrc.set_property("leaky-type", 2)
        self.appsrc = appsrc

        self._pad_ref: weakref.ReferenceType | None = None
        self._stop = threading.Event()
        self._start_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._empty_bytes = self.controller._empty_rgba.tobytes()
        self._idle_since: float | None = None
        self._pad_alpha: float = 0.0
        self._finalizer = weakref.finalize(self, self._stop.set)
        self_ref = weakref.ref(self)

        def _on_need_data(_src, _length) -> None:
            owner = self_ref()
            if owner is not None:
                owner._ensure_started()

        self._need_data_id = appsrc.connect("need-data", _on_need_data)

    @property
    def ready_to_detach(self) -> bool:
        """True once all bursts finished and the short cooldown elapsed."""
        with self._state_lock:
            if self.controller.is_active:
                return False
            idle_since = self._idle_since
            return idle_since is not None and (time.monotonic() - idle_since) >= 0.5

    def claim_detach(self) -> bool:
        """Atomically verify idle cooldown and mark stopping so a concurrent trigger cannot be lost."""
        with self._state_lock:
            if self.controller.is_active:
                return False
            idle_since = self._idle_since
            if idle_since is None or (time.monotonic() - idle_since) < 0.5:
                return False
            self._stop.set()
            return True

    def attach_compositor_pad(self, pad) -> None:
        with self._state_lock:
            self._pad_ref = weakref.ref(pad) if pad is not None else None
            alpha = 1.0 if self.controller.is_active else 0.0
            self._pad_alpha = alpha
        if pad is not None:
            try:
                pad.set_property("alpha", alpha)
            except Exception:  # noqa: BLE001
                pass

    def _set_pad_alpha(self, alpha: float) -> None:
        with self._state_lock:
            target = float(alpha)
            if abs(target - self._pad_alpha) < 1e-4:
                return
            self._pad_alpha = target
            ref = self._pad_ref
        pad = ref() if ref is not None else None
        if pad is not None:
            try:
                pad.set_property("alpha", target)
            except Exception:  # noqa: BLE001
                pass

    def _push_bytes(self, raw: bytes, duration_ns: int) -> None:
        buf = Gst.Buffer.new_wrapped(raw)
        buf.duration = duration_ns
        try:
            self.appsrc.emit("push-buffer", buf)
        except Exception:  # noqa: BLE001
            pass

    def _ensure_started(self) -> None:
        if self._stop.is_set():
            return
        with self._start_lock:
            if self._stop.is_set() or (self._thread is not None and self._thread.is_alive()):
                return
            self._thread = threading.Thread(
                target=self._run_loop,
                name="anycam-reaction-overlay",
                daemon=True,
            )
            self._thread.start()

    def _run_loop(self) -> None:
        step = 1.0 / float(self.fps)
        dur_ns = int(round(step * Gst.SECOND))
        idle_step = 0.05
        idle_dur_ns = int(round(idle_step * Gst.SECOND))

        while not self._stop.is_set():
            if not self.controller.is_active:
                with self._state_lock:
                    if not self.controller.is_active:
                        if self._idle_since is None:
                            self._idle_since = time.monotonic()
                        still_idle = True
                    else:
                        still_idle = False
                if still_idle:
                    self._set_pad_alpha(0.0)
                    # Keep pushing lightweight pre-allocated transparent buffers during
                    # the brief cooldown so GstAggregator never blocks before detach.
                    self._push_bytes(self._empty_bytes, idle_dur_ns)
                    self._stop.wait(idle_step)
                    continue

            with self._state_lock:
                self._idle_since = None
            self._set_pad_alpha(1.0)
            next_frame = time.monotonic() + step
            try:
                rgba, still_active = self.controller.render_frame()
                self._push_bytes(rgba.tobytes(), dur_ns)
            except Exception as exc:  # noqa: BLE001 - never let reaction thread die
                print(f"[reaction-overlay] render error: {exc!r}", file=sys.stderr, flush=True)
                self._push_bytes(self._empty_bytes, idle_dur_ns)
                self._stop.wait(idle_step)
                continue
            if not still_active:
                with self._state_lock:
                    if not self.controller.is_active:
                        self._idle_since = time.monotonic()
                        hide_now = True
                    else:
                        hide_now = False
                if hide_now:
                    self._set_pad_alpha(0.0)
                continue

            delay = next_frame - time.monotonic()
            if delay > 0.001:
                self._stop.wait(delay)

    def trigger_pad(self, pad: SoundboardPad) -> bool:
        ok = self.controller.trigger_pad(pad)
        if ok:
            with self._state_lock:
                self._idle_since = None
            self._set_pad_alpha(1.0)
            self._ensure_started()
        return ok

    def trigger(self, **kwargs) -> bool:
        ok = self.controller.trigger(**kwargs)
        if ok:
            with self._state_lock:
                self._idle_since = None
            self._set_pad_alpha(1.0)
            self._ensure_started()
        return ok

    def clear(self) -> None:
        self.controller.clear()
        with self._state_lock:
            self._idle_since = time.monotonic() - 1.0
        self._set_pad_alpha(0.0)

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self.controller.set_audio_level(channel, peak_db, rms_db)

    def stop(self) -> None:
        self._stop.set()
        handler_id, self._need_data_id = getattr(self, "_need_data_id", 0), 0
        if handler_id:
            try:
                self.appsrc.disconnect(handler_id)
            except Exception:  # noqa: BLE001
                pass
        thread = self._thread
        if thread is not None and threading.current_thread() is not thread:
            thread.join(timeout=1.0)
        try:
            self.appsrc.emit("end-of-stream")
        except Exception:  # noqa: BLE001
            pass


__all__ = [
    "DEFAULT_FPS",
    "MAX_ACTIVE_BURSTS",
    "MAX_INTERNAL_WIDTH",
    "CalloutBadgeReaction",
    "EmojiBurstReaction",
    "PresetReaction",
    "ReactionController",
    "ReactionOverlaySource",
    "ScreenFlashReaction",
    "ShockwaveRingReaction",
    "StampSlamReaction",
    "internal_size",
    "load_emoji_sprite",
]
