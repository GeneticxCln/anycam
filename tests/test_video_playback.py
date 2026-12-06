"""Tests for video file playback: capping, instant teardown, low-latency audio, transport, live swap & error cards."""
from __future__ import annotations

import shutil
import subprocess
import time
from unittest import mock

import gi
import pytest

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from anycam import sources  # noqa: E402
from anycam.engine import source_pool  # noqa: E402
from anycam.model import Layer, Project, Scene, default_project  # noqa: E402
from anycam.pipeline import AnyCamEngine  # noqa: E402


def _make_video(path, *, size: str = "160x90", fps: int = 15, duration: float = 2.0,
                with_audio: bool = True, freq: int = 440) -> str:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg unavailable")
    cmd = ["ffmpeg", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc=size={size}:rate={fps}:duration={duration}"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)]
    else:
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(path)]
    subprocess.run(cmd, check=True)
    return str(path)


def _pump(engine: AnyCamEngine, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        engine.pump(25)


# ----------------------------------------------------------- P1: resolution cap & Discoverer fallback
def test_video_decode_size_is_capped_to_canvas_preserving_aspect():
    assert source_pool._capped_video_size((3840, 2160), 1920, 1080) == (1920, 1080)
    assert source_pool._capped_video_size((4096, 2160), 1920, 1080) == (1920, 1012)
    assert source_pool._capped_video_size((1280, 720), 1920, 1080) == (1280, 720)
    assert source_pool._capped_video_size((1080, 1920), 1920, 1080) == (608, 1080)
    assert source_pool._capped_video_size(None, 1280, 720) == (1280, 720)


def test_video_probe_falls_back_to_gstreamer_discoverer_without_ffprobe(tmp_path, monkeypatch):
    av = _make_video(tmp_path / "av.mp4", size="160x90", duration=0.8, with_audio=True)
    silent = _make_video(tmp_path / "silent.mp4", size="160x90", duration=0.8, with_audio=False)
    sources._VIDEO_SIZE_CACHE.clear()
    sources._AUDIO_PROBE_CACHE.clear()

    def no_ffprobe(*_args, **_kwargs):
        raise FileNotFoundError("ffprobe")

    monkeypatch.setattr(subprocess, "run", no_ffprobe)
    assert sources.video_size(av) == (160, 90)
    assert sources.video_has_audio(av) is True
    assert sources.video_has_audio(silent) is False


# ----------------------------------------------------------- P1: instant teardown & low-latency audio
def test_removing_video_layer_tears_down_decoder_immediately_and_uses_low_latency_audio(tmp_path):
    clip = _make_video(tmp_path / "clip.mp4", duration=2.0, with_audio=True)
    scene = Scene("s", "S")
    scene.add_layer(Layer("bg", "test", "BG", source="ball", box=(0, 0, 1, 1), z=1))
    vid = Layer("v1", "video", "Clip", source=clip, box=(0, 0, 1, 1), z=2)
    scene.add_layer(vid)
    proj = Project(name="vid-clean", scenes=[scene], active_scene="s")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 160, 90, 15

    eng = AnyCamEngine(proj, preview=True, audio=True, canvas="cpu",
                       on_frame=lambda _s: None).build()
    eng.start()
    try:
        _pump(eng, 0.5)
        # Verify low-latency interaudiosrc settings (120 ms instead of 1000 ms default)
        audio_src = eng._layer_audio["v1"][0]
        assert audio_src.get_property("buffer-time") == 120 * Gst.MSECOND
        assert audio_src.get_property("latency-time") == 20 * Gst.MSECOND
        assert any(e.spec.kind == "video" for e in eng.pool.entries())

        # Detaching a video layer must tear down its decoder immediately (NOT pin for 30 s!)
        eng.detach_layer("v1")
        assert not any(e.spec.kind == "video" for e in eng.pool.entries())
    finally:
        eng.stop()


# ----------------------------------------------------------- P2: transport, loop=False, live replace, corrupt card
def test_video_transport_pause_seek_restart_loop_false_and_live_replace(tmp_path):
    clip1 = _make_video(tmp_path / "one.mp4", duration=0.8, with_audio=True, freq=440)
    clip2 = _make_video(tmp_path / "two.mp4", duration=2.5, with_audio=True, freq=880)
    scene = Scene("s", "S")
    scene.add_layer(Layer("bg", "test", "BG", source="ball", box=(0, 0, 1, 1), z=1))
    vid = Layer("v1", "video", "One", source=clip1, box=(0, 0, 1, 1), z=2, loop=False)
    scene.add_layer(vid)
    proj = Project(name="vid-ctrl", scenes=[scene], active_scene="s")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 160, 90, 15

    eng = AnyCamEngine(proj, preview=True, audio=True, canvas="cpu",
                       on_frame=lambda _s: None).build()
    eng.start()
    try:
        # loop=False stops/pauses cleanly on final frame instead of looping at EOS
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            eng.pump(25)
            if eng.video_status("v1")["state"] == "paused":
                break
        st = eng.video_status("v1")
        assert st["loop"] is False
        assert st["state"] == "paused"
        video_entry = next(e for e in eng.pool.entries() if e.spec.kind == "video")
        assert video_entry.loops == 0 and video_entry.finished is True

        # Live replace swaps to clip2 with ZERO canvas rebuild!
        assert eng.replace_video_source("v1", clip2) is True
        assert vid.source == clip2
        assert eng.video_set_loop("v1", True) is True
        _pump(eng, 0.5)
        st2 = eng.video_status("v1")
        assert st2["state"] == "playing"
        assert st2["dur_s"] >= 2.0

        # Live seek, pause, resume, restart
        assert eng.video_seek("v1", 1.2) is True
        _pump(eng, 0.25)
        assert eng.video_status("v1")["pos_s"] >= 1.0
        assert eng.video_toggle_pause("v1") == "paused"
        assert eng.video_status("v1")["state"] == "paused"
        assert eng.video_toggle_pause("v1") == "playing"
        assert eng.video_restart("v1") is True
    finally:
        eng.stop()


def test_corrupt_video_swaps_live_to_error_card_without_affecting_other_layers(tmp_path):
    bad = tmp_path / "broken.mp4"
    bad.write_bytes(b"NOT VALID MP4 DATA" * 400)
    scene = Scene("s", "S")
    scene.add_layer(Layer("cam", "test", "Cam", source="ball", box=(0, 0, 0.5, 1), z=1))
    scene.add_layer(Layer("badv", "video", "Broken", source=str(bad), box=(0.5, 0, 0.5, 1), z=2))
    proj = Project(name="bad-vid", scenes=[scene], active_scene="s")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 320, 180, 15

    eng = AnyCamEngine(proj, preview=True, audio=False, canvas="cpu",
                       on_frame=lambda _s: None).build()
    eng.start()
    try:
        _pump(eng, 1.2)
        assert eng.report.error == ""
        assert eng._frame_count > 5
        assert "badv" in getattr(eng, "_video_error_cards", set())
        assert any("Broken" in err for err in eng.report.media_errors)
        # Failed decoder was detached & released, not lingering in SourcePool
        assert not any(e.spec.kind == "video" for e in eng.pool.entries())
    finally:
        eng.stop()


# ----------------------------------------------------------- GUI: dynamic audio guard, zero-rebuild playlist & controls
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_gui_video_audio_rebuild_guard_zero_rebuild_playlist_and_controls(qapp, tmp_path):
    from anycam.gui_many import ManyCamWindow

    av_clip = _make_video(tmp_path / "av.mp4", duration=1.0, with_audio=True)
    silent_clip = _make_video(tmp_path / "silent.mp4", duration=1.0, with_audio=False)

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        # 1. Engine running WITHOUT audio_mixer: adding audio-bearing video triggers rebuild once!
        fake_no_audio = mock.MagicMock()
        fake_no_audio.audio_mixer = None
        fake_no_audio.add_layer.return_value = True
        win.engine = fake_no_audio
        with mock.patch.object(win, "restart_engine") as restart_mock:
            v_av = win.add_layer("video", source=av_clip)
            assert v_av is not None
            assert restart_mock.call_count == 1

            # Adding silent video when audio_mixer is None needs ZERO rebuild!
            v_sil = win.add_layer("video", source=silent_clip)
            assert v_sil is not None
            assert restart_mock.call_count == 1

        # 2. Engine running WITH audio_mixer: playlist add/clear & live replace need ZERO rebuild!
        fake_with_audio = mock.MagicMock()
        fake_with_audio.audio_mixer = object()
        fake_with_audio.add_layer.return_value = True
        fake_with_audio.replace_video_source.return_value = True
        fake_with_audio.video_toggle_pause.return_value = "paused"
        fake_with_audio.video_status.return_value = {
            "state": "playing", "pos_s": 0.2, "dur_s": 1.0, "loop": True, "error": "", "source": av_clip,
        }
        win.engine = fake_with_audio

        with mock.patch.object(win, "restart_engine") as restart_mock:
            assert win.add_playlist_items([av_clip, silent_clip]) == 2
            assert restart_mock.call_count == 0
            assert fake_with_audio.add_layer.call_count == 2

            # Select a video layer -> Video playback controls enable and work live
            win.preview.select_layer(v_av.id)
            win._sync_layer_volume(v_av)
            assert win.video_play_btn.isEnabled() is True
            win._video_toggle_pause()
            fake_with_audio.video_toggle_pause.assert_called_with(v_av.id)
            win.video_loop_check.setChecked(False)
            assert v_av.loop is False
            fake_with_audio.video_set_loop.assert_called_with(v_av.id, False)

            # Live replace video file
            assert win.replace_video_layer(v_av.id, path=silent_clip) is True
            fake_with_audio.replace_video_source.assert_called_with(v_av.id, silent_clip)
            assert restart_mock.call_count == 0

            # Clear playlist -> zero rebuild!
            win._clear_playlist()
            assert restart_mock.call_count == 0
            assert fake_with_audio.detach_layer.call_count == 2
    finally:
        win.engine = None
        win.close()


def test_hide_then_show_video_preserves_loop_false(tmp_path):
    clip = _make_video(tmp_path / "oneshot.mp4", duration=1.0, with_audio=False)
    scene = Scene("s1", "OneShot")
    scene.add_layer(Layer("bg", "test", "BG", source="ball", box=(0, 0, 1, 1), z=1))
    scene.add_layer(Layer("v1", "video", "OneShot", source=clip, box=(0, 0, 1, 1), z=2, loop=False))
    proj = Project(name="oneshot-test", scenes=[scene], active_scene="s1")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 160, 90, 15
    eng = AnyCamEngine(proj, preview=True, audio=False, canvas="cpu",
                       on_frame=lambda _s: None).build()
    eng.start()
    try:
        _pump(eng, 0.35)
        assert eng.video_status("v1")["loop"] is False
        assert eng.set_layer_visible("v1", False) is True
        assert eng.set_layer_visible("v1", True) is True
        assert eng.video_status("v1")["loop"] is False
    finally:
        eng.stop()
