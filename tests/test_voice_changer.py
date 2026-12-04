"""Unit and integration tests for Live Studio Voice Changer."""
from __future__ import annotations

import math
from pathlib import Path

import gi
import numpy as np
import pytest

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from anycam import hotkeys, voice_changer  # noqa: E402
from anycam.engine import audio_helpers  # noqa: E402
from anycam.engine.controller import AnyCamEngine  # noqa: E402
from anycam.model import AudioConfig, Project, VoiceChangerConfig  # noqa: E402

Gst.init(None)


def _sine_chunk(n: int = 960, freq: float = 300.0, sr: int = 48_000, amp: float = 0.4) -> np.ndarray:
    t = np.arange(n, dtype=np.float32) / float(sr)
    return (amp * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)


# ---------------------------------------------------------------------------
# 1. Presets & Data Model Serialization
# ---------------------------------------------------------------------------

def test_all_12_presets_apply_and_describe():
    assert len(voice_changer.VOICE_PRESETS) == 12
    for preset in voice_changer.VOICE_PRESETS:
        cfg = VoiceChangerConfig()
        applied = voice_changer.apply_preset_to_config(cfg, preset.key)
        assert applied.key == preset.key
        if preset.key == "off":
            assert cfg.enabled is False
            assert voice_changer.voice_changer_active(cfg) is False
            assert voice_changer.describe(cfg) == ""
        else:
            assert cfg.enabled is True
            assert voice_changer.voice_changer_active(cfg) is True
            assert preset.name.lower() in voice_changer.describe(cfg)


def test_voice_changer_config_roundtrip_and_clamping(tmp_path: Path):
    # Legacy project without voice_changer defaults cleanly to Off
    legacy = Project.from_dict({"name": "Legacy", "scenes": [], "audio": {}})
    assert legacy.audio.voice_changer.enabled is False
    assert legacy.audio.voice_changer.preset == "off"

    # Full save & reload round-trip
    proj = Project()
    voice_changer.apply_preset_to_config(proj.audio.voice_changer, "karaoke_hall")
    proj.audio.voice_changer.pitch_semitones = -2.5
    out_file = tmp_path / "vc_project.json"
    proj.save(out_file)
    reloaded = Project.load(out_file)
    vc = reloaded.audio.voice_changer
    assert vc.enabled is True
    assert vc.preset == "karaoke_hall"
    assert vc.pitch_semitones == -2.5
    assert vc.reverb_level > 0.3

    # Clamping out-of-range values
    clamped = AudioConfig.from_dict({
        "voice_changer": {
            "enabled": True,
            "preset": "robot",
            "pitch_semitones": 99.0,
            "robot_depth": 5.0,
            "robot_hz": 5000.0,
            "echo_delay_ms": 9999,
            "echo_feedback": 2.0,
            "reverb_room": -1.0,
            "mix": -3.0,
        },
    }).voice_changer
    assert clamped.pitch_semitones == 12.0
    assert clamped.robot_depth == 1.0
    assert clamped.robot_hz == 180.0
    assert clamped.echo_delay_ms == 600
    assert clamped.echo_feedback == 0.78
    assert clamped.reverb_room == 0.1
    assert clamped.mix == 0.0


# ---------------------------------------------------------------------------
# 2. VoiceChangerProcessor DSP Stability, Effects, & NaN Guard
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("preset_key", [p.key for p in voice_changer.VOICE_PRESETS])
def test_processor_produces_clean_finite_bounded_audio(preset_key: str):
    cfg = VoiceChangerConfig()
    voice_changer.apply_preset_to_config(cfg, preset_key)
    proc = voice_changer.VoiceChangerProcessor(cfg)

    dry = _sine_chunk(2048, freq=440.0, amp=0.5)
    out = proc.process_chunk(dry)
    assert out.shape == dry.shape
    assert out.dtype == np.float32
    assert np.all(np.isfinite(out))
    assert float(np.max(np.abs(out))) <= 0.99
    assert float(np.sqrt(np.mean(out * out))) > 0.05

    # Must handle NaN/Inf inputs without propagating NaNs
    dirty = dry.copy()
    dirty[10] = float("nan")
    dirty[20] = float("inf")
    cleaned = proc.process_chunk(dirty)
    assert np.all(np.isfinite(cleaned))


def test_processor_transforms_signal_for_robot_radio_chorus_alien():
    dry = _sine_chunk(4096, freq=260.0, amp=0.45)
    for preset_key in ("robot", "walkie_talkie", "megaphone", "alien", "studio_vocal"):
        cfg = VoiceChangerConfig()
        voice_changer.apply_preset_to_config(cfg, preset_key)
        proc = voice_changer.VoiceChangerProcessor(cfg)
        # Process two chunks so ring buffer warms up for chorus/alien
        _ = proc.process_chunk(dry)
        out = proc.process_chunk(dry)
        diff = float(np.mean(np.abs(out - dry)))
        assert diff > 0.02, f"{preset_key} barely altered signal (diff={diff})"


# ---------------------------------------------------------------------------
# 3. Live GStreamer VoiceChangerRack & voice_elements() Integration
# ---------------------------------------------------------------------------

def test_voice_elements_zero_overhead_when_off_and_builds_when_on():
    audio = AudioConfig()
    assert audio_helpers.voice_elements(audio) == []

    voice_changer.apply_preset_to_config(audio.voice_changer, "monster")
    vc_out: dict = {}
    els = audio_helpers.voice_elements(audio, vc_out=vc_out)
    assert len(els) >= 4
    assert isinstance(vc_out.get("rack"), voice_changer.VoiceChangerRack)
    assert "voice: monster" in audio_helpers.describe_voice_fx(audio)


def test_voice_changer_rack_live_gstreamer_pipeline_and_atomic_update():
    cfg = VoiceChangerConfig()
    voice_changer.apply_preset_to_config(cfg, "robot")
    rack = voice_changer.VoiceChangerRack(cfg, prefix="test_vc")

    pipe = Gst.Pipeline.new("vc_test_pipe")
    src = Gst.ElementFactory.make("audiotestsrc")
    src.set_property("num-buffers", 12)
    src.set_property("freq", 330.0)
    conv_out = Gst.ElementFactory.make("audioconvert")
    caps_out = Gst.ElementFactory.make("capsfilter")
    caps_out.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=F32LE,rate=48000,channels=1"))
    sink = Gst.ElementFactory.make("appsink")
    sink.set_property("sync", False)

    chain = [src, *rack.elements, conv_out, caps_out, sink]
    for el in chain:
        pipe.add(el)
    for a, b in zip(chain, chain[1:]):
        assert a.link(b)

    assert pipe.set_state(Gst.State.PLAYING) != Gst.StateChangeReturn.FAILURE
    chunks: list[np.ndarray] = []
    try:
        for i in range(16):
            if i == 4:
                # Switch preset atomically mid-stream with zero errors!
                voice_changer.apply_preset_to_config(cfg, "cathedral")
                rack.apply(cfg)
            sample = sink.emit("try-pull-sample", 200 * Gst.MSECOND)
            if sample is None:
                if sink.get_property("eos"):
                    break
                continue
            buf = sample.get_buffer()
            ok, info = buf.map(Gst.MapFlags.READ)
            if ok:
                chunks.append(np.frombuffer(info.data, dtype=np.float32).copy())
                buf.unmap(info)
    finally:
        pipe.set_state(Gst.State.NULL)

    assert chunks
    arr = np.concatenate(chunks)
    assert np.all(np.isfinite(arr))
    assert float(np.sqrt(np.mean(arr * arr))) > 0.05


def test_engine_update_voice_changer_zero_rebuild():
    project = Project()
    engine = AnyCamEngine(
        project, preview=True, audio=True, canvas="cpu",
        canvas_w=320, canvas_h=180, fps=20,
    )
    engine.build().start()
    try:
        pipe_id = id(engine.pipeline)
        # Off -> Off is a clean no-op
        assert engine.update_voice_changer() is True
        assert id(engine.pipeline) == pipe_id

        # Simulate an active rack and verify atomic in-place update without rebuild
        voice_changer.apply_preset_to_config(project.audio.voice_changer, "deep")
        rack = voice_changer.VoiceChangerRack(project.audio.voice_changer, prefix="sim_vc")
        engine._voice_changer_rack = rack
        assert engine.update_voice_changer() is True
        assert id(engine.pipeline) == pipe_id
        assert "voice: deep voice" in engine.report.mic_processing
    finally:
        rep = engine.stop()
    assert not rep.get("error"), rep.get("error")


# ---------------------------------------------------------------------------
# 4. Hotkeys, CLI Dispatch, and UI Panel Integration
# ---------------------------------------------------------------------------

def test_voice_hotkeys_conflict_free():
    assert hotkeys.conflicts(hotkeys.DEFAULTS) == {}
    assert hotkeys.DEFAULTS["voice-toggle"] == "Alt+Shift+V"
    assert "voice-off" in hotkeys.DEFAULTS


def test_voice_panel_ui_and_ctl_dispatch():
    from PySide6.QtWidgets import QApplication
    from anycam.gui_many import ManyCamWindow

    _app = QApplication.instance() or QApplication([])
    proj = Project()
    win = ManyCamWindow(project=proj)
    try:
        # Voice FX is subtab #2 inside SFX inspector tab (Soundboard | Voice FX | Quiz Show)
        assert win.sfx_subtabs.count() == 3
        assert win.sfx_subtabs.tabText(0) == "Soundboard"
        assert win.sfx_subtabs.tabText(1) == "Voice FX"
        assert len(win._vc_preset_buttons) == 12

        # Preset selection updates model, UI sliders, and Settings combo
        assert win.set_voice_preset("chipmunk") is True
        assert win.project.audio.voice_changer.enabled is True
        assert win.project.audio.voice_changer.pitch_semitones == 7.5
        assert win.vc_enable_btn.isChecked() is True
        assert win.vc_settings_combo.currentData() == "chipmunk"

        # Toggle off and back on restores last active preset
        assert win.toggle_voice_changer() is False
        assert win.project.audio.voice_changer.enabled is False
        assert win.toggle_voice_changer() is True
        assert win.project.audio.voice_changer.enabled is True
        assert win.project.audio.voice_changer.preset == "chipmunk"

        # Slider tweak switches to custom live
        sl, _lbl = win._vc_sliders["reverb"]
        sl.setValue(60)
        assert win.project.audio.voice_changer.preset == "custom"
        assert abs(win.project.audio.voice_changer.reverb_level - 0.60) < 1e-6

        # CLI / ctl dispatch
        assert "voice" in win.ctl_action_names()
        r1 = win.ctl_dispatch({"action": "voice", "argument": "robot"})
        assert r1["ok"] is True
        assert win.project.audio.voice_changer.preset == "robot"

        r2 = win.ctl_dispatch({"action": "voice", "argument": "off"})
        assert r2["ok"] is True
        assert win.project.audio.voice_changer.enabled is False

        r3 = win.ctl_dispatch({"action": "voice", "argument": "toggle"})
        assert r3["ok"] is True
        assert win.project.audio.voice_changer.enabled is True
        assert win.project.audio.voice_changer.preset == "robot"

        r_bad = win.ctl_dispatch({"action": "voice", "argument": "nonexistent_voice_xyz"})
        assert r_bad["ok"] is False
    finally:
        win.shutdown()
        win.close()


def test_voice_changer_mix_scales_pitch_and_radio_fir_is_phase_aligned():
    """P1-9a/b regression: Effect Mix=0% zeroes pitch shift and Radio blend aligns FIR group delay."""
    cfg = VoiceChangerConfig(enabled=True, preset="chipmunk", pitch_semitones=7.5, mix=0.0)
    rack = voice_changer.VoiceChangerRack(cfg, prefix="test_mix_vc")
    if rack.pitch_el is not None:
        assert abs(float(rack.pitch_el.get_property("pitch")) - 1.0) < 1e-4

    # 1 kHz sine at 50% radio blend should preserve strong passband energy without comb cancellation
    sr = voice_changer.SAMPLE_RATE
    t = np.arange(4096, dtype=np.float32) / float(sr)
    sine = (0.4 * np.sin(2.0 * np.pi * 1000.0 * t)).astype(np.float32)
    proc = voice_changer.VoiceChangerProcessor(
        VoiceChangerConfig(enabled=True, preset="custom", radio_amount=0.5, mix=1.0),
        sample_rate=sr,
    )
    out = proc.process_chunk(sine)
    # Skip initial 64-sample filter warmup
    in_rms = float(np.sqrt(np.mean(sine[128:] ** 2)))
    out_rms = float(np.sqrt(np.mean(out[128:] ** 2)))
    assert out_rms > in_rms * 0.75
