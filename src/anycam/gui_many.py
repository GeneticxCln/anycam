"""ManyCam-inspired GUI layout for AnyCam.

The window keeps three things on screen: the program monitor, a numbered
preset deck, and a sidebar with layouts, effects and scenes.  Everything else
(sources, audio, playlist, output) lives in a separate settings window opened
from the corner button, so the main window is only about composing.

An empty scene shows its layout as empty slots.  Each empty slot is a dashed
``+`` button over the monitor; clicking it assigns a camera, screen, video,
image, phone URL or test pattern to that slot.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QThread, QTimer
from PySide6.QtGui import QColor, QCursor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStatusBar,
    QScrollArea,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import config, streaming
from .ui import startup, theme
from .ui.studio_widgets import LedMeterWidget, platform_badge_icon, studio_icon
from .gui import (
    AnyCamWindow, PreviewWidget, _register_freeze_dump, claim_gui_instance,
    serve_instance_requests,
)
from .layouts import GRID_KINDS, LAYOUT_PRESETS, layout_preset
from .model import Layer, Project, Scene, empty_project, new_id


def _layout_pixmap(preset, width: int = 72, height: int = 42, *,
                   accent: str | None = None, bg: str = "#0b0d12",
                   secondary: str = "#334155") -> QPixmap:
    """Draw a tiny preview of a layout: the slot rectangles (with a 9:16 frame for vertical)."""
    active_accent = accent or theme.current_personality().accent
    pixmap = QPixmap(width, height)
    pixmap.fill(QColor(bg))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if getattr(preset, "is_vertical", False):
        # Draw a crisp centered 9:16 vertical phone frame with subtle TikTok dual-tone edge.
        fh = height - 4.0
        fw = max(14.0, round(fh * 9.0 / 16.0))
        fx = (width - fw) / 2.0
        fy = 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#25F4EE"))
        painter.drawRoundedRect(QRectF(fx - 1.2, fy - 0.6, fw, fh), 4, 4)
        painter.setBrush(QColor("#FE2C55"))
        painter.drawRoundedRect(QRectF(fx + 1.2, fy + 0.6, fw, fh), 4, 4)
        painter.setBrush(QColor("#111318"))
        painter.drawRoundedRect(QRectF(fx, fy, fw, fh), 4, 4)
        pad = 2.0
        inner_x, inner_y = fx + pad, fy + pad
        inner_w, inner_h = fw - 2 * pad, fh - 2 * pad
        for index, (x, y, w, h) in enumerate(preset.boxes):
            painter.setBrush(QColor(active_accent) if index == 0 else QColor(secondary))
            painter.drawRoundedRect(
                QRectF(inner_x + x * inner_w, inner_y + y * inner_h,
                       max(2.0, w * inner_w), max(2.0, h * inner_h - (1.0 if len(preset.boxes) > 1 else 0.0))),
                2, 2)
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        inset = 1.0 if len(preset.boxes) >= 6 else 2.0
        radius = 2 if len(preset.boxes) >= 6 else 3
        for index, (x, y, w, h) in enumerate(preset.boxes):
            painter.setBrush(QColor(active_accent) if index == 0 else QColor(secondary))
            painter.drawRoundedRect(
                QRectF(x * width + inset, y * height + inset,
                       max(2.0, w * width - inset * 2.0), max(2.0, h * height - inset * 2.0)),
                radius, radius)
    painter.end()
    return pixmap


def _scene_pixmap(scene, width: int = 84, height: int = 48, *,
                  accent: str | None = None, bg: str = "#0b0d12") -> QPixmap:
    """Composition thumbnail for a preset: its boxes, coloured by kind."""
    active_accent = accent or theme.current_personality().accent
    pixmap = QPixmap(width, height)
    pixmap.fill(QColor(bg))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    palette = {
        "camera": QColor(active_accent),
        "screen": QColor("#7aa2f7"),
        "network": QColor("#f6c177"),
        "phone": QColor("#f6c177"),
        "guest": QColor("#38bdf8"),
        "video": QColor("#bb9af7"),
        "test": QColor("#9ece6a"),
        "image": QColor("#7dcfff"),
        "text": QColor("#d7e3ea"),
        "logo": QColor("#d7e3ea"),
    }
    for layer in sorted(scene.layers, key=lambda item: item.z):
        if not layer.visible:
            continue
        x, y, w, h = layer.box
        rect = QRectF(x * width + 1, y * height + 1,
                      max(2.0, w * width - 2), max(2.0, h * height - 2))
        if layer.kind in ("text", "logo"):
            rect.setWidth(max(2.0, rect.width() * 0.6))
            rect.setHeight(max(1.0, rect.height() * 0.5))
        painter.setBrush(palette.get(layer.kind, QColor("#31424c")))
        painter.drawRoundedRect(rect, 2, 2)
    painter.end()
    return pixmap


def _is_legacy_default(project: Project) -> bool:
    """The old built-in starter (camera + AnyCam/LIVE titles), untouched.

    Only that exact placeholder is replaced with the empty single layout;
    a project the user edited is loaded as-is.
    """
    if len(project.scenes) != 1:
        return False
    scene = project.scenes[0]
    if scene.name != "Camera" or len(scene.layers) != 3:
        return False
    kinds = [layer.kind for layer in scene.layers]
    return (kinds == ["camera", "text", "text"]
            and not scene.layers[0].source
            and scene.layers[1].source == "AnyCam"
            and scene.layers[2].source == "LIVE")


def _overlap(a, b) -> float:
    """Area shared by two (x, y, w, h) boxes."""
    width = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    height = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0.0, width) * max(0.0, height)


class ManyCamWindow(AnyCamWindow):
    # ------------------------------------------------------------------- ui
    def _load_saved_project(self) -> Project:
        path = config.current_project_path()
        self.project_file = path
        if not path.exists():
            return empty_project()
        project = super()._load_saved_project()
        if _is_legacy_default(project):
            return empty_project()
        return project

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        active_theme = getattr(self, "_personality", None) or theme.current_personality()
        self._studio_icon_targets: list[tuple[QPushButton, str, int, str]] = []

        # ---- 1. Top Command Bar (full width) -------------------------------
        topbar = QFrame()
        topbar.setObjectName("topBar")
        topbar.setFixedHeight(52)
        header = QHBoxLayout(topbar)
        header.setContentsMargins(12, 6, 12, 6)
        header.setSpacing(8)

        logo_path = config.assets_dir() / "anycam-logo.png"
        if logo_path.exists():
            logo = QLabel()
            logo.setPixmap(QPixmap(str(logo_path)).scaled(
                28, 28, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
            header.addWidget(logo)
        title = QLabel("AnyCam")
        title.setObjectName("title")
        header.addWidget(title)

        self.project_button = QPushButton("Project")
        self.project_button.setToolTip("Open, save as, import and export")
        project_menu = QMenu(self.project_button)
        for label, handler in (("Open project…", lambda: self.open_project()),
                               ("Save", self.save_project),
                               ("Save project as…", lambda: self.save_project_as()),
                               ("Import scene…", lambda: self.import_scene()),
                               ("Export scene…", lambda: self.export_scene())):
            project_menu.addAction(label, handler)
        self.project_button.setMenu(project_menu)
        header.addWidget(self.project_button)

        self.scene_combo = QComboBox()
        self.scene_combo.setVisible(False)
        header.addWidget(self.scene_combo)
        self._build_studio_controls(header)

        self.status_chip = QLabel("STOPPED")
        self.status_chip.setObjectName("statusChip")
        header.addWidget(self.status_chip)

        header.addStretch(1)

        self._syncing_format = False
        self._format_sizes = [(1280, 720), (1920, 1080),
                              (2560, 1440), (3840, 2160),
                              (1080, 1920), (720, 1280)]
        self.resolution_combo = QComboBox()
        for index, (width, height) in enumerate(self._format_sizes):
            tag = " (9:16)" if height > width else ""
            self.resolution_combo.addItem(f"{width}×{height}{tag}", index)
        self.fps_combo = QComboBox()
        for rate in (30, 60):
            self.fps_combo.addItem(f"{rate} fps", rate)
        self._sync_output_controls()
        header.addWidget(self.resolution_combo)
        header.addWidget(self.fps_combo)
        self.resolution_combo.currentIndexChanged.connect(self._format_changed)
        self.fps_combo.currentIndexChanged.connect(self._format_changed)

        self.start_button = QPushButton("Start preview")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self.toggle_engine)
        header.addWidget(self.start_button)

        self.vcam_button = QPushButton("Virtual cam")
        self.vcam_button.setObjectName("vcamPill")
        self.vcam_button.setProperty("active", "false")
        self.vcam_button.clicked.connect(self.toggle_vcam)
        header.addWidget(self.vcam_button)

        self.record_button = QPushButton("Record")
        self.record_button.setObjectName("recordBtn")
        self.record_button.setProperty("active", "false")
        self.record_button.clicked.connect(self.toggle_record)
        header.addWidget(self.record_button)

        self.topbar_live_button = QPushButton("Go Live")
        self.topbar_live_button.setObjectName("liveCta")
        self.topbar_live_button.setToolTip("Start or stop live streaming (Settings → Stream)")
        self.topbar_live_button.clicked.connect(self.toggle_live)
        header.addWidget(self.topbar_live_button)

        self.settings_button = QPushButton("Settings")
        self.settings_button.setToolTip("Sources, audio, playlist and output")
        self.settings_button.clicked.connect(lambda: self._open_settings())
        self._register_studio_icon(self.settings_button, "settings", 16, "text")
        header.addWidget(self.settings_button)

        outer.addWidget(topbar)

        self.scene_combo.currentIndexChanged.connect(self._scene_changed)
        self._refresh_scenes()

        # ---- 2. Main Workspace: Left Icon Rail + Studio Content ------------
        workspace = QHBoxLayout()
        workspace.setContentsMargins(0, 0, 0, 0)
        workspace.setSpacing(0)
        outer.addLayout(workspace, 1)

        # ---- 2a. Slim Left Icon Rail (54px) --------------------------------
        rail = QFrame()
        rail.setObjectName("iconRail")
        rail.setFixedWidth(54)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(5, 10, 5, 10)
        rail_layout.setSpacing(6)

        self._rail_group = QButtonGroup(rail)
        self._rail_group.setExclusive(True)
        self._rail_tab_buttons: list[QPushButton] = []
        for idx, (icon_name, tip) in enumerate((
            ("layouts", "Layouts"),
            ("effects", "Effects"),
            ("stage", "Stage backgrounds"),
            ("scenes", "Scenes & transitions"),
            ("broadcast", "Stream platforms (YouTube, Twitch, TikTok, Kick…)"),
            ("widgets", "Text & broadcast widgets"),
            ("music", "Music player & playlist"),
            ("soundboard", "Soundboard & animation reactions"),
        )):
            btn = QPushButton()
            btn.setObjectName("railBtn")
            btn.setCheckable(True)
            btn.setFixedSize(42, 40)
            btn.setToolTip(tip)
            btn.setAccessibleName(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._register_studio_icon(btn, icon_name, 20, "rail")
            self._rail_group.addButton(btn, idx)
            self._rail_tab_buttons.append(btn)
            rail_layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)

        rail_sep = QFrame()
        rail_sep.setFrameShape(QFrame.Shape.HLine)
        rail_sep.setFixedHeight(1)
        rail_sep.setStyleSheet(f"background: {active_theme.border}; border: none;")
        self._rail_sep = rail_sep
        rail_layout.addSpacing(2)
        rail_layout.addWidget(rail_sep)
        rail_layout.addSpacing(2)

        def _rail_action(icon_name: str, tip: str, callback, *, checkable: bool = False) -> QPushButton:
            btn = QPushButton()
            btn.setObjectName("railBtn")
            btn.setCheckable(checkable)
            btn.setFixedSize(42, 40)
            btn.setToolTip(tip)
            btn.setAccessibleName(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._register_studio_icon(btn, icon_name, 20, "rail")
            btn.clicked.connect(callback)
            rail_layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
            return btn

        self.rail_sources_btn = _rail_action("sources", "Sources & layers (Settings)", lambda: self._open_settings(0))
        self.rail_audio_btn = _rail_action("audio", "Audio settings & mixer", lambda: self._open_settings(1))
        self.rail_draw_btn = _rail_action("draw", "Toggle whiteboard drawing", self._rail_toggle_draw, checkable=True)
        self.rail_phone_btn = _rail_action("phone", "Add phone camera (QR code)", lambda: self.add_layer("phone"))
        self.rail_guest_btn = _rail_action("guests", "Invite remote guest (WebRTC)", self.open_remote_guests)

        rail_layout.addStretch(1)
        self.rail_settings_btn = _rail_action("settings", "All settings", lambda: self._open_settings())
        workspace.addWidget(rail)

        # ---- 2b. Studio Content (Center Stage + Bottom Dock | Right Inspector)
        content = QWidget()
        content_layout = QHBoxLayout(content)
        content_layout.setContentsMargins(10, 10, 10, 10)
        content_layout.setSpacing(10)
        workspace.addWidget(content, 1)

        center_col = QVBoxLayout()
        center_col.setContentsMargins(0, 0, 0, 0)
        center_col.setSpacing(10)
        content_layout.addLayout(center_col, 3)

        # Shown when an application opened the loopback node before AnyCam
        # was feeding it: that open fails and only the application can retry.
        self.vcam_hint = QLabel("")
        self.vcam_hint.setObjectName("hint")
        self.vcam_hint.setWordWrap(True)
        self.vcam_hint.hide()
        self.vcam_dismiss = QPushButton("Dismiss")
        self.vcam_dismiss.setObjectName("muted")
        self.vcam_dismiss.hide()
        self.vcam_dismiss.clicked.connect(self.dismiss_vcam_hint)
        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(0, 0, 0, 0)
        hint_row.addWidget(self.vcam_hint, 1)
        hint_row.addWidget(self.vcam_dismiss, 0)
        center_col.addLayout(hint_row)

        # ---- Center Hero Monitor Card --------------------------------------
        preview_panel = QFrame()
        preview_panel.setObjectName("monitorCard")
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(10, 8, 10, 8)
        preview_layout.setSpacing(6)

        monitor_header = QHBoxLayout()
        monitor_header.setContentsMargins(2, 0, 2, 0)
        program = QLabel("●  PROGRAM")
        program.setObjectName("programBadge")
        monitor_header.addWidget(program)
        monitor_header.addStretch(1)
        self.stats_label = QLabel("idle")
        self.stats_label.setObjectName("muted")
        monitor_header.addWidget(self.stats_label)
        preview_layout.addLayout(monitor_header)

        self.preview = PreviewWidget()
        self.preview.setMinimumSize(400, 225)
        self.preview.set_snap_enabled(self.project.editor.snap_enabled)
        self.preview.set_snap_threshold(self.project.editor.snap_px)
        self.preview.set_scene(self.scene)
        self.preview.set_selection_auto_hide(True)
        self.preview.selection_changed.connect(self._preview_selection)
        self.preview.context_menu_requested.connect(self._preview_context_menu)
        self.preview.geometry_changed.connect(self._preview_geometry)
        self.preview.edit_started.connect(self._preview_edit_started)
        self.preview.edit_finished.connect(self._preview_edit_finished)
        self.preview.layer_double_clicked.connect(self.focus_widget_editor)
        self.preview.installEventFilter(self)
        self._setup_preview_output()
        self.stage_add_buttons: list[QPushButton] = []
        self._stage_slots: list[tuple[QPushButton, tuple]] = []
        self._stage_canvas: tuple | None = None

        # Studio Mode live second monitor (Preview / staged next scene), created
        # lazily only while Studio mode is checked so normal mode keeps a single
        # PreviewWidget and full monitor width.
        self.studio_preview_panel = QFrame()
        self.studio_preview_panel.setObjectName("panel")
        self._studio_preview_layout = QVBoxLayout(self.studio_preview_panel)
        self._studio_preview_layout.setContentsMargins(4, 4, 4, 4)
        self._studio_preview_layout.setSpacing(4)
        self.studio_preview_label = QLabel("Preview (next)")
        self.studio_preview_label.setObjectName("muted")
        self._studio_preview_layout.addWidget(self.studio_preview_label)
        self.studio_preview: PreviewWidget | None = None
        self.studio_preview_panel.hide()
        self._studio_engine = None
        self._studio_pending_frame = None

        monitors_row = QHBoxLayout()
        monitors_row.setContentsMargins(0, 0, 0, 0)
        monitors_row.setSpacing(8)
        monitors_row.addWidget(self.studio_preview_panel, 1)
        monitors_row.addWidget(self.preview, 1)
        preview_layout.addLayout(monitors_row, 1)

        # ---- Centered Floating-Style Monitor Action Pill Toolbar -----------
        toolbar_row = QHBoxLayout()
        toolbar_row.setContentsMargins(0, 2, 0, 0)
        toolbar_row.addStretch(1)
        pill = QFrame()
        pill.setObjectName("monitorToolbar")
        pill_layout = QHBoxLayout(pill)
        pill_layout.setContentsMargins(6, 4, 6, 4)
        pill_layout.setSpacing(4)

        self.tool_select_btn = QPushButton("Select")
        self.tool_select_btn.setObjectName("toolIconBtn")
        self.tool_select_btn.setCheckable(True)
        self.tool_select_btn.setChecked(True)
        self.tool_select_btn.setToolTip("Move and resize layers on canvas")
        self._register_studio_icon(self.tool_select_btn, "select", 16, "text")
        self.tool_select_btn.clicked.connect(lambda: self._set_canvas_edit_mode("move"))

        self.tool_crop_btn = QPushButton("Crop")
        self.tool_crop_btn.setObjectName("toolIconBtn")
        self.tool_crop_btn.setCheckable(True)
        self.tool_crop_btn.setToolTip("Crop selected layer on canvas")
        self._register_studio_icon(self.tool_crop_btn, "crop", 16, "text")
        self.tool_crop_btn.clicked.connect(lambda: self._set_canvas_edit_mode("crop"))

        self.draw_button = QPushButton("Draw")
        self.draw_button.setObjectName("toolIconBtn")
        self.draw_button.setCheckable(True)
        self.draw_button.setToolTip("Draw on the picture: pen, marker, arrows, boxes and blur")
        self._register_studio_icon(self.draw_button, "draw", 16, "text")
        self.draw_button.clicked.connect(self.toggle_draw)

        self.snapshot_button = QPushButton("Snapshot")
        self.snapshot_button.setObjectName("toolIconBtn")
        self.snapshot_button.setToolTip("Save PNG snapshot (F5)")
        self._register_studio_icon(self.snapshot_button, "snapshot", 16, "text")
        self.snapshot_button.clicked.connect(self.snapshot)

        self.multiview_button = QPushButton("Multi-view")
        self.multiview_button.setObjectName("toolIconBtn")
        self.multiview_button.setToolTip("Show all scenes in a live multi-view grid")
        self._register_studio_icon(self.multiview_button, "multiview", 16, "text")
        self.multiview_button.clicked.connect(self.toggle_multiview)

        self.fullscreen_button = QPushButton()
        self.fullscreen_button.setObjectName("toolIconBtn")
        self.fullscreen_button.setToolTip("Toggle fullscreen studio window")
        self.fullscreen_button.setAccessibleName("Toggle fullscreen")
        self._register_studio_icon(self.fullscreen_button, "fullscreen", 16, "text")
        self.fullscreen_button.clicked.connect(self._toggle_fullscreen_window)

        for btn in (self.tool_select_btn, self.tool_crop_btn, self.draw_button,
                    self.snapshot_button, self.multiview_button, self.fullscreen_button):
            pill_layout.addWidget(btn)
        toolbar_row.addWidget(pill)
        toolbar_row.addStretch(1)
        preview_layout.addLayout(toolbar_row)

        self.draw_bar = self._build_draw_bar()
        preview_layout.addWidget(self.draw_bar)
        preview_layout.addWidget(self._build_stream_platform_bar())
        center_col.addWidget(preview_panel, 1)

        # ---- Bottom Compact Dock: SCENES (left) + AUDIO MIXER (right) ------
        deck = QFrame()
        deck.setObjectName("bottomDock")
        deck.setFixedHeight(114)
        deck_layout = QHBoxLayout(deck)
        deck_layout.setContentsMargins(10, 8, 10, 8)
        deck_layout.setSpacing(10)

        # Left half: Scenes thumbnail strip
        scenes_pane = QVBoxLayout()
        scenes_pane.setContentsMargins(0, 0, 0, 0)
        scenes_pane.setSpacing(6)
        scenes_eyebrow = QLabel("SCENES")
        scenes_eyebrow.setObjectName("sectionEyebrow")
        scenes_pane.addWidget(scenes_eyebrow)

        scenes_strip = QHBoxLayout()
        scenes_strip.setContentsMargins(0, 0, 0, 0)
        scenes_strip.setSpacing(6)
        self.scene_cards = QHBoxLayout()
        self.scene_cards.setContentsMargins(0, 0, 0, 0)
        self.scene_cards.setSpacing(6)
        scene_box = QWidget()
        scene_box.setStyleSheet("background: transparent;")
        scene_box.setLayout(self.scene_cards)
        scene_scroll = QScrollArea()
        scene_scroll.setWidgetResizable(True)
        scene_scroll.setFrameShape(QFrame.Shape.NoFrame)
        scene_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scene_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scene_scroll.setWidget(scene_box)
        scenes_strip.addWidget(scene_scroll, 1)

        add_preset = QPushButton("+")
        add_preset.setObjectName("addSceneCard")
        add_preset.setFixedSize(48, 56)
        add_preset.setToolTip("New empty scene preset")
        add_preset.setAccessibleName("Add scene")
        add_preset.clicked.connect(self.add_scene)
        scenes_strip.addWidget(add_preset)
        scenes_pane.addLayout(scenes_strip, 1)
        deck_layout.addLayout(scenes_pane, 3)

        divider = QFrame()
        divider.setObjectName("dockDivider")
        divider.setFrameShape(QFrame.Shape.VLine)
        deck_layout.addWidget(divider)

        # Right half: Live 3-channel Audio Mixer with segmented LED dB meters
        mixer_pane = self._build_audio_mixer_dock()
        deck_layout.addLayout(mixer_pane, 2)
        center_col.addWidget(deck)
        self._refresh_scene_cards()

        # ---- Right Sleek Inspector Card ------------------------------------
        inspector = QFrame()
        inspector.setObjectName("inspectorCard")
        inspector.setMinimumWidth(316)
        inspector.setMaximumWidth(410)
        inspector_layout = QVBoxLayout(inspector)
        inspector_layout.setContentsMargins(8, 8, 8, 8)
        inspector_layout.setSpacing(6)

        side = QTabWidget()
        side.setObjectName("inspectorTabs")
        side.addTab(self._layouts_tab(), "Layouts")
        side.addTab(self._effects_tab(), "Effects")
        side.addTab(self._backdrop_tab(), "Stage")
        side.addTab(self._scene_tab(), "Scenes")
        self._stream_inspector_index = side.addTab(self._stream_inspector_tab(), "Stream")
        self._widgets_inspector_index = side.addTab(self._widgets_tab(), "Widgets")
        self._music_inspector_index = side.addTab(self._music_tab(), "Music")
        self._soundboard_inspector_index = side.addTab(self._soundboard_tab(), "SFX")
        side.setTabToolTip(self._soundboard_inspector_index, "Soundboard & animation reactions")
        side.tabBar().setExpanding(True)
        side.tabBar().setDrawBase(False)
        self.side_tabs = side
        inspector_layout.addWidget(side, 1)
        content_layout.addWidget(inspector, 1)

        # Sync left icon rail with inspector tabs
        self._rail_group.idClicked.connect(self._rail_tab_clicked)
        self.side_tabs.currentChanged.connect(self._sync_rail_selection)
        self._sync_rail_selection(self.side_tabs.currentIndex())

        self.setStatusBar(QStatusBar())
        if self._load_warning:
            self._status(self._load_warning)
        else:
            self._status("Ready. No virtual camera output yet.")

        # Settings is a separate window; build it once, keep it hidden.
        self._settings: QDialog | None = None
        self._diag_thread: threading.Thread | None = None
        self._diag_result: dict = {}
        self._diag_timer = QTimer(self)
        self._diag_timer.setInterval(150)
        self._diag_timer.timeout.connect(self._diag_poll)
        self._fix_thread: threading.Thread | None = None
        self._fix_result: dict = {}
        self._fix_timer = QTimer(self)
        self._fix_timer.setInterval(150)
        self._fix_timer.timeout.connect(self._fix_poll)
        # Events logged before the settings window exists are shown once the
        # Diagnostics tab is built.
        self._pending_log_lines: list[str] = []
        self._settings = self._build_settings()
        self._sync_dock_audio_controls()
        self._sync_all_platform_widgets()
        self._refresh_studio_chrome(active_theme)
        self._refresh_stage_slots()

    def _build_stream_platform_bar(self) -> QFrame:
        """Compact always-visible studio bar with brand badges & toggles for every platform."""
        self._ensure_platform_registry()
        bar = QFrame()
        bar.setObjectName("streamPlatformBar")
        bar.setFixedHeight(36)
        outer = QHBoxLayout(bar)
        outer.setContentsMargins(8, 3, 6, 3)
        outer.setSpacing(6)

        eyebrow = QLabel("PLATFORMS")
        eyebrow.setObjectName("sectionEyebrow")
        outer.addWidget(eyebrow)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setFixedHeight(28)
        strip_widget = QWidget()
        strip_widget.setStyleSheet("background: transparent;")
        strip = QHBoxLayout(strip_widget)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(5)

        for pid in streaming.PLATFORM_ORDER:
            spec = streaming.PLATFORMS[pid]
            pill = QPushButton(spec.label)
            pill.setObjectName("platformPill")
            pill.setProperty("armed", "false")
            pill.setProperty("liveState", "off")
            pill.setFixedHeight(24)
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.setIcon(platform_badge_icon(pid, 16, active=False))
            pill.setIconSize(QSize(16, 16))
            pill.setAccessibleName(f"{spec.label} stream destination")
            pill.clicked.connect(lambda _c=False, p=pid: self._on_platform_pill_clicked(p))
            self._platform_pills[pid] = pill
            strip.addWidget(pill)

        strip.addStretch(1)
        scroll.setWidget(strip_widget)
        outer.addWidget(scroll, 1)
        self.stream_platform_bar = bar
        return bar

    def _on_platform_pill_clicked(self, platform_id: str) -> None:
        target = self.project.output.target_for(platform_id)
        url = target.publish_url()
        if url and not streaming.validate_stream_url(url):
            self._on_platform_toggled(platform_id, not target.enabled)
        else:
            self.focus_stream_platform(platform_id)

    # ------------------------------------------------------ studio chrome
    def _register_studio_icon(self, button: QPushButton, name: str, size: int, role: str) -> None:
        self._studio_icon_targets.append((button, name, size, role))

    def _refresh_studio_chrome(self, personality: theme.Personality | None = None) -> None:
        p = personality or getattr(self, "_personality", None) or theme.current_personality()
        for button, name, size, role in getattr(self, "_studio_icon_targets", ()):
            if role == "rail":
                color = p.accent if button.isChecked() else p.muted
            else:
                color = p.accent if button.isChecked() else p.text
            button.setIcon(studio_icon(name, color, size))
            button.setIconSize(QSize(size, size))
        sep = getattr(self, "_rail_sep", None)
        if sep is not None:
            sep.setStyleSheet(f"background: {p.border}; border: none;")
        for meter in getattr(self, "dock_meters", {}).values():
            meter.set_theme_colors(p.button_bg, p.border)
        for key, btn in getattr(self, "layout_buttons", {}).items():
            preset = layout_preset(key)
            if preset is not None:
                btn.setIcon(QIcon(_layout_pixmap(
                    preset, accent=p.accent, bg=p.input_bg, secondary=p.button_border)))
        if hasattr(self, "scene_cards") and self.scene_cards.count() == len(self.project.scenes):
            for idx, scene in enumerate(self.project.scenes):
                item = self.scene_cards.itemAt(idx)
                widget = item.widget() if item is not None else None
                if isinstance(widget, QPushButton):
                    widget.setIcon(QIcon(_scene_pixmap(scene, accent=p.accent, bg=p.input_bg)))
        self._update_dock_mute_icons(p)
        if hasattr(self, "_sync_all_platform_widgets"):
            self._sync_all_platform_widgets()

    def _rail_tab_clicked(self, index: int) -> None:
        if 0 <= index < self.side_tabs.count():
            self.side_tabs.setCurrentIndex(index)
        self._refresh_studio_chrome()

    def _sync_rail_selection(self, index: int) -> None:
        buttons = getattr(self, "_rail_tab_buttons", ())
        for idx, btn in enumerate(buttons):
            btn.blockSignals(True)
            btn.setChecked(idx == index)
            btn.blockSignals(False)
        self._refresh_studio_chrome()

    def _rail_toggle_draw(self) -> None:
        self.toggle_draw()
        if hasattr(self, "rail_draw_btn"):
            self.rail_draw_btn.blockSignals(True)
            self.rail_draw_btn.setChecked(self.draw_button.isChecked())
            self.rail_draw_btn.blockSignals(False)
            self._refresh_studio_chrome()

    def _set_canvas_edit_mode(self, mode: str) -> None:
        if hasattr(self, "_set_edit_mode"):
            self._set_edit_mode(mode)
        else:
            self.preview.set_edit_mode(mode)
        if hasattr(self, "tool_select_btn"):
            self.tool_select_btn.setChecked(mode == "move")
        if hasattr(self, "tool_crop_btn"):
            self.tool_crop_btn.setChecked(mode == "crop")
        self._refresh_studio_chrome()

    def _toggle_fullscreen_window(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _polish_button_state(self, button: QPushButton | None, active: bool) -> None:
        if button is None:
            return
        wanted = "true" if active else "false"
        if button.property("active") != wanted:
            button.setProperty("active", wanted)
            style = button.style()
            if style is not None:
                style.unpolish(button)
                style.polish(button)

    def _tick(self) -> None:
        super()._tick()
        self._polish_button_state(getattr(self, "vcam_button", None), bool(self.vcam_on))
        self._polish_button_state(getattr(self, "record_button", None), bool(self.recording))
        if hasattr(self, "_poll_vcam_on_demand"):
            self._poll_vcam_on_demand()
        if hasattr(self, "_update_tray_status"):
            self._update_tray_status()
        if hasattr(self, "rail_draw_btn") and hasattr(self, "draw_button"):
            checked = self.draw_button.isChecked()
            if self.rail_draw_btn.isChecked() != checked:
                self.rail_draw_btn.setChecked(checked)
                self._refresh_studio_chrome()
        self._position_stage_slots()

    # ---------------------------------------------------- bottom audio dock
    def _build_audio_mixer_dock(self) -> QVBoxLayout:
        pane = QVBoxLayout()
        pane.setContentsMargins(0, 0, 0, 0)
        pane.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        title = QLabel("AUDIO MIXER")
        title.setObjectName("sectionEyebrow")
        hdr.addWidget(title)
        hdr.addStretch(1)
        self.dock_vmic_btn = QPushButton("VMic")
        self.dock_vmic_btn.setObjectName("widgetActionBtn")
        self.dock_vmic_btn.setCheckable(True)
        self.dock_vmic_btn.setChecked(bool(self.project.audio.virtual_mic))
        self.dock_vmic_btn.setFixedHeight(20)
        self.dock_vmic_btn.setToolTip("Toggle AnyCam Microphone live (zero canvas rebuild)")
        self.dock_vmic_btn.setAccessibleName("Toggle virtual microphone")
        self.dock_vmic_btn.toggled.connect(self._dock_vmic_toggled)
        hdr.addWidget(self.dock_vmic_btn)
        self.dock_vspeaker_btn = QPushButton("VSpk")
        self.dock_vspeaker_btn.setObjectName("widgetActionBtn")
        self.dock_vspeaker_btn.setCheckable(True)
        self.dock_vspeaker_btn.setChecked(bool(getattr(self.project.audio, "virtual_speaker", False)))
        self.dock_vspeaker_btn.setFixedHeight(20)
        self.dock_vspeaker_btn.setToolTip(
            "Toggle AnyCam Virtual Speaker (route Game/Chrome/Spotify to stream without Discord/pings)")
        self.dock_vspeaker_btn.setAccessibleName("Toggle virtual speaker")
        self.dock_vspeaker_btn.toggled.connect(self._dock_vspeaker_toggled)
        hdr.addWidget(self.dock_vspeaker_btn)
        unit = QLabel("dB")
        unit.setObjectName("muted")
        hdr.addWidget(unit)
        pane.addLayout(hdr)

        self.dock_meters: dict[str, LedMeterWidget] = {}
        self._dock_mute_btns: dict[str, QPushButton] = {}
        self._dock_gain_sliders: dict[str, QSlider] = {}
        self._dock_chan_icons: list[tuple[QLabel, str]] = []

        channels = (
            ("mic", "Mic", "mic", self._dock_mic_mute_toggled, self._dock_mic_gain_changed),
            ("desktop", "Desktop", "desktop", self._dock_desktop_mute_toggled, self._dock_desktop_gain_changed),
            ("media", "Music", "music", self._dock_media_mute_toggled, self._dock_media_gain_changed),
        )
        for key, label, icon_name, on_mute, on_gain in channels:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)

            chan_lbl = QLabel(label)
            chan_lbl.setFixedWidth(52)
            row.addWidget(chan_lbl)

            mute_btn = QPushButton()
            mute_btn.setObjectName("mixerMuteBtn")
            mute_btn.setCheckable(True)
            mute_btn.setFixedSize(24, 22)
            mute_btn.setToolTip(f"Mute / unmute {label}")
            mute_btn.setAccessibleName(f"Mute {label}")
            mute_btn.toggled.connect(on_mute)
            self._dock_mute_btns[key] = mute_btn
            row.addWidget(mute_btn)

            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(-30, 20)
            slider.setMinimumWidth(64)
            slider.setToolTip(f"{label} gain (-30 to +20 dB)")
            slider.setAccessibleName(f"{label} gain")
            slider.valueChanged.connect(on_gain)
            self._dock_gain_sliders[key] = slider
            row.addWidget(slider, 1)

            meter = LedMeterWidget()
            meter.setAccessibleName(f"{label} meter")
            self.dock_meters[key] = meter
            row.addWidget(meter)

            pane.addLayout(row)

        return pane

    def _update_dock_mute_icons(self, personality: theme.Personality | None = None) -> None:
        p = personality or getattr(self, "_personality", None) or theme.current_personality()
        for key, btn in getattr(self, "_dock_mute_btns", {}).items():
            muted = btn.isChecked()
            icon_name = ("mic_off" if muted else "mic") if key == "mic" else (
                "volume_off" if muted else "volume")
            color = "#f43f5e" if muted else p.muted
            btn.setIcon(studio_icon(icon_name, color, 15))
            btn.setIconSize(QSize(15, 15))

    def _sync_dock_audio_controls(self) -> None:
        audio = self.project.audio
        sliders = getattr(self, "_dock_gain_sliders", {})
        mutes = getattr(self, "_dock_mute_btns", {})
        mapping = (
            ("mic", int(round(audio.mic_gain_db)), bool(audio.mic_muted)),
            ("desktop", int(round(audio.desktop_gain_db)), bool(audio.desktop_muted)),
            ("media", int(round(audio.media_gain_db)), bool(audio.media_muted)),
        )
        for key, gain, muted in mapping:
            sl = sliders.get(key)
            if sl is not None and sl.value() != gain:
                sl.blockSignals(True)
                sl.setValue(gain)
                sl.blockSignals(False)
            btn = mutes.get(key)
            if btn is not None and btn.isChecked() != muted:
                btn.blockSignals(True)
                btn.setChecked(muted)
                btn.blockSignals(False)
        self._update_dock_mute_icons()
        if hasattr(self, "dock_vmic_btn"):
            want_vmic = bool(audio.virtual_mic)
            if self.dock_vmic_btn.isChecked() != want_vmic:
                self.dock_vmic_btn.blockSignals(True)
                self.dock_vmic_btn.setChecked(want_vmic)
                self.dock_vmic_btn.blockSignals(False)
            self.dock_vmic_btn.setText("VMic ●" if want_vmic else "VMic")
        if hasattr(self, "dock_vspeaker_btn"):
            want_vspk = bool(getattr(audio, "virtual_speaker", False))
            if self.dock_vspeaker_btn.isChecked() != want_vspk:
                self.dock_vspeaker_btn.blockSignals(True)
                self.dock_vspeaker_btn.setChecked(want_vspk)
                self.dock_vspeaker_btn.blockSignals(False)
            self.dock_vspeaker_btn.setText("VSpk ●" if want_vspk else "VSpk")
        if hasattr(self, "_sync_music_ui"):
            self._sync_music_ui()

    def _dock_vmic_toggled(self, checked: bool) -> None:
        if hasattr(self, "toggle_virtual_mic"):
            self.toggle_virtual_mic(bool(checked))
        else:
            self.project.audio.virtual_mic = bool(checked)
            self._mark_dirty()
        if hasattr(self, "dock_vmic_btn"):
            self.dock_vmic_btn.setText("VMic ●" if bool(self.project.audio.virtual_mic) else "VMic")

    def _dock_vspeaker_toggled(self, checked: bool) -> None:
        if hasattr(self, "toggle_virtual_speaker"):
            self.toggle_virtual_speaker(bool(checked))
        else:
            self.project.audio.virtual_speaker = bool(checked)
            self._mark_dirty()
        if hasattr(self, "dock_vspeaker_btn"):
            self.dock_vspeaker_btn.setText(
                "VSpk ●" if bool(getattr(self.project.audio, "virtual_speaker", False)) else "VSpk")

    def _dock_mic_mute_toggled(self, muted: bool) -> None:
        if hasattr(self, "mute_check"):
            self.mute_check.blockSignals(True)
            self.mute_check.setChecked(bool(muted))
            self.mute_check.blockSignals(False)
        self._mic_mute_changed(bool(muted))
        self._update_dock_mute_icons()

    def _dock_mic_gain_changed(self, value: int) -> None:
        if hasattr(self, "mic_gain_slider"):
            self.mic_gain_slider.blockSignals(True)
            self.mic_gain_slider.setValue(int(value))
            self.mic_gain_slider.blockSignals(False)
        self._mic_gain_changed(int(value))

    def _dock_desktop_mute_toggled(self, muted: bool) -> None:
        self.project.audio.desktop_muted = bool(muted)
        self._mark_dirty()
        if self.engine is not None and hasattr(self.engine, "set_desktop_muted"):
            self.engine.set_desktop_muted(bool(muted))
        self._update_dock_mute_icons()

    def _dock_desktop_gain_changed(self, value: int) -> None:
        self.project.audio.desktop_gain_db = float(value)
        self._mark_dirty()
        if self.engine is not None and hasattr(self.engine, "set_desktop_gain"):
            self.engine.set_desktop_gain(float(value))

    def _dock_media_mute_toggled(self, muted: bool) -> None:
        self.project.audio.media_muted = bool(muted)
        self._mark_dirty()
        if self.engine is not None and hasattr(self.engine, "set_media_muted"):
            self.engine.set_media_muted(bool(muted))
        self._update_dock_mute_icons()

    def _dock_media_gain_changed(self, value: int) -> None:
        if hasattr(self, "media_gain_slider"):
            self.media_gain_slider.blockSignals(True)
            self.media_gain_slider.setValue(int(value))
            self.media_gain_slider.blockSignals(False)
        self._media_gain_changed(int(value))

    # --------------------------------------------------------------- settings
    def _build_settings(self) -> QDialog:
        from .ui.settings_view import SideTabWidget

        dialog = QDialog(self)
        dialog.setWindowTitle("AnyCam settings")
        dialog.resize(820, 620)
        tabs = SideTabWidget(dialog)

        def scrolled(page: QWidget) -> QScrollArea:
            # Each page scrolls instead of forcing the dialog taller than a
            # small screen.
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setWidget(page)
            return area

        tabs.addTab(
            scrolled(self._layers_tab()), "Sources",
            section="Studio",
            subtitle="Layers, framing, opacity, video volume and layer order.",
        )
        tabs.addTab(
            scrolled(self._audio_tab()), "Audio",
            section="Studio",
            subtitle="Microphone, voice processing, mixer meters, sync and outputs.",
        )
        tabs.addTab(
            scrolled(self._playlist_tab()), "Media",
            section="Studio",
            subtitle="Playlists, PDF slides, desktop audio and background music.",
        )
        tabs.addTab(
            scrolled(self._output_tab(
                include_ai=False, include_shortcuts=False, include_project_actions=False)),
            "Output",
            section="Studio",
            subtitle="Canvas format, virtual camera, video encoder, recording and screen capture.",
        )
        tabs.addTab(
            scrolled(self._stream_tab()), "Stream",
            section="Studio",
            subtitle="RTMP, RTMPS and SRT destinations, bitrate and live status.",
        )
        tabs.addTab(
            scrolled(self._ai_tab()), "AI",
            section="Intelligence",
            subtitle="Compute device, person cut-out models, worker isolation, packs and motion.",
        )
        tabs.addTab(
            scrolled(self._personality_tab()), "Personality",
            section="Appearance",
            subtitle="Pick a design bubble — each bubble gives AnyCam its own visual personality.",
        )
        tabs.addTab(
            scrolled(self._shortcuts_tab()), "Shortcuts",
            section="System",
            subtitle="Customise keyboard shortcuts and review global portal hotkeys.",
        )
        tabs.addTab(
            scrolled(self._general_tab(
                include_motion=False, include_shortcuts=False, include_project_save=True)),
            "General",
            section="System",
            subtitle="Language, system check, project files, phone remote and floating panel.",
        )
        self._diag_tab_index = tabs.addTab(
            scrolled(self._diagnostics_tab()), "Diagnostics",
            section="System",
            subtitle="Live pipeline status, virtual camera checks and session log.",
        )
        tabs.addTab(
            scrolled(self._about_tab()), "About",
            section="System",
            subtitle="Version, licence, runtime environment and credits.",
        )
        tabs.currentChanged.connect(self._maybe_refresh_diagnostics)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(tabs)
        self.settings_tabs = tabs
        self.apply_personality(getattr(self, "_personality", None))
        dialog.setStyleSheet(self.styleSheet())
        self.apply_interface_polish(dialog)
        return dialog

    def _about_tab(self) -> QWidget:
        """Version, licence, runtime versions and credits."""
        from . import about
        from .ui import theme

        active = getattr(self, "_personality", None) or theme.current_personality()
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(8)
        title = QLabel(about.headline())
        title.setObjectName("aboutTitle")
        title.setStyleSheet(f"font-size: 30px; font-weight: 700; color: {active.accent};")
        self._about_title = title
        layout.addWidget(title)
        release = QLabel(about.release_line())
        release.setObjectName("aboutRelease")
        release.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(release)
        blurb = QLabel(
            "A Linux-native virtual camera studio: cameras, screens, video, "
            "overlays, face masks, frames and animations composed into one "
            "picture for Discord, Chrome, OBS and recordings.")
        blurb.setWordWrap(True)
        blurb.setObjectName("muted")
        layout.addWidget(blurb)
        link = QLabel(f'<a href="{about.REPO_URL}">{about.REPO_URL}</a>  \u00b7  '
                      f"{about.LICENSE_NAME} licence")
        link.setOpenExternalLinks(True)
        palette = link.palette()
        palette.setColor(palette.ColorRole.Link, QColor(active.accent))
        link.setPalette(palette)
        link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self._about_link = link
        layout.addWidget(link)

        runtime = QGroupBox("This installation")
        grid = QGridLayout(runtime)
        for row, (name, value) in enumerate(about.runtime_rows()):
            label = QLabel(name)
            label.setObjectName("muted")
            text = QLabel(value)
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(label, row, 0)
            grid.addWidget(text, row, 1)
        grid.setColumnStretch(1, 1)
        layout.addWidget(runtime)

        credits = QGroupBox("Built with")
        credit_grid = QGridLayout(credits)
        for row, (what, who, licence) in enumerate(about.CREDITS):
            credit_grid.addWidget(QLabel(what), row, 0)
            names = QLabel(who)
            names.setWordWrap(True)
            credit_grid.addWidget(names, row, 1)
            credit_grid.addWidget(QLabel(licence), row, 2)
        credit_grid.setColumnStretch(1, 1)
        layout.addWidget(credits)

        copy = QPushButton("Copy version details")
        copy.setToolTip("Copy the release and runtime versions for a bug report")
        copy.clicked.connect(self._copy_version_details)
        layout.addWidget(copy)
        layout.addStretch(1)
        return page

    def _copy_version_details(self) -> None:
        from . import about

        lines = [f"{about.headline()} - {about.release_line()}"]
        lines += [f"{name}: {value}" for name, value in about.runtime_rows()]
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText("\n".join(lines))
        self._status("Version details copied")

    def _open_settings(self, tab: int = 0) -> None:
        dialog = self._settings
        if dialog is None:
            dialog = self._settings = self._build_settings()
        if not dialog.isVisible():
            target_x = self.x() + self.width() - dialog.width() - 24
            target_y = self.y() + 64
            screen = self.screen() or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                max_x = max(avail.x() + 16, avail.x() + avail.width() - dialog.width() - 16)
                max_y = max(avail.y() + 16, avail.y() + avail.height() - dialog.height() - 16)
                target_x = max(avail.x() + 16, min(target_x, max_x))
                target_y = max(avail.y() + 16, min(target_y, max_y))
            else:
                target_x = max(16, target_x)
                target_y = max(16, target_y)
            dialog.move(target_x, target_y)
        if 0 <= tab < self.settings_tabs.count():
            self.settings_tabs.setCurrentIndex(tab)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        if hasattr(self, "_refresh_paired_phones"):
            self._refresh_paired_phones()
        self._maybe_refresh_diagnostics(self.settings_tabs.currentIndex())

    def _maybe_refresh_diagnostics(self, index: int) -> None:
        if self.settings_tabs.tabText(index) != "Diagnostics" and index != getattr(self, "_diag_tab_index", -1):
            return
        self._refresh_diag_state()
        if not self._diag_result and (
                self._diag_thread is None or not self._diag_thread.is_alive()):
            self.measure_vcam_cost()

    # ----------------------------------------------------------- diagnostics
    def log_event(self, message: str) -> None:
        """Show session events in the Diagnostics tab as they happen."""
        super().log_event(message)
        line = f"{time.strftime('%H:%M:%S')}  {message}"
        try:
            on_gui = QThread.currentThread() is self.thread()
        except RuntimeError:
            return
        if on_gui:
            self._append_log_line(line)
        else:
            try:
                self.log_event_received.emit(line)
            except RuntimeError:
                pass

    def _append_log_line(self, line: str) -> None:
        widget = getattr(self, "diag_log", None)
        if widget is None:
            pending = getattr(self, "_pending_log_lines", None)
            if pending is not None:
                pending.append(line)
            return
        widget.appendPlainText(line)

    def _diagnostics_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.diag_state = QLabel("Virtual camera: not started")
        self.diag_state.setWordWrap(True)
        layout.addWidget(self.diag_state)
        self.diag_chromium = QLabel("")
        self.diag_chromium.setWordWrap(True)
        layout.addWidget(self.diag_chromium)
        self.diag_fix = QPushButton("Fix Discord visibility")
        self.diag_fix.setToolTip(
            "One-time setup (asks for your password): permanent driver "
            "settings with exclusive_caps=1 so Discord, Vesktop and Chrome "
            "list the camera")
        self.diag_fix.clicked.connect(self.fix_vcam_visibility)
        self.diag_fix.hide()
        layout.addWidget(self.diag_fix)
        self.diag_cost = QLabel("Conversion cost: not measured yet.")
        self.diag_cost.setWordWrap(True)
        layout.addWidget(self.diag_cost)
        self.diag_button = QPushButton("Measure conversion cost")
        self.diag_button.clicked.connect(self.measure_vcam_cost)
        layout.addWidget(self.diag_button)
        hint = QLabel(
            "Measured through the same converters the virtual camera uses, on "
            "synthetic frames at the project size. No camera or loopback "
            "device is opened; the GPU is chosen whenever it can deliver a "
            "frame.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self._build_diagnostics_log(layout)
        layout.addStretch(1)
        return page

    def _open_log_folder(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        from . import applog

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(applog.log_path().parent)))

    def _copy_log(self) -> None:
        from . import applog

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(applog.tail(400))
        self._status("The last 400 log lines are on the clipboard.")

    def _build_diagnostics_log(self, layout) -> None:
        """Session log: rebuilds, screen-capture reuse and vcam recovery."""
        title = QLabel("Session log")
        title.setObjectName("muted")
        layout.addWidget(title)
        self.diag_log = QPlainTextEdit()
        self.diag_log.setReadOnly(True)
        self.diag_log.setMaximumBlockCount(300)
        self.diag_log.setMinimumHeight(140)
        self.diag_log.setPlaceholderText(
            "Virtual camera, screen capture and rebuild events appear here.")
        layout.addWidget(self.diag_log, 1)
        log_row = QHBoxLayout()
        open_log = QPushButton("Open log folder")
        open_log.clicked.connect(self._open_log_folder)
        copy_log = QPushButton("Copy log")
        copy_log.clicked.connect(self._copy_log)
        log_row.addWidget(open_log)
        log_row.addWidget(copy_log)
        log_row.addStretch(1)
        layout.addLayout(log_row)
        pending = getattr(self, "_pending_log_lines", [])
        self._pending_log_lines = []
        for line in pending:
            self.diag_log.appendPlainText(line)

    def _refresh_diag_state(self) -> None:
        if not hasattr(self, "diag_state"):
            return
        device = self.project.output.vcam_device or config.loopback_device()
        output = getattr(self, "_vcam_output", None)
        backend = getattr(output, "backend", "v4l2") if output is not None else "v4l2"
        if output is not None and output.active:
            path = {"gpu": "GPU (glcolorconvert)",
                    "cpu": "CPU (videoconvert)"}.get(
                        getattr(output, "conversion", ""), "converting")
            where = {"v4l2": device, "pipewire": "PipeWire node “AnyCam”",
                     "both": f"{device} + PipeWire node “AnyCam”"}.get(backend, device)
            self.diag_state.setText(
                f"Virtual camera: {where} · running · {path}")
        else:
            self.diag_state.setText(f"Virtual camera: {device} · stopped")
        if output is not None and output.active and backend == "pipewire":
            # No loopback in use: its driver state is irrelevant here.
            self.diag_chromium.setText(
                "Chromium/Discord visibility: PipeWire camera only — listed by "
                "apps with PipeWire cameras enabled.")
            if hasattr(self, "diag_fix"):
                self.diag_fix.setVisible(False)
            return
        caps = config.vcam_exclusive_caps()
        if caps is None:
            self.diag_chromium.setText(
                "Chromium/Discord visibility: v4l2loopback is not loaded.")
        elif caps:
            udev = config.vcam_udev_capabilities(device)
            if udev is not None and "capture" not in udev:
                sysname = device.rsplit("/", 1)[-1]
                self.diag_chromium.setText(
                    "Chromium/Discord visibility: NOT listed — udev still "
                    f"reports video output for {sysname}. Click the button "
                    "below to set the camera up.")
            else:
                self.diag_chromium.setText(
                    "Chromium/Discord visibility: listed (exclusive_caps=1).")
        else:
            self.diag_chromium.setText(
                "Chromium/Discord visibility: NOT listed — the driver was "
                "loaded with exclusive_caps=0. Click the button below to set "
                "the camera up (one password prompt).")
        if hasattr(self, "diag_fix"):
            # Only an action while the setup is incomplete: a correct module
            # is never reloaded (that would interrupt the camera).
            self.diag_fix.setVisible(bool(config.vcam_setup_needed(device)))

    def fix_vcam_visibility(self) -> None:
        """Reload v4l2loopback so Chromium lists the camera, then re-hold it.

        The module cannot be unloaded while AnyCam keeps ``/dev/video10``
        open, so the window's sink is released first and recreated after the
        reload; a running canvas only detaches its tap, so the preview is not
        interrupted.
        """
        if self._fix_thread is not None and self._fix_thread.is_alive():
            return
        device = self.project.output.vcam_device or config.loopback_device()
        others = config.other_virtual_cameras(device)
        if others:
            # Refuse before touching anything: the reload unloads the whole
            # module, taking these cameras away from the apps using them.
            self.diag_chromium.setText(
                "Chromium/Discord visibility: not reloaded, it would also "
                "remove " + ", ".join(others))
            self._status("Reload v4l2loopback manually: other virtual "
                         "cameras share the module")
            return
        if self.engine is not None:
            self.engine.detach_vcam()
        self._finish_vcam_output()
        self.diag_fix.setEnabled(False)
        self.diag_chromium.setText(
            "Chromium/Discord visibility: reloading v4l2loopback…")
        result = self._fix_result = {}

        def run() -> None:
            try:
                result["error"] = config.setup_vcam_system(device)
            except Exception as exc:  # noqa: BLE001 - diagnostics must not crash
                result["error"] = str(exc)

        self._fix_thread = threading.Thread(
            target=run, name="anycam-vcam-fix", daemon=True)
        self._fix_thread.start()
        self._fix_timer.start()

    def _fix_poll(self) -> None:
        if getattr(self, "_closing", False) or getattr(self, "_torn_down", False):
            self._fix_timer.stop()
            return
        if getattr(self, "_ui_blocked", 0):
            return
        if self._fix_thread is not None and self._fix_thread.is_alive():
            return
        self._fix_timer.stop()
        self.diag_fix.setEnabled(True)
        error = str(self._fix_result.get("error") or "")
        held = self.hold_vcam_device()
        if held and not error:
            # Re-announce the reloaded node with the idle card flowing, so
            # Chromium apps list it straight away.
            self.feed_held_vcam()
            self._vcam_udev_attempted.discard(
                self.project.output.vcam_device or config.loopback_device())
            self.ensure_vcam_visible()
        if not error and self.engine is not None and self.vcam_on and held:
            if not self.engine.attach_vcam(self._vcam_output):
                self._status(self.engine.report.vcam_error
                             or "Virtual camera could not resume")
        self._refresh_diag_state()
        if error:
            # Keep the reason after the refresh: the generic line would hide
            # whether authorization or an application holding the node failed.
            self.diag_chromium.setText(
                f"Chromium/Discord visibility: reload failed — {error}")
            self._status("Could not reload v4l2loopback for Discord")
            return
        self._status("Virtual camera set up: Discord and Chrome can list AnyCam")
        self.note_vcam_consumers()

    def measure_vcam_cost(self) -> None:
        """Benchmark both conversion chains off the GUI thread."""
        if self._diag_thread is not None and self._diag_thread.is_alive():
            return
        width = self.project.output.canvas_w or config.CANVAS_W
        height = self.project.output.canvas_h or config.CANVAS_H
        fps = self.project.output.fps or config.CANVAS_FPS
        self._diag_result = {}
        result = self._diag_result
        self.diag_button.setEnabled(False)
        self.diag_cost.setText("Conversion cost: measuring…")

        def run() -> None:
            try:
                from .engine.outputs.vcam import measure_conversion
                result.update(measure_conversion(width, height, fps))
            except Exception as exc:  # noqa: BLE001 - diagnostics must not crash
                result["error"] = str(exc)

        self._diag_thread = threading.Thread(
            target=run, name="anycam-vcam-diag", daemon=True)
        self._diag_thread.start()
        self._diag_timer.start()

    def _diag_poll(self) -> None:
        if getattr(self, "_closing", False) or getattr(self, "_torn_down", False):
            self._diag_timer.stop()
            return
        if self._diag_thread is not None and self._diag_thread.is_alive():
            return
        self._diag_timer.stop()
        self.diag_button.setEnabled(True)
        self._refresh_diag_state()
        result = self._diag_result
        if result.get("error"):
            self.diag_cost.setText(
                f"Conversion cost: measurement failed ({result['error']})")
            return
        if not result:
            return
        costs = []
        if result.get("gpu") is not None:
            costs.append(f"GPU {result['gpu']:.2f} ms/frame")
        if result.get("cpu") is not None:
            costs.append(f"CPU {result['cpu']:.2f} ms/frame")
        measured = " · ".join(costs) or "path unavailable"
        chosen = "GPU" if result.get("chosen") == "gpu" else "CPU"
        self.diag_cost.setText(
            f"Measured at {result['width']}×{result['height']}@"
            f"{result['fps']} fps: {measured}. Path chosen: {chosen}.")

    # ---------------------------------------------------------------- scenes
    def _refresh_scenes(self) -> None:
        super()._refresh_scenes()
        self._refresh_scene_cards()

    def _refresh_scene_cards(self) -> None:
        if not hasattr(self, "scene_cards"):
            return
        while self.scene_cards.count():
            widget = self.scene_cards.takeAt(0).widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        p = getattr(self, "_personality", None) or theme.current_personality()
        self.scene_cards.setAlignment(Qt.AlignmentFlag.AlignLeft)
        for index, scene in enumerate(self.project.scenes, start=1):
            button = QPushButton(f"{index}  {scene.name}")
            button.setObjectName("preset")
            button.setIcon(QIcon(_scene_pixmap(scene, accent=p.accent, bg=p.input_bg)))
            button.setIconSize(QSize(72, 40))
            button.setFixedHeight(56)
            button.setMinimumWidth(148)
            button.setMaximumWidth(220)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setCheckable(True)
            button.setChecked(scene.id == self.project.active_scene)
            button.clicked.connect(
                lambda _checked=False, sid=scene.id: self._switch_scene_card(sid))
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda pos, sid=scene.id, btn=button:
                self._scene_context_menu(sid, btn.mapToGlobal(pos)))
            self.scene_cards.addWidget(button)

    def _scene_context_menu(self, scene_id: str, position) -> None:
        menu = QMenu(self)
        rename = menu.addAction("Rename…")
        duplicate = menu.addAction("Duplicate")
        ids = [scene.id for scene in self.project.scenes]
        left = menu.addAction("Move left")
        left.setEnabled(scene_id in ids and ids.index(scene_id) > 0)
        right = menu.addAction("Move right")
        right.setEnabled(scene_id in ids and ids.index(scene_id) < len(ids) - 1)
        menu.addSeparator()
        export = menu.addAction("Export scene…")
        remove = menu.addAction("Remove")
        remove.setEnabled(len(self.project.scenes) > 1)
        chosen = menu.exec(position)
        if chosen is rename:
            self.rename_scene(scene_id)
        elif chosen is duplicate:
            self.duplicate_scene(scene_id)
        elif chosen is left:
            self.move_scene(scene_id, -1)
        elif chosen is right:
            self.move_scene(scene_id, 1)
        elif chosen is export:
            self.export_scene(scene_id)
        elif chosen is remove:
            self.remove_scene(scene_id)

    def add_scene(self) -> None:
        """Add a new preset that starts as an empty single layout."""
        scene = Scene(new_id("scene"), f"Scene {len(self.project.scenes) + 1}",
                      layout="full")
        self._append_scene(scene)

    def _scene_changed(self, index: int) -> None:
        super()._scene_changed(index)
        self._refresh_scene_cards()
        self._sync_layout_controls()
        self._refresh_stage_slots()

    def _switch_scene_card(self, scene_id: str) -> None:
        index = self.scene_combo.findData(scene_id)
        if index >= 0 and index != self.scene_combo.currentIndex():
            self.scene_combo.setCurrentIndex(index)
        else:
            # Clicking the already-active checkable card unchecks it; restore checked state.
            self._refresh_scene_cards()

    # ---------------------------------------------------------------- layers
    def _refresh_layers(self) -> None:
        super()._refresh_layers()
        self._refresh_stage_slots()
        if hasattr(self, "_sync_widgets_panel"):
            self._sync_widgets_panel()

    # ---------------------------------------------------------------- layout
    def _layouts_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        hint = QLabel(
            "Choose a layout, then click a + on the canvas to fill each slot. "
            "Titles and logos are not part of a layout.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # A project or preset can name a layout this build does not know (a
        # newer build, a hand edit): show it as the single layout instead of
        # failing to build the window.
        self._current_layout_key = (self.scene.layout if layout_preset(self.scene.layout)
                                    else "full")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll_inner = QWidget()
        grid = QGridLayout(scroll_inner)
        grid.setContentsMargins(0, 0, 4, 0)
        grid.setSpacing(6)
        self.layout_buttons: dict[str, QToolButton] = {}
        self._layout_group = QButtonGroup(page)
        self._layout_group.setExclusive(True)
        active_p = getattr(self, "_personality", None) or theme.current_personality()
        for index, preset in enumerate(LAYOUT_PRESETS):
            button = QToolButton()
            button.setCheckable(True)
            button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIcon(QIcon(_layout_pixmap(
                preset, accent=active_p.accent, bg=active_p.input_bg,
                secondary=active_p.button_border)))
            button.setIconSize(QSize(72, 42))
            button.setText(preset.short)
            button.setToolTip(preset.label)
            button.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Fixed)
            self._layout_group.addButton(button, index)
            self.layout_buttons[preset.key] = button
            grid.addWidget(button, index // 2, index % 2)
        grid.setRowStretch((len(LAYOUT_PRESETS) + 1) // 2, 1)
        scroll.setWidget(scroll_inner)
        layout.addWidget(scroll, 1)
        button = (self.layout_buttons.get(self._current_layout_key)
                  or self.layout_buttons.get("full"))
        if button is not None:
            button.setChecked(True)
        self._layout_group.idClicked.connect(self._layout_clicked)
        return page

    def _layout_clicked(self, index: int) -> None:
        if 0 <= index < len(LAYOUT_PRESETS):
            self.apply_layout(LAYOUT_PRESETS[index].key)

    def _active_layout(self):
        return (layout_preset(self.scene.layout)
                or layout_preset(getattr(self, "_current_layout_key", "full"))
                or LAYOUT_PRESETS[0])

    def _sync_layout_controls(self) -> None:
        if not hasattr(self, "layout_buttons"):
            return
        if layout_preset(self.scene.layout):
            self._current_layout_key = self.scene.layout
        button = self.layout_buttons.get(self._current_layout_key)
        if button is not None:
            button.setChecked(True)

    def _slot_layers(self, preset) -> dict[int, Layer]:
        """Which layer occupies each slot of ``preset`` right now.

        A layer sitting exactly on a slot owns it.  Every other visible
        source still owns a slot: the free one it overlaps most, else the
        first free one.  So moving or resizing a source with the mouse (or a
        stage insetting it) never makes its slot look empty; a slot shows "+"
        only when there are fewer sources than slots.
        """
        wanted = {tuple(round(value, 6) for value in box): index
                  for index, box in enumerate(preset.boxes)}
        slots: dict[int, Layer] = {}
        loose: list[Layer] = []
        for layer in sorted(self.scene.layers, key=lambda item: item.z):
            if not layer.visible or layer.kind not in GRID_KINDS:
                continue
            index = wanted.get(tuple(round(value, 6) for value in layer.box))
            if index is not None and index not in slots:
                slots[index] = layer
            else:
                loose.append(layer)
        for layer in loose:
            free = [index for index in range(len(preset.boxes)) if index not in slots]
            if not free:
                break
            best = max(free, key=lambda index: _overlap(layer.box, preset.boxes[index]))
            slots[best] = layer
        return slots

    def _slot_context_menu(self, button: QPushButton, position) -> None:
        """Right-click on a + overlay: forward it to the layer underneath.

        The + button covers its whole empty slot, so without this a floating
        source below it could not be right-clicked or removed.
        """
        local = QPointF(button.mapTo(self.preview, position))
        layer = self.preview.layer_at(local)
        # A full-canvas overlay (particles, millionaire) is not "a layer under the +";
        # forwarding to it hid the slot menu whenever one was active.
        if layer is not None and layer.kind not in ("particles", "millionaire"):
            self._preview_context_menu(layer.id, button.mapToGlobal(position))
            return
        for candidate, box in self._stage_slots:
            if candidate is button:
                preset = self._active_layout()
                try:
                    index = list(preset.boxes).index(box)
                except ValueError:
                    index = -1
                self._slot_menu(index, button)
                return

    def _slot_menu(self, index: int, button: QPushButton) -> None:
        preset = self._active_layout()
        if not (0 <= index < len(preset.boxes)):
            return
        box = preset.boxes[index]
        menu = QMenu(self)
        for layer in sorted(self.scene.layers, key=lambda item: item.z):
            if layer.kind not in GRID_KINDS or not layer.visible:
                continue
            action = menu.addAction(f"Use {layer.name}")
            action.setData(layer.id)
        if menu.actions():
            menu.addSeparator()
        for label, kind in (("Add camera…", "camera"),
                            ("Add video…", "video"),
                            ("Add image…", "image"),
                            ("Add phone camera (QR code)…", "phone"),
                            ("Invite remote guest (WebRTC)…", "guest"),
                            ("Add network stream URL…", "network"),
                            ("Add test pattern", "test")):
            action = menu.addAction(label)
            action.setData(f"add:{kind}")

        screen = menu.addAction("Add native desktop share…")
        screen.setData("add:screen")
        if self._last_screen_session is not None:
            different = menu.addAction("Add a different desktop share…")
            different.setData("add:screen-new")
        share_audio = menu.addMenu("Share desktop audio")
        monitors = [source for source in config.list_audio_sources()
                    if source.is_monitor]
        if not monitors:
            action = share_audio.addAction("No monitor source found")
            action.setEnabled(False)
        for source in monitors:
            action = share_audio.addAction(source.description or source.name)
            action.setData(f"desktop:{source.name}")
        if self.project.audio.desktop_device:
            share_audio.addSeparator()
            action = share_audio.addAction("Stop desktop audio")
            action.setData("desktop:")

        chosen = menu.exec(QCursor.pos())
        if chosen is None:
            return
        data = str(chosen.data() or "")
        if data.startswith("desktop:"):
            self._share_desktop_audio(data.split(":", 1)[1])
            return
        if data.startswith("add:"):
            layer = self.add_layer(data.split(":", 1)[1], box=box)
            if layer is not None:
                self.scene.layout = preset.key
                self._current_layout_key = preset.key
                self._refresh_scene_cards()
                if self.engine is None and self.isVisible():
                    self.toggle_engine()
            return
        layer = self.scene.layer(data)
        if layer is not None:
            self._assign_slot(index, layer)

    def _share_desktop_audio(self, device: str) -> None:
        combo = getattr(self, "desktop_combo", None)
        if combo is not None:
            index = combo.findData(device)
            if index < 0 and device:
                combo.addItem(device, device)
                index = combo.count() - 1
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, index))
            combo.blockSignals(False)
        self.project.audio.desktop_device = device
        self.project.audio.desktop_muted = False
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()
        self._mark_dirty()
        if self.engine is not None:
            self.restart_engine()
        self._status("Desktop audio off" if not device
                     else f"Desktop audio: {device}")

    def _assign_slot(self, index: int, layer: Layer) -> None:
        """Put ``layer`` in slot ``index``, swapping out the current occupant."""
        preset = self._active_layout()
        if not (0 <= index < len(preset.boxes)):
            return
        before = self._layout_snapshot()
        previous = layer.box
        occupant = self._slot_layers(preset).get(index)
        layer.box = preset.boxes[index]
        layer.visible = True
        if occupant is not None and occupant is not layer:
            occupant.box = previous
        self.scene.layout = preset.key
        self._current_layout_key = preset.key
        self._refresh_layers()
        self._record_history(before)
        self._refresh_scene_cards()
        if self.engine is not None:
            # This is a layout edit, not a source edit.  Move the existing
            # compositor pads and reveal the layer through its pad; rebuilding
            # here would drop the screen-capture branch and re-open the portal
            # session (the window picker) under a running consumer.
            for target in (layer, occupant):
                if target is not None:
                    self.engine.set_layer_box(target.id, target.box)
            self.engine.set_layer_visible(layer.id, True)
            self.preview.update()
        elif self.isVisible():
            self.toggle_engine()
        self._status(f"{layer.name} → slot {index + 1}")

    def apply_layout(self, key: str = "") -> list[Layer]:
        """Apply a layout, select it, and remember it on the preset."""
        key = key or "full"
        arranged = super().apply_layout(key)
        self._current_layout_key = key
        button = self.layout_buttons.get(key)
        if button is not None:
            button.setChecked(True)
        self._refresh_stage_slots()
        self._refresh_scene_cards()
        return arranged

    # ----------------------------------------------------------- canvas slots
    def _refresh_stage_slots(self) -> None:
        """One dashed + over every empty slot of the active layout."""
        for button, _box in getattr(self, "_stage_slots", []):
            button.hide()
            button.setParent(None)
            button.deleteLater()
        self._stage_slots = []
        self.stage_add_buttons = []
        self._stage_canvas = None
        if not hasattr(self, "preview"):
            return
        preset = self._active_layout()
        assigned = self._slot_layers(preset)
        empty = [index for index in range(len(preset.boxes)) if index not in assigned]
        sources = [layer for layer in self.scene.layers if layer.kind in GRID_KINDS]
        if empty and sources:
            # A slot shows "+" although sources exist: record why, so a slot
            # that wrongly looks empty can be traced from Diagnostics.
            insets = getattr(self, "_backdrop_insets", {})
            message = (
                f"layout {preset.key}: empty slot(s) {empty} with sources "
                + "; ".join(
                    f"{layer.kind} {layer.name!r} visible={layer.visible} "
                    f"box={tuple(round(v, 3) for v in layer.box)}"
                    + (f" inset-from={tuple(round(v, 3) for v in insets[layer.id][0])}"
                       if layer.id in insets else "")
                    for layer in sources))
            # Slots refresh often; only log when the picture changes.
            if message != getattr(self, "_last_slot_message", ""):
                self._last_slot_message = message
                self.log_event(message)
        else:
            self._last_slot_message = ""
        for index, box in enumerate(preset.boxes):
            if index in assigned:
                continue
            button = QPushButton("+", self.preview)
            button.setObjectName("slotAdd")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip("Add a source to this slot")
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda pos, btn=button: self._slot_context_menu(btn, pos))
            button.clicked.connect(
                lambda _=False, i=index, btn=button: self._slot_menu(i, btn))
            button.show()
            self._stage_slots.append((button, box))
            self.stage_add_buttons.append(button)
        self._position_stage_slots(force=True)

    def _position_stage_slots(self, force: bool = False) -> None:
        if not hasattr(self, "preview"):
            return
        canvas = self.preview.canvas_rect()
        if canvas.isEmpty() or canvas.width() < 2 or canvas.height() < 2:
            cw = max(1, int(getattr(self.project.output, "canvas_w", 16) or 16))
            ch = max(1, int(getattr(self.project.output, "canvas_h", 9) or 9))
            scaled = QSize(cw, ch).scaled(self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio)
            sw, sh = max(1, scaled.width()), max(1, scaled.height())
            canvas = QRectF(
                (self.preview.width() - sw) / 2.0,
                (self.preview.height() - sh) / 2.0,
                sw,
                sh,
            )
        key = (round(canvas.x(), 1), round(canvas.y(), 1),
               round(canvas.width(), 1), round(canvas.height(), 1))
        if not force and key == self._stage_canvas:
            return
        self._stage_canvas = key
        for button, box in self._stage_slots:
            x, y, w, h = box
            rect = QRectF(canvas.x() + x * canvas.width(),
                          canvas.y() + y * canvas.height(),
                          w * canvas.width(), h * canvas.height()).toRect()
            rect = rect.adjusted(4, 4, -4, -4)
            if rect.width() < 18 or rect.height() < 18:
                button.hide()
                continue
            button.setGeometry(rect)
            button.show()
            button.raise_()

    def eventFilter(self, watched, event):
        if watched is getattr(self, "preview", None) \
                and event.type() == QEvent.Type.Resize:
            self._position_stage_slots()
        return super().eventFilter(watched, event)

    # ---------------------------------------------------------------- format
    def _format_changed(self, _index: int = 0) -> None:
        if self._syncing_format:
            return
        index = self.resolution_combo.currentIndex()
        sizes = getattr(self, "_format_sizes", [])
        if not 0 <= index < len(sizes):
            return
        size = sizes[index]
        rate = self.fps_combo.currentData()
        if not rate:
            return
        self.set_output_format(int(size[0]), int(size[1]), int(rate))

    def _sync_output_controls(self) -> None:
        if not hasattr(self, "resolution_combo"):
            return
        self._syncing_format = True
        try:
            size = (self.project.output.canvas_w, self.project.output.canvas_h)
            sizes = getattr(self, "_format_sizes", None)
            if sizes is None:
                return
            if size not in sizes:
                sizes.append(size)
                self.resolution_combo.addItem(
                    f"{size[0]}×{size[1]}", len(sizes) - 1)
            self.resolution_combo.setCurrentIndex(sizes.index(size))
            rate = self.project.output.fps
            fps_index = self.fps_combo.findData(rate)
            if fps_index < 0:
                self.fps_combo.addItem(f"{rate} fps", rate)
                fps_index = self.fps_combo.count() - 1
            self.fps_combo.setCurrentIndex(fps_index)
        finally:
            self._syncing_format = False

    # --------------------------------------------------------------- runtime
    def _autostart_preview(self) -> None:
        # An empty preset stays stopped until the first source is chosen.
        if (getattr(self, "_ui_blocked", 0) or getattr(self, "_closing", False)):
            return
        if self.engine is None and self.isVisible() and self.scene.layers:
            self.toggle_engine()


def run_gui(project: Project | None = None, safe_mode: bool = False) -> int:
    _register_freeze_dump()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("AnyCam")
    app.setDesktopFileName("anycam")
    primary, instance_server = claim_gui_instance()
    if not primary:
        return 0
    safe_mode = startup.begin(safe_mode)
    window = ManyCamWindow(project)
    if safe_mode:
        window.setWindowTitle(window.windowTitle() + " (safe mode)")
    if instance_server is not None:
        instance_server.setParent(window)
        window._instance_server = instance_server
        serve_instance_requests(instance_server, window)
    app.aboutToQuit.connect(window.shutdown)
    window.show()
    # The driver must be right before the node is held: the one-time setup
    # may reload v4l2loopback, which needs the device closed.
    if not safe_mode:
        window.setup_vcam_if_needed()
    # Hold the loopback node from launch: apps that remember "AnyCam" must be
    # able to select it before the first source starts the preview, and an
    # open that already failed needs its re-select hint.  Safe mode holds nothing.
    if not safe_mode and window.hold_vcam_device():
        # The card is a placeholder: once a source exists and the preview
        # starts, the held node follows the canvas without a second click
        # (unless the user turned the virtual camera off last time).
        if window.project.output.vcam_enabled:
            window.feed_held_vcam()
        window.note_vcam_consumers()
        window.ensure_vcam_visible()
    if safe_mode:
        window._status("Safe mode: CPU canvas, image preview, no virtual camera, phone link or AI "
                       "effects. Start the preview yourself; restart AnyCam to leave safe mode.")
    else:
        QTimer.singleShot(200, window._autostart_preview)
    QTimer.singleShot(400, window.show_first_run_check)
    # Tray icon and portal global shortcuts (both skipped where unavailable).
    if not safe_mode:
        QTimer.singleShot(500, window.start_desktop_integration)
    startup.mark_ready()
    code = app.exec()
    startup.finish()
    os._exit(code if code is not None else 0)


def run_screenshot(out: str, seconds: float, project: Project | None = None,
                   source: str = "") -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if project is None and source:
        from .demo import build_demo_project
        project = build_demo_project(source, config.CANVAS_W, config.CANVAS_H,
                                     config.CANVAS_FPS)
    app = QApplication(sys.argv[:1])
    window = ManyCamWindow(project)
    window.headless = True
    window.auto_screenshot_path = out
    window._render_seconds = max(0.1, seconds)
    window._screenshot_done = False
    window.resize(1440, 900)
    app.aboutToQuit.connect(window.shutdown)
    QTimer.singleShot(int((window._render_seconds + 5.0) * 1000),
                      window._screenshot_deadline)
    window.show()
    window.start_engine()
    app.exec()
    window.shutdown()
    status = 0 if (window.screenshot_ok and Path(out).exists()
                   and Path(out).stat().st_size > 0) else 1
    os._exit(status)
