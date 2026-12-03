"""Studio Music Player inspector tab: live queue, transport, seek, tags & speakers."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import music


class MusicPanelMixin:
    """Dedicated Studio Music Player inspector tab (zero-rebuild live control)."""

    def _music_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(8)

        self._music_seeking = False
        self._music_ui_syncing = False
        self._music_monitor_user_set = False
        self._music_last_sig: tuple = ()

        # ---- Now Playing card ----------------------------------------------
        card = QFrame()
        card.setObjectName("panel")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(10, 10, 10, 10)
        card_lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        eyebrow = QLabel("NOW PLAYING")
        eyebrow.setObjectName("sectionEyebrow")
        hdr.addWidget(eyebrow)
        hdr.addStretch(1)
        self.music_state_label = QLabel("Stopped")
        self.music_state_label.setObjectName("muted")
        hdr.addWidget(self.music_state_label)
        card_lay.addLayout(hdr)

        self.music_title_label = QLabel("No track loaded")
        self.music_title_label.setWordWrap(True)
        self.music_title_label.setStyleSheet("font-weight: 700; font-size: 13px;")
        card_lay.addWidget(self.music_title_label)

        self.music_artist_label = QLabel("Add local audio files or a stream URL below")
        self.music_artist_label.setObjectName("muted")
        self.music_artist_label.setWordWrap(True)
        card_lay.addWidget(self.music_artist_label)

        # Seek bar + elapsed / total time
        seek_row = QHBoxLayout()
        seek_row.setContentsMargins(0, 2, 0, 0)
        seek_row.setSpacing(6)
        self.music_pos_label = QLabel("00:00")
        self.music_pos_label.setObjectName("muted")
        self.music_seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.music_seek_slider.setRange(0, 1000)
        self.music_seek_slider.setValue(0)
        self.music_seek_slider.setAccessibleName("Track position")
        self.music_seek_slider.sliderPressed.connect(self._music_seek_pressed)
        self.music_seek_slider.sliderReleased.connect(self._music_seek_released)
        self.music_dur_label = QLabel("00:00")
        self.music_dur_label.setObjectName("muted")
        seek_row.addWidget(self.music_pos_label)
        seek_row.addWidget(self.music_seek_slider, 1)
        seek_row.addWidget(self.music_dur_label)
        card_lay.addLayout(seek_row)

        # Transport buttons
        transport = QHBoxLayout()
        transport.setContentsMargins(0, 2, 0, 0)
        transport.setSpacing(6)

        self.music_prev_btn = QPushButton("⏮")
        self.music_prev_btn.setObjectName("widgetActionBtn")
        self.music_prev_btn.setToolTip("Previous track (or restart current)")
        self.music_prev_btn.setAccessibleName("Previous track")
        self.music_prev_btn.clicked.connect(self._music_prev_clicked)

        self.music_play_btn = QPushButton("▶ Play")
        self.music_play_btn.setObjectName("primary")
        self.music_play_btn.setToolTip("Play / Pause background music")
        self.music_play_btn.clicked.connect(self._music_play_clicked)

        self.music_stop_btn = QPushButton("■")
        self.music_stop_btn.setObjectName("widgetActionBtn")
        self.music_stop_btn.setToolTip("Stop background music")
        self.music_stop_btn.setAccessibleName("Stop music")
        self.music_stop_btn.clicked.connect(self._music_stop_clicked)

        self.music_next_btn = QPushButton("⏭")
        self.music_next_btn.setObjectName("widgetActionBtn")
        self.music_next_btn.setToolTip("Next track")
        self.music_next_btn.setAccessibleName("Next track")
        self.music_next_btn.clicked.connect(self._music_next_clicked)

        transport.addWidget(self.music_prev_btn)
        transport.addWidget(self.music_play_btn, 1)
        transport.addWidget(self.music_stop_btn)
        transport.addWidget(self.music_next_btn)
        card_lay.addLayout(transport)

        # Modes & local speaker preview row
        modes = QHBoxLayout()
        modes.setContentsMargins(0, 2, 0, 0)
        modes.setSpacing(4)

        self.music_repeat_btn = QPushButton("Repeat: All")
        self.music_repeat_btn.setObjectName("widgetActionBtn")
        self.music_repeat_btn.setToolTip("Cycle repeat mode: All → One → Off")
        self.music_repeat_btn.clicked.connect(self._music_cycle_repeat)

        self.music_shuffle_btn = QPushButton("Shuffle")
        self.music_shuffle_btn.setObjectName("widgetActionBtn")
        self.music_shuffle_btn.setCheckable(True)
        self.music_shuffle_btn.setToolTip("Shuffle track order live")
        self.music_shuffle_btn.toggled.connect(self._music_shuffle_toggled)

        self.music_monitor_btn = QPushButton("Speakers")
        self.music_monitor_btn.setObjectName("widgetActionBtn")
        self.music_monitor_btn.setCheckable(True)
        self.music_monitor_btn.setToolTip(
            "Hear background music in your local speakers/headphones without monitoring your mic"
        )
        self.music_monitor_btn.toggled.connect(self._music_monitor_toggled)

        modes.addWidget(self.music_repeat_btn)
        modes.addWidget(self.music_shuffle_btn)
        modes.addWidget(self.music_monitor_btn)
        card_lay.addLayout(modes)

        # Volume & mute row (synced with bottom dock + Settings)
        vol_row = QHBoxLayout()
        vol_row.setContentsMargins(0, 2, 0, 0)
        vol_row.setSpacing(6)
        self.music_mute_btn = QPushButton("Mute")
        self.music_mute_btn.setObjectName("widgetActionBtn")
        self.music_mute_btn.setCheckable(True)
        self.music_mute_btn.toggled.connect(self._music_panel_mute_toggled)

        self.music_gain_slider = QSlider(Qt.Orientation.Horizontal)
        self.music_gain_slider.setRange(-30, 20)
        self.music_gain_slider.setValue(int(round(self.project.audio.media_gain_db)))
        self.music_gain_slider.setAccessibleName("Music gain")
        self.music_gain_slider.valueChanged.connect(self._music_panel_gain_changed)

        self.music_gain_label = QLabel(f"{self.project.audio.media_gain_db:+.0f} dB")
        self.music_gain_label.setObjectName("accent")
        self.music_gain_label.setFixedWidth(44)
        self.music_gain_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        vol_row.addWidget(self.music_mute_btn)
        vol_row.addWidget(self.music_gain_slider, 1)
        vol_row.addWidget(self.music_gain_label)
        card_lay.addLayout(vol_row)

        self.music_error_label = QLabel("")
        self.music_error_label.setObjectName("muted")
        self.music_error_label.setWordWrap(True)
        self.music_error_label.hide()
        card_lay.addWidget(self.music_error_label)

        layout.addWidget(card)

        # ---- Track Queue ---------------------------------------------------
        q_hdr = QHBoxLayout()
        q_hdr.setContentsMargins(2, 2, 2, 0)
        q_lbl = QLabel("PLAYLIST QUEUE")
        q_lbl.setObjectName("sectionEyebrow")
        q_hdr.addWidget(q_lbl)
        q_hdr.addStretch(1)
        self.music_count_label = QLabel("0 tracks")
        self.music_count_label.setObjectName("muted")
        q_hdr.addWidget(self.music_count_label)
        layout.addLayout(q_hdr)

        self.music_queue_list = QListWidget()
        self.music_queue_list.setAccessibleName("Music playlist queue")
        self.music_queue_list.itemDoubleClicked.connect(self._music_queue_double_clicked)
        layout.addWidget(self.music_queue_list, 1)

        add_row = QHBoxLayout()
        add_row.setSpacing(4)
        btn_files = QPushButton("+ Add files")
        btn_files.setObjectName("primary")
        btn_files.clicked.connect(self._music_pick_files)
        btn_url = QPushButton("+ Stream URL")
        btn_url.setObjectName("widgetActionBtn")
        btn_url.setToolTip("Add an HTTP/HTTPS internet radio or audio stream URL")
        btn_url.clicked.connect(self._music_add_url_dialog)
        add_row.addWidget(btn_files, 1)
        add_row.addWidget(btn_url)
        layout.addLayout(add_row)

        edit_row = QHBoxLayout()
        edit_row.setSpacing(4)
        for lbl, tip, cb in (
            ("▲", "Move selected track up", lambda: self._music_move_selected(-1)),
            ("▼", "Move selected track down", lambda: self._music_move_selected(1)),
            ("Remove", "Remove selected track", self._music_remove_selected),
            ("Clear", "Clear all tracks", self._music_clear_all),
        ):
            b = QPushButton(lbl)
            b.setObjectName("widgetActionBtn")
            b.setToolTip(tip)
            b.clicked.connect(cb)
            edit_row.addWidget(b)
        layout.addLayout(edit_row)

        self._sync_music_ui()
        return page

    # ------------------------------------------------------------ data helpers
    def _all_music_tracks(self) -> list[str]:
        audio = self.project.audio
        items: list[str] = []
        if audio.media_file:
            items.append(audio.media_file)
        items.extend(audio.media_playlist)
        return [item for item in items if item]

    def _store_music_tracks(self, tracks: list[str]) -> None:
        cleaned = [item for item in tracks if item]
        audio = self.project.audio
        audio.media_file = cleaned[0] if cleaned else ""
        audio.media_playlist = cleaned[1:] if len(cleaned) > 1 else []
        if hasattr(self, "media_edit"):
            self.media_edit.blockSignals(True)
            self.media_edit.setText(audio.media_file)
            self.media_edit.blockSignals(False)
        if hasattr(self, "music_list"):
            self.music_list.clear()
            self.music_list.addItems(audio.media_playlist)

    def _effective_repeat_mode(self) -> str:
        audio = self.project.audio
        rep = str(getattr(audio, "media_repeat", "") or "").strip().lower()
        if rep in music.REPEAT_MODES:
            return rep
        return "all" if bool(audio.media_loop) else "off"

    def _maybe_enable_interactive_speakers(self) -> None:
        """Auto-enable local music speakers on first user Play/Add in interactive GUI."""
        if getattr(self, "headless", False) or getattr(self, "_music_monitor_user_set", False):
            return
        audio = self.project.audio
        if audio.media_monitor or audio.monitor_device or audio.desktop_device:
            return
        audio.media_monitor = True
        if self.engine is not None and getattr(self.engine, "music_player", None) is not None:
            self.engine.music_set_local_monitor(True)

    def _ensure_music_engine_ready(self) -> bool:
        """Ensure the running engine has an active MusicPlayer (rebuild only if audio was off)."""
        if self.engine is None:
            return False
        if getattr(self.engine, "music_player", None) is not None:
            return True
        self.restart_engine()
        return self.engine is not None and getattr(self.engine, "music_player", None) is not None

    # ------------------------------------------------------------ UI sync
    def _sync_music_ui(self) -> None:
        if not hasattr(self, "music_queue_list"):
            return
        self._music_ui_syncing = True
        try:
            audio = self.project.audio
            tracks = self._all_music_tracks()
            st = self.engine.music_status() if (self.engine is not None and hasattr(self.engine, "music_status")) else None
            active_idx = st["index"] if st is not None and st["tracks"] else (-1 if not tracks else 0)
            state = st["state"] if st is not None else "stopped"
            repeat = self._effective_repeat_mode()

            # Repeat / Shuffle / Speakers / Mute / Gain controls
            rep_labels = {"all": "Repeat: All", "one": "Repeat: One", "off": "Repeat: Off"}
            self.music_repeat_btn.setText(rep_labels.get(repeat, "Repeat: All"))
            self.music_shuffle_btn.setChecked(bool(audio.media_shuffle))
            self.music_monitor_btn.setChecked(bool(getattr(audio, "media_monitor", False)))
            self.music_mute_btn.setChecked(bool(audio.media_muted))
            gain = int(round(audio.media_gain_db))
            if self.music_gain_slider.value() != gain:
                self.music_gain_slider.setValue(gain)
            self.music_gain_label.setText(f"{gain:+d} dB")

            # Play / Pause button
            self.music_play_btn.setText("⏸ Pause" if state == "playing" else "▶ Play")
            state_txt = {"playing": "Playing", "paused": "Paused", "stopped": "Stopped"}.get(state, "Stopped")
            self.music_state_label.setText(state_txt)

            # Title / Artist
            if st is not None and st["title"]:
                self.music_title_label.setText(st["title"])
                self.music_artist_label.setText(st["artist"] or "AnyCam Music")
            elif tracks:
                self.music_title_label.setText(music.track_display_name(tracks[0]))
                self.music_artist_label.setText("Ready to play")
            else:
                self.music_title_label.setText("No track loaded")
                self.music_artist_label.setText("Add local audio files or a stream URL below")

            # Error / monitor notice
            err = (st["error"] if st else "") or (st["monitor_error"] if st else "")
            if err:
                self.music_error_label.setText(err)
                self.music_error_label.show()
            else:
                self.music_error_label.hide()

            # Queue list (preserve selection when possible)
            prev_row = self.music_queue_list.currentRow()
            self.music_queue_list.clear()
            for idx, item in enumerate(tracks):
                prefix = "▶ " if (idx == active_idx and state in ("playing", "paused")) else f"{idx + 1}. "
                li = QListWidgetItem(f"{prefix}{music.track_display_name(item)}")
                li.setToolTip(item)
                self.music_queue_list.addItem(li)
            if 0 <= prev_row < len(tracks):
                self.music_queue_list.setCurrentRow(prev_row)
            elif 0 <= active_idx < len(tracks):
                self.music_queue_list.setCurrentRow(active_idx)
            self.music_count_label.setText(f"{len(tracks)} track" + ("" if len(tracks) == 1 else "s"))

            # Keep Settings -> Media checkboxes synced too
            if hasattr(self, "media_loop_check"):
                self.media_loop_check.blockSignals(True)
                self.media_loop_check.setChecked(repeat != "off")
                self.media_loop_check.blockSignals(False)
            if hasattr(self, "media_shuffle_check"):
                self.media_shuffle_check.blockSignals(True)
                self.media_shuffle_check.setChecked(bool(audio.media_shuffle))
                self.media_shuffle_check.blockSignals(False)
        finally:
            self._music_ui_syncing = False

    def _poll_music_ui(self) -> None:
        """Refresh seek bar, timestamps, and live track metadata on the UI timer."""
        if not hasattr(self, "music_seek_slider") or self.engine is None:
            return
        if not hasattr(self.engine, "music_status"):
            return
        st = self.engine.music_status()
        pos_s, dur_s = float(st["pos_s"]), float(st["dur_s"])
        self.music_pos_label.setText(music.format_duration(pos_s))
        self.music_dur_label.setText(music.format_duration(dur_s) if dur_s > 0 else "LIVE" if st["state"] == "playing" and music.is_stream_uri(st["path"]) else "00:00")
        if not self._music_seeking:
            self.music_seek_slider.blockSignals(True)
            if dur_s > 0.1:
                self.music_seek_slider.setValue(max(0, min(1000, int(round((pos_s / dur_s) * 1000)))))
            else:
                self.music_seek_slider.setValue(0)
            self.music_seek_slider.blockSignals(False)
        sig = (st["state"], st["index"], st["title"], st["artist"], st["error"], st["monitor_error"], len(st["tracks"]))
        if sig != self._music_last_sig:
            self._music_last_sig = sig
            self._sync_music_ui()

    # ------------------------------------------------------------ actions
    def _music_seek_pressed(self) -> None:
        self._music_seeking = True

    def _music_seek_released(self) -> None:
        self._music_seeking = False
        if self.engine is None or not hasattr(self.engine, "music_status"):
            return
        dur_s = float(self.engine.music_status().get("dur_s", 0.0))
        if dur_s > 0.1:
            target = (self.music_seek_slider.value() / 1000.0) * dur_s
            self.engine.music_seek(target)

    def _music_play_clicked(self) -> None:
        tracks = self._all_music_tracks()
        if not tracks:
            self._music_pick_files()
            return
        self._maybe_enable_interactive_speakers()
        if self._ensure_music_engine_ready():
            st = self.engine.music_status()
            if not st["tracks"]:
                self.engine.music_set_tracks(tracks, autoplay=True)
            else:
                self.engine.music_toggle_pause()
        self._sync_music_ui()

    def _music_stop_clicked(self) -> None:
        if self.engine is not None and hasattr(self.engine, "music_stop"):
            self.engine.music_stop()
        self._sync_music_ui()

    def _music_next_clicked(self) -> None:
        if self._ensure_music_engine_ready():
            self.engine.music_next()
        self._sync_music_ui()

    def _music_prev_clicked(self) -> None:
        if self._ensure_music_engine_ready():
            self.engine.music_prev()
        self._sync_music_ui()

    def _music_queue_double_clicked(self, _item: QListWidgetItem) -> None:
        row = self.music_queue_list.currentRow()
        if row < 0:
            return
        self._maybe_enable_interactive_speakers()
        if self._ensure_music_engine_ready():
            if not self.engine.music_status()["tracks"]:
                self.engine.music_set_tracks(self._all_music_tracks(), autoplay=True, start_index=row)
            else:
                self.engine.music_play(row)
        self._sync_music_ui()

    def _music_cycle_repeat(self) -> None:
        order = music.REPEAT_MODES
        cur = self._effective_repeat_mode()
        nxt = order[(order.index(cur) + 1) % len(order)]
        self.project.audio.media_repeat = nxt
        self.project.audio.media_loop = nxt != "off"
        self._mark_dirty()
        if self.engine is not None and hasattr(self.engine, "music_set_repeat"):
            self.engine.music_set_repeat(nxt)
        self._sync_music_ui()

    def _music_shuffle_toggled(self, checked: bool) -> None:
        if self._music_ui_syncing:
            return
        self.project.audio.media_shuffle = bool(checked)
        self._mark_dirty()
        if self.engine is not None and hasattr(self.engine, "music_set_shuffle"):
            self.engine.music_set_shuffle(bool(checked))
        self._sync_music_ui()

    def _music_monitor_toggled(self, checked: bool) -> None:
        if self._music_ui_syncing:
            return
        self._music_monitor_user_set = True
        self.project.audio.media_monitor = bool(checked)
        self._mark_dirty()
        if self.engine is not None and hasattr(self.engine, "music_set_local_monitor"):
            self.engine.music_set_local_monitor(bool(checked))
        self._sync_music_ui()

    def _music_panel_mute_toggled(self, muted: bool) -> None:
        if self._music_ui_syncing:
            return
        if hasattr(self, "_dock_media_mute_toggled"):
            self._dock_media_mute_toggled(bool(muted))
        else:
            self.project.audio.media_muted = bool(muted)
            self._mark_dirty()
            if self.engine is not None and hasattr(self.engine, "set_media_muted"):
                self.engine.set_media_muted(bool(muted))
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()

    def _music_panel_gain_changed(self, value: int) -> None:
        if self._music_ui_syncing:
            return
        self.music_gain_label.setText(f"{int(value):+d} dB")
        if hasattr(self, "_dock_media_gain_changed"):
            self._dock_media_gain_changed(int(value))
        elif hasattr(self, "_media_gain_changed"):
            self._media_gain_changed(int(value))

    def _music_pick_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose music", "", music.AUDIO_FILE_FILTER)
        if paths:
            self.music_add_queue_items(paths, autoplay_if_idle=True)

    def _music_add_url_dialog(self) -> None:
        url, ok = QInputDialog.getText(
            self, "Add audio stream URL",
            "Enter an HTTP/HTTPS audio stream or internet radio URL:",
        )
        url = (url or "").strip()
        if ok and url:
            if not music.is_stream_uri(url):
                self._status("Audio stream URL must start with http:// or https://")
                return
            self.music_add_queue_items([url], autoplay_if_idle=True)

    def music_add_queue_items(self, items: list[str], *, autoplay_if_idle: bool = False) -> int:
        added = [item.strip() for item in items if item and item.strip()]
        if not added:
            return 0
        was_empty = len(self._all_music_tracks()) == 0
        tracks = self._all_music_tracks() + added
        self._store_music_tracks(tracks)
        self._mark_dirty()
        if autoplay_if_idle and was_empty:
            self._maybe_enable_interactive_speakers()
        if self.engine is not None:
            if getattr(self.engine, "music_player", None) is not None:
                self.engine.music_add_tracks(added, autoplay_if_idle=autoplay_if_idle)
            else:
                self.restart_engine()
        self._sync_music_ui()
        return len(added)

    def _music_move_selected(self, delta: int) -> None:
        row = self.music_queue_list.currentRow()
        tracks = self._all_music_tracks()
        target = row + int(delta)
        if not (0 <= row < len(tracks) and 0 <= target < len(tracks)):
            return
        tracks[row], tracks[target] = tracks[target], tracks[row]
        self._store_music_tracks(tracks)
        self._mark_dirty()
        if self.engine is not None and getattr(self.engine, "music_player", None) is not None:
            self.engine.music_move_track(row, delta)
        self._sync_music_ui()
        self.music_queue_list.setCurrentRow(target)

    def _music_remove_selected(self) -> None:
        row = self.music_queue_list.currentRow()
        tracks = self._all_music_tracks()
        if not (0 <= row < len(tracks)):
            return
        del tracks[row]
        self._store_music_tracks(tracks)
        self._mark_dirty()
        if self.engine is not None and getattr(self.engine, "music_player", None) is not None:
            self.engine.music_remove_track(row)
        self._sync_music_ui()

    def _music_clear_all(self) -> None:
        self._store_music_tracks([])
        self._mark_dirty()
        if self.engine is not None and getattr(self.engine, "music_player", None) is not None:
            self.engine.music_clear()
        self._sync_music_ui()
