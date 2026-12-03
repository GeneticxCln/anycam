"""Tests for opt-in VirtualSpeakerBus, per-app stream router, feedback unblock & UI."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import asdict
from unittest import mock

import gi
import pytest

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from anycam import config  # noqa: E402
from anycam.engine import audio_helpers  # noqa: E402
from anycam.engine.outputs import vspeaker  # noqa: E402
from anycam.model import AudioConfig, Layer, Project, Scene, default_project  # noqa: E402
from anycam.pipeline import AnyCamEngine  # noqa: E402


# ----------------------------------------------------------- config & model
def test_config_filters_anycam_virtual_speaker_from_sinks_and_auto_mic(monkeypatch):
    fake_sources = [
        {"name": "anycam-virtual-speaker.monitor", "description": "Monitor of AnyCam Virtual Speaker", "properties": {}},
        {"name": "alsa_input.usb-real-mic", "description": "USB Mic", "properties": {}},
    ]
    fake_sinks = [
        {"name": "anycam-virtual-speaker", "description": "AnyCam Virtual Speaker"},
        {"name": "alsa_output.headphones", "description": "Studio Headphones"},
    ]

    def fake_stdout(cmd, **_kw):
        if "sources" in cmd:
            return 0, json.dumps(fake_sources)
        if "sinks" in cmd:
            return 0, json.dumps(fake_sinks)
        return 1, ""

    monkeypatch.delenv("ANYCAM_MIC", raising=False)
    monkeypatch.setattr(config, "_run_stdout", fake_stdout)

    assert [s.name for s in config.list_audio_sinks()] == ["alsa_output.headphones"]
    assert [s.name for s in config.list_audio_sources()] == ["alsa_input.usb-real-mic"]
    assert config.microphone() == "alsa_input.usb-real-mic"


def test_audio_config_virtual_speaker_fields_round_trip():
    cfg = AudioConfig(
        virtual_speaker=True,
        virtual_speaker_name="Stream Audio Bus",
        virtual_speaker_hear_locally=False,
        virtual_speaker_output_device="alsa_output.headphones",
    )
    rt = AudioConfig.from_dict(asdict(cfg))
    assert rt.virtual_speaker is True
    assert rt.virtual_speaker_name == "Stream Audio Bus"
    assert rt.virtual_speaker_hear_locally is False
    assert rt.virtual_speaker_output_device == "alsa_output.headphones"


# ----------------------------------------------------------- per-app router
def test_list_playback_apps_excludes_anycam_and_routes_and_restores(monkeypatch):
    fake_sinks = [
        {"index": 62, "name": "alsa_output.headphones"},
        {"index": 178, "name": "anycam-virtual-speaker"},
    ]
    fake_inputs = [
        # AnyCam's own process -> MUST be excluded!
        {"index": 10, "sink": 62, "properties": {"application.process.id": str(os.getpid()), "application.name": "AnyCam"}},
        # AnyCam loopback node -> MUST be excluded!
        {"index": 11, "sink": 62, "properties": {"node.name": "anycam-virtual-speaker-out", "application.name": "pw-loopback"}},
        # External Spotify routed to virtual speaker
        {"index": 21, "sink": 178, "properties": {"application.name": "Spotify", "media.name": "Synthwave"}},
        # External Discord on hardware headphones
        {"index": 22, "sink": 62, "properties": {"application.name": "Discord", "media.name": "Voice"}},
    ]
    moves: list[tuple[str, str]] = []

    def fake_run(cmd, **_kw):
        if cmd[:4] == ["pactl", "-f", "json", "list"] and cmd[4] == "sinks":
            return 0, json.dumps(fake_sinks)
        if cmd[:4] == ["pactl", "-f", "json", "list"] and cmd[4] == "sink-inputs":
            return 0, json.dumps(fake_inputs)
        if cmd[:2] == ["pactl", "move-sink-input"]:
            moves.append((cmd[2], cmd[3]))
            return 0, ""
        if cmd[:2] == ["pactl", "get-default-sink"]:
            return 0, "alsa_output.headphones\n"
        return 1, ""

    monkeypatch.setattr(shutil, "which", lambda c: "/usr/bin/pactl" if c == "pactl" else None)
    monkeypatch.setattr(config, "run", fake_run)

    apps = vspeaker.list_playback_apps("anycam-virtual-speaker")
    assert [a.app_name for a in apps] == ["Spotify", "Discord"]
    assert apps[0].routed_to_virtual is True
    assert apps[1].routed_to_virtual is False

    assert vspeaker.route_app_to_sink(22, "anycam-virtual-speaker") is True
    assert moves[-1] == ("22", "anycam-virtual-speaker")

    restored = vspeaker.restore_routed_apps("anycam-virtual-speaker")
    assert restored == 1
    assert moves[-1] == ("21", "alsa_output.headphones")


# ----------------------------------------------------------- PulseAudio fallback
def test_virtual_speaker_bus_pulse_fallback_and_no_server_error(monkeypatch):
    monkeypatch.setattr(audio_helpers, "audio_server_socket", lambda _kind: "")
    bus = vspeaker.VirtualSpeakerBus()
    try:
        assert bus.start() is False
        assert bus.active is False
        assert "PipeWire is not running" in bus.error
    finally:
        bus.stop()

    monkeypatch.setattr(audio_helpers, "audio_server_socket",
                        lambda kind: "/run/fake/pulse" if kind == "pulse" else "")
    monkeypatch.setattr(shutil, "which", lambda c: "/usr/bin/pactl" if c == "pactl" else None)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        if cmd[:2] == ["pactl", "get-default-sink"]:
            return 0, "alsa_output.headphones\n"
        if cmd[:3] == ["pactl", "list", "short"]:
            return 0, ""
        if cmd[:4] == ["pactl", "-f", "json", "list"]:
            return 0, "[]"
        if cmd[:3] == ["pactl", "load-module", "module-null-sink"]:
            return 0, "51"
        if cmd[:3] == ["pactl", "load-module", "module-loopback"]:
            return 0, "52"
        if cmd[:2] == ["pactl", "unload-module"]:
            return 0, ""
        return 1, ""

    monkeypatch.setattr(config, "run", fake_run)
    bus2 = vspeaker.VirtualSpeakerBus()
    try:
        assert bus2.start("Stream Audio", hear_locally=True) is True
        assert bus2.active is True
        assert bus2.backend == "pulse"
        assert bus2.monitor_source == "anycam-virtual-speaker.monitor"
    finally:
        bus2.stop()
    unloaded = [c[2] for c in calls if c[:2] == ["pactl", "unload-module"]]
    assert unloaded == ["52", "51"]


# --------------------------------------------------- feedback loop unblocking
def test_virtual_speaker_unblocks_master_monitor_and_music_speakers(monkeypatch):
    from anycam.engine import audio as audio_module

    fake_bus = mock.MagicMock()
    fake_bus.active = True
    fake_bus.description = "AnyCam Virtual Speaker"
    fake_bus.monitor_source = "anycam-virtual-speaker.monitor"
    fake_bus.error = ""

    monkeypatch.setattr(audio_module, "audio_server_socket", lambda _k: "/run/fake")
    scene = Scene("s1", "S1")
    scene.add_layer(Layer("bg", "test", "BG", source="ball", box=(0, 0, 1, 1), z=1))
    proj = Project(name="vs-unblock", scenes=[scene], active_scene="s1")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 160, 90, 15
    proj.audio = AudioConfig(
        virtual_speaker=True,
        monitor_device="alsa_output.headphones",
    )
    eng = AnyCamEngine(proj, preview=True, audio=True, canvas="cpu",
                       vspeaker_bus=fake_bus, on_frame=lambda _s: None).build()
    try:
        assert eng._effective_desktop_device() == "anycam-virtual-speaker.monitor"
        assert eng.report.virtual_speaker == "AnyCam Virtual Speaker"
        # Master Monitor on real headphones is NOT blocked as feedback when virtual speaker is used!
        assert eng.report.audio_monitor == "alsa_output.headphones"
        assert eng.report.audio_monitor_error == ""
        assert eng.pipeline.get_by_name("audio_monitor_sink") is not None
    finally:
        eng.stop()


# --------------------------------------------------- live PipeWire end-to-end
def test_virtual_speaker_live_pipewire_no_default_steal_and_clean_capture():
    if (not audio_helpers.audio_server_socket("pipewire")
            or shutil.which("pw-loopback") is None
            or shutil.which("pactl") is None
            or Gst.ElementFactory.find("pulsesink") is None
            or Gst.ElementFactory.find("pulsesrc") is None):
        pytest.skip("live PipeWire + pw-loopback + pactl + pulse GStreamer unavailable")

    def_before = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True).stdout.strip()
    sink_name = "anycam-vspeaker-test"
    bus = vspeaker.VirtualSpeakerBus()
    assert bus.start("AnyCam Test Speaker", hear_locally=False, sink_name=sink_name) is True
    assert bus.backend == "pipewire"

    try:
        # Must NOT steal the system's default speaker!
        def_after = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True).stdout.strip()
        assert def_after == def_before and def_after != sink_name

        # Simulate an external app playing a tone into the virtual speaker
        app_pipe = Gst.Pipeline.new("sim_app")
        asrc = Gst.ElementFactory.make("audiotestsrc")
        asrc.set_property("is-live", True)
        asrc.set_property("volume", 0.5)
        acaps = Gst.ElementFactory.make("capsfilter")
        acaps.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=F32LE,rate=48000,channels=2"))
        asink = Gst.ElementFactory.make("pulsesink")
        asink.set_property("device", sink_name)
        asink.set_property("sync", False)
        asink.set_property("async", False)
        for el in (asrc, acaps, asink):
            app_pipe.add(el)
        assert asrc.link(acaps) and acaps.link(asink)
        app_pipe.set_state(Gst.State.PLAYING)

        # AnyCamEngine captures bus.monitor_source into its Desktop channel
        scene = Scene("s_vs", "VS")
        scene.add_layer(Layer("bg", "test", "BG", source="ball", box=(0, 0, 1, 1), z=1))
        proj = Project(name="vs-live", scenes=[scene], active_scene="s_vs")
        proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 160, 90, 15
        proj.audio = AudioConfig(virtual_speaker=True)
        eng = AnyCamEngine(proj, preview=True, audio=True, canvas="cpu",
                           vspeaker_bus=bus, on_frame=lambda _s: None).build()
        eng.start()
        try:
            end = time.monotonic() + 1.0
            while time.monotonic() < end:
                eng.pump(30)
            assert eng.report.virtual_speaker == "AnyCam Test Speaker"
            peak, _rms = eng.audio_levels().get("desktop", (-100.0, -100.0))
            assert peak > -20.0, f"virtual speaker desktop level too low: {eng.audio_levels()}"
        finally:
            eng.stop()
            app_pipe.set_state(Gst.State.NULL)
    finally:
        bus.stop()
        assert bus.active is False


# --------------------------------------------------- GUI dock pill & app router
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_gui_virtual_speaker_dock_pill_app_router_and_ctl_state(qapp, monkeypatch):
    from PySide6.QtCore import Qt

    from anycam.gui_many import ManyCamWindow

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        # Toggle VSpk pill -> syncs checkbox & ctl_state
        win.dock_vspeaker_btn.setChecked(True)
        assert win.project.audio.virtual_speaker is True
        assert win.virtual_speaker_check.isChecked() is True
        assert win.ctl_state()["virtual_speaker"] is True

        # Per-app router checklist routes and restores cleanly
        fake_apps = [
            vspeaker.AudioAppStream(index=77, app_name="Spotify", media_name="LoFi", sink_index=62, routed_to_virtual=False),
        ]
        routed: list[tuple[int, str]] = []
        monkeypatch.setattr(vspeaker, "list_playback_apps", lambda _sink: fake_apps)
        monkeypatch.setattr(vspeaker, "route_app_to_sink", lambda sid, dst: (routed.append((sid, dst)) or True))
        monkeypatch.setattr(vspeaker, "default_hardware_sink", lambda exclude="": "alsa_output.headphones")

        win.headless = False
        win._refresh_vspeaker_apps()
        assert win.vspeaker_apps_list.count() == 1
        item = win.vspeaker_apps_list.item(0)
        assert "Spotify" in item.text()
        item.setCheckState(Qt.CheckState.Checked)
        assert routed[-1] == (77, vspeaker.VIRTUAL_SPEAKER_NODE_NAME)
        item.setCheckState(Qt.CheckState.Unchecked)
        assert routed[-1] == (77, "alsa_output.headphones")
        win.headless = True

        win.virtual_speaker_check.setChecked(False)
        assert win.project.audio.virtual_speaker is False
        assert win.dock_vspeaker_btn.isChecked() is False
        assert win.ctl_state()["virtual_speaker"] is False
    finally:
        win.engine = None
        win._vspeaker_bus = None
        win.close()
