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
