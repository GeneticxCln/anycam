"""Real-time Studio Voice Changer — 24 presets, NumPy DSP processor, and GStreamer FX rack.

Combines native C GStreamer elements (``pitch``, ``audioecho``, ``freeverb``)
with a zero-copy in-place NumPy pad-probe processor (``VoiceChangerProcessor``)
for ring-modulation Robot/Cyber, sweeping metallic Flanger, Chorus/Vocal Doubler,
Walkie-Talkie/Megaphone band-pass & overdrive, retro 8-Bit Bitcrusher, dark/bright
Tone shaping (Underwater / Radio DJ / Pixie), and Alien LFO vibrato.

- **0% CPU & 0 ms latency when Off:** No Voice Changer elements are inserted
  into the mic chain when disabled.
- **Zero-dropout live tuning:** Parameter sliders update element properties and
  processor state atomically in place without interrupting the mic stream.
- **Karaoke-ready:** Includes Studio Vocal and Karaoke Hall presets whose
  reverb, echo, and vocal doubler are directly reusable in Karaoke Mode.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import threading

import gi
import numpy as np

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from .model import VoiceChangerConfig  # noqa: E402
from .sources import caps_filter, make  # noqa: E402

Gst.init(None)

SAMPLE_RATE: int = 48_000


@dataclass(frozen=True)
class VoicePreset:
    key: str
    name: str
    icon: str
    color: str
    summary: str
    pitch_semitones: float = 0.0
    robot_depth: float = 0.0
    robot_hz: float = 65.0
    chorus_depth: float = 0.0
    flanger_depth: float = 0.0
    radio_amount: float = 0.0
    bitcrush: float = 0.0
    tone: float = 0.0
    alien_lfo: float = 0.0
    echo_intensity: float = 0.0
    echo_delay_ms: int = 180
    echo_feedback: float = 0.25
    reverb_level: float = 0.0
    reverb_room: float = 0.55
    mix: float = 1.0


VOICE_PRESETS: tuple[VoicePreset, ...] = (
    # Row 1 — Studio & Broadcast
    VoicePreset(
        key="off", name="Natural", icon="🎙️", color="#64748b",
        summary="Clean mic passthrough (0% CPU)",
    ),
    VoicePreset(
        key="studio_vocal", name="Studio Vocal", icon="🎤", color="#14b8a6",
        summary="Warm broadcast & singing polish",
        chorus_depth=0.20, tone=0.25, echo_intensity=0.12, echo_delay_ms=115,
        echo_feedback=0.14, reverb_level=0.26, reverb_room=0.52,
    ),
    VoicePreset(
        key="radio_dj", name="Radio Host", icon="🎧", color="#0ea5e9",
        summary="Punchy FM broadcast presence & warmth",
        pitch_semitones=-1.5, radio_amount=0.18, tone=0.45,
        reverb_level=0.10, reverb_room=0.32,
    ),
    # Row 2 — Deep, Boss & Villains
    VoicePreset(
        key="deep", name="Deep Voice", icon="🦁", color="#f97316",
        summary="Rich cinematic trailer baritone",
        pitch_semitones=-4.5, radio_amount=0.12, tone=-0.20,
        reverb_level=0.16, reverb_room=0.45,
    ),
    VoicePreset(
        key="titan", name="Giant Titan", icon="🗿", color="#b45309",
        summary="Massive booming colossal boss voice",
        pitch_semitones=-9.0, chorus_depth=0.35, tone=-0.35,
        echo_intensity=0.26, echo_delay_ms=220, echo_feedback=0.32,
        reverb_level=0.52, reverb_room=0.88,
    ),
    VoicePreset(
        key="darth_mask", name="Dark Trooper", icon="🪖", color="#475569",
        summary="Resonant sci-fi breather mask villain",
        pitch_semitones=-5.5, flanger_depth=0.52, radio_amount=0.48, tone=-0.28,
        echo_intensity=0.14, echo_delay_ms=34, echo_feedback=0.25,
        reverb_level=0.22, reverb_room=0.48,
    ),
    # Row 3 — Horror & Fantasy Monsters
    VoicePreset(
        key="monster", name="Monster", icon="👹", color="#dc2626",
        summary="Dark low boss & beast growl",
        pitch_semitones=-7.5, robot_depth=0.35, robot_hz=36.0,
        radio_amount=0.32, echo_intensity=0.18, echo_delay_ms=140,
        echo_feedback=0.28, reverb_level=0.38, reverb_room=0.78,
    ),
    VoicePreset(
        key="demon", name="Demon Lord", icon="😈", color="#991b1b",
        summary="Infernal flanged underworld voice",
        pitch_semitones=-8.5, robot_depth=0.28, robot_hz=28.0,
        flanger_depth=0.72, chorus_depth=0.40, tone=-0.25,
        echo_intensity=0.32, echo_delay_ms=185, echo_feedback=0.40,
        reverb_level=0.58, reverb_room=0.90,
    ),
    VoicePreset(
        key="ghost", name="Phantom Ghost", icon="👻", color="#a78bfa",
        summary="Eerie haunting whisper & cathedral tail",
        pitch_semitones=1.5, flanger_depth=0.65, chorus_depth=0.55, tone=-0.42,
        echo_intensity=0.42, echo_delay_ms=260, echo_feedback=0.48,
        reverb_level=0.74, reverb_room=0.94,
    ),
    # Row 4 — High Pitch & Comedy
    VoicePreset(
        key="chipmunk", name="Chipmunk", icon="🐿️", color="#eab308",
        summary="High-pitched comedy cartoon voice",
        pitch_semitones=7.5, chorus_depth=0.10, tone=0.25,
    ),
    VoicePreset(
        key="helium", name="Helium", icon="🎈", color="#fb7185",
        summary="Ultra-high squeaky party balloon voice",
        pitch_semitones=10.5, tone=0.55, chorus_depth=0.08,
    ),
    VoicePreset(
        key="fairy", name="Pixie / Elf", icon="🧚", color="#f472b6",
        summary="Sparkling bright magical voice",
        pitch_semitones=5.5, chorus_depth=0.38, tone=0.50,
        echo_intensity=0.20, echo_delay_ms=160, echo_feedback=0.28,
        reverb_level=0.40, reverb_room=0.70,
    ),
    # Row 5 — Robots, Cyber & Retro Gaming
    VoicePreset(
        key="robot", name="Robot", icon="🤖", color="#06b6d4",
        summary="Metallic android & cyber vocoder",
        pitch_semitones=-1.0, robot_depth=0.82, robot_hz=72.0,
        echo_intensity=0.28, echo_delay_ms=26, echo_feedback=0.42,
    ),
    VoicePreset(
        key="cyborg", name="Cyborg Mech", icon="🦾", color="#0284c7",
        summary="Heavy metallic Transformer mech voice",
        pitch_semitones=-3.5, robot_depth=0.52, robot_hz=54.0,
        flanger_depth=0.82, radio_amount=0.30,
        echo_intensity=0.24, echo_delay_ms=32, echo_feedback=0.45,
    ),
    VoicePreset(
        key="retro_8bit", name="8-Bit Gamer", icon="🕹️", color="#10b981",
        summary="Crunchy retro console bitcrushed voice",
        pitch_semitones=1.0, bitcrush=0.82, radio_amount=0.25, tone=0.30,
    ),
    # Row 6 — Comms, Radio & PA
    VoicePreset(
        key="walkie_talkie", name="Walkie-Talkie", icon="📻", color="#22c55e",
        summary="Tactical comms & vintage radio",
        radio_amount=0.82, echo_intensity=0.06, echo_delay_ms=45, echo_feedback=0.10,
    ),
    VoicePreset(
        key="pilot", name="Cockpit Pilot", icon="✈️", color="#38bdf8",
        summary="Crisp aviation intercom headset",
        radio_amount=0.72, bitcrush=0.20, tone=0.35,
        reverb_level=0.08, reverb_room=0.25,
    ),
    VoicePreset(
        key="telephone", name="Old Phone", icon="☎️", color="#84cc16",
        summary="Narrow-band vintage landline call",
        radio_amount=0.95, bitcrush=0.28, tone=-0.15,
    ),
    # Row 7 — PA, Underwater & Sci-Fi
    VoicePreset(
        key="megaphone", name="Megaphone", icon="📢", color="#f59e0b",
        summary="Stadium PA & bullhorn announcer",
        pitch_semitones=0.5, radio_amount=0.92, tone=0.40,
        echo_intensity=0.28, echo_delay_ms=165, echo_feedback=0.26,
        reverb_level=0.22, reverb_room=0.68,
    ),
    VoicePreset(
        key="underwater", name="Underwater", icon="🤿", color="#0891b2",
        summary="Bubbly submerged scuba mask resonance",
        pitch_semitones=-1.5, flanger_depth=0.55, alien_lfo=0.38, tone=-0.88,
        reverb_level=0.34, reverb_room=0.62,
    ),
    VoicePreset(
        key="alien", name="Alien", icon="👽", color="#a855f7",
        summary="Warbling sci-fi transmission",
        pitch_semitones=3.0, robot_depth=0.42, robot_hz=95.0,
        chorus_depth=0.45, flanger_depth=0.40, alien_lfo=0.85,
        echo_intensity=0.24, echo_delay_ms=130, echo_feedback=0.34,
    ),
    # Row 8 — Spaces & Singing
    VoicePreset(
        key="cave_echo", name="Cave Echo", icon="🦇", color="#6366f1",
        summary="Deep canyon repeating echoes",
        pitch_semitones=-1.5, tone=-0.15, echo_intensity=0.58,
        echo_delay_ms=340, echo_feedback=0.52, reverb_level=0.45, reverb_room=0.84,
    ),
    VoicePreset(
        key="cathedral", name="Cathedral", icon="🏛️", color="#8b5cf6",
        summary="Epic grand hall resonance",
        chorus_depth=0.16, echo_intensity=0.22, echo_delay_ms=230,
        echo_feedback=0.30, reverb_level=0.64, reverb_room=0.92,
    ),
    VoicePreset(
        key="karaoke_hall", name="Karaoke Hall", icon="🌟", color="#ec4899",
        summary="Concert stage vocal doubler & reverb",
        chorus_depth=0.32, tone=0.20, echo_intensity=0.24, echo_delay_ms=180,
        echo_feedback=0.24, reverb_level=0.42, reverb_room=0.72,
    ),
)

PRESET_BY_KEY: dict[str, VoicePreset] = {p.key: p for p in VOICE_PRESETS}


def apply_preset_to_config(cfg: VoiceChangerConfig, preset_key: str) -> VoicePreset:
    """Copy a built-in preset's parameters onto ``cfg`` and enable/disable cleanly."""
    clean = (preset_key or "off").strip().lower()
    preset = PRESET_BY_KEY.get(clean)
    if preset is None:
        for candidate in VOICE_PRESETS:
            if candidate.name.lower() == clean:
                preset = candidate
                break
    if preset is None:
        preset = PRESET_BY_KEY["off"]
    cfg.preset = preset.key
    cfg.enabled = preset.key != "off"
    cfg.pitch_semitones = preset.pitch_semitones
    cfg.robot_depth = preset.robot_depth
    cfg.robot_hz = preset.robot_hz
    cfg.chorus_depth = preset.chorus_depth
    cfg.flanger_depth = preset.flanger_depth
    cfg.radio_amount = preset.radio_amount
    cfg.bitcrush = preset.bitcrush
    cfg.tone = preset.tone
    cfg.alien_lfo = preset.alien_lfo
    cfg.echo_intensity = preset.echo_intensity
    cfg.echo_delay_ms = preset.echo_delay_ms
    cfg.echo_feedback = preset.echo_feedback
    cfg.reverb_level = preset.reverb_level
    cfg.reverb_room = preset.reverb_room
    cfg.mix = preset.mix
    return preset


def voice_changer_active(cfg: VoiceChangerConfig | None) -> bool:
    """Whether ``cfg`` requests active voice processing."""
    if cfg is None or not bool(getattr(cfg, "enabled", False)):
        return False
    if str(getattr(cfg, "preset", "off")).strip().lower() == "off":
        return False
    return True


def available_plugins() -> dict[str, bool]:
    """Report which optional GStreamer C voice plugins are installed."""
    return {
        "pitch": Gst.ElementFactory.find("pitch") is not None,
        "audioecho": Gst.ElementFactory.find("audioecho") is not None,
        "freeverb": Gst.ElementFactory.find("freeverb") is not None,
    }


# ---------------------------------------------------------------------------
# Stateful Real-Time NumPy Voice DSP Processor (48 kHz mono F32LE)
# ---------------------------------------------------------------------------

def _make_bandpass_fir(sample_rate: int = SAMPLE_RATE,
                       low_hz: float = 380.0,
                       high_hz: float = 2900.0,
                       taps: int = 63) -> np.ndarray:
    """Linear-phase windowed-sinc band-pass FIR kernel for crisp radio/megaphone FX."""
    n = np.arange(taps, dtype=np.float64) - (taps - 1) / 2.0
    fc_hi = high_hz / float(sample_rate)
    fc_lo = low_hz / float(sample_rate)
    h_hi = 2.0 * fc_hi * np.sinc(2.0 * fc_hi * n)
    h_lo = 2.0 * fc_lo * np.sinc(2.0 * fc_lo * n)
    bp = (h_hi - h_lo) * np.blackman(taps)
    f_mid = 1100.0 / float(sample_rate)
    resp = np.abs(np.sum(bp * np.exp(-2j * np.pi * f_mid * np.arange(taps))))
    if resp > 1e-6:
        bp /= resp
    return bp.astype(np.float32)


def _make_lowpass_fir(sample_rate: int = SAMPLE_RATE,
                      cutoff_hz: float = 700.0,
                      taps: int = 31) -> np.ndarray:
    """Linear-phase windowed-sinc low-pass FIR for dark/underwater & bright shelf tilt."""
    n = np.arange(taps, dtype=np.float64) - (taps - 1) / 2.0
    fc = cutoff_hz / float(sample_rate)
    lp = 2.0 * fc * np.sinc(2.0 * fc * n) * np.blackman(taps)
    s = float(np.sum(lp))
    if abs(s) > 1e-6:
        lp /= s
    return lp.astype(np.float32)


class VoiceChangerProcessor:
    """Streaming 48 kHz mono F32LE in-place voice effect processor.

    Handles Radio/Megaphone band-pass + overdrive, Tone dark/bright tilt,
    retro 8-bit Bitcrusher, Robot ring modulation, metallic sweeping Flanger,
    Alien LFO pitch/tremolo wobble, Chorus/Vocal Doubler, wet/dry mix, and
    smooth soft-limiting. All state persists continuously across chunks.
    """

    def __init__(self, cfg: VoiceChangerConfig | None = None,
                 sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = max(8_000, int(sample_rate))
        self._lock = threading.Lock()
        self._bp_kernel = _make_bandpass_fir(self.sample_rate)
        self._bp_tail = np.zeros(len(self._bp_kernel) - 1, dtype=np.float32)
        self._bp_delay = (len(self._bp_kernel) - 1) // 2
        self._radio_dry_tail = np.zeros(self._bp_delay, dtype=np.float32)

        # Tone shaping FIR (dark/underwater LP + bright presence HP complement)
        self._tone_lp_kernel = _make_lowpass_fir(self.sample_rate, cutoff_hz=680.0, taps=31)
        self._tone_lp_tail = np.zeros(len(self._tone_lp_kernel) - 1, dtype=np.float32)
        self._tone_delay = (len(self._tone_lp_kernel) - 1) // 2
        self._tone_dry_tail = np.zeros(self._tone_delay, dtype=np.float32)

        # Persistent circular ring buffer (~170 ms) for flanger, chorus & alien LFO
        self._ring_size = 8192
        self._ring = np.zeros(self._ring_size, dtype=np.float32)
        self._ring_pos = 0

        # Continuous phase accumulators (radians)
        self._robot_phase = 0.0
        self._flanger_phase = 0.0
        self._chorus_phase1 = 0.0
        self._chorus_phase2 = 1.7
        self._alien_phase = 0.0

        # Live parameters
        self.robot_depth = 0.0
        self.robot_hz = 65.0
        self.chorus_depth = 0.0
        self.flanger_depth = 0.0
        self.radio_amount = 0.0
        self.bitcrush = 0.0
        self.tone = 0.0
        self.alien_lfo = 0.0
        self.mix = 1.0
        if cfg is not None:
            self.update_from_config(cfg)

    def update_from_config(self, cfg: VoiceChangerConfig) -> None:
        with self._lock:
            old_radio = self.radio_amount
            old_tone = self.tone
            old_ring_on = (self.flanger_depth > 1e-4 or self.chorus_depth > 1e-4 or self.alien_lfo > 1e-4)
            self.robot_depth = max(0.0, min(1.0, float(cfg.robot_depth)))
            self.robot_hz = max(20.0, min(180.0, float(cfg.robot_hz)))
            self.chorus_depth = max(0.0, min(1.0, float(cfg.chorus_depth)))
            self.flanger_depth = max(0.0, min(1.0, float(getattr(cfg, "flanger_depth", 0.0))))
            self.radio_amount = max(0.0, min(1.0, float(cfg.radio_amount)))
            self.bitcrush = max(0.0, min(1.0, float(getattr(cfg, "bitcrush", 0.0))))
            self.tone = max(-1.0, min(1.0, float(getattr(cfg, "tone", 0.0))))
            self.alien_lfo = max(0.0, min(1.0, float(cfg.alien_lfo)))
            self.mix = max(0.0, min(1.0, float(cfg.mix)))
            # Flush stale filter tails/ring buffer when an inactive stage turns ON (prevents pops).
            if old_radio <= 1e-4 and self.radio_amount > 1e-4:
                self._bp_tail.fill(0.0)
                self._radio_dry_tail.fill(0.0)
            if abs(old_tone) <= 1e-4 and abs(self.tone) > 1e-4:
                self._tone_lp_tail.fill(0.0)
                self._tone_dry_tail.fill(0.0)
            new_ring_on = (self.flanger_depth > 1e-4 or self.chorus_depth > 1e-4 or self.alien_lfo > 1e-4)
            if not old_ring_on and new_ring_on:
                self._ring.fill(0.0)

    def _read_ring_modulated(self, n: int, write_start: int,
                             delay_samples: np.ndarray) -> np.ndarray:
        """Linearly interpolated fractional lookup from the circular ring buffer."""
        idx = (write_start + np.arange(n, dtype=np.float32) - delay_samples) % self._ring_size
        i0 = np.floor(idx).astype(np.int32)
        i1 = (i0 + 1) % self._ring_size
        frac = idx - i0
        return self._ring[i0] * (1.0 - frac) + self._ring[i1] * frac

    def process_chunk(self, samples: np.ndarray) -> np.ndarray:
        """Process a 1-D float32 mono buffer and return same-length processed audio."""
        n = int(samples.size)
        if n == 0:
            return samples
        dry = np.nan_to_num(
            samples.astype(np.float32, copy=False), nan=0.0, posinf=0.0, neginf=0.0,
        )
        with self._lock:
            robot_depth = self.robot_depth
            robot_hz = self.robot_hz
            chorus_depth = self.chorus_depth
            flanger_depth = self.flanger_depth
            radio_amount = self.radio_amount
            bitcrush = self.bitcrush
            tone = self.tone
            alien_lfo = self.alien_lfo
            mix = self.mix

        if (mix <= 1e-4 or (robot_depth <= 1e-4 and chorus_depth <= 1e-4
                            and flanger_depth <= 1e-4 and radio_amount <= 1e-4
                            and bitcrush <= 1e-4 and abs(tone) <= 1e-4
                            and alien_lfo <= 1e-4)):
            return dry

        sig = dry.copy()
        sr = float(self.sample_rate)

        # 1) Radio / Walkie-Talkie / Megaphone band-pass + warm/crunchy saturation
        if radio_amount > 1e-4:
            padded = np.concatenate((self._bp_tail, sig))
            self._bp_tail = padded[-(len(self._bp_kernel) - 1):].copy()
            bp = np.convolve(padded, self._bp_kernel, mode="valid").astype(np.float32)
            drive = 1.0 + 6.5 * radio_amount
            driven = np.tanh(bp * drive) / math.tanh(drive)
            if self._bp_delay > 0:
                dry_padded = np.concatenate((self._radio_dry_tail, sig))
                self._radio_dry_tail = dry_padded[-self._bp_delay:].copy()
                sig_aligned = dry_padded[:n]
            else:
                sig_aligned = sig
            sig = sig_aligned * (1.0 - radio_amount) + driven * radio_amount

        # 2) Dark / Underwater LP or Bright Presence Shelf Tilt (phase-aligned FIR)
        if abs(tone) > 1e-4:
            tpadded = np.concatenate((self._tone_lp_tail, sig))
            self._tone_lp_tail = tpadded[-(len(self._tone_lp_kernel) - 1):].copy()
            lp = np.convolve(tpadded, self._tone_lp_kernel, mode="valid").astype(np.float32)
            if self._tone_delay > 0:
                tdry = np.concatenate((self._tone_dry_tail, sig))
                self._tone_dry_tail = tdry[-self._tone_delay:].copy()
                t_aligned = tdry[:n]
            else:
                t_aligned = sig
            if tone < 0.0:
                amt = -tone
                sig = t_aligned * (1.0 - amt) + lp * amt
            else:
                # High-frequency presence lift = aligned + tone * (aligned - lp)
                hp = t_aligned - lp
                sig = t_aligned + hp * (tone * 0.85)

        # 3) Retro 8-bit Bitcrusher (sample-rate decimation + quantization)
        if bitcrush > 1e-4:
            hold = max(1, 1 + int(round(bitcrush * 10.0)))
            levels = max(8.0, 96.0 * (1.0 - 0.88 * bitcrush))
            if hold > 1:
                idx_q = (np.arange(n) // hold) * hold
                crushed = sig[idx_q]
            else:
                crushed = sig
            crushed = np.round(crushed * levels) / levels
            sig = sig * (1.0 - bitcrush) + crushed.astype(np.float32) * bitcrush

        # 4) Robot / Cyber ring modulator (continuous phase)
        if robot_depth > 1e-4:
            step = 2.0 * math.pi * robot_hz / sr
            ph = self._robot_phase + step * np.arange(n, dtype=np.float64)
            self._robot_phase = float((self._robot_phase + step * n) % (2.0 * math.pi))
            carrier = (0.78 * np.sin(ph) + 0.22 * np.sin(2.0 * ph)).astype(np.float32)
            modded = sig * carrier * 1.35
            sig = sig * (1.0 - robot_depth) + modded * robot_depth

        # 5) Write into circular ring buffer for flanger, alien LFO & chorus
        if flanger_depth > 1e-4 or chorus_depth > 1e-4 or alien_lfo > 1e-4:
            write_start = self._ring_pos
            end = write_start + n
            if end <= self._ring_size:
                self._ring[write_start:end] = sig
            else:
                first = self._ring_size - write_start
                self._ring[write_start:] = sig[:first]
                rem = n - first
                if rem <= self._ring_size:
                    self._ring[:rem] = sig[first:]
                else:
                    self._ring[:] = sig[-self._ring_size:]
            self._ring_pos = end % self._ring_size

            # 5a) Metallic sweeping Flanger (1.8..6.8 ms comb sweep -> Cyborg/Demon/Ghost/Darth)
            if flanger_depth > 1e-4:
                fl_step = 2.0 * math.pi * 0.65 / sr
                fph = self._flanger_phase + fl_step * np.arange(n, dtype=np.float64)
                self._flanger_phase = float((self._flanger_phase + fl_step * n) % (2.0 * math.pi))
                d_ms = 3.8 + 2.4 * np.sin(fph)
                d_s = (d_ms * 0.001 * sr).astype(np.float32)
                flanged = self._read_ring_modulated(n, write_start, d_s)
                sig = sig * (1.0 - 0.30 * flanger_depth) + flanged * (0.68 * flanger_depth)

            # 5b) Alien / Sci-Fi LFO wobble (vibrato + rapid tremolo)
            if alien_lfo > 1e-4:
                lfo_step = 2.0 * math.pi * 8.2 / sr
                aph = self._alien_phase + lfo_step * np.arange(n, dtype=np.float64)
                self._alien_phase = float((self._alien_phase + lfo_step * n) % (2.0 * math.pi))
                delay_ms = 7.0 + 4.5 * alien_lfo * np.sin(aph)
                delay_s = (delay_ms * 0.001 * sr).astype(np.float32)
                wobbled = self._read_ring_modulated(n, write_start, delay_s)
                trem = (1.0 - 0.30 * alien_lfo + 0.30 * alien_lfo * np.sin(aph * 1.6)).astype(np.float32)
                sig = sig * (1.0 - alien_lfo) + (wobbled * trem) * alien_lfo

            # 5c) Lush Chorus / Vocal Doubler (dual detuned slow LFO taps)
            if chorus_depth > 1e-4:
                s1 = 2.0 * math.pi * 0.75 / sr
                s2 = 2.0 * math.pi * 1.22 / sr
                p1 = self._chorus_phase1 + s1 * np.arange(n, dtype=np.float64)
                p2 = self._chorus_phase2 + s2 * np.arange(n, dtype=np.float64)
                self._chorus_phase1 = float((self._chorus_phase1 + s1 * n) % (2.0 * math.pi))
                self._chorus_phase2 = float((self._chorus_phase2 + s2 * n) % (2.0 * math.pi))
                d1 = ((14.0 + 3.5 * np.sin(p1)) * 0.001 * sr).astype(np.float32)
                d2 = ((23.0 + 4.5 * np.sin(p2)) * 0.001 * sr).astype(np.float32)
                v1 = self._read_ring_modulated(n, write_start, d1)
                v2 = self._read_ring_modulated(n, write_start, d2)
                doubled = 0.5 * (v1 + v2)
                sig = sig * (1.0 - 0.35 * chorus_depth) + doubled * (0.65 * chorus_depth)

        # 6) Global wet/dry blend + transparent soft-limiting above 0.85
        out = dry * (1.0 - mix) + sig * mix
        abs_x = np.abs(out)
        over = abs_x > 0.85
        if np.any(over):
            headroom = 0.13
            out = out.copy()
            out[over] = np.sign(out[over]) * (0.85 + headroom * np.tanh((abs_x[over] - 0.85) / headroom))
        return np.ascontiguousarray(out, dtype=np.float32)


# ---------------------------------------------------------------------------
# Live GStreamer Voice Changer Rack (zero-dropout live updates)
# ---------------------------------------------------------------------------

class VoiceChangerRack:
    """Holds live references to the active Voice Changer GStreamer chain."""

    def __init__(self, cfg: VoiceChangerConfig, prefix: str = "mic_vc") -> None:
        self.prefix = prefix
        self.processor = VoiceChangerProcessor(cfg, sample_rate=SAMPLE_RATE)
        self.pitch_el: Gst.Element | None = None
        self.echo_el: Gst.Element | None = None
        self.reverb_el: Gst.Element | None = None
        self.elements: list[Gst.Element] = []
        self._build(cfg)

    def _build(self, cfg: VoiceChangerConfig) -> None:
        conv_in = make("audioconvert", f"{self.prefix}_conv_in")
        res_in = make("audioresample", f"{self.prefix}_res_in")
        caps = caps_filter(
            f"audio/x-raw,format=F32LE,layout=interleaved,rate={SAMPLE_RATE},channels=1",
            f"{self.prefix}_caps",
        )
        chain: list[Gst.Element] = [conv_in, res_in, caps]

        # 1) Real-time pitch shift (GStreamer SoundTouch C++ plugin)
        if Gst.ElementFactory.find("pitch") is not None:
            pitch_el = make("pitch", f"{self.prefix}_pitch")
            pitch_el.set_property("tempo", 1.0)
            pitch_el.set_property("rate", 1.0)
            self.pitch_el = pitch_el
            chain.append(pitch_el)

        # 2) Zero-copy in-place NumPy DSP pad probe
        ident = make("identity", f"{self.prefix}_dsp")
        src_pad = ident.get_static_pad("src")
        if src_pad is not None:
            processor = self.processor

            def _on_buffer(_pad, info):
                try:
                    buf = info.get_buffer()
                    if buf is None:
                        return Gst.PadProbeReturn.OK
                    ok, mapped = buf.map(Gst.MapFlags.READ)
                    if not ok:
                        return Gst.PadProbeReturn.OK
                    try:
                        n_samples = len(mapped.data) // 4
                        if n_samples <= 0:
                            return Gst.PadProbeReturn.OK
                        arr = np.frombuffer(mapped.data, dtype=np.float32, count=n_samples).copy()
                    finally:
                        buf.unmap(mapped)
                    processed = processor.process_chunk(arr)
                    payload = processed.tobytes()
                    if buf.mini_object.is_writable() and buf.is_all_memory_writable():
                        buf.fill(0, payload)
                    else:
                        setter = getattr(info, "set_buffer", None)
                        if setter is not None:
                            out = buf.copy_deep()
                            out.fill(0, payload)
                            setter(out)
                except Exception:  # noqa: BLE001 - never break mic audio thread
                    pass
                return Gst.PadProbeReturn.OK

            src_pad.add_probe(Gst.PadProbeType.BUFFER, _on_buffer)
        chain.append(ident)

        # 3) Real-time delay / echo (GStreamer C audioecho)
        if Gst.ElementFactory.find("audioecho") is not None:
            echo_el = make("audioecho", f"{self.prefix}_echo")
            echo_el.set_property("max-delay", 700 * Gst.MSECOND)
            self.echo_el = echo_el
            chain.append(echo_el)

        # 4) Real-time studio / cathedral / karaoke reverb (GStreamer C freeverb)
        if Gst.ElementFactory.find("freeverb") is not None:
            rev_el = make("freeverb", f"{self.prefix}_reverb")
            rev_el.set_property("damping", 0.45)
            rev_el.set_property("width", 0.85)
            self.reverb_el = rev_el
            chain.append(rev_el)

        self.elements = chain
        self.apply(cfg)

    def apply(self, cfg: VoiceChangerConfig) -> None:
        """Update every Voice Changer parameter atomically in place (zero dropout)."""
        self.processor.update_from_config(cfg)
        mix = max(0.0, min(1.0, float(cfg.mix)))

        if self.pitch_el is not None:
            st = max(-12.0, min(12.0, float(cfg.pitch_semitones))) * mix
            ratio = float(2.0 ** (st / 12.0))
            self.pitch_el.set_property("pitch", max(0.5, min(2.0, ratio)))

        if self.echo_el is not None:
            delay_ms = max(20, min(600, int(cfg.echo_delay_ms)))
            intensity = max(0.0, min(0.95, float(cfg.echo_intensity) * mix))
            feedback = max(0.0, min(0.78, float(cfg.echo_feedback)))
            self.echo_el.set_property("delay", delay_ms * Gst.MSECOND)
            self.echo_el.set_property("intensity", intensity)
            self.echo_el.set_property("feedback", feedback)

        if self.reverb_el is not None:
            level = max(0.0, min(1.0, float(cfg.reverb_level) * mix))
            room = max(0.1, min(0.98, float(cfg.reverb_room)))
            self.reverb_el.set_property("room-size", room)
            self.reverb_el.set_property("level", level)


def describe(cfg: VoiceChangerConfig | None) -> str:
    if not voice_changer_active(cfg):
        return ""
    assert cfg is not None
    preset = PRESET_BY_KEY.get(cfg.preset)
    if preset is not None and preset.key != "off":
        return f"voice: {preset.name.lower()}"
    return "voice: custom"


# ---------------------------------------------------------------------------
# Instant Live Audition (runs a vocal test phrase through the REAL Gst rack)
# ---------------------------------------------------------------------------

_AUDITION_LOCK = threading.Lock()
_AUDITION_PIPELINE: Gst.Pipeline | None = None


@lru_cache(maxsize=2)
def synthesize_test_vocal(sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Synthesize a ~1.5 s human-formant 3-syllable vocal phrase for live Voice FX audition."""
    dur = 1.50
    n = int(sample_rate * dur)
    t = np.arange(n, dtype=np.float64) / float(sample_rate)

    # Natural speaking fundamental contour (145 -> 178 -> 152 -> 128 Hz + gentle vibrato)
    f0 = np.interp(
        t,
        [0.0, 0.25, 0.45, 0.55, 0.85, 1.00, 1.12, 1.42, 1.50],
        [142.0, 178.0, 160.0, 148.0, 168.0, 146.0, 156.0, 126.0, 122.0],
    ) + 2.2 * np.sin(2.0 * math.pi * 5.4 * t)
    phase = 2.0 * math.pi * np.cumsum(f0) / float(sample_rate)

    # Glottal pulse train (rich harmonics 1..14 with natural 1/k^1.2 spectral tilt)
    glottal = np.zeros(n, dtype=np.float64)
    for k in range(1, 15):
        glottal += np.sin(k * phase) / (k ** 1.15)
    glottal *= 0.28

    # Add light breathiness for natural vocal realism
    rng = np.random.default_rng(2026)
    breath = rng.standard_normal(n) * 0.025

    # 3 distinct vocal syllables with smooth envelopes & shifting vowel formants
    # Syllable 1: "Ah" (0.04..0.44), Syllable 2: "Oh" (0.52..0.92), Syllable 3: "Ee" (1.02..1.44)
    syllables = [
        (0.04, 0.44, [(730.0, 90.0, 1.0), (1120.0, 120.0, 0.72), (2550.0, 180.0, 0.30)]),
        (0.52, 0.92, [(500.0, 80.0, 1.0), (880.0, 110.0, 0.65), (2420.0, 180.0, 0.25)]),
        (1.02, 1.44, [(320.0, 70.0, 0.9), (2250.0, 140.0, 0.75), (3000.0, 200.0, 0.35)]),
    ]
    raw = glottal + breath
    out = np.zeros(n, dtype=np.float64)
    for t0, t1, formants in syllables:
        i0 = int(t0 * sample_rate)
        i1 = min(n, int(t1 * sample_rate))
        m = i1 - i0
        if m <= 64:
            continue
        seg = raw[i0:i1]
        # Smooth attack/release syllable envelope
        env = np.ones(m, dtype=np.float64)
        atk = min(m // 4, int(0.035 * sample_rate))
        rel = min(m // 3, int(0.070 * sample_rate))
        if atk > 0:
            env[:atk] = 0.5 * (1.0 - np.cos(math.pi * np.arange(atk) / atk))
        if rel > 0:
            env[-rel:] = 0.5 * (1.0 + np.cos(math.pi * np.arange(rel) / rel))

        # Shape segment in frequency domain with 3 vocal formant resonators
        spec = np.fft.rfft(seg)
        freqs = np.fft.rfftfreq(m, 1.0 / float(sample_rate))
        resp = np.zeros_like(freqs)
        for fc, bw, gain in formants:
            resp += gain / np.sqrt(1.0 + ((freqs - fc) / (bw * 0.5)) ** 2)
        # Gentle high-pass below 80 Hz
        resp *= np.clip((freqs - 65.0) / 45.0, 0.0, 1.0)
        shaped = np.fft.irfft(spec * resp, n=m)
        peak = float(np.max(np.abs(shaped)))
        if peak > 1e-6:
            shaped = shaped * (0.62 / peak)
        out[i0:i1] += shaped * env

    return np.ascontiguousarray(out, dtype=np.float32)


def stop_audition() -> None:
    """Stop any currently playing Voice FX audition immediately."""
    global _AUDITION_PIPELINE
    with _AUDITION_LOCK:
        pipe = _AUDITION_PIPELINE
        _AUDITION_PIPELINE = None
    if pipe is not None:
        try:
            pipe.set_state(Gst.State.NULL)
        except Exception:  # noqa: BLE001
            pass


def audition_voice_preset(cfg: VoiceChangerConfig, device: str = "") -> bool:
    """Play a ~1.5 s vocal phrase through the REAL live VoiceChangerRack to headphones/speakers."""
    stop_audition()
    if Gst.ElementFactory.find("appsrc") is None:
        return False
    sink_factory = "pulsesink" if Gst.ElementFactory.find("pulsesink") is not None else "autoaudiosink"
    if Gst.ElementFactory.find(sink_factory) is None:
        return False

    cfg_copy = VoiceChangerConfig.from_dict(cfg.to_dict())
    samples = synthesize_test_vocal(SAMPLE_RATE)
    # Append 0.75 s silence tail so echo & reverb tails ring out naturally
    tail = np.zeros(int(SAMPLE_RATE * 0.75), dtype=np.float32)
    full = np.concatenate((samples, tail))

    pipe = Gst.Pipeline.new("vc_audition_pipe")
    appsrc = make("appsrc", "vc_aud_src")
    appsrc.set_property("format", Gst.Format.TIME)
    appsrc.set_property("is-live", False)
    appsrc.set_property(
        "caps",
        Gst.Caps.from_string(
            f"audio/x-raw,format=F32LE,layout=interleaved,rate={SAMPLE_RATE},channels=1"
        ),
    )

    chain: list[Gst.Element] = [appsrc]
    if voice_changer_active(cfg_copy):
        rack = VoiceChangerRack(cfg_copy, prefix="vc_aud")
        chain.extend(rack.elements)

    conv = make("audioconvert", "vc_aud_conv")
    res = make("audioresample", "vc_aud_res")
    sink = make(sink_factory, "vc_aud_sink")
    if sink_factory == "pulsesink":
        clean_dev = (device or "").strip()
        if clean_dev and clean_dev != "default":
            try:
                sink.set_property("device", clean_dev)
            except Exception:  # noqa: BLE001
                pass
    chain.extend([conv, res, sink])

    for el in chain:
        pipe.add(el)
    for a, b in zip(chain, chain[1:]):
        if not a.link(b):
            pipe.set_state(Gst.State.NULL)
            return False

    with _AUDITION_LOCK:
        global _AUDITION_PIPELINE
        prev_pipe = _AUDITION_PIPELINE
        _AUDITION_PIPELINE = pipe
    if prev_pipe is not None:
        try:
            prev_pipe.set_state(Gst.State.NULL)
        except Exception:  # noqa: BLE001
            pass

    def _run() -> None:
        global _AUDITION_PIPELINE
        try:
            with _AUDITION_LOCK:
                if _AUDITION_PIPELINE is not pipe:
                    return
                started = pipe.set_state(Gst.State.PLAYING)
            if started == Gst.StateChangeReturn.FAILURE:
                return
            chunk_n = 960  # 20 ms @ 48 kHz
            pts = 0
            dur_ns = int(chunk_n * Gst.SECOND // SAMPLE_RATE)
            for start in range(0, len(full), chunk_n):
                with _AUDITION_LOCK:
                    if _AUDITION_PIPELINE is not pipe:
                        return
                piece = full[start:start + chunk_n]
                buf = Gst.Buffer.new_wrapped(piece.tobytes())
                buf.pts = pts
                buf.duration = int(len(piece) * Gst.SECOND // SAMPLE_RATE)
                pts += dur_ns
                ret = appsrc.emit("push-buffer", buf)
                if ret != Gst.FlowReturn.OK:
                    break
            appsrc.emit("end-of-stream")
            bus = pipe.get_bus()
            if bus is not None:
                bus.timed_pop_filtered(
                    4 * Gst.SECOND,
                    Gst.MessageType.EOS | Gst.MessageType.ERROR,
                )
        finally:
            try:
                pipe.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass
            with _AUDITION_LOCK:
                if _AUDITION_PIPELINE is pipe:
                    _AUDITION_PIPELINE = None

    threading.Thread(target=_run, name="vc-audition", daemon=True).start()
    return True


__all__ = [
    "PRESET_BY_KEY",
    "SAMPLE_RATE",
    "VOICE_PRESETS",
    "VoiceChangerProcessor",
    "VoiceChangerRack",
    "VoicePreset",
    "apply_preset_to_config",
    "audition_voice_preset",
    "available_plugins",
    "describe",
    "stop_audition",
    "synthesize_test_vocal",
    "voice_changer_active",
]
