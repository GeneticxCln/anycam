"""Unit and integration tests for Studio Soundboard & Animation Reactions."""
from __future__ import annotations

import math
from pathlib import Path
import struct
import time
import wave

import numpy as np
import pytest

from anycam import hotkeys, reactions, soundboard
from anycam.engine.controller import AnyCamEngine
from anycam.model import (
    Project,
    Scene,
    SoundboardConfig,
    SoundboardPad,
    default_soundboard_pads,
    new_id,
)


def _write_test_wav(path: Path, *, rate: int = 48_000, channels: int = 2,
                    duration_s: float = 0.25, freq: float = 440.0) -> Path:
    n = int(rate * duration_s)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        frames = bytearray()
        for i in range(n):
            val = int(16000 * math.sin(2.0 * math.pi * freq * i / rate))
            sample = struct.pack("<h", val)
            frames.extend(sample * channels)
        wf.writeframes(bytes(frames))
    return path


# ---------------------------------------------------------------------------
# 1. Built-in Procedural SFX Synthesizers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", sorted(soundboard.BUILTIN_SOUND_KEYS))
def test_builtin_sfx_synthesizers_valid_stereo_pcm(key: str):
    pcm = soundboard.synthesize_builtin(key)
    assert isinstance(pcm, np.ndarray)
    assert pcm.dtype == np.float32
    assert pcm.ndim == 2
    assert pcm.shape[1] == 2
    assert pcm.shape[0] >= int(0.4 * soundboard.SAMPLE_RATE)
    assert np.all(np.isfinite(pcm))
    peak = float(np.max(np.abs(pcm)))
    rms = float(np.sqrt(np.mean(pcm * pcm)))
    assert 0.2 <= peak <= 0.95, f"{key} unexpected peak {peak}"
    assert rms >= 0.02, f"{key} too quiet (rms={rms})"
    # Stereo acoustic room/panning check: L and R are genuinely spatialized
    diff_rms = float(np.sqrt(np.mean((pcm[:, 0] - pcm[:, 1]) ** 2)))
    assert diff_rms > 1e-4, f"{key} has zero stereo spatial width"
    # Cached identity on repeat call
    assert soundboard.synthesize_builtin(key) is pcm


def test_builtin_sfx_unknown_raises():
    with pytest.raises(KeyError):
        soundboard.synthesize_builtin("nonexistent_sound_xyz")


# ---------------------------------------------------------------------------
# 2. Polyphonic Mixer & Soft-Limiting
# ---------------------------------------------------------------------------

def test_polyphonic_mixer_sums_and_soft_limits():
    mixer = soundboard.PolyphonicMixer(max_voices=4)
    tone = np.full((soundboard.BLOCK_FRAMES * 2, 2), 0.75, dtype=np.float32)

    # Trigger 6 voices -> capped at max_voices=4
    for _ in range(6):
        mixer.trigger(tone, gain=1.2)
    assert mixer.active_count == 4

    block = mixer.render_block(soundboard.BLOCK_FRAMES)
    assert block.shape == (soundboard.BLOCK_FRAMES, 2)
    assert block.dtype == np.float32
    # 4 * 0.75 * 1.2 = 3.6 raw, soft-limited cleanly below 0.97
    assert 0.85 < float(np.max(np.abs(block))) <= 0.97

    # Muted renders silence while still advancing voice offsets
    muted_block = mixer.render_block(soundboard.BLOCK_FRAMES, muted=True)
    assert float(np.max(np.abs(muted_block))) == 0.0
    assert mixer.active_count == 0


def test_polyphonic_mixer_stop_all():
    mixer = soundboard.PolyphonicMixer()
    mixer.trigger(soundboard.synthesize_builtin("airhorn"))
    assert mixer.active_count == 1
    mixer.stop_all()
    assert mixer.active_count == 0
    block = mixer.render_block(soundboard.BLOCK_FRAMES)
    assert float(np.max(np.abs(block))) == 0.0

    # Click-free fade-out ramps smoothly to zero without leaving active voices
    tone = np.full((soundboard.BLOCK_FRAMES * 2, 2), 0.5, dtype=np.float32)
    mixer.trigger(tone, gain=1.0)
    mixer.stop_all(fade_out_ms=6.0)
    assert mixer.active_count == 0
    fade_block = mixer.render_block(soundboard.BLOCK_FRAMES)
    assert float(np.abs(fade_block[0, 0])) > 0.4
    assert float(np.max(np.abs(fade_block[400:]))) == 0.0


# ---------------------------------------------------------------------------
# 3. Custom Audio File Decoding & Bounded LRU Cache
# ---------------------------------------------------------------------------

def test_decode_custom_wav_fast_and_resampled(tmp_path: Path):
    wav48 = _write_test_wav(tmp_path / "fast48.wav", rate=48_000, channels=1, duration_s=0.2)
    pcm48 = soundboard.decode_audio_file(wav48)
    assert pcm48.shape == (int(48_000 * 0.2), 2)
    assert pcm48.dtype == np.float32
    assert float(np.max(np.abs(pcm48))) > 0.2

    # Non-48kHz WAV exercises GStreamer uridecodebin + audioresample
    wav22 = _write_test_wav(tmp_path / "resample22.wav", rate=22_050, channels=2, duration_s=0.2)
    pcm22 = soundboard.decode_audio_file(wav22)
    assert pcm22.ndim == 2 and pcm22.shape[1] == 2
    assert abs(pcm22.shape[0] - int(48_000 * 0.2)) < 2500
    assert float(np.max(np.abs(pcm22))) > 0.2


def test_decode_corrupt_and_missing_files(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        soundboard.decode_audio_file(tmp_path / "does_not_exist.wav")

    bad = tmp_path / "corrupt.mp3"
    bad.write_bytes(b"not valid audio bytes at all 1234567890")
    with pytest.raises(RuntimeError):
        soundboard.decode_audio_file(bad, timeout_s=2.0)


def test_audio_clip_cache_lru_eviction(tmp_path: Path):
    # Each 1.5s stereo float32 clip is ~576 KB; cap at 1 MB -> holds at most 1-2 clips
    cache = soundboard.AudioClipCache(max_bytes=1024 * 1024)
    files = [
        _write_test_wav(tmp_path / f"clip_{i}.wav", rate=48_000, channels=2, duration_s=1.5)
        for i in range(3)
    ]
    a = cache.get_or_decode(files[0])
    assert cache.get_or_decode(files[0]) is a
    cache.get_or_decode(files[1])
    cache.get_or_decode(files[2])
    assert cache.total_bytes <= 1024 * 1024 or len(cache) == 1
    assert len(cache) <= 2


# ---------------------------------------------------------------------------
# 4. Data Model Persistence (SoundboardPad & SoundboardConfig)
# ---------------------------------------------------------------------------

def test_project_soundboard_roundtrip_and_defaults(tmp_path: Path):
    # Legacy project dict without "soundboard" gets all 24 default studio pads & local_monitor=True
    legacy = Project.from_dict({"name": "Legacy", "scenes": []})
    assert len(legacy.soundboard.pads) == 24
    assert legacy.soundboard.reactions_enabled is True
    assert legacy.soundboard.local_monitor is True

    # Explicit empty pad list is preserved
    empty = Project.from_dict({
        "name": "Empty",
        "scenes": [],
        "soundboard": {"pads": [], "gain_db": -6.0, "muted": True, "reactions_enabled": False},
    })
    assert empty.soundboard.pads == []
    assert empty.soundboard.gain_db == -6.0
    assert empty.soundboard.muted is True
    assert empty.soundboard.reactions_enabled is False

    # Save & reload with custom pad and bad clamped values
    proj = Project()
    proj.soundboard.gain_db = 4.5
    proj.soundboard.local_monitor = True
    proj.soundboard.pads.append(SoundboardPad(
        id="custom_1", name="Custom Boom", category="Custom", icon="🔥",
        color="#ff00aa", sound_kind="file", sound_source="/tmp/custom.wav",
        volume=1.5, reaction_kind="stamp-slam", reaction_emoji="🔥",
        reaction_text="HYPE!", reaction_duration=3.2, reaction_flash=True,
    ))
    out_file = tmp_path / "proj.json"
    proj.save(out_file)
    reloaded = Project.load(out_file)
    assert reloaded.soundboard.gain_db == 4.5
    assert reloaded.soundboard.local_monitor is True
    assert len(reloaded.soundboard.pads) == 25
    custom = reloaded.soundboard.pads[-1]
    assert custom.id == "custom_1"
    assert custom.reaction_kind == "stamp-slam"
    assert custom.reaction_text == "HYPE!"
    assert custom.reaction_flash is True

    # Malformed values safely clamped
    sanitized = SoundboardConfig.from_dict({
        "gain_db": 999.0,
        "pads": [
            {"id": "dup", "name": "Bad", "category": "InvalidCat", "color": "not-hex",
             "sound_kind": "bogus", "volume": 99.0, "reaction_kind": "unknown", "reaction_duration": 0.01},
            {"id": "dup", "name": "Dup", "volume": -5.0},
        ],
    })
    assert sanitized.gain_db == 20.0
    assert len(sanitized.pads) == 2
    assert sanitized.pads[0].id != sanitized.pads[1].id
    assert sanitized.pads[0].category == "Custom"
    assert sanitized.pads[0].color == "#5eead0"
    assert sanitized.pads[0].volume == 2.0
    assert sanitized.pads[0].reaction_duration == 0.4


# ---------------------------------------------------------------------------
# 5. ReactionController & Visual Renderers
# ---------------------------------------------------------------------------

def test_reaction_controller_all_starter_pads_and_expiry():
    ctrl = reactions.ReactionController(640, 360, fps=25, max_bursts=6)
    empty_rgba, active = ctrl.render_frame(now=0.0)
    assert active is False
    assert empty_rgba.shape == (360, 640, 4)
    assert int(empty_rgba[..., 3].max()) == 0

    for pad in default_soundboard_pads():
        ctrl.clear()
        ok = ctrl.trigger_pad(pad, now=10.0)
        assert ok is True, f"Starter pad {pad.id} failed to trigger reaction"
        # Sample near mid-burst -> must draw visible non-transparent pixels
        rgba, active = ctrl.render_frame(now=10.35)
        assert active is True
        assert rgba.shape == (360, 640, 4)
        assert int(rgba[..., 3].max()) > 20, f"Starter pad {pad.id} rendered invisible frame"
        # After duration -> automatically expires back to idle
        rgba_end, active_end = ctrl.render_frame(now=10.0 + pad.reaction_duration + 0.1)
        assert active_end is False
        assert int(rgba_end[..., 3].max()) == 0


def test_reaction_controller_overlapping_and_clear():
    ctrl = reactions.ReactionController(320, 180, max_bursts=3)
    for i in range(5):
        ctrl.trigger(kind="emoji-burst", emoji_text="🎉 🔥", duration=2.0, now=1.0 + i * 0.1)
    assert ctrl.active_count == 3
    ctrl.clear()
    assert ctrl.active_count == 0
    assert ctrl.is_active is False


# ---------------------------------------------------------------------------
# 6. Live AnyCamEngine Integration (Audio + Zero-Rebuild Reaction Overlay)
# ---------------------------------------------------------------------------

def test_engine_live_soundboard_and_reactions_zero_rebuild():
    project = Project()
    scene2 = Scene(new_id("scene"), "Scene 2")
    project.scenes.append(scene2)

    frames: list = []
    engine = AnyCamEngine(
        project, preview=True, audio=True, canvas="cpu",
        canvas_w=320, canvas_h=180, fps=20, on_frame=lambda img: frames.append(img),
    )
    engine.build().start()
    try:
        pipe_id = id(engine.pipeline)
        # Before any trigger: zero extra compositor pads (0% idle overhead)
        assert engine._reaction_pad is None
        assert engine.soundboard_player is not None

        for _ in range(4):
            engine.pump(30)

        audio_ok, rx_ok = engine.trigger_soundboard_by_id("sb_victory")
        assert audio_ok is True
        assert rx_ok is True
        assert id(engine.pipeline) == pipe_id
        assert engine._reaction_pad is not None
        assert engine._reaction_pad.get_property("zorder") == 9999
        assert engine._reaction_pad.get_property("alpha") == 1.0

        # Switching scenes must NOT rebuild or detach the active reaction overlay pad
        engine.switch_scene(scene2)
        assert id(engine.pipeline) == pipe_id
        assert engine._reaction_pad is not None
        assert engine._reaction_pad.get_property("zorder") == 9999

        for _ in range(5):
            engine.pump(30)

        engine.set_soundboard_gain(-3.0)
        engine.set_soundboard_muted(True)
        assert project.soundboard.gain_db == -3.0
        assert project.soundboard.muted is True

        engine.stop_soundboard()
        assert engine.soundboard_player.active_voices == 0
        assert engine._reaction_overlay is None
        assert engine._reaction_pad is None
    finally:
        report = engine.stop()

    assert not report.get("error"), report.get("error")
    assert len(frames) > 0


# ---------------------------------------------------------------------------
# 7. Hotkeys, CLI Dispatch, and UI Panel Integration
# ---------------------------------------------------------------------------

def test_soundboard_hotkeys_conflict_free():
    assert hotkeys.conflicts(hotkeys.DEFAULTS) == {}
    for n in range(1, 13):
        assert f"soundboard-{n}" in hotkeys.DEFAULTS
    assert hotkeys.DEFAULTS["soundboard-1"] == "Alt+Shift+1"
    assert hotkeys.DEFAULTS["soundboard-stop"] == "Alt+Shift+0"


def test_soundboard_ui_panel_and_ctl_dispatch(monkeypatch):
    from PySide6.QtWidgets import QApplication
    from anycam.gui_many import ManyCamWindow

    _app = QApplication.instance() or QApplication([])
    proj = Project()
    win = ManyCamWindow(project=proj)
    try:
        # Inspector tab #8 is SFX / Soundboard and left rail matches tab count
        assert win.side_tabs.tabText(win._soundboard_inspector_index) == "SFX"
        assert len(win._rail_tab_buttons) == win.side_tabs.count()
        assert len(win._sb_pad_buttons) == 24

        # Category filter & live search narrow grid cleanly
        win._sb_select_category("Comedy")
        assert len(win._sb_pad_buttons) == 7
        win._sb_select_category("Game")
        assert len(win._sb_pad_buttons) == 5
        win._sb_select_category("All")
        assert len(win._sb_pad_buttons) == 24
        win.sb_search_edit.setText("buzzer")
        assert list(win._sb_pad_buttons.keys()) == ["sb_buzzer"]
        win.sb_search_edit.clear()
        assert len(win._sb_pad_buttons) == 24

        # Stub standalone audio pipeline so headless CI never touches PulseAudio
        triggered: list[str] = []
        monkeypatch.setattr(
            soundboard.SoundboardPlayer,
            "trigger_pad",
            lambda self, pad: (triggered.append(pad.id) or True),
        )

        # CLI / ctl dispatch by name, number, id, and stop
        assert "soundboard" in win.ctl_action_names()
        res = win.ctl_dispatch({"action": "soundboard", "argument": "Airhorn"})
        assert res["ok"] is True
        assert triggered[-1] == "sb_airhorn"

        res2 = win.ctl_dispatch({"action": "soundboard", "argument": "2"})
        assert res2["ok"] is True
        assert triggered[-1] == "sb_applause"

        res_bad = win.ctl_dispatch({"action": "soundboard", "argument": "no_such_pad_xyz"})
        assert res_bad["ok"] is False

        res_stop = win.ctl_dispatch({"action": "soundboard", "argument": "stop"})
        assert res_stop["ok"] is True

        # Duplicate, move, delete, add-missing-defaults, restore defaults
        win._sb_duplicate_pad("sb_airhorn")
        assert len(win.project.soundboard.pads) == 25
        dup_id = win.project.soundboard.pads[1].id
        win._sb_move_pad(dup_id, -1)
        assert win.project.soundboard.pads[0].id == dup_id
        win._sb_delete_pad(dup_id)
        assert len(win.project.soundboard.pads) == 24
        win._sb_delete_pad("sb_buzzer")
        assert len(win.project.soundboard.pads) == 23
        assert win._sb_add_missing_defaults() == 1
        assert len(win.project.soundboard.pads) == 24
        win._sb_restore_defaults()
        assert len(win.project.soundboard.pads) == 24

        # SoundboardPadDialog Test Pad audition callback fires cleanly
        from anycam.ui.soundboard_panel import SoundboardPadDialog
        auditioned: list[SoundboardPad] = []
        dlg = SoundboardPadDialog(win.project.soundboard.pads[0], parent=win, test_callback=auditioned.append)
        dlg._test_pad()
        assert len(auditioned) == 1
        assert auditioned[0].sound_source == "airhorn"
        dlg.close()
    finally:
        win.shutdown()
        win.close()
        # Allow any single-shot flash timers to expire cleanly
        time.sleep(0.01)


def test_camera_only_scene_enables_soundboard_audio_and_fallback(monkeypatch):
    """P0-2 regression: Soundboard pads fire BOTH audio and reaction even if engine ran without audio."""
    from PySide6.QtWidgets import QApplication
    from anycam.gui_many import ManyCamWindow
    from anycam.model import Layer

    _app = QApplication.instance() or QApplication([])
    proj = Project()
    win = ManyCamWindow(project=proj)
    win.scene.add_layer(Layer("cam1", "test", "Test"))
    try:
        # Silent camera-only scene keeps audio_mixer off for lean startup,
        # while a guest layer turns _project_needs_audio() on.
        assert win._project_needs_audio() is False
        win.scene.add_layer(Layer("g1", "guest", "Guest", source="guest-1"))
        assert win._project_needs_audio() is True

        # Even if an engine somehow started with soundboard_player=None, pad click plays standalone audio + reaction
        class _VideoOnlyEngine:
            _stopped = False
            soundboard_player = None

            def __init__(self):
                self.reactions: list[str] = []

            def trigger_reaction_pad(self, pad):
                self.reactions.append(pad.id)
                return True

        fake_eng = _VideoOnlyEngine()
        win.engine = fake_eng
        audio_fired: list[str] = []
        monkeypatch.setattr(
            soundboard.SoundboardPlayer,
            "trigger_pad",
            lambda self, pad: (audio_fired.append(pad.id) or True),
        )
        assert win.trigger_soundboard_pad("sb_airhorn") is True
        assert fake_eng.reactions == ["sb_airhorn"]
        assert audio_fired == ["sb_airhorn"]
    finally:
        win.engine = None
        win.shutdown()
        win.close()


def test_reaction_portrait_sizing_and_two_emoji_split():
    """P1-6 & P2-2 regression: portrait reaction canvas caps longest edge and splits 2-emoji pairs."""
    # Portrait 1080x1920 caps longest edge at 800 -> 450x800 instead of 800x1422
    ctrl = reactions.ReactionController(1080, 1920)
    w, h = ctrl.width, ctrl.height
    assert max(w, h) <= 800
    assert (w, h) == (450, 800)

    # Multi-emoji pair without spaces splits into 2 distinct icons
    parts = reactions._split_emojis("😂🤣")
    assert len(parts) == 2
    assert parts == ["😂", "🤣"]

    # Portrait callout badge, stamp-slam, shockwave-ring, emoji-rain, and emoji-radial render cleanly
    for kind in ("callout-badge", "stamp-slam", "shockwave-ring", "emoji-rain", "emoji-radial"):
        ctrl.clear()
        ok = ctrl.trigger(
            kind=kind, callout_text="UNBELIEVABLE PLOT TWIST!", emoji_text="🔥",
            color="#ef4444", duration=2.0, flash=True, now=0.0,
        )
        assert ok is True
        rgba, active = ctrl.render_frame(0.25)
        assert active is True
        assert rgba.shape == (h, w, 4)
        assert int(rgba[:, :, 3].max()) > 120, f"{kind} rendered faint/invisible on portrait"
