"""Text & Broadcast Widgets Studio inspector: visual gallery + live property editor."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import animated, overlay, web_source, widgets
from ..model import Layer, new_id


def _widget_defaults(kind: str, *, vertical: bool = False) -> dict[str, Any]:
    """Sensible starter content and box geometry for adding a new widget."""
    preset = next((w for w in widgets.WIDGET_CATALOG if w.kind == kind), widgets.WIDGET_CATALOG[0])
    box = preset.vertical_box if vertical else preset.default_box
    base: dict[str, Any] = {
        "box": box,
        "color": "#ffffff",
        "background": "#0f141de6",
        "font_size": 0.055 if not vertical else 0.036,
        "style": "badge",
        "widget_data": {},
    }
    if kind == "text":
        base.update(name="Title", source="Live with AnyCam", style="ribbon",
                    background="#0f141de6", color="#ffffff")
    elif kind == "lower_third":
        base.update(name="Speaker Name",
                    source=animated.join_lower_third("Your Name", "Live Stream Host", "Obsidian Pro"))
    elif kind == "social":
        base.update(name="Social Callout", source="Social",
                    widget_data={
                        "prefix": "Follow",
                        "interval_s": 5.0,
                        "shape": "glass",
                        "bg_opacity": 58,
                        "accent": "#FE2C55",
                        "handles": [
                            {"platform": "tiktok", "handle": "@yourhandle"},
                            {"platform": "youtube", "handle": "@yourchannel"},
                            {"platform": "twitch", "handle": "yourchannel"},
                        ],
                    })
    elif kind == "goal":
        base.update(name="Follower Goal", source="Goal",
                    widget_data={"title": "Follower Goal", "current": 45, "target": 100,
                                 "unit": "", "accent": "#22c55e", "shape": "glass", "bg_opacity": 58})
    elif kind == "counter":
        base.update(name="Counter", source="Counter",
                    widget_data={"mode": "single", "label_a": "Wins", "value_a": 0,
                                 "label_b": "Losses", "value_b": 0, "shape": "glass", "bg_opacity": 58,
                                 "accent_a": "#38bdf8", "accent_b": "#f43f5e"})
    elif kind == "now_playing":
        base.update(name="Now Playing", source="Now Playing",
                    widget_data={"source": "auto", "title": "", "artist": "",
                                 "accent": "#a855f7", "shape": "glass", "bg_opacity": 58, "show_bars": True})
    elif kind == "alert_banner":
        base.update(name="Celebration Alert", source="Alert",
                    color="#fffbeb", background="#120d07eb",
                    widget_data={
                        "title": "HAPPY NEW YEAR!",
                        "subtitle": "Welcome to the Celebration Stream",
                        "icon": "★",
                        "shape": "cut",
                        "bg_opacity": 64,
                        "accent": "#facc15",
                        "accent2": "#f59e0b",
                        "sparkles": True,
                    })
    elif kind == "live_badge":
        base.update(name="Live Status Pill", source="LIVE",
                    color="#fff1f2", background="#1a0b10eb",
                    widget_data={
                        "label": "LIVE",
                        "detail": "ON AIR",
                        "shape": "pill",
                        "bg_opacity": 65,
                        "accent": "#f43f5e",
                        "accent2": "#fb7185",
                        "pulse_speed": 1.2,
                    })
    elif kind == "visualizer":
        base.update(name="Cava Visualizer", source="Visualizer",
                    color="#ffffff", background="#0f141d00",
                    widget_data={
                        "mode": "cava",
                        "shape": "minimal",
                        "bg_opacity": 0,
                        "accent": "#22d3ee",
                        "accent2": "#e879f9",
                        "bars": 22,
                        "speed": 1.0,
                        "audio_source": "auto",
                        "reactivity": 1.25,
                        "caption": "",
                    })
    elif kind == "disco_ball":
        base.update(name="Disco Globe", source="Disco Globe",
                    color="#ffffff", background="#0f141d00",
                    widget_data={
                        "shape": "minimal",
                        "bg_opacity": 0,
                        "accent": "#22d3ee",
                        "accent2": "#f43f5e",
                        "audio_source": "auto",
                        "reactivity": 1.3,
                        "spin_speed": 1.0,
                        "light_rays": True,
                    })
    elif kind == "countdown_banner":
        base.update(name="Event Countdown", source="Countdown",
                    color="#fffbeb", background="#120d07eb",
                    widget_data={
                        "title": "NEW YEAR COUNTDOWN",
                        "duration_s": 300,
                        "finish_text": "HAPPY NEW YEAR!",
                        "shape": "neon",
                        "bg_opacity": 62,
                        "accent": "#facc15",
                        "accent2": "#f59e0b",
                    })
    elif kind == "neon_sign":
        base.update(name="Neon Tube Sign", source="PARTY LIVE",
                    color="#fff5fb", background="#0f141d00",
                    widget_data={
                        "text": "PARTY LIVE",
                        "subtitle": "DJ SET",
                        "shape": "neon",
                        "bg_opacity": 0,
                        "accent": "#ff2e93",
                        "accent2": "#22d3ee",
                        "flicker": True,
                        "audio_source": "auto",
                        "reactivity": 1.25,
                    })
    elif kind == "vinyl_deck":
        base.update(name="DJ Vinyl Deck", source="DJ Vinyl Deck",
                    color="#ffffff", background="#0f141d00",
                    widget_data={
                        "label": "DJ LIVE",
                        "shape": "minimal",
                        "bg_opacity": 0,
                        "accent": "#22d3ee",
                        "accent2": "#f43f5e",
                        "spin_speed": 1.0,
                        "audio_source": "auto",
                        "reactivity": 1.3,
                    })
    elif kind == "beat_ring":
        base.update(name="Beat Halo Ring", source="Beat Halo Ring",
                    color="#ffffff", background="#0f141d00",
                    widget_data={
                        "ring_style": "circle",
                        "shape": "minimal",
                        "bg_opacity": 0,
                        "accent": "#a855f7",
                        "accent2": "#22d3ee",
                        "audio_source": "auto",
                        "reactivity": 1.35,
                    })
    elif kind == "vu_meter":
        base.update(name="Club VU Meter", source="Club VU Meter",
                    color="#f8fafc", background="#0f141d99",
                    widget_data={
                        "title": "VU METER",
                        "shape": "glass",
                        "bg_opacity": 55,
                        "accent": "#22c55e",
                        "accent2": "#f43f5e",
                        "audio_source": "auto",
                        "reactivity": 1.25,
                    })
    elif kind == "hype_meter":
        base.update(name="Party Hype Gauge", source="Party Hype Gauge",
                    color="#fff7ed", background="#140c0a99",
                    widget_data={
                        "label": "HYPE",
                        "shape": "pill",
                        "bg_opacity": 45,
                        "accent": "#f97316",
                        "accent2": "#facc15",
                        "audio_source": "auto",
                        "reactivity": 1.35,
                    })
    elif kind == "timer":
        base.update(name="Countdown 05:00", source="countdown:300",
                    widget_data={"finish_text": "STARTING SOON!"})
    elif kind == "clock":
        base.update(name="Clock", source="%H:%M:%S")
    elif kind == "ticker":
        base.update(name="News Ticker", source="Welcome to the stream — type !links in chat",
                    widget_data={"speed": 0.12})
    elif kind == "qr":
        base.update(name="QR Code", source="QR",
                    color="#0b0d12", background="#ffffffee",
                    widget_data={"url": "https://github.com/GeneticxCln/anycam",
                                 "caption": "Scan link", "light_card": True})
    elif kind == "web":
        css = next(iter(widgets.WEB_WIDGET_PRESETS.values()))[0]
        base.update(name="Web Widget", source="https://example.com", custom_css=css)
    return base


class WidgetsPanelMixin:
    """Dedicated Text & Broadcast Widgets inspector tab (`Add` gallery + `Edit` live panel)."""

    def _widgets_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        sub = QTabWidget()
        sub.setObjectName("inspectorSubTabs")
        sub.tabBar().setDrawBase(False)
        self.widget_subtabs = sub
        sub.addTab(self._widgets_add_page(), "Add")
        sub.addTab(self._widgets_edit_page(), "Edit")
        layout.addWidget(sub, 1)

        self._widget_push_timer = QTimer(self)
        self._widget_push_timer.setSingleShot(True)
        self._widget_push_timer.setInterval(120)
        self._widget_push_timer.timeout.connect(self._flush_widget_live_update)
        self._widget_pending_layer_id: str = ""
        self._widget_selected_id: str = ""
        self._widget_editor_syncing = False
        self._sync_widgets_panel()
        return page

    # ------------------------------------------------------------ Add gallery
    def _widgets_add_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(2, 4, 2, 2)
        outer.setSpacing(6)

        intro = QLabel("Click any text style or live widget to drop it onto the canvas:")
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        outer.addWidget(intro)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        grid = QGridLayout(inner)
        grid.setContentsMargins(0, 0, 2, 0)
        grid.setSpacing(6)

        self.widget_gallery_buttons: dict[str, QPushButton] = {}
        for idx, preset in enumerate(widgets.WIDGET_CATALOG):
            btn = QPushButton(f"{preset.badge}  {preset.title}\n{preset.subtitle}")
            btn.setObjectName("widgetGalleryCard")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"Add {preset.title}: {preset.subtitle}")
            btn.setAccessibleName(f"Add {preset.title}")
            btn.setMinimumHeight(52)
            btn.clicked.connect(lambda _c=False, k=preset.kind: self.add_widget(k))
            self.widget_gallery_buttons[preset.kind] = btn
            grid.addWidget(btn, idx // 2, idx % 2)

        grid.setRowStretch((len(widgets.WIDGET_CATALOG) + 1) // 2, 1)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        return page

    # ------------------------------------------------------------ Edit page
    def _widgets_edit_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(2, 4, 2, 2)
        outer.setSpacing(6)

        eyebrow = QLabel("ACTIVE TEXT & WIDGETS IN SCENE")
        eyebrow.setObjectName("sectionEyebrow")
        outer.addWidget(eyebrow)

        self.widget_layer_list = QListWidget()
        self.widget_layer_list.setMaximumHeight(112)
        self.widget_layer_list.currentItemChanged.connect(self._on_widget_list_selected)
        outer.addWidget(self.widget_layer_list)

        act_row = QHBoxLayout()
        act_row.setContentsMargins(0, 0, 0, 0)
        act_row.setSpacing(4)
        self.widget_vis_btn = QPushButton("Hide / Show")
        self.widget_vis_btn.setObjectName("widgetActionBtn")
        self.widget_vis_btn.clicked.connect(self._toggle_selected_widget_visible)
        self.widget_dup_btn = QPushButton("Duplicate")
        self.widget_dup_btn.setObjectName("widgetActionBtn")
        self.widget_dup_btn.clicked.connect(self._duplicate_selected_widget)
        self.widget_del_btn = QPushButton("Remove")
        self.widget_del_btn.setObjectName("widgetActionBtn")
        self.widget_del_btn.clicked.connect(self._remove_selected_widget)
        for b in (self.widget_vis_btn, self.widget_dup_btn, self.widget_del_btn):
            act_row.addWidget(b)
        outer.addLayout(act_row)

        self._widget_editor_scroll = QScrollArea()
        self._widget_editor_scroll.setWidgetResizable(True)
        self._widget_editor_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._widget_editor_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._widget_editor_host = QWidget()
        self._widget_editor_layout = QVBoxLayout(self._widget_editor_host)
        self._widget_editor_layout.setContentsMargins(2, 4, 2, 4)
        self._widget_editor_layout.setSpacing(6)
        self._widget_editor_scroll.setWidget(self._widget_editor_host)
        outer.addWidget(self._widget_editor_scroll, 1)
        return page

    # ------------------------------------------------------------ Adding widgets
    def add_widget(self, kind: str) -> Layer | None:
        """Create and insert a text or broadcast widget layer directly onto the canvas."""
        if kind not in widgets.WIDGET_KINDS:
            return None
        out = self.project.output
        vertical = int(out.canvas_h) > int(out.canvas_w)
        spec = _widget_defaults(kind, vertical=vertical)

        # Slightly stagger box when a same-kind widget already sits at the exact default slot
        bx, by, bw, bh = spec["box"]
        existing_same = [
            layer for layer in self.scene.layers if layer.kind == kind
        ]
        if existing_same:
            nudge = min(0.18, 0.04 * len(existing_same))
            by = min(max(0.0, by + nudge), max(0.0, 1.0 - bh))

        top_z = max((layer.z for layer in self.scene.layers), default=10)
        z = max(20, top_z + 1)
        layer = Layer(
            id=new_id("layer"),
            kind=kind,
            name=str(spec["name"]),
            source=str(spec["source"]),
            box=(round(bx, 4), round(by, 4), round(bw, 4), round(bh, 4)),
            z=z,
            font_size=float(spec["font_size"]),
            color=str(spec["color"]),
            background=str(spec["background"]),
            style=str(spec["style"]),
            custom_css=str(spec.get("custom_css", "")),
            widget_data=dict(spec.get("widget_data", {})),
        )
        self.scene.add_layer(layer)
        self._refresh_layers()
        self._mark_dirty()
        if hasattr(self, "preview"):
            self.preview.select_layer(layer.id)
        self._widget_selected_id = layer.id
        self._sync_widgets_panel()
        if hasattr(self, "widget_subtabs"):
            self.widget_subtabs.setCurrentIndex(1)
        if self.engine is not None:
            if not self.engine.add_layer(layer):
                self.restart_engine()
        self._status(f"Added {layer.name}")
        return layer

    # ------------------------------------------------------------ Live sync
    def _widget_layers_in_scene(self) -> list[Layer]:
        return [
            layer for layer in sorted(self.scene.layers, key=lambda l: l.z, reverse=True)
            if layer.kind in widgets.WIDGET_KINDS
        ]

    def _sync_widgets_panel(self, select_layer_id: str | None = None) -> None:
        if not hasattr(self, "widget_layer_list"):
            return
        self._widget_editor_syncing = True
        try:
            layers = self._widget_layers_in_scene()
            wanted = select_layer_id or self._widget_selected_id
            if wanted and not any(l.id == wanted for l in layers):
                wanted = ""
            if not wanted and layers:
                wanted = layers[0].id
            self._widget_selected_id = wanted

            self.widget_layer_list.blockSignals(True)
            self.widget_layer_list.clear()
            selected_row = -1
            for idx, layer in enumerate(layers):
                eye = "●" if layer.visible else "○"
                item = QListWidgetItem(f"{eye}  {layer.name}  ({layer.kind.replace('_', ' ')})")
                item.setData(Qt.ItemDataRole.UserRole, layer.id)
                self.widget_layer_list.addItem(item)
                if layer.id == wanted:
                    selected_row = idx
            if selected_row >= 0:
                self.widget_layer_list.setCurrentRow(selected_row)
            self.widget_layer_list.blockSignals(False)

            has_sel = bool(wanted)
            for b in (self.widget_vis_btn, self.widget_dup_btn, self.widget_del_btn):
                b.setEnabled(has_sel)
            self._rebuild_widget_editor(self.scene.layer(wanted) if wanted else None)
        finally:
            self._widget_editor_syncing = False

    def _on_widget_list_selected(self, current: QListWidgetItem | None, _prev=None) -> None:
        if self._widget_editor_syncing or current is None:
            return
        lid = str(current.data(Qt.ItemDataRole.UserRole) or "")
        if not lid:
            return
        self._widget_selected_id = lid
        if hasattr(self, "preview"):
            self.preview.select_layer(lid)
        self._rebuild_widget_editor(self.scene.layer(lid))

    def focus_widget_editor(self, layer_id: str) -> None:
        """Jump straight to the Widgets → Edit tab for ``layer_id``."""
        layer = self.scene.layer(layer_id)
        if layer is None or layer.kind not in widgets.WIDGET_KINDS:
            return
        tabs = getattr(self, "side_tabs", None)
        idx = getattr(self, "_widgets_inspector_index", None)
        if tabs is not None and idx is not None:
            tabs.setCurrentIndex(idx)
        if hasattr(self, "widget_subtabs"):
            self.widget_subtabs.setCurrentIndex(1)
        self._sync_widgets_panel(select_layer_id=layer_id)

    def _toggle_selected_widget_visible(self) -> None:
        layer = self.scene.layer(self._widget_selected_id)
        if layer is None:
            return
        layer.visible = not layer.visible
        if self.engine is not None and not self.engine.set_layer_visible(layer.id, layer.visible):
            self.restart_engine()
        self._refresh_layers()
        self._mark_dirty()
        self._sync_widgets_panel(layer.id)

    def _duplicate_selected_widget(self) -> None:
        layer = self.scene.layer(self._widget_selected_id)
        if layer is None:
            return
        if hasattr(self, "preview"):
            self.preview.select_layer(layer.id)
        if hasattr(self, "duplicate_layer"):
            self.duplicate_layer()
            self._sync_widgets_panel()

    def _remove_selected_widget(self) -> None:
        lid = self._widget_selected_id
        if not lid:
            return
        self._widget_selected_id = ""
        if hasattr(self, "remove_layers"):
            self.remove_layers([lid])
        self._sync_widgets_panel()

    def _schedule_widget_live_update(self, layer: Layer, *, immediate: bool = False) -> None:
        self._widget_pending_layer_id = layer.id
        self._mark_dirty()
        if immediate or getattr(self, "headless", False):
            self._widget_push_timer.stop()
            self._flush_widget_live_update()
        else:
            self._widget_push_timer.start()

    def _flush_widget_live_update(self) -> None:
        if getattr(self, "_closing", False):
            return
        if getattr(self, "_ui_blocked", 0):
            if self._widget_pending_layer_id:
                self._widget_push_timer.start()
            return
        lid = self._widget_pending_layer_id
        self._widget_pending_layer_id = ""
        if not lid:
            return
        layer = self.scene.layer(lid)
        if layer is None:
            return
        if self.engine is not None:
            if not self.engine.update_overlay(layer):
                self.restart_engine()

    def _pick_color_into(self, current_hex: str, on_pick) -> None:
        initial = QColor(current_hex[:7] if len(current_hex) >= 7 else "#ffffff")
        chosen = QColorDialog.getColor(initial, self, "Choose colour")
        if chosen.isValid():
            # Keep existing alpha suffix if 8-digit hex was used
            suffix = current_hex[7:9] if len(current_hex) == 9 else ""
            on_pick(chosen.name() + suffix)

    @staticmethod
    def _swatch_icon(hex_color: str) -> QIcon:
        pix = QPixmap(12, 12)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        col = QColor(hex_color[:7] if len(hex_color) >= 7 else "#ffffff")
        if not col.isValid():
            col = QColor("#ffffff")
        p.setBrush(col)
        p.setPen(QColor(255, 255, 255, 110))
        p.drawRoundedRect(1, 1, 10, 10, 3, 3)
        p.end()
        return QIcon(pix)

    def _color_swatch_button(self, label: str, hex_color: str, on_change) -> QPushButton:
        current = [hex_color]
        btn = QPushButton(label)
        btn.setObjectName("widgetActionBtn")
        btn.setIcon(self._swatch_icon(hex_color))
        btn.setToolTip(f"{label}: {hex_color}")

        def _set_color(new_hex: str) -> None:
            current[0] = new_hex
            btn.setIcon(self._swatch_icon(new_hex))
            btn.setToolTip(f"{label}: {new_hex}")

        def _picked(new_hex: str) -> None:
            _set_color(new_hex)
            on_change(new_hex)

        btn.set_swatch_color = _set_color  # type: ignore[attr-defined]
        btn.clicked.connect(lambda: self._pick_color_into(current[0], _picked))
        return btn

    def _refresh_widget_list_label(self, layer: Layer) -> None:
        if not hasattr(self, "widget_layer_list"):
            return
        eye = "●" if layer.visible else "○"
        text = f"{eye}  {layer.name}  ({layer.kind.replace('_', ' ')})"
        for row in range(self.widget_layer_list.count()):
            item = self.widget_layer_list.item(row)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == layer.id:
                item.setText(text)
                break

    # ------------------------------------------------------------ Editor builder
    @classmethod
    def _clear_layout(cls, lay) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                # Block signals before detaching so focus-loss editingFinished
                # cannot fire stale edits against the previous layer mid-switch.
                w.blockSignals(True)
                w.setParent(None)
                w.deleteLater()
            elif item.layout() is not None:
                cls._clear_layout(item.layout())

    def _clear_widget_editor(self) -> None:
        self._clear_layout(self._widget_editor_layout)

    def _rebuild_widget_editor(self, layer: Layer | None) -> None:
        self._clear_widget_editor()
        lay = self._widget_editor_layout
        if layer is None:
            empty = QLabel("No text or widget selected.\nSwitch to Add to drop a widget onto your scene.")
            empty.setObjectName("muted")
            empty.setWordWrap(True)
            lay.addWidget(empty)
            lay.addStretch(1)
            return

        kind = layer.kind
        if kind == "text":
            self._build_text_editor(lay, layer)
        elif kind == "lower_third":
            self._build_lower_third_editor(lay, layer)
        elif kind == "social":
            self._build_social_editor(lay, layer)
        elif kind == "goal":
            self._build_goal_editor(lay, layer)
        elif kind == "counter":
            self._build_counter_editor(lay, layer)
        elif kind == "now_playing":
            self._build_now_playing_editor(lay, layer)
        elif kind == "timer":
            self._build_timer_editor(lay, layer)
        elif kind == "clock":
            self._build_clock_editor(lay, layer)
        elif kind == "ticker":
            self._build_ticker_editor(lay, layer)
        elif kind == "qr":
            self._build_qr_editor(lay, layer)
        elif kind == "alert_banner":
            self._build_alert_banner_editor(lay, layer)
        elif kind == "live_badge":
            self._build_live_badge_editor(lay, layer)
        elif kind == "visualizer":
            self._build_visualizer_editor(lay, layer)
        elif kind == "disco_ball":
            self._build_disco_ball_editor(lay, layer)
        elif kind == "countdown_banner":
            self._build_countdown_banner_editor(lay, layer)
        elif kind == "neon_sign":
            self._build_neon_sign_editor(lay, layer)
        elif kind == "vinyl_deck":
            self._build_vinyl_deck_editor(lay, layer)
        elif kind == "beat_ring":
            self._build_beat_ring_editor(lay, layer)
        elif kind == "vu_meter":
            self._build_vu_meter_editor(lay, layer)
        elif kind == "hype_meter":
            self._build_hype_meter_editor(lay, layer)
        elif kind == "web":
            self._build_web_editor(lay, layer)
        lay.addStretch(1)

    def _add_shape_and_colors_controls(
        self,
        lay: QVBoxLayout,
        layer: Layer,
        *,
        default_shape: str = "rounded",
        accent_key: str = "accent",
        accent_default: str = "#38bdf8",
        accent2_key: str | None = None,
        accent2_default: str = "#0ea5e9",
    ) -> None:
        """Shared Form + Color Palette + live swatch controls for broadcast widgets."""
        wd = layer.widget_data
        shape_row = QHBoxLayout()
        shape_row.addWidget(QLabel("Form"))
        shape_combo = QComboBox()
        for key, lbl in widgets.WIDGET_SHAPES.items():
            shape_combo.addItem(lbl, key)
        cur_shape = str(wd.get("shape") or default_shape)
        shape_combo.setCurrentIndex(max(0, shape_combo.findData(cur_shape)))
        shape_combo.currentIndexChanged.connect(
            lambda _i: (layer.widget_data.__setitem__("shape", str(shape_combo.currentData() or default_shape)),
                        self._schedule_widget_live_update(layer, immediate=True)))
        shape_row.addWidget(shape_combo, 1)
        lay.addLayout(shape_row)

        # Native-to-video Background Opacity slider (0% transparent .. 100% solid)
        cur_bg_op = wd.get("bg_opacity")
        if cur_bg_op is None:
            parsed_bg = overlay.parse_color(layer.background, (15, 20, 29, 150))
            cur_bg_op = int(round(parsed_bg[3] / 255.0 * 100.0))
        else:
            cur_bg_op = max(0, min(100, int(round(float(cur_bg_op)))))
        op_row = QHBoxLayout()
        op_row.addWidget(QLabel("Bg opacity"))
        op_slider = QSlider(Qt.Orientation.Horizontal)
        op_slider.setRange(0, 100)
        op_slider.setValue(cur_bg_op)
        op_slider.setToolTip("Background card opacity: 0% floats natively over video, 40–60% frosted glass, 100% solid")
        op_lbl = QLabel(f"{cur_bg_op}%")
        op_lbl.setObjectName("accent")
        op_lbl.setFixedWidth(36)
        op_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def on_bg_opacity(val: int) -> None:
            op_lbl.setText(f"{int(val)}%")
            layer.widget_data["bg_opacity"] = int(val)
            self._schedule_widget_live_update(layer, immediate=True)

        op_slider.valueChanged.connect(on_bg_opacity)
        op_row.addWidget(op_slider, 1)
        op_row.addWidget(op_lbl)
        lay.addLayout(op_row)

        theme_row = QHBoxLayout()
        theme_row.addWidget(QLabel("Palette"))
        theme_combo = QComboBox()
        theme_combo.addItem("Choose color theme…", "")
        for key, pal in widgets.WIDGET_COLOR_THEMES.items():
            theme_combo.addItem(pal["label"], key)
        theme_row.addWidget(theme_combo, 1)
        lay.addLayout(theme_row)

        btn_text = self._color_swatch_button(
            "Text", layer.color,
            lambda c: (setattr(layer, "color", c), self._schedule_widget_live_update(layer, immediate=True)))
        btn_card = self._color_swatch_button(
            "Card", layer.background,
            lambda c: (setattr(layer, "background", c), self._schedule_widget_live_update(layer, immediate=True)))
        btn_acc = self._color_swatch_button(
            "Accent", str(wd.get(accent_key) or accent_default),
            lambda c: (layer.widget_data.__setitem__(accent_key, c),
                       self._schedule_widget_live_update(layer, immediate=True)))
        btn_acc2 = None
        if accent2_key:
            btn_acc2 = self._color_swatch_button(
                "Accent 2", str(wd.get(accent2_key) or accent2_default),
                lambda c: (layer.widget_data.__setitem__(accent2_key, c),
                           self._schedule_widget_live_update(layer, immediate=True)))

        col_row = QHBoxLayout()
        col_row.setSpacing(4)
        col_row.addWidget(btn_text)
        col_row.addWidget(btn_card)
        col_row.addWidget(btn_acc)
        if btn_acc2 is not None:
            col_row.addWidget(btn_acc2)
        lay.addLayout(col_row)

        def apply_palette(_i: int) -> None:
            key = str(theme_combo.currentData() or "")
            pal = widgets.WIDGET_COLOR_THEMES.get(key)
            if not pal:
                return
            layer.color = pal["color"]
            layer.background = pal["background"]
            layer.widget_data[accent_key] = pal["accent"]
            if accent2_key:
                layer.widget_data[accent2_key] = pal["accent2"]
            btn_text.set_swatch_color(layer.color)
            btn_card.set_swatch_color(layer.background)
            btn_acc.set_swatch_color(pal["accent"])
            if btn_acc2 is not None:
                btn_acc2.set_swatch_color(pal["accent2"])
            self._schedule_widget_live_update(layer, immediate=True)

        theme_combo.currentIndexChanged.connect(apply_palette)

    # ------------------------------------------------- per-kind live editors
    def _build_text_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        lay.addWidget(QLabel("Text (multi-line supported)"))
        editor = QPlainTextEdit(layer.source)
        editor.setMaximumHeight(68)

        def on_text():
            txt = editor.toPlainText()
            layer.source = txt
            first_line = (txt.splitlines()[0].strip() if txt.splitlines() else "") or "Title"
            layer.name = first_line[:32]
            self._refresh_widget_list_label(layer)
            self._schedule_widget_live_update(layer)

        editor.textChanged.connect(on_text)
        lay.addWidget(editor)

        # Style preset
        style_row = QHBoxLayout()
        style_row.addWidget(QLabel("Style"))
        style_combo = QComboBox()
        for key, label in overlay.TEXT_STYLES.items():
            style_combo.addItem(label, key)
        style_combo.setCurrentIndex(max(0, style_combo.findData(layer.style)))
        style_combo.currentIndexChanged.connect(
            lambda _i: (setattr(layer, "style", str(style_combo.currentData() or "badge")),
                        self._schedule_widget_live_update(layer, immediate=True)))
        style_row.addWidget(style_combo, 1)
        lay.addLayout(style_row)

        # System font picker
        font_row = QHBoxLayout()
        font_row.addWidget(QLabel("Font"))
        font_combo = QComboBox()
        font_combo.addItem("Default (Sans Bold)", "")
        for name, _path in overlay.available_fonts():
            font_combo.addItem(name, name)
        cur_font_idx = font_combo.findData(layer.font_family)
        font_combo.setCurrentIndex(cur_font_idx if cur_font_idx >= 0 else 0)
        font_combo.currentIndexChanged.connect(
            lambda _i: (setattr(layer, "font_family", str(font_combo.currentData() or "")),
                        self._schedule_widget_live_update(layer, immediate=True)))
        font_row.addWidget(font_combo, 1)
        lay.addLayout(font_row)

        # Bold / Italic / Alignment row
        fmt_row = QHBoxLayout()
        fmt_row.setSpacing(4)
        bold_btn = QPushButton("B")
        bold_btn.setCheckable(True)
        bold_btn.setChecked(bool(layer.font_bold))
        bold_btn.setFixedWidth(30)
        bold_btn.toggled.connect(
            lambda on: (setattr(layer, "font_bold", bool(on)),
                        self._schedule_widget_live_update(layer, immediate=True)))
        italic_btn = QPushButton("I")
        italic_btn.setCheckable(True)
        italic_btn.setChecked(bool(layer.font_italic))
        italic_btn.setFixedWidth(30)
        italic_btn.toggled.connect(
            lambda on: (setattr(layer, "font_italic", bool(on)),
                        self._schedule_widget_live_update(layer, immediate=True)))
        fmt_row.addWidget(bold_btn)
        fmt_row.addWidget(italic_btn)
        for al, lbl in (("left", "Left"), ("center", "Center"), ("right", "Right")):
            ab = QPushButton(lbl)
            ab.setObjectName("widgetActionBtn")
            ab.clicked.connect(
                lambda _c=False, a=al: (setattr(layer, "text_align", a),
                                        self._schedule_widget_live_update(layer, immediate=True)))
            fmt_row.addWidget(ab)
        lay.addLayout(fmt_row)

        # Size slider + Stroke + Shadow
        size_row = QHBoxLayout()
        size_row.addWidget(QLabel("Size"))
        size_slider = QSlider(Qt.Orientation.Horizontal)
        size_slider.setRange(2, 22)
        size_slider.setValue(max(2, min(22, int(round(layer.font_size * 100)))))
        size_slider.valueChanged.connect(
            lambda v: (setattr(layer, "font_size", v / 100.0),
                       self._schedule_widget_live_update(layer)))
        size_row.addWidget(size_slider, 1)
        lay.addLayout(size_row)

        fx_row = QHBoxLayout()
        fx_row.addWidget(QLabel("Outline"))
        stroke_spin = QSpinBox()
        stroke_spin.setRange(0, 14)
        stroke_spin.setSuffix(" px")
        stroke_spin.setValue(int(layer.stroke_width))
        stroke_spin.valueChanged.connect(
            lambda v: (setattr(layer, "stroke_width", int(v)),
                       self._schedule_widget_live_update(layer, immediate=True)))
        fx_row.addWidget(stroke_spin)
        shadow_chk = QCheckBox("Drop shadow")
        shadow_chk.setChecked(bool(layer.shadow))
        shadow_chk.toggled.connect(
            lambda on: (setattr(layer, "shadow", bool(on)),
                        self._schedule_widget_live_update(layer, immediate=True)))
        fx_row.addWidget(shadow_chk)
        lay.addLayout(fx_row)

        col_row = QHBoxLayout()
        btn_text_col = self._color_swatch_button(
            "Text color", layer.color,
            lambda c: (setattr(layer, "color", c), self._schedule_widget_live_update(layer, immediate=True)))
        btn_card_col = self._color_swatch_button(
            "Card color", layer.background,
            lambda c: (setattr(layer, "background", c), self._schedule_widget_live_update(layer, immediate=True)))
        btn_stroke_col = self._color_swatch_button(
            "Outline", layer.stroke_color,
            lambda c: (setattr(layer, "stroke_color", c), self._schedule_widget_live_update(layer, immediate=True)))
        col_row.addWidget(btn_text_col)
        col_row.addWidget(btn_card_col)
        col_row.addWidget(btn_stroke_col)
        lay.addLayout(col_row)

        # Rich Text background card opacity (0% transparent .. 100% solid)
        parsed_bg = overlay.parse_color(layer.background, (15, 20, 29, 204))
        cur_pct = int(round(parsed_bg[3] / 255.0 * 100.0))
        bg_op_row = QHBoxLayout()
        bg_op_row.addWidget(QLabel("Bg opacity"))
        bg_op_sl = QSlider(Qt.Orientation.Horizontal)
        bg_op_sl.setRange(0, 100)
        bg_op_sl.setValue(cur_pct)
        bg_op_lbl = QLabel(f"{cur_pct}%")
        bg_op_lbl.setObjectName("accent")
        bg_op_lbl.setFixedWidth(36)
        bg_op_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def on_text_bg_opacity(val: int) -> None:
            bg_op_lbl.setText(f"{int(val)}%")
            r, g, b, _a = overlay.parse_color(layer.background, (15, 20, 29, 204))
            alpha_hex = f"{int(round(255.0 * int(val) / 100.0)):02x}"
            layer.background = f"#{r:02x}{g:02x}{b:02x}{alpha_hex}"
            btn_card_col.set_swatch_color(layer.background)
            self._schedule_widget_live_update(layer, immediate=True)

        bg_op_sl.valueChanged.connect(on_text_bg_opacity)
        bg_op_row.addWidget(bg_op_sl, 1)
        bg_op_row.addWidget(bg_op_lbl)
        lay.addLayout(bg_op_row)

    def _build_lower_third_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        name, title, tmpl = animated.split_lower_third(layer.source)
        name_edit = QLineEdit(name)
        name_edit.setPlaceholderText("Speaker name")
        title_edit = QLineEdit(title)
        title_edit.setPlaceholderText("Role / topic subtitle")
        tmpl_combo = QComboBox()
        for key in animated.LOWER_THIRD_TEMPLATES:
            tmpl_combo.addItem(key, key)
        tmpl_combo.setCurrentIndex(max(0, tmpl_combo.findData(tmpl)))

        def apply_lt(*_):
            n = name_edit.text().strip() or "Name"
            t = title_edit.text().strip()
            tp = str(tmpl_combo.currentData() or "Classic")
            layer.source = animated.join_lower_third(n, t, tp)
            layer.name = n
            self._refresh_widget_list_label(layer)
            self._schedule_widget_live_update(layer)

        name_edit.textEdited.connect(apply_lt)
        title_edit.textEdited.connect(apply_lt)
        tmpl_combo.currentIndexChanged.connect(lambda *_: (apply_lt(), self._flush_widget_live_update()))

        lay.addWidget(QLabel("Name"))
        lay.addWidget(name_edit)
        lay.addWidget(QLabel("Subtitle"))
        lay.addWidget(title_edit)
        lay.addWidget(QLabel("Template"))
        lay.addWidget(tmpl_combo)

        replay = QPushButton("▶ Replay slide-in")
        replay.setObjectName("primary")
        replay.clicked.connect(
            lambda: self.engine.control_overlay(layer.id, "restart") if self.engine is not None else None)
        lay.addWidget(replay)

    def _build_social_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        handles = wd.get("handles") or [
            {"platform": "tiktok", "handle": "@yourhandle"},
            {"platform": "youtube", "handle": "@yourchannel"},
        ]
        prefix_edit = QLineEdit(str(wd.get("prefix", "Follow")))
        prefix_edit.setPlaceholderText("Follow / Subscribe (optional)")
        int_spin = QSpinBox()
        int_spin.setRange(2, 60)
        int_spin.setSuffix(" s")
        int_spin.setValue(int(float(wd.get("interval_s", 5.0) or 5.0)))

        lines_text = "\n".join(
            f"{h.get('platform', 'tiktok')}: {h.get('handle', '')}" for h in handles if isinstance(h, dict)
        )
        handles_edit = QPlainTextEdit(lines_text)
        handles_edit.setMaximumHeight(96)
        handles_edit.setPlaceholderText("tiktok: @yourhandle\nyoutube: @yourchannel\ntwitch: yourchannel")

        def apply_social(*_):
            parsed = []
            for raw_line in handles_edit.toPlainText().splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if ":" in line:
                    pid, _, handle = line.partition(":")
                    parsed.append({"platform": pid.strip().lower(), "handle": handle.strip()})
                else:
                    parsed.append({"platform": "tiktok", "handle": line})
            layer.widget_data["prefix"] = prefix_edit.text().strip()
            layer.widget_data["interval_s"] = float(int_spin.value())
            layer.widget_data["handles"] = parsed
            self._schedule_widget_live_update(layer)

        prefix_edit.textEdited.connect(apply_social)
        int_spin.valueChanged.connect(lambda *_: (apply_social(), self._flush_widget_live_update()))
        handles_edit.textChanged.connect(apply_social)

        lay.addWidget(QLabel("Label prefix"))
        lay.addWidget(prefix_edit)
        row = QHBoxLayout()
        row.addWidget(QLabel("Rotate every"))
        row.addWidget(int_spin)
        lay.addLayout(row)
        lay.addWidget(QLabel("Handles (platform: @handle, one per line)"))
        lay.addWidget(handles_edit)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="rounded", accent_key="accent", accent_default="#FE2C55")

    def _build_goal_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        title_edit = QLineEdit(str(wd.get("title") or "Follower Goal"))
        cur_spin = QSpinBox()
        cur_spin.setRange(0, 10_000_000)
        cur_spin.setValue(int(wd.get("current", 45) or 0))
        tgt_spin = QSpinBox()
        tgt_spin.setRange(1, 10_000_000)
        tgt_spin.setValue(max(1, int(wd.get("target", 100) or 100)))
        unit_edit = QLineEdit(str(wd.get("unit") or ""))
        unit_edit.setPlaceholderText("Optional unit (subs, $, likes)")

        def apply_goal(*_):
            layer.widget_data["title"] = title_edit.text().strip() or "Goal"
            layer.widget_data["current"] = int(cur_spin.value())
            layer.widget_data["target"] = max(1, int(tgt_spin.value()))
            layer.widget_data["unit"] = unit_edit.text().strip()
            layer.name = layer.widget_data["title"]
            self._refresh_widget_list_label(layer)
            self._schedule_widget_live_update(layer, immediate=True)

        title_edit.textEdited.connect(apply_goal)
        cur_spin.valueChanged.connect(apply_goal)
        tgt_spin.valueChanged.connect(apply_goal)
        unit_edit.textEdited.connect(apply_goal)

        lay.addWidget(QLabel("Goal title"))
        lay.addWidget(title_edit)
        num_row = QHBoxLayout()
        num_row.addWidget(QLabel("Current"))
        num_row.addWidget(cur_spin)
        num_row.addWidget(QLabel("Target"))
        num_row.addWidget(tgt_spin)
        lay.addLayout(num_row)

        quick = QHBoxLayout()
        quick.setSpacing(4)
        for delta, lbl in ((1, "+1"), (5, "+5"), (10, "+10")):
            b = QPushButton(lbl)
            b.setObjectName("widgetActionBtn")
            b.clicked.connect(lambda _c=False, d=delta: cur_spin.setValue(cur_spin.value() + d))
            quick.addWidget(b)
        rst = QPushButton("Reset")
        rst.setObjectName("widgetActionBtn")
        rst.clicked.connect(lambda: cur_spin.setValue(0))
        quick.addWidget(rst)
        lay.addLayout(quick)

        lay.addWidget(QLabel("Unit"))
        lay.addWidget(unit_edit)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="rounded", accent_key="accent", accent_default="#22c55e")

    def _build_counter_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        mode_combo = QComboBox()
        mode_combo.addItem("Single stat counter", "single")
        mode_combo.addItem("2-team scoreboard", "versus")
        mode_combo.setCurrentIndex(max(0, mode_combo.findData(str(wd.get("mode") or "single"))))

        la_edit = QLineEdit(str(wd.get("label_a") or "Wins"))
        va_spin = QSpinBox()
        va_spin.setRange(-999999, 999999)
        va_spin.setValue(int(wd.get("value_a", 0) or 0))
        lb_edit = QLineEdit(str(wd.get("label_b") or "Losses"))
        vb_spin = QSpinBox()
        vb_spin.setRange(-999999, 999999)
        vb_spin.setValue(int(wd.get("value_b", 0) or 0))

        def apply_cnt(*_):
            layer.widget_data["mode"] = str(mode_combo.currentData() or "single")
            layer.widget_data["label_a"] = la_edit.text().strip() or "Score"
            layer.widget_data["value_a"] = int(va_spin.value())
            layer.widget_data["label_b"] = lb_edit.text().strip() or "Away"
            layer.widget_data["value_b"] = int(vb_spin.value())
            self._schedule_widget_live_update(layer, immediate=True)

        mode_combo.currentIndexChanged.connect(apply_cnt)
        la_edit.textEdited.connect(apply_cnt)
        va_spin.valueChanged.connect(apply_cnt)
        lb_edit.textEdited.connect(apply_cnt)
        vb_spin.valueChanged.connect(apply_cnt)

        lay.addWidget(QLabel("Mode"))
        lay.addWidget(mode_combo)

        row_a = QHBoxLayout()
        row_a.addWidget(la_edit, 1)
        m_a = QPushButton("−1")
        m_a.setObjectName("widgetActionBtn")
        m_a.clicked.connect(lambda: va_spin.setValue(va_spin.value() - 1))
        p_a = QPushButton("+1")
        p_a.setObjectName("widgetActionBtn")
        p_a.clicked.connect(lambda: va_spin.setValue(va_spin.value() + 1))
        row_a.addWidget(m_a)
        row_a.addWidget(va_spin)
        row_a.addWidget(p_a)
        lay.addLayout(row_a)

        row_b = QHBoxLayout()
        row_b.addWidget(lb_edit, 1)
        m_b = QPushButton("−1")
        m_b.setObjectName("widgetActionBtn")
        m_b.clicked.connect(lambda: vb_spin.setValue(vb_spin.value() - 1))
        p_b = QPushButton("+1")
        p_b.setObjectName("widgetActionBtn")
        p_b.clicked.connect(lambda: vb_spin.setValue(vb_spin.value() + 1))
        row_b.addWidget(m_b)
        row_b.addWidget(vb_spin)
        row_b.addWidget(p_b)
        lay.addLayout(row_b)

        rst = QPushButton("Reset scores")
        rst.setObjectName("widgetActionBtn")
        rst.clicked.connect(lambda: (va_spin.setValue(0), vb_spin.setValue(0)))
        lay.addWidget(rst)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="rounded",
            accent_key="accent_a", accent_default="#38bdf8",
            accent2_key="accent_b", accent2_default="#f43f5e")

    def _build_now_playing_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        src_combo = QComboBox()
        for key, lbl in (
            ("auto", "Auto (Spotify / MPRIS / AnyCam Music)"),
            ("mpris", "Linux MPRIS player only"),
            ("music", "AnyCam Music player only"),
            ("manual", "Manual title & artist"),
        ):
            src_combo.addItem(lbl, key)
        src_combo.setCurrentIndex(max(0, src_combo.findData(str(wd.get("source") or "auto"))))

        title_edit = QLineEdit(str(wd.get("title") or ""))
        title_edit.setPlaceholderText("Optional manual song title")
        artist_edit = QLineEdit(str(wd.get("artist") or ""))
        artist_edit.setPlaceholderText("Optional manual artist")
        bars_chk = QCheckBox("Animated equalizer bars")
        bars_chk.setChecked(bool(wd.get("show_bars", True)))

        def apply_np(*_):
            layer.widget_data["source"] = str(src_combo.currentData() or "auto")
            layer.widget_data["title"] = title_edit.text().strip()
            layer.widget_data["artist"] = artist_edit.text().strip()
            layer.widget_data["show_bars"] = bool(bars_chk.isChecked())
            self._schedule_widget_live_update(layer, immediate=True)

        src_combo.currentIndexChanged.connect(apply_np)
        title_edit.textEdited.connect(apply_np)
        artist_edit.textEdited.connect(apply_np)
        bars_chk.toggled.connect(apply_np)

        lay.addWidget(QLabel("Track source"))
        lay.addWidget(src_combo)
        lay.addWidget(QLabel("Manual override (optional)"))
        lay.addWidget(title_edit)
        lay.addWidget(artist_edit)
        lay.addWidget(bars_chk)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="rounded", accent_key="accent", accent_default="#a855f7")

    def _build_timer_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        mode, secs = animated.parse_timer(layer.source)
        wd = layer.widget_data
        mode_combo = QComboBox()
        mode_combo.addItem("Countdown", "countdown")
        mode_combo.addItem("Stopwatch", "stopwatch")
        mode_combo.setCurrentIndex(0 if mode == "countdown" else 1)

        dur_edit = QLineEdit(animated.format_timer(secs) if mode == "countdown" else "05:00")
        dur_edit.setPlaceholderText("MM:SS (e.g. 05:00)")
        fin_edit = QLineEdit(str(wd.get("finish_text") or ""))
        fin_edit.setPlaceholderText("Message at 00:00 (e.g. STARTING SOON!)")

        def apply_timer(*_):
            m = str(mode_combo.currentData() or "countdown")
            layer.source = "stopwatch" if m == "stopwatch" else f"countdown:{dur_edit.text().strip() or '300'}"
            layer.widget_data["finish_text"] = fin_edit.text().strip()
            self._schedule_widget_live_update(layer, immediate=True)

        mode_combo.currentIndexChanged.connect(apply_timer)
        dur_edit.editingFinished.connect(apply_timer)
        fin_edit.textEdited.connect(apply_timer)

        lay.addWidget(QLabel("Timer mode"))
        lay.addWidget(mode_combo)
        lay.addWidget(QLabel("Duration (MM:SS)"))
        lay.addWidget(dur_edit)
        lay.addWidget(QLabel("Finish message"))
        lay.addWidget(fin_edit)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(4)
        for lbl, action, args in (
            ("Pause / Play", "toggle_pause", ()),
            ("Reset", "restart", ()),
            ("+1m", "add_seconds", (60,)),
            ("+5m", "add_seconds", (300,)),
        ):
            b = QPushButton(lbl)
            b.setObjectName("widgetActionBtn")
            b.clicked.connect(
                lambda _c=False, a=action, ar=args: (
                    self.engine.control_overlay(layer.id, a, *ar) if self.engine is not None else None
                ))
            ctrl.addWidget(b)
        lay.addLayout(ctrl)

    def _build_clock_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        preset_combo = QComboBox()
        for fmt, lbl in (
            ("%H:%M:%S", "24-hour (14:35:09)"),
            ("%H:%M", "24-hour short (14:35)"),
            ("%I:%M %p", "12-hour (02:35 PM)"),
            ("%a %d %b · %H:%M", "Date + Time"),
        ):
            preset_combo.addItem(lbl, fmt)
        fmt_edit = QLineEdit(layer.source or "%H:%M:%S")
        preset_combo.currentIndexChanged.connect(
            lambda _i: (fmt_edit.setText(str(preset_combo.currentData() or "%H:%M:%S")),
                        setattr(layer, "source", fmt_edit.text().strip()),
                        self._schedule_widget_live_update(layer, immediate=True)))
        fmt_edit.textEdited.connect(
            lambda t: (setattr(layer, "source", t.strip() or "%H:%M:%S"),
                       self._schedule_widget_live_update(layer)))
        lay.addWidget(QLabel("Format preset"))
        lay.addWidget(preset_combo)
        lay.addWidget(QLabel("Custom strftime format"))
        lay.addWidget(fmt_edit)

    def _build_ticker_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        txt_edit = QLineEdit(layer.source)
        txt_edit.setPlaceholderText("Scrolling announcement text…")
        spd = QSlider(Qt.Orientation.Horizontal)
        spd.setRange(4, 35)
        spd.setValue(int(round(float(layer.widget_data.get("speed", 0.12) or 0.12) * 100)))

        def apply_tk(*_):
            layer.source = txt_edit.text().strip() or "AnyCam"
            layer.widget_data["speed"] = spd.value() / 100.0
            self._schedule_widget_live_update(layer)

        txt_edit.textEdited.connect(apply_tk)
        spd.valueChanged.connect(apply_tk)
        lay.addWidget(QLabel("Ticker message"))
        lay.addWidget(txt_edit)
        lay.addWidget(QLabel("Scroll speed"))
        lay.addWidget(spd)

    def _build_qr_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        url_edit = QLineEdit(str(wd.get("url") or "https://github.com/GeneticxCln/anycam"))
        url_edit.setPlaceholderText("https://your-link.example")
        cap_edit = QLineEdit(str(wd.get("caption") or "Scan link"))
        light_chk = QCheckBox("Light card (best scannability)")
        light_chk.setChecked(bool(wd.get("light_card", True)))

        def apply_qr(*_):
            layer.widget_data["url"] = url_edit.text().strip()
            layer.widget_data["caption"] = cap_edit.text().strip()
            layer.widget_data["light_card"] = bool(light_chk.isChecked())
            self._schedule_widget_live_update(layer, immediate=True)

        url_edit.textEdited.connect(apply_qr)
        cap_edit.textEdited.connect(apply_qr)
        light_chk.toggled.connect(apply_qr)

        lay.addWidget(QLabel("URL or text to encode"))
        lay.addWidget(url_edit)
        lay.addWidget(QLabel("Card caption"))
        lay.addWidget(cap_edit)
        lay.addWidget(light_chk)

    def _build_web_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        url_edit = QLineEdit(layer.source)
        url_edit.setPlaceholderText("https://streamelements.com/overlay/...")
        preset_combo = QComboBox()
        for name in widgets.WEB_WIDGET_PRESETS:
            preset_combo.addItem(name, name)
        css_edit = QPlainTextEdit(layer.custom_css)
        css_edit.setMaximumHeight(72)

        def pick_preset(_i: int):
            name = str(preset_combo.currentData() or "")
            if name in widgets.WEB_WIDGET_PRESETS:
                css_edit.setPlainText(widgets.WEB_WIDGET_PRESETS[name][0])

        preset_combo.currentIndexChanged.connect(pick_preset)

        def apply_web():
            url = url_edit.text().strip()
            problem = web_source.validate_web_url(url)
            if problem:
                self._status(f"Web widget URL refused: {problem}")
                return
            layer.source = url
            layer.custom_css = css_edit.toPlainText()
            self._mark_dirty()
            if self.engine is not None:
                self.restart_engine()

        apply_btn = QPushButton("Apply & reload web widget")
        apply_btn.setObjectName("primary")
        apply_btn.clicked.connect(apply_web)

        lay.addWidget(QLabel("Widget URL (StreamElements / TikFinity / OBS Browser)"))
        lay.addWidget(url_edit)
        lay.addWidget(QLabel("Transparent CSS preset"))
        lay.addWidget(preset_combo)
        lay.addWidget(QLabel("Custom CSS"))
        lay.addWidget(css_edit)
        lay.addWidget(apply_btn)

    def _build_alert_banner_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        title_edit = QLineEdit(str(wd.get("title") or "HAPPY NEW YEAR!"))
        sub_edit = QLineEdit(str(wd.get("subtitle") or ""))
        sub_edit.setPlaceholderText("Subtitle / celebration message")

        icon_combo = QComboBox()
        for glyph, lbl in (
            ("★", "★  Star"),
            ("⚡", "⚡  Bolt"),
            ("♥", "♥  Heart"),
            ("♦", "♦  Diamond"),
            ("♪", "♪  Music"),
            ("!", "!  Alert"),
        ):
            icon_combo.addItem(lbl, glyph)
        cur_icon = str(wd.get("icon") or "★")
        idx = icon_combo.findData(cur_icon)
        icon_combo.setCurrentIndex(idx if idx >= 0 else 0)

        spark_chk = QCheckBox("Animated celebration sparkles")
        spark_chk.setChecked(bool(wd.get("sparkles", True)))

        def apply_alert(*_):
            layer.widget_data["title"] = title_edit.text().strip() or "ALERT"
            layer.widget_data["subtitle"] = sub_edit.text().strip()
            layer.widget_data["icon"] = str(icon_combo.currentData() or "★")
            layer.widget_data["sparkles"] = bool(spark_chk.isChecked())
            layer.name = layer.widget_data["title"][:32]
            self._refresh_widget_list_label(layer)
            self._schedule_widget_live_update(layer, immediate=True)

        title_edit.textEdited.connect(apply_alert)
        sub_edit.textEdited.connect(apply_alert)
        icon_combo.currentIndexChanged.connect(apply_alert)
        spark_chk.toggled.connect(apply_alert)

        lay.addWidget(QLabel("Headline"))
        lay.addWidget(title_edit)
        lay.addWidget(QLabel("Subtitle"))
        lay.addWidget(sub_edit)
        icon_row = QHBoxLayout()
        icon_row.addWidget(QLabel("Badge icon"))
        icon_row.addWidget(icon_combo, 1)
        lay.addLayout(icon_row)
        lay.addWidget(spark_chk)

        self._add_shape_and_colors_controls(
            lay, layer, default_shape="cut",
            accent_key="accent", accent_default="#facc15",
            accent2_key="accent2", accent2_default="#f59e0b")

        replay = QPushButton("▶ Replay alert")
        replay.setObjectName("primary")
        replay.clicked.connect(
            lambda: self.engine.control_overlay(layer.id, "restart") if self.engine is not None else None)
        lay.addWidget(replay)

    def _build_live_badge_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        lbl_edit = QLineEdit(str(wd.get("label") or "LIVE"))
        lbl_edit.setPlaceholderText("LIVE / ON AIR / REC / 2027")
        det_edit = QLineEdit(str(wd.get("detail") or ""))
        det_edit.setPlaceholderText("Optional tag (ON AIR, HD 60, NEW YEAR)")

        preset_row = QHBoxLayout()
        preset_row.setSpacing(4)
        for main_txt, det_txt in (("LIVE", "ON AIR"), ("REC", "HD 60"), ("2027", "NEW YEAR"), ("BRB", "SOON")):
            b = QPushButton(main_txt)
            b.setObjectName("widgetActionBtn")
            b.clicked.connect(
                lambda _c=False, m=main_txt, d=det_txt: (lbl_edit.setText(m), det_edit.setText(d), apply_badge()))
            preset_row.addWidget(b)

        spd = QSlider(Qt.Orientation.Horizontal)
        spd.setRange(4, 30)
        spd.setValue(int(round(float(wd.get("pulse_speed", 1.2) or 1.2) * 10)))

        def apply_badge(*_):
            layer.widget_data["label"] = lbl_edit.text().strip() or "LIVE"
            layer.widget_data["detail"] = det_edit.text().strip()
            layer.widget_data["pulse_speed"] = spd.value() / 10.0
            layer.name = f"{layer.widget_data['label']} Badge"
            self._refresh_widget_list_label(layer)
            self._schedule_widget_live_update(layer, immediate=True)

        lbl_edit.textEdited.connect(apply_badge)
        det_edit.textEdited.connect(apply_badge)
        spd.valueChanged.connect(apply_badge)

        lay.addWidget(QLabel("Quick presets"))
        lay.addLayout(preset_row)
        lay.addWidget(QLabel("Badge label"))
        lay.addWidget(lbl_edit)
        lay.addWidget(QLabel("Detail tag (optional)"))
        lay.addWidget(det_edit)
        lay.addWidget(QLabel("Pulse speed"))
        lay.addWidget(spd)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="pill",
            accent_key="accent", accent_default="#f43f5e",
            accent2_key="accent2", accent2_default="#fb7185")

    def _build_visualizer_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        mode_combo = QComboBox()
        for key, lbl in widgets.VISUALIZER_MODES.items():
            mode_combo.addItem(lbl, key)
        mode_combo.setCurrentIndex(max(0, mode_combo.findData(str(wd.get("mode") or "cava"))))

        audio_combo = QComboBox()
        for key, lbl in widgets.AUDIO_REACTIVE_SOURCES.items():
            audio_combo.addItem(lbl, key)
        audio_combo.setCurrentIndex(max(0, audio_combo.findData(str(wd.get("audio_source") or "auto"))))

        react_sl = QSlider(Qt.Orientation.Horizontal)
        react_sl.setRange(4, 24)
        react_sl.setValue(int(round(float(wd.get("reactivity", 1.25) or 1.25) * 10)))

        bars_spin = QSpinBox()
        bars_spin.setRange(8, 40)
        bars_spin.setValue(int(wd.get("bars", 22) or 22))

        spd = QSlider(Qt.Orientation.Horizontal)
        spd.setRange(4, 25)
        spd.setValue(int(round(float(wd.get("speed", 1.0) or 1.0) * 10)))

        cap_edit = QLineEdit(str(wd.get("caption") or ""))
        cap_edit.setPlaceholderText("Optional caption (e.g. LIVE AUDIO)")

        def apply_vis(*_):
            layer.widget_data["mode"] = str(mode_combo.currentData() or "cava")
            layer.widget_data["audio_source"] = str(audio_combo.currentData() or "auto")
            layer.widget_data["reactivity"] = react_sl.value() / 10.0
            layer.widget_data["bars"] = int(bars_spin.value())
            layer.widget_data["speed"] = spd.value() / 10.0
            layer.widget_data["caption"] = cap_edit.text().strip()
            self._schedule_widget_live_update(layer, immediate=True)

        mode_combo.currentIndexChanged.connect(apply_vis)
        audio_combo.currentIndexChanged.connect(apply_vis)
        react_sl.valueChanged.connect(apply_vis)
        bars_spin.valueChanged.connect(apply_vis)
        spd.valueChanged.connect(apply_vis)
        cap_edit.textEdited.connect(apply_vis)

        lay.addWidget(QLabel("Visualizer style"))
        lay.addWidget(mode_combo)
        lay.addWidget(QLabel("Audio reactive source"))
        lay.addWidget(audio_combo)
        lay.addWidget(QLabel("Audio reactivity"))
        lay.addWidget(react_sl)
        bar_row = QHBoxLayout()
        bar_row.addWidget(QLabel("Bars"))
        bar_row.addWidget(bars_spin)
        lay.addLayout(bar_row)
        lay.addWidget(QLabel("Animation speed"))
        lay.addWidget(spd)
        lay.addWidget(QLabel("Caption (optional)"))
        lay.addWidget(cap_edit)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="minimal",
            accent_key="accent", accent_default="#22d3ee",
            accent2_key="accent2", accent2_default="#e879f9")

    def _build_disco_ball_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        audio_combo = QComboBox()
        for key, lbl in widgets.AUDIO_REACTIVE_SOURCES.items():
            audio_combo.addItem(lbl, key)
        audio_combo.setCurrentIndex(max(0, audio_combo.findData(str(wd.get("audio_source") or "auto"))))

        react_sl = QSlider(Qt.Orientation.Horizontal)
        react_sl.setRange(4, 24)
        react_sl.setValue(int(round(float(wd.get("reactivity", 1.3) or 1.3) * 10)))

        spin_sl = QSlider(Qt.Orientation.Horizontal)
        spin_sl.setRange(2, 28)
        spin_sl.setValue(int(round(float(wd.get("spin_speed", 1.0) or 1.0) * 10)))

        rays_chk = QCheckBox("Reactive volumetric light rays")
        rays_chk.setChecked(bool(wd.get("light_rays", True)))

        def apply_disco(*_):
            layer.widget_data["audio_source"] = str(audio_combo.currentData() or "auto")
            layer.widget_data["reactivity"] = react_sl.value() / 10.0
            layer.widget_data["spin_speed"] = spin_sl.value() / 10.0
            layer.widget_data["light_rays"] = bool(rays_chk.isChecked())
            self._schedule_widget_live_update(layer, immediate=True)

        audio_combo.currentIndexChanged.connect(apply_disco)
        react_sl.valueChanged.connect(apply_disco)
        spin_sl.valueChanged.connect(apply_disco)
        rays_chk.toggled.connect(apply_disco)

        lay.addWidget(QLabel("Audio reactive source"))
        lay.addWidget(audio_combo)
        lay.addWidget(QLabel("Light reactivity"))
        lay.addWidget(react_sl)
        lay.addWidget(QLabel("Spin speed"))
        lay.addWidget(spin_sl)
        lay.addWidget(rays_chk)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="minimal",
            accent_key="accent", accent_default="#22d3ee",
            accent2_key="accent2", accent2_default="#f43f5e")

    def _build_countdown_banner_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        title_edit = QLineEdit(str(wd.get("title") or "NEW YEAR COUNTDOWN"))
        cur_secs = int(float(wd.get("duration_s", 300) or 300))
        dur_edit = QLineEdit(animated.format_timer(cur_secs))
        dur_edit.setPlaceholderText("MM:SS or HH:MM:SS (e.g. 05:00)")
        fin_edit = QLineEdit(str(wd.get("finish_text") or "HAPPY NEW YEAR!"))

        def _parse_dur(raw: str) -> int:
            _mode, parsed = animated.parse_timer(f"countdown:{raw.strip() or '300'}")
            return max(0, int(parsed))

        def apply_cd(*_):
            layer.widget_data["title"] = title_edit.text().strip() or "COUNTDOWN"
            layer.widget_data["duration_s"] = _parse_dur(dur_edit.text())
            layer.widget_data["finish_text"] = fin_edit.text().strip() or "HAPPY NEW YEAR!"
            layer.name = layer.widget_data["title"][:32]
            self._refresh_widget_list_label(layer)
            self._schedule_widget_live_update(layer, immediate=True)

        title_edit.textEdited.connect(apply_cd)
        dur_edit.editingFinished.connect(apply_cd)
        fin_edit.textEdited.connect(apply_cd)

        lay.addWidget(QLabel("Event title"))
        lay.addWidget(title_edit)
        lay.addWidget(QLabel("Duration (MM:SS)"))
        lay.addWidget(dur_edit)
        lay.addWidget(QLabel("Celebration message at 00:00"))
        lay.addWidget(fin_edit)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(4)
        for lbl, action, args in (
            ("Pause / Play", "toggle_pause", ()),
            ("Reset", "restart", ()),
            ("+1m", "add_seconds", (60,)),
            ("+5m", "add_seconds", (300,)),
        ):
            b = QPushButton(lbl)
            b.setObjectName("widgetActionBtn")
            b.clicked.connect(
                lambda _c=False, a=action, ar=args: (
                    self.engine.control_overlay(layer.id, a, *ar) if self.engine is not None else None
                ))
            ctrl.addWidget(b)
        lay.addLayout(ctrl)

        self._add_shape_and_colors_controls(
            lay, layer, default_shape="neon",
            accent_key="accent", accent_default="#facc15",
            accent2_key="accent2", accent2_default="#f59e0b")

    def _add_audio_reactivity_controls(self, lay: QVBoxLayout, layer: Layer, default_react: float = 1.25) -> None:
        wd = layer.widget_data
        audio_combo = QComboBox()
        for key, lbl in widgets.AUDIO_REACTIVE_SOURCES.items():
            audio_combo.addItem(lbl, key)
        cur_src = str(wd.get("audio_source") or "auto")
        audio_combo.setCurrentIndex(max(0, audio_combo.findData(cur_src)))
        react_sl = QSlider(Qt.Orientation.Horizontal)
        react_sl.setRange(3, 25)
        react_sl.setValue(max(3, min(25, int(round(float(wd.get("reactivity", default_react) or default_react) * 10)))))

        def _apply(*_):
            layer.widget_data["audio_source"] = str(audio_combo.currentData() or "auto")
            layer.widget_data["reactivity"] = react_sl.value() / 10.0
            self._schedule_widget_live_update(layer, immediate=True)

        audio_combo.currentIndexChanged.connect(_apply)
        react_sl.valueChanged.connect(_apply)
        lay.addWidget(QLabel("Audio reactive source"))
        lay.addWidget(audio_combo)
        lay.addWidget(QLabel("Audio reactivity"))
        lay.addWidget(react_sl)

    def _build_neon_sign_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        txt_edit = QLineEdit(str(wd.get("text") or "PARTY LIVE"))
        sub_edit = QLineEdit(str(wd.get("subtitle") or ""))
        sub_edit.setPlaceholderText("Optional subtitle (e.g. DJ SET)")
        flick_chk = QCheckBox("Neon tube micro-flicker")
        flick_chk.setChecked(bool(wd.get("flicker", True)))

        def apply_neon(*_):
            layer.widget_data["text"] = txt_edit.text().strip() or "PARTY LIVE"
            layer.widget_data["subtitle"] = sub_edit.text().strip()
            layer.widget_data["flicker"] = bool(flick_chk.isChecked())
            layer.name = layer.widget_data["text"][:32]
            self._refresh_widget_list_label(layer)
            self._schedule_widget_live_update(layer, immediate=True)

        txt_edit.textEdited.connect(apply_neon)
        sub_edit.textEdited.connect(apply_neon)
        flick_chk.toggled.connect(apply_neon)

        lay.addWidget(QLabel("Neon sign text"))
        lay.addWidget(txt_edit)
        lay.addWidget(QLabel("Subtitle"))
        lay.addWidget(sub_edit)
        lay.addWidget(flick_chk)
        self._add_audio_reactivity_controls(lay, layer, default_react=1.25)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="neon",
            accent_key="accent", accent_default="#ff2e93",
            accent2_key="accent2", accent2_default="#22d3ee")

    def _build_vinyl_deck_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        lbl_edit = QLineEdit(str(wd.get("label") or "DJ LIVE"))
        lbl_edit.setPlaceholderText("Fallback label when no song is playing")
        spin_sl = QSlider(Qt.Orientation.Horizontal)
        spin_sl.setRange(2, 30)
        spin_sl.setValue(max(2, min(30, int(round(float(wd.get("spin_speed", 1.0) or 1.0) * 10)))))

        def apply_vinyl(*_):
            layer.widget_data["label"] = lbl_edit.text().strip() or "DJ LIVE"
            layer.widget_data["spin_speed"] = spin_sl.value() / 10.0
            self._schedule_widget_live_update(layer, immediate=True)

        lbl_edit.textEdited.connect(apply_vinyl)
        spin_sl.valueChanged.connect(apply_vinyl)

        lay.addWidget(QLabel("Deck label"))
        lay.addWidget(lbl_edit)
        lay.addWidget(QLabel("Spin speed"))
        lay.addWidget(spin_sl)
        self._add_audio_reactivity_controls(lay, layer, default_react=1.3)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="minimal",
            accent_key="accent", accent_default="#22d3ee",
            accent2_key="accent2", accent2_default="#f43f5e")

    def _build_beat_ring_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        style_combo = QComboBox()
        for key, lbl in (("circle", "Circle halo + EQ ticks"), ("hex", "Hexagon halo + EQ ticks"),
                         ("frame", "Rounded webcam border")):
            style_combo.addItem(lbl, key)
        cur = str(wd.get("ring_style") or "circle")
        style_combo.setCurrentIndex(max(0, style_combo.findData(cur)))
        style_combo.currentIndexChanged.connect(
            lambda _i: (layer.widget_data.__setitem__("ring_style", str(style_combo.currentData() or "circle")),
                        self._schedule_widget_live_update(layer, immediate=True)))
        lay.addWidget(QLabel("Halo form"))
        lay.addWidget(style_combo)
        self._add_audio_reactivity_controls(lay, layer, default_react=1.35)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="minimal",
            accent_key="accent", accent_default="#a855f7",
            accent2_key="accent2", accent2_default="#22d3ee")

    def _build_vu_meter_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        title_edit = QLineEdit(str(wd.get("title") or "VU METER"))
        title_edit.textEdited.connect(
            lambda txt: (layer.widget_data.__setitem__("title", txt.strip()),
                         self._schedule_widget_live_update(layer, immediate=True)))
        lay.addWidget(QLabel("Meter label"))
        lay.addWidget(title_edit)
        self._add_audio_reactivity_controls(lay, layer, default_react=1.25)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="glass",
            accent_key="accent", accent_default="#22c55e",
            accent2_key="accent2", accent2_default="#f43f5e")

    def _build_hype_meter_editor(self, lay: QVBoxLayout, layer: Layer) -> None:
        wd = layer.widget_data
        lbl_edit = QLineEdit(str(wd.get("label") or "HYPE"))
        lbl_edit.textEdited.connect(
            lambda txt: (layer.widget_data.__setitem__("label", txt.strip() or "HYPE"),
                         self._schedule_widget_live_update(layer, immediate=True)))
        boost_btn = QPushButton("🔥 +Boost Hype")
        boost_btn.setObjectName("primary")
        boost_btn.clicked.connect(
            lambda: self.engine.control_overlay(layer.id, "boost", 0.40) if self.engine is not None else None)
        lay.addWidget(QLabel("Gauge label"))
        lay.addWidget(lbl_edit)
        lay.addWidget(boost_btn)
        self._add_audio_reactivity_controls(lay, layer, default_react=1.35)
        self._add_shape_and_colors_controls(
            lay, layer, default_shape="pill",
            accent_key="accent", accent_default="#f97316",
            accent2_key="accent2", accent2_default="#facc15")
