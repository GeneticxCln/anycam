"""Tests for TikTok Live integration and multi-platform streaming badges & toggles."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from anycam import credentials, streaming
from anycam.model import (
    OutputConfig,
    Project,
    StreamTarget,
    default_project,
    protected_project,
    scrub_secrets_in_file,
)


# ------------------------------------------------------------ platform catalog
def test_all_nine_platforms_registered_and_tiktok_supported():
    expected = ("youtube", "twitch", "tiktok", "kick", "facebook", "instagram", "x", "rumble", "custom")
    assert streaming.PLATFORM_ORDER == expected
    for pid in expected:
        assert pid in streaming.PLATFORMS
        assert pid in streaming.PRESETS
    tt = streaming.PLATFORMS["tiktok"]
    assert tt.label == "TikTok Live"
    assert tt.editable_server is True
    assert tt.vertical_friendly is True


@pytest.mark.parametrize(
    ("platform", "server", "key", "expected_url"),
    [
        ("youtube", "", "yt-1111-2222", "rtmp://a.rtmp.youtube.com/live2/yt-1111-2222"),
        ("twitch", "", "live_999_abc", "rtmp://live.twitch.tv/app/live_999_abc"),
        (
            "tiktok",
            "rtmps://push-rtmp-l11-us.tiktokcdn.com/game/",
            "stream-777888999",
            "rtmps://push-rtmp-l11-us.tiktokcdn.com/game/stream-777888999",
        ),
        (
            "kick",
            "rtmps://fa723fc1b171.global-contribute.live-video.net:443/app",
            "sk_us_test123",
            "rtmps://fa723fc1b171.global-contribute.live-video.net:443/app/sk_us_test123",
        ),
        ("facebook", "", "FB-12345-0-abc", "rtmps://live-api-s.facebook.com:443/rtmp/FB-12345-0-abc"),
        (
            "instagram",
            "",
            "179999999?s_bl=1&s_sc=1",
            "rtmps://live-upload.instagram.com:443/rtmp/179999999?s_bl=1&s_sc=1",
        ),
        ("x", "rtmps://va.pscp.tv:443/x", "xkey_42", "rtmps://va.pscp.tv:443/x/xkey_42"),
        ("rumble", "rtmp://live.rumble.com/live", "rkey_99", "rtmp://live.rumble.com/live/rkey_99"),
        ("custom", "srt://ingest.example.com:9000?streamid=live", "", "srt://ingest.example.com:9000?streamid=live"),
    ],
)
def test_build_detect_and_validate_every_platform(platform: str, server: str, key: str, expected_url: str):
    url = streaming.build_target_url(platform, server, key)
    assert url == expected_url
    assert streaming.validate_stream_url(url) == ""
    assert streaming.detect_platform(url) == platform


def test_split_target_url_extracts_tiktok_server_and_key():
    url = "rtmps://push-rtmp-f5-eu.ttlivecdn.com/stage/stream-secret123"
    pid, server, key = streaming.split_target_url(url)
    assert pid == "tiktok"
    assert server == "rtmps://push-rtmp-f5-eu.ttlivecdn.com/stage"
    assert key == "stream-secret123"
    assert streaming.build_target_url(pid, server, key) == url


# ------------------------------------------------------------ model & keyring
def test_stream_targets_keyring_protection_and_scrub(tmp_path: Path):
    proj = default_project()
    proj.output.stream_targets = [
        StreamTarget(
            platform="tiktok",
            enabled=True,
            server_url="rtmps://push-rtmp-l11-us.tiktokcdn.com/game",
            stream_key="stream-topsecret-tiktok-key",
        ),
        StreamTarget(
            platform="twitch",
            enabled=True,
            stream_key="live_topsecret_twitch_key",
        ),
        StreamTarget(
            platform="youtube",
            enabled=False,
            stream_key="yt_disabled_secret",
        ),
    ]
    proj.output.sync_legacy_stream_urls()

    # Only enabled platforms appear in active_stream_urls()
    active = proj.output.active_stream_urls()
    assert active == [
        "rtmps://push-rtmp-l11-us.tiktokcdn.com/game/stream-topsecret-tiktok-key",
        "rtmp://live.twitch.tv/app/live_topsecret_twitch_key",
    ]

    # protected_project strips plaintext keys into keyring references
    safe = protected_project(proj.to_dict())
    raw_json = json.dumps(safe)
    assert "stream-topsecret-tiktok-key" not in raw_json
    assert "live_topsecret_twitch_key" not in raw_json
    assert "yt_disabled_secret" not in raw_json
    assert "${secret:" in raw_json

    # Project.save + Project.load round-trips secrets seamlessly
    dest = tmp_path / "project.json"
    proj.save(dest)
    on_disk = dest.read_text(encoding="utf-8")
    assert "stream-topsecret-tiktok-key" not in on_disk
    loaded = Project.load(dest)
    tt = loaded.output.target_for("tiktok")
    assert tt.enabled is True
    assert tt.stream_key == "stream-topsecret-tiktok-key"
    assert loaded.output.target_for("youtube").enabled is False
    assert loaded.output.target_for("youtube").stream_key == "yt_disabled_secret"

    # scrub_secrets_in_file catches a file with plaintext stream_targets even without "://"
    plain_file = tmp_path / "plain.json"
    plain_file.write_text(
        json.dumps({"output": {"stream_targets": [{"platform": "twitch", "enabled": True, "stream_key": "plain_key_99"}]}}),
        encoding="utf-8",
    )
    assert scrub_secrets_in_file(plain_file) is True
    assert "plain_key_99" not in plain_file.read_text(encoding="utf-8")


def test_legacy_rtmp_urls_migrate_to_stream_targets():
    out = OutputConfig.from_dict({
        "rtmp_url": "rtmp://live.twitch.tv/app/live_123",
        "rtmp_extra_urls": [
            "rtmps://push-rtmp-l11-us.tiktokcdn.com/game/stream-abc",
            "rtmp://a.rtmp.youtube.com/live2/yt-xyz",
        ],
    })
    assert {t.platform for t in out.stream_targets} == {"twitch", "tiktok", "youtube"}
    assert all(t.enabled for t in out.stream_targets)
    assert out.target_for("tiktok").stream_key == "stream-abc"
    assert out.target_for("tiktok").server_url == "rtmps://push-rtmp-l11-us.tiktokcdn.com/game"
    assert len(out.active_stream_urls()) == 3

    # Turning all targets off yields empty active_stream_urls()
    for t in out.stream_targets:
        t.enabled = False
    assert out.active_stream_urls() == []


# ------------------------------------------------------------ UI badges & toggles
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_platform_badge_icons_render_distinctly(qapp):
    from anycam.ui.studio_widgets import platform_badge_icon

    digests = set()
    for pid in streaming.PLATFORM_ORDER:
        icon = platform_badge_icon(pid, 20, active=True)
        assert not icon.isNull()
        img = icon.pixmap(20, 20).toImage()
        # Sample center + corners to ensure each platform badge renders unique graphics
        sig = tuple(img.pixelColor(x, y).rgba() for x in (4, 10, 15) for y in (4, 10, 15))
        digests.add(sig)
    assert len(digests) >= 7  # distinct brand colors & glyphs across platforms

    # Live status dot paints bright green in bottom-right corner
    live_img = platform_badge_icon("tiktok", 20, active=True, status="live").pixmap(20, 20).toImage()
    dot_color = live_img.pixelColor(16, 16)
    assert dot_color.green() > 150 and dot_color.red() < 100


def test_gui_multistream_badges_toggles_tiktok_and_status(qapp):
    from anycam.gui_many import ManyCamWindow

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        # All 9 platform pills exist on the main studio bar
        assert set(win._platform_pills.keys()) == set(streaming.PLATFORM_ORDER)
        # Clicking an unconfigured pill switches right inspector to Stream tab and expands TikTok drawer
        win._platform_pills["tiktok"].click()
        assert win.side_tabs.currentIndex() == win._stream_inspector_index
        tt_view = win._platform_card_views["tiktok"][0]
        assert tt_view["details"].isHidden() is False

        # Enter TikTok Server URL + Stream Key -> auto-arms TikTok!
        tt_view["server_edit"].setText("rtmps://push-rtmp-l11-us.tiktokcdn.com/game")
        tt_view["server_edit"].textEdited.emit(tt_view["server_edit"].text())
        tt_view["key_edit"].setText("stream-tiktok999")
        tt_view["key_edit"].textEdited.emit("stream-tiktok999")
        assert win.project.output.target_for("tiktok").enabled is True
        assert win._platform_pills["tiktok"].property("armed") == "true"

        # Configure Twitch and YouTube as well -> 3 armed platforms
        tw_view = win._platform_card_views["twitch"][0]
        tw_view["key_edit"].setText("live_twitch_key")
        tw_view["key_edit"].textEdited.emit("live_twitch_key")
        yt_view = win._platform_card_views["youtube"][0]
        yt_view["key_edit"].setText("yt-key-1234")
        yt_view["key_edit"].textEdited.emit("yt-key-1234")

        assert win.topbar_live_button.text() == "Go Live (3)"
        assert win.inspector_live_button.text() == "Go Live (3)"

        # Go Live attaches primary + 2 extras to the running engine in one single encode
        fake_engine = mock.MagicMock()
        fake_engine.audio_mixer = object()
        fake_engine.attach_rtmp.return_value = True
        fake_engine.report = SimpleNamespace(
            rtmp_error="",
            rtmp_targets=[
                {"url": "rtmps://push-rtmp-l11-us.tiktokcdn.com/game/****", "state": "live", "error": ""},
                {"url": "rtmp://live.twitch.tv/app/****", "state": "waiting", "error": "timeout", "retry_in_s": 4.0},
                {"url": "rtmp://a.rtmp.youtube.com/live2/****", "state": "failed", "error": "bad key"},
            ],
        )
        win.engine = fake_engine
        win.toggle_live()
        assert win.live is True
        fake_engine.attach_rtmp.assert_called_once()
        primary_arg, extras_arg = fake_engine.attach_rtmp.call_args[0]
        all_sent = [primary_arg, *extras_arg]
        assert len(all_sent) == 3
        assert "rtmps://push-rtmp-l11-us.tiktokcdn.com/game/stream-tiktok999" in all_sent
        assert "rtmp://live.twitch.tv/app/live_twitch_key" in all_sent
        assert "rtmp://a.rtmp.youtube.com/live2/yt-key-1234" in all_sent

        # Per-platform live status updates individual pills and chips
        win.update_stream_status()
        assert win._platform_pills["tiktok"].property("liveState") == "live"
        assert tt_view["status_chip"].text() == "LIVE"
        assert win._platform_pills["twitch"].property("liveState") == "waiting"
        assert tw_view["status_chip"].text() == "RETRY"
        assert win._platform_pills["youtube"].property("liveState") == "failed"
        assert yt_view["status_chip"].text() == "ERROR"

        # Clicking an armed pill toggles that platform OFF and hot-updates active stream targets
        win._platform_pills["youtube"].click()
        assert win.project.output.target_for("youtube").enabled is False
        assert fake_engine.attach_rtmp.call_count == 2
        p2, e2 = fake_engine.attach_rtmp.call_args[0]
        assert len([p2, *e2]) == 2

        # TikTok 9:16 vertical resolution preset works cleanly
        win._apply_stream_size_preset(1080, 1920)
        assert win.project.output.stream_w == 1080
        assert win.project.output.stream_h == 1920
        assert win.stream_w_spin.value() == 1080
        assert win.stream_h_spin.value() == 1920

        # Ensure keyring helper doesn't leak secret references when unused
        assert credentials.has_reference("stream-tiktok999") is False
    finally:
        win.engine = None
        win.close()


def test_tiktok_layouts_switch_to_vertical_and_restore_landscape(qapp):
    from anycam.gui_many import ManyCamWindow
    from anycam.model import Layer, new_id

    proj = default_project()
    proj.output.canvas_w, proj.output.canvas_h = 1280, 720
    proj.scene.add_layer(Layer(new_id("l2"), "test", "Screen", source="smpte", z=2))
    win = ManyCamWindow(proj)
    win.headless = True
    win._persist = False
    try:
        assert "tiktok" in win.layout_buttons
        assert "tiktok-split" in win.layout_buttons

        # Selecting TikTok 9:16 full switches canvas to 1080x1920
        win.apply_layout("tiktok")
        assert (win.project.output.canvas_w, win.project.output.canvas_h) == (1080, 1920)
        assert win.layout_buttons["tiktok"].isChecked()

        # Selecting TikTok 2-stack keeps 1080x1920 and stacks two sources vertically
        arranged = win.apply_layout("tiktok-split")
        assert (win.project.output.canvas_w, win.project.output.canvas_h) == (1080, 1920)
        assert len(arranged) == 2
        top_box, bot_box = arranged[0].box, arranged[1].box
        assert top_box[1] == 0.0 and bot_box[1] > 0.45 and top_box[2] == 1.0 and bot_box[2] == 1.0

        # Switching back to a landscape layout restores the original 1280x720 landscape size
        win.apply_layout("full")
        assert (win.project.output.canvas_w, win.project.output.canvas_h) == (1280, 720)
    finally:
        win.engine = None
        win.close()


def test_vcam_tap_enforces_square_pixels_and_pillarbox_borders():
    from anycam.model import Layer, Project, Scene
    from anycam.pipeline import AnyCamEngine

    scene = Scene("s", "S")
    scene.add_layer(Layer("bg", "test", "BG", source="smpte", box=(0, 0, 1, 1), z=1))
    proj = Project(name="vcam", scenes=[scene], active_scene="s")
    proj.output.canvas_w, proj.output.canvas_h = 1080, 1920
    fake_vcam = SimpleNamespace(
        active=True, error="", width=1920, height=1080, fps=30,
        set_canvas_attached=lambda _attached: None,
    )
    eng = AnyCamEngine(
        proj, preview=False, vcam=True, vcam_output=fake_vcam, audio=False, canvas="cpu",
    ).build()
    try:
        vcam_caps = eng.pipeline.get_by_name("vcam_caps")
        vcam_scale = eng.pipeline.get_by_name("vcam_scale")
        assert vcam_caps is not None and vcam_scale is not None
        assert "pixel-aspect-ratio=(fraction)1/1" in vcam_caps.get_property("caps").to_string()
        assert vcam_scale.get_property("add-borders") is True
    finally:
        eng.stop()


def test_extra_destination_and_theme_sync_update_stream_controls(qapp):
    from anycam.gui_many import ManyCamWindow
    from anycam.ui import theme

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        # Manual extra RTMP destinations immediately update Go Live count
        assert win.add_extra_destination("rtmp://live.example.com/app/key1") == ""
        assert win.add_extra_destination("rtmp://live.example.com/app/key2") == ""
        assert win.topbar_live_button.text() == "Go Live (2)"
        win.extra_list.setCurrentRow(1)
        win._remove_extra_destination()
        assert win.topbar_live_button.text() == "Go Live"

        # Switching to a light personality updates ToggleSwitch off-track color
        light = theme.PERSONALITY_BY_KEY["paper-daylight"]
        win._personality = light
        win._refresh_studio_chrome(light)
        tt_toggle = win._platform_card_views["tiktok"][0]["toggle"]
        assert tt_toggle._off_bg.name().lower() == light.button_border.lower()
    finally:
        win.engine = None
        win.close()
