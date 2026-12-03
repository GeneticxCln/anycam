"""Regression tests for camera crash recovery, SourcePool stability, and edge-case safety."""
from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
from PIL import Image

from anycam import audio_denoise, model, music_library, overlay, particles, sources, widgets
from anycam.engine.source_pool import CaptureSpec, SourcePool


def test_source_pool_keeps_camera_channel_stable_across_usb_replug(tmp_path):
    dev0 = tmp_path / "video0"
    dev2 = tmp_path / "video2"
    dev0.write_text("")
    dev2.write_text("")
    by_id = tmp_path / "by-id-cam"
    by_id.symlink_to(dev0)

    pool = SourcePool()
    ch1 = pool.channel_for(CaptureSpec("camera", str(by_id)))
    # While connected, raw /dev/video0 resolves to the exact same channel
    assert pool.channel_for(CaptureSpec("camera", str(dev0))) == ch1

    # Simulate USB disconnect: symlink disappears
    by_id.unlink()
    assert pool.channel_for(CaptureSpec("camera", str(by_id))) == ch1

    # Simulate USB replug: kernel assigns /dev/video2 and updates by-id symlink
    by_id.symlink_to(dev2)
    assert pool.channel_for(CaptureSpec("camera", str(by_id))) == ch1
    assert pool.channel_for(CaptureSpec("camera", str(dev2))) == ch1


def test_source_pool_evicts_errored_unreferenced_entries_and_hides_from_errors():
    pool = SourcePool()
    torndown = []
    fake_entry = SimpleNamespace(
        spec=CaptureSpec("camera", "/dev/video99"),
        channel="anycam-src-1",
        refs=0,
        error="Could not read from resource",
        retained=True,
        retained_since=999999999.0,
        idle_since=0.0,
        teardown=lambda: torndown.append(True),
    )
    pool._entries[fake_entry.spec] = fake_entry
    # Unreferenced errored entries must NOT poison active cameras
    assert pool.errors() == {}
    pool.sweep()
    assert torndown == [True]
    assert fake_entry.spec not in pool._entries


def test_framing_set_source_size_and_source_size_property():
    class FakeCrop:
        def __init__(self):
            self.props = {}

        def set_property(self, name, value):
            self.props[name] = value

    crop = FakeCrop()
    framing = sources.Framing(crop, 1920, 1080)
    assert framing.source_size == (1920, 1080)
    framing.set_source_size(640, 480, rotation=90)
    assert framing.source_size == (480, 640)
    assert framing.margins is None


def test_camera_error_layers_resolves_default_and_isolates_channels(monkeypatch):
    from anycam import config
    from anycam.ui.cameras import CameraMixin

    monkeypatch.setattr(config, "camera_device", lambda: "/dev/video0")

    class Dummy(CameraMixin):
        def __init__(self):
            self.scene = model.Scene("s1", "S1", [
                model.Layer("cam_def", "camera", "Default Cam", source=""),
            ])
            self.engine = SimpleNamespace(layers_for_channel=lambda ch: set())

    d = Dummy()
    # Channel belonging to another scene/kind must NOT quarantine healthy cameras
    assert d._camera_error_layers("anycam-src-99: v4l2src device gone") == {}
    # Direct error mentioning /dev/video0 matches the default source="" camera
    matched = d._camera_error_layers("v4l2src: /dev/video0 disconnected")
    assert matched == {"cam_def": "/dev/video0"}


def test_switch_scene_rollback_preserves_incoming_layer_visibility():
    from anycam.engine.layers import LayerMixin

    class FakeEngine(LayerMixin):
        def __init__(self):
            self.pipeline = object()
            self.compositor = object()
            self._stopped = False
            self.scene = model.Scene("s_old", "Old", [])
            self.skip_layers = set()
            self._layer_pads = {}
            self._pads_with_data = set()
            self._camera_modes = {}
            self._ghosts = []
            self.report = SimpleNamespace(
                media_errors=[], camera_placeholders=[], camera_modes=[],
            )
            self._added_count = 0

        def finish_transition(self):
            pass

        def add_layer(self, layer):
            self._added_count += 1
            if self._added_count == 1:
                return True
            return False  # second layer fails -> trigger rollback

        def detach_layer(self, layer_id, *, pin=True):
            layer = next((x for x in self.scene.layers if x.id == layer_id), None)
            if layer is not None:
                layer.visible = False

        def refresh_layer_order(self):
            pass

        def _sync_standby_label(self):
            pass

    cam = model.Layer("cam1", "camera", "Cam", source="/dev/video0", visible=True, z=0)
    bad = model.Layer("bad2", "image", "Bad", source="/nope.png", visible=True, z=1)
    incoming = model.Scene("s_new", "New", [cam, bad])
    eng = FakeEngine()
    assert eng.switch_scene(incoming) is False
    assert cam.visible is True, "rollback must not hide incoming scene layers"


def test_audio_denoiser_recovers_from_nan_and_inf_samples():
    dn = audio_denoise.TransientSpectralDenoiser(sample_rate=48000, strength=0.8)
    poison = np.zeros(512, dtype=np.float32)
    poison[10] = np.nan
    poison[20] = np.inf
    out1 = dn.process_chunk(poison)
    assert np.all(np.isfinite(out1))

    t = np.arange(1024, dtype=np.float32) / 48000.0
    sine = (0.3 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)
    out2 = dn.process_chunk(sine)
    assert np.all(np.isfinite(out2))
    assert float(np.max(np.abs(out2))) > 0.05


def test_particles_overlay_and_widgets_edge_case_safety():
    # Portrait BassShockwave at peak beat punch must not raise ValueError
    bs = particles.BassShockwave(540, 960)
    bs.set_audio_level("music", -1.0, -3.0)
    for t in (0.01, 0.03, 0.08, 0.25, 1.0):
        arr = bs.frame(t)
        assert arr.shape == (960, 540, 4)

    # NeonStageFrame at minimum clamped 8x8 must not raise ZeroDivisionError
    nf = particles.NeonStageFrame(8, 8)
    assert nf.frame(1.0).shape == (8, 8, 4)

    # StageFog single-canvas render produces non-empty RGBA
    fog = particles.StageFog(320, 180)
    fog_arr = fog.frame(2.0)
    assert fog_arr.shape == (180, 320, 4) and int(fog_arr[:, :, 3].max()) > 10

    # Neon text at minimum 8x8 must not raise ValueError
    img = overlay.render_text_image("Hi", 8, 8, 12, style="neon")
    assert isinstance(img, Image.Image) and img.size == (8, 8)

    # Narrow slant GoalBar + invalid numeric widget_data must not crash
    gb = widgets.GoalBar(36, 60, {"shape": "slant", "current": float("inf"), "target": "bad"})
    assert gb.frame(1.0).shape == (60, 36, 4)

    cw = widgets.CounterWidget(120, 40, {"value_a": "not-an-int", "value_b": None})
    assert cw.frame(1.0).shape == (40, 120, 4)

    sc = widgets.SocialCallout(160, 48, {"interval_s": "nan"})
    assert sc.frame(1.0).shape == (48, 160, 4)

    # EventCountdownWidget pause when _origin == 0.0 must preserve elapsed time
    ec = widgets.EventCountdownWidget(200, 80, {"duration_s": 60})
    ec.frame(0.0)
    ec.frame(10.0)
    assert ec.toggle_pause() is True
    assert abs(ec._paused_at - 10.0) < 0.01


def test_model_and_music_library_sanitization():
    ed = model.EditorConfig.from_dict({"snap_px": 1e30})
    assert 0.0 <= ed.snap_px <= 48.0

    layer = model.Layer.from_dict({
        "kind": "camera",
        "box": [0.0, 0.0, 0.0, -1.0],
        "crop": [0.8, 0.8, 0.8, 0.8],
        "widget_data": {"ok": 1, "bad": float("nan"), "inf": float("inf")},
    })
    assert layer.box[2] >= 0.01 and layer.box[3] >= 0.01
    assert layer.crop[0] + layer.crop[2] < 1.0
    assert layer.crop[1] + layer.crop[3] < 1.0
    assert "bad" not in layer.widget_data and "inf" not in layer.widget_data

    tr = music_library.TrackRecord.from_dict({"path": "/a.mp3", "duration_s": "corrupt", "added_at": "bad"})
    assert tr.duration_s == 0.0 and tr.added_at == 0.0
    bm = music_library.PlaybackBookmark.from_dict({"position_s": "not-a-number"})
    assert bm.position_s == 0.0
    assert not math.isnan(bm.position_s)


def test_set_layer_crop_and_ticker_strip_cap():
    from anycam import animated
    from anycam.engine.layers import LayerMixin

    class FakeFactory:
        def get_name(self):
            return "videocrop"

    class FakeCrop:
        def __init__(self):
            self.props = {}

        def get_factory(self):
            return FakeFactory()

        def set_property(self, k, v):
            self.props[k] = v

    class Dummy(LayerMixin):
        def __init__(self, layer, crop_el):
            self.scene = model.Scene("s", "S", [layer])
            self._layer_chains = {layer.id: SimpleNamespace(effects={"crop": crop_el})}
            self.layer_sources = {layer.id: (640, 480)}
            self.preview_crop_layer = ""

    layer = model.Layer("cam", "camera", "Cam", crop=(0.1, 0.2, 0.1, 0.2))
    crop_el = FakeCrop()
    d = Dummy(layer, crop_el)
    assert d.set_layer_crop("cam") is True
    assert crop_el.props == {"left": 64, "top": 96, "right": 64, "bottom": 96}

    # Giant ticker text must stay bounded (no multi-GB RGBA allocation)
    tk = animated.Ticker(320, 40, "A" * 50000)
    assert tk._strip.width <= 32768
    assert tk.frame(0.5).shape == (40, 320, 4)
