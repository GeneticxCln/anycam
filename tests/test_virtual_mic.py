"""Tests for persistent VirtualMicOutput, loop guards, echo-free routing & live UI."""
from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import time
import wave
from unittest import mock

import gi
import pytest

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from anycam import config  # noqa: E402
from anycam.engine import audio_helpers  # noqa: E402
from anycam.engine.outputs import vmic  # noqa: E402
from anycam.model import AudioConfig, Layer, Project, Scene, default_project  # noqa: E402
from anycam.pipeline import AnyCamEngine  # noqa: E402


def _write_tone(path, seconds: float = 2.0, freq: float = 440.0, amplitude: float = 0.6) -> str:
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


def _make_engine(audio: AudioConfig, *, vmic_output=None) -> AnyCamEngine:
    scene = Scene("s_vm", "VMic")
    scene.add_layer(Layer("bg", "test", "BG", source="ball", box=(0, 0, 1, 1), z=1))
    proj = Project(name="vmic-test", scenes=[scene], active_scene="s_vm")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 160, 90, 15
    proj.audio = audio
    return AnyCamEngine(proj, preview=True, audio=True, canvas="cpu",
                        vmic_output=vmic_output,
                        on_frame=lambda _s: None).build()


# ----------------------------------------------------------- P0: feedback guards
def test_config_filters_anycam_virtual_mic_and_bus_from_sources_sinks_and_auto_mic(monkeypatch):
    fake_sources = [
        {"name": "anycam-microphone", "description": "AnyCam Microphone", "properties": {}},
        {"name": "anycam-vmic-bus.monitor", "description": "Monitor of AnyCam Microphone Bus", "properties": {}},
        {"name": "alsa_input.usb-real-mic", "description": "USB Condenser Mic", "properties": {}},
    ]
    fake_sinks = [
        {"name": "anycam-vmic-bus", "description": "AnyCam Microphone Bus"},
        {"name": "alsa_output.speakers", "description": "Desktop Speakers"},
    ]

    def fake_stdout(cmd, **_kw):
        if "sources" in cmd:
            return 0, json.dumps(fake_sources)
        if "sinks" in cmd:
            return 0, json.dumps(fake_sinks)
        return 1, ""

    monkeypatch.delenv("ANYCAM_MIC", raising=False)
    monkeypatch.setattr(config, "_run_stdout", fake_stdout)

    srcs = config.list_audio_sources()
    assert [s.name for s in srcs] == ["alsa_input.usb-real-mic"]
    assert len(config.list_audio_sources(include_virtual=True)) == 3

    sinks = config.list_audio_sinks()
    assert [s.name for s in sinks] == ["alsa_output.speakers"]
    assert len(config.list_audio_sinks(include_virtual=True)) == 2

    # Even if AnyCam Microphone appears first in pactl output, auto-mic NEVER selects it!
    assert config.microphone() == "alsa_input.usb-real-mic"


def test_audio_config_virtual_mic_fields_round_trip_and_sanitize():
    from dataclasses import asdict

    cfg = AudioConfig(
        virtual_mic=True,
        virtual_mic_route="voice",
        virtual_mic_name="Studio Broadcast Mic",
        virtual_mic_channels=1,
    )
    rt = AudioConfig.from_dict(asdict(cfg))
    assert rt.virtual_mic is True
    assert rt.virtual_mic_route == "voice"
    assert rt.virtual_mic_name == "Studio Broadcast Mic"
    assert rt.virtual_mic_channels == 1

    bad = AudioConfig.from_dict({
        "virtual_mic_route": "invalid_route",
        "virtual_mic_channels": 99,
    })
    assert bad.virtual_mic_route == "no_desktop"
    assert bad.virtual_mic_channels == 2


# --------------------------------------------------- P0/P1: backend & fallback
def test_virtual_mic_output_pulse_fallback_and_no_server_error(monkeypatch):
    # Neither PipeWire nor PulseAudio running -> crisp error
    monkeypatch.setattr(audio_helpers, "audio_server_socket", lambda _kind: "")
    out = vmic.VirtualMicOutput()
    try:
        assert out.start("My Mic") is False
        assert out.active is False
        assert "PipeWire is not running" in out.error
    finally:
        out.stop()

    # PulseAudio-only fallback -> loads null-sink + remap-source, creates pulsesink, unloads cleanly
    monkeypatch.setattr(audio_helpers, "audio_server_socket",
                        lambda kind: "/run/fake/pulse" if kind == "pulse" else "")
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/pactl" if cmd == "pactl" else None)

    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        if cmd[:3] == ["pactl", "list", "short"]:
            return 0, ""
        if cmd[:3] == ["pactl", "load-module", "module-null-sink"]:
            return 0, "42"
        if cmd[:3] == ["pactl", "load-module", "module-remap-source"]:
            return 0, "43"
        if cmd[:2] == ["pactl", "unload-module"]:
            return 0, ""
        return 1, ""

    monkeypatch.setattr(config, "run", fake_run)
    out2 = vmic.VirtualMicOutput()
    try:
        assert out2.start("Podcast Mic", channels=1) is True
        assert out2.active is True
        assert out2.backend == "pulse"
        assert out2.channels == 1
        sink = out2.make_sink("test_vmic_sink")
        assert sink is not None
        assert sink.get_factory().get_name() == "pulsesink"
        assert sink.get_property("device") == out2.bus_name
    finally:
        out2.stop()
    unloaded = [c[2] for c in calls if c[:2] == ["pactl", "unload-module"]]
    assert unloaded == ["43", "42"]


# ----------------------------------------------------------- P1: echo-free routing
def test_virtual_mic_routing_no_desktop_voice_and_master(tmp_path):
    tone = _write_tone(tmp_path / "song.wav", seconds=1.5)

    # 1. no_desktop with desktop_device -> builds pre_desktop_audio_tee excluding desktop
    eng_nd = _make_engine(AudioConfig(
        media_file=tone,
        desktop_device="alsa_output.fake.monitor",
        virtual_mic=False,
        virtual_mic_route="no_desktop",
    ))
    try:
        assert eng_nd._pre_desktop_tee is not None
        assert eng_nd._vmic_source_tee(eng_nd._audio_raw_tee) is eng_nd._pre_desktop_tee
        assert eng_nd._content_mixer is not eng_nd.audio_mixer
    finally:
        eng_nd.stop()

    # 2. master route -> taps full audio_raw_tee
    eng_m = _make_engine(AudioConfig(
        media_file=tone,
        desktop_device="alsa_output.fake.monitor",
        virtual_mic=False,
        virtual_mic_route="master",
    ))
    try:
        assert eng_m._vmic_source_tee(eng_m._audio_raw_tee) is eng_m._audio_raw_tee
    finally:
        eng_m.stop()

    # 3. voice route when mic is disabled -> _vmic_source_tee is None (streams silence, never music)
    eng_v = _make_engine(AudioConfig(
        media_file=tone,
        mic_enabled=False,
        virtual_mic=False,
        virtual_mic_route="voice",
    ))
    try:
        assert eng_v._mic_raw_tee is None
        assert eng_v._vmic_source_tee(eng_v._audio_raw_tee) is None
    finally:
        eng_v.stop()


# --------------------------------------------------- P0 live PipeWire test
def test_virtual_mic_output_pipewire_live_audio_and_rebuild_continuity(tmp_path):
    if (not audio_helpers.audio_server_socket("pipewire")
            or shutil.which("pw-loopback") is None
            or Gst.ElementFactory.find("pipewiresink") is None
            or Gst.ElementFactory.find("pulsesrc") is None):
        pytest.skip("live PipeWire + pw-loopback + pulsesrc unavailable")

    tone1 = _write_tone(tmp_path / "t1.wav", seconds=2.5, freq=440.0, amplitude=0.6)
    tone2 = _write_tone(tmp_path / "t2.wav", seconds=2.5, freq=880.0, amplitude=0.6)

    bus_name = "anycam-vmic-test-bus"
    src_name = "anycam-vmic-test-src"
    out = vmic.VirtualMicOutput()
    assert out.start("AnyCam Test Mic", channels=2, bus_name=bus_name, source_name=src_name) is True
    assert out.backend == "pipewire"

    # Verify zero speaker clutter & visible virtual mic source
    sinks_out = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True).stdout
    sources_out = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True).stdout
    assert bus_name not in sinks_out
    assert src_name in sources_out

    # Continuous consumer (simulates Discord/Zoom staying connected across an engine rebuild)
    cap = Gst.Pipeline.new("vmic_test_consumer")
    csrc = Gst.ElementFactory.make("pulsesrc")
    csrc.set_property("device", src_name)
    cconv = Gst.ElementFactory.make("audioconvert")
    ccaps = Gst.ElementFactory.make("capsfilter")
    ccaps.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=F32LE,rate=48000,channels=2"))
    csink = Gst.ElementFactory.make("appsink")
    csink.set_property("sync", False)
    for el in (csrc, cconv, ccaps, csink):
        cap.add(el)
    assert csrc.link(cconv) and cconv.link(ccaps) and ccaps.link(csink)
    cap.set_state(Gst.State.PLAYING)

    def pull_rms(seconds: float) -> tuple[int, float]:
        end = time.monotonic() + seconds
        chunks = []
        while time.monotonic() < end:
            s = csink.emit("try-pull-sample", 40 * Gst.MSECOND)
            if s is not None:
                buf = s.get_buffer()
                ok, info = buf.map(Gst.MapFlags.READ)
                if ok:
                    chunks.append(bytes(info.data))
                    buf.unmap(info)
        raw = b"".join(chunks)
        n = len(raw) // 4
        if n < 2:
            return 0, 0.0
        samples = struct.unpack(f"<{n}f", raw[:n * 4])
        rms = math.sqrt(sum(x * x for x in samples) / n)
        return len(raw), rms

    try:
        # Engine 1 feeds VirtualMicOutput
        e1 = _make_engine(AudioConfig(media_file=tone1, media_loop=True, virtual_mic=True),
                          vmic_output=out)
        e1.start()
        try:
            end = time.monotonic() + 0.5
            while time.monotonic() < end:
                e1.pump(30)
            n1, rms1 = pull_rms(0.55)
            assert n1 > 50000 and rms1 > 0.15, f"Engine 1 weak/missing audio: bytes={n1} rms={rms1}"
        finally:
            e1.stop()

        # Virtual mic MUST still be active during canvas rebuild!
        assert out.active is True

        # Engine 2 attaches to the SAME VirtualMicOutput -> SAME consumer keeps receiving audio!
        e2 = _make_engine(AudioConfig(media_file=tone2, media_loop=True, virtual_mic=True),
                          vmic_output=out)
        e2.start()
        try:
            end = time.monotonic() + 0.5
            while time.monotonic() < end:
                e2.pump(30)
            n2, rms2 = pull_rms(0.55)
            assert n2 > 50000 and rms2 > 0.15, f"Engine 2 audio lost after rebuild: bytes={n2} rms={rms2}"

            # Live detach & re-attach with ZERO rebuild!
            e2.detach_vmic()
            assert e2.report.virtual_mic == ""
            assert e2.attach_vmic(out) is True
            assert e2.report.virtual_mic == "AnyCam Test Mic"
        finally:
            e2.stop()
    finally:
        cap.set_state(Gst.State.NULL)
        out.stop()
        assert out.active is False


# --------------------------------------------------- P2: GUI dock, settings & ctl
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_gui_live_zero_rebuild_virtual_mic_toggle_route_and_ctl_state(qapp):
    from anycam.gui_many import ManyCamWindow

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        fake_engine = mock.MagicMock()
        fake_engine.audio_mixer = object()
        fake_engine.attach_vmic.return_value = True
        fake_engine.music_status.return_value = {
            "state": "stopped", "index": -1, "tracks": [], "title": "", "artist": "",
            "path": "", "pos_s": 0.0, "dur_s": 0.0, "repeat": "all", "shuffle": False,
            "local_monitor": False, "error": "", "monitor_error": "",
        }
        win.engine = fake_engine

        fake_vmic = mock.MagicMock()
        fake_vmic.active = True
        fake_vmic.description = "AnyCam Microphone"
        fake_vmic.error = ""

        with mock.patch.object(win, "restart_engine") as restart_mock, \
             mock.patch.object(win, "_start_vmic_output",
                               side_effect=lambda: (setattr(win, "_vmic_output", fake_vmic) or True)):
            # Click dock VMic pill -> attaches live with ZERO restart!
            win.dock_vmic_btn.setChecked(True)
            assert win.project.audio.virtual_mic is True
            assert win.virtual_mic_check.isChecked() is True
            assert win.ctl_state()["virtual_mic"] is True
            fake_engine.attach_vmic.assert_called_once_with(fake_vmic)
            assert restart_mock.call_count == 0

            # Switch virtual mic route live -> re-attaches with ZERO restart!
            win.vmic_route_combo.setCurrentIndex(win.vmic_route_combo.findData("voice"))
            assert win.project.audio.virtual_mic_route == "voice"
            assert fake_engine.attach_vmic.call_count == 2
            assert restart_mock.call_count == 0

            # Switch channels & name live -> ZERO restart!
            win.vmic_channels_combo.setCurrentIndex(win.vmic_channels_combo.findData(1))
            assert win.project.audio.virtual_mic_channels == 1
            win.vmic_name_edit.setText("Podcast Mic")
            win._vmic_device_changed()
            assert win.project.audio.virtual_mic_name == "Podcast Mic"
            assert restart_mock.call_count == 0

            # Toggle OFF via checkbox -> detaches live with ZERO restart!
            win.virtual_mic_check.setChecked(False)
            assert win.project.audio.virtual_mic is False
            assert win.dock_vmic_btn.isChecked() is False
            assert win.ctl_state()["virtual_mic"] is False
            fake_engine.detach_vmic.assert_called()
            assert restart_mock.call_count == 0
    finally:
        win.engine = None
        win._vmic_output = None
        win.close()
