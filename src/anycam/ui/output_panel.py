"""The Stream and Output tabs and canvas settings."""
from __future__ import annotations



from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget,
)

from .. import config, credentials, effect_worker, packs, streaming
from .. import effects as effect_library
from ..engine.outputs.vcam import pipewire_available
from . import theme
from .studio_widgets import ToggleSwitch, platform_badge_icon
from .theme import STYLE  # noqa: F401
from .layout_history import LayoutHistory  # noqa: F401
from .preview import PreviewWidget, _PreviewOverlay  # noqa: F401
from .dialogs import CameraGridDialog, OverlayDialog, _slider_row  # noqa: F401


class OutputPanelMixin:
    """The Stream and Output tabs and canvas settings."""

    def _make_format_override_row(self, prefix: str, on_change) -> QHBoxLayout:
        """Compact W × H @ FPS override spinboxes (0 = follow canvas)."""
        out = self.project.output
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        w_spin = QSpinBox()
        w_spin.setRange(0, 7680)
        w_spin.setSingleStep(2)
        w_spin.setSpecialValueText("Auto")
        w_spin.setKeyboardTracking(False)
        w_spin.setValue(int(getattr(out, f"{prefix}_w", 0) or 0))
        w_spin.setToolTip("Override width (0 = follow canvas)")
        h_spin = QSpinBox()
        h_spin.setRange(0, 4320)
        h_spin.setSingleStep(2)
        h_spin.setSpecialValueText("Auto")
        h_spin.setKeyboardTracking(False)
        h_spin.setValue(int(getattr(out, f"{prefix}_h", 0) or 0))
        h_spin.setToolTip("Override height (0 = follow canvas)")
        fps_spin = QSpinBox()
        fps_spin.setRange(0, 120)
        fps_spin.setSpecialValueText("Auto")
        fps_spin.setSuffix(" fps")
        fps_spin.setKeyboardTracking(False)
        fps_spin.setValue(int(getattr(out, f"{prefix}_fps", 0) or 0))
        fps_spin.setToolTip("Override frame rate (0 = follow canvas)")
        for spin in (w_spin, h_spin):
            spin.valueChanged.connect(
                lambda value, field=spin: field.setValue(value - value % 2)
                if value % 2 else None)
        for spin in (w_spin, h_spin, fps_spin):
            spin.valueChanged.connect(on_change)
        setattr(self, f"{prefix}_w_spin", w_spin)
        setattr(self, f"{prefix}_h_spin", h_spin)
        setattr(self, f"{prefix}_fps_spin", fps_spin)
        row.addWidget(w_spin, 1)
        row.addWidget(QLabel("×"))
        row.addWidget(h_spin, 1)
        row.addWidget(fps_spin, 1)
        return row

    # ---------------------------------------- multi-platform streaming cards
    def _ensure_platform_registry(self) -> None:
        if not hasattr(self, "_platform_card_views"):
            self._platform_card_views: dict[str, list[dict]] = {
                pid: [] for pid in streaming.PLATFORM_ORDER
            }
        if not hasattr(self, "_platform_pills"):
            self._platform_pills: dict[str, QPushButton] = {}
        if not hasattr(self, "_platform_syncing"):
            self._platform_syncing = False
        if not hasattr(self, "_platform_live_states"):
            self._platform_live_states: dict[str, tuple[str, str]] = {}

    def _build_platform_deck(self, *, compact: bool = False) -> QWidget:
        """Build a scrollable list of all 9 streaming platform cards with badges & toggles."""
        self._ensure_platform_registry()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        vbox = QVBoxLayout(inner)
        vbox.setContentsMargins(0, 0, 2, 0)
        vbox.setSpacing(6 if compact else 8)

        for pid in streaming.PLATFORM_ORDER:
            spec = streaming.PLATFORMS[pid]
            target = self.project.output.target_for(pid)

            card = QFrame()
            card.setObjectName("platformCard")
            card.setProperty("armed", "true" if target.enabled else "false")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(8, 6, 8, 6)
            card_layout.setSpacing(6)

            top = QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.setSpacing(7)

            badge = QLabel()
            badge.setFixedSize(22, 22)
            badge.setPixmap(platform_badge_icon(pid, 20, active=target.enabled).pixmap(20, 20))
            top.addWidget(badge)

            name_lbl = QLabel(spec.label)
            name_lbl.setStyleSheet("font-weight: 700;")
            top.addWidget(name_lbl)

            if spec.vertical_friendly:
                vert_tag = QLabel("9:16")
                vert_tag.setObjectName("muted")
                vert_tag.setToolTip(f"{spec.label} supports 9:16 vertical live video")
                vert_tag.setStyleSheet("font-size: 10px; font-weight: 600;")
                top.addWidget(vert_tag)

            top.addStretch(1)

            status_chip = QLabel("SETUP")
            status_chip.setObjectName("platformStatusChip")
            status_chip.setProperty("state", "setup")
            top.addWidget(status_chip)

            expand_btn = QPushButton("Key")
            expand_btn.setCheckable(True)
            expand_btn.setFixedHeight(22)
            expand_btn.setStyleSheet("padding: 1px 7px; font-size: 11px;")
            expand_btn.setToolTip(f"Configure {spec.label} stream server & key")
            top.addWidget(expand_btn)

            toggle = ToggleSwitch(accent=spec.color if pid != "x" else "#38bdf8")
            toggle.setChecked(bool(target.enabled))
            toggle.setAccessibleName(f"Enable streaming to {spec.label}")
            toggle.setToolTip(f"Include {spec.label} when going live")
            top.addWidget(toggle)
            card_layout.addLayout(top)

            # Collapsible credential drawer
            details = QWidget()
            details_layout = QVBoxLayout(details)
            details_layout.setContentsMargins(2, 2, 2, 2)
            details_layout.setSpacing(4)

            server_edit: QLineEdit | None = None
            if spec.editable_server:
                server_edit = QLineEdit(target.server_url or spec.default_server)
                server_edit.setPlaceholderText(spec.server_placeholder or "rtmps://server/app")
                server_edit.setToolTip(f"{spec.label} RTMP/RTMPS ingest server URL")
                details_layout.addWidget(server_edit)

            key_row = QHBoxLayout()
            key_row.setContentsMargins(0, 0, 0, 0)
            key_row.setSpacing(4)
            key_edit = QLineEdit(
                "" if credentials.has_reference(target.stream_key) else target.stream_key)
            key_edit.setEchoMode(QLineEdit.EchoMode.Password)
            key_edit.setPlaceholderText(spec.key_placeholder)
            key_edit.setToolTip(f"{spec.label} stream key (stored in your desktop keyring)")
            show_btn = QPushButton("Show")
            show_btn.setCheckable(True)
            show_btn.setFixedHeight(26)
            show_btn.setStyleSheet("padding: 1px 8px; font-size: 11px;")
            show_btn.toggled.connect(
                lambda on, ke=key_edit, sb=show_btn: (
                    ke.setEchoMode(
                        QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password),
                    sb.setText("Hide" if on else "Show"),
                ))
            key_row.addWidget(key_edit, 1)
            key_row.addWidget(show_btn)
            details_layout.addLayout(key_row)

            if spec.help_hint:
                hint = QLabel(spec.help_hint)
                hint.setObjectName("muted")
                hint.setWordWrap(True)
                hint.setStyleSheet("font-size: 11px;")
                details_layout.addWidget(hint)

            # Start expanded only if this target is already configured & enabled (or TikTok when empty? no, keep clean)
            expanded_init = bool(target.enabled and not target.publish_url())
            details.setVisible(expanded_init)
            expand_btn.setChecked(expanded_init)
            expand_btn.toggled.connect(details.setVisible)
            card_layout.addWidget(details)

            view = {
                "card": card,
                "badge": badge,
                "status_chip": status_chip,
                "toggle": toggle,
                "expand_btn": expand_btn,
                "details": details,
                "server_edit": server_edit,
                "key_edit": key_edit,
                "show_btn": show_btn,
            }
            self._platform_card_views[pid].append(view)

            toggle.toggled.connect(
                lambda checked, p=pid, v=view: self._on_platform_toggled(p, checked, v))
            if server_edit is not None:
                server_edit.textEdited.connect(
                    lambda _t, p=pid, v=view: self._on_platform_creds_edited(p, v))
            key_edit.textEdited.connect(
                lambda _t, p=pid, v=view: self._on_platform_creds_edited(p, v))

            vbox.addWidget(card)

        vbox.addStretch(1)
        scroll.setWidget(inner)
        self._sync_all_platform_widgets()
        return scroll

    def _build_stream_orientation_bar(self) -> QHBoxLayout:
        """One-click landscape & 9:16 vertical (TikTok / Instagram) stream resolution presets."""
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        for label, w, h, tip in (
            ("Auto", 0, 0, "Follow canvas resolution"),
            ("16:9 1080p", 1920, 1080, "Standard landscape 1920×1080"),
            ("9:16 TikTok", 1080, 1920, "Vertical 1080×1920 for TikTok Live & Instagram Live"),
            ("9:16 720p", 720, 1280, "Vertical 720×1280 for lower-bandwidth mobile streams"),
        ):
            btn = QPushButton(label)
            btn.setToolTip(tip)
            btn.setStyleSheet("padding: 3px 7px; font-size: 11px;")
            btn.clicked.connect(
                lambda _c=False, width=w, height=h: self._apply_stream_size_preset(width, height))
            row.addWidget(btn)
        return row

    def _apply_stream_size_preset(self, width: int, height: int) -> None:
        out = self.project.output
        out.stream_w = int(width)
        out.stream_h = int(height)
        if hasattr(self, "stream_w_spin"):
            self.stream_w_spin.blockSignals(True)
            self.stream_w_spin.setValue(int(width))
            self.stream_w_spin.blockSignals(False)
        if hasattr(self, "stream_h_spin"):
            self.stream_h_spin.blockSignals(True)
            self.stream_h_spin.setValue(int(height))
            self.stream_h_spin.blockSignals(False)
        self._mark_dirty()
        desc = f"{width}×{height}" if width and height else "Auto (canvas)"
        self._status(f"Stream resolution preset: {desc}")

    def _on_platform_toggled(self, platform_id: str, enabled: bool, source_view: dict | None = None) -> None:
        self._ensure_platform_registry()
        if self._platform_syncing:
            return
        target = self.project.output.target_for(platform_id)
        target.enabled = bool(enabled)
        # If enabled without credentials yet, open the credential drawer so the user can paste them.
        if enabled and not target.publish_url() and source_view is not None:
            source_view["expand_btn"].setChecked(True)
            source_view["details"].setVisible(True)
            focus_edit = source_view["server_edit"] if (
                source_view["server_edit"] is not None
                and not source_view["server_edit"].text().strip()
            ) else source_view["key_edit"]
            focus_edit.setFocus()
        self.project.output.sync_legacy_stream_urls()
        self._sync_legacy_stream_widgets_from_model()
        self._sync_all_platform_widgets()
        self._mark_dirty()
        self._reapply_live_targets_if_streaming()

    def _on_platform_creds_edited(self, platform_id: str, source_view: dict) -> None:
        self._ensure_platform_registry()
        if self._platform_syncing:
            return
        target = self.project.output.target_for(platform_id)
        had_url = bool(target.publish_url())
        if source_view["server_edit"] is not None:
            target.server_url = source_view["server_edit"].text().strip()
        new_key = source_view["key_edit"].text().strip()
        # Preserve an existing keyring reference when the user only edited
        # server_url while the masked key_edit placeholder is blank.
        if new_key or not credentials.has_reference(target.stream_key) or source_view["key_edit"].isModified():
            target.stream_key = new_key
        # First time valid credentials are entered, automatically arm the platform toggle.
        if not had_url and target.publish_url() and not streaming.validate_stream_url(target.publish_url()):
            target.enabled = True
        self.project.output.sync_legacy_stream_urls()
        self._sync_legacy_stream_widgets_from_model()
        self._sync_all_platform_widgets(skip_view=source_view)
        self._mark_dirty()

    def _reapply_live_targets_if_streaming(self) -> None:
        """Hot-update active multistream targets when a platform toggle flips during a live broadcast."""
        if not getattr(self, "live", False) or self.engine is None:
            return
        urls = (self._resolved_stream_urls()
                if hasattr(self, "_resolved_stream_urls")
                else self.project.output.active_stream_urls())
        if not urls:
            # All platforms were toggled off while live -> stop streaming cleanly.
            self.toggle_live()
            return
        valid = [u for u in urls if not streaming.validate_stream_url(u)]
        if not valid:
            return
        attach = getattr(self.engine, "attach_rtmp", None)
        if callable(attach) and attach(valid[0], valid[1:]):
            self._status(f"Updated live stream targets ({len(valid)} active)")
        else:
            self.restart_engine()

    def _sync_legacy_stream_widgets_from_model(self) -> None:
        out = self.project.output
        if hasattr(self, "rtmp_edit"):
            self.rtmp_edit.blockSignals(True)
            self.rtmp_edit.setText(out.rtmp_url)
            self.rtmp_edit.blockSignals(False)
        if hasattr(self, "stream_preset") and hasattr(self, "stream_key_edit"):
            preset, key = streaming.split_url(out.rtmp_url)
            self.stream_preset.blockSignals(True)
            self.stream_preset.setCurrentIndex(max(0, self.stream_preset.findData(preset)))
            self.stream_preset.blockSignals(False)
            self.stream_key_edit.blockSignals(True)
            if preset != "custom":
                self.stream_key_edit.setText("" if credentials.has_reference(key) else key)
            self.stream_key_edit.blockSignals(False)
        if hasattr(self, "extra_list"):
            self.extra_list.clear()
            self.extra_list.addItems([config.redact_url(u) for u in out.rtmp_extra_urls])

    def _sync_all_platform_widgets(self, *, skip_view: dict | None = None) -> None:
        self._ensure_platform_registry()
        if self._platform_syncing:
            return
        self._platform_syncing = True
        try:
            active_theme = getattr(self, "_personality", None) or theme.current_personality()
            for pid in streaming.PLATFORM_ORDER:
                spec = streaming.PLATFORMS[pid]
                target = self.project.output.target_for(pid)
                url = target.publish_url()
                url_valid = bool(url) and not streaming.validate_stream_url(url)
                live_state, live_err = self._platform_live_states.get(pid, ("", ""))

                if live_state in ("live", "connecting", "waiting", "failed"):
                    chip_state = live_state
                    chip_text = {
                        "live": "LIVE",
                        "connecting": "CONNECTING",
                        "waiting": "RETRY",
                        "failed": "ERROR",
                    }[live_state]
                elif target.enabled and url_valid:
                    chip_state = "ready"
                    chip_text = "ARMED"
                elif url_valid:
                    chip_state = "setup"
                    chip_text = "READY"
                else:
                    chip_state = "setup"
                    chip_text = "SETUP"

                armed = bool(target.enabled and url_valid)
                badge_icon = platform_badge_icon(
                    pid, 20, active=(armed or bool(live_state)), status=live_state)
                pill_icon = platform_badge_icon(
                    pid, 16, active=(armed or bool(live_state)), status=live_state)

                for view in self._platform_card_views.get(pid, ()):
                    view["badge"].setPixmap(badge_icon.pixmap(20, 20))
                    card = view["card"]
                    card.setProperty("armed", "true" if armed else "false")
                    card.style().unpolish(card)
                    card.style().polish(card)

                    chip = view["status_chip"]
                    chip.setText(chip_text)
                    chip.setProperty("state", chip_state)
                    chip.setToolTip(live_err or (config.redact_url(url) if url else spec.help_hint))
                    chip.style().unpolish(chip)
                    chip.style().polish(chip)

                    toggle = view["toggle"]
                    toggle.set_colors(
                        spec.color if pid != "x" else "#38bdf8",
                        active_theme.button_border,
                    )
                    if toggle.isChecked() != bool(target.enabled):
                        toggle.blockSignals(True)
                        toggle.setChecked(bool(target.enabled))
                        toggle.blockSignals(False)

                    if view is not skip_view:
                        if view["server_edit"] is not None:
                            want_srv = target.server_url or spec.default_server
                            if view["server_edit"].text() != want_srv:
                                view["server_edit"].setText(want_srv)
                        want_key = (
                            "" if credentials.has_reference(target.stream_key) else target.stream_key)
                        if view["key_edit"].text() != want_key:
                            view["key_edit"].setText(want_key)

                pill = self._platform_pills.get(pid)
                if pill is not None:
                    pill.setIcon(pill_icon)
                    pill.setIconSize(QSize(16, 16))
                    pill.setProperty("armed", "true" if armed else "false")
                    pill.setProperty("liveState", live_state or "off")
                    tip_state = chip_text if not live_err else f"{chip_text}: {live_err}"
                    pill.setToolTip(
                        f"{spec.label} ({tip_state}) — click to "
                        f"{'toggle off' if armed else ('toggle on' if url_valid else 'configure key')}"
                    )
                    pill.style().unpolish(pill)
                    pill.style().polish(pill)

            if hasattr(self, "_sync_live_buttons"):
                self._sync_live_buttons()
        finally:
            self._platform_syncing = False

    def _stream_inspector_tab(self) -> QWidget:
        """Compact multi-platform Stream inspector tab for the main Studio right panel."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(6)

        header = QLabel("Toggle platforms to multistream from a single encode:")
        header.setObjectName("muted")
        header.setWordWrap(True)
        layout.addWidget(header)

        layout.addWidget(self._build_platform_deck(compact=True), 1)

        preset_lbl = QLabel("Stream orientation & resolution")
        preset_lbl.setObjectName("muted")
        preset_lbl.setStyleSheet("font-size: 11px; font-weight: 600;")
        layout.addWidget(preset_lbl)
        layout.addLayout(self._build_stream_orientation_bar())

        self.inspector_live_button = QPushButton("Go Live")
        self.inspector_live_button.setObjectName("liveCta")
        self.inspector_live_button.clicked.connect(self.toggle_live)
        layout.addWidget(self.inspector_live_button)

        self.inspector_stream_status = QLabel("")
        self.inspector_stream_status.setObjectName("muted")
        self.inspector_stream_status.setWordWrap(True)
        layout.addWidget(self.inspector_stream_status)
        return page

    def focus_stream_platform(self, platform_id: str) -> None:
        """Open the Stream inspector and expand the credential drawer for ``platform_id``."""
        self._ensure_platform_registry()
        tabs = getattr(self, "side_tabs", None)
        idx = getattr(self, "_stream_inspector_index", None)
        if tabs is not None and idx is not None:
            tabs.setCurrentIndex(idx)
        for view in self._platform_card_views.get(platform_id, ()):
            view["expand_btn"].setChecked(True)
            view["details"].setVisible(True)
            focus_edit = view["server_edit"] if (
                view["server_edit"] is not None and not view["server_edit"].text().strip()
            ) else view["key_edit"]
            focus_edit.setFocus()
            break

    def _stream_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(8)

        # Multi-platform badges & toggles deck (YouTube, Twitch, TikTok, Kick, Facebook, Instagram, X, Rumble, Custom)
        platforms_box = QGroupBox("Streaming platforms (multistream)")
        p_layout = QVBoxLayout(platforms_box)
        p_layout.setSpacing(6)
        deck = self._build_platform_deck(compact=False)
        deck.setMinimumHeight(210)
        p_layout.addWidget(deck, 1)
        p_layout.addLayout(self._build_stream_orientation_bar())
        layout.addWidget(platforms_box, 1)

        box = QGroupBox("Stream settings & manual RTMP / SRT")
        grid = QGridLayout(box)
        self.rtmp_edit = QLineEdit(self.project.output.rtmp_url)
        self.rtmp_edit.setPlaceholderText("rtmp://host/live/stream-key")
        self.rtmp_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.rtmp_edit.textChanged.connect(self._rtmp_edit_changed)
        self.rtmp_show_button = QPushButton("Show")
        self.rtmp_show_button.setCheckable(True)
        self.rtmp_show_button.setToolTip("Show or hide the stream address and key")
        self.rtmp_show_button.toggled.connect(
            lambda on: (
                self.rtmp_edit.setEchoMode(
                    QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password),
                self.rtmp_show_button.setText("Hide" if on else "Show"),
            ))
        url_row = QHBoxLayout()
        url_row.setContentsMargins(0, 0, 0, 0)
        url_row.addWidget(self.rtmp_edit, 1)
        url_row.addWidget(self.rtmp_show_button)
        grid.addWidget(QLabel("RTMP URL"), 0, 0)
        grid.addLayout(url_row, 0, 1, 1, 2)
        self.stream_preset = QComboBox()
        for key, (label, _base) in streaming.PRESETS.items():
            self.stream_preset.addItem(label, key)
        self.stream_key_edit = QLineEdit()
        self.stream_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.stream_key_edit.setPlaceholderText("stream key")
        preset, key = streaming.split_url(self.project.output.rtmp_url)
        self.stream_preset.setCurrentIndex(max(0, self.stream_preset.findData(preset)))
        if preset != "custom":
            self.stream_key_edit.setText("" if credentials.has_reference(key) else key)
        self.stream_preset.currentIndexChanged.connect(self._stream_preset_changed)
        self.stream_key_edit.textEdited.connect(self._stream_preset_changed)
        grid.addWidget(QLabel("Platform"), 1, 0)
        grid.addWidget(self.stream_preset, 1, 1)
        grid.addWidget(self.stream_key_edit, 1, 2)
        self.stream_bitrate = QSpinBox()
        self.stream_bitrate.setRange(0, 200_000)
        self.stream_bitrate.setSingleStep(500)
        self.stream_bitrate.setSpecialValueText("Automatic")
        self.stream_bitrate.setSuffix(" kbit/s")
        self.stream_bitrate.setValue(self.project.output.stream_bitrate_kbps)
        self.stream_bitrate.setKeyboardTracking(False)
        self.stream_bitrate.valueChanged.connect(self._stream_bitrate_changed)
        grid.addWidget(QLabel("Video bitrate"), 2, 0)
        grid.addWidget(self.stream_bitrate, 2, 1, 1, 2)
        grid.addWidget(QLabel("Size / FPS"), 3, 0)
        grid.addLayout(self._make_format_override_row("stream", self._stream_format_changed), 3, 1, 1, 2)
        grid.addWidget(QLabel("Also publish to"), 4, 0)
        self.extra_list = QListWidget()
        self.extra_list.setMaximumHeight(60)
        self.extra_list.addItems([config.redact_url(u) for u in self.project.output.rtmp_extra_urls])
        grid.addWidget(self.extra_list, 4, 1, 1, 2)
        self.extra_edit = QLineEdit()
        self.extra_edit.setPlaceholderText("another rtmp:// or rtmps:// address")
        self.extra_edit.returnPressed.connect(self._add_extra_destination)
        add = QPushButton("Add")
        add.clicked.connect(self._add_extra_destination)
        remove = QPushButton("Remove")
        remove.clicked.connect(self._remove_extra_destination)
        grid.addWidget(self.extra_edit, 5, 1)
        grid.addWidget(add, 5, 2)
        grid.addWidget(remove, 6, 2)
        self.live_button = QPushButton("Go Live")
        self.live_button.setObjectName("primary")
        self.live_button.clicked.connect(self.toggle_live)
        grid.addWidget(self.live_button, 7, 0, 1, 3)
        self.stream_status = QLabel("")
        self.stream_status.setWordWrap(True)
        grid.addWidget(self.stream_status, 8, 0, 1, 3)
        live_note = QLabel("Saved URLs are used only while Go Live is on; "
                           "starting preview never publishes. A dropped connection is "
                           "retried after 1, 2, 4 \u2026 30 seconds.")
        live_note.setObjectName("muted")
        live_note.setWordWrap(True)
        grid.addWidget(live_note, 9, 0, 1, 3)
        layout.addWidget(box)
        return page

    def _recording_group(self) -> QGroupBox:
        box = QGroupBox("Recording")
        grid = QGridLayout(box)
        self.record_dir_edit = QLineEdit(self.project.output.record_dir)
        self.record_dir_edit.setPlaceholderText(str(config.recordings_dir("")))
        self.record_dir_edit.editingFinished.connect(self._recording_settings_changed)
        browse = QPushButton("Browse")
        browse.clicked.connect(self._pick_record_dir)
        self.record_bitrate = QSpinBox()
        self.record_bitrate.setRange(0, 200_000)
        self.record_bitrate.setSingleStep(500)
        self.record_bitrate.setSpecialValueText("Automatic")
        self.record_bitrate.setSuffix(" kbit/s")
        self.record_bitrate.setValue(self.project.output.record_bitrate_kbps)
        self.record_bitrate.setKeyboardTracking(False)
        self.record_bitrate.valueChanged.connect(self._recording_settings_changed)
        self.record_min_free = QSpinBox()
        self.record_min_free.setRange(0, 1_000_000)
        self.record_min_free.setSingleStep(100)
        self.record_min_free.setSpecialValueText("Off")
        self.record_min_free.setSuffix(" MiB")
        self.record_min_free.setValue(self.project.output.record_min_free_mb)
        self.record_min_free.setKeyboardTracking(False)
        self.record_min_free.valueChanged.connect(self._recording_settings_changed)
        self.record_free_label = QLabel("")
        self.record_free_label.setObjectName("muted")
        grid.addWidget(QLabel("Save to"), 0, 0)
        grid.addWidget(self.record_dir_edit, 0, 1)
        grid.addWidget(browse, 0, 2)
        grid.addWidget(QLabel("Video bitrate"), 1, 0)
        grid.addWidget(self.record_bitrate, 1, 1, 1, 2)
        grid.addWidget(QLabel("Stop when free space is under"), 2, 0)
        grid.addWidget(self.record_min_free, 2, 1, 1, 2)
        grid.addWidget(QLabel("Size / FPS"), 3, 0)
        grid.addLayout(self._make_format_override_row("record", self._recording_settings_changed), 3, 1, 1, 2)
        grid.addWidget(self.record_free_label, 4, 0, 1, 3)
        self._update_record_free()
        return box

    def _effects_isolated_changed(self, on: bool) -> None:
        self.project.output.effects_isolated = bool(on)
        effect_worker.set_isolation(bool(on))
        self._mark_dirty()
        if self.engine is not None:
            self.restart_engine()

    def _packs_summary(self) -> str:
        found = [spec for spec in effect_library.FILTERS.values() if spec.category == "Packs"]
        problems = getattr(self, "pack_problems", [])
        text = (f"{len(found)} effect pack entr{'y' if len(found) == 1 else 'ies'} loaded from "
                f"{packs.packs_dir()}")
        return text + (f" \u00b7 {len(problems)} problem(s): {problems[0]}" if problems else "")

    def _pick_record_dir(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        path = QFileDialog.getExistingDirectory(self, "Recordings folder",
                                                self.record_dir_edit.text() or "")
        if path:
            self.record_dir_edit.setText(path)
            self._recording_settings_changed()

    def _recording_settings_changed(self, *_args) -> None:
        out = self.project.output
        out.record_dir = self.record_dir_edit.text().strip()
        out.record_bitrate_kbps = int(self.record_bitrate.value())
        out.record_min_free_mb = int(self.record_min_free.value())
        if hasattr(self, "record_w_spin"):
            out.record_w = int(self.record_w_spin.value())
            out.record_h = int(self.record_h_spin.value())
            out.record_fps = int(self.record_fps_spin.value())
        self._update_record_free()
        self._mark_dirty()

    def _update_record_free(self) -> None:
        try:
            folder = config.recordings_dir(self.project.output.record_dir)
            free_gib = config.disk_free_mb(folder) / 1024
            self.record_free_label.setText(f"{free_gib:.1f} GiB free in {folder}")
        except OSError as exc:
            self.record_free_label.setText(f"Recordings folder unavailable ({exc})")

    def _rtmp_edit_changed(self, *_args) -> None:
        self._mark_dirty()
        if hasattr(self, "_sync_live_buttons"):
            self._sync_live_buttons()

    def _stream_preset_changed(self, *_args) -> None:
        preset = str(self.stream_preset.currentData() or "custom")
        if preset == "custom":
            return
        self.rtmp_edit.setText(streaming.preset_url(preset, self.stream_key_edit.text()))

    def _stream_bitrate_changed(self, value: int) -> None:
        self.project.output.stream_bitrate_kbps = int(value)
        self._mark_dirty()

    def _stream_format_changed(self, *_args) -> None:
        out = self.project.output
        if hasattr(self, "stream_w_spin"):
            out.stream_w = int(self.stream_w_spin.value())
            out.stream_h = int(self.stream_h_spin.value())
            out.stream_fps = int(self.stream_fps_spin.value())
        self._mark_dirty()

    def _vcam_format_changed(self, *_args) -> None:
        out = self.project.output
        if hasattr(self, "vcam_w_spin"):
            out.vcam_w = int(self.vcam_w_spin.value())
            out.vcam_h = int(self.vcam_h_spin.value())
            out.vcam_fps = int(self.vcam_fps_spin.value())
        self._mark_dirty()

    def _ndi_name_changed(self, *_args) -> None:
        edit = getattr(self, "ndi_name_edit", None)
        if edit is None:
            return
        name = edit.text().strip()[:80]
        if name == self.project.output.ndi_name:
            return
        self.project.output.ndi_name = name
        self._mark_dirty()
        if self.engine is not None:
            self.restart_engine()

    def _vcam_on_demand_changed(self, enabled: bool) -> None:
        self.project.output.vcam_on_demand = bool(enabled)
        self._mark_dirty()
        if hasattr(self, "_sync_vcam_consumer_monitor"):
            self._sync_vcam_consumer_monitor()

    def _lan_watch_changed(self, enabled: bool) -> None:
        self.project.output.lan_watch_enabled = bool(enabled)
        self._mark_dirty()
        if hasattr(self, "set_lan_watch_enabled"):
            self.set_lan_watch_enabled(bool(enabled))

    def add_extra_destination(self, url: str) -> str:
        """Add a destination; returns "" or why it was refused."""
        url = url.strip()
        problem = streaming.validate_stream_url(url)
        if not problem and (url == self.rtmp_edit.text().strip()
                            or url in self.project.output.rtmp_extra_urls):
            problem = "that address is already in the list"
        if problem:
            self._status(problem)
            return problem
        self.project.output.rtmp_extra_urls.append(url)
        self.extra_list.addItem(config.redact_url(url))
        if hasattr(self, "_sync_live_buttons"):
            self._sync_live_buttons()
        self._mark_dirty()
        if self.live and self.engine is not None:
            self._reapply_live_targets_if_streaming()
        return ""

    def _add_extra_destination(self) -> None:
        if not self.add_extra_destination(self.extra_edit.text()):
            self.extra_edit.clear()

    def _remove_extra_destination(self) -> None:
        row = self.extra_list.currentRow()
        if row < 0 or row >= len(self.project.output.rtmp_extra_urls):
            return
        del self.project.output.rtmp_extra_urls[row]
        self.extra_list.takeItem(row)
        if hasattr(self, "_sync_live_buttons"):
            self._sync_live_buttons()
        self._mark_dirty()
        if self.live and self.engine is not None:
            self._reapply_live_targets_if_streaming()

    def update_stream_status(self) -> None:
        self._ensure_platform_registry()
        rows = self.engine.report.rtmp_targets if self.engine is not None else []
        icons = {"live": "\u25cf live", "connecting": "\u25cc connecting",
                 "waiting": "\u21bb reconnecting", "failed": "\u2715 failed", "off": "off"}
        lines = []
        live_states: dict[str, tuple[str, str]] = {}
        for row in rows:
            url_text = str(row.get("url") or "")
            state = str(row.get("state") or "off")
            err = str(row.get("error") or "")
            pid = streaming.detect_platform(url_text)
            live_states[pid] = (state, err)
            text = f"{icons.get(state, state)}  {url_text}"
            if state == "waiting" and row.get("retry_in_s"):
                text += f"  (retry in {row['retry_in_s']:.0f} s)"
            if err and state != "live":
                text += f"\n    {err[:140]}"
            lines.append(text)
        joined = "\n".join(lines)
        for attr in ("stream_status", "inspector_stream_status"):
            label = getattr(self, attr, None)
            if label is not None and label.text() != joined:
                label.setText(joined)
        if live_states != self._platform_live_states:
            self._platform_live_states = live_states
            self._sync_all_platform_widgets()

    def _ai_effects_group(self) -> QGroupBox:
        """Compute device, person cut-out model, worker isolation and effect packs."""
        effects_box = QGroupBox("AI effects")
        effects_grid = QGridLayout(effects_box)
        self.effects_device_combo = QComboBox()
        self.effects_device_combo.addItem("CPU (default)", "cpu")
        self.effects_device_combo.addItem("NVIDIA GPU (CUDA)", "gpu")
        chosen = self.effects_device_combo.findData(self.project.output.effects_device)
        self.effects_device_combo.setCurrentIndex(chosen if chosen >= 0 else 0)
        self.effects_device_combo.currentIndexChanged.connect(self._effects_device_changed)
        effects_grid.addWidget(QLabel("Run models on"), 0, 0)
        effects_grid.addWidget(self.effects_device_combo, 0, 1, 1, 2)
        self.effects_device_note = QLabel()
        self.effects_device_note.setObjectName("muted")
        self.effects_device_note.setWordWrap(True)
        effects_grid.addWidget(self.effects_device_note, 1, 0, 1, 3)
        self._update_effects_device_note()

        from .. import models as model_catalog

        rvm = model_catalog.CATALOG["rvm"]
        self.segmentation_combo = QComboBox()
        self.segmentation_combo.addItem("Standard (MediaPipe, built in)", "mediapipe")
        self.segmentation_combo.addItem("High quality (Robust Video Matting)", "rvm")
        chosen = self.segmentation_combo.findData(self.project.output.segmentation_model)
        self.segmentation_combo.setCurrentIndex(chosen if chosen >= 0 else 0)
        self.segmentation_combo.currentIndexChanged.connect(self._segmentation_changed)
        effects_grid.addWidget(QLabel("Person cut-out"), 2, 0)
        effects_grid.addWidget(self.segmentation_combo, 2, 1)
        self.model_download_button = QPushButton(
            f"Download ({rvm.size / 1e6:.0f} MB)")
        self.model_download_button.clicked.connect(self._download_rvm)
        effects_grid.addWidget(self.model_download_button, 2, 2)
        self.segmentation_note = QLabel()
        self.segmentation_note.setObjectName("muted")
        self.segmentation_note.setWordWrap(True)
        self.segmentation_note.setTextFormat(Qt.TextFormat.RichText)
        self.segmentation_note.setOpenExternalLinks(True)
        effects_grid.addWidget(self.segmentation_note, 3, 0, 1, 3)
        self.effects_isolated_check = QCheckBox("Run AI effects in a separate process")
        self.effects_isolated_check.setChecked(self.project.output.effects_isolated)
        self.effects_isolated_check.setToolTip(
            "A crash or hang in a model then costs the effect, never the stream. "
            "Effect packs always run this way.")
        self.effects_isolated_check.toggled.connect(self._effects_isolated_changed)
        effects_grid.addWidget(self.effects_isolated_check, 4, 0, 1, 3)
        self.packs_note = QLabel(self._packs_summary())
        self.packs_note.setObjectName("muted")
        self.packs_note.setWordWrap(True)
        effects_grid.addWidget(self.packs_note, 5, 0, 1, 3)

        packs_row = QHBoxLayout()
        open_packs = QPushButton("Open packs folder")
        open_packs.clicked.connect(self._open_packs_folder)
        reload_packs = QPushButton("Reload packs")
        reload_packs.clicked.connect(self._reload_packs)
        packs_row.addWidget(open_packs)
        packs_row.addWidget(reload_packs)
        packs_row.addStretch(1)
        effects_grid.addLayout(packs_row, 6, 0, 1, 3)

        self._model_download: dict | None = None
        self._model_download_timer = QTimer(self)
        self._model_download_timer.setInterval(150)
        self._model_download_timer.timeout.connect(self._poll_model_download)
        self._update_segmentation_note()
        return effects_box

    def _open_packs_folder(self) -> None:
        folder = packs.packs_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _reload_packs(self) -> None:
        self.pack_problems = effect_library.reload_packs()
        if hasattr(self, "packs_note"):
            self.packs_note.setText(self._packs_summary())
        if hasattr(self, "_populate_effect_grid"):
            self._populate_effect_grid()
        self._status(self._packs_summary())

    def _ai_tab(self) -> QWidget:
        """Dedicated AI settings tab: models, acceleration, isolation, packs and motion."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self._ai_effects_group())
        if hasattr(self, "_motion_group"):
            layout.addWidget(self._motion_group())
        layout.addStretch(1)
        return page

    def _shortcuts_reference_group(self) -> QGroupBox:
        box4 = QGroupBox("Shortcut reference")
        grid4 = QGridLayout(box4)
        keys = [("Ctrl+P", "start / stop preview"), ("Ctrl+R", "record"),
                ("Ctrl+Shift+V", "virtual camera"), ("F5", "snapshot"),
                ("Ctrl+M", "mute microphone"), ("Ctrl+1…9", "switch scene"),
                ("← ↑ → ↓", "nudge selected layer (Shift = 10×)"),
                ("Ctrl+Alt+←↑→↓", "align selected layers to canvas edges"),
                ("Ctrl+Alt+H / V", "centre selected layers"),
                ("Ctrl+D", "duplicate selected layers"),
                ("Ctrl+Z", "undo layer edit"), ("Ctrl+Shift+Z", "redo layer edit")]
        for row, (key, what) in enumerate(keys):
            chip = QLabel(key)
            chip.setObjectName("accent")
            grid4.addWidget(chip, row, 0)
            grid4.addWidget(QLabel(what), row, 1)
        self.global_shortcuts_label = QLabel()
        self.global_shortcuts_label.setObjectName("muted")
        self.global_shortcuts_label.setWordWrap(True)
        grid4.addWidget(self.global_shortcuts_label, len(keys), 0, 1, 2)
        self._update_global_shortcuts_label()
        return box4

    def _output_tab(
        self,
        *,
        include_ai: bool = True,
        include_shortcuts: bool = True,
        include_project_actions: bool = True,
    ) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        box = QGroupBox("Canvas")
        grid = QGridLayout(box)
        self.width_spin = QSpinBox(); self.width_spin.setRange(320, 7680); self.width_spin.setValue(self.project.output.canvas_w)
        self.height_spin = QSpinBox(); self.height_spin.setRange(240, 4320); self.height_spin.setValue(self.project.output.canvas_h)
        self.fps_spin = QSpinBox(); self.fps_spin.setRange(1, 120); self.fps_spin.setValue(self.project.output.fps)
        # H.264 needs even dimensions: snap instead of letting x264 fail later.
        for spin in (self.width_spin, self.height_spin):
            spin.setSingleStep(2)
            spin.valueChanged.connect(
                lambda value, field=spin: field.setValue(value - value % 2)
                if value % 2 else None)
        # A size or rate edit takes effect while the preview runs: after a short
        # pause (so typing "1280" does not rebuild at 1, 12, 128 ...) the canvas
        # is rebuilt with the new format; nothing happens when it is stopped.
        self._canvas_apply_timer = QTimer(self)
        self._canvas_apply_timer.setSingleShot(True)
        self._canvas_apply_timer.setInterval(800)
        self._canvas_apply_timer.timeout.connect(self._apply_canvas_edit)
        for spin in (self.width_spin, self.height_spin, self.fps_spin):
            spin.valueChanged.connect(lambda *_: self._mark_dirty())
            spin.valueChanged.connect(lambda *_: self._canvas_apply_timer.start())
        grid.addWidget(QLabel("Width"), 0, 0); grid.addWidget(self.width_spin, 0, 1)
        grid.addWidget(QLabel("Height"), 1, 0); grid.addWidget(self.height_spin, 1, 1)
        grid.addWidget(QLabel("FPS"), 2, 0); grid.addWidget(self.fps_spin, 2, 1)
        self.canvas_combo = QComboBox()
        self.canvas_combo.addItem("Automatic (GPU when it works)", "auto")
        self.canvas_combo.addItem("CPU", "cpu")
        index = self.canvas_combo.findData(self.project.output.canvas_backend)
        self.canvas_combo.setCurrentIndex(max(0, index))
        self.canvas_combo.currentIndexChanged.connect(self._canvas_backend_changed)
        grid.addWidget(QLabel("Mix layers on"), 3, 0)
        grid.addWidget(self.canvas_combo, 3, 1)
        self.canvas_note = QLabel()
        self.canvas_note.setObjectName("muted")
        self.canvas_note.setWordWrap(True)
        grid.addWidget(self.canvas_note, 4, 0, 1, 2)
        self._update_canvas_note()
        canvas_hint = QLabel("A new size or rate restarts the running preview; the virtual "
                             "camera keeps the mode it opened with.")
        canvas_hint.setObjectName("muted")
        canvas_hint.setWordWrap(True)
        grid.addWidget(canvas_hint, 5, 0, 1, 2)
        layout.addWidget(box)

        box2 = QGroupBox("Video output (virtual camera)")
        grid2 = QGridLayout(box2)
        self.vcam_edit = QLineEdit(self.project.output.vcam_device)
        self.vcam_edit.textChanged.connect(lambda *_: self._mark_dirty())
        grid2.addWidget(QLabel("Device"), 0, 0)
        grid2.addWidget(self.vcam_edit, 0, 1)
        self.vcam_backend_combo = QComboBox()
        for label, value in (
            ("Loopback device: every app (default)", "v4l2"),
            ("PipeWire camera: no driver, PipeWire-aware apps only", "pipewire"),
            ("Both", "both"),
        ):
            self.vcam_backend_combo.addItem(label, value)
        if not pipewire_available():
            for row in (1, 2):
                item = self.vcam_backend_combo.model().item(row)
                if item is not None:
                    item.setEnabled(False)
        backend_index = self.vcam_backend_combo.findData(self._vcam_backend())
        self.vcam_backend_combo.setCurrentIndex(max(0, backend_index))
        self.vcam_backend_combo.currentIndexChanged.connect(
            self._vcam_backend_changed)
        grid2.addWidget(QLabel("Publish as"), 1, 0)
        grid2.addWidget(self.vcam_backend_combo, 1, 1)
        self.vcam_extra_edit = QLineEdit(", ".join(getattr(self.project.output, "vcam_extra_devices", [])))
        self.vcam_extra_edit.setPlaceholderText("/dev/video11, /dev/video12 (optional extra loopback nodes)")
        self.vcam_extra_edit.editingFinished.connect(self._vcam_extra_changed)
        grid2.addWidget(QLabel("Extra devices"), 2, 0)
        grid2.addWidget(self.vcam_extra_edit, 2, 1)
        self.vcam_pw_count = QSpinBox()
        self.vcam_pw_count.setRange(1, 4)
        self.vcam_pw_count.setValue(int(getattr(self.project.output, "vcam_pipewire_count", 1)))
        self.vcam_pw_count.setToolTip("Number of PipeWire virtual camera nodes to publish simultaneously")
        self.vcam_pw_count.valueChanged.connect(self._vcam_extra_changed)
        grid2.addWidget(QLabel("PipeWire cameras"), 3, 0)
        grid2.addWidget(self.vcam_pw_count, 3, 1)
        grid2.addWidget(QLabel("Size / FPS"), 4, 0)
        grid2.addLayout(self._make_format_override_row("vcam", self._vcam_format_changed), 4, 1)
        self.ndi_name_edit = QLineEdit(str(getattr(self.project.output, "ndi_name", "") or ""))
        self.ndi_name_edit.setMaxLength(80)
        self.ndi_name_edit.setPlaceholderText("Leave blank to disable (requires gst-plugin-ndi)")
        self.ndi_name_edit.editingFinished.connect(self._ndi_name_changed)
        grid2.addWidget(QLabel("NDI output"), 5, 0)
        grid2.addWidget(self.ndi_name_edit, 5, 1)
        self.vcam_on_demand_check = QCheckBox(
            "Wake camera only when an app uses the virtual camera (tray sleep)")
        self.vcam_on_demand_check.setChecked(
            bool(getattr(self.project.output, "vcam_on_demand", False)))
        self.vcam_on_demand_check.setToolTip(
            "Watches v4l2loopback consumer apps (Discord, Zoom, Chrome) and pauses "
            "capture while hidden in the tray with zero consumers.")
        self.vcam_on_demand_check.toggled.connect(self._vcam_on_demand_changed)
        grid2.addWidget(self.vcam_on_demand_check, 6, 0, 1, 2)
        self.lan_watch_check = QCheckBox(
            "Enable driverless LAN viewer (/watch MJPEG over local HTTPS)")
        self.lan_watch_check.setChecked(
            bool(getattr(self.project.output, "lan_watch_enabled", False)))
        self.lan_watch_check.setToolTip(
            "Publishes a token-protected read-only MJPEG preview on the local network "
            "for browsers, VLC or a second PC's OBS — no virtual camera driver required.")
        self.lan_watch_check.toggled.connect(self._lan_watch_changed)
        grid2.addWidget(self.lan_watch_check, 7, 0, 1, 2)
        self.lan_watch_note = QLabel("")
        self.lan_watch_note.setObjectName("muted")
        self.lan_watch_note.setWordWrap(True)
        self.lan_watch_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grid2.addWidget(self.lan_watch_note, 8, 0, 1, 2)
        self.vcam_note = QLabel()
        self.vcam_note.setObjectName("muted")
        self.vcam_note.setWordWrap(True)
        grid2.addWidget(self.vcam_note, 9, 0, 1, 2)
        self._update_vcam_note()
        if hasattr(self, "_update_lan_watch_note"):
            self._update_lan_watch_note()
        layout.addWidget(box2)

        encoder_box = QGroupBox("Video encoder")
        encoder_grid = QGridLayout(encoder_box)
        self.encoder_combo = QComboBox()
        self._populate_encoders(str(self.project.output.encoder or "auto").lower())
        self.encoder_combo.currentIndexChanged.connect(self._encoder_changed)
        encoder_grid.addWidget(QLabel("Encoder"), 0, 0)
        encoder_grid.addWidget(self.encoder_combo, 0, 1)
        encoder_note = QLabel(self._encoder_summary())
        encoder_note.setObjectName("muted")
        encoder_note.setWordWrap(True)
        self.encoder_note = encoder_note
        encoder_grid.addWidget(encoder_note, 1, 0, 1, 2)
        self.encoder_retest = QPushButton("Test encoders again")
        self.encoder_retest.setToolTip(
            "Encodes a few frames with every encoder in a separate process; one that crashes "
            "cannot take AnyCam down")
        self.encoder_retest.clicked.connect(self._retest_encoders)
        encoder_grid.addWidget(self.encoder_retest, 2, 0, 1, 2)
        layout.addWidget(encoder_box)

        layout.addWidget(self._recording_group())

        screen_box = QGroupBox("Screen capture")
        screen_grid = QGridLayout(screen_box)
        self.screen_flip_combo = QComboBox()
        for label, value in (
            ("Automatic (follow stream orientation)", "automatic"),
            ("Rotate 180°", "rotate-180"),
            ("Flip vertically", "vertical-flip"),
            ("No correction", "none"),
        ):
            self.screen_flip_combo.addItem(label, value)
        index = self.screen_flip_combo.findData(self.project.output.screen_flip)
        self.screen_flip_combo.setCurrentIndex(index if index >= 0 else 0)
        self.screen_flip_combo.currentIndexChanged.connect(
            self._screen_flip_changed)
        self.screen_rotate_button = QPushButton("Rotate 180°")
        self.screen_rotate_button.setCheckable(True)
        self.screen_rotate_button.setToolTip(
            "Rotate the screen capture 180°; uncheck to remove the rotation")
        self.screen_rotate_button.setChecked(
            self.project.output.screen_flip == "rotate-180")
        self.screen_rotate_button.toggled.connect(self._screen_rotate_toggled)
        screen_grid.addWidget(QLabel("Rotation"), 0, 0)
        screen_grid.addWidget(self.screen_flip_combo, 0, 1)
        screen_grid.addWidget(self.screen_rotate_button, 0, 2)
        screen_note = QLabel(
            "Automatic follows the orientation tag reported by the "
            "compositor. Use Rotate 180° or Flip vertically only if this "
            "share is wrong.")
        screen_note.setObjectName("muted")
        screen_note.setWordWrap(True)
        screen_grid.addWidget(screen_note, 1, 0, 1, 3)
        layout.addWidget(screen_box)

        if include_ai:
            layout.addWidget(self._ai_effects_group())
        if include_shortcuts:
            layout.addWidget(self._shortcuts_reference_group())
        if include_project_actions:
            save = QPushButton("Save project")
            save.clicked.connect(self.save_project)
            layout.addWidget(save)
            reload_button = QPushButton("Reload saved project")
            reload_button.clicked.connect(self.reload_project)
            layout.addWidget(reload_button)
        layout.addStretch(1)
        return page

    _ENCODER_CHOICES = (
        ("Auto (NVENC, then VA-API, then x264)", "auto", ()),
        ("NVIDIA NVENC H.264", "nvenc", ("nvh264enc",)),
        ("NVIDIA NVENC H.265 (HEVC)", "nvenc_h265", ("nvh265enc",)),
        ("NVIDIA NVENC AV1", "nvenc_av1", ("nvav1enc",)),
        ("Intel/AMD VA-API H.264", "vaapi", ("vah264enc", "vah264lpenc")),
        ("Intel/AMD VA-API H.265 (HEVC)", "vaapi_h265", ("vah265enc", "vah265lpenc")),
        ("Intel/AMD VA-API AV1", "vaapi_av1", ("vaav1enc", "vaav1lpenc")),
        ("CPU x264", "cpu", ()),
    )

    def _populate_encoders(self, selected: str) -> None:
        """List only the encoders that encoded a test clip (all of them until the probe has run)."""
        from ..engine import encoders

        answers = encoders.probe_results()
        self.encoder_combo.blockSignals(True)
        self.encoder_combo.clear()
        for label, value, factories in self._ENCODER_CHOICES:
            if answers is not None and factories and not any(
                    answers.get(name, {}).get("ok") for name in factories):
                continue
            self.encoder_combo.addItem(label, value)
        chosen = self.encoder_combo.findData(selected)
        if chosen < 0 and selected not in ("", "auto"):
            # A saved choice the machine cannot run is kept visible, not silently swapped.
            for label, value, _factories in self._ENCODER_CHOICES:
                if value == selected:
                    self.encoder_combo.addItem(f"{label} (not working here)", value)
                    chosen = self.encoder_combo.findData(selected)
        self.encoder_combo.setCurrentIndex(chosen if chosen >= 0 else 0)
        self.encoder_combo.blockSignals(False)

    def _encoder_summary(self) -> str:
        from ..engine import encoders

        answers = encoders.probe_results()
        if answers is None:
            return "Checking which encoders work on this computer; until then Auto records with CPU x264."
        working = [name for name, entry in answers.items() if entry.get("ok") and name != encoders.X264]
        lines = [("These encoders passed a test: " + ", ".join(working) + ".") if working else
                 "No hardware encoder passed a test; Auto records with CPU x264."]
        problems = {name: why for name, why in encoders.encoder_problems().items()
                    if why != "plugin not installed"}
        if problems:
            lines.append("Did not work: " + "; ".join(f"{name} ({why})" for name, why in problems.items()) + ".")
        lines.append("RTMP/FLV always streams H.264.")
        return " ".join(lines)

    def _retest_encoders(self) -> None:
        from PySide6.QtCore import QTimer

        from ..engine import encoders

        self.encoder_retest.setEnabled(False)
        self.encoder_note.setText("Testing every encoder…")
        encoders.start_background_probe(force=True)

        def finished() -> None:
            if getattr(self, "_closing", False) or getattr(self, "_torn_down", False):
                return
            if encoders.probe_running():
                QTimer.singleShot(500, finished)
                return
            self._populate_encoders(str(self.encoder_combo.currentData() or "auto"))
            self.encoder_note.setText(self._encoder_summary())
            self.encoder_retest.setEnabled(True)

        QTimer.singleShot(500, finished)

    def _encoder_changed(self, _index: int = 0) -> None:
        value = str(self.encoder_combo.currentData() or "auto").lower()
        if value == self.project.output.encoder:
            return
        self.project.output.encoder = value
        self._mark_dirty()
        existing_tap = (self.engine is not None
                        and getattr(self.engine, "_recorder_valve", None) is not None)
        if self.recording:
            self._status("Encoder change applies after this recording and a preview restart")
        elif existing_tap:
            self._status("Encoder change saved · restart preview to rebuild the recording tap")
        elif self.engine is not None:
            self._status("Encoder change applies to the next recording")
        else:
            self._status(f"Recording encoder: {self.encoder_combo.currentText()}")

    def _screen_flip_changed(self, _index: int) -> None:
        value = str(self.screen_flip_combo.currentData() or "automatic")
        self.screen_rotate_button.blockSignals(True)
        self.screen_rotate_button.setChecked(value == "rotate-180")
        self.screen_rotate_button.blockSignals(False)
        if value == self.project.output.screen_flip:
            return
        self.project.output.screen_flip = value
        self._mark_dirty()
        if self.engine is not None:
            self.restart_engine()

    def _screen_rotate_toggled(self, checked: bool) -> None:
        value = "rotate-180" if checked else "none"
        index = self.screen_flip_combo.findData(value)
        if index >= 0:
            self.screen_flip_combo.setCurrentIndex(index)

    def _apply_canvas_edit(self) -> None:
        """Apply the Width/Height/FPS boxes to the project (and the running canvas)."""
        if getattr(self, "_closing", False):
            return
        if getattr(self, "_ui_blocked", 0):
            self._canvas_apply_timer.start()
            return
        self.set_output_format(self.width_spin.value(), self.height_spin.value(),
                               self.fps_spin.value())

    def set_output_format(self, width: int, height: int, fps: int) -> None:
        """Apply a canvas size and rate, keeping the Output tab in sync."""
        width = self._even(width)
        height = self._even(height)
        fps = max(1, min(120, int(fps)))
        output = self.project.output
        if (output.canvas_w, output.canvas_h, output.fps) == (width, height, fps):
            return
        prev_rec_size = (self._record_mode()[:2] if hasattr(self, "_record_mode")
                         else (output.canvas_w, output.canvas_h))
        output.canvas_w, output.canvas_h, output.fps = width, height, fps
        new_rec_size = (self._record_mode()[:2] if hasattr(self, "_record_mode")
                        else (output.canvas_w, output.canvas_h))
        resolution_changed = prev_rec_size != new_rec_size
        self.preview.canvas_size = (width, height)
        for name, value in (("width_spin", width), ("height_spin", height),
                            ("fps_spin", fps)):
            spin = getattr(self, name, None)
            if spin is not None:
                spin.blockSignals(True)
                spin.setValue(value)
                spin.blockSignals(False)
        self._sync_output_controls()
        self._mark_dirty()
        if resolution_changed and self.recording and self._recorder is not None:
            self._rotate_recording()
        if self.engine is not None:
            self.restart_engine()
        self._status(f"Output {width}×{height} · {fps} fps")

    def _sync_output_controls(self) -> None:
        """Hook for subclasses that show the canvas format elsewhere."""

    def _canvas_backend_changed(self) -> None:
        value = str(self.canvas_combo.currentData() or "auto")
        if value == self.project.output.canvas_backend:
            return
        self.project.output.canvas_backend = value
        self._gpu_canvas_failed = False
        self._mark_dirty()
        self._update_canvas_note()
        if self.engine is not None:
            self.restart_engine()

    def _update_canvas_note(self) -> None:
        note = getattr(self, "canvas_note", None)
        if note is None:
            return
        from ..pipeline import canvas_requested, gl_canvas_problem

        engine = getattr(self, "engine", None)
        built = getattr(engine, "canvas_backend", "") if engine is not None else ""
        if canvas_requested():
            text = f"ANYCAM_CANVAS={canvas_requested()} overrides this setting."
        elif self.project.output.canvas_backend == "cpu":
            text = "Layers are mixed on the CPU (the compositor element)."
        elif getattr(self, "_gpu_canvas_failed", False):
            text = "The GPU canvas failed to start this session; using the CPU."
        elif gl_canvas_problem():
            text = f"GPU canvas unavailable ({gl_canvas_problem()}); using the CPU."
        else:
            text = ("Layers are uploaded and mixed on the GPU; one download feeds "
                    "recording and the virtual camera.")
        if built:
            text += f" Running: {built.upper()} canvas."
        note.setText(text)

    def _canvas_choice(self) -> str:
        """"gpu" or "cpu" for the next engine (see OutputConfig.canvas_backend)."""
        from ..pipeline import canvas_requested

        forced = canvas_requested()
        if forced:
            return forced
        if getattr(self, "_gpu_canvas_failed", False):
            return "cpu"
        return "cpu" if self.project.output.canvas_backend == "cpu" else "gpu"
