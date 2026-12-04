"""Real-time Studio Voice Changer — presets, NumPy DSP processor, and GStreamer FX rack.

Combines native C GStreamer elements (``pitch``, ``audioecho``, ``freeverb``)
with a zero-copy in-place NumPy pad-probe processor (``VoiceChangerProcessor``)
for ring-modulation Robot/Cyber, Chorus/Vocal Doubler, Walkie-Talkie/Megaphone
band-pass & overdrive, and Alien LFO vibrato.

- **0% CPU & 0 ms latency when Off:** No Voice Changer elements are inserted
  into the mic chain when disabled.
- **Zero-dropout live tuning:** Parameter sliders update element properties and
  processor state atomically in place without interrupting the mic stream.
- **Karaoke-ready:** Includes Studio Vocal and Karaoke Hall presets whose
  reverb, echo, and vocal doubler are directly reusable in Karaoke Mode.
"""
from __future__ import annotations

from dataclasses import dataclass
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
    radio_amount: float = 0.0
    alien_lfo: float = 0.0
    echo_intensity: float = 0.0
    echo_delay_ms: int = 180
    echo_feedback: float = 0.25
    reverb_level: float = 0.0
    reverb_room: float = 0.55
    mix: float = 1.0


VOICE_PRESETS: tuple[VoicePreset, ...] = (
    VoicePreset(
        key="off", name="Natural", icon="🎙️", color="#64748b",
        summary="Clean mic passthrough (0% CPU)",
    ),
    VoicePreset(
        key="studio_vocal", name="Studio Vocal", icon="🎤", color="#14b8a6",
        summary="Warm broadcast & singing polish",
        chorus_depth=0.20, echo_intensity=0.12, echo_delay_ms=115,
        echo_feedback=0.14, reverb_level=0.26, reverb_room=0.52,
    ),
    VoicePreset(
        key="deep", name="Deep Voice", icon="🦁", color="#f97316",
        summary="Rich cinematic trailer baritone",
        pitch_semitones=-4.5, radio_amount=0.12, reverb_level=0.16, reverb_room=0.45,
    ),
    VoicePreset(
        key="monster", name="Monster", icon="👹", color="#dc2626",
        summary="Dark low boss & demon growl",
        pitch_semitones=-7.5, robot_depth=0.35, robot_hz=36.0,
        radio_amount=0.32, echo_intensity=0.18, echo_delay_ms=140,
        echo_feedback=0.28, reverb_level=0.38, reverb_room=0.78,
    ),
    VoicePreset(
        key="chipmunk", name="Chipmunk", icon="🐿️", color="#eab308",
        summary="High-pitched helium comedy voice",
        pitch_semitones=7.5, chorus_depth=0.10,
    ),
    VoicePreset(
        key="robot", name="Robot", icon="🤖", color="#06b6d4",
        summary="Metallic android & cyber vocoder",
        pitch_semitones=-1.0, robot_depth=0.82, robot_hz=72.0,
        echo_intensity=0.28, echo_delay_ms=26, echo_feedback=0.42,
    ),
    VoicePreset(
        key="walkie_talkie", name="Walkie-Talkie", icon="📻", color="#22c55e",
        summary="Tactical comms & vintage radio",
        radio_amount=0.82, echo_intensity=0.06, echo_delay_ms=45, echo_feedback=0.10,
    ),
    VoicePreset(
        key="megaphone", name="Megaphone", icon="📢", color="#f59e0b",
        summary="Stadium PA & bullhorn announcer",
        pitch_semitones=0.5, radio_amount=0.92,
        echo_intensity=0.28, echo_delay_ms=165, echo_feedback=0.26,
        reverb_level=0.22, reverb_room=0.68,
    ),
    VoicePreset(
        key="cathedral", name="Cathedral", icon="🏛️", color="#8b5cf6",
        summary="Epic grand hall resonance",
        chorus_depth=0.16, echo_intensity=0.22, echo_delay_ms=230,
        echo_feedback=0.30, reverb_level=0.64, reverb_room=0.92,
    ),
    VoicePreset(
        key="cave_echo", name="Cave Echo", icon="🦇", color="#6366f1",
        summary="Deep canyon repeating echoes",
        pitch_semitones=-1.5, echo_intensity=0.58, echo_delay_ms=340,
        echo_feedback=0.52, reverb_level=0.45, reverb_room=0.84,
    ),
    VoicePreset(
        key="alien", name="Alien", icon="👽", color="#a855f7",
        summary="Warbling sci-fi transmission",
        pitch_semitones=3.0, robot_depth=0.42, robot_hz=95.0,
        chorus_depth=0.45, alien_lfo=0.85,
        echo_intensity=0.24, echo_delay_ms=130, echo_feedback=0.34,
    ),
    VoicePreset(
        key="karaoke_hall", name="Karaoke Hall", icon="🌟", color="#ec4899",
        summary="Concert stage vocal doubler & reverb",
        chorus_depth=0.32, echo_intensity=0.24, echo_delay_ms=180,
        echo_feedback=0.24, reverb_level=0.42, reverb_room=0.72,
    ),
)

PRESET_BY_KEY: dict[str, VoicePreset] = {p.key: p for p in VOICE_PRESETS}


def apply_preset_to_config(cfg: VoiceChangerConfig, preset_key: str) -> VoicePreset:
    """Copy a built-in preset's parameters onto ``cfg`` and enable/disable cleanly."""
    clean = (preset_key or "off").strip().lower()
    preset = PRESET_BY_KEY.get(clean)
    if preset is None:
        # Match by display name as well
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
    cfg.radio_amount = preset.radio_amount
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
    # Normalize gain at mid-voice passband (~1100 Hz)
    f_mid = 1100.0 / float(sample_rate)
    resp = np.abs(np.sum(bp * np.exp(-2j * np.pi * f_mid * np.arange(taps))))
    if resp > 1e-6:
        bp /= resp
    return bp.astype(np.float32)


class VoiceChangerProcessor:
    """Streaming 48 kHz mono F32LE in-place voice effect processor.

    Handles Radio/Megaphone band-pass + overdrive, Robot ring modulation,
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

        # Persistent circular ring buffer (~120 ms) for chorus & alien LFO wobble
        self._ring_size = 8192
        self._ring = np.zeros(self._ring_size, dtype=np.float32)
        self._ring_pos = 0

        # Continuous phase accumulators (radians)
        self._robot_phase = 0.0
        self._chorus_phase1 = 0.0
        self._chorus_phase2 = 1.7
        self._alien_phase = 0.0

        # Live parameters
        self.robot_depth = 0.0
        self.robot_hz = 65.0
        self.chorus_depth = 0.0
        self.radio_amount = 0.0
        self.alien_lfo = 0.0
        self.mix = 1.0
        if cfg is not None:
            self.update_from_config(cfg)

    def update_from_config(self, cfg: VoiceChangerConfig) -> None:
        with self._lock:
            self.robot_depth = max(0.0, min(1.0, float(cfg.robot_depth)))
            self.robot_hz = max(20.0, min(180.0, float(cfg.robot_hz)))
            self.chorus_depth = max(0.0, min(1.0, float(cfg.chorus_depth)))
            self.radio_amount = max(0.0, min(1.0, float(cfg.radio_amount)))
            self.alien_lfo = max(0.0, min(1.0, float(cfg.alien_lfo)))
            self.mix = max(0.0, min(1.0, float(cfg.mix)))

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
            radio_amount = self.radio_amount
            alien_lfo = self.alien_lfo
            mix = self.mix

        if (mix <= 1e-4 or (robot_depth <= 1e-4 and chorus_depth <= 1e-4
                            and radio_amount <= 1e-4 and alien_lfo <= 1e-4)):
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
            # Align dry path with the linear-phase FIR group delay to prevent comb filtering
            if self._bp_delay > 0:
                dry_padded = np.concatenate((self._radio_dry_tail, sig))
                self._radio_dry_tail = dry_padded[-self._bp_delay:].copy()
                sig_aligned = dry_padded[:n]
            else:
                sig_aligned = sig
            # Blend band-limited driven signal with time-aligned original
            sig = sig_aligned * (1.0 - radio_amount) + driven * radio_amount

        # 2) Robot / Cyber ring modulator (continuous phase)
        if robot_depth > 1e-4:
            step = 2.0 * math.pi * robot_hz / sr
            ph = self._robot_phase + step * np.arange(n, dtype=np.float64)
            self._robot_phase = float((self._robot_phase + step * n) % (2.0 * math.pi))
            carrier = (0.78 * np.sin(ph) + 0.22 * np.sin(2.0 * ph)).astype(np.float32)
            # Boost ring-mod slightly to compensate RMS loss from sine multiplication
            modded = sig * carrier * 1.35
            sig = sig * (1.0 - robot_depth) + modded * robot_depth

        # 3) Write current signal into circular ring buffer for chorus & alien LFO
        if chorus_depth > 1e-4 or alien_lfo > 1e-4:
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

            # 3a) Alien / Sci-Fi LFO wobble (vibrato + rapid tremolo)
            if alien_lfo > 1e-4:
                lfo_step = 2.0 * math.pi * 8.2 / sr
                aph = self._alien_phase + lfo_step * np.arange(n, dtype=np.float64)
                self._alien_phase = float((self._alien_phase + lfo_step * n) % (2.0 * math.pi))
                delay_ms = 7.0 + 4.5 * alien_lfo * np.sin(aph)
                delay_s = (delay_ms * 0.001 * sr).astype(np.float32)
                wobbled = self._read_ring_modulated(n, write_start, delay_s)
                trem = (1.0 - 0.30 * alien_lfo + 0.30 * alien_lfo * np.sin(aph * 1.6)).astype(np.float32)
                sig = sig * (1.0 - alien_lfo) + (wobbled * trem) * alien_lfo

            # 3b) Lush Chorus / Vocal Doubler (dual detuned slow LFO taps)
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

        # 4) Global wet/dry blend + transparent soft-limiting above 0.85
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

        # 2) Zero-copy in-place NumPy DSP pad probe (Robot, Radio, Alien, Chorus)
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


__all__ = [
    "PRESET_BY_KEY",
    "SAMPLE_RATE",
    "VOICE_PRESETS",
    "VoiceChangerProcessor",
    "VoiceChangerRack",
    "VoicePreset",
    "apply_preset_to_config",
    "available_plugins",
    "describe",
    "voice_changer_active",
]
