"""Studio Soundboard — procedural SFX synthesizers, custom audio decoder, and polyphonic player.

All 12 built-in sound effects are generated in pure NumPy (48 kHz F32LE stereo)
and cached in memory on first use — zero external audio binaries and zero paid
dependencies. Custom user audio clips (WAV/MP3/OGG/OPUS/FLAC/M4A/etc.) are
decoded once via an isolated one-shot GStreamer pipeline into a bounded 64 MB
LRU cache (capped at 30 s per clip) for instant low-latency pad playback.

``SoundboardPlayer`` mixes up to 16 simultaneous overlapping voices with smooth
``tanh`` soft-limiting and pushes audio into a dedicated ``interaudiosink``
channel consumed by ``AnyCamEngine._content_mixer`` (plus an optional
feedback-guarded local speaker monitor). When idle, the feeder thread sleeps on
a ``threading.Event`` for 0% idle CPU.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
from pathlib import Path
import threading
import time
import uuid
import wave

import gi
import numpy as np

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from . import config  # noqa: E402
from .engine import audio_helpers  # noqa: E402
from .model import SoundboardPad, default_soundboard_pads  # noqa: E402

Gst.init(None)

SAMPLE_RATE: int = 48_000
CHANNELS: int = 2
BLOCK_FRAMES: int = 960          # 20 ms at 48 kHz
MAX_VOICES: int = 16
MAX_CLIP_SECONDS: float = 30.0
MAX_CLIP_FRAMES: int = int(SAMPLE_RATE * MAX_CLIP_SECONDS)
CACHE_MAX_BYTES: int = 64 * 1024 * 1024  # 64 MB LRU cap for custom clips
IDLE_TAIL_BLOCKS: int = 250      # ~5.0 s silence tail to prevent cold-start attack clipping

AUDIO_FILE_FILTER = (
    "Audio (*.wav *.mp3 *.ogg *.oga *.opus *.flac *.m4a *.aac *.webm *.mka "
    "*.wma *.aiff *.aif)"
)

BUILTIN_SOUND_LABELS: tuple[tuple[str, str], ...] = (
    ("airhorn", "Airhorn"),
    ("applause", "Applause"),
    ("victory", "Victory Fanfare"),
    ("rimshot", "Ba-Dum-Tss"),
    ("sad_trombone", "Sad Trombone"),
    ("vine_boom", "Vine Boom"),
    ("laugh_pop", "Laugh Pop"),
    ("record_scratch", "Record Scratch"),
    ("laser_zap", "Laser Zap"),
    ("level_up", "Level Up"),
    ("studio_ding", "Studio Ding"),
    ("drama_sting", "Drama Sting"),
)
BUILTIN_SOUND_KEYS: frozenset[str] = frozenset(key for key, _ in BUILTIN_SOUND_LABELS)


def interaudio_available() -> bool:
    return (Gst.ElementFactory.find("interaudiosink") is not None
            and Gst.ElementFactory.find("interaudiosrc") is not None)


# ---------------------------------------------------------------------------
# Procedural 48 kHz Stereo SFX Synthesizers (pure NumPy, deterministic seeds)
# ---------------------------------------------------------------------------

def _time_axis(duration_s: float) -> np.ndarray:
    n = max(1, int(round(duration_s * SAMPLE_RATE)))
    return np.arange(n, dtype=np.float64) / float(SAMPLE_RATE)


def _adsr(n: int, attack_s: float, decay_s: float, sustain: float, release_s: float) -> np.ndarray:
    env = np.empty(n, dtype=np.float64)
    a = min(n, max(1, int(attack_s * SAMPLE_RATE)))
    d = min(n - a, max(0, int(decay_s * SAMPLE_RATE)))
    r = min(n - a - d, max(1, int(release_s * SAMPLE_RATE)))
    s = max(0, n - a - d - r)
    idx = 0
    env[idx:idx + a] = np.linspace(0.0, 1.0, a, endpoint=False)
    idx += a
    if d > 0:
        env[idx:idx + d] = np.linspace(1.0, sustain, d, endpoint=False)
        idx += d
    if s > 0:
        env[idx:idx + s] = sustain
        idx += s
    if r > 0:
        start_val = sustain if (d > 0 or s > 0) else 1.0
        env[idx:idx + r] = np.linspace(start_val, 0.0, r, endpoint=True)
        idx += r
    if idx < n:
        env[idx:] = 0.0
    return env


def _soft_band_saw(phase: np.ndarray, harmonics: int = 8) -> np.ndarray:
    """Band-limited sawtooth wave (warm brass timbre, zero harsh aliasing)."""
    out = np.zeros_like(phase)
    for k in range(1, harmonics + 1):
        out += ((-1.0) ** (k + 1)) * np.sin(k * phase) / float(k)
    return out * (2.0 / math.pi)


def _normalize_stereo(left: np.ndarray, right: np.ndarray, peak_target: float = 0.88) -> np.ndarray:
    stereo = np.stack([left, right], axis=1).astype(np.float32, copy=False)
    # Apply 2 ms fade-in and 5 ms fade-out to guarantee click-free edges.
    n = stereo.shape[0]
    fi = min(n // 4, max(1, int(0.002 * SAMPLE_RATE)))
    fo = min(n // 4, max(1, int(0.005 * SAMPLE_RATE)))
    if fi > 1:
        stereo[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)[:, None]
    if fo > 1:
        stereo[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)[:, None]
    peak = float(np.max(np.abs(stereo))) if n > 0 else 0.0
    if peak > 1e-6:
        stereo *= float(peak_target / peak)
    return np.ascontiguousarray(stereo, dtype=np.float32)


def _one_pole_lowpass(x: np.ndarray, cutoff_hz: float) -> np.ndarray:
    """Fast vectorized causal-ish smoothing via short FIR kernel approximation."""
    # Window length inversely proportional to cutoff_hz for crisp noise shaping.
    win = max(1, min(128, int(round(SAMPLE_RATE / max(100.0, cutoff_hz * 2.2)))))
    if win <= 1:
        return x
    kernel = np.hanning(win + 2)[1:-1]
    kernel /= kernel.sum()
    return np.convolve(x, kernel, mode="same")


def _synth_airhorn() -> np.ndarray:
    """Classic triple-blast reggae/studio airhorn (BA-BA-BAAAA!)."""
    dur = 1.32
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    # Three blasts: short, short, long sustained blast
    blasts = ((0.0, 0.14), (0.19, 0.14), (0.38, 0.88))
    base_freqs = (440.0, 554.37, 659.25)  # A4 + C#5 + E5 detuned horn cluster
    for start_s, length_s in blasts:
        i0 = int(start_s * SAMPLE_RATE)
        m = min(n - i0, int(length_s * SAMPLE_RATE))
        if m <= 0:
            continue
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        # Slight upward brass scoop at onset + subtle vibrato on the long blast
        scoop = 1.0 - 0.055 * np.exp(-t / 0.022)
        vib = 1.0 + (0.005 * np.sin(2.0 * math.pi * 6.5 * t) if length_s > 0.3 else 0.0)
        sig_l = np.zeros(m, dtype=np.float64)
        sig_r = np.zeros(m, dtype=np.float64)
        for idx, f0 in enumerate(base_freqs):
            detune_l = 1.0 + (idx - 1) * 0.006 - 0.0025
            detune_r = 1.0 + (idx - 1) * 0.006 + 0.0025
            ph_l = 2.0 * math.pi * np.cumsum(f0 * detune_l * scoop * vib) / SAMPLE_RATE
            ph_r = 2.0 * math.pi * np.cumsum(f0 * detune_r * scoop * vib) / SAMPLE_RATE
            sig_l += _soft_band_saw(ph_l, harmonics=9)
            sig_r += _soft_band_saw(ph_r, harmonics=9)
        env = _adsr(m, 0.008, 0.03, 0.85, min(0.18, length_s * 0.35))
        left[i0:i0 + m] += np.tanh(sig_l * 0.85) * env
        right[i0:i0 + m] += np.tanh(sig_r * 0.85) * env
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_applause() -> np.ndarray:
    """Warm stereo crowd applause with layered individual claps and room wash."""
    rng = np.random.default_rng(4201)
    dur = 2.4
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # 160 staggered individual claps across the stereo field
    clap_len = int(0.055 * SAMPLE_RATE)
    ct = np.arange(clap_len, dtype=np.float64) / SAMPLE_RATE
    clap_env = np.exp(-ct / 0.011) * (1.0 - np.exp(-ct / 0.0012))
    for _ in range(170):
        t0 = rng.uniform(0.0, dur - 0.25)
        # Stronger density during the middle of the applause
        density_gain = math.sin(math.pi * min(1.0, (t0 + 0.15) / dur)) ** 0.45
        i0 = int(t0 * SAMPLE_RATE)
        m = min(clap_len, n - i0)
        if m <= 8:
            continue
        raw = rng.standard_normal(m)
        # Band-pass shape around 900-2800 Hz via LP difference
        hp = raw - _one_pole_lowpass(raw, 750.0)
        bp = _one_pole_lowpass(hp, 2600.0) * clap_env[:m]
        pan = rng.uniform(0.12, 0.88)
        amp = rng.uniform(0.45, 1.0) * density_gain
        left[i0:i0 + m] += bp * amp * math.cos(pan * math.pi * 0.5)
        right[i0:i0 + m] += bp * amp * math.sin(pan * math.pi * 0.5)

    # Soft crowd room bed underneath
    bed_l = rng.standard_normal(n)
    bed_r = rng.standard_normal(n)
    bed_l = _one_pole_lowpass(bed_l - _one_pole_lowpass(bed_l, 550.0), 2200.0)
    bed_r = _one_pole_lowpass(bed_r - _one_pole_lowpass(bed_r, 550.0), 2200.0)
    bed_env = _adsr(n, 0.12, 0.35, 0.72, 0.85)
    left += bed_l * bed_env * 0.28
    right += bed_r * bed_env * 0.28
    return _normalize_stereo(left, right, peak_target=0.84)


def _synth_victory() -> np.ndarray:
    """Triumphant major fanfare arpeggio + shimmering brass chord (C5-E5-G5-C6)."""
    dur = 1.85
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    notes = (
        (0.00, 0.16, 523.25, 0.45),  # C5
        (0.15, 0.16, 659.25, 0.55),  # E5
        (0.30, 0.18, 783.99, 0.42),  # G5
        (0.47, 1.32, 1046.50, 0.50), # C6 lead
        (0.47, 1.32, 783.99, 0.30),  # G5 harmony
        (0.47, 1.32, 659.25, 0.70),  # E5 harmony
        (0.47, 1.32, 523.25, 0.50),  # C5 root
    )
    for start_s, length_s, freq, pan in notes:
        i0 = int(start_s * SAMPLE_RATE)
        m = min(n - i0, int(length_s * SAMPLE_RATE))
        if m <= 0:
            continue
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        vib = 1.0 + 0.0035 * np.sin(2.0 * math.pi * 5.8 * t) * np.minimum(1.0, t / 0.25)
        ph = 2.0 * math.pi * np.cumsum(freq * vib) / SAMPLE_RATE
        tone = (0.55 * _soft_band_saw(ph, harmonics=6)
                + 0.35 * np.sin(ph)
                + 0.18 * np.sin(2.0 * ph) * np.exp(-t / 0.35))
        env = _adsr(m, 0.012, 0.08, 0.72, min(0.55, length_s * 0.45))
        amp = 0.65 if freq < 1000.0 else 0.9
        left[i0:i0 + m] += tone * env * amp * (1.0 - pan * 0.45)
        right[i0:i0 + m] += tone * env * amp * (0.55 + pan * 0.45)
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_rimshot() -> np.ndarray:
    """Classic comedy Ba-Dum-Tss! (snare, floor tom, crisp crash cymbal)."""
    rng = np.random.default_rng(7711)
    dur = 1.45
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # 1) "Ba" — Snare hit at 0.00s
    m1 = int(0.20 * SAMPLE_RATE)
    t1 = np.arange(m1, dtype=np.float64) / SAMPLE_RATE
    body1 = np.sin(2.0 * math.pi * np.cumsum(195.0 + 95.0 * np.exp(-t1 / 0.015)) / SAMPLE_RATE)
    snare_noise = rng.standard_normal(m1)
    snare_noise = snare_noise - _one_pole_lowpass(snare_noise, 900.0)
    ba = body1 * np.exp(-t1 / 0.045) * 0.7 + snare_noise * np.exp(-t1 / 0.065) * 0.55
    left[:m1] += ba * 0.92
    right[:m1] += ba * 0.78

    # 2) "Dum" — Tom hit at 0.22s
    i2 = int(0.22 * SAMPLE_RATE)
    m2 = int(0.28 * SAMPLE_RATE)
    t2 = np.arange(m2, dtype=np.float64) / SAMPLE_RATE
    f_tom = 96.0 + 82.0 * np.exp(-t2 / 0.032)
    dum = np.sin(2.0 * math.pi * np.cumsum(f_tom) / SAMPLE_RATE) * np.exp(-t2 / 0.095)
    dum += 0.18 * np.sin(2.0 * math.pi * np.cumsum(f_tom * 1.52) / SAMPLE_RATE) * np.exp(-t2 / 0.04)
    left[i2:i2 + m2] += dum * 0.85
    right[i2:i2 + m2] += dum * 1.0

    # 3) "Tss" — Metallic cymbal shimmer at 0.48s
    i3 = int(0.48 * SAMPLE_RATE)
    m3 = n - i3
    t3 = np.arange(m3, dtype=np.float64) / SAMPLE_RATE
    nl = rng.standard_normal(m3)
    nr = rng.standard_normal(m3)
    nl = nl - _one_pole_lowpass(nl, 2800.0)
    nr = nr - _one_pole_lowpass(nr, 2800.0)
    # Inharmonic cymbal ring partials
    ring = sum(np.sin(2.0 * math.pi * f * t3) for f in (3110.0, 4430.0, 5870.0, 7420.0)) * 0.08
    cym_env = np.exp(-t3 / 0.34) * (1.0 - np.exp(-t3 / 0.004))
    left[i3:] += (nl * 0.7 + ring) * cym_env
    right[i3:] += (nr * 0.7 + ring * 0.95) * cym_env
    return _normalize_stereo(left, right, peak_target=0.88)


def _synth_sad_trombone() -> np.ndarray:
    """Classic comedic descending Wah-Wah-Wah-Waaaaah brass trombone."""
    dur = 2.45
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    notes = (
        (0.00, 0.42, 293.66, False),  # D4
        (0.45, 0.42, 277.18, False),  # C#4
        (0.90, 0.42, 261.63, False),  # C4
        (1.36, 1.05, 246.94, True),   # B3 -> droop slide + heavy vibrato
    )
    for start_s, length_s, freq, droop in notes:
        i0 = int(start_s * SAMPLE_RATE)
        m = min(n - i0, int(length_s * SAMPLE_RATE))
        if m <= 0:
            continue
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        # Slight upward "wah" onset scoop
        f = freq * (1.0 - 0.04 * np.exp(-t / 0.055))
        if droop:
            # Sad downward slide + comical wobble vibrato
            f = f * (1.0 - 0.085 * (t / length_s) ** 1.3)
            f = f * (1.0 + 0.018 * np.sin(2.0 * math.pi * 5.6 * t) * np.minimum(1.0, t / 0.15))
        else:
            f = f * (1.0 + 0.006 * np.sin(2.0 * math.pi * 5.0 * t))
        ph_l = 2.0 * math.pi * np.cumsum(f * 0.9985) / SAMPLE_RATE
        ph_r = 2.0 * math.pi * np.cumsum(f * 1.0015) / SAMPLE_RATE
        # Muted brass wah filter via time-varying harmonic emphasis
        wah = 0.55 + 0.45 * np.sin(math.pi * np.minimum(1.0, t / 0.18))
        tone_l = 0.55 * _soft_band_saw(ph_l, harmonics=5) * wah + 0.45 * np.sin(ph_l)
        tone_r = 0.55 * _soft_band_saw(ph_r, harmonics=5) * wah + 0.45 * np.sin(ph_r)
        env = _adsr(m, 0.035, 0.08, 0.80, 0.18 if droop else 0.07)
        left[i0:i0 + m] += tone_l * env
        right[i0:i0 + m] += tone_r * env
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_vine_boom() -> np.ndarray:
    """Deep cinematic 808 sub-bass impact boom."""
    rng = np.random.default_rng(8080)
    dur = 1.35
    t = _time_axis(dur)
    n = t.size
    # Rapid impact pitch drop 115 Hz -> 34 Hz
    freq = 34.0 + 82.0 * np.exp(-t / 0.055) + 45.0 * np.exp(-t / 0.009)
    phase = 2.0 * math.pi * np.cumsum(freq) / SAMPLE_RATE
    sub = np.sin(phase) * np.exp(-t / 0.42)
    # Warm harmonic grit + punchy low-pass transient thump
    grit = np.tanh(sub * 2.2) * 0.65 + np.sin(2.0 * phase) * np.exp(-t / 0.12) * 0.25
    thump = _one_pole_lowpass(rng.standard_normal(n), 320.0) * np.exp(-t / 0.018) * 0.45
    stereo_widen = 0.12 * np.sin(2.0 * math.pi * 68.0 * t + 0.6) * np.exp(-t / 0.35)
    left = grit + thump + stereo_widen
    right = grit + thump - stereo_widen
    return _normalize_stereo(left, right, peak_target=0.90)


def _synth_laugh_pop() -> np.ndarray:
    """Playful bubbly comedy chirp / pop cascade."""
    dur = 1.20
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    pops = (
        (0.00, 0.12, 420.0, 920.0, 0.25),
        (0.14, 0.11, 520.0, 1100.0, 0.75),
        (0.28, 0.11, 480.0, 1020.0, 0.30),
        (0.42, 0.12, 600.0, 1280.0, 0.70),
        (0.58, 0.13, 560.0, 1180.0, 0.35),
        (0.75, 0.18, 660.0, 1480.0, 0.55),
    )
    for start_s, length_s, f_start, f_end, pan in pops:
        i0 = int(start_s * SAMPLE_RATE)
        m = min(n - i0, int(length_s * SAMPLE_RATE))
        if m <= 0:
            continue
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        u = t / max(1e-6, length_s)
        f = f_start + (f_end - f_start) * (1.0 - np.exp(-u * 4.5))
        ph = 2.0 * math.pi * np.cumsum(f) / SAMPLE_RATE
        sig = (np.sin(ph) + 0.28 * np.sin(2.0 * ph)) * np.sin(math.pi * u) ** 0.8 * np.exp(-u * 1.4)
        left[i0:i0 + m] += sig * (1.0 - pan * 0.45)
        right[i0:i0 + m] += sig * (0.55 + pan * 0.45)
    return _normalize_stereo(left, right, peak_target=0.84)


def _synth_record_scratch() -> np.ndarray:
    """Turntable vinyl whip-scratch (fast forward-back-stop)."""
    rng = np.random.default_rng(3345)
    dur = 0.85
    t = _time_axis(dur)
    n = t.size
    # Turntable velocity curve: fast forward, whip backward, quick forward stop
    vel = (
        2.4 * np.exp(-((t - 0.14) / 0.075) ** 2)
        - 3.0 * np.exp(-((t - 0.35) / 0.085) ** 2)
        + 2.2 * np.exp(-((t - 0.58) / 0.09) ** 2)
    )
    # Integrate velocity to get groove position -> modulate rich vocal/synth groove
    pos = np.cumsum(vel) / SAMPLE_RATE
    groove = (
        0.55 * np.sin(2.0 * math.pi * 240.0 * pos)
        + 0.35 * _soft_band_saw(2.0 * math.pi * 480.0 * pos, harmonics=5)
        + 0.25 * np.sin(2.0 * math.pi * 920.0 * pos)
    )
    # Vinyl friction hiss modulated by speed |vel|
    speed = np.abs(vel)
    hiss_l = rng.standard_normal(n)
    hiss_r = rng.standard_normal(n)
    hiss_l = _one_pole_lowpass(hiss_l - _one_pole_lowpass(hiss_l, 1200.0), 4200.0)
    hiss_r = _one_pole_lowpass(hiss_r - _one_pole_lowpass(hiss_r, 1200.0), 4200.0)
    env = np.minimum(1.0, speed * 0.7) * _adsr(n, 0.01, 0.05, 0.9, 0.12)
    left = (groove * 0.8 + hiss_l * 0.38) * env
    right = (groove * 0.8 + hiss_r * 0.38) * env
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_laser_zap() -> np.ndarray:
    """Crisp sci-fi downward FM laser zap with subtle stereo delay."""
    dur = 0.65
    t = _time_axis(dur)
    n = t.size
    freq = 150.0 + 2750.0 * np.exp(-t / 0.065)
    fm = 1.0 + 0.18 * np.sin(2.0 * math.pi * 95.0 * t) * np.exp(-t / 0.12)
    phase = 2.0 * math.pi * np.cumsum(freq * fm) / SAMPLE_RATE
    core = (0.65 * np.sin(phase) + 0.35 * _soft_band_saw(phase, harmonics=4)) * np.exp(-t / 0.16)
    # Stereo slap echo at 75 ms
    delay = int(0.075 * SAMPLE_RATE)
    left = core.copy()
    right = core.copy()
    if delay < n:
        left[delay:] += core[:-delay] * 0.32
        right[delay:] += core[:-delay] * 0.45
    return _normalize_stereo(left, right, peak_target=0.85)


def _synth_level_up() -> np.ndarray:
    """Retro chiptune rising arpeggio + sparkle finish."""
    dur = 1.15
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    freqs = (523.25, 659.25, 783.99, 987.77, 1046.50, 1318.51, 1567.98)
    step = 0.085
    for idx, freq in enumerate(freqs):
        i0 = int(idx * step * SAMPLE_RATE)
        length_s = 0.52 if idx == len(freqs) - 1 else 0.14
        m = min(n - i0, int(length_s * SAMPLE_RATE))
        if m <= 0:
            continue
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        # Band-limited retro square + triangle sparkle
        ph = 2.0 * math.pi * freq * t
        sq = np.sin(ph) + (1.0 / 3.0) * np.sin(3.0 * ph) + (1.0 / 5.0) * np.sin(5.0 * ph)
        tri = np.sin(2.0 * ph) * 0.22
        env = _adsr(m, 0.004, 0.03, 0.65, min(0.32, length_s * 0.55))
        pan = 0.25 + 0.5 * (idx / max(1, len(freqs) - 1))
        sig = (sq * 0.65 + tri) * env
        left[i0:i0 + m] += sig * (1.0 - pan * 0.4)
        right[i0:i0 + m] += sig * (0.6 + pan * 0.4)
    return _normalize_stereo(left, right, peak_target=0.84)


def _synth_studio_ding() -> np.ndarray:
    """Clean two-tone broadcast bell chime (E5 -> A5)."""
    dur = 1.40
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    chimes = ((0.00, 659.25, 0.42), (0.19, 880.00, 0.58))
    for start_s, freq, pan in chimes:
        i0 = int(start_s * SAMPLE_RATE)
        m = n - i0
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        # Bell harmonics: fundamental + octave + crystalline inharmonic overtone
        sig = (
            1.00 * np.sin(2.0 * math.pi * freq * t) * np.exp(-t / 0.42)
            + 0.42 * np.sin(2.0 * math.pi * freq * 2.0 * t) * np.exp(-t / 0.24)
            + 0.20 * np.sin(2.0 * math.pi * freq * 2.99 * t) * np.exp(-t / 0.14)
            + 0.12 * np.sin(2.0 * math.pi * freq * 4.02 * t) * np.exp(-t / 0.08)
        ) * (1.0 - np.exp(-t / 0.003))
        left[i0:] += sig * (1.0 - pan * 0.35)
        right[i0:] += sig * (0.65 + pan * 0.35)
    return _normalize_stereo(left, right, peak_target=0.85)


def _synth_drama_sting() -> np.ndarray:
    """Tense cinematic diminished/minor orchestral chord stab."""
    dur = 1.65
    t = _time_axis(dur)
    n = t.size
    # D diminished / dark minor dramatic cluster: D2, A2, D3, F3, Ab3, B3
    chord = (73.42, 110.00, 146.83, 174.61, 207.65, 246.94, 349.23)
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    trem = 1.0 + 0.12 * np.sin(2.0 * math.pi * 11.5 * t) * np.minimum(1.0, t / 0.15)
    for idx, freq in enumerate(chord):
        pan = idx / max(1, len(chord) - 1)
        ph_l = 2.0 * math.pi * (freq * 0.997) * t
        ph_r = 2.0 * math.pi * (freq * 1.003) * t
        s_l = 0.65 * _soft_band_saw(ph_l, harmonics=7) + 0.35 * np.sin(ph_l)
        s_r = 0.65 * _soft_band_saw(ph_r, harmonics=7) + 0.35 * np.sin(ph_r)
        weight = 1.15 if idx < 2 else 0.75
        left += s_l * weight * (1.0 - pan * 0.45)
        right += s_r * weight * (0.55 + pan * 0.45)
    env = _adsr(n, 0.010, 0.22, 0.42, 0.95) * trem
    return _normalize_stereo(np.tanh(left * 0.45) * env, np.tanh(right * 0.45) * env, peak_target=0.86)


_SYNTH_REGISTRY = {
    "airhorn": _synth_airhorn,
    "applause": _synth_applause,
    "victory": _synth_victory,
    "rimshot": _synth_rimshot,
    "sad_trombone": _synth_sad_trombone,
    "vine_boom": _synth_vine_boom,
    "laugh_pop": _synth_laugh_pop,
    "record_scratch": _synth_record_scratch,
    "laser_zap": _synth_laser_zap,
    "level_up": _synth_level_up,
    "studio_ding": _synth_studio_ding,
    "drama_sting": _synth_drama_sting,
}

_BUILTIN_CACHE: dict[str, np.ndarray] = {}
_BUILTIN_LOCK = threading.Lock()


def synthesize_builtin(key: str) -> np.ndarray:
    """Return cached 48 kHz stereo float32 PCM ``(N, 2)`` for a built-in sound key."""
    clean = (key or "").strip().lower()
    if clean not in _SYNTH_REGISTRY:
        raise KeyError(f"unknown built-in sound: {key!r}")
    with _BUILTIN_LOCK:
        cached = _BUILTIN_CACHE.get(clean)
        if cached is not None:
            return cached
    pcm = _SYNTH_REGISTRY[clean]()
    with _BUILTIN_LOCK:
        _BUILTIN_CACHE[clean] = pcm
    return pcm


# ---------------------------------------------------------------------------
# Custom Audio File Decoder + Bounded 64 MB LRU Cache
# ---------------------------------------------------------------------------

def _decode_wav_fast(path: Path) -> np.ndarray | None:
    """Fast pure-Python WAV path for 16-bit/8-bit/32-bit PCM at 48 kHz."""
    if path.suffix.lower() != ".wav":
        return None
    try:
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            if rate != SAMPLE_RATE or ch not in (1, 2) or sw not in (1, 2, 4):
                return None
            frames_to_read = min(wf.getnframes(), MAX_CLIP_FRAMES)
            raw = wf.readframes(frames_to_read)
    except (wave.Error, OSError, EOFError):
        return None
    if not raw:
        return None
    if sw == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    if ch == 1:
        stereo = np.stack([data, data], axis=1)
    else:
        n = (data.size // 2) * 2
        stereo = data[:n].reshape(-1, 2)
    return np.ascontiguousarray(stereo[:MAX_CLIP_FRAMES], dtype=np.float32)


def decode_audio_file(path: str | Path, *, timeout_s: float = 5.0) -> np.ndarray:
    """Decode any local audio file into 48 kHz F32LE stereo PCM ``(N, 2)``.

    Capped at ``MAX_CLIP_SECONDS`` (30 s) and bounded by ``timeout_s`` so a
    corrupt or enormous file can never stall the UI or blow up memory.
    """
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"soundboard audio file not found: {resolved}")

    fast = _decode_wav_fast(resolved)
    if fast is not None and fast.shape[0] > 0:
        return fast

    pipe = Gst.Pipeline.new(f"anycam_sb_decode_{uuid.uuid4().hex[:6]}")
    decode = Gst.ElementFactory.make("uridecodebin", "sb_dec")
    conv = Gst.ElementFactory.make("audioconvert", "sb_conv")
    res = Gst.ElementFactory.make("audioresample", "sb_res")
    caps = Gst.ElementFactory.make("capsfilter", "sb_caps")
    sink = Gst.ElementFactory.make("appsink", "sb_sink")
    if any(el is None for el in (decode, conv, res, caps, sink)):
        raise RuntimeError("missing GStreamer elements for audio decoding")

    decode.set_property("uri", resolved.as_uri())
    caps.set_property("caps", Gst.Caps.from_string(
        f"audio/x-raw,format=F32LE,rate={SAMPLE_RATE},channels={CHANNELS}"))
    sink.set_property("sync", False)
    sink.set_property("max-buffers", 32)
    sink.set_property("drop", False)
    sink.set_property("emit-signals", False)

    for el in (decode, conv, res, caps, sink):
        pipe.add(el)
    if not (conv.link(res) and res.link(caps) and caps.link(sink)):
        pipe.set_state(Gst.State.NULL)
        raise RuntimeError("could not link soundboard audio decoder chain")

    def on_pad(_bin, pad):
        pcaps = pad.get_current_caps() or pad.query_caps(None)
        if pcaps is None or pcaps.get_size() == 0:
            return
        if pcaps.get_structure(0).get_name().startswith("audio/"):
            sink_pad = conv.get_static_pad("sink")
            if sink_pad is not None and not sink_pad.is_linked():
                pad.link(sink_pad)
        else:
            drop = Gst.ElementFactory.make("fakesink", None)
            if drop is not None:
                drop.set_property("sync", False)
                drop.set_property("async", False)
                pipe.add(drop)
                drop.sync_state_with_parent()
                sp = drop.get_static_pad("sink")
                if sp is not None:
                    pad.link(sp)

    decode.connect("pad-added", on_pad)

    chunks: list[np.ndarray] = []
    total_frames = 0
    deadline = time.monotonic() + max(0.5, float(timeout_s))
    bus = pipe.get_bus()
    try:
        ret = pipe.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError(f"could not start audio decoder for {resolved.name}")
        while total_frames < MAX_CLIP_FRAMES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            wait_ns = int(min(0.1, remaining) * Gst.SECOND)
            sample = sink.emit("try-pull-sample", wait_ns)
            if sample is not None:
                buf = sample.get_buffer()
                ok, info = buf.map(Gst.MapFlags.READ)
                if ok:
                    try:
                        arr = np.frombuffer(info.data, dtype=np.float32).copy()
                    finally:
                        buf.unmap(info)
                    frames = arr.size // CHANNELS
                    if frames > 0:
                        arr = arr[:frames * CHANNELS].reshape(frames, CHANNELS)
                        keep = min(frames, MAX_CLIP_FRAMES - total_frames)
                        chunks.append(arr[:keep])
                        total_frames += keep
                continue
            if sink.get_property("eos"):
                break
            if bus is not None:
                msg = bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)
                if msg is not None:
                    if msg.type == Gst.MessageType.ERROR:
                        err, _dbg = msg.parse_error()
                        raise RuntimeError(f"failed to decode {resolved.name}: {err.message}")
                    if msg.type == Gst.MessageType.EOS:
                        break
    finally:
        pipe.set_state(Gst.State.NULL)

    if not chunks or total_frames == 0:
        raise RuntimeError(f"no audio samples decoded from {resolved.name}")
    return np.ascontiguousarray(np.concatenate(chunks, axis=0), dtype=np.float32)


class AudioClipCache:
    """Bounded LRU cache for decoded custom audio files (default 64 MB cap)."""

    def __init__(self, max_bytes: int = CACHE_MAX_BYTES) -> None:
        self._lock = threading.Lock()
        self._max_bytes = max(1024 * 1024, int(max_bytes))
        self._total_bytes = 0
        self._entries: OrderedDict[tuple[str, int, int], np.ndarray] = OrderedDict()

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0

    def peek(self, path: str | Path) -> np.ndarray | None:
        """Return cached PCM without blocking on disk/GStreamer decode, or None."""
        try:
            resolved = Path(path).expanduser().resolve()
            st = resolved.stat()
            key = (str(resolved), int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return None
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                self._entries.move_to_end(key)
            return hit

    def get_or_decode(self, path: str | Path, *, timeout_s: float = 5.0) -> np.ndarray:
        resolved = Path(path).expanduser().resolve()
        st = resolved.stat()
        key = (str(resolved), int(st.st_mtime_ns), int(st.st_size))
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                self._entries.move_to_end(key)
                return hit
        pcm = decode_audio_file(resolved, timeout_s=timeout_s)
        nbytes = int(pcm.nbytes)
        with self._lock:
            existing = self._entries.pop(key, None)
            if existing is not None:
                self._total_bytes -= int(existing.nbytes)
            self._entries[key] = pcm
            self._total_bytes += nbytes
            while self._total_bytes > self._max_bytes and len(self._entries) > 1:
                _old_key, old_val = self._entries.popitem(last=False)
                self._total_bytes -= int(old_val.nbytes)
        return pcm


# ---------------------------------------------------------------------------
# 16-Voice Polyphonic Mixer with Smooth Soft-Limiting
# ---------------------------------------------------------------------------

@dataclass
class _ActiveVoice:
    pcm: np.ndarray     # shape (N, 2), float32
    offset: int = 0
    gain: float = 1.0


def soft_limit(block: np.ndarray, knee: float = 0.80, ceiling: float = 0.96) -> np.ndarray:
    """Linear below ``knee``, smooth ``tanh`` saturation approaching ``ceiling``."""
    abs_x = np.abs(block)
    over = abs_x > knee
    if not np.any(over):
        return block
    headroom = max(0.02, ceiling - knee)
    out = block.copy()
    excess = (abs_x[over] - knee) / headroom
    out[over] = np.sign(block[over]) * (knee + headroom * np.tanh(excess))
    return out


class PolyphonicMixer:
    """Lock-protected 16-voice stereo float32 PCM mixer."""

    def __init__(self, max_voices: int = MAX_VOICES) -> None:
        self._lock = threading.Lock()
        self._max_voices = max(1, int(max_voices))
        self._voices: list[_ActiveVoice] = []

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._voices)

    def trigger(self, pcm: np.ndarray, *, gain: float = 1.0) -> None:
        if pcm.ndim != 2 or pcm.shape[1] != CHANNELS or pcm.shape[0] == 0:
            return
        g = max(0.0, min(4.0, float(gain)))
        if g <= 0.0:
            return
        with self._lock:
            while len(self._voices) >= self._max_voices:
                self._voices.pop(0)
            self._voices.append(_ActiveVoice(pcm=pcm, offset=0, gain=g))

    def stop_all(self) -> None:
        with self._lock:
            self._voices.clear()

    def render_block(
        self,
        frames: int = BLOCK_FRAMES,
        *,
        master_gain: float = 1.0,
        muted: bool = False,
    ) -> np.ndarray:
        """Mix ``frames`` stereo float32 samples and advance all active voices."""
        out = np.zeros((frames, CHANNELS), dtype=np.float32)
        with self._lock:
            if not self._voices:
                return out
            still_alive: list[_ActiveVoice] = []
            for voice in self._voices:
                rem = voice.pcm.shape[0] - voice.offset
                if rem <= 0:
                    continue
                take = min(frames, rem)
                if not muted and master_gain > 0.0:
                    out[:take] += voice.pcm[voice.offset:voice.offset + take] * float(voice.gain)
                voice.offset += take
                if voice.offset < voice.pcm.shape[0]:
                    still_alive.append(voice)
            self._voices = still_alive
        if muted or master_gain <= 0.0:
            return out
        if abs(master_gain - 1.0) > 1e-6:
            out *= float(master_gain)
        return soft_limit(out)


# ---------------------------------------------------------------------------
# Isolated Soundboard GStreamer Player (appsrc -> interaudiosink + monitor)
# ---------------------------------------------------------------------------

class SoundboardPlayer:
    """Polyphonic studio soundboard player feeding ``interaudiosink`` + optional local monitor."""

    def __init__(
        self,
        *,
        channel: str | None = None,
        gain_db: float = 0.0,
        muted: bool = False,
        local_monitor: bool = False,
        monitor_device: str = "",
        desktop_device: str = "",
        master_monitor_active: bool = False,
        cache_max_bytes: int = CACHE_MAX_BYTES,
    ) -> None:
        self._lock = threading.RLock()
        self.channel = channel or f"anycam_soundboard_{uuid.uuid4().hex[:10]}"
        self._gain_db: float = max(-60.0, min(20.0, float(gain_db)))
        self._muted: bool = bool(muted)
        self._local_monitor: bool = bool(local_monitor)
        self._monitor_device: str = str(monitor_device or "").strip()
        self._desktop_device: str = str(desktop_device or "").strip()
        self._master_monitor_active: bool = bool(master_monitor_active)

        self.mixer = PolyphonicMixer(MAX_VOICES)
        self.cache = AudioClipCache(max_bytes=cache_max_bytes)

        self._pipeline: Gst.Pipeline | None = None
        self._appsrc: Gst.Element | None = None
        self._mon_volume: Gst.Element | None = None
        self._pipeline_active: bool = False

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error: str = ""
        self.monitor_error: str = ""

    @property
    def gain_db(self) -> float:
        with self._lock:
            return self._gain_db

    @property
    def muted(self) -> bool:
        with self._lock:
            return self._muted

    @property
    def local_monitor(self) -> bool:
        with self._lock:
            return self._local_monitor

    @property
    def active_voices(self) -> int:
        return self.mixer.active_count

    def _can_monitor_locally(self) -> tuple[bool, str]:
        if not self._local_monitor:
            return False, ""
        if self._master_monitor_active:
            return False, "soundboard is already heard via Master Monitor"
        desktop = self._desktop_device.strip()
        monitor = (self._monitor_device or "default").strip()
        desktop_sink = desktop[:-8] if desktop.endswith(".monitor") else desktop
        resolved = monitor
        if desktop and monitor == "default":
            code, out = config.run(["pactl", "get-default-sink"], timeout=1.5)
            if code == 0 and out.strip():
                resolved = out.strip().splitlines()[0].strip()
        if desktop and resolved and (resolved == desktop_sink or desktop == f"{resolved}.monitor"):
            return False, "local soundboard monitor disabled (would loop into desktop audio capture)"
        if not audio_helpers.audio_server_socket("pulse"):
            return False, "no PulseAudio/PipeWire-Pulse server is running"
        if Gst.ElementFactory.find("pulsesink") is None:
            return False, "GStreamer pulsesink is not installed"
        return True, ""

    def _build_pipeline(self, *, allow_monitor: bool = True) -> tuple[Gst.Pipeline, Gst.Element]:
        pipe = Gst.Pipeline.new(f"anycam_sb_{uuid.uuid4().hex[:6]}")
        src = Gst.ElementFactory.make("appsrc", "sb_appsrc")
        conv = Gst.ElementFactory.make("audioconvert", "sb_conv")
        caps = Gst.ElementFactory.make("capsfilter", "sb_caps")
        tee = Gst.ElementFactory.make("tee", "sb_tee")
        q_mix = Gst.ElementFactory.make("queue", "sb_mix_q")
        inter = Gst.ElementFactory.make("interaudiosink", "sb_inter_sink")
        if any(e is None for e in (src, conv, caps, tee, q_mix, inter)):
            raise RuntimeError("missing GStreamer elements for soundboard player")

        raw_caps = Gst.Caps.from_string(
            f"audio/x-raw,format=F32LE,layout=interleaved,rate={SAMPLE_RATE},channels={CHANNELS}"
        )
        src.set_property("caps", raw_caps)
        src.set_property("is-live", True)
        src.set_property("format", Gst.Format.TIME)
        src.set_property("do-timestamp", True)
        src.set_property("block", False)
        caps.set_property("caps", raw_caps)
        tee.set_property("allow-not-linked", True)
        q_mix.set_property("max-size-time", 200 * Gst.MSECOND)
        q_mix.set_property("max-size-buffers", 0)
        q_mix.set_property("max-size-bytes", 0)
        q_mix.set_property("leaky", 2)
        inter.set_property("channel", self.channel)
        inter.set_property("sync", False)
        inter.set_property("async", False)

        for el in (src, conv, caps, tee, q_mix, inter):
            pipe.add(el)
        if not (src.link(conv) and conv.link(caps) and caps.link(tee)):
            raise RuntimeError("could not link soundboard source chain")
        tpad = tee.request_pad_simple("src_%u")
        if tpad is None or tpad.link(q_mix.get_static_pad("sink")) != Gst.PadLinkReturn.OK:
            raise RuntimeError("could not link soundboard tee to interaudiosink queue")
        if not q_mix.link(inter):
            raise RuntimeError("could not link soundboard queue to interaudiosink")

        self._mon_volume = None
        if allow_monitor:
            can_mon, mon_err = self._can_monitor_locally()
            self.monitor_error = mon_err
        else:
            can_mon = False
        if can_mon:
            q_mon = Gst.ElementFactory.make("queue", "sb_mon_q")
            m_vol = Gst.ElementFactory.make("volume", "sb_mon_vol")
            m_conv = Gst.ElementFactory.make("audioconvert", "sb_mon_conv")
            m_res = Gst.ElementFactory.make("audioresample", "sb_mon_res")
            m_sink = Gst.ElementFactory.make("pulsesink", "sb_mon_sink")
            if all(e is not None for e in (q_mon, m_vol, m_conv, m_res, m_sink)):
                q_mon.set_property("max-size-time", 200 * Gst.MSECOND)
                q_mon.set_property("max-size-buffers", 0)
                q_mon.set_property("max-size-bytes", 0)
                q_mon.set_property("leaky", 2)
                m_vol.set_property("volume", self._linear_gain())
                m_vol.set_property("mute", bool(self._muted))
                m_sink.set_property("sync", False)
                m_sink.set_property("async", False)
                if self._monitor_device and self._monitor_device != "default":
                    m_sink.set_property("device", self._monitor_device)
                mon_els = (q_mon, m_vol, m_conv, m_res, m_sink)
                for el in mon_els:
                    pipe.add(el)
                mpad = tee.request_pad_simple("src_%u")
                if (mpad is not None
                        and mpad.link(q_mon.get_static_pad("sink")) == Gst.PadLinkReturn.OK
                        and q_mon.link(m_vol) and m_vol.link(m_conv)
                        and m_conv.link(m_res) and m_res.link(m_sink)):
                    self._mon_volume = m_vol
                else:
                    if mpad is not None:
                        peer = mpad.get_peer()
                        if peer is not None:
                            mpad.unlink(peer)
                        tee.release_request_pad(mpad)
                    for el in mon_els:
                        el.set_state(Gst.State.NULL)
                        pipe.remove(el)
                    self.monitor_error = "could not link local soundboard monitor"
        return pipe, src

    def _linear_gain(self) -> float:
        g = self._gain_db if math.isfinite(self._gain_db) else 0.0
        return max(0.0, min(10.0, 10.0 ** (g / 20.0)))

    def _ensure_pipeline_playing(self) -> bool:
        with self._lock:
            if self._pipeline is not None and self._pipeline_active:
                return True
            if not interaudio_available():
                self.last_error = "GStreamer interaudiosrc/interaudiosink is not installed"
                return False
            self._teardown_pipeline_locked()
            try:
                pipe, src = self._build_pipeline(allow_monitor=True)
                res = pipe.set_state(Gst.State.PLAYING)
                if res == Gst.StateChangeReturn.FAILURE and self._mon_volume is not None:
                    pipe.set_state(Gst.State.NULL)
                    pipe, src = self._build_pipeline(allow_monitor=False)
                    self.monitor_error = "local soundboard monitor could not open audio output"
                    res = pipe.set_state(Gst.State.PLAYING)
                if res == Gst.StateChangeReturn.FAILURE:
                    pipe.set_state(Gst.State.NULL)
                    self.last_error = "could not start soundboard audio pipeline"
                    return False
                self._pipeline = pipe
                self._appsrc = src
                self._pipeline_active = True
                self.last_error = ""
                return True
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"soundboard pipeline error: {exc}"
                return False

    def _teardown_pipeline_locked(self) -> None:
        pipe = self._pipeline
        self._pipeline = None
        self._appsrc = None
        self._mon_volume = None
        self._pipeline_active = False
        if pipe is not None:
            try:
                pipe.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass

    def _ensure_feeder_thread(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._feed_loop,
                name="anycam-soundboard-mixer",
                daemon=True,
            )
            self._thread.start()

    def _feed_loop(self) -> None:
        block_s = BLOCK_FRAMES / float(SAMPLE_RATE)
        block_ns = int(round(block_s * Gst.SECOND))
        idle_blocks = 0
        next_deadline: float | None = None

        while not self._stop_event.is_set():
            if self.mixer.active_count == 0 and idle_blocks >= IDLE_TAIL_BLOCKS:
                # Sleep with 0% CPU and tear down the audio output pipeline until next trigger.
                with self._lock:
                    self._teardown_pipeline_locked()
                next_deadline = None
                self._wake_event.wait()
                self._wake_event.clear()
                if self._stop_event.is_set():
                    break
                idle_blocks = 0
                continue

            if not self._ensure_pipeline_playing():
                self.mixer.stop_all()
                idle_blocks = IDLE_TAIL_BLOCKS
                continue

            now = time.monotonic()
            if next_deadline is None:
                next_deadline = now
            wait = next_deadline - now
            if wait > 0.001:
                if self._stop_event.wait(wait):
                    break
            next_deadline = max(time.monotonic(), next_deadline + block_s)

            had_voices = self.mixer.active_count > 0
            # Keep local monitor gain controlled by its volume element and the
            # engine mixer gain controlled by engine's soundboard_volume element;
            # push unity-level mixed audio to interaudiosink so master gain sliders
            # in AnyCamEngine._content_mixer never double-attenuate!
            with self._lock:
                muted = self._muted
                appsrc = self._appsrc
            block = self.mixer.render_block(BLOCK_FRAMES, master_gain=1.0, muted=muted)
            if had_voices or self.mixer.active_count > 0:
                idle_blocks = 0
            else:
                idle_blocks += 1

            if appsrc is not None:
                raw = block.tobytes()
                buf = Gst.Buffer.new_allocate(None, len(raw), None)
                buf.fill(0, raw)
                buf.duration = block_ns
                try:
                    appsrc.emit("push-buffer", buf)
                except Exception:  # noqa: BLE001
                    pass

        with self._lock:
            self._teardown_pipeline_locked()

    # ------------------------------------------------------------ public API
    def trigger_builtin(self, key: str, *, volume: float = 1.0) -> bool:
        try:
            pcm = synthesize_builtin(key)
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            return False
        self.mixer.trigger(pcm, gain=volume)
        self._ensure_feeder_thread()
        self._wake_event.set()
        self.last_error = ""
        return True

    def trigger_file(self, path: str | Path, *, volume: float = 1.0, async_decode: bool = True) -> bool:
        cached = self.cache.peek(path)
        if cached is not None:
            self.mixer.trigger(cached, gain=volume)
            self._ensure_feeder_thread()
            self._wake_event.set()
            self.last_error = ""
            return True
        resolved = Path(path).expanduser()
        if not resolved.is_file():
            self.last_error = f"soundboard audio file not found: {resolved}"
            return False
        if not async_decode:
            try:
                pcm = self.cache.get_or_decode(resolved)
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
                return False
            self.mixer.trigger(pcm, gain=volume)
            self._ensure_feeder_thread()
            self._wake_event.set()
            self.last_error = ""
            return True

        def _decode_and_fire() -> None:
            try:
                pcm = self.cache.get_or_decode(resolved)
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
                return
            if self._stop_event.is_set():
                return
            self.mixer.trigger(pcm, gain=volume)
            self._ensure_feeder_thread()
            self._wake_event.set()
            self.last_error = ""

        threading.Thread(
            target=_decode_and_fire,
            name="anycam-sb-decode",
            daemon=True,
        ).start()
        self.last_error = ""
        return True

    def trigger_pad(self, pad: SoundboardPad) -> bool:
        """Play the audio portion of ``pad``. Returns True if audio was queued."""
        kind = (pad.sound_kind or "").strip().lower()
        if kind == "none" or not pad.sound_source:
            return False
        if kind == "builtin":
            return self.trigger_builtin(pad.sound_source, volume=pad.volume)
        if kind == "file":
            return self.trigger_file(pad.sound_source, volume=pad.volume)
        return False

    def stop_all(self) -> None:
        self.mixer.stop_all()

    def set_gain_db(self, db: float) -> None:
        with self._lock:
            val = float(db)
            if not math.isfinite(val):
                return
            self._gain_db = max(-60.0, min(20.0, val))
            if self._mon_volume is not None:
                self._mon_volume.set_property("volume", self._linear_gain())

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            self._muted = bool(muted)
            if self._mon_volume is not None:
                self._mon_volume.set_property("mute", self._muted)

    def set_master_monitor_active(self, active: bool) -> None:
        with self._lock:
            self._master_monitor_active = bool(active)
            if self._pipeline_active and self._local_monitor:
                self._teardown_pipeline_locked()

    def set_local_monitor(
        self,
        enabled: bool,
        *,
        device: str | None = None,
        desktop_device: str | None = None,
        master_monitor_active: bool | None = None,
    ) -> None:
        with self._lock:
            self._local_monitor = bool(enabled)
            if device is not None:
                self._monitor_device = str(device).strip()
            if desktop_device is not None:
                self._desktop_device = str(desktop_device).strip()
            if master_monitor_active is not None:
                self._master_monitor_active = bool(master_monitor_active)
            if self._pipeline_active:
                # Rebuild cleanly on next block so pulsesink attaches/detaches immediately
                self._teardown_pipeline_locked()
            if not self._local_monitor:
                self.monitor_error = ""
            else:
                _ok, self.monitor_error = self._can_monitor_locally()

    def shutdown(self) -> None:
        self.mixer.stop_all()
        self._stop_event.set()
        self._wake_event.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        with self._lock:
            self._teardown_pipeline_locked()


__all__ = [
    "AUDIO_FILE_FILTER",
    "BLOCK_FRAMES",
    "BUILTIN_SOUND_KEYS",
    "BUILTIN_SOUND_LABELS",
    "CACHE_MAX_BYTES",
    "CHANNELS",
    "MAX_CLIP_FRAMES",
    "MAX_CLIP_SECONDS",
    "MAX_VOICES",
    "SAMPLE_RATE",
    "AudioClipCache",
    "PolyphonicMixer",
    "SoundboardPlayer",
    "decode_audio_file",
    "default_soundboard_pads",
    "interaudio_available",
    "soft_limit",
    "synthesize_builtin",
]
