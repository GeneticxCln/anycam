"""Studio Soundboard & Animation Reactions inspector tab and Pad Editor dialog."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import particles, soundboard
from ..model import SoundboardPad, default_soundboard_pads, new_id

_CATEGORIES: tuple[str, ...] = ("All", "Hype", "Comedy", "Game", "Alerts", "SFX", "Custom")

_REACTION_KIND_CHOICES: tuple[tuple[str, str], ...] = (
    ("none", "None (audio only)"),
    ("preset", "Particle / Stage Animation"),
    ("emoji-burst", "Emoji Cannon Burst"),
    ("emoji-rain", "Emoji Falling Shower"),
    ("emoji-radial", "Emoji 360° Explosion"),
    ("callout-badge", "Elastic Callout Badge"),
    ("stamp-slam", "Comic Stamp Slam"),
    ("shockwave-ring", "Energy Shockwave Rings"),
    ("screen-flash", "Screen Edge Flash"),
)

_SOUND_KIND_CHOICES: tuple[tuple[str, str], ...] = (
    ("builtin", "Built-in Studio SFX"),
    ("file", "Custom Audio File"),
    ("none", "None (visual reaction only)"),
)


def _pad_stylesheet(accent_hex: str, *, firing: bool = False) -> str:
    col = QColor(accent_hex)
    if not col.isValid():
        col = QColor("#5eead0")
    r, g, b = col.red(), col.green(), col.blue()
    if firing:
        return (
            f"QPushButton {{"
            f"  background: rgba({r}, {g}, {b}, 88);"
            f"  border: 2px solid rgb({r}, {g}, {b});"
            f"  border-radius: 10px;"
            f"  padding: 6px 4px;"
            f"  text-align: center;"
            f"}}"
        )
    return (
        f"QPushButton {{"
        f"  background: rgba({r}, {g}, {b}, 22);"
        f"  border: 1px solid rgba({r}, {g}, {b}, 115);"
        f"  border-bottom: 3px solid rgb({r}, {g}, {b});"
        f"  border-radius: 10px;"
        f"  padding: 6px 4px;"
        f"  text-align: center;"
        f"}}"
        f"QPushButton:hover {{"
        f"  background: rgba({r}, {g}, {b}, 46);"
        f"  border: 1px solid rgb({r}, {g}, {b});"
        f"  border-bottom: 3px solid rgb({r}, {g}, {b});"
        f"}}"
        f"QPushButton:pressed {{"
        f"  background: rgba({r}, {g}, {b}, 96);"
        f"}}"
    )


class SoundboardPadDialog(QDialog):
    """Add or edit one Soundboard pad (sound + synchronized visual reaction)."""

    def __init__(
        self,
        pad: SoundboardPad | None = None,
        parent: QWidget | None = None,
        *,
        test_callback=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Soundboard Pad" if pad is not None else "Add Soundboard Pad")
        self.setMinimumWidth(440)
        self._pad_id = pad.id if pad is not None else new_id("pad")
        self._accent = pad.color if pad is not None else "#5eead0"
        self._test_callback = test_callback

        root = QVBoxLayout(self)
        root.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)
        root.addLayout(form)

        self.name_edit = QLineEdit(pad.name if pad is not None else "New Pad")
        self.name_edit.setMaxLength(48)
        form.addRow("Name", self.name_edit)

        icon_row = QHBoxLayout()
        icon_row.setContentsMargins(0, 0, 0, 0)
        icon_row.setSpacing(6)
        self.icon_edit = QLineEdit(pad.icon if pad is not None else "🎉")
        self.icon_edit.setMaxLength(8)
        self.icon_edit.setFixedWidth(64)
        self.category_combo = QComboBox()
        for cat in _CATEGORIES[1:]:
            self.category_combo.addItem(cat, cat)
        cat_idx = self.category_combo.findData(pad.category if pad is not None else "Custom")
        if cat_idx >= 0:
            self.category_combo.setCurrentIndex(cat_idx)
        self.color_btn = QPushButton(self._accent)
        self.color_btn.setFixedWidth(96)
        self.color_btn.clicked.connect(self._pick_color)
        self._refresh_color_btn()
        icon_row.addWidget(self.icon_edit)
        icon_row.addWidget(QLabel("Category"))
        icon_row.addWidget(self.category_combo, 1)
        icon_row.addWidget(self.color_btn)
        form.addRow("Icon & Style", icon_row)

        # ---- Sound settings ------------------------------------------------
        self.sound_kind_combo = QComboBox()
        for key, label in _SOUND_KIND_CHOICES:
            self.sound_kind_combo.addItem(label, key)
        sk_idx = self.sound_kind_combo.findData(pad.sound_kind if pad is not None else "builtin")
        if sk_idx >= 0:
            self.sound_kind_combo.setCurrentIndex(sk_idx)
        self.sound_kind_combo.currentIndexChanged.connect(self._sync_visibility)
        form.addRow("Sound Source", self.sound_kind_combo)

        self.builtin_combo = QComboBox()
        for key, label in soundboard.BUILTIN_SOUND_LABELS:
            self.builtin_combo.addItem(label, key)
        if pad is not None and pad.sound_kind == "builtin":
            b_idx = self.builtin_combo.findData(pad.sound_source)
            if b_idx >= 0:
                self.builtin_combo.setCurrentIndex(b_idx)
        form.addRow("Built-in SFX", self.builtin_combo)

        self._file_row_widget = QWidget()
        file_row = QHBoxLayout(self._file_row_widget)
        file_row.setContentsMargins(0, 0, 0, 0)
        file_row.setSpacing(6)
        self.file_edit = QLineEdit(pad.sound_source if (pad is not None and pad.sound_kind == "file") else "")
        self.file_edit.setPlaceholderText("/path/to/sound.wav or .mp3")
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_audio)
        file_row.addWidget(self.file_edit, 1)
        file_row.addWidget(browse_btn)
        form.addRow("Audio File", self._file_row_widget)

        vol_row = QHBoxLayout()
        vol_row.setContentsMargins(0, 0, 0, 0)
        vol_row.setSpacing(6)
        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 200)
        self.vol_slider.setValue(int(round((pad.volume if pad is not None else 1.0) * 100)))
        self.vol_label = QLabel(f"{self.vol_slider.value()}%")
        self.vol_label.setFixedWidth(44)
        self.vol_slider.valueChanged.connect(lambda v: self.vol_label.setText(f"{v}%"))
        vol_row.addWidget(self.vol_slider, 1)
        vol_row.addWidget(self.vol_label)
        form.addRow("Pad Volume", vol_row)

        # ---- Visual Reaction settings --------------------------------------
        self.rx_kind_combo = QComboBox()
        for key, label in _REACTION_KIND_CHOICES:
            self.rx_kind_combo.addItem(label, key)
        rk_idx = self.rx_kind_combo.findData(pad.reaction_kind if pad is not None else "emoji-burst")
        if rk_idx >= 0:
            self.rx_kind_combo.setCurrentIndex(rk_idx)
        self.rx_kind_combo.currentIndexChanged.connect(self._sync_visibility)
        form.addRow("Visual Reaction", self.rx_kind_combo)

        self.rx_preset_combo = QComboBox()
        for key, (label, group, _fn) in particles.PRESETS.items():
            self.rx_preset_combo.addItem(f"{group}: {label}", key)
        if pad is not None and pad.reaction_preset:
            p_idx = self.rx_preset_combo.findData(pad.reaction_preset)
            if p_idx >= 0:
                self.rx_preset_combo.setCurrentIndex(p_idx)
        form.addRow("Animation Preset", self.rx_preset_combo)

        self.rx_emoji_edit = QLineEdit(pad.reaction_emoji if pad is not None else "")
        self.rx_emoji_edit.setPlaceholderText("e.g. 🎉 🔥 (optional burst emojis)")
        self.rx_emoji_edit.setMaxLength(24)
        form.addRow("Reaction Emoji", self.rx_emoji_edit)

        self.rx_text_edit = QLineEdit(pad.reaction_text if pad is not None else "")
        self.rx_text_edit.setPlaceholderText("Optional callout banner (e.g. VICTORY!)")
        self.rx_text_edit.setMaxLength(48)
        form.addRow("Banner Text", self.rx_text_edit)

        dur_row = QHBoxLayout()
        dur_row.setContentsMargins(0, 0, 0, 0)
        dur_row.setSpacing(10)
        self.rx_duration_spin = QDoubleSpinBox()
        self.rx_duration_spin.setRange(0.4, 8.0)
        self.rx_duration_spin.setSingleStep(0.2)
        self.rx_duration_spin.setSuffix(" s")
        self.rx_duration_spin.setValue(float(pad.reaction_duration if pad is not None else 2.5))
        self.rx_flash_check = QCheckBox("Edge flash accent")
        self.rx_flash_check.setChecked(bool(pad.reaction_flash if pad is not None else False))
        dur_row.addWidget(self.rx_duration_spin)
        dur_row.addWidget(self.rx_flash_check, 1)
        form.addRow("Duration", dur_row)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        if callable(self._test_callback):
            self.test_btn = QPushButton("▶ Test Pad")
            self.test_btn.setToolTip("Audition this pad's sound and visual reaction live")
            self.test_btn.clicked.connect(self._test_pad)
            buttons.addButton(self.test_btn, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._form = form
        self._sync_visibility()

    def _test_pad(self) -> None:
        if callable(self._test_callback):
            self._test_callback(self.build_pad())

    def _refresh_color_btn(self) -> None:
        self.color_btn.setText(self._accent)
        self.color_btn.setStyleSheet(
            f"background: {self._accent}; color: #0b0e14; font-weight: 600; border-radius: 6px; padding: 3px 8px;"
        )

    def _pick_color(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._accent), self, "Pick Pad Accent Color")
        if chosen.isValid():
            self._accent = chosen.name()
            self._refresh_color_btn()

    def _browse_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose Sound Effect File", "", soundboard.AUDIO_FILE_FILTER,
        )
        if path:
            self.file_edit.setText(path)
            if self.name_edit.text().strip() in ("", "New Pad"):
                from pathlib import Path
                self.name_edit.setText(Path(path).stem[:32])

    def _sync_visibility(self) -> None:
        sk = str(self.sound_kind_combo.currentData() or "builtin")
        if hasattr(self._form, "setRowVisible"):
            self._form.setRowVisible(self.builtin_combo, sk == "builtin")
            self._form.setRowVisible(self._file_row_widget, sk == "file")
        else:
            self.builtin_combo.setVisible(sk == "builtin")
            self._file_row_widget.setVisible(sk == "file")
        self.vol_slider.setEnabled(sk != "none")

        rk = str(self.rx_kind_combo.currentData() or "none")
        if hasattr(self._form, "setRowVisible"):
            self._form.setRowVisible(self.rx_preset_combo, rk == "preset")
        else:
            self.rx_preset_combo.setVisible(rk == "preset")
        has_rx = rk != "none"
        self.rx_emoji_edit.setEnabled(has_rx)
        self.rx_text_edit.setEnabled(has_rx)
        self.rx_duration_spin.setEnabled(has_rx)
        self.rx_flash_check.setEnabled(has_rx)

    def build_pad(self) -> SoundboardPad:
        sk = str(self.sound_kind_combo.currentData() or "builtin")
        if sk == "builtin":
            src = str(self.builtin_combo.currentData() or "airhorn")
        elif sk == "file":
            src = self.file_edit.text().strip()
        else:
            src = ""
        rk = str(self.rx_kind_combo.currentData() or "none")
        return SoundboardPad(
            id=self._pad_id,
            name=self.name_edit.text().strip() or "Pad",
            category=str(self.category_combo.currentData() or "Custom"),
            icon=self.icon_edit.text().strip() or "🔊",
            color=self._accent,
            sound_kind=sk,
            sound_source=src,
            volume=self.vol_slider.value() / 100.0,
            reaction_kind=rk,
            reaction_preset=str(self.rx_preset_combo.currentData() or "") if rk == "preset" else "",
            reaction_emoji=self.rx_emoji_edit.text().strip(),
            reaction_text=self.rx_text_edit.text().strip(),
            reaction_duration=float(self.rx_duration_spin.value()),
            reaction_flash=bool(self.rx_flash_check.isChecked()),
        )


class SoundboardPanelMixin:
    """Stream Deck-style Studio Soundboard & Animation Reactions inspector tab."""

    def _soundboard_tab(self) -> QWidget:
        wrapper = QWidget()
        wrap_lay = QVBoxLayout(wrapper)
        wrap_lay.setContentsMargins(0, 0, 0, 0)
        wrap_lay.setSpacing(0)

        self.sfx_subtabs = QTabWidget()
        self.sfx_subtabs.setDocumentMode(True)
        self.sfx_subtabs.addTab(self._soundboard_pads_page(), "Soundboard")
        if hasattr(self, "_voice_changer_page"):
            self.sfx_subtabs.addTab(self._voice_changer_page(), "Voice FX")
        if hasattr(self, "_millionaire_page"):
            self.sfx_subtabs.addTab(self._millionaire_page(), "Quiz Show")
        wrap_lay.addWidget(self.sfx_subtabs, 1)
        return wrapper

    def _soundboard_pads_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        self._sb_category = "All"
        self._sb_pad_buttons: dict[str, QPushButton] = {}
        self._sb_category_buttons: dict[str, QPushButton] = {}
        self._sb_ui_syncing = False
        self._standalone_sb_player: soundboard.SoundboardPlayer | None = None

        # ---- Top Master Control Card ---------------------------------------
        card = QFrame()
        card.setObjectName("panel")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(10, 8, 10, 8)
        card_lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)
        title = QLabel("Soundboard")
        title.setObjectName("sectionTitle")
        hdr.addWidget(title)
        hdr.addStretch(1)

        self.sb_stop_btn = QPushButton("Stop All")
        self.sb_stop_btn.setObjectName("danger")
        self.sb_stop_btn.setToolTip("Immediately silence all soundboard pads and clear reactions (Alt+Shift+0)")
        self.sb_stop_btn.clicked.connect(self.stop_soundboard)
        hdr.addWidget(self.sb_stop_btn)
        card_lay.addLayout(hdr)

        # Master volume + mute row
        vol_row = QHBoxLayout()
        vol_row.setContentsMargins(0, 0, 0, 0)
        vol_row.setSpacing(6)
        self.sb_mute_btn = QPushButton("Mute")
        self.sb_mute_btn.setCheckable(True)
        self.sb_mute_btn.setFixedWidth(56)
        self.sb_mute_btn.setToolTip("Mute or unmute Soundboard audio")
        self.sb_mute_btn.toggled.connect(self._sb_mute_toggled)
        vol_row.addWidget(self.sb_mute_btn)

        self.sb_gain_slider = QSlider(Qt.Orientation.Horizontal)
        self.sb_gain_slider.setRange(-30, 12)
        self.sb_gain_slider.setToolTip("Soundboard master gain (dB)")
        self.sb_gain_slider.valueChanged.connect(self._sb_gain_changed)
        vol_row.addWidget(self.sb_gain_slider, 1)

        self.sb_gain_label = QLabel("0 dB")
        self.sb_gain_label.setObjectName("muted")
        self.sb_gain_label.setFixedWidth(44)
        self.sb_gain_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        vol_row.addWidget(self.sb_gain_label)
        card_lay.addLayout(vol_row)

        # Local monitor + Visual reactions toggles
        toggles = QHBoxLayout()
        toggles.setContentsMargins(0, 0, 0, 0)
        toggles.setSpacing(10)
        self.sb_monitor_check = QCheckBox("Hear locally")
        self.sb_monitor_check.setToolTip(
            "Play soundboard pads through your speakers/headphones (guarded against desktop-audio loops)"
        )
        self.sb_monitor_check.toggled.connect(self._sb_monitor_toggled)
        toggles.addWidget(self.sb_monitor_check)

        self.sb_reactions_check = QCheckBox("Visual reactions")
        self.sb_reactions_check.setToolTip("Show synchronized on-canvas animation bursts when pads fire")
        self.sb_reactions_check.toggled.connect(self._sb_reactions_toggled)
        toggles.addWidget(self.sb_reactions_check)
        toggles.addStretch(1)
        card_lay.addLayout(toggles)

        self.sb_status_label = QLabel("Click any pad or press Alt+Shift+1..9")
        self.sb_status_label.setObjectName("muted")
        self.sb_status_label.setWordWrap(True)
        card_lay.addWidget(self.sb_status_label)
        layout.addWidget(card)

        # ---- Search + Category Filters + Pad Actions -----------------------
        self.sb_search_edit = QLineEdit()
        self.sb_search_edit.setPlaceholderText("Filter soundboard pads…")
        self.sb_search_edit.setClearButtonEnabled(True)
        self.sb_search_edit.textChanged.connect(lambda _t: self._rebuild_soundboard_grid())
        layout.addWidget(self.sb_search_edit)

        filter_grid = QGridLayout()
        filter_grid.setContentsMargins(0, 0, 0, 0)
        filter_grid.setHorizontalSpacing(4)
        filter_grid.setVerticalSpacing(4)
        for idx, cat in enumerate(_CATEGORIES):
            btn = QPushButton(cat)
            btn.setCheckable(True)
            btn.setChecked(cat == "All")
            btn.setObjectName("pill")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, c=cat: self._sb_select_category(c))
            self._sb_category_buttons[cat] = btn
            r, c = divmod(idx, 4)
            filter_grid.addWidget(btn, r, c)
        layout.addLayout(filter_grid)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(6)
        self.sb_add_btn = QPushButton("+ Add Pad")
        self.sb_add_btn.setToolTip("Create a custom soundboard pad with your own audio and visual reaction")
        self.sb_add_btn.clicked.connect(self._sb_add_pad)
        action_row.addWidget(self.sb_add_btn, 1)

        self.sb_add_missing_btn = QPushButton("+ Built-ins")
        self.sb_add_missing_btn.setToolTip("Add any new built-in studio pads without removing your custom pads")
        self.sb_add_missing_btn.clicked.connect(self._sb_add_missing_defaults)
        action_row.addWidget(self.sb_add_missing_btn)

        self.sb_reset_btn = QPushButton("Restore 24")
        self.sb_reset_btn.setToolTip("Restore all 24 built-in studio soundboard pads")
        self.sb_reset_btn.clicked.connect(self._sb_restore_defaults)
        action_row.addWidget(self.sb_reset_btn)
        layout.addLayout(action_row)

        # ---- Scrollable 3-Column Stream Deck Pad Grid ----------------------
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._sb_grid_host = QWidget()
        self._sb_grid = QGridLayout(self._sb_grid_host)
        self._sb_grid.setContentsMargins(2, 2, 2, 6)
        self._sb_grid.setHorizontalSpacing(6)
        self._sb_grid.setVerticalSpacing(6)
        scroll.setWidget(self._sb_grid_host)
        layout.addWidget(scroll, 1)

        self._sync_soundboard_ui()
        return page

    # ------------------------------------------------------------- UI syncing
    def _sync_soundboard_ui(self) -> None:
        if not hasattr(self, "sb_gain_slider"):
            return
        sb = self.project.soundboard
        self._sb_ui_syncing = True
        try:
            db = int(round(max(-30.0, min(12.0, float(sb.gain_db)))))
            self.sb_gain_slider.setValue(db)
            self.sb_gain_label.setText(f"{db:+d} dB" if db != 0 else "0 dB")
            self.sb_mute_btn.setChecked(bool(sb.muted))
            self.sb_mute_btn.setText("Muted" if sb.muted else "Mute")
            self.sb_monitor_check.setChecked(bool(sb.local_monitor))
            self.sb_reactions_check.setChecked(bool(sb.reactions_enabled))
        finally:
            self._sb_ui_syncing = False
        self._rebuild_soundboard_grid()

    def _sb_select_category(self, category: str) -> None:
        self._sb_category = category if category in _CATEGORIES else "All"
        for cat, btn in self._sb_category_buttons.items():
            btn.setChecked(cat == self._sb_category)
        self._rebuild_soundboard_grid()

    def _rebuild_soundboard_grid(self) -> None:
        grid = getattr(self, "_sb_grid", None)
        if grid is None:
            return
        while grid.count():
            item = grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for r in range(grid.rowCount()):
            grid.setRowStretch(r, 0)
        self._sb_pad_buttons.clear()

        all_pads = self.project.soundboard.pads
        index_by_id = {pad.id: idx + 1 for idx, pad in enumerate(all_pads)}
        query = (self.sb_search_edit.text().strip().lower() if hasattr(self, "sb_search_edit") else "")
        visible = [
            pad for pad in all_pads
            if (self._sb_category == "All" or pad.category == self._sb_category)
            and (not query or query in pad.name.lower() or query in pad.category.lower()
                 or query in pad.sound_source.lower() or query in pad.reaction_text.lower())
        ]
        if not visible:
            empty = QLabel("No pads in this category. Click '+ Add Pad' to create one.")
            empty.setObjectName("muted")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(empty, 0, 0, 1, 3)
            return

        cols = 3
        for pos, pad in enumerate(visible):
            hotkey_num = index_by_id.get(pad.id, 0)
            rx_badge = " ✨" if pad.reaction_kind != "none" else ""
            hk_hint = f"[{hotkey_num}] " if 1 <= hotkey_num <= 9 else ""
            btn = QPushButton(f"{pad.icon}\n{pad.name}")
            btn.setMinimumHeight(74)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(_pad_stylesheet(pad.color, firing=False))
            btn.setToolTip(
                f"{hk_hint}{pad.name}{rx_badge}\n"
                f"Sound: {pad.sound_kind} ({pad.sound_source or 'none'})\n"
                f"Reaction: {pad.reaction_kind}"
                + (f" ({pad.reaction_preset})" if pad.reaction_kind == "preset" else "")
                + "\nRight-click to edit, duplicate, or delete"
            )
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.clicked.connect(lambda _c=False, pid=pad.id: self.trigger_soundboard_pad(pid))
            btn.customContextMenuRequested.connect(
                lambda pt, pid=pad.id, b=btn: self._sb_pad_context_menu(pid, b.mapToGlobal(pt))
            )
            self._sb_pad_buttons[pad.id] = btn
            row, col = divmod(pos, cols)
            grid.addWidget(btn, row, col)
        grid.setRowStretch((len(visible) + cols - 1) // cols, 1)

    def _flash_pad_button(self, pad: SoundboardPad) -> None:
        btn = self._sb_pad_buttons.get(pad.id)
        if btn is None:
            return
        btn.setStyleSheet(_pad_stylesheet(pad.color, firing=True))
        pad_id = pad.id
        color = pad.color

        def _restore() -> None:
            target = self._sb_pad_buttons.get(pad_id)
            if target is not None:
                target.setStyleSheet(_pad_stylesheet(color, firing=False))

        QTimer.singleShot(260, _restore)

    # ------------------------------------------------------------ live actions
    def _ensure_standalone_sb_player(self) -> soundboard.SoundboardPlayer:
        player = getattr(self, "_standalone_sb_player", None)
        if player is None:
            sb = self.project.soundboard
            player = soundboard.SoundboardPlayer(
                gain_db=float(sb.gain_db),
                muted=bool(sb.muted),
                local_monitor=bool(sb.local_monitor),
                monitor_device=str(self.project.audio.monitor_device or ""),
                desktop_device="",
            )
            self._standalone_sb_player = player
        return player

    def _shutdown_standalone_sb_player(self) -> None:
        player = getattr(self, "_standalone_sb_player", None)
        self._standalone_sb_player = None
        if player is not None:
            player.shutdown()

    def _find_soundboard_pad(self, pad_id_or_name: str) -> SoundboardPad | None:
        query = str(pad_id_or_name or "").strip()
        if not query:
            return None
        pads = self.project.soundboard.pads
        for pad in pads:
            if pad.id == query:
                return pad
        if query.isdigit():
            idx = int(query) - 1
            if 0 <= idx < len(pads):
                return pads[idx]
        low = query.lower()
        for pad in pads:
            if pad.name.strip().lower() == low or pad.sound_source.strip().lower() == low:
                return pad
        return None

    def trigger_soundboard_pad(self, pad_id_or_name: str) -> bool:
        """Trigger a soundboard pad by id, 1-based slot number, or name."""
        pad = self._find_soundboard_pad(pad_id_or_name)
        if pad is None:
            return False
        self._flash_pad_button(pad)
        eng = getattr(self, "engine", None)
        if eng is not None and not getattr(eng, "_stopped", False):
            sb_player = getattr(eng, "soundboard_player", None)
            if sb_player is not None:
                audio_ok, rx_ok = eng.trigger_soundboard_pad(pad)
                active_player = sb_player
            else:
                # Engine running without an audio mixer (e.g., camera-only scene):
                # fire on-canvas visual reaction on the engine and play audio locally.
                rx_ok = False
                if self.project.soundboard.reactions_enabled and hasattr(eng, "trigger_reaction_pad"):
                    rx_ok = bool(eng.trigger_reaction_pad(pad))
                active_player = self._ensure_standalone_sb_player()
                audio_ok = bool(active_player.trigger_pad(pad))
            if hasattr(self, "sb_status_label"):
                err = getattr(active_player, "last_error", "") or getattr(active_player, "monitor_error", "")
                if err:
                    self.sb_status_label.setText(f"⚠ {err}")
                else:
                    parts = []
                    if audio_ok:
                        parts.append("audio")
                    if rx_ok:
                        parts.append("reaction")
                    tag = " + ".join(parts) if parts else "triggered"
                    self.sb_status_label.setText(f"{pad.icon} {pad.name} ({tag})")
            return bool(audio_ok or rx_ok)

        # Preview is stopped: audition audio locally so clicking a pad always responds.
        player = self._ensure_standalone_sb_player()
        audio_ok = player.trigger_pad(pad)
        if hasattr(self, "sb_status_label"):
            err = player.last_error or player.monitor_error
            if err:
                self.sb_status_label.setText(f"⚠ {err}")
            else:
                self.sb_status_label.setText(
                    f"{pad.icon} {pad.name} (local preview — start preview for visual reactions)"
                )
        return bool(audio_ok)

    def trigger_soundboard_index(self, index: int) -> bool:
        pads = self.project.soundboard.pads
        if 0 <= index < len(pads):
            return self.trigger_soundboard_pad(pads[index].id)
        return False

    def stop_soundboard(self) -> None:
        eng = getattr(self, "engine", None)
        if eng is not None:
            eng.stop_soundboard()
        standalone = getattr(self, "_standalone_sb_player", None)
        if standalone is not None:
            standalone.stop_all()
        if hasattr(self, "sb_status_label"):
            self.sb_status_label.setText("Stopped all soundboard pads & reactions")

    def _sb_gain_changed(self, value: int) -> None:
        if self._sb_ui_syncing:
            return
        db = float(value)
        self.project.soundboard.gain_db = db
        self.sb_gain_label.setText(f"{value:+d} dB" if value != 0 else "0 dB")
        eng = getattr(self, "engine", None)
        if eng is not None:
            eng.set_soundboard_gain(db)
        standalone = getattr(self, "_standalone_sb_player", None)
        if standalone is not None:
            standalone.set_gain_db(db)
        self._mark_dirty()

    def _sb_mute_toggled(self, muted: bool) -> None:
        if self._sb_ui_syncing:
            return
        self.project.soundboard.muted = bool(muted)
        self.sb_mute_btn.setText("Muted" if muted else "Mute")
        eng = getattr(self, "engine", None)
        if eng is not None:
            eng.set_soundboard_muted(bool(muted))
        standalone = getattr(self, "_standalone_sb_player", None)
        if standalone is not None:
            standalone.set_muted(bool(muted))
        self._mark_dirty()

    def _sb_monitor_toggled(self, enabled: bool) -> None:
        if self._sb_ui_syncing:
            return
        self.project.soundboard.local_monitor = bool(enabled)
        eng = getattr(self, "engine", None)
        if eng is not None:
            eng.set_soundboard_local_monitor(bool(enabled))
            player = getattr(eng, "soundboard_player", None)
            if player is not None and player.monitor_error and hasattr(self, "sb_status_label"):
                self.sb_status_label.setText(f"⚠ {player.monitor_error}")
        standalone = getattr(self, "_standalone_sb_player", None)
        if standalone is not None:
            standalone.set_local_monitor(bool(enabled))
        self._mark_dirty()

    def _sb_reactions_toggled(self, enabled: bool) -> None:
        if self._sb_ui_syncing:
            return
        self.project.soundboard.reactions_enabled = bool(enabled)
        if not enabled and getattr(self, "engine", None) is not None:
            self.engine.clear_reactions()
        self._mark_dirty()

    # ------------------------------------------------------------ pad editing
    def _audition_pad(self, pad: SoundboardPad) -> None:
        eng = getattr(self, "engine", None)
        if eng is not None and not getattr(eng, "_stopped", False):
            sb_player = getattr(eng, "soundboard_player", None)
            if sb_player is not None:
                eng.trigger_soundboard_pad(pad)
                return
            if self.project.soundboard.reactions_enabled and hasattr(eng, "trigger_reaction_pad"):
                eng.trigger_reaction_pad(pad)
        self._ensure_standalone_sb_player().trigger_pad(pad)

    def _sb_add_pad(self) -> None:
        dlg = SoundboardPadDialog(None, parent=self, test_callback=self._audition_pad)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        pad = dlg.build_pad()
        self.project.soundboard.pads.append(pad)
        self._rebuild_soundboard_grid()
        self._mark_dirty()

    def _sb_edit_pad(self, pad_id: str) -> None:
        pads = self.project.soundboard.pads
        idx = next((i for i, p in enumerate(pads) if p.id == pad_id), -1)
        if idx < 0:
            return
        dlg = SoundboardPadDialog(pads[idx], parent=self, test_callback=self._audition_pad)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        pads[idx] = dlg.build_pad()
        self._rebuild_soundboard_grid()
        self._mark_dirty()

    def _sb_add_missing_defaults(self) -> int:
        existing_ids = {p.id for p in self.project.soundboard.pads}
        existing_sources = {
            (p.sound_kind, p.sound_source) for p in self.project.soundboard.pads
            if p.sound_kind == "builtin"
        }
        added = 0
        for pad in default_soundboard_pads():
            if pad.id in existing_ids or (pad.sound_kind, pad.sound_source) in existing_sources:
                continue
            self.project.soundboard.pads.append(pad)
            added += 1
        if added:
            self._rebuild_soundboard_grid()
            self._mark_dirty()
            if hasattr(self, "sb_status_label"):
                self.sb_status_label.setText(f"Added {added} new built-in studio pad(s)")
        elif hasattr(self, "sb_status_label"):
            self.sb_status_label.setText("All 24 built-in studio pads are already present")
        return added

    def _sb_duplicate_pad(self, pad_id: str) -> None:
        pads = self.project.soundboard.pads
        idx = next((i for i, p in enumerate(pads) if p.id == pad_id), -1)
        if idx < 0:
            return
        src = pads[idx]
        clone = SoundboardPad.from_dict(src.to_dict())
        clone.id = new_id("pad")
        clone.name = f"{src.name[:42]} Copy"
        pads.insert(idx + 1, clone)
        self._rebuild_soundboard_grid()
        self._mark_dirty()

    def _sb_move_pad(self, pad_id: str, delta: int) -> None:
        pads = self.project.soundboard.pads
        cat = getattr(self, "_sb_category", "All")
        visible_indices = [
            i for i, p in enumerate(pads)
            if cat == "All" or p.category == cat
        ]
        vis_pos = next((v for v, orig_i in enumerate(visible_indices) if pads[orig_i].id == pad_id), -1)
        target_vis = vis_pos + delta
        if vis_pos < 0 or not (0 <= target_vis < len(visible_indices)):
            return
        idx = visible_indices[vis_pos]
        target = visible_indices[target_vis]
        pads[idx], pads[target] = pads[target], pads[idx]
        self._rebuild_soundboard_grid()
        self._mark_dirty()

    def _sb_delete_pad(self, pad_id: str) -> None:
        pads = self.project.soundboard.pads
        before = len(pads)
        self.project.soundboard.pads = [p for p in pads if p.id != pad_id]
        if len(self.project.soundboard.pads) != before:
            self._rebuild_soundboard_grid()
            self._mark_dirty()

    def _sb_restore_defaults(self) -> None:
        self.project.soundboard.pads = default_soundboard_pads()
        self._sb_select_category("All")
        self._mark_dirty()

    def _sb_pad_context_menu(self, pad_id: str, global_pos) -> None:
        menu = QMenu(self)
        menu.addAction("Trigger Pad", lambda: self.trigger_soundboard_pad(pad_id))
        menu.addSeparator()
        menu.addAction("Edit Pad…", lambda: self._sb_edit_pad(pad_id))
        menu.addAction("Duplicate Pad", lambda: self._sb_duplicate_pad(pad_id))
        menu.addAction("Move Earlier", lambda: self._sb_move_pad(pad_id, -1))
        menu.addAction("Move Later", lambda: self._sb_move_pad(pad_id, 1))
        menu.addSeparator()
        menu.addAction("Delete Pad", lambda: self._sb_delete_pad(pad_id))
        menu.exec(global_pos)
