"""Studio Karaoke Mode — LRC/Enhanced-LRC/SRT lyric parser and 30 fps canvas teleprompter.

Supports standard ``.lrc`` files, word-synced Enhanced LRC (``<mm:ss.xx>word``),
``.srt`` subtitles, and plain ``.txt`` lyrics, plus automatic sidecar discovery
next to any playing audio file and a built-in Demo Sing-Along preview.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import re
import threading
import time
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from . import overlay

LYRICS_FILE_FILTER = "Lyrics (*.lrc *.srt *.txt);;All files (*)"

KARAOKE_THEMES: dict[str, dict[str, Any]] = {
    "neon": {
        "label": "Neon Stage",
        "bg": (10, 12, 24, 198),
        "border": (56, 189, 248, 200),
        "sung": (56, 234, 248, 255),
        "sung_glow": (236, 72, 153, 180),
        "unsung": (226, 232, 240, 215),
        "muted": (148, 163, 184, 165),
        "accent": (236, 72, 153, 255),
    },
    "gold": {
        "label": "Gold Concert",
        "bg": (18, 14, 10, 205),
        "border": (245, 158, 11, 210),
        "sung": (253, 224, 71, 255),
        "sung_glow": (245, 158, 11, 180),
        "unsung": (245, 245, 244, 215),
        "muted": (168, 162, 158, 165),
        "accent": (245, 158, 11, 255),
    },
    "ktv": {
        "label": "Classic KTV",
        "bg": (8, 18, 44, 210),
        "border": (59, 130, 246, 220),
        "sung": (250, 204, 21, 255),
        "sung_glow": (37, 99, 235, 190),
        "unsung": (255, 255, 255, 235),
        "muted": (147, 197, 253, 180),
        "accent": (59, 130, 246, 255),
    },
    "glass": {
        "label": "Clean Glass",
        "bg": (12, 16, 22, 182),
        "border": (148, 163, 184, 120),
        "sung": (94, 234, 212, 255),
        "sung_glow": (20, 184, 166, 150),
        "unsung": (241, 245, 249, 225),
        "muted": (148, 163, 184, 165),
        "accent": (94, 234, 212, 255),
    },
}

_LRC_TIME_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_LRC_WORD_RE = re.compile(r"<(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?>([^<]*)")
_LRC_META_RE = re.compile(r"^\[([a-zA-Z]+):(.*)\]$")
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _frac_to_seconds(frac: str | None) -> float:
    if not frac:
        return 0.0
    if len(frac) == 1:
        return int(frac) * 0.1
    if len(frac) == 2:
        return int(frac) * 0.01
    return int(frac[:3]) * 0.001


@dataclass(frozen=True)
class LyricWord:
    start_s: float
    text: str


@dataclass
class LyricLine:
    start_s: float
    text: str
    end_s: float = 0.0
    words: tuple[LyricWord, ...] = ()


@dataclass
class LyricTrack:
    lines: list[LyricLine] = field(default_factory=list)
    title: str = ""
    artist: str = ""
    offset_s: float = 0.0
    source_path: str = ""

    def finalize_ends(self, default_span: float = 4.5) -> None:
        self.lines.sort(key=lambda item: item.start_s)
        for idx, line in enumerate(self.lines):
            if line.end_s > line.start_s:
                continue
            if idx + 1 < len(self.lines):
                nxt = self.lines[idx + 1].start_s
                line.end_s = max(line.start_s + 0.4, min(nxt, line.start_s + 8.0))
            else:
                line.end_s = line.start_s + default_span

    def state_at(
        self,
        pos_s: float,
        *,
        extra_offset_s: float = 0.0,
    ) -> tuple[LyricLine | None, LyricLine | None, LyricLine | None, float, float]:
        """Return ``(prev_line, active_line, next_line, progress_0_1, countdown_s)``."""
        if not self.lines:
            return None, None, None, 0.0, 0.0
        t = float(pos_s) + float(self.offset_s) + float(extra_offset_s)

        # Before the first lyric line -> show intro countdown
        first = self.lines[0]
        if t < first.start_s:
            gap = first.start_s - t
            countdown = gap if gap <= 3.5 else 0.0
            return None, None, first, 0.0, countdown

        active_idx = 0
        for idx, line in enumerate(self.lines):
            if line.start_s <= t:
                active_idx = idx
            else:
                break

        cur = self.lines[active_idx]
        prev_line = self.lines[active_idx - 1] if active_idx > 0 else None
        next_line = self.lines[active_idx + 1] if active_idx + 1 < len(self.lines) else None

        # Check if we're in an instrumental break past cur.end_s before next_line
        if next_line is not None and t > cur.end_s + 0.6 and next_line.start_s - t > 0.0:
            gap = next_line.start_s - t
            countdown = gap if gap <= 3.5 else 0.0
            return cur, None, next_line, 1.0, countdown

        # Word-level interpolation for Enhanced LRC, else smooth linear fill across line
        if cur.words:
            total_chars = max(1, sum(len(w.text) for w in cur.words))
            sung_chars = 0.0
            for wi, w in enumerate(cur.words):
                w_end = cur.words[wi + 1].start_s if wi + 1 < len(cur.words) else max(cur.end_s, w.start_s + 0.4)
                if t >= w_end:
                    sung_chars += len(w.text)
                elif t > w.start_s:
                    frac = (t - w.start_s) / max(0.05, w_end - w.start_s)
                    sung_chars += len(w.text) * max(0.0, min(1.0, frac))
                    break
                else:
                    break
            progress = max(0.0, min(1.0, sung_chars / float(total_chars)))
        else:
            span = max(0.25, cur.end_s - cur.start_s)
            progress = max(0.0, min(1.0, (t - cur.start_s) / span))

        return prev_line, cur, next_line, progress, 0.0


def parse_lrc(text: str, *, source_path: str = "") -> LyricTrack:
    """Parse standard and word-synced Enhanced LRC lyrics."""
    track = LyricTrack(source_path=str(source_path or ""))
    break_times: list[float] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        timestamps = list(_LRC_TIME_RE.finditer(line))
        if not timestamps:
            meta = _LRC_META_RE.match(line)
            if meta:
                tag = meta.group(1).strip().lower()
                val = meta.group(2).strip()
                if tag == "ti":
                    track.title = val
                elif tag == "ar":
                    track.artist = val
                elif tag == "offset":
                    try:
                        # Standard LRC offset is in milliseconds (+ shifts earlier)
                        track.offset_s = float(val) / 1000.0
                    except ValueError:
                        pass
            continue

        body = _LRC_TIME_RE.sub("", line).strip()
        words: list[LyricWord] = []
        word_matches = list(_LRC_WORD_RE.finditer(body))
        if word_matches:
            plain_parts: list[str] = []
            for wm in word_matches:
                ws = int(wm.group(1)) * 60.0 + int(wm.group(2)) + _frac_to_seconds(wm.group(3))
                wtxt = wm.group(4)
                if wtxt:
                    words.append(LyricWord(start_s=ws, text=wtxt))
                    plain_parts.append(wtxt)
            clean_text = "".join(plain_parts).strip()
        else:
            clean_text = body

        if not clean_text:
            for tm in timestamps:
                ts = int(tm.group(1)) * 60.0 + int(tm.group(2)) + _frac_to_seconds(tm.group(3))
                break_times.append(ts)
            continue
        for tm in timestamps:
            ts = int(tm.group(1)) * 60.0 + int(tm.group(2)) + _frac_to_seconds(tm.group(3))
            track.lines.append(LyricLine(
                start_s=ts,
                text=clean_text,
                words=tuple(words) if len(timestamps) == 1 else (),
            ))
    track.lines.sort(key=lambda item: item.start_s)
    if break_times and track.lines:
        break_times.sort()
        for idx, line in enumerate(track.lines):
            nxt_start = track.lines[idx + 1].start_s if idx + 1 < len(track.lines) else float("inf")
            for bt in break_times:
                if line.start_s + 0.15 < bt < nxt_start:
                    line.end_s = bt
                    break
    track.finalize_ends()
    return track


def parse_srt(text: str, *, source_path: str = "") -> LyricTrack:
    """Parse SubRip (.srt) timed lyrics."""
    track = LyricTrack(source_path=str(source_path or ""))
    blocks = re.split(r"\r?\n\s*\r?\n", (text or "").strip())
    for block in blocks:
        rows = [r.strip() for r in block.splitlines() if r.strip()]
        if not rows:
            continue
        tm = None
        text_start = 0
        for idx, row in enumerate(rows):
            match = _SRT_TIME_RE.search(row)
            if match:
                tm = match
                text_start = idx + 1
                break
        if tm is None or text_start >= len(rows):
            continue
        start_s = (
            int(tm.group(1)) * 3600.0
            + int(tm.group(2)) * 60.0
            + int(tm.group(3))
            + _frac_to_seconds(tm.group(4))
        )
        end_s = (
            int(tm.group(5)) * 3600.0
            + int(tm.group(6)) * 60.0
            + int(tm.group(7))
            + _frac_to_seconds(tm.group(8))
        )
        body = " ".join(rows[text_start:])
        body = _HTML_TAG_RE.sub("", body).strip()
        if body:
            track.lines.append(LyricLine(start_s=start_s, end_s=max(start_s + 0.3, end_s), text=body))
    track.finalize_ends()
    return track


def parse_plain(text: str, *, duration_s: float = 180.0, source_path: str = "") -> LyricTrack:
    """Distribute plain-text lyric lines evenly across ``duration_s``."""
    track = LyricTrack(source_path=str(source_path or ""))
    rows = [r.strip() for r in (text or "").splitlines() if r.strip()]
    if not rows:
        return track
    dur = max(12.0, float(duration_s or 180.0))
    intro = min(3.0, dur * 0.05)
    usable = max(6.0, dur - intro - 2.0)
    step = usable / float(len(rows))
    for idx, row in enumerate(rows):
        s = intro + idx * step
        track.lines.append(LyricLine(start_s=s, end_s=s + step * 0.92, text=row))
    track.finalize_ends()
    return track


def load_lyrics_file(path: str | Path, *, duration_s: float = 180.0) -> LyricTrack:
    resolved = Path(path).expanduser()
    if not resolved.is_file():
        raise FileNotFoundError(f"lyrics file not found: {resolved}")
    if resolved.stat().st_size > 2 * 1024 * 1024:
        raise ValueError(f"lyrics file too large (>2 MiB): {resolved.name}")
    try:
        raw = resolved.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raw = resolved.read_text(encoding="latin-1", errors="replace")
    suffix = resolved.suffix.lower()
    if suffix == ".lrc" or _LRC_TIME_RE.search(raw):
        return parse_lrc(raw, source_path=str(resolved))
    if suffix == ".srt" or _SRT_TIME_RE.search(raw):
        return parse_srt(raw, source_path=str(resolved))
    return parse_plain(raw, duration_s=duration_s, source_path=str(resolved))


def find_sidecar_lyrics(audio_path: str | Path) -> Path | None:
    """Locate ``<song>.lrc``, ``<song>.srt``, or ``<song>.txt`` beside ``audio_path``."""
    text = str(audio_path or "").strip()
    if not text or text.lower().startswith(("http://", "https://")):
        return None
    p = Path(text).expanduser()
    for ext in (".lrc", ".srt", ".txt"):
        candidate = p.with_suffix(ext)
        if candidate.is_file():
            return candidate
    return None


def format_lrc_timestamp(seconds: float) -> str:
    """Format seconds as ``[mm:ss.xx]`` without ever rolling over to ``:60.00``."""
    total_cs = int(round(max(0.0, float(seconds)) * 100.0))
    mins, rem_cs = divmod(total_cs, 6000)
    secs, cs = divmod(rem_cs, 100)
    return f"[{mins:02d}:{secs:02d}.{cs:02d}]"


def dump_lrc(lines: list[LyricLine], *, title: str = "", artist: str = "") -> str:
    """Serialize timed lyric lines into standard ``.lrc`` format."""
    out: list[str] = []
    if title.strip():
        out.append(f"[ti:{title.strip()}]")
    if artist.strip():
        out.append(f"[ar:{artist.strip()}]")
    for line in sorted(lines, key=lambda item: item.start_s):
        out.append(f"{format_lrc_timestamp(line.start_s)} {line.text.strip()}")
    return "\n".join(out) + ("\n" if out else "")


def demo_lyrics() -> LyricTrack:
    """Built-in upbeat 24-second looping sing-along preview lyrics."""
    sample = """
[ti:AnyCam Studio Karaoke Demo]
[ar:Live Stage Preview]
[00:02.50] <00:02.50>Turn <00:03.00>up <00:03.40>the <00:03.75>lights, <00:04.40>step <00:04.85>to <00:05.20>the <00:05.55>mic
[00:06.50] <00:06.50>Sing <00:07.10>every <00:07.65>word <00:08.25>live <00:08.75>on <00:09.15>the <00:09.55>stream <00:10.05>tonight
[00:11.20] <00:11.20>Drop <00:11.75>out <00:12.15>the <00:12.50>vocals, <00:13.30>shift <00:13.80>up <00:14.20>the <00:14.60>key
[00:15.60] <00:15.60>Studio <00:16.40>reverb <00:17.20>sounding <00:18.00>wild <00:18.60>and <00:19.10>free
[00:20.20] <00:20.20>Load <00:20.70>any <00:21.15>song <00:21.70>or <00:22.10>LRC <00:22.80>to <00:23.20>sing!
""".strip()
    track = parse_lrc(sample, source_path="demo")
    return track


# ---------------------------------------------------------------------------
# 30 fps Broadcast Karaoke Teleprompter Widget (kind="karaoke")
# ---------------------------------------------------------------------------

class KaraokeWidget:
    """Synchronized on-canvas Karaoke teleprompter with glowing left-to-right fill sweep."""

    label = "Karaoke Lyrics"

    def __init__(
        self,
        width: int,
        height: int,
        data: dict[str, Any] | None = None,
        color: str = "#ffffff",
        background: str = "#0a0c18c6",
    ) -> None:
        self._lock = threading.Lock()
        self.width = max(120, int(width))
        self.height = max(48, int(height))
        self._color = color
        self._background = background
        self._theme = "neon"
        self._offset_s = 0.0
        self._key_st = 0
        self._vocal_cut = 0.0
        self._tempo = 1.0
        self._demo_mode = False
        self._demo_started = time.monotonic()

        # Live MusicPlayer anchor for silky 30 fps sweep interpolation
        self._track_path = ""
        self._track_title = ""
        self._track_artist = ""
        self._playing = False
        self._anchor_pos = 0.0
        self._anchor_time = time.monotonic()
        self._dur_s = 0.0
        self._explicit_lyrics_path = ""
        self._loaded_source: Any = ""
        self._lyrics: LyricTrack = LyricTrack()
        self._apply_data(data or {})

    def _apply_data(self, data: dict[str, Any]) -> None:
        th = str(data.get("theme") or "neon").strip().lower()
        self._theme = th if th in KARAOKE_THEMES else "neon"
        try:
            self._offset_s = max(-5.0, min(5.0, float(data.get("offset_s", 0.0))))
        except (TypeError, ValueError):
            self._offset_s = 0.0
        self._demo_mode = bool(data.get("demo_mode", False))
        if self._demo_mode:
            self._lyrics = demo_lyrics()
            self._loaded_source = "demo"
            self._demo_started = time.monotonic()
        elif data.get("lyrics_text"):
            self._lyrics = parse_lrc(str(data["lyrics_text"]), source_path="inline")
            if not self._lyrics.lines:
                self._lyrics = parse_plain(str(data["lyrics_text"]), source_path="inline")
            self._loaded_source = "inline"
        elif data.get("lyrics_file"):
            self._explicit_lyrics_path = str(data["lyrics_file"]).strip()
            self._reload_lyrics_locked()

    def reconfigure(self, data: dict[str, Any], color: str, background: str) -> None:
        with self._lock:
            self._color = color
            self._background = background
            self._apply_data(data or {})

    def _reload_lyrics_locked(self) -> None:
        if self._demo_mode:
            self._lyrics = demo_lyrics()
            self._loaded_source = "demo"
            return
        target: Path | None = None
        if self._explicit_lyrics_path:
            cand = Path(self._explicit_lyrics_path).expanduser()
            if cand.is_file():
                target = cand
        if target is None and self._track_path:
            target = find_sidecar_lyrics(self._track_path)
        if target is not None:
            try:
                st = target.stat()
                key: Any = (str(target), st.st_mtime_ns, st.st_size)
            except OSError:
                key = str(target)
        else:
            key = ""
        if key == self._loaded_source:
            return
        self._loaded_source = key
        if target is None:
            self._lyrics = LyricTrack()
            return
        try:
            self._lyrics = load_lyrics_file(target, duration_s=self._dur_s or 180.0)
        except Exception:  # noqa: BLE001
            self._lyrics = LyricTrack()

    def set_karaoke_state(
        self,
        *,
        pos_s: float = 0.0,
        dur_s: float = 0.0,
        title: str = "",
        artist: str = "",
        path: str = "",
        playing: bool = False,
        key_semitones: int = 0,
        vocal_cut: float = 0.0,
        tempo: float = 1.0,
        offset_s: float = 0.0,
        theme: str = "neon",
        lyrics_file: str = "",
        demo_mode: bool = False,
        lyrics_track: LyricTrack | None = None,
    ) -> None:
        """Push live MusicPlayer position & Karaoke settings with zero canvas rebuild."""
        with self._lock:
            p = float(pos_s)
            d = float(dur_s)
            v = float(vocal_cut)
            tp = float(tempo)
            off = float(offset_s)
            self._anchor_pos = max(0.0, p) if math.isfinite(p) else 0.0
            self._anchor_time = time.monotonic()
            self._dur_s = max(0.0, d) if math.isfinite(d) else 0.0
            self._track_title = (title or "").strip()
            self._track_artist = (artist or "").strip()
            self._playing = bool(playing)
            self._key_st = int(key_semitones)
            self._vocal_cut = max(0.0, min(1.0, v)) if math.isfinite(v) else 0.0
            self._tempo = max(0.75, min(1.25, tp)) if math.isfinite(tp) else 1.0
            self._offset_s = max(-5.0, min(5.0, off)) if math.isfinite(off) else 0.0
            th = (theme or "neon").strip().lower()
            self._theme = th if th in KARAOKE_THEMES else "neon"
            was_demo = self._demo_mode
            self._demo_mode = bool(demo_mode)
            if self._demo_mode and not was_demo:
                self._demo_started = time.monotonic()
            if lyrics_track is not None:
                self._lyrics = lyrics_track
                self._loaded_source = lyrics_track.source_path or "memory"
            else:
                self._track_path = path
                self._explicit_lyrics_path = (lyrics_file or "").strip()
                self._reload_lyrics_locked()

    @staticmethod
    def _fit_font_and_text(
        draw: ImageDraw.ImageDraw,
        text: str,
        base_px: int,
        max_w: int,
        *,
        min_px: int = 9,
    ) -> tuple[Any, str, tuple[int, int, int, int]]:
        """Shrink font and ellipsize ``text`` only if needed so it fits cleanly inside ``max_w``."""
        limit = max(32, int(max_w))
        font = overlay._load_font(base_px)
        bb = draw.textbbox((0, 0), text, font=font)
        tw = max(1, bb[2] - bb[0])
        if tw <= limit:
            return font, text, bb
        shrunk = max(min_px, int(round(base_px * (limit / float(tw)))))
        font = overlay._load_font(shrunk)
        bb = draw.textbbox((0, 0), text, font=font)
        tw = max(1, bb[2] - bb[0])
        if tw <= limit:
            return font, text, bb
        # Still slightly wide at minimum font -> ellipsize smoothly
        trimmed = text
        while len(trimmed) > 4:
            trimmed = trimmed[:-2].rstrip()
            cand = trimmed + "…"
            bb = draw.textbbox((0, 0), cand, font=font)
            if (bb[2] - bb[0]) <= limit:
                return font, cand, bb
        return font, trimmed, bb

    def _draw_centered_text(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        text: str,
        y: int,
        base_px: int,
        max_w: int,
        fill: tuple[int, int, int, int],
        *,
        shadow: bool = True,
        min_px: int = 9,
    ) -> tuple[int, int, int, int]:
        font, fitted, bbox = self._fit_font_and_text(draw, text, base_px, max_w, min_px=min_px)
        tw = max(1, bbox[2] - bbox[0])
        th = max(1, bbox[3] - bbox[1])
        x = (self.width - tw) // 2 - bbox[0]
        if shadow:
            draw.text((x + 2, y + 2), fitted, font=font, fill=(0, 0, 0, 210))
        draw.text((x, y), fitted, font=font, fill=fill)
        return (self.width - tw) // 2, y, tw, th

    def frame(self, t: float) -> np.ndarray:
        with self._lock:
            theme = KARAOKE_THEMES.get(self._theme, KARAOKE_THEMES["neon"])
            demo = self._demo_mode
            if demo:
                pos = (time.monotonic() - self._demo_started) % 25.0
                dur = 25.0
                lyrics = self._lyrics if self._lyrics.lines else demo_lyrics()
                title = lyrics.title or "AnyCam Karaoke Demo"
            else:
                elapsed = (time.monotonic() - self._anchor_time) * self._tempo if self._playing else 0.0
                pos = self._anchor_pos + max(0.0, min(1.5, elapsed))
                dur = self._dur_s
                lyrics = self._lyrics
                title = self._track_title or lyrics.title
            offset_s = self._offset_s
            key_st = self._key_st
            vocal_cut = self._vocal_cut

        w, h = self.width, self.height
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Frosted rounded stage container
        pad = max(4, min(12, h // 18))
        radius = max(10, min(22, h // 8))
        draw.rounded_rectangle(
            [pad, pad, w - pad - 1, h - pad - 1],
            radius=radius,
            fill=theme["bg"],
            outline=theme["border"],
            width=max(2, h // 72),
        )

        # Compact top status strip (Song title + KEY / VOCAL CUT badges, collision-safe on portrait)
        header_px = max(10, int(round(min(h * 0.095, w * 0.038))))
        badges: list[str] = []
        if vocal_cut > 0.05:
            badges.append(f"VOCAL -{int(round(vocal_cut * 100))}%")
        if key_st != 0:
            badges.append(f"KEY {key_st:+d}")
        if demo:
            badges.append("DEMO")
        top_y = pad + max(6, h // 24)
        inner_left = pad + 14
        inner_right = w - pad - 14
        badge_w = 0
        if badges:
            badge_str = " · ".join(badges)
            b_font, b_text, bb = self._fit_font_and_text(
                draw, badge_str, header_px, max(40, int((inner_right - inner_left) * 0.55)), min_px=8
            )
            badge_w = max(0, bb[2] - bb[0])
            draw.text((inner_right - badge_w, top_y), b_text, font=b_font, fill=theme["accent"])
        if title:
            avail_title = (inner_right - inner_left) - (badge_w + 10 if badge_w > 0 else 0)
            if avail_title > 36:
                t_font, t_text, _tb = self._fit_font_and_text(
                    draw, f"♪ {title[:48]}", header_px, avail_title, min_px=8
                )
                draw.text((inner_left, top_y), t_text, font=t_font, fill=theme["muted"])

        # Lyric lines area
        prev_line, cur_line, next_line, progress, countdown_s = lyrics.state_at(pos, extra_offset_s=offset_s)
        main_px = max(14, int(round(min(h * 0.21, w * 0.085))))
        sub_px = max(10, int(round(min(h * 0.135, w * 0.055))))
        max_line_w = max(40, w - (pad + 16) * 2)

        if not lyrics.lines:
            hint = "♪ Load a .lrc / .srt file or click Demo in Music → Karaoke"
            self._draw_centered_text(
                img, draw, hint, int(h * 0.42), sub_px, max_line_w, theme["unsung"], min_px=9
            )
        else:
            # Countdown pips during instrumental breaks / intro
            if countdown_s > 0.0:
                pips = max(1, min(3, int(math.ceil(countdown_s))))
                dot_r = max(4, min(h // 28, w // 40))
                cy = int(h * 0.34)
                for idx in range(3):
                    cx = w // 2 + (idx - 1) * (dot_r * 4)
                    lit = idx < pips
                    col = theme["accent"] if lit else theme["muted"]
                    draw.ellipse([cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r], fill=col)

            # Previous line (dimmed top)
            if prev_line is not None and countdown_s <= 0.0:
                self._draw_centered_text(
                    img, draw, prev_line.text[:68], int(h * 0.22), sub_px, max_line_w,
                    theme["muted"], shadow=False, min_px=9,
                )

            # Active current line with smooth left-to-right glowing karaoke fill sweep
            if cur_line is not None:
                text = cur_line.text[:72]
                fit_font, fitted_text, bb = self._fit_font_and_text(
                    draw, text, main_px, max(40, w - (pad + 20) * 2), min_px=8
                )
                tw = max(1, bb[2] - bb[0])
                th = max(1, bb[3] - bb[1])
                y_main = int(h * 0.45) - th // 2
                tx = (w - tw) // 2 - bb[0]

                # 1) Un-sung base text with crisp drop shadow
                draw.text((tx + 2, y_main + 2), fitted_text, font=fit_font, fill=(0, 0, 0, 225))
                draw.text((tx, y_main), fitted_text, font=fit_font, fill=theme["unsung"])

                # 2) Sung text clipped smoothly at sweep_x (guarded for narrow boxes)
                sweep_w = int(round(tw * max(0.0, min(1.0, progress))))
                if sweep_w > 0:
                    left_edge = max(0, (w - tw) // 2 - 4)
                    clip_right = min(w, (w - tw) // 2 + sweep_w)
                    if clip_right > left_edge:
                        sung_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                        sd = ImageDraw.Draw(sung_layer)
                        sd.text((tx + 1, y_main + 1), fitted_text, font=fit_font, fill=theme["sung_glow"])
                        sd.text((tx, y_main), fitted_text, font=fit_font, fill=theme["sung"])
                        cropped = sung_layer.crop((left_edge, 0, clip_right, h))
                        img.alpha_composite(cropped, (left_edge, 0))

            # Upcoming next line preview (bottom)
            if next_line is not None:
                self._draw_centered_text(
                    img, draw, next_line.text[:68], int(h * 0.70), sub_px, max_line_w,
                    theme["unsung"] if cur_line is None else theme["muted"], min_px=9,
                )

        # Subtle bottom song progress bar
        if dur > 0.1:
            bar_y = h - pad - max(5, h // 32)
            bar_x0 = pad + 14
            bar_x1 = w - pad - 14
            bar_h = max(3, h // 48)
            frac = max(0.0, min(1.0, pos / dur))
            draw.rounded_rectangle([bar_x0, bar_y, bar_x1, bar_y + bar_h], radius=2, fill=(76, 84, 108, 215))
            fill_x = bar_x0 + int(round((bar_x1 - bar_x0) * frac))
            if fill_x > bar_x0:
                draw.rounded_rectangle([bar_x0, bar_y, fill_x, bar_y + bar_h], radius=2, fill=theme["sung"])

        return np.ascontiguousarray(np.asarray(img, dtype=np.uint8))


__all__ = [
    "KARAOKE_THEMES",
    "LYRICS_FILE_FILTER",
    "KaraokeWidget",
    "LyricLine",
    "LyricTrack",
    "LyricWord",
    "demo_lyrics",
    "dump_lrc",
    "find_sidecar_lyrics",
    "format_lrc_timestamp",
    "load_lyrics_file",
    "parse_lrc",
    "parse_plain",
    "parse_srt",
]
