"""Unit and integration tests for 'Who Wants to Be a Millionaire' TV Quiz Show."""
from __future__ import annotations

import time
from pathlib import Path

from anycam import millionaire
from anycam.engine.controller import AnyCamEngine
from anycam.model import Layer, MillionaireConfig, Project, new_id


# ---------------------------------------------------------------------------
# 1. Built-In 60-Question Bank Integrity & JSON Pack I/O
# ---------------------------------------------------------------------------

def test_builtin_60_question_bank_integrity():
    assert len(millionaire.BUILTIN_QUESTIONS) == 60
    by_diff = {"easy": 0, "medium": 0, "hard": 0}
    seen_q: set[str] = set()
    for q in millionaire.BUILTIN_QUESTIONS:
        assert q.question.strip()
        assert q.question not in seen_q, f"Duplicate question: {q.question}"
        seen_q.add(q.question)
        assert len(q.choices) == 4
        assert all(c.strip() for c in q.choices)
        assert q.correct in (0, 1, 2, 3)
        assert q.difficulty in by_diff
        by_diff[q.difficulty] += 1
    assert by_diff == {"easy": 20, "medium": 20, "hard": 20}


def test_question_pack_json_roundtrip(tmp_path: Path):
    sample = list(millionaire.BUILTIN_QUESTIONS[:6])
    out = millionaire.save_question_pack(tmp_path / "custom_quiz.json", sample)
    loaded = millionaire.load_question_pack(out)
    assert len(loaded) == 6
    assert loaded[0].question == sample[0].question
    assert loaded[0].correct == sample[0].correct


# ---------------------------------------------------------------------------
# 2. 15-Tier Game State Machine, Safety Nets, Walk Away & Lifelines
# ---------------------------------------------------------------------------

def test_full_15_tier_win_and_lifelines():
    game = millionaire.MillionaireGame(currency="€")
    game.start_game(seed=42)
    assert game.phase == "question"
    assert len(game.deck) == 15

    # Test 50:50 lifeline
    q0 = game.current_question
    assert q0 is not None
    removed = game.use_5050(seed=1)
    assert removed is not None and len(removed) == 2
    assert q0.correct not in removed
    assert game.lifeline_5050 is False
    # Cannot select eliminated option
    assert game.select_answer(removed[0]) is False
    # Cannot reuse 50:50
    assert game.use_5050() is None

    # Test Ask the Audience lifeline (must sum to 100%, eliminated = 0%)
    poll = game.use_audience(seed=2)
    assert poll is not None
    assert len(poll) == 4
    assert sum(poll) == 100
    assert poll[removed[0]] == 0 and poll[removed[1]] == 0
    assert game.lifeline_audience is False

    # Test Phone a Friend 30s countdown lifeline
    assert game.use_phone(duration_s=30.0) is True
    assert 25.0 <= game.phone_remaining() <= 30.0
    assert game.lifeline_phone is False

    # Play through all 15 questions answering correctly -> $1,000,000 win!
    for step in range(15):
        cur = game.current_question
        assert cur is not None
        assert game.select_answer(cur.correct) is True
        assert game.phase == "locked"
        outcome = game.reveal_answer()
        if step < 14:
            assert outcome == "correct"
            assert game.winnings == millionaire.PRIZE_TIERS[step]
            assert game.next_question() is True
        else:
            assert outcome == "won"
            assert game.phase == "won"
            assert game.winnings == 1_000_000


def test_wrong_answer_safety_nets_and_walk_away():
    game = millionaire.MillionaireGame()
    game.start_game(seed=7)

    # Answer Q1–Q5 correctly -> crosses $1,000 safety net
    for _ in range(5):
        cur = game.current_question
        assert cur is not None
        game.select_answer(cur.correct)
        assert game.reveal_answer() == "correct"
        game.next_question()
    assert game.index == 5

    # Answer Q6 wrongly -> drops back to $1,000 safety net
    cur = game.current_question
    assert cur is not None
    wrong_choice = (cur.correct + 1) % 4
    game.select_answer(wrong_choice)
    assert game.reveal_answer() == "wrong"
    assert game.winnings == 1_000

    # New game -> answer Q1–Q3 right, then walk away on Q4 -> keeps $300
    game.start_game(seed=9)
    for _ in range(3):
        cur = game.current_question
        assert cur is not None
        game.select_answer(cur.correct)
        game.reveal_answer()
        game.next_question()
    assert game.walk_away() == 300
    assert game.phase == "walked"


# ---------------------------------------------------------------------------
# 3. TV Broadcast Widget Renderer (All Game Phases) & Project Persistence
# ---------------------------------------------------------------------------

def test_millionaire_widget_renders_all_phases_and_popups():
    game = millionaire.MillionaireGame(currency="$")
    widget = millionaire.MillionaireWidget(960, 540)

    # Idle title screen
    f_idle = widget.frame(0.0)
    assert f_idle.shape == (540, 960, 4)
    assert int(f_idle[..., 3].max()) > 200

    # Active question + Audience poll + Phone timer + Locked + Correct + Won + Wrong
    game.start_game(seed=3)
    game.use_5050(seed=3)
    game.use_audience(seed=3)
    game.use_phone(duration_s=30.0)
    widget.set_game_state(game.snapshot())
    f_q = widget.frame(0.5)
    assert int(f_q[..., 3].max()) > 200

    cur = game.current_question
    assert cur is not None
    game.select_answer(cur.correct)
    widget.set_game_state(game.snapshot())
    assert int(widget.frame(0.8)[..., 3].max()) > 200

    game.reveal_answer()
    widget.set_game_state(game.snapshot())
    assert int(widget.frame(1.0)[..., 3].max()) > 200

    game.walk_away()
    widget.set_game_state(game.snapshot())
    assert int(widget.frame(1.2)[..., 3].max()) > 200


def test_millionaire_config_roundtrip_and_clamping(tmp_path: Path):
    proj = Project()
    proj.millionaire.currency = "€"
    proj.millionaire.sound_fx = False
    proj.millionaire.show_ladder = False
    proj.millionaire.hide_spoiler = True
    out = tmp_path / "mq_proj.json"
    proj.save(out)
    reloaded = Project.load(out)
    assert reloaded.millionaire.currency == "€"
    assert reloaded.millionaire.sound_fx is False
    assert reloaded.millionaire.show_ladder is False
    assert reloaded.millionaire.hide_spoiler is True

    clamped = MillionaireConfig.from_dict({"currency": "DOGE"})
    assert clamped.currency == "$"


# ---------------------------------------------------------------------------
# 4. Live Engine Integration (Zero Rebuild) & Host UI + CLI Dispatch
# ---------------------------------------------------------------------------

def test_engine_live_millionaire_overlay_zero_rebuild():
    project = Project()
    game = millionaire.MillionaireGame()
    game.start_game(seed=5)
    project.scene.add_layer(Layer(
        id=new_id("layer"), kind="millionaire", name="Millionaire Show",
        source="millionaire", box=(0.0, 0.0, 1.0, 1.0), z=8,
        widget_data=game.snapshot(),
    ))
    frames: list = []
    engine = AnyCamEngine(
        project, preview=True, audio=True, canvas="cpu",
        canvas_w=480, canvas_h=270, fps=20, on_frame=lambda img: frames.append(img),
    )
    engine.build().start()
    try:
        pipe_id = id(engine.pipeline)
        cur = game.current_question
        assert cur is not None
        game.select_answer(cur.correct)
        assert engine.push_millionaire_state(game.snapshot()) == 1
        assert id(engine.pipeline) == pipe_id
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not frames:
            engine.pump(35)
    finally:
        rep = engine.stop()
    assert not rep.get("error"), rep.get("error")
    assert len(frames) > 0


def test_millionaire_host_ui_and_ctl_dispatch():
    from PySide6.QtWidgets import QApplication
    from anycam.gui_many import ManyCamWindow

    _app = QApplication.instance() or QApplication([])
    win = ManyCamWindow(project=Project())
    try:
        assert win.sfx_subtabs.count() == 3
        assert win.sfx_subtabs.tabText(2) == "Quiz Show"
        assert "millionaire" in win.ctl_action_names()

        assert win.ctl_dispatch({"action": "millionaire", "argument": "start"})["ok"] is True
        mlayer = win._find_millionaire_layer()
        assert mlayer is not None and mlayer.visible is True

        game = win._ensure_millionaire_game()
        cur = game.current_question
        assert cur is not None
        correct_letter = millionaire.LETTERS[cur.correct].lower()

        assert win.ctl_dispatch({"action": "millionaire", "argument": "5050"})["ok"] is True
        assert win.ctl_dispatch({"action": "millionaire", "argument": "audience"})["ok"] is True
        assert win.ctl_dispatch({"action": "millionaire", "argument": "phone"})["ok"] is True
        assert win.ctl_dispatch({"action": "millionaire", "argument": correct_letter})["ok"] is True
        assert game.phase == "locked"
        assert win.ctl_dispatch({"action": "millionaire", "argument": "reveal"})["ok"] is True
        assert game.phase == "correct"
        assert win.ctl_dispatch({"action": "millionaire", "argument": "next"})["ok"] is True
        assert game.index == 1
        assert win.ctl_dispatch({"action": "millionaire", "argument": "walk"})["ok"] is True
        assert game.phase == "walked"
        assert win.ctl_dispatch({"action": "millionaire", "argument": "hide"})["ok"] is True
        assert win._find_millionaire_layer().visible is False
        assert win.ctl_dispatch({"action": "millionaire", "argument": "bogus"})["ok"] is False
    finally:
        win.shutdown()
        win.close()


def test_millionaire_portrait_and_landscape_fit_all_questions_and_cache_static():
    """P0-3, P1-7a/b & P2-3 regression: 9:16 portrait + 16:9 landscape render cleanly and cache static frames."""
    import time

    for size in ((1280, 720), (720, 1280)):
        w = millionaire.MillionaireWidget(size[0], size[1])
        # Idle frame caching (returns identical ndarray when not animating)
        f_idle1 = w.frame(0.0)
        f_idle2 = w.frame(0.1)
        assert f_idle1.shape == (size[1], size[0], 4)
        assert f_idle2 is f_idle1

        game = millionaire.MillionaireGame()
        game.start_game()
        game.use_audience()
        game.use_phone(duration_s=30.0)
        snap = game.snapshot()
        w.set_game_state(snap)
        f_q = w.frame(0.2)
        assert f_q.shape == (size[1], size[0], 4)
        assert int(f_q[:, :, 3].max()) == 255

        # Phone TIME'S UP! expired state renders cleanly
        snap["phone_started_at"] = time.monotonic() - 31.0
        w.set_game_state(snap)
        f_exp = w.frame(0.3)
        assert f_exp.shape == (size[1], size[0], 4)

        # Won grand-prize banner (clean star glyph, no emoji tofu)
        snap["phase"] = "won"
        snap["winnings"] = 1_000_000
        w.set_game_state(snap)
        f_won = w.frame(0.4)
        assert f_won.shape == (size[1], size[0], 4)

    # Verify _fit_wrapped_lines + _fit_single_line fit all 60 built-in questions & 240 answers on 720x1280 portrait
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (720, 1280), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for q in millionaire.BUILTIN_QUESTIONS:
        font, lines, _px = millionaire._fit_wrapped_lines(draw, q.question, 31, 580, max_lines=3, min_px=12)
        assert 1 <= len(lines) <= 3
        for ln in lines:
            bb = draw.textbbox((0, 0), ln, font=font)
            assert (bb[2] - bb[0]) <= 580
        for choice in q.choices:
            af, fitted, ab = millionaire._fit_single_line(draw, choice, 28, 520, min_px=10)
            assert (ab[2] - ab[0]) <= 520


def test_millionaire_click_passthrough_and_pack_dialog_persistence(tmp_path, monkeypatch):
    """P1-2 & P1-7c regression: clicks pass through Millionaire overlay to cameras, and pack edits persist."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from anycam import config
    from anycam.gui_many import ManyCamWindow
    from anycam.ui.millionaire_panel import MillionairePackDialog

    _app = QApplication.instance() or QApplication([])
    proj = Project()
    cam = Layer("cam1", "test", "Host Cam", box=(0.0, 0.0, 1.0, 1.0), z=1)
    win = ManyCamWindow(project=proj)
    win.scene.add_layer(cam)
    try:
        win.preview.resize(640, 360)
        win.preview.canvas_size = (1280, 720)
        win.preview.set_image(QImage(1280, 720, QImage.Format.Format_RGBA8888))
        win.millionaire_start_game()
        mlayer = win._find_millionaire_layer()
        assert mlayer is not None and mlayer.z > cam.z
        # Clicking center of preview selects Host Cam, NOT the full-canvas Millionaire overlay!
        hit = win.preview.layer_at(QPointF(320, 180))
        assert hit is not None and hit.id == cam.id

        # Pack dialog auto-commits edits on row switch and auto-saves custom JSON on accept
        monkeypatch.setattr(config, "config_dir", lambda: tmp_path)
        dlg = MillionairePackDialog(list(millionaire.BUILTIN_QUESTIONS[:3]), parent=win)
        dlg.q_edit.setText("Edited Question One?")
        dlg.q_list.setCurrentRow(1)  # Switching rows must NOT lose row 0 edit!
        assert dlg._questions[0].question == "Edited Question One?"
        dlg._accept_pack()
        assert dlg.saved_path
        assert (tmp_path / "millionaire-pack.json").is_file()
        reloaded = millionaire.load_question_pack(dlg.saved_path)
        assert reloaded[0].question == "Edited Question One?"
    finally:
        win.shutdown()
        win.close()
