"""The Audio tab: microphone, desktop audio and media."""
from __future__ import annotations



from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QProgressBar, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from .. import config
from ..engine import audio_helpers
from .theme import STYLE  # noqa: F401
from .layout_history import LayoutHistory  # noqa: F401
from .preview import PreviewWidget, _PreviewOverlay  # noqa: F401
from .dialogs import CameraGridDialog, OverlayDialog, _slider_row  # noqa: F401


class AudioPanelMixin:
    """The Audio tab: microphone, desktop audio and media."""

    def _audio_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        box = QGroupBox("Microphone")
        grid = QGridLayout(box)
        self.audio_check = QCheckBox("Include microphone in recordings and streams")
        self.audio_check.setChecked(self.audio_on)
        self.audio_check.toggled.connect(self._toggle_audio)
        grid.addWidget(self.audio_check, 0, 0, 1, 2)

        self.mic_combo = QComboBox()
        for source in config.list_audio_sources():
            if source.is_monitor:
                continue
            label = source.description or source.name
            self.mic_combo.addItem(label, source.name)
        current = self.project.audio.mic_device or config.microphone()
        index = self.mic_combo.findData(current)
        if index >= 0:
            self.mic_combo.setCurrentIndex(index)
        self.mic_combo.currentIndexChanged.connect(self._mic_changed)
        grid.addWidget(QLabel("Device"), 1, 0)
        grid.addWidget(self.mic_combo, 1, 1)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self._refresh_mics)
        grid.addWidget(refresh, 1, 2)

        self.mic_gain_slider = QSlider(Qt.Orientation.Horizontal)
        self.mic_gain_slider.setRange(-30, 20)
        self.mic_gain_slider.setValue(int(self.project.audio.mic_gain_db))
        self.mic_gain_slider.valueChanged.connect(self._mic_gain_changed)
        self.mic_gain_label = QLabel(f"{self.project.audio.mic_gain_db:+.0f} dB")
        self.mic_gain_label.setObjectName("accent")
        gain_row = QHBoxLayout()
        gain_row.addWidget(self.mic_gain_slider, 1)
        gain_row.addWidget(self.mic_gain_label)
        grid.addWidget(QLabel("Gain"), 2, 0)
        grid.addLayout(gain_row, 2, 1)

        self.mute_check = QCheckBox("Mute microphone")
        self.mute_check.setChecked(self.project.audio.mic_muted)
        self.mute_check.toggled.connect(self._mic_mute_changed)
        grid.addWidget(self.mute_check, 3, 0, 1, 2)
        self.mic_level_label = QLabel("—")
        self.mic_level_label.setObjectName("accent")
        grid.addWidget(QLabel("Level"), 4, 0)
        grid.addWidget(self.mic_level_label, 4, 1)

        # Voice processing (webrtcdsp): steady background noise such as fans,
        # hum and hiss.  Applied to recordings and streams.
        self.denoise_combo = QComboBox()
        for label, value in (("Off", "off"), ("Low", "low"), ("Moderate", "moderate"),
                             ("High", "high"), ("Very high", "very-high")):
            self.denoise_combo.addItem(label, value)
        index = self.denoise_combo.findData(self.project.audio.mic_denoise)
        self.denoise_combo.setCurrentIndex(index if index >= 0 else 0)
        self.denoise_combo.setToolTip(
            "Removes steady background noise (fans, hum, hiss) from the "
            "microphone. Higher levels remove more but can colour the voice.")
        self.denoise_combo.currentIndexChanged.connect(self._mic_processing_changed)
        grid.addWidget(QLabel("Noise suppression"), 5, 0)
        grid.addWidget(self.denoise_combo, 5, 1)
        self.auto_gain_check = QCheckBox("Automatic gain (even out loud and quiet speech)")
        self.auto_gain_check.setChecked(self.project.audio.mic_auto_gain)
        self.auto_gain_check.toggled.connect(self._mic_processing_changed)
        grid.addWidget(self.auto_gain_check, 6, 0, 1, 2)
        self.echo_cancel_check = QCheckBox("Echo cancellation (remove speaker playback from mic)")
        self.echo_cancel_check.setChecked(bool(getattr(self.project.audio, "mic_echo_cancel", False)))
        self.echo_cancel_check.setEnabled(audio_helpers.echo_cancel_available())
        self.echo_cancel_check.setToolTip(
            "Uses WebRTC acoustic echo cancellation to suppress speaker output picked up by the microphone.")
        self.echo_cancel_check.toggled.connect(self._mic_processing_changed)
        grid.addWidget(self.echo_cancel_check, 7, 0, 1, 2)
        self.transient_denoise_check = QCheckBox("Transient & keyboard click suppression")
        self.transient_denoise_check.setChecked(
            bool(getattr(self.project.audio, "mic_neural_denoise", False)))
        self.transient_denoise_check.setToolTip(
            "Suppresses sharp impulsive noises (keyboard clicks, mouse clicks, desk taps) "
            "using real-time spectral + transient filtering.")
        self.transient_denoise_check.toggled.connect(self._mic_processing_changed)
        grid.addWidget(self.transient_denoise_check, 8, 0, 1, 2)
        layout.addWidget(box)
        layout.addWidget(self._mixer_group())
        layout.addWidget(self._sync_group())
        layout.addWidget(self._outputs_group())
        layout.addWidget(self._virtual_speaker_group())

        layout.addStretch(1)
        return page

    # ----------------------------------------------------------- the mixer
    METER_INPUTS = (("mic", "Microphone"), ("desktop", "Desktop"), ("media", "Music"),
                    ("master", "Output"))

    def _mixer_group(self) -> QGroupBox:
        box = QGroupBox("Mixer")
        grid = QGridLayout(box)
        self.meter_bars: dict[str, QProgressBar] = {}
        for row, (key, label) in enumerate(self.METER_INPUTS):
            bar = QProgressBar()
            bar.setRange(-60, 0)
            bar.setValue(-60)
            bar.setTextVisible(False)
            bar.setMaximumHeight(10)
            bar.setAccessibleName(f"{label} level")
            self.meter_bars[key] = bar
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(bar, row, 1)
        self.dynamics_combo = QComboBox()
        for key, label in audio_helpers.DYNAMICS_LABELS.items():
            self.dynamics_combo.addItem(label, key)
        self.dynamics_combo.setCurrentIndex(max(0, self.dynamics_combo.findData(
            self.project.audio.mic_dynamics)))
        self.dynamics_combo.setToolTip(
            "Noise gate silences the room between words; the compressor evens out loud peaks")
        self.dynamics_combo.currentIndexChanged.connect(self._voice_fx_changed)
        self.eq_combo = QComboBox()
        for key, label in audio_helpers.EQ_LABELS.items():
            self.eq_combo.addItem(label, key)
        self.eq_combo.setCurrentIndex(max(0, self.eq_combo.findData(self.project.audio.mic_eq)))
        self.eq_combo.currentIndexChanged.connect(self._voice_fx_changed)

        from .. import voice_changer

        self.vc_settings_combo = QComboBox()
        for preset in voice_changer.VOICE_PRESETS:
            self.vc_settings_combo.addItem(f"{preset.icon} {preset.name}", preset.key)
        self.vc_settings_combo.addItem("🎛️ Custom", "custom")
        vc_cfg = self.project.audio.voice_changer
        vc_key = vc_cfg.preset if voice_changer.voice_changer_active(vc_cfg) else "off"
        self.vc_settings_combo.setCurrentIndex(max(0, self.vc_settings_combo.findData(vc_key)))
        self.vc_settings_combo.setToolTip("Live microphone Voice Changer preset (also in the SFX → Voice FX tab)")
        self.vc_settings_combo.currentIndexChanged.connect(self._vc_settings_combo_changed)

        row = len(self.METER_INPUTS)
        grid.addWidget(QLabel("Gate / compressor"), row, 0)
        grid.addWidget(self.dynamics_combo, row, 1)
        grid.addWidget(QLabel("Equaliser"), row + 1, 0)
        grid.addWidget(self.eq_combo, row + 1, 1)
        grid.addWidget(QLabel("Voice changer"), row + 2, 0)
        grid.addWidget(self.vc_settings_combo, row + 2, 1)
        return box

    def _sync_group(self) -> QGroupBox:
        box = QGroupBox("Sync offset (hold audio back)")
        grid = QGridLayout(box)
        self.delay_spins: dict[str, QSpinBox] = {}
        for row, (key, label) in enumerate((("mic_delay_ms", "Microphone"),
                                            ("desktop_delay_ms", "Desktop"),
                                            ("media_delay_ms", "Music"))):
            spin = QSpinBox()
            spin.setRange(0, audio_helpers.MAX_DELAY_MS)
            spin.setSingleStep(10)
            spin.setSuffix(" ms")
            spin.setKeyboardTracking(False)
            spin.setValue(int(getattr(self.project.audio, key)))
            spin.valueChanged.connect(lambda value, field=key: self._audio_delay_changed(field, value))
            self.delay_spins[key] = spin
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(spin, row, 1)
        return box

    def _outputs_group(self) -> QGroupBox:
        box = QGroupBox("Audio outputs")
        grid = QGridLayout(box)
        self.monitor_combo = QComboBox()
        self.monitor_combo.addItem("Off", "")
        self.monitor_combo.addItem("Default output", "default")
        for sink in config.list_audio_sinks():
            self.monitor_combo.addItem(sink.description or sink.name, sink.name)
        self.monitor_combo.setCurrentIndex(max(0, self.monitor_combo.findData(
            self.project.audio.monitor_device)))
        self.monitor_combo.setToolTip("Listen to the mix (what stream viewers hear)")
        self.monitor_combo.currentIndexChanged.connect(self._audio_outputs_changed)
        self.virtual_mic_check = QCheckBox(
            f"Virtual microphone (\u201c{audio_helpers.VIRTUAL_MIC_NAME}\u201d for other apps)")
        self.virtual_mic_check.setChecked(self.project.audio.virtual_mic)
        self.virtual_mic_check.toggled.connect(self._virtual_mic_toggled)

        from ..engine.outputs.vmic import VIRTUAL_MIC_ROUTE_LABELS

        self.vmic_route_combo = QComboBox()
        for key, label in VIRTUAL_MIC_ROUTE_LABELS.items():
            self.vmic_route_combo.addItem(label, key)
        cur_route = getattr(self.project.audio, "virtual_mic_route", "no_desktop") or "no_desktop"
        self.vmic_route_combo.setCurrentIndex(max(0, self.vmic_route_combo.findData(cur_route)))
        self.vmic_route_combo.setToolTip(
            "Choose what apps hear on AnyCam Microphone (exclude Desktop audio to prevent call echo)")
        self.vmic_route_combo.currentIndexChanged.connect(self._vmic_route_changed)

        self.vmic_channels_combo = QComboBox()
        self.vmic_channels_combo.addItem("Stereo (2 ch)", 2)
        self.vmic_channels_combo.addItem("Mono (1 ch)", 1)
        cur_ch = 1 if int(getattr(self.project.audio, "virtual_mic_channels", 2) or 2) == 1 else 2
        self.vmic_channels_combo.setCurrentIndex(max(0, self.vmic_channels_combo.findData(cur_ch)))
        self.vmic_channels_combo.setToolTip("Mono is ideal for voice calls; Stereo preserves music width")
        self.vmic_channels_combo.currentIndexChanged.connect(self._vmic_device_changed)

        self.vmic_name_edit = QLineEdit(str(getattr(self.project.audio, "virtual_mic_name", "") or ""))
        self.vmic_name_edit.setPlaceholderText(audio_helpers.VIRTUAL_MIC_NAME)
        self.vmic_name_edit.setToolTip("Display name shown in Discord, Zoom, Meet, OBS, and system settings")
        self.vmic_name_edit.editingFinished.connect(self._vmic_device_changed)

        self.audio_output_note = QLabel("")
        self.audio_output_note.setObjectName("muted")
        self.audio_output_note.setWordWrap(True)
        grid.addWidget(QLabel("Monitor"), 0, 0)
        grid.addWidget(self.monitor_combo, 0, 1)
        grid.addWidget(self.virtual_mic_check, 1, 0, 1, 2)
        grid.addWidget(QLabel("Virtual mic feed"), 2, 0)
        grid.addWidget(self.vmic_route_combo, 2, 1)
        grid.addWidget(QLabel("Virtual mic format"), 3, 0)
        grid.addWidget(self.vmic_channels_combo, 3, 1)
        grid.addWidget(QLabel("Virtual mic name"), 4, 0)
        grid.addWidget(self.vmic_name_edit, 4, 1)
        grid.addWidget(self.audio_output_note, 5, 0, 1, 2)
        return box

    def _virtual_speaker_group(self) -> QGroupBox:
        from ..engine.outputs import vspeaker

        box = QGroupBox("Virtual speaker (per-app stream audio)")
        grid = QGridLayout(box)

        self.virtual_speaker_check = QCheckBox(
            f"Enable \u201c{vspeaker.VIRTUAL_SPEAKER_NAME}\u201d (route selected apps to stream)")
        self.virtual_speaker_check.setChecked(bool(getattr(self.project.audio, "virtual_speaker", False)))
        self.virtual_speaker_check.setToolTip(
            "Creates a dedicated PipeWire/PulseAudio virtual speaker so you can route Game, Chrome, "
            "or Spotify to stream while keeping Discord & pings on your headphones (and zero feedback with Music)")
        self.virtual_speaker_check.toggled.connect(self._virtual_speaker_toggled)
        grid.addWidget(self.virtual_speaker_check, 0, 0, 1, 2)

        self.vspeaker_hear_check = QCheckBox("Hear routed apps locally in headphones / speakers")
        self.vspeaker_hear_check.setChecked(
            bool(getattr(self.project.audio, "virtual_speaker_hear_locally", True)))
        self.vspeaker_hear_check.setToolTip(
            "Forwards audio sent to AnyCam Virtual Speaker straight to your headphones "
            "(auto-paused when Master Monitor is enabled to avoid double audio)")
        self.vspeaker_hear_check.toggled.connect(self._vspeaker_settings_changed)
        grid.addWidget(self.vspeaker_hear_check, 1, 0, 1, 2)

        self.vspeaker_out_combo = QComboBox()
        self.vspeaker_out_combo.addItem("Default hardware speakers", "")
        for sink in config.list_audio_sinks():
            self.vspeaker_out_combo.addItem(sink.description or sink.name, sink.name)
        cur_out = str(getattr(self.project.audio, "virtual_speaker_output_device", "") or "")
        self.vspeaker_out_combo.setCurrentIndex(max(0, self.vspeaker_out_combo.findData(cur_out)))
        self.vspeaker_out_combo.currentIndexChanged.connect(self._vspeaker_settings_changed)
        grid.addWidget(QLabel("Headphones / speakers"), 2, 0)
        grid.addWidget(self.vspeaker_out_combo, 2, 1)

        self.vspeaker_name_edit = QLineEdit(str(getattr(self.project.audio, "virtual_speaker_name", "") or ""))
        self.vspeaker_name_edit.setPlaceholderText(vspeaker.VIRTUAL_SPEAKER_NAME)
        self.vspeaker_name_edit.setToolTip("Display name shown in desktop sound settings and app audio pickers")
        self.vspeaker_name_edit.editingFinished.connect(self._vspeaker_settings_changed)
        grid.addWidget(QLabel("Virtual speaker name"), 3, 0)
        grid.addWidget(self.vspeaker_name_edit, 3, 1)

        app_hdr = QHBoxLayout()
        app_hdr.setContentsMargins(0, 4, 0, 0)
        app_hdr.addWidget(QLabel("Route running apps to stream"))
        app_hdr.addStretch(1)
        self.vspeaker_refresh_btn = QPushButton("Refresh apps")
        self.vspeaker_refresh_btn.setObjectName("widgetActionBtn")
        self.vspeaker_refresh_btn.clicked.connect(self._refresh_vspeaker_apps)
        self.vspeaker_restore_btn = QPushButton("Restore all")
        self.vspeaker_restore_btn.setObjectName("widgetActionBtn")
        self.vspeaker_restore_btn.setToolTip("Move all routed apps back to your hardware speakers")
        self.vspeaker_restore_btn.clicked.connect(self._restore_vspeaker_apps)
        app_hdr.addWidget(self.vspeaker_refresh_btn)
        app_hdr.addWidget(self.vspeaker_restore_btn)
        grid.addLayout(app_hdr, 4, 0, 1, 2)

        self._vspeaker_apps_syncing = False
        self.vspeaker_apps_list = QListWidget()
        self.vspeaker_apps_list.setMaximumHeight(110)
        self.vspeaker_apps_list.setAccessibleName("Apps routed to virtual speaker")
        self.vspeaker_apps_list.itemChanged.connect(self._vspeaker_app_item_changed)
        grid.addWidget(self.vspeaker_apps_list, 5, 0, 1, 2)
        return box

    def _voice_fx_changed(self, *_args) -> None:
        self.project.audio.mic_dynamics = str(self.dynamics_combo.currentData() or "off")
        self.project.audio.mic_eq = str(self.eq_combo.currentData() or "flat")
        self._mark_dirty()
        if self.engine is not None and self.project.audio.mic_enabled:
            reconfigure = getattr(self.engine, "reconfigure_mic", None)
            if not (callable(reconfigure) and reconfigure()):
                self.restart_engine()

    def _audio_delay_changed(self, field: str, value: int) -> None:
        setattr(self.project.audio, field, audio_helpers.delay_ms(value))
        self._mark_dirty()
        if self.engine is not None:
            self.restart_engine()

    def _audio_outputs_changed(self, *_args) -> None:
        new_mon = str(self.monitor_combo.currentData() or "")
        old_mon = str(self.project.audio.monitor_device or "")
        old_vmic = bool(self.project.audio.virtual_mic)
        new_vmic = bool(self.virtual_mic_check.isChecked())
        self.project.audio.monitor_device = new_mon
        self.project.audio.virtual_mic = new_vmic
        self._mark_dirty()
        if self.engine is not None:
            if (old_mon and not new_mon and old_vmic == new_vmic
                    and hasattr(self.engine, "detach_audio_monitor")):
                self.engine.detach_audio_monitor()
                if (bool(getattr(self.project.audio.voice_changer, "hear_self", False))
                        and hasattr(self.engine, "set_voice_monitor")):
                    self.engine.set_voice_monitor(True)
                if hasattr(self, "_sync_voice_changer_ui"):
                    self._sync_voice_changer_ui()
                return
            self.restart_engine()

    def _virtual_mic_toggled(self, checked: bool) -> None:
        if hasattr(self, "toggle_virtual_mic"):
            self.toggle_virtual_mic(bool(checked))
        else:
            self._audio_outputs_changed()

    def _vmic_route_changed(self, *_args) -> None:
        self.project.audio.virtual_mic_route = str(self.vmic_route_combo.currentData() or "no_desktop")
        self._mark_dirty()
        if hasattr(self, "_apply_virtual_mic_settings"):
            self._apply_virtual_mic_settings(device_changed=False)
        elif self.engine is not None and self.project.audio.virtual_mic:
            self.restart_engine()

    def _vmic_device_changed(self, *_args) -> None:
        new_ch = 1 if int(self.vmic_channels_combo.currentData() or 2) == 1 else 2
        new_name = self.vmic_name_edit.text().strip()[:48]
        cur_ch = 1 if int(getattr(self.project.audio, "virtual_mic_channels", 2) or 2) == 1 else 2
        cur_name = str(getattr(self.project.audio, "virtual_mic_name", "") or "").strip()[:48]
        if new_ch == cur_ch and new_name == cur_name:
            return
        self.project.audio.virtual_mic_channels = new_ch
        self.project.audio.virtual_mic_name = new_name
        self._mark_dirty()
        if hasattr(self, "_apply_virtual_mic_settings"):
            self._apply_virtual_mic_settings(device_changed=True)
        elif self.engine is not None and self.project.audio.virtual_mic:
            self.restart_engine()

    def _virtual_speaker_toggled(self, checked: bool) -> None:
        if hasattr(self, "toggle_virtual_speaker"):
            self.toggle_virtual_speaker(bool(checked))
        else:
            self.project.audio.virtual_speaker = bool(checked)
            self._mark_dirty()

    def _vspeaker_settings_changed(self, *_args) -> None:
        new_hear = bool(self.vspeaker_hear_check.isChecked())
        new_out = str(self.vspeaker_out_combo.currentData() or "")
        new_name = self.vspeaker_name_edit.text().strip()[:48]
        cur_hear = bool(getattr(self.project.audio, "virtual_speaker_hear_locally", True))
        cur_out = str(getattr(self.project.audio, "virtual_speaker_output_device", "") or "")
        cur_name = str(getattr(self.project.audio, "virtual_speaker_name", "") or "").strip()[:48]
        if new_hear == cur_hear and new_out == cur_out and new_name == cur_name:
            return
        self.project.audio.virtual_speaker_hear_locally = new_hear
        self.project.audio.virtual_speaker_output_device = new_out
        self.project.audio.virtual_speaker_name = new_name
        self._mark_dirty()
        if self.project.audio.virtual_speaker and self.engine is not None:
            if hasattr(self, "_start_vspeaker_bus"):
                self._start_vspeaker_bus()
            self.restart_engine()

    def _refresh_vspeaker_apps(self) -> None:
        if not hasattr(self, "vspeaker_apps_list"):
            return
        from ..engine.outputs import vspeaker

        bus = getattr(self, "_vspeaker_bus", None)
        sink_name = bus.sink_name if bus is not None else vspeaker.VIRTUAL_SPEAKER_NODE_NAME
        enabled = bool(getattr(self.project.audio, "virtual_speaker", False))
        self._vspeaker_apps_syncing = True
        try:
            self.vspeaker_apps_list.clear()
            apps = vspeaker.list_playback_apps(sink_name) if not getattr(self, "headless", False) else []
            if not apps:
                placeholder = QListWidgetItem(
                    "Enable Virtual Speaker & start playing audio in an app, then click Refresh apps"
                    if not enabled else "No active audio apps detected (play audio in Chrome/Spotify/Game and click Refresh)"
                )
                placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
                self.vspeaker_apps_list.addItem(placeholder)
                return
            for app in apps:
                item = QListWidgetItem(app.label)
                item.setData(Qt.ItemDataRole.UserRole, app.index)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if app.routed_to_virtual else Qt.CheckState.Unchecked
                )
                self.vspeaker_apps_list.addItem(item)
        finally:
            self._vspeaker_apps_syncing = False

    def _vspeaker_app_item_changed(self, item: QListWidgetItem) -> None:
        if getattr(self, "_vspeaker_apps_syncing", False):
            return
        stream_id = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(stream_id, int):
            return
        from ..engine.outputs import vspeaker

        want_virtual = item.checkState() == Qt.CheckState.Checked
        item_label = item.text()
        if want_virtual and not bool(getattr(self.project.audio, "virtual_speaker", False)):
            if hasattr(self, "toggle_virtual_speaker"):
                self.toggle_virtual_speaker(True)
        bus = getattr(self, "_vspeaker_bus", None)
        sink_name = bus.sink_name if bus is not None else vspeaker.VIRTUAL_SPEAKER_NODE_NAME
        if want_virtual:
            ok = vspeaker.route_app_to_sink(stream_id, sink_name)
            if ok:
                self._status(f"Routed {item_label} to AnyCam Virtual Speaker")
        else:
            fallback = (
                str(getattr(self.project.audio, "virtual_speaker_output_device", "") or "").strip()
                or vspeaker.default_hardware_sink(exclude=sink_name)
            )
            if fallback and vspeaker.route_app_to_sink(stream_id, fallback):
                self._status(f"Moved {item_label} back to headphones / speakers")

    def _restore_vspeaker_apps(self) -> None:
        from ..engine.outputs import vspeaker

        bus = getattr(self, "_vspeaker_bus", None)
        sink_name = bus.sink_name if bus is not None else vspeaker.VIRTUAL_SPEAKER_NODE_NAME
        fallback = str(getattr(self.project.audio, "virtual_speaker_output_device", "") or "").strip()
        moved = vspeaker.restore_routed_apps(sink_name, fallback_sink=fallback)
        self._refresh_vspeaker_apps()
        self._status(f"Restored {moved} app(s) to hardware speakers" if moved else "No routed apps to restore")

    def update_audio_meters(self) -> None:
        """Move the mixer bars (and bottom dock LED meters) to the latest levels."""
        bars = getattr(self, "meter_bars", None) or {}
        dock_meters = getattr(self, "dock_meters", None) or {}
        engine = self.engine
        if not bars and not dock_meters:
            return
        levels = engine.audio_levels() if engine is not None else {}
        for key, bar in bars.items():
            peak = levels.get(key, (-100.0, -100.0))[0]
            bar.setValue(int(max(-60.0, min(0.0, peak))))
        for key, meter in dock_meters.items():
            peak = levels.get(key, (-100.0, -100.0))[0]
            meter.setValue(int(max(-60.0, min(0.0, peak))))
        report = engine.report if engine is not None else None
        if report is not None and hasattr(self, "audio_output_note"):
            notes = [text for text in (
                f"Monitor: {report.audio_monitor}" if report.audio_monitor else "",
                f"Monitor unavailable: {report.audio_monitor_error}" if report.audio_monitor_error else "",
                f"Virtual microphone: {report.virtual_mic}" if report.virtual_mic else "",
                f"Virtual microphone unavailable: {report.virtual_mic_error}"
                if report.virtual_mic_error else "",
                f"Virtual speaker: {report.virtual_speaker}"
                if getattr(report, "virtual_speaker", "") else "",
                f"Virtual speaker unavailable: {report.virtual_speaker_error}"
                if getattr(report, "virtual_speaker_error", "") else "") if text]
            text = "  ·  ".join(notes)
            if self.audio_output_note.text() != text:
                self.audio_output_note.setText(text)
        if hasattr(self, "_poll_voice_meter"):
            self._poll_voice_meter(levels)
        if hasattr(self, "_poll_music_ui"):
            self._poll_music_ui()
        if hasattr(self, "_poll_video_ui"):
            self._poll_video_ui()
        if hasattr(self, "_poll_millionaire_ui"):
            self._poll_millionaire_ui()

    def _refresh_mics(self) -> None:
        current = self.mic_combo.currentData() or self.project.audio.mic_device
        self.mic_combo.blockSignals(True)
        self.mic_combo.clear()
        for source in config.list_audio_sources():
            if source.is_monitor:
                continue
            self.mic_combo.addItem(source.description or source.name, source.name)
        index = self.mic_combo.findData(current)
        if index >= 0:
            self.mic_combo.setCurrentIndex(index)
        self.mic_combo.blockSignals(False)
        if hasattr(self, "_vc_populate_mic_combo"):
            self._vc_populate_mic_combo()
        self._status(f"{self.mic_combo.count()} microphone(s) found")

    def _desktop_audio_changed(self, _index: int) -> None:
        device = self.desktop_combo.currentData() or ""
        self.project.audio.desktop_device = device
        self.project.audio.desktop_muted = False
        self._mark_dirty()
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()
        if self.engine is not None:
            self.restart_engine()
        self._status("Desktop audio off" if not device
                     else f"Desktop audio: {device}")

    def _mic_processing_changed(self, *_args) -> None:
        self.project.audio.mic_denoise = self.denoise_combo.currentData() or "off"
        self.project.audio.mic_auto_gain = self.auto_gain_check.isChecked()
        echo_check = getattr(self, "echo_cancel_check", None)
        echo_changed = False
        if echo_check is not None:
            new_echo = bool(echo_check.isChecked())
            echo_changed = new_echo != bool(getattr(self.project.audio, "mic_echo_cancel", False))
            self.project.audio.mic_echo_cancel = new_echo
        trans_check = getattr(self, "transient_denoise_check", None)
        if trans_check is not None:
            self.project.audio.mic_neural_denoise = bool(trans_check.isChecked())
        self._mark_dirty()
        if self.engine is not None and self.project.audio.mic_enabled:
            reconfigure = getattr(self.engine, "reconfigure_mic", None)
            if echo_changed or not (callable(reconfigure) and reconfigure()):
                self.restart_engine()
        level = self.denoise_combo.currentText()
        extras = []
        if self.project.audio.mic_auto_gain:
            extras.append("automatic gain")
        if getattr(self.project.audio, "mic_echo_cancel", False):
            extras.append("echo cancel")
        self._status(f"Noise suppression: {level}"
                     + (" · " + " · ".join(extras) if extras else ""))

    def _toggle_audio(self, enabled: bool) -> None:
        self.audio_on = enabled
        self.project.audio.mic_enabled = enabled
        self._mark_dirty()
        if self.engine is not None:
            self.restart_engine()
        if hasattr(self, "_sync_voice_changer_ui"):
            self._sync_voice_changer_ui()
        self._status("Microphone enabled" if enabled else "Microphone disabled")

    def _mic_changed(self, _index: int) -> None:
        self.project.audio.mic_device = self.mic_combo.currentData() or ""
        self._mark_dirty()
        if self.engine is not None and bool(getattr(self, "audio_on", False)):
            self.restart_engine()
        if hasattr(self, "_sync_voice_changer_ui"):
            self._sync_voice_changer_ui()

    def _mic_gain_changed(self, value: int) -> None:
        self.project.audio.mic_gain_db = float(value)
        if hasattr(self, "mic_gain_label"):
            self.mic_gain_label.setText(f"{value:+d} dB")
        self._mark_dirty()
        if self.engine is not None:
            self.engine.set_mic_gain(float(value))
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()

    def _mic_mute_changed(self, muted: bool) -> None:
        self.project.audio.mic_muted = bool(muted)
        self._mark_dirty()
        if self.engine is not None:
            self.engine.set_mic_muted(bool(muted))
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()
        if hasattr(self, "_sync_voice_changer_ui"):
            self._sync_voice_changer_ui()

    def _media_gain_changed(self, value: int) -> None:
        self.project.audio.media_gain_db = float(value)
        if hasattr(self, "media_gain_label"):
            self.media_gain_label.setText(f"{value:+d} dB")
        self._mark_dirty()
        if self.engine is not None and hasattr(self.engine, "set_media_gain"):
            self.engine.set_media_gain(float(value))
        elif self.engine is not None and self.engine.media_volume is not None:
            self.engine.media_volume.set_property("volume", 10 ** (value / 20.0))
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()

    def _pick_media(self) -> None:
        from .. import music

        path, _ = QFileDialog.getOpenFileName(
            self, "Choose audio", "", music.AUDIO_FILE_FILTER)
        if path:
            self.media_edit.blockSignals(True)
            self.media_edit.setText(path)
            self.media_edit.blockSignals(False)
            self.project.audio.media_file = path
            self._mark_dirty()
            if hasattr(self, "_maybe_enable_interactive_speakers"):
                self._maybe_enable_interactive_speakers()
            if self.engine is not None:
                if getattr(self.engine, "music_player", None) is not None:
                    tracks = [path, *self.project.audio.media_playlist]
                    self.engine.music_set_tracks(tracks, autoplay=True, start_index=0)
                else:
                    self.restart_engine()
            if hasattr(self, "_sync_music_ui"):
                self._sync_music_ui()

    def toggle_mic_mute(self) -> None:
        muted = not self.project.audio.mic_muted
        self.project.audio.mic_muted = muted
        if hasattr(self, "mute_check"):
            self.mute_check.blockSignals(True)
            self.mute_check.setChecked(muted)
            self.mute_check.blockSignals(False)
        self._mark_dirty()
        if self.engine is not None:
            self.engine.set_mic_muted(muted)
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()
        if hasattr(self, "_sync_voice_changer_ui"):
            self._sync_voice_changer_ui()
        self._status("Microphone muted" if muted else "Microphone live")
