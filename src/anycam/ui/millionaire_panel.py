"""'Who Wants to Be a Millionaire' Host Control Deck (SFX -> Quiz Show) and Question Pack Editor."""
from __future__ import annotations

from pathlib import Path
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import config, millionaire
from ..model import Layer, new_id


class MillionairePackDialog(QDialog):
    """Create, edit, import, and export custom trivia question packs (.json)."""

    def __init__(
        self,
        questions: list[millionaire.QuizQuestion],
        parent: QWidget | None = None,
        *,
        saved_path: str = "",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Millionaire Custom Question Pack")
        self.setMinimumSize(640, 480)
        self._questions: list[millionaire.QuizQuestion] = list(questions)
        self.saved_path: str = str(saved_path or "")
        self._syncing = False
        self._current_row = -1
        self._dirty = False

        root = QVBoxLayout(self)
        root.setSpacing(8)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)
        add_btn = QPushButton("+ Add Question")
        add_btn.clicked.connect(self._add_question)
        del_btn = QPushButton("Delete Selected")
        del_btn.clicked.connect(self._delete_selected)
        imp_btn = QPushButton("Import JSON…")
        imp_btn.clicked.connect(self._import_json)
        exp_btn = QPushButton("Export JSON…")
        exp_btn.clicked.connect(self._export_json)
        reset_btn = QPushButton("Restore 60 Built-In")
        reset_btn.clicked.connect(self._restore_builtin)
        for btn in (add_btn, del_btn, imp_btn, exp_btn, reset_btn):
            top_bar.addWidget(btn)
        root.addLayout(top_bar)

        split = QHBoxLayout()
        split.setSpacing(10)

        self.q_list = QListWidget()
        self.q_list.currentRowChanged.connect(self._load_selected)
        split.addWidget(self.q_list, 2)

        editor_box = QFrame()
        editor_box.setObjectName("panel")
        form = QFormLayout(editor_box)
        form.setSpacing(8)

        self.q_edit = QLineEdit()
        self.q_edit.setPlaceholderText("Enter trivia question…")
        form.addRow("Question", self.q_edit)

        self.choice_edits: list[QLineEdit] = []
        for letter in millionaire.LETTERS:
            ed = QLineEdit()
            ed.setPlaceholderText(f"Answer {letter}")
            self.choice_edits.append(ed)
            form.addRow(f"Option {letter}", ed)

        self.correct_combo = QComboBox()
        for idx, letter in enumerate(millionaire.LETTERS):
            self.correct_combo.addItem(f"Option {letter}", idx)
        form.addRow("Correct Answer", self.correct_combo)

        self.diff_combo = QComboBox()
        for diff, lbl in (("easy", "Easy (Q1–Q5)"), ("medium", "Medium (Q6–Q10)"), ("hard", "Hard (Q11–Q15)")):
            self.diff_combo.addItem(lbl, diff)
        form.addRow("Difficulty", self.diff_combo)

        self.cat_edit = QLineEdit("General")
        self.cat_edit.setMaxLength(32)
        form.addRow("Category", self.cat_edit)

        save_row_btn = QPushButton("Update Question")
        save_row_btn.clicked.connect(self._commit_current)
        form.addRow("", save_row_btn)

        split.addWidget(editor_box, 3)
        root.addLayout(split, 1)

        self.pack_status = QLabel(f"{len(self._questions)} questions loaded")
        self.pack_status.setObjectName("muted")
        root.addWidget(self.pack_status)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("Use This Pack")
        buttons.accepted.connect(self._accept_pack)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._refresh_list(select=0)

    def _refresh_list(self, select: int = 0) -> None:
        self._syncing = True
        try:
            self.q_list.clear()
            for idx, q in enumerate(self._questions):
                tag = q.difficulty[0].upper()
                self.q_list.addItem(f"{idx + 1}. [{tag}] {q.question[:48]}")
            self.pack_status.setText(f"{len(self._questions)} questions in pack")
            if self._questions:
                row = max(0, min(select, len(self._questions) - 1))
                self.q_list.setCurrentRow(row)
                self._current_row = -1
        finally:
            self._syncing = False
        self._load_selected(self.q_list.currentRow())

    def _save_row_in_memory(self, row: int) -> None:
        if not (0 <= row < len(self._questions)):
            return
        q_text = self.q_edit.text().strip() or "New trivia question?"
        choices = tuple(ed.text().strip() or f"Option {i + 1}" for i, ed in enumerate(self.choice_edits))
        updated = millionaire.QuizQuestion(
            question=q_text,
            choices=choices,  # type: ignore[arg-type]
            correct=int(self.correct_combo.currentData() or 0),
            difficulty=str(self.diff_combo.currentData() or "easy"),
            category=self.cat_edit.text().strip() or "General",
        )
        if updated != self._questions[row]:
            self._questions[row] = updated
            self._dirty = True
            item = self.q_list.item(row)
            if item is not None:
                tag = updated.difficulty[0].upper()
                item.setText(f"{row + 1}. [{tag}] {updated.question[:48]}")

    def _load_selected(self, row: int) -> None:
        if self._syncing:
            return
        if self._current_row >= 0 and self._current_row != row:
            self._save_row_in_memory(self._current_row)
        if not (0 <= row < len(self._questions)):
            self._current_row = -1
            return
        self._current_row = row
        q = self._questions[row]
        self.q_edit.setText(q.question)
        for i, ed in enumerate(self.choice_edits):
            ed.setText(q.choices[i])
        self.correct_combo.setCurrentIndex(max(0, min(3, q.correct)))
        d_idx = self.diff_combo.findData(q.difficulty)
        if d_idx >= 0:
            self.diff_combo.setCurrentIndex(d_idx)
        self.cat_edit.setText(q.category)

    def _commit_current(self) -> None:
        row = self._current_row if 0 <= self._current_row < len(self._questions) else self.q_list.currentRow()
        if not (0 <= row < len(self._questions)):
            return
        self._save_row_in_memory(row)
        self._refresh_list(select=row)

    def _add_question(self) -> None:
        if self._current_row >= 0:
            self._save_row_in_memory(self._current_row)
        self._questions.append(millionaire.QuizQuestion(
            question="New trivia question?",
            choices=("Choice A", "Choice B", "Choice C", "Choice D"),
            correct=0,
            difficulty="easy",
            category="Custom",
        ))
        self._dirty = True
        self._refresh_list(select=len(self._questions) - 1)

    def _delete_selected(self) -> None:
        if self._current_row >= 0:
            self._save_row_in_memory(self._current_row)
        row = self.q_list.currentRow()
        if 0 <= row < len(self._questions) and len(self._questions) > 1:
            del self._questions[row]
            self._current_row = -1
            self._dirty = True
            self._refresh_list(select=min(row, len(self._questions) - 1))

    def _import_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Trivia Question Pack", "", "JSON (*.json)")
        if not path:
            return
        try:
            loaded = millionaire.load_question_pack(path)
            self._questions = loaded
            self.saved_path = path
            self._dirty = False
            self._refresh_list(select=0)
            self.pack_status.setText(f"Imported {len(loaded)} questions from {Path(path).name}")
        except Exception as exc:  # noqa: BLE001
            self.pack_status.setText(f"Import failed: {exc}")

    def _export_json(self) -> None:
        self._commit_current()
        path, _ = QFileDialog.getSaveFileName(self, "Export Trivia Question Pack", "millionaire-pack.json", "JSON (*.json)")
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        try:
            millionaire.save_question_pack(path, self._questions)
            self.saved_path = path
            self._dirty = False
            self.pack_status.setText(f"Exported {len(self._questions)} questions to {Path(path).name}")
        except OSError as exc:
            self.pack_status.setText(f"Export failed: {exc}")

    def _restore_builtin(self) -> None:
        self._questions = list(millionaire.BUILTIN_QUESTIONS)
        self.saved_path = ""
        self._dirty = False
        self._refresh_list(select=0)

    def _accept_pack(self) -> None:
        self._commit_current()
        is_builtin = list(self._questions) == list(millionaire.BUILTIN_QUESTIONS)
        if not is_builtin and (self._dirty or not self.saved_path):
            target = Path(self.saved_path) if self.saved_path else (config.config_dir() / "millionaire-pack.json")
            try:
                millionaire.save_question_pack(target, self._questions)
                self.saved_path = str(target)
                self._dirty = False
            except OSError:
                pass
        elif is_builtin:
            self.saved_path = ""
        self.accept()

    def questions(self) -> list[millionaire.QuizQuestion]:
        return list(self._questions)


class MillionairePanelMixin:
    """Host Control Deck for 'Who Wants to Be a Millionaire' inside SFX -> Quiz Show."""

    def _ensure_millionaire_game(self) -> millionaire.MillionaireGame:
        game = getattr(self, "_millionaire_game", None)
        if game is None:
            mcfg = self.project.millionaire
            bank = None
            if mcfg.custom_pack_path and Path(mcfg.custom_pack_path).is_file():
                try:
                    bank = millionaire.load_question_pack(mcfg.custom_pack_path)
                except Exception:  # noqa: BLE001
                    bank = None
            game = millionaire.MillionaireGame(bank, currency=mcfg.currency)
            game.show_ladder = bool(mcfg.show_ladder)
            self._millionaire_game = game
        return game

    def _millionaire_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(2, 4, 2, 6)
        lay.setSpacing(7)

        self._mq_ui_syncing = False
        self._ensure_millionaire_game()

        # ---- 1. Show Control Header Card -----------------------------------
        hdr_card = QFrame()
        hdr_card.setObjectName("panel")
        hlay = QVBoxLayout(hdr_card)
        hlay.setContentsMargins(10, 8, 10, 8)
        hlay.setSpacing(6)

        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(6)
        title = QLabel("Millionaire Show")
        title.setObjectName("sectionTitle")
        row1.addWidget(title)
        row1.addStretch(1)

        self.mq_start_btn = QPushButton("▶ New Game")
        self.mq_start_btn.setObjectName("primary")
        self.mq_start_btn.setToolTip("Start a fresh 15-question game and show TV overlay on canvas")
        self.mq_start_btn.clicked.connect(self.millionaire_start_game)
        row1.addWidget(self.mq_start_btn)
        hlay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(6)
        self.mq_overlay_btn = QPushButton("📺 Show Overlay")
        self.mq_overlay_btn.setCheckable(True)
        self.mq_overlay_btn.setToolTip("Show or hide the TV game show graphics on the canvas")
        self.mq_overlay_btn.clicked.connect(self._mq_toggle_overlay)
        row2.addWidget(self.mq_overlay_btn, 1)

        self.mq_ladder_btn = QPushButton("Ladder")
        self.mq_ladder_btn.setCheckable(True)
        self.mq_ladder_btn.setToolTip("Show or hide the 15-tier money ladder")
        self.mq_ladder_btn.clicked.connect(self._mq_toggle_ladder)
        row2.addWidget(self.mq_ladder_btn)
        hlay.addLayout(row2)

        self.mq_status_label = QLabel("Ready — click New Game to go on air!")
        self.mq_status_label.setObjectName("muted")
        self.mq_status_label.setWordWrap(True)
        hlay.addWidget(self.mq_status_label)
        lay.addWidget(hdr_card)

        # ---- 2. Active Question & A/B/C/D Host Deck ------------------------
        q_card = QFrame()
        q_card.setObjectName("panel")
        qlay = QVBoxLayout(q_card)
        qlay.setContentsMargins(10, 8, 10, 8)
        qlay.setSpacing(6)

        self.mq_tier_label = QLabel("IDLE · $0")
        self.mq_tier_label.setObjectName("accent")
        qlay.addWidget(self.mq_tier_label)

        self.mq_question_label = QLabel("Click 'New Game' to load Question 1.")
        self.mq_question_label.setWordWrap(True)
        qlay.addWidget(self.mq_question_label)

        ans_grid = QGridLayout()
        ans_grid.setContentsMargins(0, 0, 0, 0)
        ans_grid.setSpacing(5)
        self.mq_answer_btns: list[QPushButton] = []
        for idx, letter in enumerate(millionaire.LETTERS):
            btn = QPushButton(f"{letter}: —")
            btn.setMinimumHeight(38)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, i=idx: self.millionaire_select_answer(i))
            self.mq_answer_btns.append(btn)
            r, c = divmod(idx, 2)
            ans_grid.addWidget(btn, r, c)
        qlay.addLayout(ans_grid)

        flow_row = QHBoxLayout()
        flow_row.setContentsMargins(0, 0, 0, 0)
        flow_row.setSpacing(6)
        self.mq_reveal_btn = QPushButton("Reveal Answer")
        self.mq_reveal_btn.setToolTip("Reveal whether the locked-in Final Answer is right or wrong")
        self.mq_reveal_btn.clicked.connect(self.millionaire_reveal_answer)
        flow_row.addWidget(self.mq_reveal_btn, 1)

        self.mq_next_btn = QPushButton("Next Question →")
        self.mq_next_btn.clicked.connect(self.millionaire_next_question)
        flow_row.addWidget(self.mq_next_btn, 1)

        self.mq_walk_btn = QPushButton("Walk Away")
        self.mq_walk_btn.setToolTip("End the game and lock in current winnings")
        self.mq_walk_btn.clicked.connect(self.millionaire_walk_away)
        flow_row.addWidget(self.mq_walk_btn)
        qlay.addLayout(flow_row)
        lay.addWidget(q_card)

        # ---- 3. Classic Lifelines Card -------------------------------------
        lf_card = QFrame()
        lf_card.setObjectName("panel")
        lflay = QVBoxLayout(lf_card)
        lflay.setContentsMargins(10, 8, 10, 8)
        lflay.setSpacing(6)
        lf_title = QLabel("Lifelines")
        lf_title.setObjectName("sectionTitle")
        lflay.addWidget(lf_title)

        lf_row = QHBoxLayout()
        lf_row.setContentsMargins(0, 0, 0, 0)
        lf_row.setSpacing(6)
        self.mq_5050_btn = QPushButton("50:50")
        self.mq_5050_btn.setToolTip("Eliminate two wrong answers")
        self.mq_5050_btn.clicked.connect(self.millionaire_use_5050)
        self.mq_aud_btn = QPushButton("👥 Audience")
        self.mq_aud_btn.setToolTip("Display animated Ask the Audience poll chart")
        self.mq_aud_btn.clicked.connect(self.millionaire_use_audience)
        self.mq_phone_btn = QPushButton("📞 Phone 30s")
        self.mq_phone_btn.setToolTip("Start 30-second Phone a Friend countdown on screen")
        self.mq_phone_btn.clicked.connect(self.millionaire_use_phone)
        for btn in (self.mq_5050_btn, self.mq_aud_btn, self.mq_phone_btn):
            lf_row.addWidget(btn, 1)
        lflay.addLayout(lf_row)
        lay.addWidget(lf_card)

        # ---- 4. Show Settings & Custom Question Pack Card ------------------
        cfg_card = QFrame()
        cfg_card.setObjectName("panel")
        clay = QVBoxLayout(cfg_card)
        clay.setContentsMargins(10, 8, 10, 8)
        clay.setSpacing(6)

        opt_row = QHBoxLayout()
        opt_row.setContentsMargins(0, 0, 0, 0)
        opt_row.setSpacing(8)
        self.mq_sfx_check = QCheckBox("Sound & FX cues")
        self.mq_sfx_check.toggled.connect(self._mq_opts_changed)
        opt_row.addWidget(self.mq_sfx_check)

        self.mq_spoiler_check = QCheckBox("Hide host answer")
        self.mq_spoiler_check.setToolTip("Hide the ✓ correct-answer marker in the host deck for solo play")
        self.mq_spoiler_check.toggled.connect(self._mq_opts_changed)
        opt_row.addWidget(self.mq_spoiler_check)
        opt_row.addStretch(1)
        clay.addLayout(opt_row)

        pack_row = QHBoxLayout()
        pack_row.setContentsMargins(0, 0, 0, 0)
        pack_row.setSpacing(6)
        pack_row.addWidget(QLabel("Currency"))
        self.mq_currency_combo = QComboBox()
        for cur in millionaire.CURRENCIES:
            self.mq_currency_combo.addItem(cur, cur)
        self.mq_currency_combo.currentIndexChanged.connect(self._mq_opts_changed)
        pack_row.addWidget(self.mq_currency_combo)

        self.mq_pack_btn = QPushButton("Custom Questions…")
        self.mq_pack_btn.clicked.connect(self._mq_open_pack_editor)
        pack_row.addWidget(self.mq_pack_btn, 1)
        clay.addLayout(pack_row)
        lay.addWidget(cfg_card)

        lay.addStretch(1)
        scroll.setWidget(host)
        self._sync_millionaire_ui()
        return scroll

    # ------------------------------------------------------------ UI syncing
    def _find_millionaire_layer(self) -> Layer | None:
        for layer in self.scene.layers:
            if layer.kind == "millionaire":
                return layer
        return None

    def ensure_millionaire_layer(self, *, visible: bool = True) -> Layer:
        existing = self._find_millionaire_layer()
        game = self._ensure_millionaire_game()
        mcfg = self.project.millionaire
        snap = game.snapshot()
        if existing is not None:
            dirty = False
            if visible:
                top_z = max((l.z for l in self.scene.layers if l.id != existing.id), default=0)
                if existing.z <= top_z:
                    existing.z = top_z + 1
                    dirty = True
                    if self.engine is not None and hasattr(self.engine, "refresh_layer_order"):
                        self.engine.refresh_layer_order()
            if existing.visible != visible:
                existing.visible = visible
                dirty = True
                if self.engine is not None and hasattr(self.engine, "set_layer_visible"):
                    self.engine.set_layer_visible(existing.id, visible)
            if dirty:
                self._refresh_layers()
                self._mark_dirty()
            if self.engine is not None and hasattr(self.engine, "push_millionaire_state"):
                self.engine.push_millionaire_state(snap)
            return existing
        z = max((l.z for l in self.scene.layers), default=0) + 1
        layer = Layer(
            id=new_id("layer"),
            kind="millionaire",
            name="Millionaire Show",
            source="millionaire",
            box=(0.0, 0.0, 1.0, 1.0),
            z=z,
            visible=visible,
            widget_data={
                "currency": mcfg.currency,
                "show_ladder": bool(mcfg.show_ladder),
            },
        )
        self.scene.add_layer(layer)
        if self.engine is not None and hasattr(self.engine, "add_layer"):
            self.engine.add_layer(layer)
            if hasattr(self.engine, "push_millionaire_state"):
                self.engine.push_millionaire_state(snap)
        self._refresh_layers()
        self._mark_dirty()
        return layer

    def _push_millionaire_live(self) -> None:
        game = self._ensure_millionaire_game()
        snap = game.snapshot()
        eng = getattr(self, "engine", None)
        if eng is not None and not getattr(eng, "_stopped", False) and hasattr(eng, "push_millionaire_state"):
            eng.push_millionaire_state(snap)
        self._sync_millionaire_ui()

    def _fire_millionaire_cue(self, kind: str) -> None:
        if not self.project.millionaire.sound_fx:
            return
        eng = getattr(self, "engine", None)
        live = eng is not None and not getattr(eng, "_stopped", False)
        sb_player = getattr(eng, "soundboard_player", None) if live else None
        if sb_player is None and hasattr(self, "_ensure_standalone_sb_player"):
            sb_player = self._ensure_standalone_sb_player()

        sound_map = {
            "lock": ("drama_sting", 0.85),
            "correct": ("studio_ding", 0.90),
            "milestone": ("level_up", 0.95),
            "milestone_big": ("applause", 0.95),
            "won": ("victory", 1.0),
            "wrong": ("sad_trombone", 0.95),
            "lifeline": ("laser_zap", 0.80),
            "phone_timeout": ("buzzer", 0.90),
        }
        entry = sound_map.get(kind)
        if entry is not None and sb_player is not None and hasattr(sb_player, "trigger_builtin"):
            sb_player.trigger_builtin(entry[0], volume=entry[1])

        if not live or not self.project.soundboard.reactions_enabled or not hasattr(eng, "trigger_reaction"):
            return
        # Clean quiz-specific visual celebrations (no off-theme Soundboard badges!)
        if kind == "milestone":
            eng.trigger_reaction(kind="preset", preset="confetti", duration=2.6, color="#facc15")
        elif kind == "milestone_big":
            eng.trigger_reaction(kind="preset", preset="fireworks", duration=3.0, color="#38bdf8", flash=True)
        elif kind == "won":
            eng.trigger_reaction(kind="preset", preset="fireworks", duration=4.5, color="#facc15", flash=True)
        elif kind == "wrong":
            eng.trigger_reaction(kind="screen-flash", duration=0.85, color="#ef4444", flash=True)

    def _poll_millionaire_ui(self) -> None:
        """Update live Phone-a-Friend countdown in the Host Deck and play expiry buzzer."""
        game = getattr(self, "_millionaire_game", None)
        if game is None or game.phone_started_at <= 0.0 or game.phase not in ("question", "locked"):
            return
        now = time.monotonic()
        if now - getattr(self, "_mq_last_poll_at", 0.0) < 0.25:
            return
        self._mq_last_poll_at = now
        rem = game.phone_duration_s - (now - game.phone_started_at)
        if rem > 0.0:
            if hasattr(self, "mq_status_label"):
                self.mq_status_label.setText(f"📞 Phone a Friend — {int(rem) + 1}s remaining")
        elif not getattr(self, "_mq_phone_expired_fired", False):
            self._mq_phone_expired_fired = True
            self._fire_millionaire_cue("phone_timeout")
            if hasattr(self, "mq_status_label"):
                self.mq_status_label.setText("📞 Phone a Friend — TIME'S UP!")

    def _sync_millionaire_ui(self) -> None:
        if not hasattr(self, "mq_start_btn"):
            return
        mcfg = self.project.millionaire
        game = self._ensure_millionaire_game()
        game.currency = mcfg.currency
        game.show_ladder = bool(mcfg.show_ladder)
        st = game.snapshot()

        self._mq_ui_syncing = True
        try:
            mlayer = self._find_millionaire_layer()
            shown = mlayer is not None and bool(mlayer.visible)
            self.mq_overlay_btn.setChecked(shown)
            self.mq_overlay_btn.setText("📺 Overlay Live" if shown else "📺 Show Overlay")
            self.mq_ladder_btn.setChecked(bool(mcfg.show_ladder))
            self.mq_sfx_check.setChecked(bool(mcfg.sound_fx))
            self.mq_spoiler_check.setChecked(bool(mcfg.hide_spoiler))
            c_idx = self.mq_currency_combo.findData(mcfg.currency)
            if c_idx >= 0:
                self.mq_currency_combo.setCurrentIndex(c_idx)

            phase = st["phase"]
            cur = st["currency"]
            idx = st["index"]
            prize = millionaire.PRIZE_TIERS[min(idx, len(millionaire.PRIZE_TIERS) - 1)]
            win_str = millionaire.format_prize(st["winnings"], cur)
            if phase == "idle":
                self.mq_tier_label.setText(f"IDLE · {millionaire.format_prize(0, cur)}")
                self.mq_question_label.setText("Click 'New Game' to load Question 1.")
                self.mq_status_label.setText(f"{len(game.bank)} questions ready in bank")
            else:
                self.mq_tier_label.setText(
                    f"Q{idx + 1}/{st['total']} · {millionaire.format_prize(prize, cur)}  (Won: {win_str})"
                )
                self.mq_question_label.setText(st["question"])
                if phase == "question":
                    self.mq_status_label.setText("Select A / B / C / D to lock Final Answer")
                elif phase == "locked":
                    let = millionaire.LETTERS[st["locked_choice"]]
                    self.mq_status_label.setText(f"Final Answer locked: {let} — click Reveal Answer!")
                elif phase == "correct":
                    self.mq_status_label.setText(f"Correct! Click Next Question for Q{idx + 2}.")
                elif phase == "won":
                    self.mq_status_label.setText(f"🎉 MILLIONAIRE! Grand prize won: {win_str}!")
                elif phase == "walked":
                    self.mq_status_label.setText(f"Walked away with {win_str}!")
                elif phase == "wrong":
                    self.mq_status_label.setText(f"Wrong answer — take-home prize: {win_str}")

            elim = set(st["eliminated"])
            choices = st["choices"]
            correct = st["correct"]
            locked = st["locked_choice"]
            can_pick = phase in ("question", "locked")
            for i, btn in enumerate(self.mq_answer_btns):
                letter = millionaire.LETTERS[i]
                if phase == "idle" or i in elim:
                    btn.setText(f"{letter}: —")
                    btn.setToolTip("")
                    btn.setEnabled(False)
                    btn.setStyleSheet("")
                    continue
                marker = " ✓" if (not mcfg.hide_spoiler and i == correct) else ""
                full_ans = choices[i]
                btn.setText(f"{letter}: {full_ans[:24]}{marker}")
                btn.setToolTip(f"{letter}: {full_ans}{marker}")
                btn.setEnabled(can_pick)
                if phase == "locked" and locked == i:
                    btn.setStyleSheet("background: #d97706; color: #0f172a; font-weight: 700;")
                elif phase in ("correct", "won", "wrong") and i == correct:
                    btn.setStyleSheet("background: #16a34a; color: #ffffff; font-weight: 700;")
                elif phase == "wrong" and locked == i:
                    btn.setStyleSheet("background: #dc2626; color: #ffffff; font-weight: 700;")
                else:
                    btn.setStyleSheet("")

            self.mq_reveal_btn.setEnabled(phase == "locked")
            self.mq_next_btn.setEnabled(phase == "correct")
            self.mq_walk_btn.setEnabled(phase in ("question", "locked", "correct"))
            self.mq_5050_btn.setEnabled(can_pick and bool(st["lifeline_5050"]))
            self.mq_aud_btn.setEnabled(can_pick and bool(st["lifeline_audience"]))
            self.mq_phone_btn.setEnabled(can_pick and bool(st["lifeline_phone"]))
        finally:
            self._mq_ui_syncing = False

    # ----------------------------------------------------------- game actions
    def millionaire_start_game(self) -> None:
        game = self._ensure_millionaire_game()
        game.currency = self.project.millionaire.currency
        game.show_ladder = bool(self.project.millionaire.show_ladder)
        game.start_game()
        self.ensure_millionaire_layer(visible=True)
        self._push_millionaire_live()

    def millionaire_select_answer(self, choice_idx: int) -> bool:
        game = self._ensure_millionaire_game()
        ok = game.select_answer(choice_idx)
        if ok:
            self._fire_millionaire_cue("lock")
            self._push_millionaire_live()
        return ok

    def millionaire_reveal_answer(self) -> str:
        game = self._ensure_millionaire_game()
        outcome = game.reveal_answer()
        if outcome == "won":
            self._fire_millionaire_cue("won")
        elif outcome == "correct":
            if game.index == 9:
                self._fire_millionaire_cue("milestone_big")
            elif game.index == 4:
                self._fire_millionaire_cue("milestone")
            else:
                self._fire_millionaire_cue("correct")
        elif outcome == "wrong":
            self._fire_millionaire_cue("wrong")
        if outcome:
            self._push_millionaire_live()
        return outcome

    def millionaire_next_question(self) -> bool:
        game = self._ensure_millionaire_game()
        ok = game.next_question()
        if ok:
            self._push_millionaire_live()
        return ok

    def millionaire_walk_away(self) -> int:
        game = self._ensure_millionaire_game()
        amt = game.walk_away()
        self._fire_millionaire_cue("milestone_big" if amt >= 1_000 else "correct")
        self._push_millionaire_live()
        return amt

    def millionaire_use_5050(self) -> bool:
        game = self._ensure_millionaire_game()
        res = game.use_5050()
        if res is not None:
            self._fire_millionaire_cue("lifeline")
            self._push_millionaire_live()
            return True
        return False

    def millionaire_use_audience(self) -> bool:
        game = self._ensure_millionaire_game()
        res = game.use_audience()
        if res is not None:
            self._fire_millionaire_cue("lifeline")
            self._push_millionaire_live()
            return True
        return False

    def millionaire_use_phone(self) -> bool:
        game = self._ensure_millionaire_game()
        ok = game.use_phone(duration_s=30.0)
        if ok:
            self._mq_phone_expired_fired = False
            self._fire_millionaire_cue("lifeline")
            self._push_millionaire_live()
        return ok

    def _mq_toggle_overlay(self, checked: bool) -> None:
        if self._mq_ui_syncing:
            return
        self.ensure_millionaire_layer(visible=bool(checked))
        self._push_millionaire_live()

    def _mq_toggle_ladder(self, checked: bool) -> None:
        if self._mq_ui_syncing:
            return
        self.project.millionaire.show_ladder = bool(checked)
        self._ensure_millionaire_game().show_ladder = bool(checked)
        self._push_millionaire_live()
        self._mark_dirty()

    def _mq_opts_changed(self) -> None:
        if self._mq_ui_syncing:
            return
        mcfg = self.project.millionaire
        mcfg.sound_fx = bool(self.mq_sfx_check.isChecked())
        mcfg.hide_spoiler = bool(self.mq_spoiler_check.isChecked())
        mcfg.currency = str(self.mq_currency_combo.currentData() or "$")
        self._ensure_millionaire_game().currency = mcfg.currency
        self._push_millionaire_live()
        self._mark_dirty()

    def _mq_open_pack_editor(self) -> None:
        game = self._ensure_millionaire_game()
        dlg = MillionairePackDialog(
            game.bank,
            parent=self,
            saved_path=self.project.millionaire.custom_pack_path,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        game.set_bank(dlg.questions())
        self.project.millionaire.custom_pack_path = dlg.saved_path
        self._sync_millionaire_ui()
        self._mark_dirty()
