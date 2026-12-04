"""Live Studio Voice Changer UI panel (preset grid + zero-dropout real-time sliders)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import voice_changer


def _voice_card_style(accent_hex: str, *, active: bool = False) -> str:
    col = QColor(accent_hex)
    if not col.isValid():
        col = QColor("#14b8a6")
    r, g, b = col.red(), col.green(), col.blue()
    if active:
        return (
            f"QPushButton {{"
            f"  background: rgba({r}, {g}, {b}, 72);"
            f"  border: 2px solid rgb({r}, {g}, {b});"
            f"  border-radius: 10px;"
            f"  padding: 5px 4px;"
            f"  text-align: center;"
            f"  font-weight: 600;"
            f"}}"
        )
    return (
        f"QPushButton {{"
        f"  background: rgba({r}, {g}, {b}, 18);"
        f"  border: 1px solid rgba({r}, {g}, {b}, 95);"
        f"  border-bottom: 3px solid rgb({r}, {g}, {b});"
        f"  border-radius: 10px;"
        f"  padding: 5px 4px;"
        f"  text-align: center;"
        f"}}"
        f"QPushButton:hover {{"
        f"  background: rgba({r}, {g}, {b}, 42);"
        f"  border: 1px solid rgb({r}, {g}, {b});"
        f"  border-bottom: 3px solid rgb({r}, {g}, {b});"
        f"}}"
    )


class VoicePanelMixin:
    """Studio Voice Changer UI with 12 live presets and real-time DSP sliders."""

    def _voice_changer_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(2, 4, 2, 2)
        outer.setSpacing(6)

        self._vc_ui_syncing = False
        self._vc_preset_buttons: dict[str, QPushButton] = {}
        self._vc_last_active_preset = "studio_vocal"
        self._vc_last_styled_key: str | None = None

        # ---- Top Status & Quick Controls Card ------------------------------
        card = QFrame()
        card.setObjectName("panel")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(10, 8, 10, 8)
        card_lay.setSpacing(5)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)
        title = QLabel("Voice Changer")
        title.setObjectName("sectionTitle")
        hdr.addWidget(title)
        hdr.addStretch(1)

        self.vc_mic_btn = QPushButton("Mic Off")
        self.vc_mic_btn.setCheckable(True)
        self.vc_mic_btn.setToolTip("Quickly enable or disable the microphone for live Voice FX")
        self.vc_mic_btn.clicked.connect(self._vc_mic_clicked)
        hdr.addWidget(self.vc_mic_btn)

        self.vc_enable_btn = QPushButton("Off")
        self.vc_enable_btn.setCheckable(True)
        self.vc_enable_btn.setFixedWidth(74)
        self.vc_enable_btn.setToolTip("Toggle Voice Changer on or off (Alt+Shift+V)")
        self.vc_enable_btn.clicked.connect(self._vc_enable_clicked)
        hdr.addWidget(self.vc_enable_btn)

        self.vc_reset_btn = QPushButton("Natural")
        self.vc_reset_btn.setToolTip("Reset voice to clean natural passthrough")
        self.vc_reset_btn.clicked.connect(lambda: self.set_voice_preset("off"))
        hdr.addWidget(self.vc_reset_btn)
        card_lay.addLayout(hdr)

        self.vc_status_label = QLabel("Natural voice (0% CPU) · Alt+Shift+V to toggle")
        self.vc_status_label.setObjectName("muted")
        self.vc_status_label.setWordWrap(True)
        card_lay.addWidget(self.vc_status_label)
        outer.addWidget(card)

        # ---- Scrollable Presets + Fine-Tune Sliders ------------------------
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(2, 2, 2, 6)
        body_lay.setSpacing(8)

        # 3-column Voice Preset Grid
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)
        for idx, preset in enumerate(voice_changer.VOICE_PRESETS):
            btn = QPushButton(f"{preset.icon}\n{preset.name}")
            btn.setMinimumHeight(66)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"{preset.name}\n{preset.summary}")
            btn.clicked.connect(lambda _c=False, k=preset.key: self.set_voice_preset(k))
            self._vc_preset_buttons[preset.key] = btn
            row, col = divmod(idx, 3)
            grid.addWidget(btn, row, col)
        body_lay.addWidget(grid_host)

        # Fine-Tune DSP Sliders Card
        tune_card = QFrame()
        tune_card.setObjectName("panel")
        tune_lay = QVBoxLayout(tune_card)
        tune_lay.setContentsMargins(10, 8, 10, 8)
        tune_lay.setSpacing(5)
        tune_hdr = QLabel("Fine-Tune Voice FX")
        tune_hdr.setObjectName("sectionTitle")
        tune_lay.addWidget(tune_hdr)

        self._vc_sliders: dict[str, tuple[QSlider, QLabel]] = {}

        def _add_slider(key: str, label_text: str, lo: int, hi: int, tip: str) -> None:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            lbl = QLabel(label_text)
            lbl.setFixedWidth(92)
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.setToolTip(tip)
            val_lbl = QLabel("0")
            val_lbl.setObjectName("muted")
            val_lbl.setFixedWidth(48)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            sl.valueChanged.connect(lambda _v, k=key: self._vc_slider_changed(k))
            row.addWidget(lbl)
            row.addWidget(sl, 1)
            row.addWidget(val_lbl)
            tune_lay.addLayout(row)
            self._vc_sliders[key] = (sl, val_lbl)

        _add_slider("pitch", "Pitch", -24, 24, "Pitch shift in semitones (-12 to +12)")
        _add_slider("reverb", "Reverb", 0, 100, "Studio / hall reverb wetness (reusable for Karaoke)")
        _add_slider("room", "Room Size", 10, 98, "Reverb room size (small booth to grand cathedral)")
        _add_slider("echo", "Echo", 0, 95, "Echo / delay intensity")
        _add_slider("delay", "Echo Delay", 20, 600, "Echo delay time in milliseconds")
        _add_slider("feedback", "Echo Tail", 0, 78, "Echo feedback / repeats")
        _add_slider("chorus", "Doubler", 0, 100, "Lush vocal chorus & doubling width")
        _add_slider("robot", "Robot", 0, 100, "Ring-modulation android / cyber voice depth")
        _add_slider("robot_hz", "Robot Tone", 20, 180, "Robot ring-modulator frequency (Hz)")
        _add_slider("radio", "Radio / PA", 0, 100, "Walkie-talkie band-pass & megaphone drive")
        _add_slider("alien", "Alien LFO", 0, 100, "Extraterrestrial pitch & tremolo wobble")
        _add_slider("mix", "Effect Mix", 0, 100, "Global wet/dry blend")

        body_lay.addWidget(tune_card)
        body_lay.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self._sync_voice_changer_ui()
        return page

    # ------------------------------------------------------------ UI syncing
    def _sync_voice_changer_ui(self) -> None:
        vc = self.project.audio.voice_changer
        active = voice_changer.voice_changer_active(vc)
        if active and vc.preset not in ("off", "custom"):
            self._vc_last_active_preset = vc.preset

        if hasattr(self, "vc_settings_combo"):
            self._vc_ui_syncing = True
            try:
                key = vc.preset if active else "off"
                idx = self.vc_settings_combo.findData(key)
                if idx >= 0:
                    self.vc_settings_combo.setCurrentIndex(idx)
            finally:
                self._vc_ui_syncing = False

        if not hasattr(self, "vc_enable_btn"):
            return

        self._vc_ui_syncing = True
        try:
            if hasattr(self, "vc_mic_btn"):
                mic_on = bool(getattr(self, "audio_on", False))
                self.vc_mic_btn.setChecked(mic_on)
                self.vc_mic_btn.setText("Mic On" if mic_on else "Mic Off")

            self.vc_enable_btn.setChecked(active)
            self.vc_enable_btn.setText("Active" if active else "Off")

            selected_key = vc.preset if active else "off"
            if selected_key != getattr(self, "_vc_last_styled_key", None):
                self._vc_last_styled_key = selected_key
                for preset in voice_changer.VOICE_PRESETS:
                    btn = self._vc_preset_buttons.get(preset.key)
                    if btn is None:
                        continue
                    is_selected = selected_key == preset.key
                    btn.setStyleSheet(_voice_card_style(preset.color, active=is_selected))

            def _set(key: str, raw: int, text: str) -> None:
                entry = self._vc_sliders.get(key)
                if entry is not None:
                    sl, lbl = entry
                    sl.setValue(int(raw))
                    lbl.setText(text)

            st = float(vc.pitch_semitones)
            _set("pitch", int(round(st * 2.0)), f"{st:+.1f} st" if abs(st) >= 0.05 else "0.0 st")
            _set("reverb", int(round(vc.reverb_level * 100)), f"{int(round(vc.reverb_level * 100))}%")
            _set("room", int(round(vc.reverb_room * 100)), f"{int(round(vc.reverb_room * 100))}%")
            _set("echo", int(round(vc.echo_intensity * 100)), f"{int(round(vc.echo_intensity * 100))}%")
            _set("delay", int(vc.echo_delay_ms), f"{int(vc.echo_delay_ms)} ms")
            _set("feedback", int(round(vc.echo_feedback * 100)), f"{int(round(vc.echo_feedback * 100))}%")
            _set("chorus", int(round(vc.chorus_depth * 100)), f"{int(round(vc.chorus_depth * 100))}%")
            _set("robot", int(round(vc.robot_depth * 100)), f"{int(round(vc.robot_depth * 100))}%")
            _set("robot_hz", int(round(vc.robot_hz)), f"{int(round(vc.robot_hz))} Hz")
            _set("radio", int(round(vc.radio_amount * 100)), f"{int(round(vc.radio_amount * 100))}%")
            _set("alien", int(round(vc.alien_lfo * 100)), f"{int(round(vc.alien_lfo * 100))}%")
            _set("mix", int(round(vc.mix * 100)), f"{int(round(vc.mix * 100))}%")

            if not active:
                self.vc_status_label.setText("Natural voice (0% CPU) · Alt+Shift+V to toggle")
            else:
                preset_obj = voice_changer.PRESET_BY_KEY.get(vc.preset)
                name = f"{preset_obj.icon} {preset_obj.name}" if preset_obj else "🎛️ Custom Voice"
                if not getattr(self, "audio_on", False):
                    self.vc_status_label.setText(f"{name} ready — enable Mic to hear on stream & virtual mic")
                else:
                    self.vc_status_label.setText(f"{name} — live on mic, stream & virtual mic")
        finally:
            self._vc_ui_syncing = False

    # ------------------------------------------------------------ live actions
    def _apply_voice_changer_live(self) -> None:
        eng = getattr(self, "engine", None)
        if eng is not None and not getattr(eng, "_stopped", False):
            eng.update_voice_changer()
        self._sync_voice_changer_ui()
        self._mark_dirty()

    def set_voice_preset(self, preset_key: str) -> bool:
        """Select one of the 12 built-in Voice Changer presets (or ``off``)."""
        clean = (preset_key or "off").strip().lower()
        vc = self.project.audio.voice_changer
        if clean != "off" and clean not in voice_changer.PRESET_BY_KEY:
            # Allow matching by display name
            matched = next(
                (p.key for p in voice_changer.VOICE_PRESETS if p.name.lower() == clean),
                None,
            )
            if matched is None:
                return False
            clean = matched
        preset = voice_changer.apply_preset_to_config(vc, clean)
        if preset.key != "off":
            self._vc_last_active_preset = preset.key
        self._apply_voice_changer_live()
        return True

    def toggle_voice_changer(self) -> bool:
        """Toggle Voice Changer between Off and the last active preset/custom voice."""
        vc = self.project.audio.voice_changer
        if voice_changer.voice_changer_active(vc):
            vc.enabled = False
        else:
            if vc.preset == "off":
                target = getattr(self, "_vc_last_active_preset", "studio_vocal") or "studio_vocal"
                voice_changer.apply_preset_to_config(vc, target)
            else:
                vc.enabled = True
        self._apply_voice_changer_live()
        return voice_changer.voice_changer_active(vc)

    def _vc_mic_clicked(self, checked: bool) -> None:
        if self._vc_ui_syncing:
            return
        if hasattr(self, "audio_check"):
            self.audio_check.setChecked(bool(checked))
        elif hasattr(self, "_toggle_audio"):
            self._toggle_audio(bool(checked))

    def _vc_enable_clicked(self, checked: bool) -> None:
        if self._vc_ui_syncing:
            return
        vc = self.project.audio.voice_changer
        if checked:
            if vc.preset == "off":
                target = getattr(self, "_vc_last_active_preset", "studio_vocal") or "studio_vocal"
                voice_changer.apply_preset_to_config(vc, target)
            else:
                vc.enabled = True
        else:
            vc.enabled = False
        self._apply_voice_changer_live()

    def _vc_slider_changed(self, key: str) -> None:
        if self._vc_ui_syncing:
            return
        vc = self.project.audio.voice_changer
        sl, _lbl = self._vc_sliders[key]
        val = sl.value()
        if key == "pitch":
            vc.pitch_semitones = val / 2.0
        elif key == "reverb":
            vc.reverb_level = val / 100.0
        elif key == "room":
            vc.reverb_room = val / 100.0
        elif key == "echo":
            vc.echo_intensity = val / 100.0
        elif key == "delay":
            vc.echo_delay_ms = int(val)
        elif key == "feedback":
            vc.echo_feedback = val / 100.0
        elif key == "chorus":
            vc.chorus_depth = val / 100.0
        elif key == "robot":
            vc.robot_depth = val / 100.0
        elif key == "robot_hz":
            vc.robot_hz = float(val)
        elif key == "radio":
            vc.radio_amount = val / 100.0
        elif key == "alien":
            vc.alien_lfo = val / 100.0
        elif key == "mix":
            vc.mix = val / 100.0
        vc.enabled = True
        vc.preset = "custom"
        self._apply_voice_changer_live()

    def _vc_settings_combo_changed(self) -> None:
        if getattr(self, "_vc_ui_syncing", False):
            return
        key = str(self.vc_settings_combo.currentData() or "off")
        if key == "custom":
            self.project.audio.voice_changer.enabled = True
            self.project.audio.voice_changer.preset = "custom"
            self._apply_voice_changer_live()
        else:
            self.set_voice_preset(key)
