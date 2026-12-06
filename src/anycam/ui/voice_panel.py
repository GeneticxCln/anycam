"""Live Studio Voice Changer UI panel (24-voice preset grid, Hear Myself monitor & DSP sliders)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import config, voice_changer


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
    """Studio Voice Changer UI with 24 live presets, Hear Myself monitor, and DSP sliders."""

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
        card_lay.setSpacing(6)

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
        self.vc_enable_btn.setFixedWidth(70)
        self.vc_enable_btn.setToolTip("Toggle Voice Changer on or off (Alt+Shift+V)")
        self.vc_enable_btn.clicked.connect(self._vc_enable_clicked)
        hdr.addWidget(self.vc_enable_btn)

        self.vc_reset_btn = QPushButton("Natural")
        self.vc_reset_btn.setToolTip("Reset voice to clean natural passthrough")
        self.vc_reset_btn.clicked.connect(lambda: self.set_voice_preset("off"))
        hdr.addWidget(self.vc_reset_btn)
        card_lay.addLayout(hdr)

        # Dedicated low-latency "Hear Myself" + instant "Test Voice" audition row
        mon_row = QHBoxLayout()
        mon_row.setContentsMargins(0, 0, 0, 0)
        mon_row.setSpacing(6)

        self.vc_hear_btn = QPushButton("🎧 Hear Myself (Off)")
        self.vc_hear_btn.setCheckable(True)
        self.vc_hear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.vc_hear_btn.setToolTip(
            "Hear your own live transformed voice in headphones (low-latency voice-only monitor; "
            "use headphones to prevent speaker feedback)"
        )
        self.vc_hear_btn.clicked.connect(self._vc_hear_self_clicked)
        mon_row.addWidget(self.vc_hear_btn, 1)

        self.vc_test_btn = QPushButton("🔊 Test Voice")
        self.vc_test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.vc_test_btn.setToolTip(
            "Play a short vocal test phrase through the live Voice Changer DSP to preview this voice"
        )
        self.vc_test_btn.clicked.connect(self._vc_test_voice_clicked)
        mon_row.addWidget(self.vc_test_btn)
        card_lay.addLayout(mon_row)

        # Inline Microphone Picker + Live Input Level Meter so you always see signal
        mic_row = QHBoxLayout()
        mic_row.setContentsMargins(0, 0, 0, 0)
        mic_row.setSpacing(6)
        mic_lbl = QLabel("Mic")
        mic_lbl.setObjectName("muted")
        mic_row.addWidget(mic_lbl)

        self.vc_mic_combo = QComboBox()
        self.vc_mic_combo.setToolTip("Select which microphone feeds the Voice Changer")
        self._vc_populate_mic_combo()
        self.vc_mic_combo.currentIndexChanged.connect(self._vc_mic_device_changed)
        mic_row.addWidget(self.vc_mic_combo, 1)
        card_lay.addLayout(mic_row)

        meter_row = QHBoxLayout()
        meter_row.setContentsMargins(0, 0, 0, 0)
        meter_row.setSpacing(6)
        meter_lbl = QLabel("Input")
        meter_lbl.setObjectName("muted")
        meter_row.addWidget(meter_lbl)

        self.vc_mic_meter = QProgressBar()
        self.vc_mic_meter.setRange(-60, 0)
        self.vc_mic_meter.setValue(-60)
        self.vc_mic_meter.setTextVisible(False)
        self.vc_mic_meter.setFixedHeight(8)
        meter_row.addWidget(self.vc_mic_meter, 1)

        self.vc_mic_db_label = QLabel("-∞ dB")
        self.vc_mic_db_label.setObjectName("muted")
        self.vc_mic_db_label.setFixedWidth(48)
        self.vc_mic_db_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        meter_row.addWidget(self.vc_mic_db_label)
        card_lay.addLayout(meter_row)

        self.vc_status_label = QLabel("Natural voice (0% CPU) · Alt+Shift+V to toggle")
        self.vc_status_label.setObjectName("muted")
        self.vc_status_label.setWordWrap(True)
        card_lay.addWidget(self.vc_status_label)
        outer.addWidget(card)

        # ---- Live Search Filter for 24 Voices ------------------------------
        self.vc_search_edit = QLineEdit()
        self.vc_search_edit.setPlaceholderText("Filter 24 voices…")
        self.vc_search_edit.setClearButtonEnabled(True)
        self.vc_search_edit.textChanged.connect(self._vc_filter_presets)
        outer.addWidget(self.vc_search_edit)

        # ---- Scrollable Presets + Fine-Tune Sliders ------------------------
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(2, 2, 2, 6)
        body_lay.setSpacing(8)

        # 3-column Voice Preset Grid (24 voices = 8 crisp rows of 3)
        grid_host = QWidget()
        self._vc_grid = QGridLayout(grid_host)
        self._vc_grid.setContentsMargins(0, 0, 0, 0)
        self._vc_grid.setHorizontalSpacing(6)
        self._vc_grid.setVerticalSpacing(6)
        for idx, preset in enumerate(voice_changer.VOICE_PRESETS):
            btn = QPushButton(f"{preset.icon}\n{preset.name}")
            btn.setMinimumHeight(64)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"{preset.name}\n{preset.summary}")
            btn.clicked.connect(lambda _c=False, k=preset.key: self.set_voice_preset(k))
            self._vc_preset_buttons[preset.key] = btn
            row, col = divmod(idx, 3)
            self._vc_grid.addWidget(btn, row, col)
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
        _add_slider("tone", "Tone", -100, 100, "Dark / Underwater low-pass (-100%) to Bright air (+100%)")
        _add_slider("reverb", "Reverb", 0, 100, "Studio / hall reverb wetness (reusable for Karaoke)")
        _add_slider("room", "Room Size", 10, 98, "Reverb room size (small booth to grand cathedral)")
        _add_slider("echo", "Echo", 0, 95, "Echo / delay intensity")
        _add_slider("delay", "Echo Delay", 20, 600, "Echo delay time in milliseconds")
        _add_slider("feedback", "Echo Tail", 0, 78, "Echo feedback / repeats")
        _add_slider("chorus", "Doubler", 0, 100, "Lush vocal chorus & doubling width")
        _add_slider("flanger", "Flanger", 0, 100, "Metallic sweeping flanger (Cyborg, Demon, Ghost, Trooper)")
        _add_slider("robot", "Robot", 0, 100, "Ring-modulation android / cyber voice depth")
        _add_slider("robot_hz", "Robot Tone", 20, 180, "Robot ring-modulator frequency (Hz)")
        _add_slider("radio", "Radio / PA", 0, 100, "Walkie-talkie band-pass & megaphone drive")
        _add_slider("bitcrush", "8-Bit Crush", 0, 100, "Retro console bitcrusher & sample-rate crunch")
        _add_slider("alien", "Alien LFO", 0, 100, "Extraterrestrial pitch & tremolo wobble")
        _add_slider("mix", "Effect Mix", 0, 100, "Global wet/dry blend")

        body_lay.addWidget(tune_card)
        body_lay.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self._sync_voice_changer_ui()
        return page

    # ------------------------------------------------------------ UI syncing
    def _vc_populate_mic_combo(self) -> None:
        combo = getattr(self, "vc_mic_combo", None)
        if combo is None:
            return
        combo.blockSignals(True)
        try:
            combo.clear()
            sources = [s for s in config.list_audio_sources() if not s.is_monitor]
            for source in sources:
                label = source.description or source.name
                combo.addItem(label, source.name)
            current = self.project.audio.mic_device or config.microphone()
            self._vc_default_mic = current
            idx = combo.findData(current)
            if idx >= 0:
                combo.setCurrentIndex(idx)
        finally:
            combo.blockSignals(False)

    def _poll_voice_meter(self, levels: dict) -> None:
        meter = getattr(self, "vc_mic_meter", None)
        lbl = getattr(self, "vc_mic_db_label", None)
        if meter is None:
            return
        peak = float(levels.get("mic", (-100.0, -100.0))[0])
        clamped = int(max(-60.0, min(0.0, peak)))
        meter.setValue(clamped)
        if lbl is not None:
            lbl.setText(f"{clamped} dB" if peak > -59.5 else "-∞ dB")

    def _vc_filter_presets(self, text: str = "") -> None:
        grid = getattr(self, "_vc_grid", None)
        if grid is None:
            return
        query = (text or "").strip().lower()
        # Reflow visible buttons cleanly in 3 columns with zero blank gaps
        for btn in self._vc_preset_buttons.values():
            grid.removeWidget(btn)
        pos = 0
        for preset in voice_changer.VOICE_PRESETS:
            btn = self._vc_preset_buttons.get(preset.key)
            if btn is None:
                continue
            show = (not query or query in preset.name.lower()
                    or query in preset.key.lower() or query in preset.summary.lower())
            btn.setVisible(show)
            if show:
                row, col = divmod(pos, 3)
                grid.addWidget(btn, row, col)
                pos += 1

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
            mic_on = bool(getattr(self, "audio_on", False)) and not bool(self.project.audio.mic_muted)
            if hasattr(self, "vc_mic_btn"):
                self.vc_mic_btn.setChecked(mic_on)
                self.vc_mic_btn.setText("Mic On" if mic_on else "Mic Off")

            hear_self = bool(getattr(vc, "hear_self", False))
            if hasattr(self, "vc_hear_btn"):
                self.vc_hear_btn.setChecked(hear_self)
                self.vc_hear_btn.setText(
                    "🎧 Hearing Myself (Live)" if hear_self else "🎧 Hear Myself (Off)"
                )

            if hasattr(self, "vc_mic_combo"):
                target_mic = self.project.audio.mic_device or getattr(self, "_vc_default_mic", "")
                idx = self.vc_mic_combo.findData(target_mic)
                if idx >= 0 and self.vc_mic_combo.currentIndex() != idx:
                    self.vc_mic_combo.setCurrentIndex(idx)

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
            tone_pct = int(round(float(getattr(vc, "tone", 0.0)) * 100))
            _set("tone", tone_pct, f"{tone_pct:+d}%" if tone_pct != 0 else "0%")
            _set("reverb", int(round(vc.reverb_level * 100)), f"{int(round(vc.reverb_level * 100))}%")
            _set("room", int(round(vc.reverb_room * 100)), f"{int(round(vc.reverb_room * 100))}%")
            _set("echo", int(round(vc.echo_intensity * 100)), f"{int(round(vc.echo_intensity * 100))}%")
            _set("delay", int(vc.echo_delay_ms), f"{int(vc.echo_delay_ms)} ms")
            _set("feedback", int(round(vc.echo_feedback * 100)), f"{int(round(vc.echo_feedback * 100))}%")
            _set("chorus", int(round(vc.chorus_depth * 100)), f"{int(round(vc.chorus_depth * 100))}%")
            fl_pct = int(round(float(getattr(vc, "flanger_depth", 0.0)) * 100))
            _set("flanger", fl_pct, f"{fl_pct}%")
            _set("robot", int(round(vc.robot_depth * 100)), f"{int(round(vc.robot_depth * 100))}%")
            _set("robot_hz", int(round(vc.robot_hz)), f"{int(round(vc.robot_hz))} Hz")
            _set("radio", int(round(vc.radio_amount * 100)), f"{int(round(vc.radio_amount * 100))}%")
            bc_pct = int(round(float(getattr(vc, "bitcrush", 0.0)) * 100))
            _set("bitcrush", bc_pct, f"{bc_pct}%")
            _set("alien", int(round(vc.alien_lfo * 100)), f"{int(round(vc.alien_lfo * 100))}%")
            _set("mix", int(round(vc.mix * 100)), f"{int(round(vc.mix * 100))}%")

            eng = getattr(self, "engine", None)
            rep = getattr(eng, "report", None) if eng is not None else None
            mon_err = str(getattr(rep, "voice_monitor_error", "") or "")
            mon_ok = str(getattr(rep, "voice_monitor", "") or "")
            master_mon = str(getattr(rep, "audio_monitor", "") or "")

            if hear_self and mon_err:
                self.vc_status_label.setText(f"⚠ {mon_err}")
            elif not active:
                if hear_self and mon_ok:
                    self.vc_status_label.setText(f"🎧 Hearing natural voice ({mon_ok}) · pick a voice below!")
                elif master_mon:
                    self.vc_status_label.setText("Natural voice (0% CPU) · Master Monitor active — pick any voice below")
                else:
                    self.vc_status_label.setText("Natural voice (0% CPU) · Click 'Hear Myself' or 'Test Voice'")
            else:
                preset_obj = voice_changer.PRESET_BY_KEY.get(vc.preset)
                name = f"{preset_obj.icon} {preset_obj.name}" if preset_obj else "🎛️ Custom Voice"
                if not mic_on:
                    self.vc_status_label.setText(f"{name} ready — click 'Mic On' or 'Hear Myself' to listen live")
                elif hear_self and mon_ok:
                    self.vc_status_label.setText(f"{name} · 🎧 live ({mon_ok})")
                elif master_mon:
                    self.vc_status_label.setText(f"{name} · 🎧 live via Master Monitor")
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
        if hasattr(self, "_sync_karaoke_ui"):
            self._sync_karaoke_ui()
        self._mark_dirty()

    def set_voice_monitor(self, enabled: bool) -> bool:
        """Turn live low-latency 'Hear Myself' headphone monitoring on or off."""
        want = bool(enabled)
        vc = self.project.audio.voice_changer
        vc.hear_self = want
        self._mark_dirty()
        if want:
            if bool(self.project.audio.mic_muted):
                # Unmute live in-place (zero camera freeze) so Hear Myself works immediately
                if hasattr(self, "mute_check"):
                    self.mute_check.setChecked(False)
                elif hasattr(self, "_mic_mute_changed"):
                    self._mic_mute_changed(False)
                else:
                    self.project.audio.mic_muted = False
            if not bool(getattr(self, "audio_on", False)):
                # Auto-enable the microphone so 1 click on "Hear Myself" works immediately!
                if hasattr(self, "audio_check"):
                    self.audio_check.setChecked(True)
                elif hasattr(self, "_toggle_audio"):
                    self._toggle_audio(True)
        eng = getattr(self, "engine", None)
        if eng is None and want and not getattr(self, "headless", False) and hasattr(self, "start_engine"):
            self.start_engine()
            eng = getattr(self, "engine", None)
        ok = False
        if eng is not None and not getattr(eng, "_stopped", False) and hasattr(eng, "set_voice_monitor"):
            ok = bool(eng.set_voice_monitor(want))
        if not want and not self.project.audio.monitor_device and hasattr(self, "monitor_combo"):
            # Keep Settings -> Audio Master Monitor combo synced without triggering a rebuild
            idx = self.monitor_combo.findData("")
            if idx >= 0 and self.monitor_combo.currentIndex() != idx:
                self.monitor_combo.blockSignals(True)
                try:
                    self.monitor_combo.setCurrentIndex(idx)
                finally:
                    self.monitor_combo.blockSignals(False)
        self._sync_voice_changer_ui()
        return ok

    def set_voice_preset(self, preset_key: str) -> bool:
        """Select one of the 24 built-in Voice Changer presets (or ``off``)."""
        clean = (preset_key or "off").strip().lower()
        vc = self.project.audio.voice_changer
        if clean != "off" and clean not in voice_changer.PRESET_BY_KEY:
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
        want_on = bool(checked)
        eng = getattr(self, "engine", None)
        # When the mic is already wired into the live engine, mute/unmute in-place
        # (0 ms, ZERO pipeline rebuild, ZERO camera freeze!).
        if eng is not None and not getattr(eng, "_stopped", False) and getattr(eng, "mic_volume", None) is not None:
            if hasattr(self, "mute_check"):
                self.mute_check.setChecked(not want_on)
            elif hasattr(self, "_mic_mute_changed"):
                self._mic_mute_changed(not want_on)
            else:
                self.project.audio.mic_muted = not want_on
                eng.set_mic_muted(not want_on)
            self._sync_voice_changer_ui()
            if hasattr(self, "_status"):
                self._status("Microphone live" if want_on else "Microphone muted")
            return
        if want_on:
            self.project.audio.mic_muted = False
            if hasattr(self, "mute_check"):
                self.mute_check.blockSignals(True)
                self.mute_check.setChecked(False)
                self.mute_check.blockSignals(False)
            if not bool(getattr(self, "audio_on", False)):
                if hasattr(self, "audio_check"):
                    self.audio_check.setChecked(True)
                elif hasattr(self, "_toggle_audio"):
                    self._toggle_audio(True)
        else:
            if hasattr(self, "mute_check"):
                self.mute_check.setChecked(True)
            elif hasattr(self, "_mic_mute_changed"):
                self._mic_mute_changed(True)
            else:
                self.project.audio.mic_muted = True
        self._sync_voice_changer_ui()

    def _vc_hear_self_clicked(self, checked: bool) -> None:
        if self._vc_ui_syncing:
            return
        self.set_voice_monitor(bool(checked))

    def _vc_test_voice_clicked(self) -> None:
        device = str(getattr(self.project.audio, "monitor_device", "") or "")
        ok = voice_changer.audition_voice_preset(self.project.audio.voice_changer, device=device)
        if ok and hasattr(self, "_status"):
            vc = self.project.audio.voice_changer
            preset = voice_changer.PRESET_BY_KEY.get(vc.preset)
            label = preset.name if (preset is not None and voice_changer.voice_changer_active(vc)) else "Natural"
            self._status(f"Auditioning Voice FX: {label}")

    def _vc_mic_device_changed(self, _index: int) -> None:
        if self._vc_ui_syncing:
            return
        combo = getattr(self, "vc_mic_combo", None)
        if combo is None:
            return
        dev = str(combo.currentData() or "")
        self.project.audio.mic_device = dev
        # Keep Settings -> Audio microphone dropdown in sync
        if hasattr(self, "mic_combo"):
            idx = self.mic_combo.findData(dev)
            if idx >= 0 and self.mic_combo.currentIndex() != idx:
                self.mic_combo.blockSignals(True)
                try:
                    self.mic_combo.setCurrentIndex(idx)
                finally:
                    self.mic_combo.blockSignals(False)
        self._mark_dirty()
        if self.engine is not None and bool(getattr(self, "audio_on", False)):
            self.restart_engine()
        self._sync_voice_changer_ui()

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
        elif key == "tone":
            vc.tone = val / 100.0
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
        elif key == "flanger":
            vc.flanger_depth = val / 100.0
        elif key == "robot":
            vc.robot_depth = val / 100.0
        elif key == "robot_hz":
            vc.robot_hz = float(val)
        elif key == "radio":
            vc.radio_amount = val / 100.0
        elif key == "bitcrush":
            vc.bitcrush = val / 100.0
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
