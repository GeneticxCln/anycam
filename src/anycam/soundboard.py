"""Studio Soundboard — realistic acoustic SFX synthesizers, custom audio decoder, and polyphonic player.

All 24 built-in sound effects are synthesized in pure NumPy (48 kHz F32LE stereo)
using physical-modeling DSP (FFT stereo room impulse responses, resonant formant
filters, overlap-add sweeping wah/Doppler filters, Bessel drumhead & bronze bell
modal synthesis, cupped-hand multi-flam claps, and turntable vinyl groove
scrubbing) and cached in memory on first use — zero external audio binaries and
zero paid dependencies.

Custom user audio clips (WAV/MP3/OGG/OPUS/FLAC/M4A/etc.) are decoded once via
an isolated one-shot GStreamer pipeline into a bounded 64 MB LRU cache (capped
at 30 s per clip) for instant low-latency pad playback.

``SoundboardPlayer`` mixes up to 16 simultaneous overlapping voices with smooth
``tanh`` soft-limiting, click-free fade-out on panic stop, and a 40 ms cold-start
pre-roll so PipeWire/PulseAudio never clips the attack transient on first trigger.
When idle, the feeder thread sleeps on a ``threading.Event`` for 0% idle CPU.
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
IDLE_TAIL_BLOCKS: int = 400      # ~8.0 s silence tail so rapid triggers stay hot
PREROLL_BLOCKS: int = 2          # 40 ms warm-up silence when opening a fresh audio sink

AUDIO_FILE_FILTER = (
    "Audio (*.wav *.mp3 *.ogg *.oga *.opus *.flac *.m4a *.aac *.webm *.mka "
    "*.wma *.aiff *.aif)"
)

BUILTIN_SOUND_LABELS: tuple[tuple[str, str], ...] = (
    # Hype
    ("airhorn", "Airhorn"),
    ("applause", "Applause"),
    ("crowd_cheer", "Crowd Cheer"),
    ("victory", "Victory Fanfare"),
    ("drumroll", "Drumroll"),
    ("cash_register", "Cha-Ching!"),
    # Comedy
    ("rimshot", "Ba-Dum-Tss"),
    ("sad_trombone", "Sad Trombone"),
    ("crickets", "Crickets"),
    ("boing", "Cartoon Boing"),
    ("vine_boom", "Vine Boom"),
    ("laugh_pop", "Pop Cascade"),
    ("record_scratch", "Record Scratch"),
    # Game Show & Gaming
    ("buzzer", "Wrong Buzzer"),
    ("correct_chime", "Correct Chime"),
    ("countdown_tick", "Countdown 3-2-1"),
    ("level_up", "Level Up"),
    ("power_up", "Power Up"),
    # Broadcast Alerts
    ("studio_ding", "Studio Ding"),
    ("notification", "Smooth Ping"),
    ("doorbell", "Doorbell"),
    # Dramatic & Cinema SFX
    ("drama_sting", "Drama Sting"),
    ("cinematic_whoosh", "Cinematic Whoosh"),
    ("laser_zap", "Plasma Zap"),
)
BUILTIN_SOUND_KEYS: frozenset[str] = frozenset(key for key, _ in BUILTIN_SOUND_LABELS)


def interaudio_available() -> bool:
    return (Gst.ElementFactory.find("interaudiosink") is not None
            and Gst.ElementFactory.find("interaudiosrc") is not None)


# ---------------------------------------------------------------------------
# Pure-NumPy Acoustic DSP Toolkit (Spectral EQ, Formants, Sweeps & Stereo Rooms)
# ---------------------------------------------------------------------------

def _time_axis(duration_s: float) -> np.ndarray:
    n = max(1, int(round(duration_s * SAMPLE_RATE)))
    return np.arange(n, dtype=np.float64) / float(SAMPLE_RATE)


def _next_pow2(n: int) -> int:
    p = 1
    while p < n:
        p <<= 1
    return p


def _adsr(n: int, attack_s: float, decay_s: float, sustain: float, release_s: float) -> np.ndarray:
    """Smooth exponential/curved ADSR envelope (more natural than linear ramps)."""
    env = np.empty(n, dtype=np.float64)
    a = min(n, max(1, int(attack_s * SAMPLE_RATE)))
    d = min(n - a, max(0, int(decay_s * SAMPLE_RATE)))
    r = min(n - a - d, max(0, int(release_s * SAMPLE_RATE)))
    s = max(0, n - a - d - r)
    idx = 0
    # Concave fast-then-smooth attack
    u_a = np.linspace(0.0, 1.0, a, endpoint=False)
    env[idx:idx + a] = np.sin(u_a * (math.pi * 0.5))
    idx += a
    if d > 0:
        u_d = np.linspace(0.0, 1.0, d, endpoint=False)
        env[idx:idx + d] = sustain + (1.0 - sustain) * np.exp(-3.2 * u_d)
        idx += d
    if s > 0:
        env[idx:idx + s] = sustain
        idx += s
    if r > 0:
        start_val = float(env[idx - 1]) if idx > 0 else 1.0
        u_r = np.linspace(0.0, 1.0, r, endpoint=True)
        env[idx:idx + r] = start_val * ((1.0 - u_r) ** 1.65)
        idx += r
    if idx < n:
        env[idx:] = 0.0
    return env


def _pink_noise(rng: np.random.Generator, n: int) -> np.ndarray:
    """1/f-shaped warm acoustic noise (natural breath, air, room wash, drums)."""
    white = rng.standard_normal(n)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
    scale = 1.0 / np.maximum(1.0, np.sqrt(freqs / 40.0))
    scale[0] = 0.0
    pink = np.fft.irfft(spec * scale, n=n)
    std = float(np.std(pink))
    return pink / std if std > 1e-8 else pink


def _lowpass_fft(x: np.ndarray, cutoff_hz: float, order: float = 2.5) -> np.ndarray:
    n = x.size
    if n < 4:
        return x
    spec = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
    fc = max(30.0, float(cutoff_hz))
    mag = 1.0 / np.sqrt(1.0 + (freqs / fc) ** (2.0 * order))
    return np.fft.irfft(spec * mag, n=n)


def _highpass_fft(x: np.ndarray, cutoff_hz: float, order: float = 2.5) -> np.ndarray:
    n = x.size
    if n < 4:
        return x
    spec = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
    fc = max(15.0, float(cutoff_hz))
    with np.errstate(divide="ignore"):
        ratio = np.where(freqs > 1e-6, fc / freqs, 1e6)
    mag = 1.0 / np.sqrt(1.0 + ratio ** (2.0 * order))
    mag[0] = 0.0
    return np.fft.irfft(spec * mag, n=n)


def _bandpass_fft(x: np.ndarray, low_hz: float, high_hz: float, order: float = 2.0) -> np.ndarray:
    n = x.size
    if n < 4:
        return x
    spec = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
    flo = max(15.0, float(low_hz))
    fhi = max(flo + 20.0, float(high_hz))
    with np.errstate(divide="ignore"):
        hp = 1.0 / np.sqrt(1.0 + np.where(freqs > 1e-6, flo / freqs, 1e6) ** (2.0 * order))
    lp = 1.0 / np.sqrt(1.0 + (freqs / fhi) ** (2.0 * order))
    hp[0] = 0.0
    return np.fft.irfft(spec * hp * lp, n=n)


def _formant_eq(
    x: np.ndarray,
    peaks: tuple[tuple[float, float, float], ...],
    *,
    hp_hz: float = 30.0,
    lp_hz: float = 16000.0,
) -> np.ndarray:
    """Shape an acoustic body using resonant peaking formants ``(fc_hz, q, gain_db)``."""
    n = x.size
    if n < 8:
        return x
    spec = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
    gain = np.ones_like(freqs)
    if hp_hz > 10.0:
        with np.errstate(divide="ignore"):
            gain *= 1.0 / np.sqrt(1.0 + np.where(freqs > 1e-6, hp_hz / freqs, 1e6) ** 4.0)
        gain[0] = 0.0
    if lp_hz < SAMPLE_RATE * 0.48:
        gain *= 1.0 / np.sqrt(1.0 + (freqs / lp_hz) ** 4.0)
    for fc, q, db in peaks:
        bw = max(25.0, fc / max(0.4, q))
        bell = np.exp(-0.5 * ((freqs - fc) / (bw * 0.55)) ** 2)
        lin = 10.0 ** (db / 20.0)
        gain *= 1.0 + (lin - 1.0) * bell
    return np.fft.irfft(spec * gain, n=n)


def _resonant_sweep(
    x: np.ndarray,
    f_curve: np.ndarray,
    *,
    q: float = 3.2,
    mode: str = "bandpass",
) -> np.ndarray:
    """Fast overlap-add STFT time-varying resonant filter (wah-wah, Doppler whoosh, plasma)."""
    n = x.size
    win_len = 512
    hop = 128
    if n < win_len:
        fc = float(np.mean(f_curve))
        return _bandpass_fft(x, max(60.0, fc * 0.6), min(18000.0, fc * 1.5))
    window = np.hanning(win_len)
    freqs = np.fft.rfftfreq(win_len, d=1.0 / SAMPLE_RATE)
    pad = win_len
    xp = np.pad(x, (pad, pad))
    fp = np.pad(f_curve, (pad, pad), mode="edge")
    out = np.zeros_like(xp)
    norm = np.zeros_like(xp)
    inv_q = 1.0 / max(0.5, float(q))

    for pos in range(0, xp.size - win_len + 1, hop):
        seg = xp[pos:pos + win_len] * window
        fc = max(60.0, min(18000.0, float(fp[pos + win_len // 2])))
        spec = np.fft.rfft(seg)
        bw = max(35.0, fc * inv_q)
        if mode == "bandpass":
            resp = 1.0 / np.sqrt(1.0 + ((freqs - fc) / (bw * 0.5)) ** 2)
            resp[0] = 0.0
        else:
            # Resonant lowpass (peak at fc + rolloff above fc)
            lp = 1.0 / np.sqrt(1.0 + (freqs / fc) ** 4.0)
            peak = 1.0 + (q * 0.45) * np.exp(-0.5 * ((freqs - fc) / (bw * 0.5)) ** 2)
            resp = lp * peak
        frame = np.fft.irfft(spec * resp, n=win_len) * window
        out[pos:pos + win_len] += frame
        norm[pos:pos + win_len] += window * window

    valid_norm = np.maximum(1e-6, norm[pad:pad + n])
    return out[pad:pad + n] / valid_norm


def _warm_brass_wave(
    phase: np.ndarray,
    *,
    harmonics: int = 12,
    brightness: float = 0.72,
) -> np.ndarray:
    """Natural brass lip-reed harmonic series (warm fundamental, smooth upper rolloff)."""
    out = np.zeros_like(phase)
    b = max(0.2, min(1.3, float(brightness)))
    for k in range(1, harmonics + 1):
        # Brass bells accentuate harmonics 2..5 then taper smoothly
        bell_boost = 1.0 + 0.35 * math.exp(-((k - 3.0) / 2.0) ** 2)
        amp = bell_boost / (float(k) ** (1.28 - 0.35 * b))
        out += amp * np.sin(k * phase + 0.14 * (k - 1))
    return out * 0.48


def _warm_saturate(x: np.ndarray, drive: float = 1.4, asym: float = 0.08) -> np.ndarray:
    """Subtle asymmetric analog tube/tape saturation for acoustic warmth."""
    y = np.tanh((x + asym * x * x) * drive) / math.tanh(max(0.2, drive))
    return y - float(np.mean(y))


_ROOM_IR_CACHE: dict[str, tuple[np.ndarray, np.ndarray]] = {}


def _room_ir(preset: str) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic true-stereo synthetic acoustic room impulse responses."""
    cached = _ROOM_IR_CACHE.get(preset)
    if cached is not None:
        return cached

    specs = {
        "booth": (0.28, 0.055, 4200.0, ((4.2, 0.42, 0.35), (8.9, 0.30, 0.65), (14.5, 0.22, 0.45), (21.0, 0.15, 0.58)), 101),
        "club": (0.62, 0.145, 3600.0, ((7.5, 0.46, 0.30), (14.2, 0.36, 0.72), (22.8, 0.28, 0.42), (34.0, 0.21, 0.64), (47.5, 0.15, 0.48)), 202),
        "hall": (1.15, 0.290, 3100.0, ((16.0, 0.45, 0.28), (27.5, 0.38, 0.74), (41.0, 0.31, 0.38), (58.0, 0.24, 0.66), (76.0, 0.18, 0.45)), 303),
        "stadium": (1.55, 0.420, 2700.0, ((24.0, 0.42, 0.25), (68.0, 0.36, 0.78), (118.0, 0.29, 0.30), (172.0, 0.22, 0.72)), 404),
    }
    dur, tau, damp_hz, taps, seed = specs.get(preset, specs["club"])
    rng = np.random.default_rng(seed)
    n = int(round(dur * SAMPLE_RATE))
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE

    # Decorrelated L/R diffuse tails with natural air damping
    tail_l = _lowpass_fft(rng.standard_normal(n), damp_hz, order=1.8) * np.exp(-t / tau)
    tail_r = _lowpass_fft(rng.standard_normal(n), damp_hz, order=1.8) * np.exp(-t / tau)
    # Faster decay of highs above 1.8 kHz (warm wooden hall decay)
    tail_l = 0.65 * tail_l + 0.35 * _lowpass_fft(tail_l, 1400.0, order=1.5)
    tail_r = 0.65 * tail_r + 0.35 * _lowpass_fft(tail_r, 1400.0, order=1.5)
    # Soft pre-delay fade-in on diffuse tail
    fade = np.minimum(1.0, t / 0.022)
    ir_l = tail_l * fade * 0.24
    ir_r = tail_r * fade * 0.24

    # Crisp early reflections
    for ms, amp, pan in taps:
        idx_l = int((ms * 0.001) * SAMPLE_RATE)
        idx_r = int(((ms + (pan - 0.5) * 1.4) * 0.001) * SAMPLE_RATE)
        if 0 <= idx_l < n:
            ir_l[idx_l] += amp * (1.0 - pan * 0.5)
        if 0 <= idx_r < n:
            ir_r[idx_r] += amp * (0.5 + pan * 0.5)

    # Normalize wet IR energy
    energy = math.sqrt(float(np.sum(ir_l * ir_l) + np.sum(ir_r * ir_r)) * 0.5)
    if energy > 1e-6:
        ir_l /= energy
        ir_r /= energy

    _ROOM_IR_CACHE[preset] = (ir_l, ir_r)
    return ir_l, ir_r


def _apply_room(
    left: np.ndarray,
    right: np.ndarray,
    preset: str = "club",
    *,
    wet: float = 0.22,
    tail_extra_s: float = 0.22,
) -> tuple[np.ndarray, np.ndarray]:
    """Convolve stereo audio with a true-stereo acoustic room impulse response."""
    if wet <= 1e-4:
        return left, right
    ir_l, ir_r = _room_ir(preset)
    n_in = left.size
    extra = min(ir_l.size // 2, int(round(tail_extra_s * SAMPLE_RATE)))
    n_out = n_in + extra
    fft_n = _next_pow2(n_in + ir_l.size - 1)
    wet_l = np.fft.irfft(np.fft.rfft(left, fft_n) * np.fft.rfft(ir_l, fft_n), fft_n)[:n_out]
    wet_r = np.fft.irfft(np.fft.rfft(right, fft_n) * np.fft.rfft(ir_r, fft_n), fft_n)[:n_out]
    # Gentle cross-feed for natural acoustic room envelopment
    room_l = 0.82 * wet_l + 0.18 * wet_r
    room_r = 0.82 * wet_r + 0.18 * wet_l
    out_l = np.zeros(n_out, dtype=np.float64)
    out_r = np.zeros(n_out, dtype=np.float64)
    out_l[:n_in] = left
    out_r[:n_in] = right
    out_l += room_l * float(wet)
    out_r += room_r * float(wet)
    return out_l, out_r


def _pan_add(
    left: np.ndarray,
    right: np.ndarray,
    start: int,
    sig: np.ndarray,
    pan: float = 0.5,
    gain: float = 1.0,
) -> None:
    """Equal-power stereo pan placement into ``(left, right)``."""
    n = left.size
    if start >= n:
        return
    m = min(sig.size, n - start)
    if m <= 0:
        return
    p = max(0.0, min(1.0, float(pan)))
    gl = math.cos(p * math.pi * 0.5) * float(gain)
    gr = math.sin(p * math.pi * 0.5) * float(gain)
    left[start:start + m] += sig[:m] * gl
    right[start:start + m] += sig[:m] * gr


def _normalize_stereo(left: np.ndarray, right: np.ndarray, peak_target: float = 0.88) -> np.ndarray:
    stereo = np.stack([left, right], axis=1).astype(np.float32, copy=False)
    n = stereo.shape[0]
    fi = min(n // 4, max(1, int(0.0018 * SAMPLE_RATE)))
    fo = min(n // 4, max(1, int(0.012 * SAMPLE_RATE)))
    if fi > 1:
        stereo[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)[:, None]
    if fo > 1:
        stereo[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)[:, None]
    peak = float(np.max(np.abs(stereo))) if n > 0 else 0.0
    if peak > 1e-6:
        stereo *= float(peak_target / peak)
    return np.ascontiguousarray(stereo, dtype=np.float32)


def _struck_modal(
    n: int,
    base_hz: float,
    ratios: tuple[float, ...],
    decays: tuple[float, ...],
    amps: tuple[float, ...],
    *,
    rng: np.random.Generator,
    mallet_hz: float = 3400.0,
    mallet_amp: float = 0.22,
    mallet_tau: float = 0.0045,
) -> np.ndarray:
    """Physical modal synthesis for bells, bars, chimes, marimba, and metallic objects."""
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    out = np.zeros(n, dtype=np.float64)
    for r, tau, amp in zip(ratios, decays, amps):
        f = base_hz * r
        if f >= SAMPLE_RATE * 0.45:
            continue
        # Subtle acoustic beating pair on lower partials (real cast metal/wood asymmetry)
        ph1 = 2.0 * math.pi * f * t + rng.uniform(0.0, 0.3)
        mode = np.sin(ph1)
        if r <= 2.8:
            mode = 0.72 * mode + 0.28 * np.sin(2.0 * math.pi * (f * 1.0014) * t)
        out += amp * mode * np.exp(-t / max(0.008, tau))
    # Physical wooden/felt mallet strike impact burst
    if mallet_amp > 0.0:
        click = _bandpass_fft(rng.standard_normal(n), mallet_hz * 0.55, min(18000.0, mallet_hz * 1.8))
        out += click * mallet_amp * np.exp(-t / mallet_tau)
    return out * (1.0 - np.exp(-t / 0.0012))


def _snare_hit(
    rng: np.random.Generator,
    n: int,
    *,
    pitch_hz: float = 192.0,
    wire_amount: float = 0.90,
    rim_crack: float = 0.35,
) -> np.ndarray:
    """Realistic acoustic snare drum: stick crack + shell resonance + snare-wire rattle."""
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    # Shell + top-head pitch drop
    f_head = pitch_hz + 125.0 * np.exp(-t / 0.011)
    ph = 2.0 * math.pi * np.cumsum(f_head) / SAMPLE_RATE
    shell = (
        0.78 * np.sin(ph) * np.exp(-t / 0.052)
        + 0.34 * np.sin(1.59 * ph) * np.exp(-t / 0.026)
        + 0.16 * np.sin(2.14 * ph) * np.exp(-t / 0.016)
    )
    # Crisp wooden stick / rimshot transient (2 ms)
    stick = _bandpass_fft(rng.standard_normal(n), 1800.0, 6800.0) * np.exp(-t / 0.0028) * rim_crack
    # Dual-band steel snare wire buzz (mid body + crisp high sizzle)
    raw = rng.standard_normal(n)
    wires_mid = _bandpass_fft(raw, 1200.0, 4600.0) * np.exp(-t / 0.088)
    wires_hi = _bandpass_fft(raw, 5000.0, 12500.0) * np.exp(-t / 0.062)
    # Slight buzz rattle envelope (wires jump off bottom head then re-engage)
    wire_env = 1.0 - np.exp(-t / 0.002)
    wires = (0.65 * wires_mid + 0.45 * wires_hi) * wire_env * wire_amount
    return _warm_saturate(shell * 0.85 + stick + wires * 0.72, drive=1.5)


def _tom_hit(rng: np.random.Generator, n: int, *, f0: float = 98.0) -> np.ndarray:
    """Realistic tuned acoustic tom with Bessel drumhead modes & felt beater thump."""
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    f = f0 + f0 * 0.78 * np.exp(-t / 0.024)
    ph = 2.0 * math.pi * np.cumsum(f) / SAMPLE_RATE
    body = (
        1.00 * np.sin(ph) * np.exp(-t / 0.135)
        + 0.36 * np.sin(1.593 * ph) * np.exp(-t / 0.058)
        + 0.18 * np.sin(2.136 * ph) * np.exp(-t / 0.032)
        + 0.10 * np.sin(2.295 * ph) * np.exp(-t / 0.022)
    )
    attack = _bandpass_fft(rng.standard_normal(n), 450.0, 2400.0) * np.exp(-t / 0.006) * 0.28
    return _warm_saturate(body + attack, drive=1.35)


def _cymbal_crash(rng: np.random.Generator, n: int, *, decay_s: float = 0.52) -> np.ndarray:
    """Realistic B20 bronze crash cymbal (20 inharmonic metallic modes + bronze shimmer)."""
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    # Classic metallic bronze cluster ratios
    base_modes = (
        1840.0, 2190.0, 2610.0, 2975.0, 3420.0, 3890.0, 4310.0, 4780.0,
        5290.0, 5860.0, 6420.0, 7110.0, 7850.0, 8620.0, 9450.0, 10380.0,
    )
    ring = np.zeros(n, dtype=np.float64)
    for idx, f in enumerate(base_modes):
        tau = decay_s * (0.95 - 0.035 * idx)
        ring += np.sin(2.0 * math.pi * f * t + rng.uniform(0.0, math.tau)) * np.exp(-t / max(0.08, tau))
    ring *= 0.045
    # Bronze shimmer noise modulated subtly by shimmer LFO (real cymbal wobble)
    wobble = 1.0 + 0.12 * np.sin(2.0 * math.pi * 6.8 * t + 0.4)
    noise = rng.standard_normal(n)
    shimmer = _bandpass_fft(noise, 3200.0, 13800.0, order=2.0) * np.exp(-t / decay_s) * wobble
    stick_ping = _bandpass_fft(noise, 5500.0, 11000.0) * np.exp(-t / 0.012) * 0.45
    env = 1.0 - np.exp(-t / 0.0025)
    return (ring + shimmer * 0.72 + stick_ping) * env


def _cupped_clap(rng: np.random.Generator, n: int, *, size_scale: float = 1.0) -> np.ndarray:
    """One realistic human hand-clap: 2-3 micro-flam slaps + cupped palm cavity resonance."""
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    raw = rng.standard_normal(n)
    # 3 micro-flam strikes as fingers meet palm (~4-11 ms apart)
    flam_env = (
        0.55 * np.exp(-t / 0.0038)
        + 0.85 * np.where(t >= 0.0055, np.exp(-(t - 0.0055) / 0.0052), 0.0)
        + 1.00 * np.where(t >= 0.0115, np.exp(-(t - 0.0115) / 0.0115), 0.0)
    )
    shaped = raw * flam_env
    # Cupped palm Helmholtz cavity (250-380 Hz) + skin slap (1.1-2.4 kHz)
    f_cup = 310.0 * size_scale
    f_slap = 1480.0 * size_scale
    return _formant_eq(
        shaped,
        peaks=((f_cup, 2.2, 6.5), (f_slap, 1.8, 8.5), (2750.0 * size_scale, 2.4, 3.5)),
        hp_hz=150.0,
        lp_hz=6800.0,
    )


# ---------------------------------------------------------------------------
# 24 Built-In Realistic Studio Sound Synthesizers
# ---------------------------------------------------------------------------

def _synth_airhorn() -> np.ndarray:
    """Authentic reggae/stadium compressed-air triple-blast horn with air hiss & slapback."""
    rng = np.random.default_rng(1101)
    dur = 1.52
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)
    # Authentic slightly inharmonic compressed-air horn reed cluster (NOT a clean organ triad!)
    reeds = (398.0, 488.0, 594.0, 796.0)
    blasts = ((0.00, 0.145), (0.195, 0.145), (0.39, 0.92))

    for start_s, length_s in blasts:
        i0 = int(start_s * SAMPLE_RATE)
        m = min(n - i0, int(length_s * SAMPLE_RATE))
        if m <= 16:
            continue
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        # Compressed air pressure surge at onset + slight realistic pressure sag on long hold
        pressure = 1.0 - 0.075 * np.exp(-t / 0.016) - (0.018 * (t / length_s) ** 1.4 if length_s > 0.4 else 0.0)
        flutter = 1.0 + 0.0045 * np.sin(2.0 * math.pi * 24.0 * t) + 0.003 * np.sin(2.0 * math.pi * 6.2 * t)
        sig_l = np.zeros(m, dtype=np.float64)
        sig_r = np.zeros(m, dtype=np.float64)
        for idx, f0 in enumerate(reeds):
            w = 0.85 if idx < 3 else 0.35
            ph_l = 2.0 * math.pi * np.cumsum(f0 * (1.0 - 0.0022 + idx * 0.0012) * pressure * flutter) / SAMPLE_RATE
            ph_r = 2.0 * math.pi * np.cumsum(f0 * (1.0 + 0.0022 - idx * 0.0010) * pressure * flutter) / SAMPLE_RATE
            sig_l += _warm_brass_wave(ph_l, harmonics=13, brightness=1.05) * w
            sig_r += _warm_brass_wave(ph_r, harmonics=13, brightness=1.05) * w
        # Compressed air valve hiss on blast attack
        air = _bandpass_fft(rng.standard_normal(m), 1800.0, 7200.0) * (0.28 * np.exp(-t / 0.025) + 0.06)
        sig_l = _formant_eq(sig_l + air, peaks=((1180.0, 2.6, 7.0), (2450.0, 3.0, 5.5)), hp_hz=240.0, lp_hz=7600.0)
        sig_r = _formant_eq(sig_r + air * 0.9, peaks=((1210.0, 2.6, 7.0), (2420.0, 3.0, 5.5)), hp_hz=240.0, lp_hz=7600.0)
        env = _adsr(m, 0.006, 0.025, 0.88, min(0.14, length_s * 0.25))
        left[i0:i0 + m] += _warm_saturate(sig_l * 1.25, drive=2.2) * env
        right[i0:i0 + m] += _warm_saturate(sig_r * 1.25, drive=2.2) * env

    left, right = _apply_room(left, right, "stadium", wet=0.26, tail_extra_s=0.35)
    return _normalize_stereo(left, right, peak_target=0.87)


def _synth_applause() -> np.ndarray:
    """Realistic stereo audience applause: 42 distinct clappers with cupped-palm flams & hall reverb."""
    rng = np.random.default_rng(4207)
    dur = 2.65
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    clap_n = int(0.052 * SAMPLE_RATE)
    # Pre-build 14 distinct hand sizes/timbres for rich human diversity
    clap_bank = [_cupped_clap(rng, clap_n, size_scale=rng.uniform(0.76, 1.28)) for _ in range(14)]

    # Simulate 38 audience members across the stereo stage, each clapping at their own natural tempo
    for person in range(38):
        pan = rng.uniform(0.08, 0.92)
        dist_gain = rng.uniform(0.32, 1.0)
        bank_idx = person % len(clap_bank)
        # Close clappers stay sharper, distant clappers slightly softer
        t_cur = rng.uniform(0.0, 0.28)
        tempo = rng.uniform(0.145, 0.245)  # 4–7 claps/second per person
        stop_t = rng.uniform(dur * 0.65, dur - 0.18)
        while t_cur < stop_t:
            env_weight = math.sin(math.pi * min(1.0, (t_cur + 0.12) / dur)) ** 0.42
            i0 = int(t_cur * SAMPLE_RATE)
            amp = dist_gain * env_weight * rng.uniform(0.72, 1.15)
            _pan_add(left, right, i0, clap_bank[bank_idx], pan=pan, gain=amp)
            t_cur += tempo * rng.uniform(0.86, 1.18)

    # Warm distant room-clap murmur underneath (pink-shaped, NOT harsh white static)
    murmur_l = _formant_eq(_pink_noise(rng, n), peaks=((480.0, 1.4, 3.5), (1400.0, 1.6, 5.0)), hp_hz=220.0, lp_hz=4800.0)
    murmur_r = _formant_eq(_pink_noise(rng, n), peaks=((500.0, 1.4, 3.5), (1380.0, 1.6, 5.0)), hp_hz=220.0, lp_hz=4800.0)
    murmur_env = _adsr(n, 0.18, 0.35, 0.72, 0.85)
    left += murmur_l * murmur_env * 0.35
    right += murmur_r * murmur_env * 0.35

    left, right = _apply_room(left, right, "hall", wet=0.34, tail_extra_s=0.35)
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_crowd_cheer() -> np.ndarray:
    """Energetic stadium crowd roar + excited cheer swells + applause bed."""
    rng = np.random.default_rng(4309)
    dur = 2.75
    n = int(round(dur * SAMPLE_RATE))
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # 1) Vocal crowd roar using layered "AAAAH / WOOO!" human vocal formant bands
    base_l = _pink_noise(rng, n)
    base_r = _pink_noise(rng, n)
    # Male + female crowd vocal tract formants (F1 ~650 Hz, F2 ~1350 Hz, F3 ~2700 Hz)
    roar_l = _formant_eq(base_l, peaks=((580.0, 3.2, 10.0), (1280.0, 3.4, 9.5), (2650.0, 4.0, 6.5)), hp_hz=180.0, lp_hz=5800.0)
    roar_r = _formant_eq(base_r, peaks=((620.0, 3.2, 10.0), (1340.0, 3.4, 9.5), (2720.0, 4.0, 6.5)), hp_hz=180.0, lp_hz=5800.0)
    roar_env = _adsr(n, 0.14, 0.32, 0.78, 0.95) * (1.0 + 0.08 * np.sin(2.0 * math.pi * 2.6 * t))
    left += roar_l * roar_env * 0.95
    right += roar_r * roar_env * 0.95

    # 2) Excited individual crowd "WOOO!" vocal whoops rising & falling across stereo field
    for idx in range(7):
        s0 = rng.uniform(0.08, 0.85)
        wlen = rng.uniform(0.45, 0.85)
        i0 = int(s0 * SAMPLE_RATE)
        m = min(n - i0, int(wlen * SAMPLE_RATE))
        if m <= 32:
            continue
        tw = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        u = tw / wlen
        f0 = rng.uniform(340.0, 680.0)
        # Classic rising-then-falling "wooo!" pitch arc
        f_arc = f0 * (1.0 + 0.32 * np.sin(math.pi * (u ** 0.75))) * (1.0 + 0.012 * np.sin(2.0 * math.pi * 5.8 * tw))
        ph = 2.0 * math.pi * np.cumsum(f_arc) / SAMPLE_RATE
        voice = (0.7 * np.sin(ph) + 0.32 * np.sin(2.0 * ph) + 0.16 * np.sin(3.0 * ph))
        breath = _bandpass_fft(rng.standard_normal(m), 900.0, 3200.0) * 0.25
        whoop = _formant_eq(voice + breath, peaks=((720.0, 3.8, 7.0), (1450.0, 4.2, 5.5)), hp_hz=250.0, lp_hz=4200.0)
        whoop *= np.sin(math.pi * u) ** 1.2
        _pan_add(left, right, i0, whoop, pan=rng.uniform(0.12, 0.88), gain=rng.uniform(0.14, 0.26))

    # 3) Clapping bed underneath
    clap_n = int(0.048 * SAMPLE_RATE)
    claps = [_cupped_clap(rng, clap_n, size_scale=rng.uniform(0.8, 1.2)) for _ in range(8)]
    for _ in range(110):
        t0 = rng.uniform(0.05, dur - 0.35)
        _pan_add(left, right, int(t0 * SAMPLE_RATE), claps[int(rng.integers(0, len(claps)))],
                 pan=rng.uniform(0.1, 0.9), gain=rng.uniform(0.18, 0.42))

    left, right = _apply_room(left, right, "stadium", wet=0.35, tail_extra_s=0.40)
    return _normalize_stereo(left, right, peak_target=0.87)


def _synth_victory() -> np.ndarray:
    """Triumphant orchestral brass fanfare + timpani strike + shimmering chimes in concert hall."""
    rng = np.random.default_rng(5050)
    dur = 2.15
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # Brass section notes: C5 - E5 - G5 -> big grand C major chord + bass brass C3/G3
    notes = (
        (0.00, 0.16, 523.25, 0.44, 0.78),
        (0.15, 0.16, 659.25, 0.56, 0.82),
        (0.30, 0.19, 783.99, 0.40, 0.88),
        (0.48, 1.48, 1046.50, 0.50, 1.00),  # C6 lead trumpet
        (0.48, 1.48, 783.99, 0.28, 0.72),   # G5 horn
        (0.48, 1.48, 659.25, 0.72, 0.70),   # E5 horn
        (0.48, 1.48, 523.25, 0.50, 0.65),   # C5 trombone
        (0.48, 1.48, 261.63, 0.48, 0.75),   # C4 warm low brass
        (0.48, 1.48, 130.81, 0.52, 0.68),   # C3 tuba foundation
    )
    for start_s, length_s, freq, pan, amp in notes:
        i0 = int(start_s * SAMPLE_RATE)
        m = min(n - i0, int(length_s * SAMPLE_RATE))
        if m <= 16:
            continue
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        # 2 slightly detuned players per voice for lush acoustic ensemble chorus
        voice = np.zeros(m, dtype=np.float64)
        for det in (-0.0024, 0.0022):
            scoop = 1.0 - 0.025 * np.exp(-t / 0.018)
            vib = 1.0 + 0.0038 * np.sin(2.0 * math.pi * 5.6 * t + det * 400.0) * np.minimum(1.0, t / 0.28)
            ph = 2.0 * math.pi * np.cumsum(freq * (1.0 + det) * scoop * vib) / SAMPLE_RATE
            voice += _warm_brass_wave(ph, harmonics=10, brightness=0.82) * 0.5
        breath = _bandpass_fft(rng.standard_normal(m), 900.0, 3400.0) * np.exp(-t / 0.04) * 0.14
        brass = _formant_eq(voice + breath, peaks=((780.0, 2.2, 4.5), (1750.0, 2.8, 3.8)), hp_hz=90.0, lp_hz=8500.0)
        env = _adsr(m, 0.016, 0.11, 0.76, min(0.62, length_s * 0.45))
        _pan_add(left, right, i0, brass * env, pan=pan, gain=amp * 0.55)

    # Timpani boom + shimmering cymbal + glockenspiel sparkle on the big chord at 0.48s
    i_big = int(0.48 * SAMPLE_RATE)
    timp = _tom_hit(rng, min(n - i_big, int(0.95 * SAMPLE_RATE)), f0=130.81) * 1.15
    _pan_add(left, right, i_big, timp, pan=0.45, gain=0.72)
    cym = _cymbal_crash(rng, n - i_big, decay_s=0.68)
    _pan_add(left, right, i_big, cym, pan=0.62, gain=0.42)
    for ci, cf in enumerate((1046.50, 1318.51, 1567.98, 2093.00)):
        ic = int((0.52 + ci * 0.065) * SAMPLE_RATE)
        chime = _struck_modal(
            n - ic, cf, (1.0, 2.756, 5.404), (0.65, 0.25, 0.12), (1.0, 0.35, 0.14),
            rng=rng, mallet_hz=5200.0, mallet_amp=0.14,
        )
        _pan_add(left, right, ic, chime, pan=0.30 + ci * 0.14, gain=0.28)

    left, right = _apply_room(left, right, "hall", wet=0.36, tail_extra_s=0.45)
    return _normalize_stereo(left, right, peak_target=0.87)


def _synth_drumroll() -> np.ndarray:
    """Realistic accelerating acoustic snare-wire drumroll ending in crash + kick punch."""
    rng = np.random.default_rng(6120)
    dur = 2.35
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    hit_len = int(0.16 * SAMPLE_RATE)
    # Generate 24 alternating L/R stick hits accelerating & crescendoing into the climax
    t_cur = 0.02
    roll_end = 1.62
    step = 0
    while t_cur < roll_end:
        prog = t_cur / roll_end
        # Alternating slightly different L/R hand pitch & pan
        is_right = (step % 2) == 1
        p_hz = 192.0 + (4.5 if is_right else -3.5) + rng.uniform(-3.0, 3.0)
        hit = _snare_hit(rng, hit_len, pitch_hz=p_hz, wire_amount=0.88, rim_crack=0.22 + 0.18 * prog)
        gain = (0.28 + 0.72 * (prog ** 1.35)) * rng.uniform(0.88, 1.08)
        pan = 0.54 if is_right else 0.46
        _pan_add(left, right, int(t_cur * SAMPLE_RATE), hit, pan=pan, gain=gain * 0.72)
        # Natural press-roll acceleration from ~11 Hz -> ~20 Hz with tiny human micro-timing
        interval = (0.088 - 0.040 * prog) * rng.uniform(0.92, 1.08)
        t_cur += interval
        step += 1

    # Climax slam at 1.64s: punchy kick + rimshot snare + bright bronze crash cymbal
    i_end = int(1.64 * SAMPLE_RATE)
    m_end = n - i_end
    kick = _tom_hit(rng, min(m_end, int(0.45 * SAMPLE_RATE)), f0=58.0)
    snare_fin = _snare_hit(rng, min(m_end, int(0.35 * SAMPLE_RATE)), pitch_hz=185.0, wire_amount=1.0, rim_crack=0.55)
    crash = _cymbal_crash(rng, m_end, decay_s=0.58)
    _pan_add(left, right, i_end, kick, pan=0.50, gain=1.05)
    _pan_add(left, right, i_end, snare_fin, pan=0.47, gain=0.95)
    _pan_add(left, right, i_end, crash, pan=0.58, gain=0.88)

    left, right = _apply_room(left, right, "club", wet=0.28, tail_extra_s=0.35)
    return _normalize_stereo(left, right, peak_target=0.88)


def _synth_cash_register() -> np.ndarray:
    """Authentic mechanical Cha-Ching! (lever clack, sliding metal drawer, bronze bell)."""
    rng = np.random.default_rng(9001)
    dur = 1.65
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # 1) "Cha" — Crisp mechanical key/gear clack + metallic drawer rail slide (0.00–0.21s)
    m_clack = int(0.08 * SAMPLE_RATE)
    clack1 = _struck_modal(m_clack, 1420.0, (1.0, 1.73, 2.89, 4.12), (0.018, 0.012, 0.008, 0.006),
                           (0.9, 0.65, 0.45, 0.3), rng=rng, mallet_hz=4800.0, mallet_amp=0.55, mallet_tau=0.003)
    _pan_add(left, right, 0, clack1, pan=0.44, gain=0.75)

    m_slide = int(0.18 * SAMPLE_RATE)
    slide_noise = _bandpass_fft(rng.standard_normal(m_slide), 1600.0, 7800.0) * _adsr(m_slide, 0.01, 0.05, 0.6, 0.06)
    clack2 = _struck_modal(int(0.06 * SAMPLE_RATE), 2150.0, (1.0, 1.61, 2.74), (0.015, 0.010, 0.007),
                           (0.8, 0.55, 0.35), rng=rng, mallet_hz=6200.0, mallet_amp=0.45, mallet_tau=0.0025)
    _pan_add(left, right, int(0.05 * SAMPLE_RATE), slide_noise * 0.42, pan=0.52, gain=0.8)
    _pan_add(left, right, int(0.13 * SAMPLE_RATE), clack2, pan=0.48, gain=0.82)

    # 2) "Ching!" — Bright bronze register bell (real bell partial ratios + coin jingle) at 0.21s
    i_bell = int(0.21 * SAMPLE_RATE)
    m_bell = n - i_bell
    bell = _struck_modal(
        m_bell, 2093.0,  # C7 bright brass register bell
        ratios=(1.0, 2.003, 2.758, 3.98, 5.41, 6.77),
        decays=(0.82, 0.48, 0.32, 0.20, 0.12, 0.07),
        amps=(1.0, 0.58, 0.34, 0.22, 0.14, 0.08),
        rng=rng, mallet_hz=6800.0, mallet_amp=0.35, mallet_tau=0.0025,
    )
    _pan_add(left, right, i_bell, bell, pan=0.54, gain=1.0)

    # Tiny silver coin clinks rattling in the drawer right after the bell
    for ci in range(4):
        ic = int((0.24 + ci * 0.055 + rng.uniform(0.0, 0.02)) * SAMPLE_RATE)
        mc = min(n - ic, int(0.28 * SAMPLE_RATE))
        coin = _struck_modal(
            mc, rng.uniform(4400.0, 6200.0), (1.0, 1.54, 2.31), (0.09, 0.05, 0.025),
            (0.8, 0.45, 0.22), rng=rng, mallet_hz=9000.0, mallet_amp=0.20, mallet_tau=0.0018,
        )
        _pan_add(left, right, ic, coin, pan=rng.uniform(0.35, 0.68), gain=0.22)

    left, right = _apply_room(left, right, "booth", wet=0.22, tail_extra_s=0.25)
    return _normalize_stereo(left, right, peak_target=0.88)


def _synth_rimshot() -> np.ndarray:
    """Realistic comedy club Ba-Dum-Tss! (snare crack, Bessel floor tom, bronze crash)."""
    rng = np.random.default_rng(7719)
    dur = 1.65
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # 1) "Ba" — Crisp acoustic snare hit at 0.00s
    snare = _snare_hit(rng, int(0.28 * SAMPLE_RATE), pitch_hz=198.0, wire_amount=0.92, rim_crack=0.45)
    _pan_add(left, right, 0, snare, pan=0.44, gain=1.0)

    # 2) "Dum" — Punchy floor tom at 0.21s
    i2 = int(0.21 * SAMPLE_RATE)
    tom = _tom_hit(rng, int(0.38 * SAMPLE_RATE), f0=94.0)
    _pan_add(left, right, i2, tom, pan=0.58, gain=1.05)

    # 3) "Tss" — Real B20 bronze crash cymbal + gentle kick accent at 0.47s
    i3 = int(0.47 * SAMPLE_RATE)
    crash = _cymbal_crash(rng, n - i3, decay_s=0.55)
    kick_tap = _tom_hit(rng, min(n - i3, int(0.25 * SAMPLE_RATE)), f0=62.0) * 0.45
    _pan_add(left, right, i3, crash, pan=0.62, gain=0.92)
    _pan_add(left, right, i3, kick_tap, pan=0.50, gain=0.65)

    left, right = _apply_room(left, right, "club", wet=0.28, tail_extra_s=0.35)
    return _normalize_stereo(left, right, peak_target=0.88)


def _synth_sad_trombone() -> np.ndarray:
    """Authentic plunger-muted Wah-Wah-Wah-Waaaaah trombone with sweeping vocal formant."""
    rng = np.random.default_rng(3141)
    dur = 2.65
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    notes = (
        (0.00, 0.42, 293.66, False),  # D4
        (0.45, 0.42, 277.18, False),  # C#4
        (0.90, 0.42, 261.63, False),  # C4
        (1.36, 1.15, 246.94, True),   # B3 -> comical droop slide + slow vibrato
    )
    for start_s, length_s, freq, droop in notes:
        i0 = int(start_s * SAMPLE_RATE)
        m = min(n - i0, int(length_s * SAMPLE_RATE))
        if m <= 32:
            continue
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        # Lip scoop into each note
        f = freq * (1.0 - 0.048 * np.exp(-t / 0.048))
        if droop:
            # Classic comical downward slide + heavy sluggish vibrato
            f = f * (1.0 - 0.095 * (t / length_s) ** 1.25)
            f = f * (1.0 + 0.022 * np.sin(2.0 * math.pi * 5.2 * t) * np.minimum(1.0, t / 0.16))
        else:
            f = f * (1.0 + 0.008 * np.sin(2.0 * math.pi * 5.0 * t))

        ph = 2.0 * math.pi * np.cumsum(f) / SAMPLE_RATE
        # Rich brass reed core + subtle air breath
        raw = _warm_brass_wave(ph, harmonics=14, brightness=0.95)
        breath = _bandpass_fft(rng.standard_normal(m), 600.0, 2800.0) * (0.16 * np.exp(-t / 0.05) + 0.04)
        # REAL plunger-mute "WAH" resonant filter sweep (closed 460 Hz -> open 1420 Hz -> closed 520 Hz!)
        u = t / max(1e-6, length_s)
        wah_curve = 460.0 + 980.0 * (np.sin(math.pi * np.minimum(1.0, u * (1.15 if not droop else 0.72))) ** 1.4)
        if droop:
            # Subtle wah wobble on the final drooping note
            wah_curve += 140.0 * np.sin(2.0 * math.pi * 5.2 * t) * np.minimum(1.0, t / 0.25)
        muted_brass = _resonant_sweep(raw + breath, wah_curve, q=2.6, mode="bandpass")
        # Blend a touch of warm fundamental body so it stays fat & brassy
        body = _lowpass_fft(raw, 620.0, order=2.0) * 0.42
        sig = _warm_saturate(muted_brass * 1.15 + body, drive=1.55)
        env = _adsr(m, 0.028, 0.07, 0.84, 0.22 if droop else 0.065)
        _pan_add(left, right, i0, sig * env, pan=0.48, gain=0.95)

    left, right = _apply_room(left, right, "club", wet=0.30, tail_extra_s=0.35)
    return _normalize_stereo(left, right, peak_target=0.87)


def _synth_crickets() -> np.ndarray:
    """Realistic outdoor night crickets (authentic 4.25 kHz wing-stridulation pulses + night breeze)."""
    rng = np.random.default_rng(1994)
    dur = 2.55
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # Subtle outdoor night air bed
    breeze_l = _bandpass_fft(_pink_noise(rng, n), 120.0, 900.0) * 0.025
    breeze_r = _bandpass_fft(_pink_noise(rng, n), 120.0, 900.0) * 0.025
    left += breeze_l
    right += breeze_r

    # 2 crickets at different stereo positions & slightly different wing carrier frequencies
    crickets = (
        (4220.0, 0.28, (0.12, 0.92, 1.72), 1.00),   # Foreground left cricket
        (4480.0, 0.74, (0.50, 1.34, 2.08), 0.62),   # Background right cricket
    )
    for carrier_hz, pan, chirp_starts, gain in crickets:
        for cs in chirp_starts:
            # Each cricket chirp = 4 crisp wing-rub pulses (spaced 36 ms apart, 22 ms each)
            for p_idx in range(4):
                p_start = cs + p_idx * 0.038 + rng.uniform(-0.002, 0.002)
                i0 = int(p_start * SAMPLE_RATE)
                plen = int(0.023 * SAMPLE_RATE)
                if i0 + plen >= n:
                    continue
                tp = np.arange(plen, dtype=np.float64) / SAMPLE_RATE
                u = tp / 0.023
                # Natural wing-tooth resonance: strong fundamental + 2nd + 3rd harmonic
                f_inst = carrier_hz * (1.0 - 0.012 * u)
                ph = 2.0 * math.pi * np.cumsum(f_inst) / SAMPLE_RATE
                pulse = (
                    1.00 * np.sin(ph)
                    + 0.24 * np.sin(2.0 * ph)
                    + 0.11 * np.sin(3.0 * ph)
                ) * (np.sin(math.pi * u) ** 1.35)
                _pan_add(left, right, i0, pulse, pan=pan, gain=gain * rng.uniform(0.90, 1.08))

    left, right = _apply_room(left, right, "booth", wet=0.14, tail_extra_s=0.15)
    return _normalize_stereo(left, right, peak_target=0.80)


def _synth_boing() -> np.ndarray:
    """Realistic coiled-spring / jaw-harp cartoon Boing! with metallic resonance."""
    rng = np.random.default_rng(2048)
    dur = 1.25
    t = _time_axis(dur)
    n = t.size
    # Rapid upward spring release 115 Hz -> 310 Hz with decaying elastic oscillation
    base = 115.0 + 185.0 * (1.0 - np.exp(-t / 0.095))
    wobble = 1.0 + 0.36 * np.exp(-t / 0.42) * np.sin(2.0 * math.pi * 13.5 * t)
    f = np.maximum(75.0, base * wobble)
    ph = 2.0 * math.pi * np.cumsum(f) / SAMPLE_RATE
    # Metallic spring harmonic richness (jaw-harp twang)
    twang = (
        0.75 * np.sin(ph)
        + 0.48 * np.sin(2.0 * ph) * np.exp(-t / 0.65)
        + 0.32 * np.sin(3.0 * ph) * np.exp(-t / 0.45)
        + 0.22 * np.sin(4.02 * ph) * np.exp(-t / 0.30)
        + 0.14 * np.sin(5.05 * ph) * np.exp(-t / 0.20)
    )
    pluck = _bandpass_fft(rng.standard_normal(n), 800.0, 3600.0) * np.exp(-t / 0.008) * 0.35
    formant_curve = 550.0 + 1250.0 * (0.5 + 0.5 * np.sin(2.0 * math.pi * 13.5 * t)) * np.exp(-t / 0.55)
    shaped = _resonant_sweep(twang + pluck, formant_curve, q=2.2, mode="lowpass")
    env = _adsr(n, 0.005, 0.10, 0.72, 0.55)
    sig = _warm_saturate(shaped * env, drive=1.45)
    left, right = _apply_room(sig * 0.96, sig * 1.04, "club", wet=0.22, tail_extra_s=0.20)
    return _normalize_stereo(left, right, peak_target=0.87)


def _synth_vine_boom() -> np.ndarray:
    """Cinema-grade 808 sub-bass impact boom with acoustic kick transient & cavern tail."""
    rng = np.random.default_rng(8088)
    dur = 1.55
    t = _time_axis(dur)
    n = t.size
    # Rapid sub-bass pitch drop 130 Hz -> 33 Hz
    freq = 33.0 + 95.0 * np.exp(-t / 0.048) + 65.0 * np.exp(-t / 0.008)
    phase = 2.0 * math.pi * np.cumsum(freq) / SAMPLE_RATE
    sub = np.sin(phase) * np.exp(-t / 0.46)
    # Warm second harmonic punch + acoustic bass drum skin thump
    skin = _tom_hit(rng, n, f0=68.0) * 0.55
    grit = _warm_saturate(sub * 1.85 + np.sin(2.0 * phase) * np.exp(-t / 0.11) * 0.28, drive=2.1)
    # Subtle dark cavernous metallic wash on impact
    impact_air = _bandpass_fft(_pink_noise(rng, n), 90.0, 680.0) * np.exp(-t / 0.14) * 0.42
    mono = grit * 0.88 + skin * 0.42 + impact_air
    left, right = _apply_room(mono, mono, "stadium", wet=0.28, tail_extra_s=0.35)
    return _normalize_stereo(left, right, peak_target=0.90)


def _synth_laugh_pop() -> np.ndarray:
    """Crisp realistic acoustic mouth/cork pop cascade with resonant cavity acoustics."""
    rng = np.random.default_rng(6602)
    dur = 1.25
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    pops = (
        (0.00, 0.068, 320.0, 880.0, 0.26, 0.92),
        (0.14, 0.064, 390.0, 1040.0, 0.72, 0.88),
        (0.27, 0.062, 355.0, 960.0, 0.32, 0.90),
        (0.41, 0.068, 440.0, 1180.0, 0.68, 0.95),
        (0.56, 0.072, 410.0, 1110.0, 0.36, 0.92),
        (0.73, 0.095, 490.0, 1340.0, 0.54, 1.05),
    )
    for start_s, length_s, f_start, f_end, pan, gain in pops:
        i0 = int(start_s * SAMPLE_RATE)
        m = min(n - i0, int(length_s * SAMPLE_RATE))
        if m <= 16:
            continue
        t = np.arange(m, dtype=np.float64) / SAMPLE_RATE
        # True cork/mouth-pop physics: fast exponential suction release + decaying cavity ring
        f = f_start + (f_end - f_start) * (1.0 - np.exp(-t / 0.009))
        ph = 2.0 * math.pi * np.cumsum(f) / SAMPLE_RATE
        cavity = (np.sin(ph) + 0.22 * np.sin(2.0 * ph)) * np.exp(-t / 0.015) * (1.0 - np.exp(-t / 0.0012))
        suction = _bandpass_fft(rng.standard_normal(m), 900.0, 3800.0) * np.exp(-t / 0.0035) * 0.32
        pop = _formant_eq(cavity + suction, peaks=((f_end * 0.85, 2.5, 5.5),), hp_hz=180.0, lp_hz=6500.0)
        _pan_add(left, right, i0, pop, pan=pan, gain=gain)

    left, right = _apply_room(left, right, "booth", wet=0.22, tail_extra_s=0.18)
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_record_scratch() -> np.ndarray:
    """Authentic vinyl DJ whip-scratch scrubbing a realistic synthetic funk/vocal groove + crackle."""
    rng = np.random.default_rng(3349)
    dur = 0.92
    t = _time_axis(dur)
    n = t.size

    # 1) Build a 0.75s synthetic "vinyl record groove" (funk brass stab + vocal formant + kick)
    g_n = int(0.75 * SAMPLE_RATE)
    gt = np.arange(g_n, dtype=np.float64) / SAMPLE_RATE
    # Classic funk stab chord (E9: E3, G#3, D4, F#4, B4) + vocal "uh!" formant
    groove_raw = np.zeros(g_n, dtype=np.float64)
    for f0 in (164.81, 207.65, 293.66, 369.99, 493.88):
        groove_raw += _warm_brass_wave(2.0 * math.pi * f0 * gt, harmonics=8, brightness=0.85) * 0.28
    # Add funky drum transient inside the groove so scrubbing hits real percussive spikes!
    groove_raw += _snare_hit(rng, g_n, pitch_hz=180.0, wire_amount=0.7) * 0.55
    groove_raw = _formant_eq(groove_raw, peaks=((720.0, 2.5, 6.0), (1950.0, 3.0, 5.0)), hp_hz=110.0, lp_hz=7200.0)

    # 2) Turntable platter scrub trajectory (fast forward -> hard whip back -> stop -> chirp forward)
    vel = (
        2.35 * np.exp(-((t - 0.13) / 0.068) ** 2)
        - 3.15 * np.exp(-((t - 0.34) / 0.075) ** 2)
        + 2.50 * np.exp(-((t - 0.57) / 0.078) ** 2)
        - 0.75 * np.exp(-((t - 0.75) / 0.045) ** 2)
    )
    pos_samples = np.cumsum(vel) + g_n * 0.35
    pos_wrapped = np.mod(pos_samples, g_n - 2.0)
    idx0 = np.floor(pos_wrapped).astype(np.int64)
    frac = pos_wrapped - idx0
    scrubbed = groove_raw[idx0] * (1.0 - frac) + groove_raw[idx0 + 1] * frac

    # 3) Realistic phono cartridge resonance + needle-on-vinyl friction hiss & dust pops
    speed = np.abs(vel)
    hiss = _bandpass_fft(rng.standard_normal(n), 1800.0, 8800.0) * (0.14 + 0.24 * np.minimum(1.5, speed))
    # Tiny random vinyl dust crackles
    crackle = np.zeros(n, dtype=np.float64)
    pop_idx = rng.integers(0, n, size=24)
    crackle[pop_idx] = rng.uniform(-0.35, 0.35, size=24)
    crackle = _highpass_fft(crackle, 2400.0)

    env = np.minimum(1.0, 0.15 + speed * 0.75) * _adsr(n, 0.008, 0.04, 0.92, 0.12)
    mono = _formant_eq((scrubbed * 0.95 + hiss + crackle) * env,
                       peaks=((2400.0, 2.4, 4.5),), hp_hz=160.0, lp_hz=9200.0)
    mono = _warm_saturate(mono, drive=1.6)
    left, right = _apply_room(mono, mono, "booth", wet=0.14, tail_extra_s=0.12)
    return _normalize_stereo(left, right, peak_target=0.87)


def _synth_buzzer() -> np.ndarray:
    """Classic TV game-show harsh dual-reed mechanical Wrong Buzzer (used by Millionaire too!)."""
    rng = np.random.default_rng(4040)
    dur = 0.95
    t = _time_axis(dur)
    n = t.size
    # Classic dissonant minor-second / buzzing AC solenoid reed cluster (118 Hz + 126 Hz + 180 Hz)
    sig = np.zeros(n, dtype=np.float64)
    for f0, w in ((118.0, 1.0), (125.5, 0.92), (177.0, 0.55), (236.0, 0.45)):
        ph = 2.0 * math.pi * f0 * t
        # Square-ish reed waveform with rich odd & even rattle harmonics
        reed = sum(np.sin(k * ph) / (k ** 0.85) for k in range(1, 14))
        sig += reed * w
    # Mechanical solenoid buzz click on engagement & release
    rattle = _bandpass_fft(rng.standard_normal(n), 700.0, 3600.0) * (0.22 * np.exp(-t / 0.015) + 0.05)
    buzz = _formant_eq(sig + rattle, peaks=((620.0, 2.4, 6.5), (1580.0, 2.8, 5.5)), hp_hz=95.0, lp_hz=5200.0)
    env = _adsr(n, 0.005, 0.03, 0.92, 0.11)
    core = _warm_saturate(buzz * 0.48, drive=2.4) * env
    left, right = _apply_room(core * 0.98, core * 1.02, "club", wet=0.24, tail_extra_s=0.24)
    return _normalize_stereo(left, right, peak_target=0.88)


def _synth_correct_chime() -> np.ndarray:
    """Warm broadcast TV game-show Correct! acoustic marimba + crystalline bell triad."""
    rng = np.random.default_rng(2025)
    dur = 1.45
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # Bright rising major 9th broadcast chime: G5 -> B5 -> D6 -> G6
    notes = (
        (0.00, 783.99, 0.36, 0.78),
        (0.085, 987.77, 0.48, 0.84),
        (0.17, 1174.66, 0.62, 0.92),
        (0.255, 1567.98, 0.50, 1.00),
    )
    for start_s, freq, pan, gain in notes:
        i0 = int(start_s * SAMPLE_RATE)
        m = n - i0
        # Rosewood marimba warm fundamental + vibraphone/bell crystal overtones
        tone = _struck_modal(
            m, freq,
            ratios=(1.0, 2.0, 3.98, 5.42),
            decays=(0.52, 0.34, 0.16, 0.09),
            amps=(1.0, 0.45, 0.18, 0.08),
            rng=rng, mallet_hz=4200.0, mallet_amp=0.16, mallet_tau=0.003,
        )
        _pan_add(left, right, i0, tone, pan=pan, gain=gain)

    left, right = _apply_room(left, right, "hall", wet=0.26, tail_extra_s=0.28)
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_countdown_tick() -> np.ndarray:
    """Crisp broadcast 3-2-1 woodblock/clock countdown ticks + resonant GO bell."""
    rng = np.random.default_rng(3210)
    dur = 2.60
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # 3 crisp wooden studio countdown pips (0.0s, 0.55s, 1.10s)
    for idx, t0 in enumerate((0.00, 0.55, 1.10)):
        i0 = int(t0 * SAMPLE_RATE)
        m = min(n - i0, int(0.32 * SAMPLE_RATE))
        f_pip = 880.0
        pip = _struck_modal(
            m, f_pip,
            ratios=(1.0, 2.71, 4.18),
            decays=(0.075, 0.032, 0.015),
            amps=(1.0, 0.35, 0.14),
            rng=rng, mallet_hz=3200.0, mallet_amp=0.28, mallet_tau=0.0025,
        )
        _pan_add(left, right, i0, pip, pan=0.45 + idx * 0.05, gain=0.86)

    # Bright octave-up GO chime at 1.65s!
    i_go = int(1.65 * SAMPLE_RATE)
    go_bell = _struck_modal(
        n - i_go, 1760.0,
        ratios=(1.0, 2.002, 2.756, 4.04),
        decays=(0.68, 0.36, 0.22, 0.11),
        amps=(1.0, 0.48, 0.22, 0.10),
        rng=rng, mallet_hz=5600.0, mallet_amp=0.24, mallet_tau=0.0028,
    )
    go_body = _struck_modal(
        n - i_go, 880.0, (1.0, 2.0), (0.58, 0.28), (0.65, 0.25),
        rng=rng, mallet_amp=0.0,
    )
    _pan_add(left, right, i_go, go_bell + go_body * 0.6, pan=0.50, gain=1.05)

    left, right = _apply_room(left, right, "club", wet=0.24, tail_extra_s=0.28)
    return _normalize_stereo(left, right, peak_target=0.87)


def _synth_level_up() -> np.ndarray:
    """Hi-fi acoustic mallet + crystal bell rising RPG fanfare with shimmering stereo chord."""
    rng = np.random.default_rng(7007)
    dur = 1.48
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    freqs = (523.25, 659.25, 783.99, 987.77, 1046.50, 1318.51, 1567.98)
    step = 0.082
    for idx, freq in enumerate(freqs):
        i0 = int(idx * step * SAMPLE_RATE)
        m = n - i0
        is_last = idx == len(freqs) - 1
        dec = (0.72, 0.42, 0.22, 0.12) if is_last else (0.18, 0.10, 0.05, 0.03)
        tone = _struck_modal(
            m, freq,
            ratios=(1.0, 2.0, 3.0, 4.02),
            decays=dec,
            amps=(1.0, 0.42, 0.18, 0.10),
            rng=rng, mallet_hz=4500.0, mallet_amp=0.14, mallet_tau=0.0022,
        )
        pan = 0.26 + 0.48 * (idx / max(1, len(freqs) - 1))
        _pan_add(left, right, i0, tone, pan=pan, gain=1.05 if is_last else 0.72)

    # Warm bass root C4 + G4 pad supporting the final sparkle note
    i_fin = int((len(freqs) - 1) * step * SAMPLE_RATE)
    m_fin = n - i_fin
    tf = np.arange(m_fin, dtype=np.float64) / SAMPLE_RATE
    pad = (np.sin(2.0 * math.pi * 261.63 * tf) + 0.65 * np.sin(2.0 * math.pi * 523.25 * tf)) * _adsr(m_fin, 0.02, 0.12, 0.6, 0.55)
    _pan_add(left, right, i_fin, pad, pan=0.50, gain=0.45)

    left, right = _apply_room(left, right, "hall", wet=0.30, tail_extra_s=0.32)
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_power_up() -> np.ndarray:
    """Lush rising energy-turbine + harmonic sparkle power-up swell."""
    rng = np.random.default_rng(9191)
    dur = 1.45
    t = _time_axis(dur)
    n = t.size

    # Exponentially rising harmonic turbine (160 Hz -> 1280 Hz)
    f_rise = 160.0 * (2.0 ** (3.0 * (t / dur) ** 1.15))
    ph1 = 2.0 * math.pi * np.cumsum(f_rise) / SAMPLE_RATE
    ph2 = 2.0 * math.pi * np.cumsum(f_rise * 1.498) / SAMPLE_RATE  # Rising fifth!
    core = 0.62 * _warm_brass_wave(ph1, harmonics=7, brightness=0.8) + 0.45 * np.sin(ph2)
    air = _pink_noise(rng, n) * 0.28
    sweep = _resonant_sweep(core + air, np.minimum(9500.0, f_rise * 2.2), q=2.8, mode="bandpass")
    env = _adsr(n, 0.06, 0.08, 0.90, 0.34)
    sig = _warm_saturate(sweep * env, drive=1.45)

    left = sig.copy()
    right = sig.copy()
    # Crystal chime lock-in at peak (0.98s)
    i_peak = int(0.98 * SAMPLE_RATE)
    spark = _struck_modal(
        n - i_peak, 1567.98, (1.0, 2.0, 3.01), (0.45, 0.24, 0.12), (1.0, 0.45, 0.20),
        rng=rng, mallet_hz=6400.0, mallet_amp=0.18,
    )
    _pan_add(left, right, i_peak, spark, pan=0.50, gain=0.85)
    left, right = _apply_room(left, right, "hall", wet=0.32, tail_extra_s=0.32)
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_studio_ding() -> np.ndarray:
    """Realistic struck bronze reception/broadcast bell (exact modal partials + mallet click)."""
    rng = np.random.default_rng(5150)
    dur = 1.65
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # Two-tone broadcast bell (E5 -> A5) using genuine bronze bell modal ratios
    chimes = ((0.00, 659.25, 0.42, 0.82), (0.19, 880.00, 0.58, 1.00))
    for start_s, freq, pan, gain in chimes:
        i0 = int(start_s * SAMPLE_RATE)
        m = n - i0
        bell = _struck_modal(
            m, freq,
            ratios=(1.0, 2.0, 2.756, 4.07, 5.404),
            decays=(0.68, 0.38, 0.24, 0.14, 0.075),
            amps=(1.0, 0.48, 0.24, 0.14, 0.07),
            rng=rng, mallet_hz=4800.0, mallet_amp=0.22, mallet_tau=0.003,
        )
        _pan_add(left, right, i0, bell, pan=pan, gain=gain)

    left, right = _apply_room(left, right, "booth", wet=0.24, tail_extra_s=0.26)
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_notification() -> np.ndarray:
    """Warm modern rosewood marimba + glass harmonic 2-note broadcast message ping."""
    rng = np.random.default_rng(8181)
    dur = 0.95
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # Warm woody marimba + subtle glass shimmer (C6 -> G6)
    for start_s, freq, pan, gain in ((0.00, 1046.50, 0.40, 0.85), (0.105, 1567.98, 0.60, 1.0)):
        i0 = int(start_s * SAMPLE_RATE)
        m = n - i0
        marimba = _struck_modal(
            m, freq,
            ratios=(1.0, 3.98, 9.2),  # Authentic tuned rosewood bar modes (1:4:9.2!)
            decays=(0.28, 0.06, 0.018),
            amps=(1.0, 0.26, 0.07),
            rng=rng, mallet_hz=2800.0, mallet_amp=0.14, mallet_tau=0.0032,
        )
        _pan_add(left, right, i0, marimba, pan=pan, gain=gain)

    left, right = _apply_room(left, right, "booth", wet=0.22, tail_extra_s=0.20)
    return _normalize_stereo(left, right, peak_target=0.85)


def _synth_doorbell() -> np.ndarray:
    """Authentic electromechanical two-bar tubular doorbell (Ding-Dong: E5 -> C5 + solenoid click)."""
    rng = np.random.default_rng(1212)
    dur = 1.95
    n = int(round(dur * SAMPLE_RATE))
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # Tubular brass chime bar ratios (1.0, 2.756, 5.404) + physical solenoid striker click
    for start_s, freq, pan in ((0.00, 659.25, 0.46), (0.46, 523.25, 0.54)):
        i0 = int(start_s * SAMPLE_RATE)
        m = n - i0
        bar = _struck_modal(
            m, freq,
            ratios=(1.0, 2.001, 2.756, 4.18, 5.404),
            decays=(0.88, 0.42, 0.26, 0.14, 0.08),
            amps=(1.0, 0.32, 0.28, 0.11, 0.06),
            rng=rng, mallet_hz=3600.0, mallet_amp=0.26, mallet_tau=0.0028,
        )
        _pan_add(left, right, i0, bar, pan=pan, gain=0.95)

    left, right = _apply_room(left, right, "club", wet=0.32, tail_extra_s=0.35)
    return _normalize_stereo(left, right, peak_target=0.86)


def _synth_drama_sting() -> np.ndarray:
    """Cinematic orchestral suspense stab: timpani slam + sforzando brass + bowed string cluster."""
    rng = np.random.default_rng(6661)
    dur = 1.95
    t = _time_axis(dur)
    n = t.size
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    # 1) Massive orchestral timpani + sub impact on beat 0
    timp = _tom_hit(rng, n, f0=73.42) * 1.25  # Low D2 timpani
    _pan_add(left, right, 0, timp, pan=0.46, gain=0.92)

    # 2) D diminished orchestral brass + bowed string tremolo cluster
    chord = (73.42, 110.00, 146.83, 174.61, 207.65, 246.94, 349.23, 415.30)
    trem = 1.0 + 0.14 * np.sin(2.0 * math.pi * 10.8 * t) * np.minimum(1.0, t / 0.18)
    for idx, freq in enumerate(chord):
        pan = 0.18 + 0.64 * (idx / max(1, len(chord) - 1))
        # Ensemble of 2 bowed/brass voices with rosin/breath air
        v = np.zeros(n, dtype=np.float64)
        for det in (-0.0032, 0.0030):
            ph = 2.0 * math.pi * (freq * (1.0 + det)) * t
            v += _warm_brass_wave(ph, harmonics=9, brightness=0.85 if idx >= 2 else 0.65) * 0.5
        weight = 1.05 if idx < 2 else 0.72
        _pan_add(left, right, 0, v * trem, pan=pan, gain=weight * 0.36)

    # Bow rosin / cymbal swell whisper
    rosin = _bandpass_fft(_pink_noise(rng, n), 1400.0, 5600.0) * _adsr(n, 0.02, 0.25, 0.35, 0.95) * 0.18
    left += rosin
    right += rosin * 0.95

    env = _adsr(n, 0.012, 0.28, 0.48, 1.15)
    left = _warm_saturate(left * env, drive=1.55)
    right = _warm_saturate(right * env, drive=1.55)
    left, right = _apply_room(left, right, "hall", wet=0.40, tail_extra_s=0.45)
    return _normalize_stereo(left, right, peak_target=0.88)


def _synth_cinematic_whoosh() -> np.ndarray:
    """Stereo Doppler air-rush cinematic whoosh with resonant filter pass-by & sub thump."""
    rng = np.random.default_rng(7474)
    dur = 1.35
    t = _time_axis(dur)
    n = t.size
    center = 0.48

    # Smooth stereo pan sweep left -> right across the listener
    pan_curve = np.clip((t - 0.10) / 0.85, 0.0, 1.0)
    air_l = _pink_noise(rng, n)
    air_r = _pink_noise(rng, n)
    # Resonant bandpass sweep rises into the pass-by peak, then Doppler-drops down!
    peak_bell = np.exp(-((t - center) / 0.24) ** 2)
    f_curve = 180.0 + 2650.0 * peak_bell * np.where(t < center, 1.05, 0.82)
    whoosh_l = _resonant_sweep(air_l, f_curve, q=1.8, mode="bandpass")
    whoosh_r = _resonant_sweep(air_r, f_curve * 1.03, q=1.8, mode="bandpass")

    # Deep sub-air pressure thump right at the pass-by apex
    sub_f = 95.0 - 48.0 * np.clip((t - (center - 0.15)) / 0.45, 0.0, 1.0)
    sub = np.sin(2.0 * math.pi * np.cumsum(sub_f) / SAMPLE_RATE) * np.exp(-((t - center) / 0.16) ** 2) * 0.55

    env = (peak_bell ** 0.72) * _adsr(n, 0.08, 0.10, 0.90, 0.42)
    gl = np.cos(pan_curve * math.pi * 0.5)
    gr = np.sin(pan_curve * math.pi * 0.5)
    left = (whoosh_l * (0.45 + 0.55 * gl) + sub) * env
    right = (whoosh_r * (0.45 + 0.55 * gr) + sub) * env
    left, right = _apply_room(left, right, "hall", wet=0.30, tail_extra_s=0.30)
    return _normalize_stereo(left, right, peak_target=0.87)


def _synth_laser_zap() -> np.ndarray:
    """Cinema sci-fi plasma blaster: punchy sub-kick + resonant FM sweep + canyon slapback."""
    rng = np.random.default_rng(1337)
    dur = 0.82
    t = _time_axis(dur)
    n = t.size
    # Rapid plasma frequency drop 3100 Hz -> 115 Hz + metallic ring modulation
    freq = 115.0 + 2980.0 * np.exp(-t / 0.052)
    fm = 1.0 + 0.24 * np.sin(2.0 * math.pi * 112.0 * t) * np.exp(-t / 0.10)
    phase = 2.0 * math.pi * np.cumsum(freq * fm) / SAMPLE_RATE
    plasma = (0.58 * np.sin(phase) + 0.42 * _warm_brass_wave(phase, harmonics=6, brightness=1.0)) * np.exp(-t / 0.16)
    # Tight punchy blaster recoil transient
    recoil = _tom_hit(rng, n, f0=85.0) * np.exp(-t / 0.06) * 0.65
    spark = _bandpass_fft(rng.standard_normal(n), 2800.0, 9500.0) * np.exp(-t / 0.014) * 0.35
    core = _warm_saturate(plasma + recoil + spark, drive=1.8)
    left, right = _apply_room(core * 0.96, core * 1.04, "stadium", wet=0.32, tail_extra_s=0.28)
    return _normalize_stereo(left, right, peak_target=0.87)


_SYNTH_REGISTRY = {
    "airhorn": _synth_airhorn,
    "applause": _synth_applause,
    "crowd_cheer": _synth_crowd_cheer,
    "victory": _synth_victory,
    "drumroll": _synth_drumroll,
    "cash_register": _synth_cash_register,
    "rimshot": _synth_rimshot,
    "sad_trombone": _synth_sad_trombone,
    "crickets": _synth_crickets,
    "boing": _synth_boing,
    "vine_boom": _synth_vine_boom,
    "laugh_pop": _synth_laugh_pop,
    "record_scratch": _synth_record_scratch,
    "buzzer": _synth_buzzer,
    "correct_chime": _synth_correct_chime,
    "countdown_tick": _synth_countdown_tick,
    "level_up": _synth_level_up,
    "power_up": _synth_power_up,
    "studio_ding": _synth_studio_ding,
    "notification": _synth_notification,
    "doorbell": _synth_doorbell,
    "drama_sting": _synth_drama_sting,
    "cinematic_whoosh": _synth_cinematic_whoosh,
    "laser_zap": _synth_laser_zap,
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
# 16-Voice Polyphonic Mixer with Smooth Soft-Limiting & Click-Free Stop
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
        self._fade_tail: np.ndarray | None = None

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

    def stop_all(self, *, fade_out_ms: float = 0.0) -> None:
        """Stop all active voices; optional short fade-out eliminates speaker pops."""
        with self._lock:
            fade_n = int(round(max(0.0, float(fade_out_ms)) * 0.001 * SAMPLE_RATE))
            if fade_n > 0 and self._voices:
                tail = np.zeros((fade_n, CHANNELS), dtype=np.float32)
                for voice in self._voices:
                    rem = voice.pcm.shape[0] - voice.offset
                    if rem <= 0:
                        continue
                    take = min(fade_n, rem)
                    tail[:take] += voice.pcm[voice.offset:voice.offset + take] * float(voice.gain)
                ramp = np.linspace(1.0, 0.0, fade_n, dtype=np.float32)[:, None]
                self._fade_tail = tail * ramp
            else:
                self._fade_tail = None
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
            if self._fade_tail is not None:
                take_f = min(frames, self._fade_tail.shape[0])
                if not muted and master_gain > 0.0 and take_f > 0:
                    out[:take_f] += self._fade_tail[:take_f]
                if take_f < self._fade_tail.shape[0]:
                    self._fade_tail = self._fade_tail[take_f:]
                else:
                    self._fade_tail = None
            if not self._voices and not np.any(out):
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
        self._preroll_remaining: int = 0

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
                # Give PipeWire/PulseAudio 40 ms to negotiate & open before sample 0 arrives
                self._preroll_remaining = PREROLL_BLOCKS if self._mon_volume is not None else 0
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
        self._preroll_remaining = 0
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
        zero_raw = np.zeros((BLOCK_FRAMES, CHANNELS), dtype=np.float32).tobytes()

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

            with self._lock:
                muted = self._muted
                appsrc = self._appsrc
                pipe = self._pipeline
                preroll = self._preroll_remaining
                if preroll > 0:
                    self._preroll_remaining = preroll - 1

            # Drain GStreamer bus errors/warnings so async sink errors don't silently
            # stall the soundboard or accumulate messages on the bus.
            if pipe is not None:
                bus = pipe.get_bus()
                if bus is not None:
                    while True:
                        msg = bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.WARNING)
                        if msg is None:
                            break
                        if msg.type == Gst.MessageType.ERROR:
                            err, _dbg = msg.parse_error()
                            self.last_error = str(err.message)
                            with self._lock:
                                self._teardown_pipeline_locked()
                            appsrc = None
                            break

            if preroll > 0:
                raw = zero_raw
                idle_blocks = 0
            elif self.mixer.active_count == 0:
                # Zero-allocation silence reuse during the idle tail!
                idle_blocks += 1
                raw = zero_raw
            else:
                block = self.mixer.render_block(BLOCK_FRAMES, master_gain=1.0, muted=muted)
                idle_blocks = 0
                raw = block.tobytes()

            if appsrc is not None:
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

        inflight = getattr(self, "_decoding_files", None)
        if inflight is None:
            inflight = set()
            self._decoding_files = inflight
        key_str = str(resolved)
        with self._lock:
            if key_str in inflight:
                return True
            inflight.add(key_str)

        def _decode_and_fire() -> None:
            try:
                pcm = self.cache.get_or_decode(resolved)
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
                return
            finally:
                with self._lock:
                    inflight.discard(key_str)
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
        self.mixer.stop_all(fade_out_ms=6.0)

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
    "PREROLL_BLOCKS",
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
