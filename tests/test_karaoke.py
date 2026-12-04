"""Unit and integration tests for Studio Karaoke Mode."""
from __future__ import annotations

import math
from pathlib import Path
import struct
import wave

import numpy as np
import pytest

from anycam import hotkeys, karaoke, music, voice_changer
from anycam.engine.controller import AnyCamEngine
from anycam.model import KaraokeConfig, Layer, Project, new_id


def _write_stereo_wav(path: Path, *, duration_s: float = 0.5, rate: int = 48_000) -> Path:
    n = int(rate * duration_s)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        buf = bytearray()
        for i in range(n):
            t = i / float(rate)
            # Centered lead vocal (440 Hz equal L+R) + stereo backing (220 Hz opposite phase)
            vocal = 0.45 * math.sin(2.0 * math.pi * 440.0 * t)
            backing = 0.25 * math.sin(2.0 * math.pi * 220.0 * t)
            left = max(-1.0, min(1.0, vocal + backing))
            right = max(-1.0, min(1.0, vocal - backing))
            buf.extend(struct.pack("<hh", int(left * 30000), int(right * 30000)))
        wf.writeframes(bytes(buf))
    return path


# ---------------------------------------------------------------------------
# 1. LRC / Enhanced-LRC / SRT / Plain Lyric Parsing, Sidecar, & Export
# ---------------------------------------------------------------------------

def test_parse_lrc_standard_multi_timestamp_and_enhanced_words():
    lrc = """
[ti:Midnight Echo]
[ar:AnyCam Band]
[offset:250]
[00:05.00][00:25.00] Chorus line repeated
[00:10.00] <00:10.00>Sing <00:11.00>out <00:12.00>loud
"""
    track = karaoke.parse_lrc(lrc)
    assert track.title == "Midnight Echo"
    assert track.artist == "AnyCam Band"
    assert abs(track.offset_s - 0.25) < 1e-6
    assert len(track.lines) == 3
    assert track.lines[0].start_s == 5.0
    assert track.lines[1].start_s == 10.0
    assert len(track.lines[1].words) == 3
    assert track.lines[2].start_s == 25.0

    # Intro countdown before first line (t=3.0 -> t+0.25 = 3.25 -> 1.75s to line 1)
    prev_l, cur_l, next_l, _prog, countdown = track.state_at(3.0)
    assert prev_l is None and cur_l is None
    assert next_l is not None and next_l.text == "Chorus line repeated"
    assert 1.5 < countdown < 2.0

    # Mid-word sweep on enhanced LRC line
    _p, cur, _n, prog, cd = track.state_at(10.75)  # +0.25 offset -> 11.0s
    assert cur is not None and cur.text == "Sing out loud"
    assert 0.25 < prog < 0.75
    assert cd == 0.0

    # Round-trip LRC dump
    dumped = karaoke.dump_lrc(track.lines, title=track.title, artist=track.artist)
    reparsed = karaoke.parse_lrc(dumped)
    assert len(reparsed.lines) == 3
    assert reparsed.title == "Midnight Echo"


def test_parse_srt_and_plain_and_sidecar_discovery(tmp_path: Path):
    srt = """1
00:00:02,500 --> 00:00:06,000
<i>First</i> subtitle line

2
00:00:07,000 --> 00:00:11,500
Second line
on two rows
"""
    t_srt = karaoke.parse_srt(srt)
    assert len(t_srt.lines) == 2
    assert t_srt.lines[0].text == "First subtitle line"
    assert t_srt.lines[0].start_s == 2.5
    assert t_srt.lines[1].text == "Second line on two rows"

    t_plain = karaoke.parse_plain("Line A\n\nLine B\nLine C\n", duration_s=60.0)
    assert len(t_plain.lines) == 3
    assert t_plain.lines[0].start_s < t_plain.lines[1].start_s < t_plain.lines[2].start_s

    # Auto sidecar discovery
    song = tmp_path / "my_track.wav"
    song.write_bytes(b"")
    assert karaoke.find_sidecar_lyrics(song) is None
    lrc_file = tmp_path / "my_track.lrc"
    lrc_file.write_text("[00:01.00] Hello stage\n", encoding="utf-8")
    assert karaoke.find_sidecar_lyrics(song) == lrc_file
    loaded = karaoke.load_lyrics_file(lrc_file)
    assert len(loaded.lines) == 1 and loaded.lines[0].text == "Hello stage"


# ---------------------------------------------------------------------------
# 2. KaraokeWidget 30 fps RGBA Teleprompter Rendering
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("theme_key", list(karaoke.KARAOKE_THEMES.keys()))
def test_karaoke_widget_renders_all_themes_and_demo_sweep(theme_key: str):
    widget = karaoke.KaraokeWidget(640, 180, {"theme": theme_key, "demo_mode": True})
    frame = widget.frame(0.5)
    assert frame.shape == (180, 640, 4)
    assert frame.dtype == np.uint8
    assert int(frame[..., 3].max()) > 150

    # Push live playback state mid-line with badges
    widget.set_karaoke_state(
        pos_s=7.5, dur_s=25.0, title="Live Song", playing=True,
        key_semitones=2, vocal_cut=0.85, theme=theme_key,
        demo_mode=False, lyrics_track=karaoke.demo_lyrics(),
    )
    f2 = widget.frame(1.0)
    assert f2.shape == (180, 640, 4)
    assert int(f2[..., 3].max()) > 150


# ---------------------------------------------------------------------------
# 3. KaraokeConfig Serialization & Live MusicPlayer DSP
# ---------------------------------------------------------------------------

def test_karaoke_config_roundtrip_and_clamping(tmp_path: Path):
    proj = Project()
    proj.karaoke.enabled = True
    proj.karaoke.vocal_cut = 0.9
    proj.karaoke.key_semitones = -3
    proj.karaoke.tempo = 1.1
    proj.karaoke.lyric_offset_s = -0.4
    proj.karaoke.theme = "gold"
    out = tmp_path / "karaoke_proj.json"
    proj.save(out)

    reloaded = Project.load(out)
    k = reloaded.karaoke
    assert k.enabled is True
    assert k.vocal_cut == 0.9
    assert k.key_semitones == -3
    assert k.tempo == 1.1
    assert k.lyric_offset_s == -0.4
    assert k.theme == "gold"

    clamped = KaraokeConfig.from_dict({
        "vocal_cut": 99.0, "key_semitones": 99, "tempo": 0.1,
        "lyric_offset_s": -99.0, "theme": "invalid",
    })
    assert clamped.vocal_cut == 1.0
    assert clamped.key_semitones == 6
    assert clamped.tempo == 0.75
    assert clamped.lyric_offset_s == -5.0
    assert clamped.theme == "neon"


def test_music_player_live_karaoke_dsp_pipeline(tmp_path: Path):
    wav = _write_stereo_wav(tmp_path / "song.wav", duration_s=1.0)
    player = music.MusicPlayer(
        karaoke_enabled=True,
        karaoke_vocal_cut=0.9,
        karaoke_key_semitones=2,
        karaoke_tempo=1.05,
    )
    try:
        missing = player.set_tracks([str(wav)], autoplay=True)
        assert missing == []
        assert player.state == "playing"
        assert player._karaoke_el is not None
        assert player._pitch_el is not None
        # Atomic live updates while playing
        player.set_karaoke(vocal_cut=0.5, key_semitones=-2, tempo=0.95)
        assert abs(player._karaoke_el.get_property("level") - 0.5) < 1e-4
        assert abs(player._pitch_el.get_property("pitch") - (2.0 ** (-2 / 12.0))) < 1e-3
        assert abs(player._pitch_el.get_property("tempo") - 0.95) < 1e-3
        # Live toggle Off -> cleanly rebuilds music pipeline without Karaoke DSP
        player.set_karaoke(enabled=False)
        assert player._karaoke_el is None
    finally:
        player.stop()


def test_engine_live_karaoke_layer_zero_rebuild():
    project = Project()
    project.scene.add_layer(Layer(
        id=new_id("layer"), kind="karaoke", name="Karaoke Lyrics",
        source="karaoke", box=(0.08, 0.72, 0.84, 0.24), z=5,
        widget_data={"theme": "neon", "demo_mode": True},
    ))
    frames: list = []
    engine = AnyCamEngine(
        project, preview=True, audio=True, canvas="cpu",
        canvas_w=320, canvas_h=180, fps=20, on_frame=lambda img: frames.append(img),
    )
    engine.build().start()
    try:
        pipe_id = id(engine.pipeline)
        project.karaoke.enabled = True
        project.karaoke.key_semitones = 3
        project.karaoke.theme = "ktv"
        engine.update_karaoke_settings(demo_mode=True)
        assert id(engine.pipeline) == pipe_id
        for _ in range(6):
            engine.pump(35)
    finally:
        rep = engine.stop()
    assert not rep.get("error"), rep.get("error")
    assert len(frames) > 0


# ---------------------------------------------------------------------------
# 4. Hotkeys, Tap-Sync Editor, UI Panel, and CLI Dispatch
# ---------------------------------------------------------------------------

def test_karaoke_hotkeys_conflict_free():
    assert hotkeys.conflicts(hotkeys.DEFAULTS) == {}
    assert hotkeys.DEFAULTS["karaoke-toggle"] == "Alt+Shift+K"


def test_lyric_sync_dialog_stamps_lines():
    from PySide6.QtWidgets import QApplication
    from anycam.ui.karaoke_panel import LyricSyncDialog

    _app = QApplication.instance() or QApplication([])
    now = {"pos": 4.25}
    dlg = LyricSyncDialog(initial_text="First line\nSecond line", position_getter=lambda: now["pos"])
    try:
        assert dlg.stamp_next_line() == 0
        now["pos"] = 9.50
        assert dlg.stamp_next_line() == 1
        out = dlg.lyric_text()
        assert "[00:04.25] First line" in out
        assert "[00:09.50] Second line" in out
    finally:
        dlg.close()


def test_karaoke_ui_subtab_and_ctl_dispatch():
    from PySide6.QtWidgets import QApplication
    from anycam.gui_many import ManyCamWindow

    _app = QApplication.instance() or QApplication([])
    win = ManyCamWindow(project=Project())
    try:
        # Music tab has Karaoke as subtab #4
        assert win.music_subtabs.count() == 4
        assert win.music_subtabs.tabText(3) == "Karaoke"

        # Enabling Karaoke auto-engages Karaoke Hall vocal FX when auto_vocal_fx=True
        assert win.set_karaoke_enabled(True) is True
        assert win.project.karaoke.enabled is True
        assert voice_changer.voice_changer_active(win.project.audio.voice_changer) is True
        assert win.project.audio.voice_changer.preset == "karaoke_hall"

        # Demo sweep creates a visible karaoke layer on the canvas
        win._karaoke_toggle_demo(True)
        klayer = win._find_karaoke_layer()
        assert klayer is not None and klayer.visible is True

        # CLI / ctl dispatch
        assert "karaoke" in win.ctl_action_names()
        assert win.ctl_dispatch({"action": "karaoke", "argument": "key:+3"})["ok"] is True
        assert win.project.karaoke.key_semitones == 3
        assert win.ctl_dispatch({"action": "karaoke", "argument": "vocal:60"})["ok"] is True
        assert abs(win.project.karaoke.vocal_cut - 0.60) < 1e-6
        assert win.ctl_dispatch({"action": "karaoke", "argument": "off"})["ok"] is True
        assert win.project.karaoke.enabled is False
        assert win.ctl_dispatch({"action": "karaoke", "argument": "bogus"})["ok"] is False
    finally:
        win.shutdown()
        win.close()


def test_karaoke_narrow_box_never_crashes_and_lrc_mtime_reloads(tmp_path):
    """P0-4 & P1-5b/f/g regression: narrow boxes never raise ValueError, break timestamps work, and mtime reloads."""
    assert karaoke.format_lrc_timestamp(59.996) == "[01:00.00]"
    assert karaoke.format_lrc_timestamp(0.0) == "[00:00.00]"

    lrc_file = tmp_path / "song.lrc"
    lrc_file.write_text(
        "[00:01.00] First line with very long karaoke lyrics text\n"
        "[00:03.00]\n"
        "[00:09.00] Second verse after instrumental break\n",
        encoding="utf-8",
    )
    parsed = karaoke.load_lyrics_file(lrc_file)
    assert len(parsed.lines) == 2
    assert abs(parsed.lines[0].end_s - 3.0) < 1e-3
    # At t=7.0s (2s before line 2), we are in the instrumental break with countdown pips
    _prev, cur, nxt, _prog, cd = parsed.state_at(7.0)
    assert cur is None and nxt is not None and 1.5 <= cd <= 2.5

    # Narrow 120x60 box at fractional progress must never raise Pillow crop ValueError
    w = karaoke.KaraokeWidget(120, 60)
    w.set_karaoke_state(
        pos_s=1.05, dur_s=20.0, title="Very Long Song Title For Portrait Mode",
        playing=False, key_semitones=2, vocal_cut=0.85, lyrics_file=str(lrc_file),
    )
    frame1 = w.frame(0.0)
    assert frame1.shape == (60, 120, 4)

    # Editing the .lrc file on disk reloads live on next state push
    lrc_file.write_text("[00:01.00] Updated live chorus line\n", encoding="utf-8")
    w.set_karaoke_state(pos_s=1.2, dur_s=20.0, lyrics_file=str(lrc_file))
    assert w._lyrics.lines[0].text == "Updated live chorus line"


def test_karaoke_auto_vocal_fx_reverts_on_disable():
    """P1-5e regression: disabling Karaoke turns off Karaoke Hall if Karaoke auto-enabled it."""
    from PySide6.QtWidgets import QApplication
    from anycam.gui_many import ManyCamWindow

    _app = QApplication.instance() or QApplication([])
    win = ManyCamWindow(project=Project())
    try:
        assert voice_changer.voice_changer_active(win.project.audio.voice_changer) is False
        win.set_karaoke_enabled(True)
        assert win.project.audio.voice_changer.preset == "karaoke_hall"
        win.set_karaoke_enabled(False)
        assert voice_changer.voice_changer_active(win.project.audio.voice_changer) is False
    finally:
        win.shutdown()
        win.close()
