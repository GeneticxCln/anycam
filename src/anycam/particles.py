"""Animated 2D particle layers: falling snow, rising hearts, confetti, fireworks...

Every effect is a generator ``frame(t) -> RGBA numpy array`` like the other
overlays in :mod:`anycam.animated`.  Positions are pure functions of time, so a
frame never depends on the previous one: a stalled thread cannot desync the
animation and the effect needs no per-frame state.  Pictures come from the
bundled emoji pack plus a few drawn sprites (soft dots, bubbles, confetti).
"""
from __future__ import annotations

from collections import OrderedDict
import colorsys
from functools import lru_cache
import math
import random
import threading
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from . import emoji, overlay

SIZE_BOOST = 1.35       # sprites read small on a webcam-sized tile
MAX_SIDE = 960          # particles are drawn at most this wide; the chain scales up


def internal_size(width: int, height: int) -> tuple[int, int]:
    width, height = max(8, int(width)), max(8, int(height))
    longest = max(width, height)
    if longest <= MAX_SIDE:
        return (width // 2) * 2 or 8, (height // 2) * 2 or 8
    scale = MAX_SIDE / float(longest)
    w = max(8, (int(round(width * scale)) // 2) * 2)
    h = max(8, (int(round(height * scale)) // 2) * 2)
    return w, h


# --- sprites ------------------------------------------------------------------

def _soft_dot(px: int, color=(255, 255, 255)) -> Image.Image:
    px = max(3, px)
    big = Image.new("RGBA", (px * 4, px * 4), (0, 0, 0, 0))
    ImageDraw.Draw(big).ellipse([px * 0.6, px * 0.6, px * 3.4, px * 3.4], fill=color + (255,))
    return big.filter(ImageFilter.GaussianBlur(px * 0.35)).resize((px, px), Image.LANCZOS)


def _bubble(px: int) -> Image.Image:
    px = max(6, px)
    s = px * 3
    big = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.ellipse([2, 2, s - 3, s - 3], fill=(170, 220, 255, 45), outline=(220, 240, 255, 230),
              width=max(2, s // 28))
    d.ellipse([s * 0.2, s * 0.18, s * 0.42, s * 0.34], fill=(255, 255, 255, 220))
    d.arc([s * 0.16, s * 0.16, s * 0.84, s * 0.84], 20, 70, fill=(255, 255, 255, 140),
          width=max(1, s // 40))
    return big.resize((px, px), Image.LANCZOS)


def _confetti(px: int, color, angle: float) -> Image.Image:
    px = max(4, px)
    s = px * 3
    big = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(big).rectangle([s * 0.3, s * 0.38, s * 0.7, s * 0.62], fill=color + (255,))
    big = big.rotate(angle, resample=Image.BICUBIC)
    return big.resize((px, px), Image.LANCZOS)


def _spark(px: int, color=(255, 240, 170)) -> Image.Image:
    px = max(6, px)
    s = px * 3
    big = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    c = s / 2
    d.polygon([(c, 0), (c + s * 0.07, c - s * 0.07), (s, c), (c + s * 0.07, c + s * 0.07),
               (c, s), (c - s * 0.07, c + s * 0.07), (0, c), (c - s * 0.07, c - s * 0.07)],
              fill=color + (255,))
    glow = big.filter(ImageFilter.GaussianBlur(s * 0.08))
    glow.alpha_composite(big)
    return glow.resize((px, px), Image.LANCZOS)


def _streak(px: int, color=(190, 215, 255), thin: float = 0.12) -> Image.Image:
    """A line that fades toward its tail; the head is at the bottom."""
    px = max(6, px)
    width = max(2, int(px * thin))
    img = Image.new("RGBA", (width, px), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i in range(px):
        d.line([(0, i), (width, i)], fill=color + (int(235 * (i / px) ** 1.4),))
    return img


def _ember(px: int) -> Image.Image:
    return _soft_dot(px, (255, 150, 40))


def _gold_bokeh(px: int, color=(255, 215, 110)) -> Image.Image:
    px = max(8, px)
    s = px * 2
    big = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.ellipse([2, 2, s - 3, s - 3], fill=color + (72,), outline=color + (175,),
              width=max(1, s // 18))
    d.ellipse([s * 0.24, s * 0.24, s * 0.76, s * 0.76], fill=color + (45,))
    return big.filter(ImageFilter.GaussianBlur(max(1.0, px * 0.08))).resize((px, px), Image.LANCZOS)


def _petal(px: int, color=(255, 182, 208), angle: float = 0.0) -> Image.Image:
    px = max(6, px)
    s = px * 3
    big = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.ellipse([s * 0.22, s * 0.34, s * 0.78, s * 0.66], fill=color + (235,))
    d.ellipse([s * 0.32, s * 0.39, s * 0.68, s * 0.56], fill=(255, 232, 240, 180))
    big = big.rotate(angle, resample=Image.BICUBIC)
    return big.resize((px, px), Image.LANCZOS)


def _make_sprite(kind: str, px: int, variant: int) -> Image.Image | None:
    if kind.startswith("emoji:"):
        pic = emoji.load(kind[6:])
        return None if pic is None else pic.resize((px, px), Image.LANCZOS)
    if kind == "dot":
        return _soft_dot(px)
    if kind == "bubble":
        return _bubble(px)
    if kind == "confetti":
        palette = [(255, 71, 87), (255, 165, 2), (46, 213, 115), (30, 144, 255),
                   (255, 107, 237), (255, 234, 77)]
        return _confetti(px, palette[variant % len(palette)], variant * 23 % 90)
    if kind == "spark":
        return _spark(px)
    if kind == "streak":
        return _streak(px)
    if kind == "ember":
        return _ember(px)
    if kind == "gold_bokeh":
        palette = [(255, 218, 115), (255, 190, 75), (255, 240, 185), (245, 168, 60)]
        return _gold_bokeh(px, palette[variant % len(palette)])
    if kind == "gold_bubble":
        palette = [(255, 224, 130), (255, 244, 200), (250, 200, 80)]
        return _soft_dot(px, palette[variant % len(palette)])
    if kind == "petal":
        palette = [(255, 180, 206), (255, 205, 222), (250, 152, 188), (255, 226, 236)]
        return _petal(px, palette[variant % len(palette)], variant * 31 % 180)
    return None
    return None


# --- the general field ----------------------------------------------------------

_SPRITE_CACHE_LIMIT = 900


@lru_cache(maxsize=64)
def _alpha_lut_for_byte(scale: int) -> list[int]:
    return [v * scale // 255 for v in range(256)]


def _alpha_lut(alpha: float) -> list[int]:
    scale = max(0, min(255, int(round(float(alpha) * 255))))
    return _alpha_lut_for_byte(scale)


class ParticleField:
    """Many sprites drifting through the frame, each a function of time."""

    def __init__(self, width: int, height: int, sprites: list[str], count: int = 50,
                 size: tuple[float, float] = (0.03, 0.07), vy: tuple[float, float] = (0.08, 0.18),
                 vx: tuple[float, float] = (-0.02, 0.02), sway: float = 0.0,
                 spin: tuple[float, float] = (0.0, 0.0), twinkle: bool = False,
                 span: float = 1.0, alpha: float = 1.0, seed: int = 1,
                 lean: bool = False) -> None:
        self.width, self.height = width, height
        rnd = random.Random(seed)
        n = max(1, count)
        self.sprite_names = sprites
        self.twinkle = twinkle
        self.span = span
        self.alpha = alpha
        self._alpha_lut = _alpha_lut(alpha) if alpha < 1.0 else None
        self.lean = lean
        margin = height * size[1] * SIZE_BOOST * 1.6
        self.margin = margin
        self.wrap_w = (width + margin * 2) * (1.0 if lean else span)
        self.wrap_h = (height + margin * 2) * span
        self.x0 = np.array([rnd.uniform(0, self.wrap_w) for _ in range(n)])
        self.y0 = np.array([rnd.uniform(0, self.wrap_h) for _ in range(n)])
        self.vx = np.array([rnd.uniform(*vx) * width for _ in range(n)])
        self.vy = np.array([rnd.uniform(*vy) * height for _ in range(n)])
        self.sway = np.array([rnd.uniform(0.5, 1.0) * sway * width for _ in range(n)])
        self.sway_rate = np.array([rnd.uniform(0.6, 1.6) for _ in range(n)])
        self.phase = np.array([rnd.uniform(0, math.tau) for _ in range(n)])
        self.px = [max(4, int(height * rnd.uniform(*size) * SIZE_BOOST)) for _ in range(n)]
        self.kind = [rnd.randrange(len(sprites)) for _ in range(n)]
        self.spin = np.array([rnd.uniform(*spin) for _ in range(n)])
        self.tw_rate = np.array([rnd.uniform(1.2, 3.0) for _ in range(n)])
        self._cache: OrderedDict[tuple[int, int, int], Image.Image] = OrderedDict()

    def _sprite(self, index: int, angle: float, scale: float) -> Image.Image | None:
        px = max(4, int(self.px[index] * scale))
        step = int(round(angle / 12.0)) % 30
        key = (index if self.sprite_names[self.kind[index]].startswith("confetti") else
               self.kind[index], px, step)
        pic = self._cache.get(key)
        if pic is not None:
            self._cache.move_to_end(key)
            return pic
        name = self.sprite_names[self.kind[index]]
        pic = _make_sprite(name, px, index)
        if pic is None:
            return None
        if step and not name.startswith("confetti"):
            pic = pic.rotate(step * 12.0, resample=Image.BICUBIC, expand=True)
        if self._alpha_lut is not None:
            pic = pic.copy()
            pic.putalpha(pic.getchannel("A").point(self._alpha_lut))
        self._cache[key] = pic
        self._cache.move_to_end(key)
        while len(self._cache) > _SPRITE_CACHE_LIMIT:
            self._cache.popitem(last=False)
        return pic

    def frame(self, t: float) -> np.ndarray:
        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        xs = (self.x0 + self.vx * t
              + self.sway * np.sin(self.sway_rate * t + self.phase)) % self.wrap_w - self.margin
        ys = (self.y0 + self.vy * t) % self.wrap_h - self.margin
        for i in range(len(self.px)):
            scale = 1.0
            if self.twinkle:
                scale = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * self.tw_rate[i] + self.phase[i]))
                scale = round(scale * 6) / 6
            angle = self.spin[i] * t
            if self.lean:                                  # point along the motion
                angle = math.degrees(math.atan2(self.vx[i], self.vy[i]))
            pic = self._sprite(i, angle, scale)
            if pic is None:
                continue
            x = int(xs[i] - pic.width / 2)
            y = int(ys[i] - pic.height / 2)
            _blend(canvas, pic, x, y)
        return np.asarray(canvas)


def _blend(canvas: Image.Image, pic: Image.Image, x: int, y: int, alpha: float = 1.0) -> None:
    w, h = canvas.size
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(w, x + pic.width), min(h, y + pic.height)
    if x1 <= x0 or y1 <= y0:
        return
    if alpha < 1.0:
        part = pic.crop((x0 - x, y0 - y, x1 - x, y1 - y))
        part.putalpha(part.getchannel("A").point(_alpha_lut(alpha)))
        canvas.alpha_composite(part, dest=(x0, y0))
        return
    canvas.alpha_composite(pic, dest=(x0, y0), source=(x0 - x, y0 - y))


# --- bespoke effects --------------------------------------------------------------

FIREWORK_PALETTES: dict[str, tuple[tuple[int, int, int], ...]] = {
    "new_year": (
        (255, 215, 90),   # champagne gold
        (255, 245, 200),  # warm ivory spark
        (255, 78, 108),   # festive ruby
        (78, 198, 255),   # midnight sky blue
        (255, 168, 56),   # celebration amber
        (216, 180, 254),  # silver lavender
    ),
    "gold": (
        (255, 222, 105),
        (255, 186, 66),
        (255, 248, 214),
        (242, 158, 52),
    ),
    "neon": (
        (37, 244, 238),   # electric cyan
        (254, 44, 85),    # hot magenta
        (168, 85, 247),   # neon violet
        (132, 255, 74),   # cyber lime
        (255, 214, 10),   # laser yellow
    ),
    "romance": (
        (255, 75, 118),
        (255, 145, 185),
        (255, 210, 145),
        (244, 63, 94),
        (255, 238, 244),
    ),
}

FIREWORK_SHAPES: tuple[str, ...] = (
    "chrysanthemum", "double_ring", "star", "heart", "willow", "palm", "ring",
)


class Fireworks:
    """Multi-shell firework bursts with shapes, palettes, trails, and strobe crackle."""

    def __init__(
        self,
        width: int,
        height: int,
        interval: float = 1.1,
        *,
        palette: str = "rainbow",
        shapes: tuple[str, ...] = ("chrysanthemum", "double_ring", "ring", "willow"),
        sparks: int = 46,
        grand_finale: bool = False,
        seed: int = 3,
    ) -> None:
        self.width, self.height, self.interval = width, height, max(0.35, float(interval))
        self.palette = palette
        self.shapes = tuple(shapes) or ("chrysanthemum",)
        self.sparks = max(16, int(sparks))
        self.grand_finale = bool(grand_finale)
        self.seed = int(seed)

    def _pick_colors(self, rnd: random.Random) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
        pal = FIREWORK_PALETTES.get(self.palette)
        if pal:
            c1 = pal[rnd.randrange(len(pal))]
            c2 = pal[(rnd.randrange(len(pal)) + 1) % len(pal)]
            return c1, c2
        hue = rnd.random()
        r1, g1, b1 = colorsys.hsv_to_rgb(hue, 0.78, 1.0)
        r2, g2, b2 = colorsys.hsv_to_rgb((hue + 0.14) % 1.0, 0.72, 1.0)
        return (int(r1 * 255), int(g1 * 255), int(b1 * 255)), (int(r2 * 255), int(g2 * 255), int(b2 * 255))

    def _shell_vectors(self, shape: str, rnd: random.Random) -> list[tuple[float, float, int]]:
        """Return ``(dx, dy, color_slot)`` normalized velocity vectors for a shell shape."""
        n = self.sparks
        vecs: list[tuple[float, float, int]] = []
        if shape == "heart":
            for s in range(n):
                ang = s / n * math.tau
                hx = 16.0 * (math.sin(ang) ** 3)
                hy = -(13.0 * math.cos(ang) - 5.0 * math.cos(2 * ang)
                       - 2.0 * math.cos(3 * ang) - math.cos(4 * ang))
                scale = 0.028 * rnd.uniform(0.94, 1.06)
                vecs.append((hx * scale, hy * scale, s % 2))
            for s in range(max(10, n // 4)):
                ang = rnd.uniform(0, math.tau)
                rad = rnd.uniform(0.08, 0.22)
                vecs.append((math.cos(ang) * rad, math.sin(ang) * rad, 1))
        elif shape == "star":
            points = 5
            rot = rnd.uniform(-0.3, 0.3)
            for s in range(n):
                ang = s / n * math.tau
                phase = (ang * points) % math.tau
                tri = abs(phase / math.pi - 1.0)
                rad = (0.24 + 0.30 * tri) * rnd.uniform(0.94, 1.05)
                vecs.append((math.cos(ang + rot) * rad, math.sin(ang + rot) * rad, 0 if tri > 0.5 else 1))
        elif shape == "double_ring":
            outer = int(n * 0.65)
            inner = max(12, n - outer)
            for s in range(outer):
                ang = s / outer * math.tau + rnd.uniform(-0.04, 0.04)
                rad = rnd.uniform(0.45, 0.54)
                vecs.append((math.cos(ang) * rad, math.sin(ang) * rad, 0))
            for s in range(inner):
                ang = s / inner * math.tau + rnd.uniform(-0.05, 0.05)
                rad = rnd.uniform(0.22, 0.29)
                vecs.append((math.cos(ang) * rad, math.sin(ang) * rad, 1))
        elif shape == "ring":
            for s in range(n):
                ang = s / n * math.tau + rnd.uniform(-0.03, 0.03)
                rad = rnd.uniform(0.42, 0.48)
                vecs.append((math.cos(ang) * rad, math.sin(ang) * rad, s % 2))
        elif shape == "palm":
            arms = 10
            per_arm = max(3, n // arms)
            for a in range(arms):
                base_ang = a / arms * math.tau + rnd.uniform(-0.12, 0.12)
                for p in range(per_arm):
                    frac = (p + 1) / per_arm
                    ang = base_ang + rnd.uniform(-0.04, 0.04)
                    rad = (0.16 + 0.40 * frac) * rnd.uniform(0.95, 1.05)
                    vecs.append((math.cos(ang) * rad, math.sin(ang) * rad, 0 if frac > 0.5 else 1))
        elif shape == "willow":
            for s in range(n):
                ang = s / n * math.tau + rnd.uniform(-0.08, 0.08)
                rad = rnd.uniform(0.24, 0.52)
                vecs.append((math.cos(ang) * rad, math.sin(ang) * rad, 0 if s % 3 else 1))
        else:  # chrysanthemum
            for s in range(n):
                ang = s / n * math.tau + rnd.uniform(-0.06, 0.06)
                rad = rnd.uniform(0.26, 0.56)
                vecs.append((math.cos(ang) * rad, math.sin(ang) * rad, 0 if s % 3 else 1))
        return vecs

    def _draw_shell(self, draw: ImageDraw.ImageDraw, k: int, t: float, *, sub: int = 0) -> None:
        w, h = self.width, self.height
        rnd = random.Random(k * 7919 + self.seed * 97 + sub * 1301)
        born = k * self.interval - 0.35 + sub * (self.interval * 0.34)
        tau = t - born
        if tau < 0.0:
            return
        ox = rnd.uniform(0.14, 0.86) * w
        oy = rnd.uniform(0.14, 0.48) * h
        shape = self.shapes[rnd.randrange(len(self.shapes))]
        c1, c2 = self._pick_colors(rnd)
        rise = 0.48
        if tau < rise:
            f = tau / rise
            x = ox + math.sin(f * 6.5) * w * 0.004
            y = h - (h - oy) * (1.0 - (1.0 - f) ** 2)
            r_tip = max(2.0, h * 0.006)
            draw.ellipse([x - r_tip, y - r_tip, x + r_tip, y + r_tip], fill=(255, 245, 205, 255))
            tail_y = y + h * 0.055 * (1.0 - f * 0.4)
            draw.line([(x, y), (x, tail_y)], fill=(255, 198, 95, 195), width=max(2, int(h * 0.004)))
            return

        tau -= rise
        life = 1.95 if shape == "willow" else 1.55
        if tau > life:
            return

        fade = max(0.0, 1.0 - tau / life)
        # Initial white-gold flash halo right at burst ignition
        if tau < 0.16:
            flash_r = h * (0.045 + 0.06 * (tau / 0.16))
            fa = int(150 * (1.0 - tau / 0.16))
            draw.ellipse([ox - flash_r, oy - flash_r, ox + flash_r, oy + flash_r],
                         fill=(c1[0], c1[1], c1[2], fa // 2))
            core_r = flash_r * 0.42
            draw.ellipse([ox - core_r, oy - core_r, ox + core_r, oy + core_r],
                         fill=(255, 252, 232, fa))

        drag_k = 1.65 if shape == "willow" else 2.25
        grav = 0.22 if shape == "willow" else 0.13
        trail_dt = 0.16 if shape == "willow" else 0.11
        drag_now = (1.0 - math.exp(-tau * drag_k)) / 1.35
        tt = max(0.0, tau - trail_dt)
        drag_prev = (1.0 - math.exp(-tt * drag_k)) / 1.35
        gy_now = 0.5 * h * grav * tau * tau
        gy_prev = 0.5 * h * grav * tt * tt

        size = max(1.8, h * (0.0062 if shape != "palm" else 0.0076))
        line_w = max(1, int(round(size * 0.85)))
        strobe_phase = int(tau * 18)

        for idx, (vx, vy, slot) in enumerate(self._shell_vectors(shape, rnd)):
            col = c1 if slot == 0 else c2
            x = ox + vx * h * drag_now
            y = oy + vy * h * drag_now + gy_now
            px = ox + vx * h * drag_prev
            py = oy + vy * h * drag_prev + gy_prev

            # Late-stage crackling strobe sparkle on every third spark
            alpha = int(255 * (fade ** 0.85))
            if tau > life * 0.55 and (idx + strobe_phase) % 3 == 0:
                alpha = min(255, int(alpha * 1.35))
                tip_col = (255, 250, 225, alpha)
            else:
                tip_col = (col[0], col[1], col[2], alpha)

            draw.line([(px, py), (x, y)], fill=(col[0], col[1], col[2], int(alpha * 0.65)), width=line_w)
            rad = size * (0.45 + 0.65 * fade)
            draw.ellipse([x - rad, y - rad, x + rad, y + rad], fill=tip_col)
            if fade > 0.68:
                cr = max(1.0, rad * 0.45)
                draw.ellipse([x - cr, y - cr, x + cr, y + cr], fill=(255, 255, 255, alpha))

    def frame(self, t: float) -> np.ndarray:
        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas, "RGBA")
        k_now = int((t + 0.35) // self.interval)
        for k in range(k_now - 3, k_now + 1):
            if k < 0:
                continue
            self._draw_shell(draw, k, t, sub=0)
            if self.grand_finale and k % 2 == 0:
                self._draw_shell(draw, k, t, sub=1)
        return np.asarray(canvas)


class ConfettiCannon:
    """Festive twin side-cannons blasting spinning foil confetti & gold stars."""

    PALETTE = (
        (255, 214, 70),
        (255, 71, 87),
        (37, 244, 238),
        (168, 85, 247),
        (52, 211, 153),
        (255, 248, 220),
    )

    def __init__(self, width: int, height: int, interval: float = 2.1, count: int = 38) -> None:
        self.width, self.height = width, height
        self.interval = max(0.8, float(interval))
        self.count = max(16, int(count))

    def frame(self, t: float) -> np.ndarray:
        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        w, h = self.width, self.height
        k_now = int((t + 0.75) // self.interval)
        for k in range(k_now - 2, k_now + 1):
            if k < 0:
                continue
            tau = t - (k * self.interval - 0.75)
            life = 2.4
            if not (0.0 <= tau <= life):
                continue
            fade = max(0.0, min(1.0, (life - tau) / 0.55))
            rnd = random.Random(k * 4999 + 17)
            for side in (-1, 1):
                ox = (0.06 if side == 1 else 0.94) * w
                oy = 0.96 * h
                for i in range(self.count):
                    vx = side * rnd.uniform(0.28, 0.88) * w
                    vy = -rnd.uniform(0.72, 1.38) * h
                    drag = (1.0 - math.exp(-tau * 1.45)) / 1.45
                    flutter = math.sin(tau * rnd.uniform(5.0, 9.0) + i) * w * 0.015 * tau
                    x = ox + vx * drag + flutter
                    y = oy + vy * drag + 0.5 * h * 0.58 * tau * tau
                    if not (-20 <= x <= w + 20 and -20 <= y <= h + 20):
                        continue
                    col = self.PALETTE[(i + k) % len(self.PALETTE)]
                    ang = tau * rnd.uniform(4.0, 9.5) + i * 0.7
                    sz = max(3.5, h * rnd.uniform(0.010, 0.019))
                    ca, sa = math.cos(ang), math.sin(ang)
                    # Tumble foreshortening for shimmering foil look
                    thick = sz * (0.28 + 0.42 * abs(math.sin(ang * 1.3)))
                    pts = [
                        (x + ca * sz - sa * thick, y + sa * sz + ca * thick),
                        (x - ca * sz - sa * thick, y - sa * sz + ca * thick),
                        (x - ca * sz + sa * thick, y - sa * sz - ca * thick),
                        (x + ca * sz + sa * thick, y + sa * sz - ca * thick),
                    ]
                    draw.polygon(pts, fill=(col[0], col[1], col[2], int(235 * fade)))
        return np.asarray(canvas)


class AuroraRibbons:
    """Flowing translucent northern-lights curtains gently undulating along the top."""

    BANDS = (
        ((34, 211, 238), 0.09, 0.14, 0.45, 0.0),
        ((52, 211, 153), 0.14, 0.13, 0.35, 1.8),
        ((168, 85, 247), 0.06, 0.11, 0.52, 3.4),
    )

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height

    def frame(self, t: float) -> np.ndarray:
        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas, "RGBA")
        w, h = self.width, self.height
        steps = 28
        for rgb, y_base, band_h, speed, phase in self.BANDS:
            # Draw 3 layered translucent passes for a soft luminous curtain look
            for layer_idx, (scale_h, alpha) in enumerate(((1.0, 42), (0.62, 62), (0.28, 88))):
                top_pts: list[tuple[float, float]] = []
                bot_pts: list[tuple[float, float]] = []
                for s in range(steps + 1):
                    frac = s / steps
                    x = frac * w
                    wave = (
                        math.sin(frac * 5.2 + t * speed + phase) * 0.045
                        + math.cos(frac * 9.0 - t * speed * 0.7 + phase) * 0.022
                    )
                    cy = (y_base + wave) * h
                    half = band_h * h * 0.5 * scale_h * (0.7 + 0.3 * math.sin(frac * math.pi))
                    top_pts.append((x, cy - half * 0.4))
                    bot_pts.append((x, cy + half))
                poly = top_pts + list(reversed(bot_pts))
                draw.polygon(poly, fill=(rgb[0], rgb[1], rgb[2], alpha))
        return np.asarray(canvas)


class NeonPulseRings:
    """Expanding cyber neon rings, hexagons, and diamonds pulsing across the frame."""

    COLORS = (
        (37, 244, 238),
        (254, 44, 85),
        (168, 85, 247),
        (250, 204, 21),
    )

    def __init__(self, width: int, height: int, interval: float = 0.95) -> None:
        self.width, self.height = width, height
        self.interval = max(0.4, float(interval))

    def frame(self, t: float) -> np.ndarray:
        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        w, h = self.width, self.height
        k_now = int((t + 0.5) // self.interval)
        for k in range(k_now - 4, k_now + 1):
            if k < 0:
                continue
            tau = t - (k * self.interval - 0.5)
            life = 2.6
            if not (0.0 <= tau <= life):
                continue
            frac = tau / life
            fade = math.sin(frac * math.pi)
            rnd = random.Random(k * 3571 + 11)
            cx = rnd.uniform(0.12, 0.88) * w
            cy = rnd.uniform(0.15, 0.85) * h
            max_r = h * rnd.uniform(0.14, 0.28)
            r = max_r * (0.15 + 0.85 * (1.0 - (1.0 - frac) ** 2))
            col = self.COLORS[k % len(self.COLORS)]
            kind = k % 3  # 0=circle, 1=hexagon, 2=diamond
            stroke = max(2, int(h * 0.006))
            a_outer = int(210 * fade)
            a_glow = int(80 * fade)
            if kind == 0:
                draw.ellipse([cx - r, cy - r, cx + r, cy + r],
                             outline=(col[0], col[1], col[2], a_glow), width=stroke * 2)
                draw.ellipse([cx - r, cy - r, cx + r, cy + r],
                             outline=(col[0], col[1], col[2], a_outer), width=stroke)
                r2 = r * 0.68
                draw.ellipse([cx - r2, cy - r2, cx + r2, cy + r2],
                             outline=(255, 255, 255, int(130 * fade)), width=max(1, stroke // 2))
            else:
                sides = 6 if kind == 1 else 4
                rot = tau * 0.8 + k
                pts = [(cx + math.cos(rot + i * math.tau / sides) * r,
                        cy + math.sin(rot + i * math.tau / sides) * r) for i in range(sides)]
                draw.polygon(pts, outline=(col[0], col[1], col[2], a_outer), width=stroke)
                pts2 = [(cx + math.cos(rot + i * math.tau / sides) * r * 0.72,
                         cy + math.sin(rot + i * math.tau / sides) * r * 0.72) for i in range(sides)]
                draw.polygon(pts2, outline=(255, 255, 255, int(110 * fade)), width=max(1, stroke // 2))
        return np.asarray(canvas)


LASER_PALETTES: dict[str, tuple[tuple[int, int, int], ...]] = {
    "club": (
        (37, 244, 238),   # electric cyan
        (254, 44, 85),    # hot magenta
        (168, 85, 247),   # neon violet
        (250, 204, 21),   # stage gold
    ),
    "rave": (
        (57, 255, 20),    # acid laser green
        (0, 240, 255),    # ice cyan
        (255, 0, 144),    # hyper pink
        (180, 75, 255),   # ultraviolet
    ),
    "cyber": (
        (0, 245, 255),    # cyber cyan
        (255, 42, 133),   # synthwave rose
        (99, 102, 241),   # electric indigo
        (250, 204, 21),   # amber beam
    ),
    "disco": (
        (255, 218, 92),   # warm disco gold
        (255, 92, 184),   # mirror pink
        (72, 236, 255),   # crystal cyan
        (192, 132, 252),  # strobe violet
        (255, 250, 230),  # silver sparkle
    ),
}


class _StageAudioState:
    """Thread-safe live audio energy & beat-punch tracker for stage animations."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._channels: dict[str, tuple[float, float, float]] = {}
        self._ema: float = 0.0
        self._punch: float = 0.0

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        with self._lock:
            self._channels[channel] = (float(peak_db), float(rms_db), time.monotonic())

    def energy_and_beat(self, t: float) -> tuple[float, float, bool]:
        """Return ``(energy [0..1], beat_punch [0..1], is_live_audio)``."""
        now = time.monotonic()
        best_db = -100.0
        live = False
        with self._lock:
            for key in ("media", "master", "desktop", "mic"):
                rec = self._channels.get(key)
                if rec is not None and now - rec[2] <= 0.7:
                    peak, rms, _when = rec
                    val = max(peak, rms + 5.0)
                    if val > -58.0:
                        live = True
                    if val > best_db:
                        best_db = val
            if live:
                raw = max(0.0, min(1.0, (best_db + 52.0) / 48.0))
                delta = max(0.0, raw - self._ema)
                self._ema = self._ema * 0.65 + raw * 0.35
                self._punch = max(self._punch * 0.72, min(1.0, delta * 2.8 + (0.35 if raw > 0.72 else 0.0)))
                return self._ema, self._punch, True
            self._ema *= 0.85
            self._punch *= 0.75
        # Smooth rhythmic club pulse (~124 BPM) when no live audio is playing
        beat_phase = (t * 2.06) % 1.0
        synth_beat = math.exp(-beat_phase * 5.2)
        synth_energy = 0.42 + 0.36 * synth_beat + 0.14 * math.sin(t * 1.4)
        return max(0.15, min(1.0, synth_energy)), synth_beat * 0.75, False


class LaserBeams:
    """Sweeping party / concert volumetric laser beams with selectable rig styles."""

    COLORS = LASER_PALETTES["club"]

    def __init__(self, width: int, height: int, *, style: str = "corners", palette: str = "club") -> None:
        self.width, self.height = width, height
        self.style = style
        self.palette = LASER_PALETTES.get(palette, self.COLORS)
        self._audio = _StageAudioState()

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.set_audio_level(channel, peak_db, rms_db)

    def _draw_beam(
        self,
        draw: ImageDraw.ImageDraw,
        ox: float,
        oy: float,
        ang: float,
        length: float,
        spread: float,
        col: tuple[int, int, int],
        pulse: float,
        h: int,
    ) -> None:
        x1, y1 = ox + math.cos(ang - spread) * length, oy + math.sin(ang - spread) * length
        x2, y2 = ox + math.cos(ang + spread) * length, oy + math.sin(ang + spread) * length
        xm, ym = ox + math.cos(ang) * length, oy + math.sin(ang) * length
        draw.polygon([(ox, oy), (x1, y1), (x2, y2)],
                     fill=(col[0], col[1], col[2], min(255, int(52 * pulse))))
        draw.line([(ox, oy), (xm, ym)],
                  fill=(255, 255, 255, min(255, int(170 * pulse))), width=max(1, int(h * 0.003)))

    def frame(self, t: float) -> np.ndarray:
        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        w, h = self.width, self.height
        length = math.hypot(w, h) * 1.15
        cols = self.palette
        energy, beat_punch, live_audio = self._audio.energy_and_beat(t)
        boost = (0.72 + 0.68 * energy + 0.45 * beat_punch) if live_audio else 1.0

        if self.style == "fan":
            # Overhead ceiling-rig symmetrical sweeping laser fans
            emitters = ((w * 0.28, -h * 0.01, 1.0), (w * 0.72, -h * 0.01, -1.0))
            for e_idx, (ox, oy, sign) in enumerate(emitters):
                center_ang = math.pi * 0.5 + math.sin(t * 1.45 + e_idx * 1.1) * 0.42 * sign
                fan_open = 0.22 + 0.14 * math.sin(t * 2.1 + e_idx)
                for b in range(-2, 3):
                    ang = center_ang + b * fan_open * 0.42
                    col = cols[(b + 2 + e_idx * 2) % len(cols)]
                    pulse = (0.72 + 0.28 * math.sin(t * 5.2 + b + e_idx)) * boost
                    self._draw_beam(draw, ox, oy, ang, length, 0.018 * (0.9 + 0.25 * energy), col, pulse, h)
                # Bright ceiling emitter flare
                fr = max(4.0, h * 0.022)
                ec = cols[e_idx % len(cols)]
                draw.ellipse([ox - fr, oy - fr, ox + fr, oy + fr], fill=(ec[0], ec[1], ec[2], 145))
                draw.ellipse([ox - fr * 0.45, oy - fr * 0.45, ox + fr * 0.45, oy + fr * 0.45],
                             fill=(255, 255, 255, 235))
            return np.asarray(canvas)

        if self.style == "tunnel":
            # Perspective club laser tunnel with receding pulsing neon frames + corner guide rays
            cx, cy = w * 0.5, h * 0.5
            n_frames = 7
            stroke = max(2, int(h * 0.005))
            rot_base = math.sin(t * 0.75) * 0.22
            # 4 diagonal laser guide beams from center vanishing point
            for corner in range(4):
                ang = rot_base + corner * (math.pi * 0.5) + math.pi * 0.25
                col = cols[corner % len(cols)]
                ex = cx + math.cos(ang) * length * 0.65
                ey = cy + math.sin(ang) * length * 0.65
                draw.line([(cx, cy), (ex, ey)], fill=(col[0], col[1], col[2], 125), width=max(1, stroke))
                draw.line([(cx, cy), (ex, ey)], fill=(255, 255, 255, 165), width=max(1, stroke // 2))
            for k in range(n_frames):
                z = ((k / n_frames) + t * 0.52) % 1.0
                scale = (z ** 1.85)
                if scale < 0.05:
                    continue
                rx = w * 0.48 * scale
                ry = h * 0.46 * scale
                rot = rot_base + (1.0 - z) * 0.28
                ca, sa = math.cos(rot), math.sin(rot)
                pts = []
                for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                    px = cx + (sx * rx * ca - sy * ry * sa)
                    py = cy + (sx * rx * sa + sy * ry * ca)
                    pts.append((px, py))
                col = cols[k % len(cols)]
                fade = math.sin(z * math.pi)
                a = int(225 * fade)
                draw.polygon(pts, outline=(col[0], col[1], col[2], a), width=stroke)
                draw.polygon(pts, outline=(255, 255, 255, int(120 * fade)), width=max(1, stroke // 2))
            return np.asarray(canvas)

        if self.style == "grid":
            # Synthwave / cyber crossing diagonal laser lattice + moving scan beam
            stroke = max(2, int(h * 0.0045))
            for idx in range(6):
                frac = ((idx / 6.0) + t * 0.22) % 1.0
                x_top = frac * w
                col = cols[idx % len(cols)]
                a = int(175 * math.sin(frac * math.pi))
                draw.line([(x_top, 0), (w - x_top, h)], fill=(col[0], col[1], col[2], a), width=stroke)
                draw.line([(x_top, 0), (w - x_top, h)], fill=(255, 255, 255, int(a * 0.7)), width=1)
            for idx in range(4):
                frac = ((idx / 4.0) + t * 0.34) % 1.0
                y = frac * h
                col = cols[(idx + 1) % len(cols)]
                a = int(155 * math.sin(frac * math.pi))
                draw.line([(0, y), (w, y)], fill=(col[0], col[1], col[2], a), width=max(1, stroke - 1))
            # Sweeping bright horizontal laser scanner bar
            scan_y = (0.5 + 0.44 * math.sin(t * 2.1)) * h
            sc = cols[int(t * 1.5) % len(cols)]
            draw.line([(0, scan_y), (w, scan_y)], fill=(sc[0], sc[1], sc[2], 140), width=max(4, stroke * 3))
            draw.line([(0, scan_y), (w, scan_y)], fill=(255, 255, 255, 230), width=max(2, stroke))
            return np.asarray(canvas)

        if self.style == "strobe":
            # 4-corner rave criss-crossing lasers with beat pulse flares
            corners = (
                (0.02 * w, 0.02 * h, 0.65, 0.45),
                (0.98 * w, 0.02 * h, math.pi - 0.65, -0.45),
                (0.02 * w, 0.98 * h, -0.58, 0.38),
                (0.98 * w, 0.98 * h, math.pi + 0.58, -0.38),
            )
            beat = (0.55 + 0.45 * (abs(math.sin(t * 4.4)) ** 2)) * boost
            for c_idx, (ox, oy, base_ang, sweep) in enumerate(corners):
                for b in range(2):
                    ang = base_ang + math.sin(t * (2.1 + b * 0.7) + c_idx * 1.4 + b) * sweep
                    col = cols[(c_idx + b * 2) % len(cols)]
                    self._draw_beam(draw, ox, oy, ang, length, 0.022, col, beat, h)
                # Corner emitter glint
                gr = max(4.0, h * 0.024 * beat)
                ec = cols[c_idx % len(cols)]
                draw.ellipse([ox - gr, oy - gr, ox + gr, oy + gr], fill=(ec[0], ec[1], ec[2], 165))
                draw.ellipse([ox - gr * 0.4, oy - gr * 0.4, ox + gr * 0.4, oy + gr * 0.4],
                             fill=(255, 255, 255, 240))
            return np.asarray(canvas)

        if self.style == "disco":
            # Rotating overhead disco-ball light rays + dancing mirror light spots
            ox, oy = w * 0.5, -h * 0.03
            n_rays = 8
            for r in range(n_rays):
                ang = 0.22 + ((r / n_rays + t * 0.14) % 1.0) * (math.pi - 0.44)
                col = cols[r % len(cols)]
                pulse = (0.62 + 0.38 * abs(math.sin(t * 3.8 + r * 1.1))) * boost
                self._draw_beam(draw, ox, oy, ang, length * 0.95, 0.024, col, pulse, h)
            # Dancing mirror-ball light spots sweeping smoothly across the room
            for s in range(28):
                phase = (s * 0.19 + t * (0.14 + (s % 4) * 0.03)) % 1.0
                sx = (phase if s % 2 == 0 else (1.0 - phase)) * w
                sy = (0.14 + ((s * 37) % 76) / 100.0 + math.sin(t * 1.8 + s) * 0.04) * h
                twinkle = abs(math.sin(t * 4.2 + s * 1.3))
                rad = max(2.5, h * (0.011 + 0.012 * twinkle))
                col = cols[s % len(cols)]
                a = int(195 * (0.35 + 0.65 * twinkle))
                draw.ellipse([sx - rad, sy - rad, sx + rad, sy + rad], fill=(col[0], col[1], col[2], a))
                if twinkle > 0.7:
                    cr = rad * 0.45
                    draw.ellipse([sx - cr, sy - cr, sx + cr, sy + cr], fill=(255, 255, 255, min(255, a + 40)))
            return np.asarray(canvas)

        # Default "corners": classic sweeping concert cones from top corners
        for side_idx, (ox, base_ang, sweep) in enumerate((
            (w * 0.06, 0.78, 0.42),
            (w * 0.94, math.pi - 0.78, -0.42),
        )):
            oy = -h * 0.02
            for b in range(3):
                ang = base_ang + math.sin(t * (1.25 + b * 0.37) + b * 1.7 + side_idx * 1.2) * sweep
                col = cols[(side_idx * 2 + b) % len(cols)]
                pulse = (0.72 + 0.28 * math.sin(t * 4.5 + b + side_idx)) * boost
                self._draw_beam(draw, ox, oy, ang, length, 0.034, col, pulse, h)
        return np.asarray(canvas)


# ------------------------------------------------------- Party & Concert Stage FX
class StageSpotlights:
    """Overhead moving-head concert truss spotlights with volumetric cones & lens flares."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self._audio = _StageAudioState()
        self.colors = (
            (56, 224, 255),
            (255, 64, 185),
            (250, 204, 21),
            (168, 85, 247),
            (52, 211, 153),
        )

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.set_audio_level(channel, peak_db, rms_db)

    def frame(self, t: float) -> np.ndarray:
        w, h = self.width, self.height
        energy, punch, _live = self._audio.energy_and_beat(t)
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        # Subtle overhead metal truss silhouette bar
        truss_h = max(6, int(h * 0.032))
        base_draw = ImageDraw.Draw(canvas)
        base_draw.rectangle([0, 0, w - 1, truss_h], fill=(10, 14, 24, 165))
        step = max(12, int(w * 0.04))
        for x in range(0, w, step):
            base_draw.line([(x, 0), (x + step // 2, truss_h)], fill=(90, 105, 130, 110), width=1)
            base_draw.line([(x + step // 2, truss_h), (x + step, 0)], fill=(90, 105, 130, 110), width=1)

        length = math.hypot(w, h) * 1.05
        xs = (0.12, 0.31, 0.50, 0.69, 0.88)
        for idx, fx in enumerate(xs):
            ox, oy = w * fx, truss_h * 0.9
            col = self.colors[(idx + int(t * 0.25)) % len(self.colors)]
            sweep = math.sin(t * (1.05 + idx * 0.22) + idx * 1.35) * 0.52
            ang = math.pi * 0.5 + sweep
            cone = 0.095 + 0.03 * energy
            intensity = min(1.35, 0.65 + 0.55 * energy + 0.45 * punch)
            # Outer soft volumetric cone (alpha-composited layer so cones blend cleanly!)
            layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            ld = ImageDraw.Draw(layer)
            p1 = (ox + math.cos(ang - cone) * length, oy + math.sin(ang - cone) * length)
            p2 = (ox + math.cos(ang + cone) * length, oy + math.sin(ang + cone) * length)
            ld.polygon([(ox, oy), p1, p2], fill=(col[0], col[1], col[2], int(56 * intensity)))
            inner = cone * 0.42
            q1 = (ox + math.cos(ang - inner) * length, oy + math.sin(ang - inner) * length)
            q2 = (ox + math.cos(ang + inner) * length, oy + math.sin(ang + inner) * length)
            ld.polygon([(ox, oy), q1, q2], fill=(255, 255, 255, int(48 * intensity)))
            # Lens emitter glow on truss
            r_glow = max(6.0, h * (0.026 + 0.015 * punch))
            ld.ellipse([ox - r_glow, oy - r_glow * 0.7, ox + r_glow, oy + r_glow * 0.7],
                       fill=(col[0], col[1], col[2], min(255, int(195 * intensity))))
            ld.ellipse([ox - r_glow * 0.4, oy - r_glow * 0.35, ox + r_glow * 0.4, oy + r_glow * 0.35],
                       fill=(255, 255, 255, 245))
            canvas.alpha_composite(layer)
        return np.asarray(canvas, dtype=np.uint8)


class StagePyro:
    """Festival flame / pyro cannons shooting upward from the bottom stage edge on beats."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self._audio = _StageAudioState()

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.set_audio_level(channel, peak_db, rms_db)

    def frame(self, t: float) -> np.ndarray:
        w, h = self.width, self.height
        energy, punch, _live = self._audio.energy_and_beat(t)
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        jets = (0.12, 0.34, 0.66, 0.88)
        for idx, fx in enumerate(jets):
            cx = w * fx
            # Staggered flame burst height driven by audio energy + beat punch
            wave = 0.55 + 0.45 * abs(math.sin(t * 2.8 + idx * 1.15))
            jet_h = h * (0.18 + 0.34 * wave * (0.55 + 0.65 * energy + 0.45 * punch))
            base_w = max(12.0, w * 0.042)
            layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            ld = ImageDraw.Draw(layer)
            # Layered flame plumes (outer red-orange -> mid amber -> white-hot core)
            for seg in range(10):
                frac = seg / 9.0
                sway = math.sin(t * 14.0 + seg * 0.7 + idx * 2.1) * base_w * 0.35 * frac
                py = h - frac * jet_h
                rad = base_w * (1.0 - frac * 0.72) * (0.85 + 0.3 * math.sin(t * 19.0 + seg))
                if rad < 2.0:
                    continue
                alpha = int(195 * (1.0 - frac * 0.78))
                ld.ellipse([cx + sway - rad, py - rad * 1.25, cx + sway + rad, py + rad * 0.9],
                           fill=(255, int(92 + 125 * (1.0 - frac)), 18, alpha))
                core_r = rad * 0.52
                ld.ellipse([cx + sway * 0.6 - core_r, py - core_r * 1.1,
                            cx + sway * 0.6 + core_r, py + core_r * 0.7],
                           fill=(255, 245, 195, int(alpha * 0.85)))
            # Rising sparks above each flame jet
            for sp in range(7):
                sp_life = (t * (1.2 + (sp % 3) * 0.35) + sp * 0.19 + idx * 0.31) % 1.0
                sx = cx + math.sin(sp * 3.7 + t * 5.0) * base_w * (0.6 + sp_life * 1.1)
                sy = h - jet_h * 0.5 - sp_life * h * 0.42
                sr = max(1.5, h * 0.006 * (1.0 - sp_life * 0.5))
                ld.ellipse([sx - sr, sy - sr, sx + sr, sy + sr],
                           fill=(255, 220, 120, int(235 * (1.0 - sp_life))))
            canvas.alpha_composite(layer)
        return np.asarray(canvas, dtype=np.uint8)


class StageFog:
    """Neon-lit club CO2 smoke jets & atmospheric fog rolling across the bottom stage."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self._audio = _StageAudioState()

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.set_audio_level(channel, peak_db, rms_db)

    def frame(self, t: float) -> np.ndarray:
        w, h = self.width, self.height
        energy, punch, _live = self._audio.energy_and_beat(t)
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        cd = ImageDraw.Draw(canvas, "RGBA")
        colors = ((56, 224, 255), (232, 121, 249), (129, 140, 248), (45, 212, 191))
        for p_idx in range(22):
            side = -1.0 if p_idx % 2 == 0 else 1.0
            cycle = (t * (0.28 + (p_idx % 5) * 0.05) + p_idx * 0.13) % 1.0
            ox = (0.04 if side < 0 else 0.96) * w
            px = ox - side * (cycle * w * 0.52) + math.sin(t * 1.4 + p_idx) * w * 0.03
            py = h * (0.98 - cycle * (0.34 + 0.18 * energy)) + math.cos(t * 1.1 + p_idx) * h * 0.02
            rad = h * (0.07 + cycle * (0.15 + 0.06 * punch))
            col = colors[(p_idx + int(t * 0.35)) % len(colors)]
            fade = math.sin(cycle * math.pi)
            alpha = int(78 * fade * (0.65 + 0.55 * energy))
            if alpha <= 2:
                continue
            cd.ellipse([px - rad * 1.35, py - rad * 0.85, px + rad * 1.35, py + rad * 0.85],
                       fill=(col[0], col[1], col[2], alpha))
            cd.ellipse([px - rad * 0.75, py - rad * 0.5, px + rad * 0.75, py + rad * 0.5],
                       fill=(235, 245, 255, int(alpha * 0.55)))
        canvas = canvas.filter(ImageFilter.GaussianBlur(max(2.0, h * 0.025)))
        return np.asarray(canvas, dtype=np.uint8)


class BassShockwave:
    """Audio-reactive concentric bass shockwaves and corner neon pulse glow."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self._audio = _StageAudioState()

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.set_audio_level(channel, peak_db, rms_db)

    def frame(self, t: float) -> np.ndarray:
        w, h = self.width, self.height
        energy, punch, _live = self._audio.energy_and_beat(t)
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        cx, cy = w * 0.5, h * 0.5
        max_r = math.hypot(cx, cy) * 1.05
        palette = ((34, 211, 238), (244, 63, 94), (250, 204, 21), (168, 85, 247))
        for k in range(5):
            phase = (t * (0.68 + 0.35 * energy) + k * 0.2) % 1.0
            rad = (phase ** 1.15) * max_r
            if rad < 10.0:
                continue
            fade = (1.0 - phase) ** 1.35
            col = palette[(k + int(t * 0.5)) % len(palette)]
            alpha = min(255, int(215 * fade * (0.65 + 0.75 * energy + 0.6 * punch)))
            lw = max(2, int(h * (0.008 + 0.014 * punch) * (1.0 - phase * 0.45)))
            draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad],
                         outline=(col[0], col[1], col[2], alpha), width=lw)
            inner_r = rad - lw
            if inner_r > 2.0:
                draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r],
                             outline=(255, 255, 255, int(alpha * 0.45)), width=max(1, lw // 2))
        # Subtle beat-reactive neon edge flash frame
        edge_a = int(95 * (0.25 + 0.75 * punch) * (0.5 + 0.5 * energy))
        if edge_a > 6:
            ec = palette[int(t * 1.2) % len(palette)]
            bw = max(4, int(min(w, h) * 0.018))
            draw.rectangle([0, 0, w - 1, h - 1], outline=(ec[0], ec[1], ec[2], edge_a), width=bw)
        return np.asarray(canvas, dtype=np.uint8)


class NeonStageFrame:
    """Chasing RGB LED truss border & corner brackets framing the live camera."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self._audio = _StageAudioState()

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.set_audio_level(channel, peak_db, rms_db)

    def frame(self, t: float) -> np.ndarray:
        w, h = self.width, self.height
        energy, punch, _live = self._audio.energy_and_beat(t)
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        pad = max(4, int(min(w, h) * 0.016))
        bw = max(3, int(min(w, h) * (0.010 + 0.006 * punch)))
        n_seg = 48
        perim = 2.0 * ((w - 2 * pad) + (h - 2 * pad))
        if perim <= 1.0:
            return np.asarray(canvas, dtype=np.uint8)

        def _pt(dist: float) -> tuple[float, float]:
            d = dist % perim
            tw, th = w - 2 * pad, h - 2 * pad
            if d < tw:
                return pad + d, float(pad)
            d -= tw
            if d < th:
                return float(w - pad), pad + d
            d -= th
            if d < tw:
                return (w - pad) - d, float(h - pad)
            d -= tw
            return float(pad), (h - pad) - d

        speed = t * (0.28 + 0.25 * energy)
        for i in range(n_seg):
            f0 = i / n_seg
            f1 = (i + 1) / n_seg
            p0 = _pt(f0 * perim)
            p1 = _pt(f1 * perim)
            hue = (f0 + speed) % 1.0
            r, g, b = colorsys.hsv_to_rgb(hue, 0.92, 1.0)
            col = (int(r * 255), int(g * 255), int(b * 255))
            a = min(255, int((175 + 80 * punch) * (0.7 + 0.3 * math.sin(f0 * math.tau * 3 - t * 6.0))))
            draw.line([p0, p1], fill=(col[0], col[1], col[2], a), width=bw + 3)
            draw.line([p0, p1], fill=(255, 255, 255, int(a * 0.7)), width=max(1, bw // 2))

        # Glowing corner LED brackets
        bl = max(14, int(min(w, h) * 0.07))
        for cx, cy, dx, dy in (
            (pad, pad, 1, 1), (w - pad, pad, -1, 1),
            (pad, h - pad, 1, -1), (w - pad, h - pad, -1, -1),
        ):
            draw.line([(cx, cy), (cx + dx * bl, cy)], fill=(255, 255, 255, 235), width=bw)
            draw.line([(cx, cy), (cx, cy + dy * bl)], fill=(255, 255, 255, 235), width=bw)
        return np.asarray(canvas, dtype=np.uint8)


class CrowdGlowsticks:
    """Festival crowd silhouettes along the bottom edge waving neon glowsticks to the beat."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self._audio = _StageAudioState()
        rnd = random.Random(77)
        self.people = [
            (
                (i + rnd.uniform(0.15, 0.85)) / 18.0,
                rnd.uniform(0.08, 0.15),
                rnd.uniform(0.0, math.tau),
                rnd.choice(((34, 211, 238), (244, 63, 94), (163, 230, 53), (250, 204, 21), (192, 132, 252))),
                rnd.choice((-1.0, 1.0)),
            )
            for i in range(18)
        ]

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.set_audio_level(channel, peak_db, rms_db)

    def frame(self, t: float) -> np.ndarray:
        w, h = self.width, self.height
        energy, punch, _live = self._audio.energy_and_beat(t)
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        stick_len = max(14.0, h * 0.085)
        stick_w = max(3, int(h * 0.011))
        for fx, scale, phase, col, side in self.people:
            px = fx * w
            bounce = abs(math.sin(t * 4.2 + phase)) * h * (0.012 + 0.022 * energy + 0.018 * punch)
            head_r = h * scale * 0.24
            hy = h - h * scale * 0.62 - bounce
            # Dark concert silhouette (head + shoulders)
            draw.ellipse([px - head_r * 1.9, hy + head_r * 0.6, px + head_r * 1.9, h + head_r],
                         fill=(8, 10, 18, 215))
            draw.ellipse([px - head_r, hy - head_r, px + head_r, hy + head_r],
                         fill=(10, 12, 22, 225))
            # Waving arm + glowing neon glowstick
            ang = -math.pi * 0.5 + side * (0.28 + 0.45 * math.sin(t * 5.1 + phase))
            ax0, ay0 = px + side * head_r * 1.1, hy + head_r * 0.5
            ax1 = ax0 + math.cos(ang) * stick_len * 0.7
            ay1 = ay0 + math.sin(ang) * stick_len * 0.7
            draw.line([(ax0, ay0), (ax1, ay1)], fill=(12, 14, 24, 215), width=max(3, int(head_r * 0.42)))
            gx1 = ax1 + math.cos(ang) * stick_len
            gy1 = ay1 + math.sin(ang) * stick_len
            draw.line([(ax1, ay1), (gx1, gy1)],
                      fill=(col[0], col[1], col[2], min(255, int(135 + 110 * energy))), width=stick_w + 4)
            draw.line([(ax1, ay1), (gx1, gy1)], fill=(col[0], col[1], col[2], 245), width=stick_w)
            draw.line([(ax1, ay1), (gx1, gy1)], fill=(255, 255, 255, 230), width=max(1, stick_w // 2))
        return np.asarray(canvas, dtype=np.uint8)


class StageLightning:
    """High-voltage neon electric arcs jumping across the overhead stage rig."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self._audio = _StageAudioState()

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio.set_audio_level(channel, peak_db, rms_db)

    def frame(self, t: float) -> np.ndarray:
        w, h = self.width, self.height
        energy, punch, _live = self._audio.energy_and_beat(t)
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        tick = int(t * 15.0)
        rnd = random.Random(tick * 97 + 13)
        cols = ((56, 224, 255), (192, 132, 252), (244, 114, 182))
        n_bolts = 3 if (energy > 0.55 or punch > 0.3) else 2
        for b in range(n_bolts):
            col = cols[(b + tick // 6) % len(cols)]
            x0, y0 = (0.04 + b * 0.32) * w, h * 0.03
            x1, y1 = min(0.96, 0.36 + b * 0.30) * w, h * (0.14 + rnd.uniform(0.02, 0.22) * (0.7 + energy))
            pts = [(x0, y0)]
            segs = 10
            for s in range(1, segs):
                frac = s / segs
                jx = (x0 + (x1 - x0) * frac) + rnd.uniform(-w * 0.03, w * 0.03)
                jy = (y0 + (y1 - y0) * frac) + rnd.uniform(-h * 0.04, h * 0.06)
                pts.append((jx, jy))
            pts.append((x1, y1))
            lw = max(2, int(h * 0.008 * (0.85 + 0.6 * punch)))
            a = min(255, int(190 + 65 * punch))
            draw.line(pts, fill=(col[0], col[1], col[2], int(a * 0.45)), width=lw + 6)
            draw.line(pts, fill=(col[0], col[1], col[2], a), width=lw + 2)
            draw.line(pts, fill=(255, 255, 255, 245), width=max(1, lw // 2))
            # Node flash at origin
            nr = max(4.0, h * 0.018 * (0.8 + 0.5 * punch))
            draw.ellipse([x0 - nr, y0 - nr, x0 + nr, y0 + nr], fill=(255, 255, 255, 230))
        return np.asarray(canvas, dtype=np.uint8)


class PartyStreamers:
    """Curling metallic foil party ribbons and twinkling starbursts cascading down."""

    def __init__(self, width: int, height: int, count: int = 24) -> None:
        self.width, self.height = width, height
        rnd = random.Random(88)
        palette = (
            (255, 215, 64), (244, 63, 94), (34, 211, 238),
            (192, 132, 252), (52, 211, 153), (255, 140, 66),
        )
        self.ribbons = [
            (
                rnd.uniform(0.04, 0.96),
                rnd.uniform(0.0, 1.0),
                rnd.uniform(0.14, 0.28),
                rnd.uniform(0.0, math.tau),
                rnd.uniform(0.08, 0.16),
                palette[i % len(palette)],
            )
            for i in range(count)
        ]

    def frame(self, t: float) -> np.ndarray:
        w, h = self.width, self.height
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        rw = max(3, int(h * 0.012))
        for x0, y0, speed, phase, rlen, col in self.ribbons:
            head_y = ((y0 + t * speed) % 1.25 - 0.15) * h
            cx = x0 * w + math.sin(t * 1.6 + phase) * w * 0.04
            pts = []
            seg_h = h * rlen / 8.0
            for s in range(9):
                py = head_y - s * seg_h
                px = cx + math.sin(t * 5.2 + phase + s * 0.85) * h * 0.022
                pts.append((px, py))
            draw.line(pts, fill=(col[0], col[1], col[2], 235), width=rw, joint="curve")
            draw.line(pts, fill=(255, 255, 255, 125), width=max(1, rw // 3), joint="curve")
        return np.asarray(canvas, dtype=np.uint8)


class StarfieldWarp:
    """Hyperspace warp streaks radiating from the center of the canvas."""

    def __init__(self, width: int, height: int, count: int = 84) -> None:
        self.width, self.height = width, height
        rnd = random.Random(42)
        self.stars = [
            (rnd.uniform(0.0, math.tau), rnd.uniform(0.0, 1.0), rnd.uniform(0.45, 1.15), i % 3)
            for i in range(count)
        ]

    def frame(self, t: float) -> np.ndarray:
        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        w, h = self.width, self.height
        cx, cy = w * 0.5, h * 0.5
        max_r = math.hypot(cx, cy) * 1.05
        palette = ((235, 248, 255), (125, 225, 255), (255, 232, 165))
        for ang, phase, speed, slot in self.stars:
            z = (phase + t * speed * 0.65) % 1.0
            r_head = (z ** 2.1) * max_r
            r_tail = max(0.0, ((max(0.0, z - 0.11)) ** 2.1) * max_r)
            if r_head < 6.0:
                continue
            ca, sa = math.cos(ang), math.sin(ang)
            x0, y0 = cx + ca * r_tail, cy + sa * r_tail
            x1, y1 = cx + ca * r_head, cy + sa * r_head
            alpha = int(245 * min(1.0, z * 1.4))
            col = palette[slot]
            lw = max(1, int(round(1 + z * h * 0.005)))
            draw.line([(x0, y0), (x1, y1)], fill=(col[0], col[1], col[2], alpha), width=lw)
        return np.asarray(canvas)


class MatrixRain:
    """Columns of falling green glyphs with a bright head."""

    GLYPHS = "01234567890ABCDEFGHIJKLMNPQRSTUVWXYZ+=*<>$#"

    def __init__(self, width: int, height: int, size: float = 0.034) -> None:
        self.width, self.height = width, height
        self.cell = max(8, int(height * size))
        font = overlay._load_font(self.cell)
        self.sprites: list[list[Image.Image]] = []
        for tone in range(4):                           # head, bright, mid, dim
            row = []
            for ch in self.GLYPHS:
                img = Image.new("RGBA", (self.cell, self.cell), (0, 0, 0, 0))
                color = ((220, 255, 230), (60, 255, 110), (20, 190, 70), (10, 110, 45))[tone]
                ImageDraw.Draw(img).text((self.cell // 2, self.cell // 2), ch, font=font,
                                         fill=color + (255,), anchor="mm")
                row.append(img)
            self.sprites.append(row)
        self.columns = max(1, width // self.cell)
        rnd = random.Random(5)
        self.speed = [rnd.uniform(5, 14) for _ in range(self.columns)]
        self.offset = [rnd.uniform(0, 100) for _ in range(self.columns)]
        self.trail = [rnd.randint(8, 18) for _ in range(self.columns)]

    def frame(self, t: float) -> np.ndarray:
        canvas = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        rows = self.height // self.cell + 1
        for c in range(self.columns):
            head = (self.offset[c] + t * self.speed[c]) % (rows + self.trail[c])
            for j in range(self.trail[c]):
                row = int(head) - j
                if not 0 <= row < rows:
                    continue
                tone = 0 if j == 0 else 1 if j < 3 else 2 if j < self.trail[c] * 0.6 else 3
                glyph = (c * 31 + row * 17 + int(t * 6 + j * 0.5 if j else t * 12)) % len(self.GLYPHS)
                _blend(canvas, self.sprites[tone][glyph], c * self.cell, row * self.cell)
        return np.asarray(canvas)


class Embers:
    """Glowing sparks drifting up from the bottom, flickering."""

    def __init__(self, width: int, height: int) -> None:
        self.field = ParticleField(width, height, ["ember", "spark"], count=60,
                                   size=(0.008, 0.026), vy=(-0.22, -0.08), vx=(-0.03, 0.03),
                                   sway=0.03, twinkle=True, seed=9)

    def frame(self, t: float) -> np.ndarray:
        return self.field.frame(t)


# --- the catalogue -------------------------------------------------------------------

def _e(*codes: str) -> list[str]:
    return [f"emoji:{c}" for c in codes]


# key -> (label, group, factory(width, height) -> generator)
def _field(sprites, **kwargs):
    return lambda w, h: ParticleField(w, h, sprites, **kwargs)


PRESETS: dict[str, tuple[str, str, object]] = {
    "snow": ("Snowfall", "Weather", _field(
        ["dot", "dot", "dot", "emoji:2744"], count=90, size=(0.012, 0.05), vy=(0.07, 0.2),
        vx=(-0.01, 0.01), sway=0.02, seed=1)),
    "snowflakes": ("Snowflakes", "Weather", _field(
        _e("2744"), count=34, size=(0.04, 0.09), vy=(0.06, 0.15), sway=0.03,
        spin=(-40, 40), seed=2)),
    "blizzard": ("Blizzard", "Weather", _field(
        ["dot"], count=180, size=(0.008, 0.03), vy=(0.25, 0.5), vx=(-0.28, -0.12),
        sway=0.01, seed=3)),
    "rain": ("Rain", "Weather", _field(
        ["streak"], count=130, size=(0.04, 0.09), vy=(0.9, 1.4), vx=(-0.12, -0.08),
        lean=True, seed=4, alpha=0.85)),
    "storm": ("Thunder storm", "Weather", _field(
        _e("26a1", "2601", "1f4a7"), count=24, size=(0.05, 0.11), vy=(0.3, 0.6),
        vx=(-0.1, -0.04), seed=5)),
    "clouds": ("Drifting clouds", "Weather", _field(
        _e("2601"), count=9, size=(0.12, 0.26), vy=(0.0, 0.0), vx=(0.01, 0.05),
        alpha=0.9, seed=6)),
    "sun-rays": ("Sunshine", "Weather", _field(
        _e("2600", "2728"), count=14, size=(0.06, 0.16), vy=(0.0, 0.0), vx=(0.0, 0.0),
        twinkle=True, seed=7)),
    "leaves": ("Autumn leaves", "Nature", _field(
        _e("1f341", "1f342", "1f343"), count=32, size=(0.05, 0.1), vy=(0.08, 0.2),
        vx=(-0.05, 0.02), sway=0.06, spin=(-80, 80), seed=8)),
    "petals": ("Cherry blossoms", "Nature", _field(
        _e("1f338"), count=36, size=(0.04, 0.09), vy=(0.06, 0.16), vx=(-0.04, 0.01),
        sway=0.05, spin=(-70, 70), seed=9)),
    "butterflies": ("Butterflies", "Nature", _field(
        _e("1f98b"), count=10, size=(0.07, 0.13), vy=(-0.07, -0.02), vx=(-0.05, 0.05),
        sway=0.08, spin=(-25, 25), seed=10)),
    "bees": ("Busy bees", "Nature", _field(
        _e("1f41d", "1f33b"), count=14, size=(0.05, 0.1), vy=(-0.05, 0.05), vx=(0.04, 0.12),
        sway=0.05, seed=11)),
    "fish": ("Swimming fish", "Nature", _field(
        _e("1f420", "1f41a", "1f419"), count=14, size=(0.06, 0.13), vy=(-0.02, 0.02),
        vx=(0.05, 0.14), sway=0.02, seed=12)),
    "bubbles": ("Bubbles", "Nature", _field(
        ["bubble"], count=26, size=(0.04, 0.13), vy=(-0.16, -0.07), vx=(-0.01, 0.01),
        sway=0.03, seed=13)),
    "fireflies": ("Fireflies", "Nature", _field(
        ["spark"], count=26, size=(0.02, 0.05), vy=(-0.02, 0.02), vx=(-0.02, 0.02),
        sway=0.05, twinkle=True, seed=14)),
    "hearts": ("Rising hearts", "Love", _field(
        _e("2764", "1f496", "1f495", "1f498"), count=30, size=(0.05, 0.12),
        vy=(-0.22, -0.09), sway=0.04, seed=15)),
    "heart-rain": ("Heart rain", "Love", _field(
        _e("2764", "1f49c", "1f499", "1f49a", "1f9e1", "1f49b"), count=30, size=(0.04, 0.09),
        vy=(0.1, 0.22), sway=0.03, seed=16)),
    "roses": ("Falling roses", "Love", _field(
        _e("1f339", "1f338", "2764"), count=22, size=(0.05, 0.1), vy=(0.07, 0.16),
        sway=0.04, spin=(-60, 60), seed=17)),
    "love-letters": ("Love letters", "Love", _field(
        _e("1f48c", "1f498", "1f496"), count=14, size=(0.07, 0.13), vy=(-0.12, -0.05),
        sway=0.05, seed=18)),
    "confetti": ("Confetti", "Party", _field(
        ["confetti"], count=110, size=(0.018, 0.04), vy=(0.1, 0.3), sway=0.03,
        vx=(-0.03, 0.03), seed=19)),
    "party": ("Party time", "Party", _field(
        _e("1f389", "1f38a", "1f388", "2728", "1f381"), count=26, size=(0.05, 0.11),
        vy=(0.07, 0.2), sway=0.04, spin=(-60, 60), seed=20)),
    "balloons": ("Rising balloons", "Party", _field(
        _e("1f388"), count=16, size=(0.1, 0.2), vy=(-0.16, -0.07), sway=0.04, seed=21)),
    "fireworks": ("Fireworks", "Party", lambda w, h: Fireworks(w, h)),
    "neon-fireworks": ("Neon fireworks", "Party", lambda w, h: Fireworks(
        w, h, interval=0.9, palette="neon",
        shapes=("star", "double_ring", "chrysanthemum", "ring"), sparks=48, seed=41)),
    "confetti-cannon": ("Confetti cannon", "Party", lambda w, h: ConfettiCannon(w, h)),
    "laser-beams": ("Laser beams", "Party", lambda w, h: LaserBeams(w, h, style="corners", palette="club")),
    "laser-fan": ("Club laser fan", "Party", lambda w, h: LaserBeams(w, h, style="fan", palette="rave")),
    "laser-strobe": ("Rave laser strobe", "Party", lambda w, h: LaserBeams(w, h, style="strobe", palette="rave")),
    "disco-lights": ("Disco light beams", "Party", lambda w, h: LaserBeams(w, h, style="disco", palette="disco")),
    "stage-spotlights": ("Stage spotlights", "Stage", lambda w, h: StageSpotlights(w, h)),
    "stage-pyro": ("Stage flame pyro", "Stage", lambda w, h: StagePyro(w, h)),
    "stage-fog": ("Club CO2 smoke", "Stage", lambda w, h: StageFog(w, h)),
    "bass-shockwave": ("Bass shockwave", "Stage", lambda w, h: BassShockwave(w, h)),
    "neon-stage-frame": ("Neon LED stage frame", "Stage", lambda w, h: NeonStageFrame(w, h)),
    "crowd-glowsticks": ("Crowd glowsticks", "Stage", lambda w, h: CrowdGlowsticks(w, h)),
    "stage-lightning": ("Stage electric arcs", "Stage", lambda w, h: StageLightning(w, h)),
    "party-streamers": ("Party foil streamers", "Party", lambda w, h: PartyStreamers(w, h)),
    "sparklers": ("Sparkle burst", "Party", _field(
        _e("2728", "1f31f", "2b50"), count=36, size=(0.03, 0.09), vy=(0, 0), vx=(0, 0),
        twinkle=True, seed=22)),
    "heart-fireworks": ("Heart fireworks", "Love", lambda w, h: Fireworks(
        w, h, interval=1.05, palette="romance",
        shapes=("heart", "ring", "chrysanthemum"), sparks=46, seed=42)),
    "sakura-gust": ("Sakura gust", "Nature", _field(
        ["petal", "petal", "spark"], count=58, size=(0.022, 0.055), vy=(0.07, 0.16),
        vx=(0.12, 0.24), sway=0.05, seed=43)),
    "stars": ("Twinkling stars", "Sparkle", _field(
        ["spark", "emoji:2b50"], count=40, size=(0.02, 0.07), vy=(0, 0), vx=(0, 0),
        twinkle=True, seed=23)),
    "shooting-stars": ("Shooting stars", "Sparkle", _field(
        ["streak"], count=8, size=(0.12, 0.2), vy=(0.5, 0.7), vx=(-0.5, -0.4),
        span=2.0, lean=True, seed=24)),
    "glitter": ("Glitter", "Sparkle", _field(
        ["spark", "dot"], count=70, size=(0.01, 0.035), vy=(0.02, 0.07), vx=(-0.02, 0.02),
        twinkle=True, seed=25)),
    "golden-bokeh": ("Golden bokeh", "Sparkle", _field(
        ["gold_bokeh", "spark"], count=32, size=(0.04, 0.11), vy=(-0.04, 0.02),
        vx=(-0.03, 0.03), sway=0.03, twinkle=True, alpha=0.88, seed=44)),
    "aurora-ribbons": ("Aurora ribbons", "Sparkle", lambda w, h: AuroraRibbons(w, h)),
    "magic": ("Magic dust", "Sparkle", _field(
        _e("2728", "1f4ab", "1f52e"), count=26, size=(0.04, 0.1), vy=(-0.1, -0.03),
        sway=0.05, twinkle=True, seed=26)),
    "embers": ("Fire embers", "Sparkle", lambda w, h: Embers(w, h)),
    "matrix": ("Matrix code", "Tech", lambda w, h: MatrixRain(w, h)),
    "neon-pulse-rings": ("Neon pulse rings", "Tech", lambda w, h: NeonPulseRings(w, h)),
    "laser-tunnel": ("Laser tunnel", "Tech", lambda w, h: LaserBeams(w, h, style="tunnel", palette="cyber")),
    "laser-grid": ("Cyber laser grid", "Tech", lambda w, h: LaserBeams(w, h, style="grid", palette="cyber")),
    "starfield-warp": ("Starfield warp", "Tech", lambda w, h: StarfieldWarp(w, h)),
    "xmas": ("Christmas magic", "Holiday", _field(
        _e("1f384", "2744", "1f381", "1f514", "2b50", "1f36c"), count=28, size=(0.05, 0.1),
        vy=(0.06, 0.16), sway=0.04, spin=(-40, 40), seed=27)),
    "santa": ("Santa's sleigh", "Holiday", _field(
        _e("1f385", "1f98c", "1f381"), count=6, size=(0.1, 0.17), vy=(-0.02, 0.0),
        vx=(0.14, 0.2), span=2.5, sway=0.01, seed=28)),
    "halloween": ("Halloween night", "Holiday", _field(
        _e("1f987", "1f47b", "1f383", "1f577", "1f480"), count=22, size=(0.06, 0.12),
        vy=(-0.05, 0.1), vx=(0.04, 0.12), sway=0.05, seed=29)),
    "bats": ("Bat swarm", "Holiday", _field(
        _e("1f987"), count=16, size=(0.05, 0.11), vy=(-0.05, 0.0), vx=(0.1, 0.22),
        sway=0.05, span=1.3, seed=30)),
    "ghosts": ("Floating ghosts", "Holiday", _field(
        _e("1f47b"), count=10, size=(0.08, 0.15), vy=(-0.07, -0.02), sway=0.07,
        alpha=0.85, seed=31)),
    "new-year": ("New Year", "Holiday", _field(
        _e("1f389", "1f942", "1f386", "1f387", "1f37e"), count=24, size=(0.06, 0.12),
        vy=(0.08, 0.2), sway=0.04, spin=(-50, 50), seed=32)),
    "new-year-fireworks": ("New Year fireworks", "Holiday", lambda w, h: Fireworks(
        w, h, interval=0.72, palette="new_year",
        shapes=("chrysanthemum", "double_ring", "star", "willow", "palm"),
        sparks=54, grand_finale=True, seed=45)),
    "gold-fireworks": ("Gold willow fireworks", "Holiday", lambda w, h: Fireworks(
        w, h, interval=0.92, palette="gold",
        shapes=("willow", "palm", "double_ring", "chrysanthemum"),
        sparks=50, grand_finale=True, seed=46)),
    "champagne-fizz": ("Champagne fizz", "Holiday", _field(
        ["gold_bubble", "gold_bubble", "bubble", "spark"], count=56, size=(0.014, 0.046),
        vy=(-0.26, -0.10), vx=(-0.015, 0.015), sway=0.025, twinkle=True, seed=47)),
    "space": ("Space trip", "Fun", _field(
        _e("1f680", "1f6f8", "1f47d", "2b50", "1f319"), count=14, size=(0.06, 0.13),
        vy=(0.02, 0.08), vx=(-0.08, 0.08), sway=0.03, spin=(-30, 30), seed=33)),
    "emoji-pizza": ("Pizza party", "Fun", _field(
        _e("1f355", "1f354", "1f35f", "1f366", "1f369", "1f36a"), count=24, size=(0.06, 0.12),
        vy=(0.1, 0.22), sway=0.03, spin=(-70, 70), seed=34)),
    "money": ("Money rain", "Fun", _field(
        _e("1f4b0", "1f48e", "1f4af"), count=26, size=(0.05, 0.1), vy=(0.14, 0.3),
        sway=0.03, spin=(-60, 60), seed=35)),
    "music": ("Music notes", "Fun", _field(
        _e("1f3b5", "1f3b6", "1f3a4", "1f3b8"), count=18, size=(0.06, 0.12),
        vy=(-0.18, -0.07), sway=0.05, spin=(-20, 20), seed=36)),
    "fire": ("Fire & flames", "Fun", _field(
        _e("1f525"), count=24, size=(0.05, 0.12), vy=(-0.14, -0.06), sway=0.03,
        twinkle=True, seed=37)),
    "animals": ("Animal parade", "Fun", _field(
        _e("1f431", "1f436", "1f430", "1f43c", "1f98a", "1f438"), count=16, size=(0.07, 0.13),
        vy=(-0.02, 0.02), vx=(0.04, 0.1), sway=0.03, seed=38)),
    "dinos": ("Dino stampede", "Fun", _field(
        _e("1f995", "1f432", "1f43e"), count=10, size=(0.08, 0.15), vy=(0.0, 0.01),
        vx=(0.08, 0.16), sway=0.01, seed=39)),
}

GROUPS: tuple[str, ...] = tuple(dict.fromkeys(item[1] for item in PRESETS.values()))


def make(source: str, width: int, height: int):
    """A generator for preset ``source`` (``emoji:<code>`` falls any emoji)."""
    width, height = internal_size(width, height)
    key = (source or "").strip()
    if key in PRESETS:
        return PRESETS[key][2](width, height), (width, height)
    if key.startswith("emoji:") and emoji.load(key[6:]) is not None:
        field = ParticleField(width, height, [key], count=34, size=(0.05, 0.11),
                              vy=(0.08, 0.2), sway=0.04, spin=(-60, 60), seed=40)
        return field, (width, height)
    return PRESETS["confetti"][2](width, height), (width, height)


def label_for(source: str) -> str:
    key = (source or "").strip()
    if key in PRESETS:
        return PRESETS[key][0]
    if key.startswith("emoji:"):
        for code, name, _cat, _words in emoji.CATALOGUE:
            if code == key[6:]:
                return f"{name} rain"
    return "Particles"


class Switcher:
    """Wraps the running generator so the animation can change without a rebuild.

    The canvas keeps one ``appsrc`` at a fixed size; picking another animation
    only replaces the generator behind it (an atomic reference swap).
    """

    def __init__(self, generator, width: int, height: int) -> None:
        self.generator = generator
        self.width, self.height = width, height
        self._audio_levels: dict[str, tuple[float, float]] = {}

    def frame(self, t: float):
        return self.generator.frame(t)

    def set_audio_level(self, channel: str, peak_db: float, rms_db: float) -> None:
        self._audio_levels[channel] = (float(peak_db), float(rms_db))
        gen = self.generator
        if hasattr(gen, "set_audio_level"):
            gen.set_audio_level(channel, peak_db, rms_db)

    def set_source(self, source: str) -> None:
        gen, _size = make(source, self.width, self.height)
        if hasattr(gen, "set_audio_level"):
            for ch, (pk, rms) in list(self._audio_levels.items()):
                gen.set_audio_level(ch, pk, rms)
        self.generator = gen
