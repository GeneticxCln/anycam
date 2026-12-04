"""Studio Karaoke Mode UI subtab (Music -> Karaoke) and Tap-to-Sync Lyric Editor."""
from __future__ import annotations

from pathlib import Path
import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import karaoke, voice_changer
from ..model import Layer, new_id

_STRIP_LRC_TS = re.compile(r"^\s*(?:\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]\s*)+")


class LyricSyncDialog(QDialog):
    """Edit lyrics and live-stamp ``[mm:ss.xx]`` timestamps while music plays."""

    def __init__(
        self,
        *,
        initial_text: str = "",
        default_save_path: str = "",
        position_getter=None,
        play_pause_cb=None,
        restart_cb=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Karaoke Lyric Editor & Tap-to-Sync")
        self.setMinimumSize(540, 450)
        self._pos_getter = position_getter
        self._play_pause_cb = play_pause_cb
        self._restart_cb = restart_cb
        self._default_save_path = default_save_path
        self._sync_line = 0
        self.saved_path: str = ""

        root = QVBoxLayout(self)
        root.setSpacing(8)

        hint = QLabel(
            "Paste plain lyrics or edit .lrc timestamps below. While a song plays, click "
            "'Stamp Line' (or press Ctrl+Space) to stamp the current playback time on each line."
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        root.addWidget(hint)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.stamp_btn = QPushButton("⏱ Stamp Next Line")
        self.stamp_btn.setToolTip("Stamp the current music playback position onto the next line (Ctrl+Space)")
        self.stamp_btn.clicked.connect(self.stamp_next_line)
        bar.addWidget(self.stamp_btn)

        if callable(self._play_pause_cb):
            self.play_btn = QPushButton("⏯ Play/Pause")
            self.play_btn.setToolTip("Play or pause the music track while Tap-Syncing")
            self.play_btn.clicked.connect(lambda: self._play_pause_cb())
            bar.addWidget(self.play_btn)
        if callable(self._restart_cb):
            self.restart_btn = QPushButton("↺ 0:00")
            self.restart_btn.setToolTip("Restart song from 0:00 and reset Tap-Sync cursor to line 1")
            self.restart_btn.clicked.connect(self._restart_sync)
            bar.addWidget(self.restart_btn)

        clear_ts_btn = QPushButton("Strip Timestamps")
        clear_ts_btn.clicked.connect(self._strip_timestamps)
        bar.addWidget(clear_ts_btn)

        bar.addStretch(1)
        save_lrc_btn = QPushButton("Save .lrc File…")
        save_lrc_btn.clicked.connect(self._save_lrc_file)
        bar.addWidget(save_lrc_btn)
        root.addLayout(bar)

        self._stamp_shortcut = QShortcut(QKeySequence("Ctrl+Space"), self)
        self._stamp_shortcut.activated.connect(self.stamp_next_line)

        self.editor = QPlainTextEdit(initial_text)
        self.editor.setPlaceholderText(
            "[00:02.50] First lyric line\n"
            "[00:06.00] Second lyric line\n"
            "Or paste untimed lyrics and click 'Stamp Next Line' while the track plays!"
        )
        root.addWidget(self.editor, 1)

        self.sync_status = QLabel("Ready")
        self.sync_status.setObjectName("muted")
        root.addWidget(self.sync_status)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("Apply Live")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _current_pos(self) -> float:
        if callable(self._pos_getter):
            try:
                return max(0.0, float(self._pos_getter()))
            except Exception:  # noqa: BLE001
                return 0.0
        return 0.0

    def _restart_sync(self) -> None:
        self._sync_line = 0
        if callable(self._restart_cb):
            try:
                self._restart_cb()
            except Exception:  # noqa: BLE001
                pass
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.editor.setTextCursor(cursor)
        self.editor.ensureCursorVisible()
        self.sync_status.setText("Restarted at 00:00.00 — ready to Tap-Sync from line 1")

    def stamp_next_line(self) -> int:
        """Stamp ``[mm:ss.xx]`` onto the next non-empty line in place (preserving scroll)."""
        doc = self.editor.document()
        total_blocks = doc.blockCount()
        if total_blocks <= 0:
            return -1
        pos = self._current_pos()
        ts_str = karaoke.format_lrc_timestamp(pos)
        tag = f"{ts_str} "
        idx = self._sync_line
        while idx < total_blocks:
            txt = doc.findBlockByNumber(idx).text().strip()
            if txt and not txt.startswith(("[ti:", "[ar:", "[offset:")):
                break
            idx += 1
        if idx >= total_blocks:
            self._sync_line = 0
            self.sync_status.setText("Reached end of lyrics — next stamp restarts at line 1")
            return -1
        block = doc.findBlockByNumber(idx)
        clean = _STRIP_LRC_TS.sub("", block.text()).strip()
        cursor = QTextCursor(block)
        cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
        # Preserve leading newline when block is not the first block
        if idx > 0 and cursor.selectedText().startswith("\u2029"):
            cursor.setPosition(block.position())
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(tag + clean)
        self._sync_line = idx + 1
        next_block = doc.findBlockByNumber(min(total_blocks - 1, idx + 1))
        if next_block.isValid():
            view_cursor = QTextCursor(next_block)
            self.editor.setTextCursor(view_cursor)
            self.editor.ensureCursorVisible()
        self.sync_status.setText(f"Stamped line {idx + 1} at {ts_str[1:-1]}")
        return idx

    def _strip_timestamps(self) -> None:
        lines = [_STRIP_LRC_TS.sub("", row) for row in self.editor.toPlainText().splitlines()]
        self.editor.setPlainText("\n".join(lines))
        self._sync_line = 0
        self.sync_status.setText("Stripped timestamps — ready to Tap-Sync from line 1")

    def _save_lrc_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Timed Karaoke Lyrics (.lrc)", self._default_save_path, "LRC Lyrics (*.lrc)"
        )
        if not path:
            return
        if not path.lower().endswith(".lrc"):
            path += ".lrc"
        try:
            Path(path).write_text(self.editor.toPlainText() + "\n", encoding="utf-8")
            self.saved_path = path
            self.sync_status.setText(f"Saved {Path(path).name}")
        except OSError as exc:
            self.sync_status.setText(f"Could not save: {exc}")

    def lyric_text(self) -> str:
        return self.editor.toPlainText()


class KaraokePanelMixin:
    """Studio Karaoke subtab inside the Music inspector tab."""

    def _music_karaoke_subtab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(2, 6, 2, 6)
        lay.setSpacing(8)

        self._karaoke_ui_syncing = False
        self._karaoke_demo_active = False
        self._karaoke_inline_track: karaoke.LyricTrack | None = None
        self._karaoke_auto_applied_vfx = False
        self._karaoke_last_track_path = ""

        # ---- 1. Master Karaoke Mode Card -----------------------------------
        master = QFrame()
        master.setObjectName("panel")
        mlay = QVBoxLayout(master)
        mlay.setContentsMargins(10, 8, 10, 8)
        mlay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)
        title = QLabel("Studio Karaoke")
        title.setObjectName("sectionTitle")
        hdr.addWidget(title)
        hdr.addStretch(1)

        self.karaoke_enable_btn = QPushButton("Off")
        self.karaoke_enable_btn.setCheckable(True)
        self.karaoke_enable_btn.setFixedWidth(84)
        self.karaoke_enable_btn.setToolTip("Enable or disable Karaoke Mode (Alt+Shift+K)")
        self.karaoke_enable_btn.clicked.connect(self._karaoke_enable_clicked)
        hdr.addWidget(self.karaoke_enable_btn)
        mlay.addLayout(hdr)

        self.karaoke_status_label = QLabel("Karaoke off · Alt+Shift+K to toggle")
        self.karaoke_status_label.setObjectName("muted")
        self.karaoke_status_label.setWordWrap(True)
        mlay.addWidget(self.karaoke_status_label)

        stage_row = QHBoxLayout()
        stage_row.setContentsMargins(0, 0, 0, 0)
        stage_row.setSpacing(6)
        self.karaoke_overlay_btn = QPushButton("🎤 Show Lyrics")
        self.karaoke_overlay_btn.setCheckable(True)
        self.karaoke_overlay_btn.setToolTip("Show or hide the synced Karaoke teleprompter overlay on the canvas")
        self.karaoke_overlay_btn.clicked.connect(self._karaoke_toggle_overlay)
        stage_row.addWidget(self.karaoke_overlay_btn, 1)

        self.karaoke_demo_btn = QPushButton("✨ Demo Sweep")
        self.karaoke_demo_btn.setCheckable(True)
        self.karaoke_demo_btn.setToolTip("Preview the live 30 fps glowing lyric sweep on the canvas")
        self.karaoke_demo_btn.clicked.connect(self._karaoke_toggle_demo)
        stage_row.addWidget(self.karaoke_demo_btn)
        mlay.addLayout(stage_row)
        lay.addWidget(master)

        # ---- 2. Backing Track DSP (Vocal Remover, Key Shift, Tempo) --------
        dsp = QFrame()
        dsp.setObjectName("panel")
        dlay = QVBoxLayout(dsp)
        dlay.setContentsMargins(10, 8, 10, 8)
        dlay.setSpacing(6)
        d_title = QLabel("Backing Track DSP")
        d_title.setObjectName("sectionTitle")
        dlay.addWidget(d_title)

        # Vocal Remover
        v_row = QHBoxLayout()
        v_row.setContentsMargins(0, 0, 0, 0)
        v_row.setSpacing(6)
        v_lbl = QLabel("Vocal Cut")
        v_lbl.setFixedWidth(70)
        self.karaoke_vocal_slider = QSlider(Qt.Orientation.Horizontal)
        self.karaoke_vocal_slider.setRange(0, 100)
        self.karaoke_vocal_slider.setToolTip("Remove centered lead vocals from the playing music track while keeping bass")
        self.karaoke_vocal_slider.valueChanged.connect(self._karaoke_dsp_changed)
        self.karaoke_vocal_label = QLabel("85%")
        self.karaoke_vocal_label.setObjectName("muted")
        self.karaoke_vocal_label.setFixedWidth(44)
        self.karaoke_vocal_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        v_row.addWidget(v_lbl)
        v_row.addWidget(self.karaoke_vocal_slider, 1)
        v_row.addWidget(self.karaoke_vocal_label)
        dlay.addLayout(v_row)

        # Key Shift (-6 .. +6 semitones)
        k_row = QHBoxLayout()
        k_row.setContentsMargins(0, 0, 0, 0)
        k_row.setSpacing(4)
        k_lbl = QLabel("Key")
        k_lbl.setFixedWidth(70)
        k_down = QPushButton("-1")
        k_down.setFixedWidth(30)
        k_down.clicked.connect(lambda: self._karaoke_step_key(-1))
        self.karaoke_key_slider = QSlider(Qt.Orientation.Horizontal)
        self.karaoke_key_slider.setRange(-6, 6)
        self.karaoke_key_slider.setToolTip("Transpose song key in semitones (-6 to +6)")
        self.karaoke_key_slider.valueChanged.connect(self._karaoke_dsp_changed)
        k_up = QPushButton("+1")
        k_up.setFixedWidth(30)
        k_up.clicked.connect(lambda: self._karaoke_step_key(1))
        self.karaoke_key_label = QLabel("0 st")
        self.karaoke_key_label.setObjectName("muted")
        self.karaoke_key_label.setFixedWidth(38)
        self.karaoke_key_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        k_row.addWidget(k_lbl)
        k_row.addWidget(k_down)
        k_row.addWidget(self.karaoke_key_slider, 1)
        k_row.addWidget(k_up)
        k_row.addWidget(self.karaoke_key_label)
        dlay.addLayout(k_row)

        # Tempo (75% .. 125%)
        t_row = QHBoxLayout()
        t_row.setContentsMargins(0, 0, 0, 0)
        t_row.setSpacing(6)
        t_lbl = QLabel("Tempo")
        t_lbl.setFixedWidth(70)
        self.karaoke_tempo_slider = QSlider(Qt.Orientation.Horizontal)
        self.karaoke_tempo_slider.setRange(75, 125)
        self.karaoke_tempo_slider.setToolTip("Adjust song speed (75% to 125%) without changing key")
        self.karaoke_tempo_slider.valueChanged.connect(self._karaoke_dsp_changed)
        self.karaoke_tempo_label = QLabel("100%")
        self.karaoke_tempo_label.setObjectName("muted")
        self.karaoke_tempo_label.setFixedWidth(44)
        self.karaoke_tempo_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        t_row.addWidget(t_lbl)
        t_row.addWidget(self.karaoke_tempo_slider, 1)
        t_row.addWidget(self.karaoke_tempo_label)
        dlay.addLayout(t_row)
        lay.addWidget(dsp)

        # ---- 3. Singer Microphone Vocal FX (reuses Voice Changer!) ---------
        vfx = QFrame()
        vfx.setObjectName("panel")
        vflay = QVBoxLayout(vfx)
        vflay.setContentsMargins(10, 8, 10, 8)
        vflay.setSpacing(6)
        vf_title = QLabel("Singer Mic Vocal FX")
        vf_title.setObjectName("sectionTitle")
        vflay.addWidget(vf_title)

        pills = QHBoxLayout()
        pills.setContentsMargins(0, 0, 0, 0)
        pills.setSpacing(4)
        self._karaoke_vfx_buttons: dict[str, QPushButton] = {}
        for key, label in (
            ("off", "Dry"),
            ("studio_vocal", "Studio"),
            ("karaoke_hall", "Karaoke Hall"),
            ("cathedral", "Cathedral"),
        ):
            btn = QPushButton(label)
            btn.setObjectName("pill")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self._karaoke_pick_vocal_fx(k))
            self._karaoke_vfx_buttons[key] = btn
            pills.addWidget(btn)
        vflay.addLayout(pills)

        self.karaoke_auto_vfx_check = QCheckBox("Auto-enable Karaoke Hall mic FX")
        self.karaoke_auto_vfx_check.toggled.connect(self._karaoke_auto_vfx_toggled)
        vflay.addWidget(self.karaoke_auto_vfx_check)
        lay.addWidget(vfx)

        # ---- 4. Synced Lyrics & Theme Card ---------------------------------
        lyr = QFrame()
        lyr.setObjectName("panel")
        llay = QVBoxLayout(lyr)
        llay.setContentsMargins(10, 8, 10, 8)
        llay.setSpacing(6)
        l_title = QLabel("Synced Lyrics (.lrc / .srt)")
        l_title.setObjectName("sectionTitle")
        llay.addWidget(l_title)

        theme_row = QHBoxLayout()
        theme_row.setContentsMargins(0, 0, 0, 0)
        theme_row.setSpacing(6)
        theme_row.addWidget(QLabel("Theme"))
        self.karaoke_theme_combo = QComboBox()
        for key, info in karaoke.KARAOKE_THEMES.items():
            self.karaoke_theme_combo.addItem(info["label"], key)
        self.karaoke_theme_combo.currentIndexChanged.connect(self._karaoke_lyrics_opts_changed)
        theme_row.addWidget(self.karaoke_theme_combo, 1)
        llay.addLayout(theme_row)

        off_row = QHBoxLayout()
        off_row.setContentsMargins(0, 0, 0, 0)
        off_row.setSpacing(6)
        off_lbl = QLabel("Sync Offset")
        off_lbl.setFixedWidth(74)
        self.karaoke_offset_slider = QSlider(Qt.Orientation.Horizontal)
        self.karaoke_offset_slider.setRange(-50, 50)
        self.karaoke_offset_slider.setToolTip("Nudge lyric timing earlier or later (-5.0s to +5.0s)")
        self.karaoke_offset_slider.valueChanged.connect(self._karaoke_lyrics_opts_changed)
        self.karaoke_offset_label = QLabel("0.0s")
        self.karaoke_offset_label.setObjectName("muted")
        self.karaoke_offset_label.setFixedWidth(44)
        self.karaoke_offset_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        off_row.addWidget(off_lbl)
        off_row.addWidget(self.karaoke_offset_slider, 1)
        off_row.addWidget(self.karaoke_offset_label)
        llay.addLayout(off_row)

        l_btns = QHBoxLayout()
        l_btns.setContentsMargins(0, 0, 0, 0)
        l_btns.setSpacing(6)
        load_btn = QPushButton("Load Lyrics…")
        load_btn.clicked.connect(self._karaoke_load_lyrics)
        l_btns.addWidget(load_btn, 1)

        edit_btn = QPushButton("Edit / Tap-Sync…")
        edit_btn.clicked.connect(self._karaoke_open_sync_editor)
        l_btns.addWidget(edit_btn, 1)

        auto_btn = QPushButton("Auto")
        auto_btn.setToolTip("Auto-detect matching .lrc/.srt file beside the playing song")
        auto_btn.clicked.connect(self._karaoke_clear_explicit_lyrics)
        l_btns.addWidget(auto_btn)
        llay.addLayout(l_btns)

        self.karaoke_lyrics_label = QLabel("Lyrics: Auto-detect sidecar .lrc/.srt")
        self.karaoke_lyrics_label.setObjectName("muted")
        self.karaoke_lyrics_label.setWordWrap(True)
        llay.addWidget(self.karaoke_lyrics_label)
        lay.addWidget(lyr)

        lay.addStretch(1)
        scroll.setWidget(host)
        self._sync_karaoke_ui()
        return scroll

    # ------------------------------------------------------------ UI syncing
    def _find_karaoke_layer(self) -> Layer | None:
        for layer in self.scene.layers:
            if layer.kind == "karaoke":
                return layer
        return None

    def _sync_karaoke_ui(self) -> None:
        if not hasattr(self, "karaoke_enable_btn"):
            return
        kcfg = self.project.karaoke
        self._karaoke_ui_syncing = True
        try:
            self.karaoke_enable_btn.setChecked(bool(kcfg.enabled))
            self.karaoke_enable_btn.setText("Live" if kcfg.enabled else "Off")
            v_pct = int(round(kcfg.vocal_cut * 100))
            self.karaoke_vocal_slider.setValue(v_pct)
            self.karaoke_vocal_label.setText(f"{v_pct}%")
            self.karaoke_key_slider.setValue(int(kcfg.key_semitones))
            self.karaoke_key_label.setText(
                f"{kcfg.key_semitones:+d} st" if kcfg.key_semitones != 0 else "0 st"
            )
            t_pct = int(round(kcfg.tempo * 100))
            self.karaoke_tempo_slider.setValue(t_pct)
            self.karaoke_tempo_label.setText(f"{t_pct}%")
            self.karaoke_auto_vfx_check.setChecked(bool(kcfg.auto_vocal_fx))

            t_idx = self.karaoke_theme_combo.findData(kcfg.theme)
            if t_idx >= 0:
                self.karaoke_theme_combo.setCurrentIndex(t_idx)
            off_val = int(round(kcfg.lyric_offset_s * 10))
            self.karaoke_offset_slider.setValue(off_val)
            self.karaoke_offset_label.setText(
                f"{kcfg.lyric_offset_s:+.1f}s" if abs(kcfg.lyric_offset_s) >= 0.05 else "0.0s"
            )

            klayer = self._find_karaoke_layer()
            shown = klayer is not None and bool(klayer.visible)
            self.karaoke_overlay_btn.setChecked(shown)
            self.karaoke_overlay_btn.setText("🎤 Lyrics Shown" if shown else "🎤 Show Lyrics")
            self.karaoke_demo_btn.setChecked(bool(getattr(self, "_karaoke_demo_active", False)))

            vc = self.project.audio.voice_changer
            active_vc = vc.preset if voice_changer.voice_changer_active(vc) else "off"
            for key, btn in self._karaoke_vfx_buttons.items():
                btn.setChecked(active_vc == key)

            if kcfg.enabled:
                self.karaoke_status_label.setText(
                    f"🎤 Karaoke active · Vocal -{v_pct}% · Key {kcfg.key_semitones:+d} st · Tempo {t_pct}%"
                )
            else:
                self.karaoke_status_label.setText("Karaoke off · Alt+Shift+K to toggle")

            if getattr(self, "_karaoke_demo_active", False):
                self.karaoke_lyrics_label.setText("Lyrics: Built-in Demo Sing-Along (looping)")
            elif kcfg.lyrics_file:
                self.karaoke_lyrics_label.setText(f"Lyrics: {Path(kcfg.lyrics_file).name}")
            elif getattr(self, "_karaoke_inline_track", None) is not None:
                self.karaoke_lyrics_label.setText(
                    f"Lyrics: Custom editor ({len(self._karaoke_inline_track.lines)} lines)"
                )
            else:
                self.karaoke_lyrics_label.setText("Lyrics: Auto-detect sidecar .lrc/.srt")
        finally:
            self._karaoke_ui_syncing = False

    # ------------------------------------------------------------ live actions
    def _push_karaoke_live(self) -> None:
        eng = getattr(self, "engine", None)
        if eng is not None and not getattr(eng, "_stopped", False):
            eng.update_karaoke_settings(
                demo_mode=bool(getattr(self, "_karaoke_demo_active", False)),
                lyrics_track=getattr(self, "_karaoke_inline_track", None),
            )
        self._sync_karaoke_ui()
        self._mark_dirty()

    def _karaoke_on_track_changed(self, track_path: str, playing: bool) -> None:
        """Clear stale inline lyrics on track change and exit Demo when a real song plays."""
        clean = str(track_path or "").strip()
        prev = getattr(self, "_karaoke_last_track_path", "")
        changed = False
        if clean and prev and clean != prev:
            if getattr(self, "_karaoke_inline_track", None) is not None:
                self._karaoke_inline_track = None
                changed = True
        if clean:
            self._karaoke_last_track_path = clean
        if playing and clean and getattr(self, "_karaoke_demo_active", False):
            self._karaoke_demo_active = False
            changed = True
        if changed:
            self._push_karaoke_live()

    def ensure_karaoke_layer(self, *, visible: bool = True) -> Layer:
        """Ensure the active scene has a top-most bottom-third ``karaoke`` teleprompter layer."""
        existing = self._find_karaoke_layer()
        kcfg = self.project.karaoke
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
            return existing
        z = max((l.z for l in self.scene.layers), default=0) + 1
        layer = Layer(
            id=new_id("layer"),
            kind="karaoke",
            name="Karaoke Lyrics",
            source="karaoke",
            box=(0.08, 0.72, 0.84, 0.24),
            z=z,
            visible=visible,
            widget_data={
                "theme": kcfg.theme,
                "offset_s": kcfg.lyric_offset_s,
                "lyrics_file": kcfg.lyrics_file,
            },
        )
        self.scene.add_layer(layer)
        if self.engine is not None and hasattr(self.engine, "add_layer"):
            self.engine.add_layer(layer)
        self._refresh_layers()
        self._mark_dirty()
        return layer

    def set_karaoke_enabled(self, enabled: bool) -> bool:
        """Turn Studio Karaoke Mode on or off live (vocal cut + optional Karaoke Hall FX)."""
        kcfg = self.project.karaoke
        kcfg.enabled = bool(enabled)
        if kcfg.enabled:
            if kcfg.auto_vocal_fx and hasattr(self, "set_voice_preset"):
                if not voice_changer.voice_changer_active(self.project.audio.voice_changer):
                    self.set_voice_preset("karaoke_hall")
                    self._karaoke_auto_applied_vfx = True
        else:
            if (getattr(self, "_karaoke_auto_applied_vfx", False)
                    and hasattr(self, "set_voice_preset")
                    and self.project.audio.voice_changer.preset == "karaoke_hall"):
                self.set_voice_preset("off")
            self._karaoke_auto_applied_vfx = False
        self._push_karaoke_live()
        return kcfg.enabled

    def toggle_karaoke_mode(self) -> bool:
        return self.set_karaoke_enabled(not self.project.karaoke.enabled)

    def _karaoke_enable_clicked(self, checked: bool) -> None:
        if self._karaoke_ui_syncing:
            return
        self.set_karaoke_enabled(bool(checked))

    def _karaoke_toggle_overlay(self, checked: bool) -> None:
        if self._karaoke_ui_syncing:
            return
        self.ensure_karaoke_layer(visible=bool(checked))
        self._push_karaoke_live()

    def _karaoke_toggle_demo(self, checked: bool) -> None:
        if self._karaoke_ui_syncing:
            return
        self._karaoke_demo_active = bool(checked)
        if self._karaoke_demo_active:
            self.ensure_karaoke_layer(visible=True)
        self._push_karaoke_live()

    def _karaoke_dsp_changed(self) -> None:
        if self._karaoke_ui_syncing:
            return
        kcfg = self.project.karaoke
        kcfg.vocal_cut = self.karaoke_vocal_slider.value() / 100.0
        kcfg.key_semitones = int(self.karaoke_key_slider.value())
        kcfg.tempo = self.karaoke_tempo_slider.value() / 100.0
        if not kcfg.enabled:
            kcfg.enabled = True
        self._push_karaoke_live()

    def _karaoke_step_key(self, delta: int) -> None:
        kcfg = self.project.karaoke
        kcfg.key_semitones = max(-6, min(6, int(kcfg.key_semitones) + int(delta)))
        kcfg.enabled = True
        self._push_karaoke_live()

    def _karaoke_pick_vocal_fx(self, preset_key: str) -> None:
        if hasattr(self, "set_voice_preset"):
            self.set_voice_preset(preset_key)
        self._sync_karaoke_ui()

    def _karaoke_auto_vfx_toggled(self, checked: bool) -> None:
        if self._karaoke_ui_syncing:
            return
        self.project.karaoke.auto_vocal_fx = bool(checked)
        self._mark_dirty()

    def _karaoke_lyrics_opts_changed(self) -> None:
        if self._karaoke_ui_syncing:
            return
        kcfg = self.project.karaoke
        kcfg.theme = str(self.karaoke_theme_combo.currentData() or "neon")
        kcfg.lyric_offset_s = self.karaoke_offset_slider.value() / 10.0
        klayer = self._find_karaoke_layer()
        if klayer is not None:
            klayer.widget_data["theme"] = kcfg.theme
            klayer.widget_data["offset_s"] = kcfg.lyric_offset_s
        self._push_karaoke_live()

    def _karaoke_load_lyrics(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Load Karaoke Lyrics (.lrc / .srt / .txt)", "", karaoke.LYRICS_FILE_FILTER
        )
        if not path:
            return
        self.project.karaoke.lyrics_file = path
        self._karaoke_demo_active = False
        self._karaoke_inline_track = None
        self.ensure_karaoke_layer(visible=True)
        self._push_karaoke_live()

    def _karaoke_clear_explicit_lyrics(self) -> None:
        self.project.karaoke.lyrics_file = ""
        self._karaoke_demo_active = False
        self._karaoke_inline_track = None
        self._push_karaoke_live()

    def _karaoke_open_sync_editor(self) -> None:
        initial = ""
        default_save = ""
        kcfg = self.project.karaoke
        eng = getattr(self, "engine", None)
        player = getattr(eng, "music_player", None) if eng is not None else None
        cur_track_path = player.current_path if player is not None else ""
        if cur_track_path and not cur_track_path.lower().startswith(("http://", "https://")):
            default_save = str(Path(cur_track_path).with_suffix(".lrc"))
        if kcfg.lyrics_file and Path(kcfg.lyrics_file).is_file():
            try:
                initial = Path(kcfg.lyrics_file).read_text(encoding="utf-8-sig")
            except OSError:
                initial = ""
        elif cur_track_path:
            sidecar = karaoke.find_sidecar_lyrics(cur_track_path)
            if sidecar is not None:
                try:
                    initial = sidecar.read_text(encoding="utf-8-sig")
                except OSError:
                    initial = ""
        elif self._karaoke_inline_track is not None:
            initial = karaoke.dump_lrc(self._karaoke_inline_track.lines)

        def _get_pos() -> float:
            if player is not None:
                pos, _dur = player.position_duration()
                return pos
            return 0.0

        def _toggle_play_pause() -> None:
            if hasattr(self, "_music_play_pause"):
                self._music_play_pause()

        def _restart_track() -> None:
            if player is not None:
                player.seek(0.0)
                if player.state != "playing":
                    player.play()

        dlg = LyricSyncDialog(
            initial_text=initial,
            default_save_path=default_save,
            position_getter=_get_pos,
            play_pause_cb=_toggle_play_pause if hasattr(self, "_music_play_pause") else None,
            restart_cb=_restart_track if player is not None else None,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        text = dlg.lyric_text()
        if dlg.saved_path:
            self.project.karaoke.lyrics_file = dlg.saved_path
            self._karaoke_inline_track = None
        else:
            parsed = karaoke.parse_lrc(text, source_path="editor")
            if not parsed.lines:
                parsed = karaoke.parse_plain(text, source_path="editor")
            self._karaoke_inline_track = parsed
            self.project.karaoke.lyrics_file = ""
        self._karaoke_demo_active = False
        self.ensure_karaoke_layer(visible=True)
        self._push_karaoke_live()
