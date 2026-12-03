"""Tests for Rich Text styling, native broadcast widgets, GStreamer live updates, and Widgets UI."""
from __future__ import annotations

import time
from unittest import mock

import numpy as np
import pytest

from anycam import animated, overlay, widgets
from anycam.model import Layer, Project, Scene, default_project, new_id
from anycam.pipeline import AnyCamEngine


# -------------------------------------------------------------- Rich Text
@pytest.mark.parametrize("style", list(overlay.TEXT_STYLES.keys()))
def test_rich_text_renders_all_styles_with_alpha(style: str):
    img = overlay.render_text_image(
        "Hello Studio\nLine Two",
        360, 110, 36,
        color="#ffffff",
        background="#0f141de6",
        style=style,
        font_bold=True,
        text_align="left",
        stroke_width=2,
        stroke_color="#000000",
        shadow=True,
    )
    assert img.mode == "RGBA"
    assert img.size == (360, 110)
    arr = np.asarray(img)
    assert arr[..., 3].max() > 200  # visible ink


def test_layer_model_persists_rich_text_and_widget_data():
    layer = Layer(
        id="l1",
        kind="goal",
        name="Sub Goal",
        source="Goal",
        style="neon",
        font_family="DejaVu Sans",
        font_bold=False,
        font_italic=True,
        text_align="right",
        stroke_width=4,
        stroke_color="#ff00aa",
        shadow=False,
        widget_data={"title": "Sub Goal", "current": 42, "target": 100},
    )
    restored = Layer.from_dict(layer.to_dict())
    assert restored.style == "neon"
    assert restored.font_family == "DejaVu Sans"
    assert restored.font_bold is False
    assert restored.font_italic is True
    assert restored.text_align == "right"
    assert restored.stroke_width == 4
    assert restored.stroke_color == "#ff00aa"
    assert restored.shadow is False
    assert restored.widget_data == {"title": "Sub Goal", "current": 42, "target": 100}


# -------------------------------------------------------------- Widgets
def test_rich_text_overlay_live_reconfigure():
    layer = Layer("t1", "text", "Title", source="Before", style="ribbon")
    gen = widgets.RichTextOverlay(320, 96, layer, canvas_h=720)
    f1 = gen.frame(0.0).copy()
    assert f1.shape == (96, 320, 4)

    layer.source = "After Live Edit"
    layer.style = "neon"
    gen.reconfigure(layer)
    f2 = gen.frame(1.0)
    assert not np.array_equal(f1, f2)


def test_social_callout_rotates_and_reconfigures():
    gen = widgets.SocialCallout(320, 80, {
        "prefix": "Follow",
        "interval_s": 4.0,
        "handles": [
            {"platform": "tiktok", "handle": "@creator_tt"},
            {"platform": "twitch", "handle": "creator_tw"},
        ],
    })
    f1 = gen.frame(1.0).copy()
    f2 = gen.frame(5.0).copy()
    assert f1.shape == (80, 320, 4)
    assert not np.array_equal(f1, f2)

    gen.reconfigure({"prefix": "", "interval_s": 4.0,
                     "handles": [{"platform": "youtube", "handle": "@only_yt"}]},
                    "#ffffff", "#0f141de6")
    f3 = gen.frame(1.0)
    assert not np.array_equal(f1, f3)


def test_goal_bar_progress_and_completion_pulse():
    gen = widgets.GoalBar(420, 88, {"title": "Follower Goal", "current": 25, "target": 100})
    f25 = gen.frame(0.0).copy()
    gen.reconfigure({"title": "Follower Goal", "current": 80, "target": 100}, "#ffffff", "#0f141de6")
    f80 = gen.frame(0.0).copy()
    assert not np.array_equal(f25, f80)

    gen.reconfigure({"title": "Follower Goal", "current": 100, "target": 100}, "#ffffff", "#0f141de6")
    f100_a = gen.frame(0.0).copy()
    f100_b = gen.frame(0.5).copy()
    assert not np.array_equal(f100_a, f100_b)  # completion pulse


def test_counter_widget_single_and_versus_modes():
    gen = widgets.CounterWidget(280, 88, {"mode": "single", "label_a": "Wins", "value_a": 3})
    f_single = gen.frame(0.0).copy()
    gen.reconfigure(
        {"mode": "versus", "label_a": "Home", "value_a": 4, "label_b": "Away", "value_b": 2},
        "#ffffff", "#0f141de6",
    )
    f_versus = gen.frame(0.0).copy()
    assert f_single.shape == (88, 280, 4)
    assert not np.array_equal(f_single, f_versus)


def test_now_playing_widget_animates_bars_and_uses_fallback():
    gen = widgets.NowPlayingWidget(
        360, 92,
        {"source": "music", "show_bars": True},
        fallback_track="/music/Synthwave Nights.mp3",
    )
    f1 = gen.frame(0.1).copy()
    f2 = gen.frame(0.6).copy()
    assert f1.shape == (92, 360, 4)
    assert not np.array_equal(f1, f2)  # animated equalizer bars


def test_qr_widget_renders_light_and_dark_cards():
    gen = widgets.QrWidget(200, 240, {"url": "https://example.com", "caption": "Scan me", "light_card": True})
    f_light = gen.frame(0.0).copy()
    gen.reconfigure({"url": "https://example.com/2", "caption": "Dark", "light_card": False},
                    "#ffffff", "#0f141de6")
    f_dark = gen.frame(0.0).copy()
    assert f_light.shape == (240, 200, 4)
    assert not np.array_equal(f_light, f_dark)


def test_timer_pause_resume_add_seconds_and_finish_text():
    t = animated.Timer(240, 80, "countdown:15", finish_text="STARTING SOON!")
    txt0, warn0 = t.reading(10.0)
    assert txt0 == "00:15" and warn0 is False
    assert t.toggle_pause() is True
    txt_paused, _ = t.reading(20.0)
    assert txt_paused == "00:15"  # frozen while paused
    assert t.toggle_pause() is False
    t.add_seconds(60)
    txt_added, _ = t.reading(20.0)
    assert txt_added == "01:15"
    txt_done, warn_done = t.reading(120.0)
    assert txt_done == "STARTING SOON!" and warn_done is True


def test_new_lower_third_brand_templates():
    for name in ("Obsidian Pro", "TikTok Neon", "Twitch Violet", "YouTube Red", "Kick Neon"):
        assert name in animated.LOWER_THIRD_TEMPLATES
        src = animated.join_lower_third("Quinton", "Host", name)
        n, sub, col, bg, acc = animated.lower_third_style(src, "#ffffff", "#000000")
        assert (n, sub) == ("Quinton", "Host")
        assert acc == animated.LOWER_THIRD_TEMPLATES[name][2]


# -------------------------------------------------------- GStreamer live engine
def test_engine_renders_and_updates_rich_text_and_widgets_live():
    proj = Project(name="widget-live")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 320, 180, 15
    scene = Scene(new_id("s"), "Widgets")
    scene.add_layer(Layer("bg", "test", "Test", source="ball", box=(0.0, 0.0, 1.0, 1.0), z=1))
    text_l = Layer("w_txt", "text", "Title", source="Live Test", style="neon",
                   box=(0.05, 0.05, 0.45, 0.18), z=20)
    goal_l = Layer("w_goal", "goal", "Goal", source="Goal",
                   box=(0.05, 0.72, 0.60, 0.18), z=21,
                   widget_data={"title": "Goal", "current": 10, "target": 50})
    cnt_l = Layer("w_cnt", "counter", "Wins", source="Counter",
                  box=(0.70, 0.05, 0.25, 0.18), z=22,
                  widget_data={"mode": "single", "label_a": "Wins", "value_a": 1})
    lt_l = Layer("w_lt", "lower_third", "Host",
                 source=animated.join_lower_third("Host", "Live", "TikTok Neon"),
                 box=(0.05, 0.45, 0.55, 0.20), z=23)
    for layer in (text_l, goal_l, cnt_l, lt_l):
        scene.add_layer(layer)
    proj.scenes = [scene]
    proj.active_scene = scene.id

    eng = AnyCamEngine(proj, preview=True, canvas="cpu").build()
    eng.start()
    try:
        end = time.monotonic() + 1.5
        while time.monotonic() < end and eng._frame_count < 3:
            eng.pump(20)
            time.sleep(0.01)
        assert eng._frame_count >= 2
        text_l.source = "Updated Live!"
        goal_l.widget_data["current"] = 45
        cnt_l.widget_data["value_a"] = 5
        assert eng.update_overlay(text_l) is True
        assert eng.update_overlay(goal_l) is True
        assert eng.update_overlay(cnt_l) is True
        assert eng.control_overlay(lt_l.id, "restart") is True
    finally:
        eng.stop()


# -------------------------------------------------------- GUI Widgets inspector
@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_gui_widgets_gallery_live_editor_and_vertical_placement(qapp):
    from anycam.gui_many import ManyCamWindow

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        assert len(win.widget_gallery_buttons) == len(widgets.WIDGET_CATALOG)
        assert win.side_tabs.tabText(win._widgets_inspector_index) == "Widgets"

        # Add Goal Bar and Rich Text with a fake running engine -> zero rebuilds on live edits!
        fake_engine = mock.MagicMock()
        fake_engine.add_layer.return_value = True
        fake_engine.update_overlay.return_value = True
        win.engine = fake_engine

        with mock.patch.object(win, "restart_engine") as restart_mock:
            goal_layer = win.add_widget("goal")
            assert goal_layer is not None and goal_layer.kind == "goal"
            assert win.widget_subtabs.currentIndex() == 1  # jumped to Edit sub-tab
            assert win.widget_layer_list.count() >= 1

            # Trigger +5 quick button in the Goal editor -> live update_overlay, NO restart!
            plus5 = next(
                b for b in win._widget_editor_host.findChildren(type(win.widget_vis_btn))
                if b.text() == "+5"
            )
            before_val = goal_layer.widget_data["current"]
            plus5.click()
            assert goal_layer.widget_data["current"] == before_val + 5
            fake_engine.update_overlay.assert_called_with(goal_layer)
            assert restart_mock.call_count == 0

            # Add Counter & test vertical placement on TikTok 9:16 canvas
            win.project.output.canvas_w, win.project.output.canvas_h = 1080, 1920
            social_layer = win.add_widget("social")
            assert social_layer is not None
            preset = next(w for w in widgets.WIDGET_CATALOG if w.kind == "social")
            assert social_layer.box == tuple(round(v, 4) for v in preset.vertical_box)

            # Selecting goal_layer on preview syncs Widgets Edit panel back to goal_layer
            win._preview_selection(goal_layer.id)
            assert win._widget_selected_id == goal_layer.id
    finally:
        win.engine = None
        win.close()


def test_now_playing_non_blocking_mpris_and_source_isolation(monkeypatch):
    import threading
    import time

    release = threading.Event()

    def slow_mpris():
        release.wait(timeout=2.0)
        return ("Midnight City", "M83")

    monkeypatch.setattr(widgets, "read_mpris_track", slow_mpris)

    # source="mpris" must NOT block frame() and must NOT leak fallback_track
    npw = widgets.NowPlayingWidget(
        420, 96, {"source": "mpris"}, fallback_track="/music/lofi_beats.mp3")
    t0 = time.monotonic()
    f0 = npw.frame(0.0)
    elapsed = time.monotonic() - t0
    assert f0.shape == (96, 420, 4)
    assert elapsed < 0.2, f"frame() blocked for {elapsed:.3f}s on MPRIS poll"
    # Before MPRIS finishes, mpris-only mode must not display AnyCam Music fallback
    assert npw._poll_if_due()[1] != "AnyCam Music"

    release.set()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and npw._mpris_title != "Midnight City":
        time.sleep(0.01)
    assert npw._poll_if_due() == ("Midnight City", "M83")


def test_plain_text_renders_drop_shadow_when_enabled():
    import numpy as np

    no_sh = np.asarray(overlay.render_text_image(
        "HELLO", 320, 90, 44, color="#ffffff", style="plain", shadow=False))
    with_sh = np.asarray(overlay.render_text_image(
        "HELLO", 320, 90, 44, color="#ffffff", style="plain", shadow=True))
    assert int(with_sh[:, :, 3].sum()) > int(no_sh[:, :, 3].sum())


def test_unstarted_text_layer_spawns_zero_worker_threads():
    import threading

    from anycam.model import Project, Scene
    from anycam.pipeline import AnyCamEngine

    before = {t.ident for t in threading.enumerate() if t.name.startswith("anycam-backdrop-text")}
    scene = Scene("s", "S")
    scene.add_layer(Layer("bg", "test", "BG", source="smpte", box=(0, 0, 1, 1), z=1))
    scene.add_layer(Layer("t1", "text", "Title", source="AnyCam", box=(0.1, 0.1, 0.3, 0.1), z=2))
    proj = Project(name="t", scenes=[scene], active_scene="s")
    eng = AnyCamEngine(proj, preview=True, vcam=False, audio=False, canvas="cpu").build()
    try:
        during = {t.ident for t in threading.enumerate() if t.name.startswith("anycam-backdrop-text")}
        assert during == before
    finally:
        eng.stop()


def test_web_widget_editor_refuses_unsafe_url_and_double_click_focuses_editor(qapp):
    from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QPushButton

    from anycam.gui_many import ManyCamWindow

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        txt = win.add_widget("text")
        assert txt is not None
        # Live text edit updates widget_layer_list item label
        plain = win._widget_editor_host.findChild(QPlainTextEdit)
        assert plain is not None
        plain.setPlainText("Breaking News")
        assert "Breaking News" in win.widget_layer_list.currentItem().text()

        # Double-click signal switches inspector straight to Widgets -> Edit
        win.side_tabs.setCurrentIndex(0)
        win.widget_subtabs.setCurrentIndex(0)
        win.preview.layer_double_clicked.emit(txt.id)
        assert win.side_tabs.currentIndex() == win._widgets_inspector_index
        assert win.widget_subtabs.currentIndex() == 1
        assert win._widget_selected_id == txt.id

        # Web widget editor refuses unsafe file:// URL
        web_layer = win.add_widget("web")
        assert web_layer is not None
        orig_url = web_layer.source
        url_edit = win._widget_editor_host.findChild(QLineEdit)
        assert url_edit is not None
        url_edit.setText("file:///etc/passwd")
        apply_btn = next(
            b for b in win._widget_editor_host.findChildren(QPushButton)
            if "Apply" in b.text()
        )
        apply_btn.click()
        assert web_layer.source == orig_url
    finally:
        win.engine = None
        win.close()


# -------------------------------------------- Widget forms, palettes & new animated widgets
def test_widget_shapes_and_color_themes_produce_distinct_renders():
    rendered_shapes = {}
    for shape in widgets.WIDGET_SHAPES:
        gb = widgets.GoalBar(420, 90, {"title": "Goal", "current": 65, "target": 100, "shape": shape})
        f = gb.frame(1.0)
        assert f.shape == (90, 420, 4) and f.dtype == np.uint8
        assert int(f[:, :, 3].max()) > 150
        rendered_shapes[shape] = f
    # Every shape must differ visually from the default rounded card
    base = rendered_shapes["rounded"]
    for shape, frame in rendered_shapes.items():
        if shape != "rounded":
            assert not np.array_equal(base, frame), f"shape {shape} rendered identically to rounded"

    # Applying distinct color themes changes pixel colors
    gold = widgets.WIDGET_COLOR_THEMES["new_year"]
    cyber = widgets.WIDGET_COLOR_THEMES["cyber"]
    f_gold = widgets.LiveBadgeWidget(
        260, 68, {"label": "2027", "detail": "NEW YEAR", "shape": "pill",
                  "accent": gold["accent"], "accent2": gold["accent2"]},
        color=gold["color"], background=gold["background"],
    ).frame(1.2)
    f_cyber = widgets.LiveBadgeWidget(
        260, 68, {"label": "2027", "detail": "NEW YEAR", "shape": "pill",
                  "accent": cyber["accent"], "accent2": cyber["accent2"]},
        color=cyber["color"], background=cyber["background"],
    ).frame(1.2)
    assert not np.array_equal(f_gold, f_cyber)


def test_new_animated_widgets_animate_and_reconfigure_live():
    # Celebration Alert Banner: spring entrance + animated sparkles + live restart
    alert = widgets.AlertBannerWidget(520, 110, {
        "title": "HAPPY NEW YEAR 2027!",
        "subtitle": "Fireworks & Live Countdown",
        "icon": "★",
        "shape": "cut",
        "sparkles": True,
    })
    a0 = alert.frame(0.05)
    a1 = alert.frame(0.8)
    a2 = alert.frame(1.6)
    assert a0.shape == (110, 520, 4) and a0.dtype == np.uint8
    assert not np.array_equal(a0, a1)   # spring slide-in moves
    assert not np.array_equal(a1, a2)   # sparkles continue animating
    alert.restart()
    a_replay = alert.frame(5.05)
    assert not np.array_equal(a_replay, a2)

    # Live Status Pill: pulsing beacon animates across frames & supports all shapes
    pill = widgets.LiveBadgeWidget(240, 64, {"label": "LIVE", "detail": "ON AIR", "shape": "pill"})
    p0 = pill.frame(0.1)
    p1 = pill.frame(0.5)
    assert p0.shape == (64, 240, 4)
    assert not np.array_equal(p0, p1)
    pill.reconfigure({"label": "REC", "detail": "HD 60", "shape": "slant", "accent": "#38bdf8"}, "#fff", "#0f141de6")
    p2 = pill.frame(0.5)
    assert not np.array_equal(p1, p2)

    # Wave Visualizer: all 4 modes animate smoothly
    for mode in widgets.VISUALIZER_MODES:
        vis = widgets.VisualizerWidget(440, 120, {"mode": mode, "shape": "neon", "bars": 18})
        v0 = vis.frame(0.2)
        v1 = vis.frame(0.9)
        assert v0.shape == (120, 440, 4)
        assert int(v0[:, :, 3].max()) > 150
        assert not np.array_equal(v0, v1), f"visualizer mode {mode} did not animate"

    # Event Countdown Banner: ticks down, pauses, adds seconds, and celebrates at 00:00
    cd = widgets.EventCountdownWidget(480, 120, {
        "title": "NEW YEAR COUNTDOWN",
        "duration_s": 5,
        "finish_text": "HAPPY NEW YEAR!",
        "shape": "neon",
    })
    c0 = cd.frame(0.0)
    c2 = cd.frame(2.0)
    assert c0.shape == (120, 480, 4)
    assert not np.array_equal(c0, c2)
    assert cd.toggle_pause() is True
    c_paused = cd.frame(4.0)
    # While paused at t=2.0, unpausing and adding time keeps it running; advancing past duration finishes
    assert cd.toggle_pause() is False
    cd.add_seconds(-10)
    c_done1 = cd.frame(10.0)
    c_done2 = cd.frame(10.4)
    assert not np.array_equal(c_done1, c_done2)  # celebratory sparkle burst animates at 00:00
    assert not np.array_equal(c_paused, c_done1)


def test_engine_runs_new_animated_widgets_and_live_updates():
    proj = Project(name="animated-widgets-live")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 320, 180, 15
    scene = Scene(new_id("s"), "NewYear")
    scene.add_layer(Layer("bg", "test", "Test", source="ball", box=(0.0, 0.0, 1.0, 1.0), z=1))
    alert_l = Layer("w_alert", "alert_banner", "Alert", source="Alert",
                    box=(0.15, 0.05, 0.70, 0.22), z=20,
                    widget_data={"title": "HAPPY NEW YEAR!", "shape": "cut"})
    live_l = Layer("w_live", "live_badge", "Live", source="LIVE",
                   box=(0.04, 0.05, 0.28, 0.14), z=21,
                   widget_data={"label": "LIVE", "detail": "2027", "shape": "pill"})
    vis_l = Layer("w_vis", "visualizer", "Wave", source="Visualizer",
                  box=(0.15, 0.72, 0.70, 0.22), z=22,
                  widget_data={"mode": "wave", "shape": "glass"})
    cd_l = Layer("w_cd", "countdown_banner", "Countdown", source="Countdown",
                 box=(0.15, 0.36, 0.70, 0.24), z=23,
                 widget_data={"title": "NEW YEAR", "duration_s": 60, "shape": "neon"})
    fw_l = Layer("w_fw", "particles", "New Year Fireworks", source="new-year-fireworks",
                 box=(0.0, 0.0, 1.0, 1.0), z=24)
    for layer in (alert_l, live_l, vis_l, cd_l, fw_l):
        scene.add_layer(layer)
    proj.scenes = [scene]
    proj.active_scene = scene.id

    eng = AnyCamEngine(proj, preview=True, canvas="cpu").build()
    eng.start()
    try:
        end = time.monotonic() + 2.0
        while time.monotonic() < end and eng._frame_count < 3:
            eng.pump(20)
            time.sleep(0.01)
        assert eng._frame_count >= 2
        alert_l.widget_data["shape"] = "slant"
        live_l.widget_data["shape"] = "neon"
        vis_l.widget_data["mode"] = "rings"
        cd_l.widget_data["shape"] = "cut"
        assert eng.update_overlay(alert_l) is True
        assert eng.update_overlay(live_l) is True
        assert eng.update_overlay(vis_l) is True
        assert eng.update_overlay(cd_l) is True
        assert eng.control_overlay(alert_l.id, "restart") is True
        assert eng.control_overlay(cd_l.id, "add_seconds", 60) is True
    finally:
        eng.stop()


def test_gui_new_animated_widgets_shape_and_palette_controls(qapp):
    from PySide6.QtWidgets import QComboBox

    from anycam.gui_many import ManyCamWindow

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        fake_engine = mock.MagicMock()
        fake_engine.add_layer.return_value = True
        fake_engine.update_overlay.return_value = True
        win.engine = fake_engine

        for kind in ("alert_banner", "live_badge", "visualizer", "countdown_banner"):
            layer = win.add_widget(kind)
            assert layer is not None and layer.kind == kind
            combos = win._widget_editor_host.findChildren(QComboBox)
            # Every new animated widget editor exposes Form + Palette combos
            shape_combo = next(
                c for c in combos if c.findData("slant") >= 0
            )
            palette_combo = next(
                c for c in combos if c.findData("new_year") >= 0
            )
            shape_combo.setCurrentIndex(shape_combo.findData("slant"))
            assert layer.widget_data["shape"] == "slant"
            palette_combo.setCurrentIndex(palette_combo.findData("cyber"))
            assert layer.color == widgets.WIDGET_COLOR_THEMES["cyber"]["color"]
            assert layer.background == widgets.WIDGET_COLOR_THEMES["cyber"]["background"]
    finally:
        win.engine = None
        win.close()


def test_new_years_fireworks_all_shapes_and_palettes():
    from anycam import particles

    for shape in particles.FIREWORK_SHAPES:
        fw = particles.Fireworks(480, 270, interval=0.8, palette="new_year", shapes=(shape,), sparks=36)
        f1 = fw.frame(1.1)
        f2 = fw.frame(1.5)
        assert f1.shape == (270, 480, 4) and f1.dtype == np.uint8
        assert int(f1[:, :, 3].max()) > 100
        assert not np.array_equal(f1, f2), f"firework shape {shape} did not animate"

    for key in (
        "new-year-fireworks", "gold-fireworks", "neon-fireworks", "heart-fireworks",
        "champagne-fizz", "confetti-cannon", "aurora-ribbons", "neon-pulse-rings",
        "laser-beams", "golden-bokeh", "starfield-warp", "sakura-gust",
    ):
        assert key in particles.PRESETS
        gen, sz = particles.make(key, 640, 360)
        thumb = gen.frame(2.55)
        assert thumb.shape == (sz[1], sz[0], 4)
        assert (thumb[:, :, 3] > 0).mean() > 0.001, f"{key} thumbnail frame was blank"


# ----------------------------- Laser beams, Disco Globe, Cava reactivity & bg opacity
def test_laser_beam_and_disco_animations_render_and_move():
    from anycam import particles

    for key in ("laser-beams", "laser-fan", "laser-strobe", "disco-lights", "laser-tunnel", "laser-grid"):
        assert key in particles.PRESETS
        gen, sz = particles.make(key, 640, 360)
        f1 = gen.frame(2.55)
        f2 = gen.frame(2.95)
        assert f1.shape == (sz[1], sz[0], 4) and f1.dtype == np.uint8
        cov = (f1[:, :, 3] > 0).mean()
        assert 0.005 < cov < 0.5, f"{key} cov={cov}"
        assert not np.array_equal(f1, f2), f"{key} did not animate"


def test_disco_ball_and_cava_visualizer_react_to_live_audio_levels():
    # Cava Visualizer reacts visibly to loud vs quiet audio on selected channel
    cava_quiet = widgets.VisualizerWidget(
        420, 110, {"mode": "cava", "shape": "minimal", "bg_opacity": 0, "audio_source": "media"})
    cava_quiet.set_audio_level("media", -70.0, -75.0)
    fq = cava_quiet.frame(1.0)

    cava_loud = widgets.VisualizerWidget(
        420, 110, {"mode": "cava", "shape": "minimal", "bg_opacity": 0, "audio_source": "media"})
    cava_loud.set_audio_level("media", -3.0, -6.0)
    fl = cava_loud.frame(1.0)

    assert fq.shape == (110, 420, 4) and fl.shape == (110, 420, 4)
    # Loud audio produces dramatically more illuminated bar area than silence
    assert int((fl[:, :, 3] > 50).sum()) > int((fq[:, :, 3] > 50).sum()) * 2

    # Disco Globe reacts visibly to loud vs quiet audio (brighter rays & glints)
    dg_quiet = widgets.DiscoBallWidget(
        260, 260, {"bg_opacity": 0, "audio_source": "media", "light_rays": True})
    dg_quiet.set_audio_level("media", -70.0, -75.0)
    dq = dg_quiet.frame(1.0)

    dg_loud = widgets.DiscoBallWidget(
        260, 260, {"bg_opacity": 0, "audio_source": "media", "light_rays": True})
    dg_loud.set_audio_level("media", -2.0, -5.0)
    dl = dg_loud.frame(1.0)
    dl2 = dg_loud.frame(1.4)

    assert dq.shape == (260, 260, 4) and dl.shape == (260, 260, 4)
    assert int(dl[:, :, 3].sum()) > int(dq[:, :, 3].sum())
    assert not np.array_equal(dl, dl2)


def test_widget_background_opacity_blends_from_transparent_to_solid():
    gb_trans = widgets.GoalBar(400, 84, {"title": "Goal", "current": 50, "target": 100, "shape": "glass", "bg_opacity": 0})
    gb_glass = widgets.GoalBar(400, 84, {"title": "Goal", "current": 50, "target": 100, "shape": "glass", "bg_opacity": 45})
    gb_solid = widgets.GoalBar(400, 84, {"title": "Goal", "current": 50, "target": 100, "shape": "glass", "bg_opacity": 100})

    f0 = gb_trans.frame(1.0)
    f45 = gb_glass.frame(1.0)
    f100 = gb_solid.frame(1.0)
    # Mean alpha increases monotonically from 0% transparent -> 45% glass -> 100% solid
    a0, a45, a100 = float(f0[:, :, 3].mean()), float(f45[:, :, 3].mean()), float(f100[:, :, 3].mean())
    assert a0 < a45 < a100
    # At bg_opacity=0, corners of the card are completely transparent (alpha == 0)
    assert int(f0[4, 4, 3]) == 0 and int(f0[4, -5, 3]) == 0


def test_engine_feeds_live_audio_levels_into_disco_globe_and_cava(tmp_path):
    import math
    import struct
    import wave

    from anycam.model import AudioConfig

    tone = tmp_path / "beat.wav"
    with wave.open(str(tone), "wb") as h:
        h.setnchannels(1)
        h.setsampwidth(2)
        h.setframerate(48000)
        h.writeframes(b"".join(
            struct.pack("<h", int(0.7 * 32767 * math.sin(2 * math.pi * 440 * i / 48000)))
            for i in range(48000 * 2)
        ))
    proj = Project(name="reactive-live")
    proj.output.canvas_w, proj.output.canvas_h, proj.output.fps = 320, 180, 15
    proj.audio = AudioConfig(media_file=str(tone), media_loop=True)
    scene = Scene(new_id("s"), "Party")
    scene.add_layer(Layer("bg", "test", "BG", source="ball", box=(0, 0, 1, 1), z=1))
    scene.add_layer(Layer("disco", "disco_ball", "Disco Globe", source="Disco Globe",
                          box=(0.72, 0.02, 0.25, 0.44), z=20,
                          widget_data={"bg_opacity": 0, "audio_source": "media"}))
    scene.add_layer(Layer("cava", "visualizer", "Cava", source="Visualizer",
                          box=(0.10, 0.72, 0.80, 0.22), z=21,
                          widget_data={"mode": "cava", "bg_opacity": 0, "audio_source": "media"}))
    proj.scenes = [scene]
    proj.active_scene = scene.id

    eng = AnyCamEngine(proj, preview=True, audio=True, canvas="cpu", on_frame=lambda _: None).build()
    eng.start()
    try:
        end = time.monotonic() + 1.2
        while time.monotonic() < end:
            eng.pump(30)
        disco_ctrl = eng._layer_chains["disco"].control
        cava_ctrl = eng._layer_chains["cava"].control
        assert "media" in disco_ctrl._audio._channels
        assert "media" in cava_ctrl._audio._channels
        assert disco_ctrl._audio._channels["media"][0] > -20.0
        assert cava_ctrl._audio._channels["media"][0] > -20.0
    finally:
        eng.stop()


def test_gui_disco_globe_and_bg_opacity_slider(qapp):
    from PySide6.QtWidgets import QSlider

    from anycam.gui_many import ManyCamWindow

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        fake_engine = mock.MagicMock()
        fake_engine.add_layer.return_value = True
        fake_engine.update_overlay.return_value = True
        win.engine = fake_engine

        disco = win.add_widget("disco_ball")
        assert disco is not None and disco.kind == "disco_ball"
        assert disco.widget_data["bg_opacity"] == 0
        # Change Background Opacity slider -> updates widget_data live
        op_slider = next(
            s for s in win._widget_editor_host.findChildren(QSlider)
            if s.maximum() == 100 and s.minimum() == 0
        )
        op_slider.setValue(42)
        assert disco.widget_data["bg_opacity"] == 42
        fake_engine.update_overlay.assert_called_with(disco)
    finally:
        win.engine = None
        win.close()


def test_rich_text_bg_opacity_zero_across_all_card_styles():
    for style in ("badge", "glass", "neon", "gradient", "ribbon", "caption"):
        img = overlay.render_text_image(
            "Hi", 240, 80, 28,
            color="#ffffff", background="#0f141d00", style=style, shadow=False,
        )
        arr = np.asarray(img, dtype=np.uint8)
        # Interior margin away from border/neon glow/ribbon/caption rule & center text must be transparent
        assert int(arr[40, 195, 3]) == 0, f"style {style} did not honor 0% bg opacity"


def test_palette_theme_and_bg_opacity_sync_color_swatch_state(qapp):
    from PySide6.QtWidgets import QComboBox, QPushButton, QSlider

    from anycam.gui_many import ManyCamWindow

    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        fake_engine = mock.MagicMock()
        fake_engine.add_layer.return_value = True
        fake_engine.update_overlay.return_value = True
        win.engine = fake_engine

        # Picking a Palette theme keeps swatch tooltips (and dialog state) in sync
        gb = win.add_widget("goal")
        assert gb is not None
        combos = win._widget_editor_host.findChildren(QComboBox)
        palette_combo = next(c for c in combos if c.findData("neon_pulse") >= 0)
        palette_combo.setCurrentIndex(palette_combo.findData("neon_pulse"))
        pal = widgets.WIDGET_COLOR_THEMES["neon_pulse"]
        btns = {b.text(): b for b in win._widget_editor_host.findChildren(QPushButton)}
        assert pal["accent"] in btns["Accent"].toolTip()
        assert pal["background"] in btns["Card"].toolTip()

        # Rich Text Bg opacity slider keeps Card color swatch alpha in sync
        txt = win.add_widget("text")
        assert txt is not None
        op_sl = next(
            s for s in win._widget_editor_host.findChildren(QSlider)
            if s.minimum() == 0 and s.maximum() == 100
        )
        op_sl.setValue(0)
        assert txt.background.endswith("00")
        txt_btns = {b.text(): b for b in win._widget_editor_host.findChildren(QPushButton)}
        assert txt.background in txt_btns["Card color"].toolTip()
    finally:
        win.engine = None
        win.close()


def test_party_stage_overlay_animations_and_switcher_audio_reactivity():
    from anycam import particles

    stage_keys = (
        "stage-spotlights", "stage-pyro", "stage-fog", "bass-shockwave",
        "neon-stage-frame", "crowd-glowsticks", "stage-lightning", "party-streamers",
    )
    for key in stage_keys:
        assert key in particles.PRESETS
        gen, sz = particles.make(key, 480, 270)
        sw = particles.Switcher(gen, sz[0], sz[1])
        sw.set_audio_level("media", -3.0, -6.0)
        f1 = sw.frame(2.55)
        f2 = sw.frame(2.95)
        assert f1.shape == (sz[1], sz[0], 4) and f1.dtype == np.uint8
        assert (f1[:, :, 3] > 0).mean() > 0.004, f"{key} frame was blank"
        assert not np.array_equal(f1, f2), f"{key} did not animate"

    # Switcher retains audio levels across live animation swaps
    sw = particles.Switcher(*particles.make("laser-beams", 320, 180)[0:1], 320, 180)
    sw.set_audio_level("media", -2.0, -5.0)
    sw.set_source("bass-shockwave")
    assert "media" in sw.generator._audio._channels


def test_party_stage_backdrops_and_new_party_widgets_render_and_react(qapp):
    from anycam import procedural
    from anycam.gui_many import ManyCamWindow

    for key in ("club-stage", "disco-floor", "festival-wall", "synthwave-stage"):
        assert key in procedural.GENERATORS
        gen = procedural.GENERATORS[key](320, 180)
        gen.set_audio_level("media", -3.0, -6.0)
        f1 = gen.frame(1.0)
        f2 = gen.frame(1.6)
        assert f1.shape == (180, 320, 4) and f1.dtype == np.uint8
        assert not np.array_equal(f1, f2), f"backdrop {key} did not animate"

    widget_cases = (
        (widgets.NeonSignWidget(300, 100, {"text": "PARTY", "bg_opacity": 0}),),
        (widgets.VinylDeckWidget(180, 180, {"label": "DJ", "bg_opacity": 0}),),
        (widgets.BeatRingWidget(180, 180, {"ring_style": "hex", "bg_opacity": 0}),),
        (widgets.VuMeterWidget(240, 120, {"title": "VU", "bg_opacity": 55}),),
        (widgets.HypeMeterWidget(96, 180, {"label": "HYPE", "bg_opacity": 45}),),
    )
    for (wobj,) in widget_cases:
        wobj.set_audio_level("media", -3.0, -6.0)
        if hasattr(wobj, "set_music_track"):
            wobj.set_music_track("Club Anthem", "AnyCam DJ")
        if hasattr(wobj, "boost"):
            wobj.boost(0.3)
        f1 = wobj.frame(1.0)
        f2 = wobj.frame(1.5)
        assert f1.dtype == np.uint8 and f1.ndim == 3 and f1.shape[2] == 4
        assert int(f1[:, :, 3].max()) > 120
        assert not np.array_equal(f1, f2), f"{type(wobj).__name__} did not animate"

    # GUI can add and open live editors for all 5 new party widgets
    win = ManyCamWindow(default_project())
    win.headless = True
    win._persist = False
    try:
        fake_engine = mock.MagicMock()
        fake_engine.add_layer.return_value = True
        fake_engine.update_overlay.return_value = True
        win.engine = fake_engine
        for kind in ("neon_sign", "vinyl_deck", "beat_ring", "vu_meter", "hype_meter"):
            layer = win.add_widget(kind)
            assert layer is not None and layer.kind == kind
    finally:
        win.engine = None
        win.close()
