"""Studio Music Player inspector tab: Library, Playlists, drag-and-drop Queue & artwork."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import music, music_library


def _rounded_artwork_pixmap(artwork_path: str, size: int = 52) -> QPixmap:
    """Render a rounded album art thumbnail or a clean musical-note fallback."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    clip = QPainterPath()
    clip.addRoundedRect(0, 0, size, size, 8, 8)
    p.setClipPath(clip)

    loaded = QPixmap(artwork_path) if artwork_path and Path(artwork_path).is_file() else QPixmap()
    if not loaded.isNull():
        scaled = loaded.scaled(
            size, size,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        sx = max(0, (scaled.width() - size) // 2)
        sy = max(0, (scaled.height() - size) // 2)
        p.drawPixmap(0, 0, scaled, sx, sy, size, size)
    else:
        p.fillRect(0, 0, size, size, QColor(30, 41, 59))
        p.setPen(QColor(148, 163, 184))
        font = p.font()
        font.setPointSize(max(12, size // 3))
        font.setBold(True)
        p.setFont(font)
        p.drawText(0, 0, size, size, Qt.AlignmentFlag.AlignCenter, "♪")

    p.setClipping(False)
    p.setPen(QColor(255, 255, 255, 36))
    p.drawRoundedRect(0, 0, size - 1, size - 1, 8, 8)
    p.end()
    return pix


class MusicPanelMixin:
    """Studio Music Player inspector tab with Library, Playlists, Queue & position resume."""

    def _ensure_music_library(self) -> music_library.MusicLibrary:
        lib = getattr(self, "_music_library", None)
        if lib is None:
            lib = music_library.MusicLibrary()
            lib.load()
            self._music_library = lib
        return lib

    def _music_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        self._music_seeking = False
        self._music_ui_syncing = False
        self._music_monitor_user_set = False
        self._music_last_sig: tuple = ()
        self._music_last_art_path = "__unset__"
        self._music_meta_dirty = False
        self._music_last_bookmark_at = 0.0
        self._music_pending_resume: tuple[str, float] | None = None
        self._music_lib_filter = "all"  # "all" | "favorites" | "streams"

        lib = self._ensure_music_library()
        self._load_saved_music_bookmark(lib)

        # ---- Now Playing card ----------------------------------------------
        card = QFrame()
        card.setObjectName("panel")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(10, 8, 10, 8)
        card_lay.setSpacing(5)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        self.music_art_label = QLabel()
        self.music_art_label.setFixedSize(52, 52)
        self.music_art_label.setPixmap(_rounded_artwork_pixmap("", 52))
        top_row.addWidget(self.music_art_label, 0, Qt.AlignmentFlag.AlignTop)

        info_col = QVBoxLayout()
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(2)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        eyebrow = QLabel("NOW PLAYING")
        eyebrow.setObjectName("sectionEyebrow")
        hdr.addWidget(eyebrow)
        hdr.addStretch(1)
        self.music_state_label = QLabel("Stopped")
        self.music_state_label.setObjectName("muted")
        hdr.addWidget(self.music_state_label)
        self.music_fav_btn = QPushButton("☆")
        self.music_fav_btn.setObjectName("widgetActionBtn")
        self.music_fav_btn.setFixedSize(26, 22)
        self.music_fav_btn.setToolTip("Favorite / unfavorite current track")
        self.music_fav_btn.setAccessibleName("Favorite current track")
        self.music_fav_btn.clicked.connect(self._music_toggle_current_favorite)
        hdr.addWidget(self.music_fav_btn)
        info_col.addLayout(hdr)

        self.music_title_label = QLabel("No track loaded")
        self.music_title_label.setWordWrap(True)
        self.music_title_label.setStyleSheet("font-weight: 700; font-size: 13px;")
        info_col.addWidget(self.music_title_label)

        self.music_artist_label = QLabel("Import folders, files, or stream URLs below")
        self.music_artist_label.setObjectName("muted")
        self.music_artist_label.setWordWrap(True)
        info_col.addWidget(self.music_artist_label)

        top_row.addLayout(info_col, 1)
        card_lay.addLayout(top_row)

        # Resume session banner (shown when a saved playback position can be resumed)
        self.music_resume_btn = QPushButton("")
        self.music_resume_btn.setObjectName("widgetActionBtn")
        self.music_resume_btn.clicked.connect(self._music_resume_bookmark_clicked)
        self.music_resume_btn.hide()
        card_lay.addWidget(self.music_resume_btn)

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
        self.music_seek_slider.actionTriggered.connect(self._music_seek_action)
        self.music_dur_label = QLabel("00:00")
        self.music_dur_label.setObjectName("muted")
        seek_row.addWidget(self.music_pos_label)
        seek_row.addWidget(self.music_seek_slider, 1)
        seek_row.addWidget(self.music_dur_label)
        card_lay.addLayout(seek_row)

        # Transport buttons
        transport = QHBoxLayout()
        transport.setContentsMargins(0, 2, 0, 0)
        transport.setSpacing(5)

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
        modes.setContentsMargins(0, 1, 0, 0)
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
        vol_row.setContentsMargins(0, 1, 0, 0)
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

        # ---- Sub-tabs: Queue | Library | Playlists -------------------------
        self.music_subtabs = QTabWidget()
        self.music_subtabs.setObjectName("subTabs")
        self.music_subtabs.addTab(self._music_queue_subtab(), "Queue")
        self.music_subtabs.addTab(self._music_library_subtab(), "Library")
        self.music_subtabs.addTab(self._music_playlists_subtab(), "Playlists")
        if hasattr(self, "_music_karaoke_subtab"):
            self.music_subtabs.addTab(self._music_karaoke_subtab(), "Karaoke")
        layout.addWidget(self.music_subtabs, 1)

        # Supported codecs footer
        codecs = music.available_audio_codecs()
        codec_lbl = QLabel(f"Codecs ({len(codecs)}): {', '.join(codecs[:8])}" + ("…" if len(codecs) > 8 else ""))
        codec_lbl.setObjectName("muted")
        codec_lbl.setToolTip("Installed GStreamer audio decoders: " + ", ".join(codecs))
        layout.addWidget(codec_lbl)

        self._sync_music_ui()
        self._refresh_music_library_view()
        self._refresh_music_playlists_view()
        return page

    # ------------------------------------------------------------ sub-tabs
    def _music_queue_subtab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 6, 2, 2)
        lay.setSpacing(5)

        q_hdr = QHBoxLayout()
        q_hdr.setContentsMargins(2, 0, 2, 0)
        q_lbl = QLabel("UP NEXT (DRAG TO REORDER)")
        q_lbl.setObjectName("sectionEyebrow")
        q_hdr.addWidget(q_lbl)
        q_hdr.addStretch(1)
        self.music_count_label = QLabel("0 tracks")
        self.music_count_label.setObjectName("muted")
        q_hdr.addWidget(self.music_count_label)
        lay.addLayout(q_hdr)

        self.music_queue_list = QListWidget()
        self.music_queue_list.setAccessibleName("Music playlist queue")
        self.music_queue_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.music_queue_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.music_queue_list.itemDoubleClicked.connect(self._music_queue_double_clicked)
        self.music_queue_list.model().rowsMoved.connect(self._music_queue_rows_reordered)
        self.music_queue_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.music_queue_list.customContextMenuRequested.connect(self._music_queue_context_menu)
        lay.addWidget(self.music_queue_list, 1)

        add_row = QHBoxLayout()
        add_row.setSpacing(4)
        btn_files = QPushButton("+ Files")
        btn_files.setObjectName("primary")
        btn_files.setToolTip("Bulk import audio files into Queue & Library")
        btn_files.clicked.connect(self._music_pick_files)
        btn_folder = QPushButton("+ Folder")
        btn_folder.setObjectName("widgetActionBtn")
        btn_folder.setToolTip("Recursively import an entire folder of audio files")
        btn_folder.clicked.connect(self._music_pick_folder_to_queue)
        btn_url = QPushButton("+ URL")
        btn_url.setObjectName("widgetActionBtn")
        btn_url.setToolTip("Add an HTTP/HTTPS internet radio or audio stream URL")
        btn_url.clicked.connect(self._music_add_url_dialog)
        add_row.addWidget(btn_files, 1)
        add_row.addWidget(btn_folder)
        add_row.addWidget(btn_url)
        lay.addLayout(add_row)

        edit_row = QHBoxLayout()
        edit_row.setSpacing(4)
        for lbl, tip, cb in (
            ("▲", "Move selected track up", lambda: self._music_move_selected(-1)),
            ("▼", "Move selected track down", lambda: self._music_move_selected(1)),
            ("Save PL", "Save current queue as a named playlist", self._music_save_queue_as_playlist),
            ("Remove", "Remove selected track", self._music_remove_selected),
            ("Clear", "Clear all tracks", self._music_clear_all),
        ):
            b = QPushButton(lbl)
            b.setObjectName("widgetActionBtn")
            b.setToolTip(tip)
            b.clicked.connect(cb)
            edit_row.addWidget(b)
        lay.addLayout(edit_row)
        return w

    def _music_library_subtab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 6, 2, 2)
        lay.setSpacing(5)

        self.music_search_edit = QLineEdit()
        self.music_search_edit.setPlaceholderText("Search title, artist, album, codec…")
        self.music_search_edit.setClearButtonEnabled(True)
        self.music_search_edit.setAccessibleName("Search music library")
        self.music_search_edit.textChanged.connect(self._refresh_music_library_view)
        lay.addWidget(self.music_search_edit)

        filt_row = QHBoxLayout()
        filt_row.setSpacing(4)
        self._music_filter_btns: dict[str, QPushButton] = {}
        for key, label in (("all", "All"), ("favorites", "★ Favorites"), ("streams", "Streams")):
            b = QPushButton(label)
            b.setObjectName("widgetActionBtn")
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.clicked.connect(lambda _c=False, k=key: self._set_music_lib_filter(k))
            self._music_filter_btns[key] = b
            filt_row.addWidget(b)
        filt_row.addStretch(1)
        self.music_lib_count_label = QLabel("0 tracks")
        self.music_lib_count_label.setObjectName("muted")
        filt_row.addWidget(self.music_lib_count_label)
        lay.addLayout(filt_row)

        self.music_library_list = QListWidget()
        self.music_library_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.music_library_list.setAccessibleName("Music library tracks")
        self.music_library_list.itemDoubleClicked.connect(self._music_library_double_clicked)
        self.music_library_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.music_library_list.customContextMenuRequested.connect(self._music_library_context_menu)
        lay.addWidget(self.music_library_list, 1)

        imp_row = QHBoxLayout()
        imp_row.setSpacing(4)
        btn_dir = QPushButton("+ Add Folder")
        btn_dir.setObjectName("primary")
        btn_dir.setToolTip("Recursively scan a folder into your persistent Music Library")
        btn_dir.clicked.connect(self._music_import_folder_to_library)
        btn_bulk = QPushButton("+ Import Files")
        btn_bulk.setObjectName("widgetActionBtn")
        btn_bulk.setToolTip("Bulk import multiple audio files into your Music Library")
        btn_bulk.clicked.connect(self._music_import_files_to_library)
        imp_row.addWidget(btn_dir, 1)
        imp_row.addWidget(btn_bulk, 1)
        lay.addLayout(imp_row)

        act_row = QHBoxLayout()
        act_row.setSpacing(4)
        for lbl, tip, cb in (
            ("▶ Play", "Play selected library track(s) now", self._music_library_play_selected),
            ("Next", "Insert selected track(s) as Play Next in Queue", self._music_library_play_next_selected),
            ("+ Queue", "Append selected track(s) to Queue", self._music_library_queue_selected),
            ("★", "Toggle favorite on selected track(s)", self._music_library_toggle_fav_selected),
            ("+ PL", "Add selected track(s) to a playlist", self._music_library_add_to_playlist_dialog),
            ("Del", "Remove selected track(s) from Library", self._music_library_remove_selected),
        ):
            b = QPushButton(lbl)
            b.setObjectName("widgetActionBtn")
            b.setToolTip(tip)
            b.clicked.connect(cb)
            act_row.addWidget(b)
        lay.addLayout(act_row)
        return w

    def _music_playlists_subtab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 6, 2, 2)
        lay.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(4)
        self.music_playlist_combo = QComboBox()
        self.music_playlist_combo.setAccessibleName("Select music playlist")
        self.music_playlist_combo.currentIndexChanged.connect(self._refresh_music_playlist_tracks)
        top.addWidget(self.music_playlist_combo, 1)
        for lbl, tip, cb in (
            ("+ New", "Create a new playlist", self._music_create_playlist_dialog),
            ("Rename", "Rename selected playlist", self._music_rename_playlist_dialog),
            ("Del", "Delete selected playlist", self._music_delete_playlist),
        ):
            b = QPushButton(lbl)
            b.setObjectName("widgetActionBtn")
            b.setToolTip(tip)
            b.clicked.connect(cb)
            top.addWidget(b)
        lay.addLayout(top)

        self.music_playlist_tracks = QListWidget()
        self.music_playlist_tracks.setAccessibleName("Playlist tracks")
        self.music_playlist_tracks.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.music_playlist_tracks.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.music_playlist_tracks.itemDoubleClicked.connect(self._music_playlist_track_double_clicked)
        self.music_playlist_tracks.model().rowsMoved.connect(self._music_playlist_rows_reordered)
        lay.addWidget(self.music_playlist_tracks, 1)

        act1 = QHBoxLayout()
        act1.setSpacing(4)
        btn_play_pl = QPushButton("▶ Play Playlist")
        btn_play_pl.setObjectName("primary")
        btn_play_pl.clicked.connect(lambda: self._music_load_active_playlist(autoplay=True))
        btn_q_pl = QPushButton("+ Add to Queue")
        btn_q_pl.setObjectName("widgetActionBtn")
        btn_q_pl.clicked.connect(self._music_append_active_playlist_to_queue)
        act1.addWidget(btn_play_pl, 1)
        act1.addWidget(btn_q_pl)
        lay.addLayout(act1)

        act2 = QHBoxLayout()
        act2.setSpacing(4)
        for lbl, tip, cb in (
            ("+ Folder", "Add an entire folder recursively to this playlist", self._music_add_folder_to_active_playlist),
            ("+ Files", "Add audio files to this playlist", self._music_add_files_to_active_playlist),
            ("Remove", "Remove selected track from this playlist", self._music_remove_from_active_playlist),
        ):
            b = QPushButton(lbl)
            b.setObjectName("widgetActionBtn")
            b.setToolTip(tip)
            b.clicked.connect(cb)
            act2.addWidget(b)
        lay.addLayout(act2)
        return w

    # ------------------------------------------------------------ bookmark persistence
    def _load_saved_music_bookmark(self, lib: music_library.MusicLibrary) -> None:
        bm = lib.playback_bookmark()
        if not self._all_music_tracks() and bm.queue_paths:
            existing = [p for p in bm.queue_paths if music.is_stream_uri(p) or Path(p).exists()]
            if existing:
                self._store_music_tracks(existing)
                self.project.audio.media_repeat = bm.repeat
                self.project.audio.media_loop = bm.repeat != "off"
                self.project.audio.media_shuffle = bm.shuffle
        if bm.track_path and bm.position_s > 1.0:
            if music.is_stream_uri(bm.track_path) or Path(bm.track_path).exists():
                self._music_pending_resume = (bm.track_path, bm.position_s)

    def _save_music_bookmark(self) -> None:
        lib = getattr(self, "_music_library", None)
        if lib is None:
            return
        tracks = self._all_music_tracks()
        st = self.engine.music_status() if (self.engine is not None and hasattr(self.engine, "music_status")) else None
        cur_path = st["path"] if st and st.get("path") else (tracks[0] if tracks else "")
        pos_s = float(st["pos_s"]) if st and st.get("state") in ("playing", "paused") else 0.0
        pl_id = (str(self.music_playlist_combo.currentData() or "")
                 if hasattr(self, "music_playlist_combo") else "")
        lib.save_playback_state(
            queue_paths=tracks,
            track_path=cur_path,
            position_s=pos_s,
            playlist_id=pl_id,
            repeat=self._effective_repeat_mode(),
            shuffle=bool(self.project.audio.media_shuffle),
        )
        self._music_last_bookmark_at = time.monotonic()

    def _music_resume_bookmark_clicked(self) -> None:
        pending = getattr(self, "_music_pending_resume", None)
        if not pending:
            return
        track_path, pos_s = pending
        self._music_pending_resume = None
        self.music_resume_btn.hide()
        tracks = self._all_music_tracks()
        if track_path not in tracks:
            tracks = [track_path, *tracks]
            self._store_music_tracks(tracks)
        idx = tracks.index(track_path)
        self._maybe_enable_interactive_speakers()
        if self._ensure_music_engine_ready():
            if not self.engine.music_status()["tracks"]:
                self.engine.music_set_tracks(tracks, autoplay=False, start_index=idx)
            if hasattr(self.engine, "music_play_at"):
                self.engine.music_play_at(idx, position_s=pos_s)
            else:
                self.engine.music_play(idx)
        self._sync_music_ui()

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

    def _import_into_library_bg(
        self,
        items: list[str],
        *,
        playlist_id: str | None = None,
    ) -> music_library.ImportResult:
        lib = self._ensure_music_library()
        headless = getattr(self, "headless", False)
        res = lib.import_paths(items, playlist_id=playlist_id, extract_metadata=False)
        if res.added and not headless:
            def _mark_dirty(*_a) -> None:
                self._music_meta_dirty = True

            lib.extract_metadata_async(
                [r.id for r in res.added],
                on_track=_mark_dirty,
                on_done=_mark_dirty,
            )
        self._refresh_music_library_view()
        if playlist_id:
            self._refresh_music_playlist_tracks()
        return res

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

            rep_labels = {"all": "Repeat: All", "one": "Repeat: One", "off": "Repeat: Off"}
            self.music_repeat_btn.setText(rep_labels.get(repeat, "Repeat: All"))
            self.music_shuffle_btn.setChecked(bool(audio.media_shuffle))
            self.music_monitor_btn.setChecked(bool(getattr(audio, "media_monitor", False)))
            self.music_mute_btn.setChecked(bool(audio.media_muted))
            gain = int(round(audio.media_gain_db))
            if self.music_gain_slider.value() != gain:
                self.music_gain_slider.setValue(gain)
            self.music_gain_label.setText(f"{gain:+d} dB")

            self.music_play_btn.setText("⏸ Pause" if state == "playing" else "▶ Play")
            state_txt = {"playing": "Playing", "paused": "Paused", "stopped": "Stopped"}.get(state, "Stopped")
            self.music_state_label.setText(state_txt)

            # Match active track in MusicLibrary for artwork, album, codec & favorite star
            lib = self._ensure_music_library()
            active_path = (st["path"] if st and st.get("path") else (tracks[0] if tracks else ""))
            rec = lib.track_by_path(active_path) if active_path else None

            if st is not None and st["title"]:
                self.music_title_label.setText(st["title"])
                subtitle_parts = [st["artist"] or (rec.artist if rec else "") or "AnyCam Music"]
                if rec and rec.album:
                    subtitle_parts.append(rec.album)
                if rec and rec.codec:
                    subtitle_parts.append(rec.codec)
                self.music_artist_label.setText(" · ".join(subtitle_parts))
            elif rec is not None:
                self.music_title_label.setText(rec.display_title())
                self.music_artist_label.setText(
                    " · ".join(p for p in (rec.display_artist(), rec.album, rec.codec) if p)
                )
            elif tracks:
                self.music_title_label.setText(music.track_display_name(tracks[0]))
                self.music_artist_label.setText("Ready to play")
            else:
                self.music_title_label.setText("No track loaded")
                self.music_artist_label.setText("Import folders, files, or stream URLs below")

            art_path = rec.artwork_path if rec is not None else ""
            if art_path != getattr(self, "_music_last_art_path", None):
                self._music_last_art_path = art_path
                if hasattr(self, "music_art_label"):
                    self.music_art_label.setPixmap(_rounded_artwork_pixmap(art_path, 52))

            if hasattr(self, "music_fav_btn"):
                is_fav = bool(rec.favorite) if rec is not None else False
                self.music_fav_btn.setText("★" if is_fav else "☆")
                self.music_fav_btn.setEnabled(bool(active_path))

            # Show resume button when stopped and a saved session position exists
            pending = getattr(self, "_music_pending_resume", None)
            if hasattr(self, "music_resume_btn"):
                if state == "stopped" and pending is not None:
                    r_path, r_pos = pending
                    self.music_resume_btn.setText(
                        f"↺ Resume “{music.track_display_name(r_path)[:28]}” at {music.format_duration(r_pos)}"
                    )
                    self.music_resume_btn.show()
                else:
                    self.music_resume_btn.hide()

            err = (st["error"] if st else "") or (st["monitor_error"] if st else "")
            if err:
                self.music_error_label.setText(err)
                self.music_error_label.show()
            else:
                self.music_error_label.hide()

            # Queue list (preserve selection when possible; store path in UserRole for drag-and-drop!)
            prev_row = self.music_queue_list.currentRow()
            self.music_queue_list.clear()
            for idx, item in enumerate(tracks):
                trec = lib.track_by_path(item)
                fav_prefix = "★ " if (trec and trec.favorite) else ""
                prefix = "▶ " if (idx == active_idx and state in ("playing", "paused")) else f"{idx + 1}. "
                name = trec.display_title() if trec else music.track_display_name(item)
                dur_txt = f"  ({music.format_duration(trec.duration_s)})" if (trec and trec.duration_s > 0.5) else ""
                li = QListWidgetItem(f"{prefix}{fav_prefix}{name}{dur_txt}")
                li.setData(Qt.ItemDataRole.UserRole, item)
                li.setToolTip(item)
                self.music_queue_list.addItem(li)
            if 0 <= prev_row < len(tracks):
                self.music_queue_list.setCurrentRow(prev_row)
            elif 0 <= active_idx < len(tracks):
                self.music_queue_list.setCurrentRow(active_idx)
            self.music_count_label.setText(f"{len(tracks)} track" + ("" if len(tracks) == 1 else "s"))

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
        """Refresh seek bar, timestamps, live tags, async library metadata & periodic bookmark."""
        now = time.monotonic()
        if getattr(self, "_music_meta_dirty", False):
            self._music_meta_dirty = False
            self._refresh_music_library_view()
            self._refresh_music_playlist_tracks()
            self._sync_music_ui()
        if not hasattr(self, "music_seek_slider") or self.engine is None:
            return
        if not hasattr(self.engine, "music_status"):
            return
        # Throttle GStreamer position queries to ~5 Hz instead of 60 Hz preview tick
        if now - getattr(self, "_music_last_poll_at", 0.0) < 0.20:
            return
        self._music_last_poll_at = now
        st = self.engine.music_status()
        pos_s, dur_s = float(st["pos_s"]), float(st["dur_s"])
        self.music_pos_label.setText(music.format_duration(pos_s))
        self.music_dur_label.setText(
            music.format_duration(dur_s) if dur_s > 0
            else "LIVE" if st["state"] == "playing" and music.is_stream_uri(st["path"])
            else "00:00"
        )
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
            if hasattr(self, "_karaoke_on_track_changed"):
                self._karaoke_on_track_changed(st["path"], st["state"] == "playing")
            if st["state"] in ("playing", "paused"):
                self._music_pending_resume = None
                self._save_music_bookmark()
        elif st["state"] == "playing" and time.monotonic() - getattr(self, "_music_last_bookmark_at", 0.0) >= 10.0:
            self._save_music_bookmark()

    # ------------------------------------------------------------ transport actions
    def _music_seek_pressed(self) -> None:
        self._music_seeking = True

    def _music_seek_released(self) -> None:
        self._music_seeking = False
        self._music_seek_to_slider(self.music_seek_slider.value())

    def _music_seek_action(self, action: int) -> None:
        # Handle groove clicks, page steps, and arrow keys when not dragging the handle
        if self._music_seeking:
            return
        if action in (
            QSlider.SliderAction.SliderSingleStepAdd,
            QSlider.SliderAction.SliderSingleStepSub,
            QSlider.SliderAction.SliderPageStepAdd,
            QSlider.SliderAction.SliderPageStepSub,
            QSlider.SliderAction.SliderToMinimum,
            QSlider.SliderAction.SliderToMaximum,
        ):
            self._music_seek_to_slider(self.music_seek_slider.sliderPosition())

    def _music_seek_to_slider(self, slider_val: int) -> None:
        if self.engine is None or not hasattr(self.engine, "music_status"):
            return
        dur_s = float(self.engine.music_status().get("dur_s", 0.0))
        if dur_s > 0.1:
            target = (max(0, min(1000, int(slider_val))) / 1000.0) * dur_s
            self.engine.music_seek(target)
            self._save_music_bookmark()

    def _music_play_clicked(self) -> None:
        tracks = self._all_music_tracks()
        if not tracks:
            self._music_pick_files()
            return
        self._maybe_enable_interactive_speakers()
        if self._ensure_music_engine_ready():
            st = self.engine.music_status()
            if st["state"] == "stopped" and getattr(self, "_music_pending_resume", None) is not None:
                self._music_resume_bookmark_clicked()
                return
            if not st["tracks"]:
                self.engine.music_set_tracks(tracks, autoplay=True)
            else:
                self.engine.music_toggle_pause()
        self._sync_music_ui()
        self._save_music_bookmark()

    def _music_stop_clicked(self) -> None:
        self._save_music_bookmark()
        if self.engine is not None and hasattr(self.engine, "music_stop"):
            self.engine.music_stop()
        self._sync_music_ui()

    def _music_next_clicked(self) -> None:
        self._music_pending_resume = None
        if self._ensure_music_engine_ready():
            self.engine.music_next()
        self._sync_music_ui()

    def _music_prev_clicked(self) -> None:
        self._music_pending_resume = None
        if self._ensure_music_engine_ready():
            self.engine.music_prev()
        self._sync_music_ui()

    def _music_toggle_current_favorite(self) -> None:
        tracks = self._all_music_tracks()
        st = self.engine.music_status() if (self.engine is not None and hasattr(self.engine, "music_status")) else None
        path = (st["path"] if st and st.get("path") else (tracks[0] if tracks else ""))
        if not path:
            return
        lib = self._ensure_music_library()
        rec = lib.track_by_path(path)
        if rec is None:
            res = lib.import_paths([path])
            rec = res.matched[0] if res.matched else None
        if rec is not None:
            lib.toggle_favorite(rec.id)
            self._sync_music_ui()
            self._refresh_music_library_view()

    def _music_queue_double_clicked(self, _item: QListWidgetItem) -> None:
        row = self.music_queue_list.currentRow()
        if row < 0:
            return
        self._music_pending_resume = None
        self._maybe_enable_interactive_speakers()
        if self._ensure_music_engine_ready():
            if not self.engine.music_status()["tracks"]:
                self.engine.music_set_tracks(self._all_music_tracks(), autoplay=True, start_index=row)
            else:
                self.engine.music_play(row)
        self._sync_music_ui()

    def _music_queue_rows_reordered(self, *_args) -> None:
        if self._music_ui_syncing:
            return
        ordered: list[str] = []
        for row in range(self.music_queue_list.count()):
            it = self.music_queue_list.item(row)
            path = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(path, str) and path:
                ordered.append(path)
        if not ordered:
            return
        self._store_music_tracks(ordered)
        self._mark_dirty()
        if self.engine is not None and hasattr(self.engine, "music_reorder_tracks"):
            self.engine.music_reorder_tracks(ordered)
        self._sync_music_ui()
        self._save_music_bookmark()

    def _music_queue_context_menu(self, pos) -> None:
        item = self.music_queue_list.itemAt(pos)
        if item is None:
            return
        row = self.music_queue_list.row(item)
        path = item.data(Qt.ItemDataRole.UserRole) or ""
        menu = QMenu(self)
        act_play = menu.addAction("▶ Play now")
        act_fav = menu.addAction("★ Toggle favorite")
        act_rem = menu.addAction("Remove from queue")
        chosen = menu.exec(self.music_queue_list.mapToGlobal(pos))
        if chosen is act_play:
            self.music_queue_list.setCurrentRow(row)
            self._music_queue_double_clicked(item)
        elif chosen is act_fav and path:
            lib = self._ensure_music_library()
            rec = lib.track_by_path(path)
            if rec is None:
                res = lib.import_paths([path])
                rec = res.matched[0] if res.matched else None
            if rec is not None:
                lib.toggle_favorite(rec.id)
                self._sync_music_ui()
                self._refresh_music_library_view()
        elif chosen is act_rem:
            self.music_queue_list.setCurrentRow(row)
            self._music_remove_selected()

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
        self._save_music_bookmark()

    def _music_shuffle_toggled(self, checked: bool) -> None:
        if self._music_ui_syncing:
            return
        self.project.audio.media_shuffle = bool(checked)
        self._mark_dirty()
        if self.engine is not None and hasattr(self.engine, "music_set_shuffle"):
            self.engine.music_set_shuffle(bool(checked))
        self._sync_music_ui()
        self._save_music_bookmark()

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

    # ------------------------------------------------------------ queue ops
    def _music_pick_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose music", "", music.AUDIO_FILE_FILTER)
        if paths:
            self._import_into_library_bg(paths)
            self.music_add_queue_items(paths, autoplay_if_idle=True)

    def _music_pick_folder_to_queue(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add music folder (recursive)", "")
        if not folder:
            return
        res = self._import_into_library_bg([folder])
        paths = [r.path for r in res.matched]
        if paths:
            self.music_add_queue_items(paths, autoplay_if_idle=True)
            dup_note = f" ({res.duplicates} already in library)" if res.duplicates else ""
            self._status(f"Added {len(paths)} track(s) from folder{dup_note}")
        else:
            self._status("No supported audio files found in that folder")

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
            self._import_into_library_bg([url])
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
        self._save_music_bookmark()
        return len(added)

    def music_insert_queue_next(self, items: list[str]) -> int:
        clean = [item.strip() for item in items if item and item.strip()]
        if not clean:
            return 0
        tracks = self._all_music_tracks()
        if not tracks:
            return self.music_add_queue_items(clean, autoplay_if_idle=True)
        st = self.engine.music_status() if (self.engine is not None and hasattr(self.engine, "music_status")) else None
        cur_idx = int(st["index"]) if st and st.get("index", -1) >= 0 else 0
        pos = min(len(tracks), cur_idx + 1)
        new_tracks = tracks[:pos] + clean + tracks[pos:]
        self._store_music_tracks(new_tracks)
        self._mark_dirty()
        if self._ensure_music_engine_ready() and hasattr(self.engine, "music_insert_next"):
            self.engine.music_insert_next(clean)
        self._sync_music_ui()
        self._save_music_bookmark()
        return len(clean)

    def _music_replace_queue_and_play(self, paths: list[str], start_index: int = 0) -> None:
        clean = [p for p in paths if p]
        if not clean:
            return
        self._music_pending_resume = None
        self._store_music_tracks(clean)
        self._mark_dirty()
        self._maybe_enable_interactive_speakers()
        if self._ensure_music_engine_ready():
            self.engine.music_set_tracks(clean, autoplay=True, start_index=start_index)
        self._sync_music_ui()
        self._save_music_bookmark()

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
        self._save_music_bookmark()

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
        self._save_music_bookmark()

    def _music_clear_all(self) -> None:
        self._music_pending_resume = None
        self._store_music_tracks([])
        self._mark_dirty()
        if self.engine is not None and getattr(self.engine, "music_player", None) is not None:
            self.engine.music_clear()
        self._sync_music_ui()
        self._save_music_bookmark()

    def _music_save_queue_as_playlist(self) -> None:
        tracks = self._all_music_tracks()
        if not tracks:
            self._status("Queue is empty")
            return
        name, ok = QInputDialog.getText(self, "Save queue as playlist", "Playlist name:")
        name = (name or "").strip()
        if not ok or not name:
            return
        lib = self._ensure_music_library()
        res = lib.import_paths(tracks)
        pl = lib.create_playlist(name, [r.id for r in res.matched])
        self._refresh_music_playlists_view(select_id=pl.id)
        self._status(f"Saved playlist “{pl.name}” ({len(pl.track_ids)} tracks)")

    # ------------------------------------------------------------ library ops
    def _set_music_lib_filter(self, key: str) -> None:
        self._music_lib_filter = key
        for k, btn in getattr(self, "_music_filter_btns", {}).items():
            btn.blockSignals(True)
            btn.setChecked(k == key)
            btn.blockSignals(False)
        self._refresh_music_library_view()

    def _refresh_music_library_view(self, *_args) -> None:
        if not hasattr(self, "music_library_list"):
            return
        lib = self._ensure_music_library()
        search = self.music_search_edit.text() if hasattr(self, "music_search_edit") else ""
        filt = getattr(self, "_music_lib_filter", "all")
        recs = lib.query_tracks(
            search,
            favorites_only=(filt == "favorites"),
            streams_only=(filt == "streams"),
        )
        self.music_library_list.clear()
        for rec in recs:
            star = "★ " if rec.favorite else ""
            artist = f" — {rec.artist}" if rec.artist else ""
            dur = f"  [{music.format_duration(rec.duration_s)}]" if rec.duration_s > 0.5 else ""
            li = QListWidgetItem(f"{star}{rec.display_title()}{artist}{dur}")
            li.setData(Qt.ItemDataRole.UserRole, rec.id)
            tip_parts = [rec.display_title(), rec.display_artist()]
            if rec.album:
                tip_parts.append(rec.album)
            if rec.codec:
                tip_parts.append(rec.codec)
            tip_parts.append(rec.path)
            li.setToolTip("\n".join(tip_parts))
            self.music_library_list.addItem(li)
        if hasattr(self, "music_lib_count_label"):
            self.music_lib_count_label.setText(f"{len(recs)} track" + ("" if len(recs) == 1 else "s"))

    def _selected_library_records(self) -> list[music_library.TrackRecord]:
        lib = self._ensure_music_library()
        out: list[music_library.TrackRecord] = []
        for item in self.music_library_list.selectedItems():
            tid = item.data(Qt.ItemDataRole.UserRole)
            rec = lib.track(tid) if isinstance(tid, str) else None
            if rec is not None:
                out.append(rec)
        return out

    def _music_import_folder_to_library(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Import music folder (recursive)", "")
        if not folder:
            return
        res = self._import_into_library_bg([folder])
        dup = f", {res.duplicates} duplicate(s) skipped" if res.duplicates else ""
        self._status(f"Imported {len(res.added)} track(s) into Library{dup}")

    def _music_import_files_to_library(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Import music files", "", music.AUDIO_FILE_FILTER)
        if not paths:
            return
        res = self._import_into_library_bg(paths)
        dup = f", {res.duplicates} duplicate(s) skipped" if res.duplicates else ""
        self._status(f"Imported {len(res.added)} track(s) into Library{dup}")

    def _music_library_double_clicked(self, item: QListWidgetItem) -> None:
        tid = item.data(Qt.ItemDataRole.UserRole)
        lib = self._ensure_music_library()
        rec = lib.track(tid) if isinstance(tid, str) else None
        if rec is None:
            return
        # Play this track immediately while keeping the filtered library view as the queue
        visible_paths = []
        start_idx = 0
        for row in range(self.music_library_list.count()):
            it = self.music_library_list.item(row)
            r = lib.track(it.data(Qt.ItemDataRole.UserRole)) if it is not None else None
            if r is not None:
                if r.id == rec.id:
                    start_idx = len(visible_paths)
                visible_paths.append(r.path)
        self._music_replace_queue_and_play(visible_paths or [rec.path], start_index=start_idx)

    def _music_library_play_selected(self) -> None:
        recs = self._selected_library_records()
        if recs:
            self._music_replace_queue_and_play([r.path for r in recs], start_index=0)

    def _music_library_play_next_selected(self) -> None:
        recs = self._selected_library_records()
        if recs:
            n = self.music_insert_queue_next([r.path for r in recs])
            self._status(f"Queued {n} track(s) to play next")

    def _music_library_queue_selected(self) -> None:
        recs = self._selected_library_records()
        if recs:
            n = self.music_add_queue_items([r.path for r in recs], autoplay_if_idle=False)
            self._status(f"Added {n} track(s) to Queue")

    def _music_library_toggle_fav_selected(self) -> None:
        recs = self._selected_library_records()
        if not recs:
            return
        lib = self._ensure_music_library()
        for r in recs:
            lib.toggle_favorite(r.id)
        self._refresh_music_library_view()
        self._sync_music_ui()

    def _music_library_add_to_playlist_dialog(self) -> None:
        recs = self._selected_library_records()
        if not recs:
            return
        lib = self._ensure_music_library()
        pls = lib.playlists()
        if not pls:
            name, ok = QInputDialog.getText(self, "Create playlist", "New playlist name:")
            if not ok or not (name or "").strip():
                return
            pl = lib.create_playlist(name.strip(), [r.id for r in recs])
            self._refresh_music_playlists_view(select_id=pl.id)
            self._status(f"Added {len(recs)} track(s) to “{pl.name}”")
            return
        names = [p.name for p in pls]
        chosen, ok = QInputDialog.getItem(self, "Add to playlist", "Playlist:", names, 0, False)
        if not ok or not chosen:
            return
        target = next((p for p in pls if p.name == chosen), None)
        if target is not None:
            added = lib.add_to_playlist(target.id, [r.id for r in recs])
            self._refresh_music_playlist_tracks()
            self._status(f"Added {added} track(s) to “{target.name}”")

    def _music_library_remove_selected(self) -> None:
        recs = self._selected_library_records()
        if not recs:
            return
        lib = self._ensure_music_library()
        for r in recs:
            lib.remove_track(r.id)
        self._refresh_music_library_view()
        self._refresh_music_playlist_tracks()
        self._sync_music_ui()

    def _music_library_context_menu(self, pos) -> None:
        if self.music_library_list.itemAt(pos) is None:
            return
        menu = QMenu(self)
        act_play = menu.addAction("▶ Play now")
        act_next = menu.addAction("Play next")
        act_q = menu.addAction("+ Add to queue")
        act_fav = menu.addAction("★ Toggle favorite")
        act_pl = menu.addAction("+ Add to playlist…")
        act_del = menu.addAction("Remove from library")
        chosen = menu.exec(self.music_library_list.mapToGlobal(pos))
        if chosen is act_play:
            self._music_library_play_selected()
        elif chosen is act_next:
            self._music_library_play_next_selected()
        elif chosen is act_q:
            self._music_library_queue_selected()
        elif chosen is act_fav:
            self._music_library_toggle_fav_selected()
        elif chosen is act_pl:
            self._music_library_add_to_playlist_dialog()
        elif chosen is act_del:
            self._music_library_remove_selected()

    # ------------------------------------------------------------ playlist ops
    def _refresh_music_playlists_view(self, select_id: str = "") -> None:
        if not hasattr(self, "music_playlist_combo"):
            return
        lib = self._ensure_music_library()
        current_id = select_id or str(self.music_playlist_combo.currentData() or "")
        self.music_playlist_combo.blockSignals(True)
        self.music_playlist_combo.clear()
        for pl in lib.playlists():
            self.music_playlist_combo.addItem(f"{pl.name} ({len(pl.track_ids)})", pl.id)
        if self.music_playlist_combo.count() == 0:
            self.music_playlist_combo.addItem("No playlists yet — click + New", "")
        idx = self.music_playlist_combo.findData(current_id) if current_id else 0
        self.music_playlist_combo.setCurrentIndex(max(0, idx))
        self.music_playlist_combo.blockSignals(False)
        self._refresh_music_playlist_tracks()

    def _active_playlist_id(self) -> str:
        if not hasattr(self, "music_playlist_combo"):
            return ""
        return str(self.music_playlist_combo.currentData() or "")

    def _refresh_music_playlist_tracks(self, *_args) -> None:
        if not hasattr(self, "music_playlist_tracks"):
            return
        lib = self._ensure_music_library()
        pid = self._active_playlist_id()
        self.music_playlist_tracks.clear()
        if not pid:
            return
        recs = lib.query_tracks(playlist_id=pid)
        for idx, rec in enumerate(recs):
            star = "★ " if rec.favorite else ""
            artist = f" — {rec.artist}" if rec.artist else ""
            dur = f"  [{music.format_duration(rec.duration_s)}]" if rec.duration_s > 0.5 else ""
            li = QListWidgetItem(f"{idx + 1}. {star}{rec.display_title()}{artist}{dur}")
            li.setData(Qt.ItemDataRole.UserRole, rec.id)
            li.setToolTip(rec.path)
            self.music_playlist_tracks.addItem(li)

    def _music_create_playlist_dialog(self) -> None:
        name, ok = QInputDialog.getText(self, "New playlist", "Playlist name:")
        name = (name or "").strip()
        if not ok or not name:
            return
        lib = self._ensure_music_library()
        pl = lib.create_playlist(name)
        self._refresh_music_playlists_view(select_id=pl.id)

    def _music_rename_playlist_dialog(self) -> None:
        pid = self._active_playlist_id()
        if not pid:
            return
        lib = self._ensure_music_library()
        pl = lib.playlist(pid)
        if pl is None:
            return
        name, ok = QInputDialog.getText(self, "Rename playlist", "New name:", text=pl.name)
        name = (name or "").strip()
        if ok and name:
            lib.rename_playlist(pid, name)
            self._refresh_music_playlists_view(select_id=pid)

    def _music_delete_playlist(self) -> None:
        pid = self._active_playlist_id()
        if not pid:
            return
        lib = self._ensure_music_library()
        lib.delete_playlist(pid)
        self._refresh_music_playlists_view()

    def _music_add_folder_to_active_playlist(self) -> None:
        pid = self._active_playlist_id()
        if not pid:
            self._music_create_playlist_dialog()
            pid = self._active_playlist_id()
            if not pid:
                return
        folder = QFileDialog.getExistingDirectory(self, "Add folder to playlist (recursive)", "")
        if not folder:
            return
        res = self._import_into_library_bg([folder], playlist_id=pid)
        self._refresh_music_playlists_view(select_id=pid)
        self._status(f"Added {len(res.matched)} track(s) to playlist")

    def _music_add_files_to_active_playlist(self) -> None:
        pid = self._active_playlist_id()
        if not pid:
            self._music_create_playlist_dialog()
            pid = self._active_playlist_id()
            if not pid:
                return
        paths, _ = QFileDialog.getOpenFileNames(self, "Add files to playlist", "", music.AUDIO_FILE_FILTER)
        if not paths:
            return
        res = self._import_into_library_bg(paths, playlist_id=pid)
        self._refresh_music_playlists_view(select_id=pid)
        self._status(f"Added {len(res.matched)} track(s) to playlist")

    def _music_remove_from_active_playlist(self) -> None:
        pid = self._active_playlist_id()
        row = self.music_playlist_tracks.currentRow()
        if not pid or row < 0:
            return
        lib = self._ensure_music_library()
        lib.remove_from_playlist(pid, row)
        self._refresh_music_playlists_view(select_id=pid)

    def _music_playlist_rows_reordered(self, *_args) -> None:
        pid = self._active_playlist_id()
        if not pid:
            return
        ordered_ids: list[str] = []
        for row in range(self.music_playlist_tracks.count()):
            it = self.music_playlist_tracks.item(row)
            tid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(tid, str) and tid:
                ordered_ids.append(tid)
        lib = self._ensure_music_library()
        lib.reorder_playlist(pid, ordered_ids)
        self._refresh_music_playlist_tracks()

    def _music_playlist_track_double_clicked(self, item: QListWidgetItem) -> None:
        row = self.music_playlist_tracks.row(item)
        self._music_load_active_playlist(autoplay=True, start_index=max(0, row))

    def _music_load_active_playlist(self, *, autoplay: bool = True, start_index: int = 0) -> None:
        pid = self._active_playlist_id()
        if not pid:
            return
        lib = self._ensure_music_library()
        recs = lib.query_tracks(playlist_id=pid)
        if not recs:
            return
        if autoplay:
            self._music_replace_queue_and_play([r.path for r in recs], start_index=start_index)
        else:
            self._store_music_tracks([r.path for r in recs])
            self._sync_music_ui()

    def _music_append_active_playlist_to_queue(self) -> None:
        pid = self._active_playlist_id()
        if not pid:
            return
        lib = self._ensure_music_library()
        recs = lib.query_tracks(playlist_id=pid)
        if recs:
            n = self.music_add_queue_items([r.path for r in recs], autoplay_if_idle=False)
            self._status(f"Added {n} playlist track(s) to Queue")
