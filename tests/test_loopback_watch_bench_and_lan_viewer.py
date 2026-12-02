"""Tests for on-demand loopback wake/sleep, tray status & bypass, low-light/skin touch-up,
latency benchmark (anycam bench), and driverless LAN /watch MJPEG viewer.
"""
from __future__ import annotations

import os
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from PIL import Image, ImageDraw

from anycam import bench
from anycam.engine.outputs.loopback_watch import (
    V4L2_EVENT_CLIENT_USAGE,
    VIDIOC_DQEVENT,
    VIDIOC_SUBSCRIBE_EVENT,
    LoopbackConsumerMonitor,
    _EV_SIZE,
    _SUB_STRUCT,
    count_proc_consumers,
)
from anycam.model import Effects, OutputConfig, Project, default_project
from anycam.phone.server import PhoneService
from anycam.processors import TouchUp


# ------------------------------------------------------------------ Feature 1: loopback watch
def test_v4l2_event_abi_constants():
    assert VIDIOC_SUBSCRIBE_EVENT == 0x4020565A
    assert VIDIOC_DQEVENT == 0x80885659
    assert V4L2_EVENT_CLIENT_USAGE == 0x10E00001
    assert _SUB_STRUCT.size == 32
    assert _EV_SIZE == 136


def test_count_proc_consumers_deduplicates_and_excludes_self(tmp_path: Path):
    dev = tmp_path / "video99"
    dev.write_bytes(b"")
    other = tmp_path / "video0"
    other.write_bytes(b"")

    proc = tmp_path / "proc"
    # Own PID holds the device open (should be ignored)
    own_fd = proc / "1000" / "fd"
    own_fd.mkdir(parents=True)
    os.symlink(dev, own_fd / "3")

    # External consumer #1 holds two FDs to the same device (counts once)
    ext1_fd = proc / "2001" / "fd"
    ext1_fd.mkdir(parents=True)
    os.symlink(dev, ext1_fd / "4")
    os.symlink(dev, ext1_fd / "5")

    # External consumer #2 holds the device open
    ext2_fd = proc / "2002" / "fd"
    ext2_fd.mkdir(parents=True)
    os.symlink(dev, ext2_fd / "7")

    # Unrelated process holds a different device
    ext3_fd = proc / "2003" / "fd"
    ext3_fd.mkdir(parents=True)
    os.symlink(other, ext3_fd / "3")

    # Non-numeric /proc entry should be skipped cleanly
    (proc / "self").mkdir()

    assert count_proc_consumers(str(dev), self_pid=1000, proc_root=proc) == 2
    assert count_proc_consumers(str(other), self_pid=1000, proc_root=proc) == 1
    assert count_proc_consumers(str(dev), self_pid=2001, proc_root=proc) == 2


def test_loopback_monitor_emit_deduplicates_and_swallows_callback_errors():
    seen: list[int] = []

    def cb(n: int) -> None:
        seen.append(n)
        if n == 2:
            raise RuntimeError("boom")

    mon = LoopbackConsumerMonitor("/dev/video99", cb)
    mon._emit(0)
    mon._emit(0)
    mon._emit(1)
    mon._emit(1)
    mon._emit(2)
    mon._emit(-5)  # clamped to 0
    assert seen == [0, 1, 2, 0]
    assert mon.last_count == 0


def test_output_config_persists_vcam_on_demand_and_lan_watch():
    proj = default_project()
    assert proj.output.vcam_on_demand is False
    assert proj.output.lan_watch_enabled is False

    proj.output.vcam_on_demand = True
    proj.output.lan_watch_enabled = True
    loaded = Project.from_dict(proj.to_dict())
    assert loaded.output.vcam_on_demand is True
    assert loaded.output.lan_watch_enabled is True
    assert OutputConfig.from_dict({}).vcam_on_demand is False
    assert OutputConfig.from_dict({}).lan_watch_enabled is False


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_tray_badge_and_effects_bypass_and_on_demand_gui(qapp):
    from PySide6.QtGui import QColor, QIcon, QPixmap

    from anycam.gui_many import ManyCamWindow
    from anycam.ui.desktop import _badged_tray_icon

    # Distinct status badges paint different corner pixels on the 32x32 tray pixmap
    base_pm = QPixmap(32, 32)
    base_pm.fill(QColor("#1e293b"))
    base_icon = QIcon(base_pm)
    imgs = {
        state: _badged_tray_icon(base_icon, state).pixmap(32, 32).toImage()
        for state in ("idle", "live", "bypass", "recording")
    }
    corner_colors = {state: img.pixelColor(25, 25).name() for state, img in imgs.items()}
    assert len(set(corner_colors.values())) == 4

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        # Effects bypass saves & restores all layer effects
        layer = win.project.scene.layers[0]
        layer.effects = Effects(filter="touchup:smooth", brightness=0.15, contrast=1.2)
        assert win._tray_status_key() == "idle"
        win.engine = mock.MagicMock()  # pretend engine is live
        assert win._tray_status_key() == "live"

        with mock.patch.object(win, "restart_engine") as restart:
            assert win.toggle_effects_bypass() is True
            assert layer.effects.filter == "none"
            assert layer.effects.brightness == 0.0
            assert win._tray_status_key() == "bypass"
            assert restart.call_count == 1

            assert win.toggle_effects_bypass() is False
            assert layer.effects.filter == "touchup:smooth"
            assert layer.effects.brightness == pytest.approx(0.15)
            assert layer.effects.contrast == pytest.approx(1.2)
            assert win._tray_status_key() == "live"
            assert restart.call_count == 2

        win.recording = True
        assert win._tray_status_key() == "recording"
        win.recording = False

        # On-demand wake/sleep logic
        win.project.output.vcam_on_demand = True
        win.vcam_on = True

        # Visible window must NOT sleep even when consumer count is 0
        win.show()
        win._vcam_consumer_count = 0
        win._vcam_idle_since = time.monotonic() - 10.0
        with mock.patch.object(win, "stop_engine") as stop_mock:
            win._poll_vcam_on_demand()
            assert stop_mock.call_count == 0

        # Hidden (in tray) window sleeps after grace period when idle and not recording/live
        win.hide()
        win._vcam_consumer_count = 0
        win._vcam_idle_since = time.monotonic() - 3.0
        with mock.patch.object(win, "stop_engine") as stop_mock:
            win._poll_vcam_on_demand()
            assert stop_mock.call_count == 1

        # Consumer connects while engine is asleep -> wakes engine
        win.engine = None
        win._vcam_consumer_count = 1
        with mock.patch.object(win, "start_engine") as start_mock:
            win._poll_vcam_on_demand()
            assert start_mock.call_count == 1
    finally:
        win.engine = None
        win.close()


# ------------------------------------------------------------------ Feature 2 & 3: TouchUp
def test_touchup_night_denoises_shadows_and_preserves_highlights():
    rng = np.random.default_rng(7)
    base = np.zeros((96, 128, 4), dtype=np.uint8)
    base[:, :, 3] = 255
    # Left half: dark shadow region (~28); right half: bright highlight region (~225)
    base[:, :64, :3] = 28
    base[:, 64:, :3] = 225

    noise1 = rng.integers(-8, 9, size=(96, 64, 3))
    noise2 = -noise1  # opposite-sign sensor noise on consecutive frames

    arr1 = base.copy()
    arr1[:, :64, :3] = np.clip(arr1[:, :64, :3].astype(np.int16) + noise1, 0, 255).astype(np.uint8)
    arr2 = base.copy()
    arr2[:, :64, :3] = np.clip(arr2[:, :64, :3].astype(np.int16) + noise2, 0, 255).astype(np.uint8)

    proc = TouchUp("night", amount=0.8)
    out1 = np.asarray(proc.process(Image.fromarray(arr1, "RGBA"), 0.0), dtype=np.float32)
    out2 = np.asarray(proc.process(Image.fromarray(arr2, "RGBA"), 0.033), dtype=np.float32)

    # Shadows are lifted brighter than the 28 input
    assert out1[:, :64, :3].mean() > 45.0
    # Temporal shadow denoiser substantially cuts noise variance on the second frame
    raw_std = float(arr2[:, :64, 0].astype(np.float32).std())
    out1_std = float(out1[:, :64, 0].std())
    out2_std = float(out2[:, :64, 0].std())
    assert out2_std < out1_std * 0.80
    assert raw_std > 4.0

    # Highlights bypass shadow denoiser cleanly and are not clipped/ghosted
    assert np.mean(np.abs(out2[:, 64:, :3] - out1[:, 64:, :3])) < 0.5
    assert out2[:, 64:, :3].mean() < 252.0


def test_touchup_night_motion_adaptive_avoids_ghosting():
    proc = TouchUp("night", amount=0.7)
    dark = np.full((64, 64, 4), (20, 20, 20, 255), dtype=np.uint8)
    moved = dark.copy()
    # Large motion jump (> 28 delta) in bottom-right quadrant
    moved[32:, 32:, :3] = 95

    proc.process(Image.fromarray(dark, "RGBA"), 0.0)
    out_moved = np.asarray(proc.process(Image.fromarray(moved, "RGBA"), 0.033), dtype=np.float32)
    # A fresh processor with no prior frame should produce the exact same result on the moved block
    fresh = TouchUp("night", amount=0.7)
    out_fresh = np.asarray(fresh.process(Image.fromarray(moved, "RGBA"), 0.033), dtype=np.float32)
    assert np.mean(np.abs(out_moved[32:, 32:, :3] - out_fresh[32:, 32:, :3])) < 1.0


def test_touchup_smooth_skin_mask_and_eye_preservation():
    w, h = 160, 160
    img = np.zeros((h, w, 4), dtype=np.uint8)
    img[:, :, 3] = 255
    # Cool blue background (non-skin)
    img[:, :, :3] = (35, 115, 210)
    # Warm skin-tone face region (40..120, 30..130) with fine cheek grain
    rng = np.random.default_rng(42)
    skin = np.full((100, 80, 3), (205, 152, 122), dtype=np.int16)
    skin += rng.integers(-12, 13, size=skin.shape)
    img[30:130, 40:120, :3] = np.clip(skin, 0, 255).astype(np.uint8)
    # Sharp high-contrast eye pattern at right eye (62, 68)
    for dy in range(-5, 6):
        for dx in range(-5, 6):
            img[68 + dy, 62 + dx, :3] = (245, 245, 245) if (dx + dy) % 2 == 0 else (20, 20, 20)

    face = (40, 30, 80, 100)
    landmarks = (
        (62.0, 68.0),  # right eye
        (98.0, 68.0),  # left eye
        (80.0, 86.0),  # nose
        (68.0, 108.0), # mouth right
        (92.0, 108.0), # mouth left
    )
    tracked = SimpleNamespace(box=face, points=landmarks)

    # Verify skin mask directly on a face crop with blue corners + eye landmark
    crop_box = (30, 20, 130, 140)
    crop = Image.fromarray(img, "RGBA").crop(crop_box)
    feather = Image.new("L", crop.size, 0)
    ImageDraw.Draw(feather).ellipse([4, 4, crop.width - 4, crop.height - 4], fill=255)
    mask = np.asarray(TouchUp._skin_mask(crop, feather, crop_box, tracked), dtype=np.float32) / 255.0
    # Cheek pixel (56-30=26, 90-20=70) is masked ON; blue corner (2, 2) is OFF; eye (32, 48) excluded
    assert mask[70, 26] > 0.5
    assert mask[2, 2] < 0.05
    assert mask[48, 32] < 0.15

    # Run TouchUp("smooth") with stubbed tracker returning our face + landmarks
    proc = TouchUp("smooth", amount=0.9)
    with mock.patch.object(proc.faces, "update", return_value=[tracked]):
        out = np.asarray(proc.process(Image.fromarray(img, "RGBA"), 0.0), dtype=np.float32)

    # Cheek variance dropped (skin smoothed)
    in_cheek_std = float(img[85:100, 48:64, 0].astype(np.float32).std())
    out_cheek_std = float(out[85:100, 48:64, 0].std())
    assert out_cheek_std < in_cheek_std * 0.75

    # Eye checkerboard sharpness stayed intact
    eye_diff = float(np.mean(np.abs(out[64:72, 58:66, :3] - img[64:72, 58:66, :3])))
    assert eye_diff < 8.0

    # Background stayed completely untouched
    assert np.all(out[0:20, 0:20, :3] == img[0:20, 0:20, :3])


# ------------------------------------------------------------------ Feature 4: latency bench
@pytest.mark.parametrize("channels", [3, 4])
@pytest.mark.parametrize("seq", [0, 1, 42, 0x1234ABCD, 0xFFFFFFFF])
def test_bench_stamp_roundtrip(channels: int, seq: int):
    frame = np.full((180, 320, channels), 100, dtype=np.uint8)
    bench.stamp_frame(frame, seq)
    assert bench.read_stamp(frame) == seq


def test_bench_stamp_rejects_unstamped_and_survives_yuy2_quantization():
    blank = np.zeros((180, 320, 4), dtype=np.uint8)
    assert bench.read_stamp(blank) is None
    tiny = np.zeros((4, 20, 4), dtype=np.uint8)
    bench.stamp_frame(tiny, 99)
    assert bench.read_stamp(tiny) is None

    # Survives preview downscaling (e.g. 1280x720 canvas -> 960x540 preview)
    hd = np.full((720, 1280, 4), 90, dtype=np.uint8)
    bench.stamp_frame(hd, 0xCAFE1234)
    scaled = np.asarray(Image.fromarray(hd, "RGBA").resize((960, 540), Image.BILINEAR))
    assert bench.read_stamp(scaled) == 0xCAFE1234

    # Simulate YUY2-like horizontal 2px averaging + slight level compression (16..235)
    frame = np.full((360, 640, 4), 120, dtype=np.uint8)
    bench.stamp_frame(frame, 987654)
    yuy2_like = frame.astype(np.float32)
    yuy2_like[:, 0::2, :3] = 0.5 * (yuy2_like[:, 0::2, :3] + yuy2_like[:, 1::2, :3])
    yuy2_like[:, 1::2, :3] = yuy2_like[:, 0::2, :3]
    yuy2_like[:, :, :3] = 16.0 + yuy2_like[:, :, :3] * (219.0 / 255.0)
    assert bench.read_stamp(yuy2_like.astype(np.uint8)) == 987654


def test_bench_summarize_and_live_pipeline():
    empty = bench.summarize_ms([])
    assert empty["count"] == 0 and empty["mean_ms"] == 0.0

    stats = bench.summarize_ms([10.0, 20.0, 30.0, 40.0, 50.0, -5.0, float("nan")])
    assert stats["count"] == 5
    assert stats["min_ms"] == 10.0
    assert stats["mean_ms"] == 30.0
    assert stats["p50_ms"] == 30.0
    assert stats["max_ms"] == 50.0

    report = bench.run_latency_bench(seconds=1.2, width=320, height=180, fps=30)
    assert report["stamped_frames"] > 5
    assert report["delivered_frames"] > 5
    assert report["source_to_preview"]["count"] > 5
    assert 0.0 <= report["source_to_preview"]["p50_ms"] < 500.0
    text = bench.format_report(report)
    assert "source -> preview" in text


# ------------------------------------------------------------------ Feature 5: LAN /watch viewer
def _https_ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def test_lan_watch_auth_toggle_and_mjpeg_stream(tmp_path: Path):
    svc = PhoneService(state_dir=tmp_path, cert_dir=tmp_path, host="127.0.0.1", port=0)
    svc.start()
    try:
        assert svc.watch_enabled is False
        assert len(svc.watch_token) >= 16
        ctx = _https_ctx()

        # Disabled by default -> 403 even with valid token
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(svc.watch_url(), context=ctx, timeout=3)
        assert err.value.code == 403

        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(svc.watch_mjpeg_url(), context=ctx, timeout=3)
        assert err.value.code == 403

        # push_watch_frame is a no-op while disabled
        rgb = np.full((60, 80, 3), (40, 140, 220), dtype=np.uint8).tobytes()
        svc.push_watch_frame(rgb, 80, 60, "RGB")
        assert svc._watch_seq == 0

        # Enable LAN watch
        svc.watch_enabled = True

        # Wrong / missing token -> 401
        bad_url = f"https://127.0.0.1:{svc.port}/watch?token=wrong"
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(bad_url, context=ctx, timeout=3)
        assert err.value.code == 401

        bad_stream = f"https://127.0.0.1:{svc.port}/api/stream.mjpeg"
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(bad_stream, context=ctx, timeout=3)
        assert err.value.code == 401

        # Valid token -> HTML page referencing token-protected MJPEG stream
        with urllib.request.urlopen(svc.watch_url(), context=ctx, timeout=3) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert f"/api/stream.mjpeg?token={svc.watch_token}" in html

        # Valid token on MJPEG stream -> delivers real JPEG multipart chunk once a frame arrives
        stream_resp = urllib.request.urlopen(svc.watch_mjpeg_url(), context=ctx, timeout=4)
        try:
            assert "multipart/x-mixed-replace" in stream_resp.headers.get("Content-Type", "")
            # Wait briefly for handler thread to register watch_clients == 1
            deadline = time.monotonic() + 2.0
            while svc.watch_clients < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert svc.watch_clients == 1

            svc.push_watch_frame(rgb, 80, 60, "RGB")
            chunk = b""
            while b"\xff\xd9" not in chunk and len(chunk) < 65536:
                part = stream_resp.read1(1024)
                if not part:
                    break
                chunk += part
            assert b"--anycamframe\r\n" in chunk
            assert b"Content-Type: image/jpeg" in chunk
            assert b"\xff\xd8" in chunk and b"\xff\xd9" in chunk
        finally:
            stream_resp.close()
    finally:
        svc.stop()


def test_gui_lan_watch_checkbox_wires_service_and_note(qapp, tmp_path: Path):
    from anycam.gui_many import ManyCamWindow

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        assert win.lan_watch_check.isChecked() is False
        assert "Off." in win.lan_watch_note.text()

        svc = PhoneService(state_dir=tmp_path, cert_dir=tmp_path, host="127.0.0.1", port=0)
        svc.start()
        try:
            win._phone_service = svc
            win.lan_watch_check.setChecked(True)
            assert win.project.output.lan_watch_enabled is True
            assert svc.watch_enabled is True
            assert "/watch?token=" in win.lan_watch_note.text()

            win.lan_watch_check.setChecked(False)
            assert win.project.output.lan_watch_enabled is False
            assert svc.watch_enabled is False
            assert "Off." in win.lan_watch_note.text()
        finally:
            svc.stop()
            win._phone_service = None
    finally:
        win.close()


def test_bypass_effects_preserves_effects_on_save_and_teardown(qapp, tmp_path: Path):
    from anycam.gui_many import ManyCamWindow
    from anycam.model import Project

    proj = default_project()
    proj.scene.layers[0].effects.filter = "blur"
    proj.scene.layers[0].effects.brightness = 0.25
    win = ManyCamWindow(proj)
    win.headless = True
    win._persist = False
    save_file = tmp_path / "project.json"
    win.project_file = save_file
    try:
        # Activate live bypass: in-memory effects are cleared
        assert win.toggle_effects_bypass() is True
        assert win.project.scene.layers[0].effects.filter == "none"

        # Saving while bypassed must still write the real user effects to disk
        # while keeping live bypass active in memory!
        win._write_project()
        assert win._effects_bypassed is True
        assert win.project.scene.layers[0].effects.filter == "none"
        reloaded = Project.load(save_file)
        assert reloaded.scene.layers[0].effects.filter == "blur"
        assert reloaded.scene.layers[0].effects.brightness == pytest.approx(0.25)

        # Teardown restore puts real effects back into the live model
        assert win.restore_bypassed_effects(restart=False) is True
        assert win._effects_bypassed is False
        assert win.project.scene.layers[0].effects.filter == "blur"
    finally:
        win.close()
