"""Tests for the isolated MusicPlayer engine, live controls, tags, NowPlaying sync & UI."""
from __future__ import annotations

import math
import shutil
import struct
import subprocess
import time
import wave
from unittest import mock

import pytest
from PIL import Image

from anycam import music
from anycam.engine import audio_helpers
from anycam.model import AudioConfig, Layer, Project, Scene, default_project
from anycam.pipeline import AnyCamEngine


def write_tone(path, seconds: float = 1.5, freq: float = 440.0, amplitude: float = 0.5) -> str:
    rate = 48000
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"".join(
            struct.pack("<h", int(amplitude * 32767 * math.sin(2 * math.pi * freq * i / rate)))
            for i in range(int(rate * seconds))
        ))
    return str(path)


def make_engine(audio: AudioConfig, *, extra_layers: list[Layer] | None = None) -> AnyCamEngine:
    scene = Scene("s_music", "Music")
    scene.add_layer(Layer("bg", "test", "BG", source="ball", box=(0, 0, 1, 1), z=1))
    for layer in extra_layers or ():
        scene.add_layer(layer)
    proj = Project(name="music-test", scenes=[scene], active_scene="s_music")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 160, 90, 15
    proj.audio = audio
    return AnyCamEngine(proj, preview=True, audio=True, canvas="cpu",
                        on_frame=lambda _sample: None).build()


def pump_for(engine: AnyCamEngine, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        engine.pump(30)


# ------------------------------------------------------------------ P0 fixes
def test_corrupt_audio_file_never_crashes_canvas_never_deadlocks_and_auto_skips(tmp_path):
    bad = tmp_path / "corrupt.mp3"
    bad.write_bytes(b"THIS IS NOT AUDIO DATA" * 200)
    good = write_tone(tmp_path / "good.wav", seconds=2.0, freq=520.0)

    eng = make_engine(AudioConfig(media_file=str(bad), media_playlist=[good], media_loop=True))
    eng.start()
    try:
        pump_for(eng, 1.5)
        # Main video canvas stays 100% healthy with zero fatal error
        assert eng.report.error == ""
        # Player auto-skipped the corrupt track onto the valid second track
        st = eng.music_status()
        assert st["index"] == 1
        assert st["state"] == "playing"
        peak, _rms = eng.audio_levels().get("media", (-100.0, -100.0))
        assert peak > -20.0, eng.audio_levels()
    finally:
        t0 = time.monotonic()
        eng.stop()
        assert time.monotonic() - t0 < 2.0, "engine.stop() hung after corrupt audio track"


def test_stop_while_music_is_playing_is_fast_no_eos_timeout(tmp_path):
    tone = write_tone(tmp_path / "song.wav", seconds=3.0)
    eng = make_engine(AudioConfig(media_file=tone, media_loop=True))
    eng.start()
    try:
        pump_for(eng, 0.8)
        peak, _rms = eng.audio_levels().get("media", (-100.0, -100.0))
        assert peak > -20.0
    finally:
        t0 = time.monotonic()
        eng.stop()
        elapsed = time.monotonic() - t0
    assert elapsed < 1.8, f"engine.stop() took {elapsed:.2f}s (expected fast isolated stop)"


# ------------------------------------------------------------------ P1 fixes
def test_live_zero_rebuild_transport_seek_queue_repeat_and_shuffle(tmp_path):
    t1 = write_tone(tmp_path / "alpha.wav", seconds=2.5, freq=330.0)
    t2 = write_tone(tmp_path / "beta.wav", seconds=2.5, freq=660.0)
    t3 = write_tone(tmp_path / "gamma.wav", seconds=2.5, freq=880.0)

    # Start with NO music files yet, only audio mixer active — add tracks live!
    eng = make_engine(AudioConfig())
    eng.start()
    try:
        assert eng.music_status()["state"] == "stopped"
        assert eng.music_add_tracks([t1, t2], autoplay_if_idle=True) == 2
        pump_for(eng, 0.6)
        st = eng.music_status()
        assert st["state"] == "playing" and st["index"] == 0
        assert st["dur_s"] >= 2.0

        # Seek forward live
        assert eng.music_seek(1.2) is True
        pump_for(eng, 0.25)
        assert eng.music_status()["pos_s"] >= 1.0

        # Pause & Resume live
        assert eng.music_toggle_pause() == "paused"
        assert eng.music_status()["state"] == "paused"
        assert eng.music_toggle_pause() == "playing"
        assert eng.music_status()["state"] == "playing"

        # Next / Previous / Add / Move / Remove / Clear live
        assert eng.music_next() is True
        assert eng.music_status()["index"] == 1
        assert eng.music_add_tracks([t3]) == 1
        assert len(eng.music_status()["tracks"]) == 3
        assert eng.music_move_track(2, -1) == 1
        assert eng.music_status()["tracks"][1].endswith("gamma.wav")

        # Live Shuffle & Repeat One / Off
        eng.music_set_repeat("one")
        assert eng.music_status()["repeat"] == "one"
        eng.music_set_shuffle(True)
        assert eng.music_status()["shuffle"] is True

        assert eng.music_remove_track(0) is True
        assert len(eng.music_status()["tracks"]) == 2
        eng.music_stop()
        assert eng.music_status()["state"] == "stopped"
        eng.music_clear()
        assert eng.music_status()["tracks"] == []
    finally:
        eng.stop()


def test_local_music_monitor_respects_server_and_desktop_feedback_guard(tmp_path, monkeypatch):
    tone = write_tone(tmp_path / "t.wav", seconds=1.0)

    # No PulseAudio server -> refuses cleanly without failing playback
    monkeypatch.setattr(audio_helpers, "audio_server_socket", lambda _kind: "")
    p = music.MusicPlayer(local_monitor=True)
    p.set_tracks([tone], autoplay=True)
    try:
        assert p.state == "playing"
        assert "PulseAudio" in p.monitor_error
        assert p._pipeline.get_by_name("music_mon_sink") is None
    finally:
        p.stop()

    # Desktop feedback loop guard -> refuses local monitor on same sink
    monkeypatch.setattr(audio_helpers, "audio_server_socket", lambda _kind: "/run/fake")
    p2 = music.MusicPlayer(
        local_monitor=True,
        monitor_device="alsa_output.speakers",
        desktop_device="alsa_output.speakers.monitor",
    )
    p2.set_tracks([tone], autoplay=True)
    try:
        assert p2.state == "playing"
        assert "loop" in p2.monitor_error
        assert p2._pipeline.get_by_name("music_mon_sink") is None
    finally:
        p2.stop()

    # Different device with server available -> builds music_mon_sink + volume
    p3 = music.MusicPlayer(
        local_monitor=True,
        monitor_device="alsa_output.headphones",
        desktop_device="alsa_output.speakers.monitor",
        gain_db=-6.0,
        muted=True,
    )
    pipe = p3._build_pipeline_for(tone)
    try:
        assert p3.monitor_error == ""
        mon_sink = pipe.get_by_name("music_mon_sink")
        assert mon_sink is not None
        assert mon_sink.get_property("device") == "alsa_output.headphones"
        assert p3._mon_volume is not None
        assert p3._mon_volume.get_property("mute") is True
        p3.set_muted(False)
        assert p3._mon_volume.get_property("mute") is False
    finally:
        pipe.set_state(music.Gst.State.NULL)
        p3.stop()


# ------------------------------------------------------------------ P2 fixes
def test_id3_tags_embedded_art_and_live_now_playing_sync_across_tracks(tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg unavailable")
    cover = tmp_path / "cover.jpg"
    Image.new("RGB", (64, 64), (220, 40, 80)).save(cover)
    track1 = tmp_path / "track1.mp3"
    track2 = tmp_path / "track2.mp3"
    for path, title, artist in (
        (track1, "Midnight Fireworks", "AnyCam Synth"),
        (track2, "Golden Sunrise", "Studio Orchestra"),
    ):
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-i", str(cover),
            "-map", "0:a", "-map", "1:v",
            "-metadata", f"title={title}",
            "-metadata", f"artist={artist}",
            "-c:a", "libmp3lame", "-c:v", "mjpeg", "-disposition:v", "attached_pic",
            str(path),
        ], check=True)

    np_layer = Layer(
        "np1", "now_playing", "Now Playing", source="Now Playing",
        box=(0.05, 0.70, 0.75, 0.25), z=20,
        widget_data={"source": "music", "show_bars": True},
    )
    # Intentionally leave media_file="" and put tracks ONLY in media_playlist!
    eng = make_engine(
        AudioConfig(media_file="", media_playlist=[str(track1), str(track2)], media_loop=True),
        extra_layers=[np_layer],
    )
    eng.start()
    try:
        pump_for(eng, 0.9)
        ctrl = eng._layer_chains["np1"].control
        assert eng.report.error == ""
        assert eng.music_status()["title"] == "Midnight Fireworks"
        assert eng.music_status()["artist"] == "AnyCam Synth"
        assert ctrl._poll_if_due() == ("Midnight Fireworks", "AnyCam Synth")

        # Skip live to track 2 -> NowPlayingWidget updates automatically with zero rebuild!
        assert eng.music_next() is True
        pump_for(eng, 0.8)
        assert eng.music_status()["title"] == "Golden Sunrise"
        assert eng.music_status()["artist"] == "Studio Orchestra"
        assert ctrl._poll_if_due() == ("Golden Sunrise", "Studio Orchestra")
    finally:
        eng.stop()


# ------------------------------------------------------------------ GUI Music tab
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_gui_music_tab_live_controls_and_settings_sync(qapp, tmp_path):
    from anycam.gui_many import ManyCamWindow

    t1 = write_tone(tmp_path / "one.wav", seconds=1.0)
    t2 = write_tone(tmp_path / "two.wav", seconds=1.0)

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        assert win.side_tabs.tabText(win._music_inspector_index) == "Music"

        fake_engine = mock.MagicMock()
        fake_engine.music_player = object()
        fake_engine.music_status.return_value = {
            "state": "playing", "index": 0, "tracks": [t1, t2],
            "title": "one", "artist": "AnyCam Music", "path": t1,
            "pos_s": 0.2, "dur_s": 1.0, "repeat": "all", "shuffle": False,
            "local_monitor": False, "error": "", "monitor_error": "",
        }
        win.engine = fake_engine

        with mock.patch.object(win, "restart_engine") as restart_mock:
            # Adding tracks via Music tab uses live API with ZERO restart!
            assert win.music_add_queue_items([t1, t2], autoplay_if_idle=True) == 2
            assert win.music_queue_list.count() == 2
            assert win.project.audio.media_file == t1
            assert win.project.audio.media_playlist == [t2]
            fake_engine.music_add_tracks.assert_called_once()
            assert restart_mock.call_count == 0

            # Repeat cycle & Shuffle & Speakers apply live with ZERO restart
            win._music_cycle_repeat()
            assert win.project.audio.media_repeat == "one"
            fake_engine.music_set_repeat.assert_called_with("one")

            win.music_shuffle_btn.setChecked(True)
            assert win.project.audio.media_shuffle is True
            fake_engine.music_set_shuffle.assert_called_with(True)

            win.music_monitor_btn.setChecked(True)
            assert win.project.audio.media_monitor is True
            fake_engine.music_set_local_monitor.assert_called_with(True)

            # Reorder track up/down live
            win.music_queue_list.setCurrentRow(1)
            win._music_move_selected(-1)
            assert win.project.audio.media_file == t2
            fake_engine.music_move_track.assert_called_with(1, -1)

            # Settings -> Media Clear button updates media_file live
            win._clear_media_file()
            assert win.project.audio.media_file == ""
            assert restart_mock.call_count == 0

            # Clear queue live
            win._music_clear_all()
            assert win.music_queue_list.count() == 0
            fake_engine.music_clear.assert_called_once()
            assert restart_mock.call_count == 0
    finally:
        win.engine = None
        win.close()


def test_master_monitor_prevents_double_music_speakers_and_clears_stale_error(tmp_path, monkeypatch):
    tone = write_tone(tmp_path / "ok.wav", seconds=1.5)
    monkeypatch.setattr(audio_helpers, "audio_server_socket", lambda _kind: "/run/fake")

    p = music.MusicPlayer(
        local_monitor=True,
        monitor_device="alsa_output.headphones",
        master_monitor_active=True,
    )
    p.set_tracks([tone], autoplay=True)
    try:
        assert p.state == "playing"
        assert "Master Monitor" in p.monitor_error
        assert p._pipeline.get_by_name("music_mon_sink") is None
    finally:
        p.stop()

    # Stale media_error from a missing track clears once a valid track starts playing
    eng = make_engine(AudioConfig(media_file=str(tmp_path / "does_not_exist.mp3")))
    eng.start()
    try:
        assert "not found" in eng.report.media_error
        eng.music_set_tracks([tone], autoplay=True)
        pump_for(eng, 0.35)
        assert eng.music_status()["state"] == "playing"
        assert eng.report.media_error == ""
    finally:
        eng.stop()


def test_music_player_survives_engine_rebuild_without_changing_song(tmp_path):
    """P0-1 regression: changing layout/orientation/FPS rebuilds must NOT change or restart the playing song."""
    from PySide6.QtWidgets import QApplication
    from anycam.gui_many import ManyCamWindow

    t1 = write_tone(tmp_path / "song_a.wav", seconds=3.0, freq=440.0)
    t2 = write_tone(tmp_path / "song_b.wav", seconds=3.0, freq=523.25)
    t3 = write_tone(tmp_path / "song_c.wav", seconds=3.0, freq=659.25)

    _app = QApplication.instance() or QApplication([])
    proj = Project(scenes=[Scene("s1", "Main", layers=[Layer("cam1", "test", "Test", box=(0.0, 0.0, 1.0, 1.0))])], active_scene="s1")
    proj.audio.media_file = t1
    proj.audio.media_playlist = [t2, t3]
    proj.audio.media_shuffle = True
    proj.audio.media_monitor = False
    proj.soundboard.local_monitor = False

    win = ManyCamWindow(project=proj)
    try:
        win.headless = True
        win.start_engine()
        assert win.engine is not None
        player_before = win.engine.music_player
        assert player_before is not None
        # Explicitly start track 2 (index 1) while shuffle is ON
        win.engine.music_set_tracks([t1, t2, t3], autoplay=True, start_index=1)
        pump_for(win.engine, 0.35)
        st_before = win.engine.music_status()
        assert st_before["state"] == "playing"
        assert st_before["index"] == 1
        assert st_before["path"] == t2

        # Trigger full canvas rebuild (as happens on Portrait/Landscape or resolution switch)
        win.restart_engine()
        assert win.engine is not None
        assert win.engine.music_player is player_before
        pump_for(win.engine, 0.20)
        st_after = win.engine.music_status()
        assert st_after["state"] == "playing"
        assert st_after["index"] == 1
        assert st_after["path"] == t2
    finally:
        win.shutdown()
        win.close()


def test_shuffle_honors_start_index_and_preserves_played_prefix_on_add(tmp_path):
    """P1-3 & P2-1 regression: explicit start_index works while shuffled, and add_tracks keeps history."""
    tracks = [write_tone(tmp_path / f"t{i}.wav", seconds=1.0, freq=400.0 + i * 40.0) for i in range(4)]
    p = music.MusicPlayer(shuffle=True, repeat="all", local_monitor=False)
    try:
        p.set_tracks(tracks[:3], autoplay=False, start_index=2)
        assert p.index == 2
        assert p.current_path == tracks[2]
        assert p._play_order[0] == 2
        p.add_tracks([tracks[3]], autoplay_if_idle=False)
        assert p.index == 2
        assert p._play_order[0] == 2
        assert sorted(p._play_order) == [0, 1, 2, 3]
    finally:
        p.stop()


def test_music_stream_url_is_not_flagged_missing():
    """P1-10a regression: HTTP/HTTPS radio streams are not checked with Path.exists()."""
    eng = make_engine(AudioConfig(media_file="https://stream.example.invalid/radio.mp3"))
    assert "not found" not in (eng.report.media_error or "")
