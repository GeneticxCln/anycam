"""Project / scene / layer data model for AnyCam.

The model is deliberately plain data so it can be serialised to JSON, edited by
the GUI, and consumed by the GStreamer builder without circular imports.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import credentials, geometry


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


# A project file is user data that may be hand-edited, truncated by an older
# build, or written by a newer one.  Loading must keep what is usable and say
# what was dropped, instead of one odd value refusing the whole project.
def _finite(value: float) -> bool:
    return value == value and value not in (float("inf"), float("-inf"))


def _coerce(value: Any, default: Any) -> Any:
    """``value`` converted to the type of ``default``, or ``default``."""
    kind = type(default)
    try:
        if kind is bool:
            if isinstance(value, str):
                text = value.strip().lower()
                if text in ("true", "1", "yes", "on"):
                    return True
                if text in ("false", "0", "no", "off", ""):
                    return False
                return default
            if isinstance(value, (bool, int, float)):
                return bool(value)
            return default
        if kind is int:
            if isinstance(value, bool):
                return default
            number = float(value)
            return int(number) if _finite(number) else default
        if kind is float:
            if isinstance(value, bool):
                return default
            number = float(value)
            return number if _finite(number) else default
        if kind is str:
            return value if isinstance(value, str) else default
    except (TypeError, ValueError, OverflowError):
        return default
    return value if value is not None else default


def _ident(value: Any, prefix: str) -> str:
    """A usable id: a non-empty string or integer, else a fresh one.

    A hand-edited file can hold a list or object as an id; those are
    unhashable and made the whole project refuse to load.
    """
    if isinstance(value, bool):
        return new_id(prefix)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value:
        return value
    return new_id(prefix)


def _quad(value: Any, default: tuple[float, float, float, float]
          ) -> tuple[float, float, float, float]:
    """Four finite numbers (a box or a crop), or ``default``."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return default
    try:
        numbers = tuple(float(item) for item in value)
    except (TypeError, ValueError):
        return default
    return numbers if all(_finite(item) for item in numbers) else default  # type: ignore[return-value]


def _coerce_fields(cls, data: Any, skip: tuple[str, ...] = ()):
    """Build a settings dataclass from ``data``, defaulting any bad field."""
    instance = cls()
    if not isinstance(data, dict):
        return instance
    for item in fields(cls):
        if item.name in skip or item.name not in data:
            continue
        setattr(instance, item.name,
                _coerce(data[item.name], getattr(instance, item.name)))
    return instance


@dataclass
class Effects:
    brightness: float = 0.0          # -1 .. 1
    contrast: float = 1.0            # 0 .. 2 (GStreamer videobalance limit)
    saturation: float = 1.0          # 0 .. 2
    hue: float = 0.0                 # -1 .. 1 (full hue rotation)
    chroma_enabled: bool = False
    chroma_key: str = "#00ff00"
    chroma_similarity: float = 0.35
    chroma_smoothness: float = 0.10
    chroma_spill: float = 0.0
    # Fast look-up-table style.  Kept separate from the colour sliders so a
    # preset never has to rebuild the layer graph.
    color_effect: str = "none"     # none|sepia|heat|xray|xpro|yellowblue
    mirror: bool = False             # horizontal flip, live
    # RGB levels: a gain per colour channel (1 = unchanged), for white-balance
    # and tint corrections that brightness/contrast cannot make.
    red_gain: float = 1.0
    green_gain: float = 1.0
    blue_gain: float = 1.0
    # One live filter from anycam.effects (distortion, retro TV, cleanup) and
    # its 0..1 strength.  Swapped in while running, so it never rebuilds.
    filter: str = "none"
    filter_amount: float = 0.5
    # Additional independent filter slots so up to four filters stack cleanly
    # (e.g. background blur + skin smooth + retro grain + distortion).
    filter2: str = "none"
    filter2_amount: float = 0.5
    filter3: str = "none"
    filter3_amount: float = 0.5
    filter4: str = "none"
    filter4_amount: float = 0.5
    # Frame drawn over this layer's box.  Rendered to a transparent PNG and
    # overlaid in the source chain, so changing it does not rebuild the canvas.
    frame_style: str = "none"       # see overlay.WINDOW_FRAME_STYLES
    frame_color: str = "#5eead0"
    frame_width: int = 6
    # Fill outside shaped windows (circle, heart ...), vignette and TV bezel.
    frame_matte: str = "#0b0d10"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Effects":
        fx = _coerce_fields(cls, data)
        fx.brightness = geometry.clamp(fx.brightness, -1.0, 1.0)
        fx.contrast = geometry.clamp(fx.contrast, 0.0, 2.0)
        fx.saturation = geometry.clamp(fx.saturation, 0.0, 2.0)
        fx.hue = geometry.clamp(fx.hue, -1.0, 1.0)
        fx.chroma_similarity = geometry.clamp(fx.chroma_similarity, 0.0, 1.0)
        fx.chroma_smoothness = geometry.clamp(fx.chroma_smoothness, 0.0, 1.0)
        fx.chroma_spill = geometry.clamp(fx.chroma_spill, 0.0, 1.0)
        fx.red_gain = geometry.clamp(fx.red_gain, 0.0, 2.0)
        fx.green_gain = geometry.clamp(fx.green_gain, 0.0, 2.0)
        fx.blue_gain = geometry.clamp(fx.blue_gain, 0.0, 2.0)
        fx.filter_amount = geometry.clamp(fx.filter_amount, 0.0, 1.0)
        fx.filter2_amount = geometry.clamp(fx.filter2_amount, 0.0, 1.0)
        fx.filter3_amount = geometry.clamp(fx.filter3_amount, 0.0, 1.0)
        fx.filter4_amount = geometry.clamp(fx.filter4_amount, 0.0, 1.0)
        fx.frame_width = max(0, min(100, int(fx.frame_width)))
        effect = fx.color_effect.strip().lower()
        fx.color_effect = effect if effect in (
            "none", "sepia", "heat", "xray", "xpro", "yellowblue") else "none"
        return fx


@dataclass
class PlaylistItem:
    source: str
    duration: float = 4.0
    kind: str = "image"  # image | video


@dataclass
class PlaylistConfig:
    """The scene's rotating playlist state.

    This is deliberately separate from the reserved ``Layer.playlist`` field:
    the GUI currently rotates whole full-frame layers and needs to remember
    which layer ids belong to the rotation and where it stopped.
    """

    layer_ids: list[str] = field(default_factory=list)
    interval: float = 3.0
    loop: bool = True
    index: int = -1
    # Seconds an item stays when it differs from ``interval`` (layer id -> s).
    durations: dict[str, float] = field(default_factory=dict)
    shuffle: bool = False
    paused: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "PlaylistConfig":
        data = data if isinstance(data, dict) else {}
        ids = data.get("layer_ids", [])
        if not isinstance(ids, list):
            ids = []
        interval = _coerce(data.get("interval"), 3.0)
        raw_durations = data.get("durations")
        return cls(
            layer_ids=[value for value in ids if isinstance(value, str) and value],
            interval=geometry.clamp(interval, 0.1, 3600.0) if interval > 0 else 3.0,
            loop=_coerce(data.get("loop"), True),
            index=max(-1, _coerce(data.get("index"), -1)),
            durations={str(key): float(value)
                       for key, value in (raw_durations if isinstance(raw_durations, dict)
                                          else {}).items()
                       if isinstance(value, (int, float)) and not isinstance(value, bool)
                       and _finite(float(value)) and value > 0},
            shuffle=_coerce(data.get("shuffle"), False),
            paused=_coerce(data.get("paused"), False),
        )


@dataclass
class EditorConfig:
    """Per-project editing preferences that should survive a restart."""

    snap_enabled: bool = True
    snap_px: float = 6.0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "EditorConfig":
        editor = _coerce_fields(cls, data)
        editor.snap_px = geometry.clamp(
            editor.snap_px if _finite(editor.snap_px) else 6.0, 0.0, 48.0,
        )
        return editor


@dataclass
class MotionConfig:
    """Act when the canvas picture moves (see anycam.motion)."""

    enabled: bool = False
    sensitivity: float = 0.5         # 0..1
    hold_s: float = 1.0              # motion must last this long
    cooldown_s: float = 30.0         # then stay quiet for this long
    scene_id: str = ""               # switch to this scene ("" = do not switch)
    notify: bool = True              # a desktop notification

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "MotionConfig":
        motion = _coerce_fields(cls, data)
        motion.sensitivity = max(0.0, min(1.0, motion.sensitivity))
        motion.hold_s = max(0.0, min(60.0, motion.hold_s))
        motion.cooldown_s = max(0.0, min(3600.0, motion.cooldown_s))
        return motion


@dataclass
class Layer:
    id: str
    kind: str                        # camera|screen|image|video|network|text|logo|playlist
    name: str
    source: str = ""                 # device, path, uri or text
    box: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    crop: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    alpha: float = 1.0
    z: int = 0
    visible: bool = True
    effects: Effects = field(default_factory=Effects)
    # overlay/text styling
    font_size: float = 0.05          # normalised to canvas height
    color: str = "#ffffff"
    background: str = "#00000000"    # #RRGGBBAA badge colour
    style: str = "badge"             # badge | plain
    # Media fields reserved for per-layer playlists and volume (the GUI uses
    # separate layers and the engine mixes audio globally).  Kept for project
    # compatibility; not consumed by the compositor yet.
    playlist: list[PlaylistItem] = field(default_factory=list)
    volume: float = 1.0
    muted: bool = False
    loop: bool = True                # file video layers loop at EOS by default
    # Optional per-layer V4L2 capture request.  0 means "follow the layer box
    # and canvas rate"; non-zero values select the camera mode independently
    # of the compositor output size.
    camera_width: int = 0
    camera_height: int = 0
    camera_fps: int = 0
    # Reserved scene-decoration marker.  "backdrop" layers sit behind every
    # capture layer and are replaced (not stacked) by the Looks tab.
    role: str = ""
    # A locked layer cannot be moved, resized, cropped or deleted by accident
    # (it still plays, and every property can be changed from its panels).
    locked: bool = False
    # V4L2 control values to re-apply to a camera layer's device on start and
    # after a reconnect (brightness, zoom, focus ... - see camera_controls).
    camera_controls: dict[str, int] = field(default_factory=dict)
    # How the picture sits in its box: contain (letterbox), cover (fill and cut
    # the overflow) or stretch (fill, ignore the aspect).  Flips apply first,
    # then the clockwise quarter-turn ``rotation``; ``zoom`` > 1 magnifies about
    # ``pan`` (0..1 across the picture).  All of them are plain video stages.
    fit: str = "contain"
    flip_h: bool = False
    flip_v: bool = False
    rotation: int = 0
    zoom: float = 1.0
    pan: tuple[float, float] = (0.5, 0.5)
    # Optional CSS injected into ``web`` (browser) layers.
    custom_css: str = ""
    # Rich text & broadcast widget styling (backward-compatible defaults).
    font_family: str = ""
    font_bold: bool = True
    font_italic: bool = False
    text_align: str = "center"
    stroke_width: int = 0
    stroke_color: str = "#000000"
    shadow: bool = True
    widget_data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Layer":
        """Read one layer, defaulting any field that is missing or malformed.

        Only a layer that cannot be identified at all (no ``kind``) is refused;
        the caller drops it and reports why.
        """
        if not isinstance(data, dict):
            raise ValueError("layer entry is not an object")
        kind = data.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("layer has no kind")
        layer_id = _ident(data.get("id"), "layer")
        name = data.get("name")
        layer = cls(id=layer_id, kind=kind.strip(),
                    name=name if isinstance(name, str) and name else kind.strip())
        special = ("id", "kind", "name", "box", "crop", "effects", "playlist",
                   "camera_controls", "pan", "widget_data")
        for item in fields(cls):
            if item.name in special or item.name not in data:
                continue
            setattr(layer, item.name,
                    _coerce(data[item.name], getattr(layer, item.name)))
        if layer.kind == "network" and isinstance(layer.source, str):
            layer.source = credentials.reveal(layer.source)
        bx, by, bw, bh = _quad(data.get("box"), layer.box)
        layer.box = (
            geometry.clamp(bx, -2.0, 2.0),
            geometry.clamp(by, -2.0, 2.0),
            geometry.clamp(bw, 0.01, 4.0),
            geometry.clamp(bh, 0.01, 4.0),
        )
        cl, ct, cr, cb = (geometry.clamp(v, 0.0, 0.99) for v in _quad(data.get("crop"), layer.crop))
        if cl + cr >= 0.99:
            scale = 0.98 / (cl + cr)
            cl, cr = cl * scale, cr * scale
        if ct + cb >= 0.99:
            scale = 0.98 / (ct + cb)
            ct, cb = ct * scale, cb * scale
        layer.crop = (cl, ct, cr, cb)
        layer.alpha = geometry.clamp(layer.alpha, 0.0, 1.0)
        layer.volume = geometry.clamp(layer.volume, 0.0, 4.0)
        layer.font_size = geometry.clamp(layer.font_size, 0.005, 1.0)
        valid_styles = (
            "badge", "plain", "clean", "glass", "neon", "gradient",
            "ribbon", "outline", "caption",
        )
        layer.style = layer.style if layer.style in valid_styles else "badge"
        layer.text_align = layer.text_align if layer.text_align in ("left", "center", "right") else "center"
        layer.stroke_width = max(0, min(16, int(layer.stroke_width)))
        raw_wd = data.get("widget_data")
        if isinstance(raw_wd, dict):
            cleaned_wd: dict[str, Any] = {}
            for k, v in raw_wd.items():
                if not isinstance(k, str):
                    continue
                if isinstance(v, float) and not _finite(v):
                    continue
                cleaned_wd[k] = v
            layer.widget_data = cleaned_wd
        else:
            layer.widget_data = {}
        layer.camera_width = max(0, min(16384, int(layer.camera_width)))
        layer.camera_height = max(0, min(16384, int(layer.camera_height)))
        layer.camera_fps = max(0, min(MAX_FPS, int(layer.camera_fps)))
        layer.effects = Effects.from_dict(data.get("effects"))
        layer.fit = geometry.fit_mode(layer.fit)
        layer.rotation = geometry.rotation_degrees(layer.rotation)
        layer.zoom = geometry.clamp(layer.zoom, 1.0, geometry.MAX_ZOOM)
        pan = data.get("pan")
        if isinstance(pan, (list, tuple)) and len(pan) == 2:
            try:
                numbers = (float(pan[0]), float(pan[1]))
            except (TypeError, ValueError):
                numbers = None
            if numbers and all(_finite(value) for value in numbers):
                layer.pan = (geometry.clamp(numbers[0]), geometry.clamp(numbers[1]))
        controls = data.get("camera_controls")
        if isinstance(controls, dict):
            layer.camera_controls = {
                str(key): int(value) for key, value in controls.items()
                if isinstance(value, (int, float)) and not isinstance(value, bool)
                and _finite(float(value))}
        items = data.get("playlist")
        for entry in items if isinstance(items, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("source"), str):
                dur = _coerce(entry.get("duration"), 4.0)
                item_kind = _coerce(entry.get("kind"), "image")
                layer.playlist.append(PlaylistItem(
                    source=entry["source"],
                    duration=geometry.clamp(dur, 0.1, 3600.0) if dur > 0 else 4.0,
                    kind=item_kind if item_kind in ("image", "video") else "image"))
        if layer.kind == "network" and "@" in layer.name:
            # Older builds named a network layer after the URL or its netloc
            # (camera password included). Only strip credentials when the name
            # looks like a URL or matches the source URL/netloc, not human names
            # such as "Cam @ Studio".
            source_netloc = ""
            if layer.source:
                try:
                    source_netloc = urlsplit(layer.source).netloc
                except ValueError:
                    source_netloc = ""
            if ("://" in layer.name
                    or layer.name == layer.source
                    or (source_netloc and layer.name == source_netloc)
                    or re.fullmatch(r"[^\s@:/]+:[^\s@]*@[^\s@]+", layer.name)):
                stripped = layer.name.rpartition("@")[2]
                if stripped:
                    layer.name = stripped
        return layer

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["box"] = list(self.box)
        d["crop"] = list(self.crop)
        d["pan"] = list(self.pan)
        return d


@dataclass
class Scene:
    id: str
    name: str
    layers: list[Layer] = field(default_factory=list)
    # How this scene arrives when it is switched to (see engine.transitions).
    transition: str = "cut"
    transition_ms: int = 500
    playlist: PlaylistConfig = field(default_factory=PlaylistConfig)
    # Layout template that last arranged this preset; "" means the boxes
    # were placed by hand.  Stored so switching presets restores the picker.
    layout: str = ""
    # Normalised (x, y, w, h) rectangles blurred over the composited picture
    # (post-compositor whiteboard privacy blur).
    blur_regions: list[tuple[float, float, float, float]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any],
                  warnings: list[str] | None = None) -> "Scene":
        if not isinstance(data, dict):
            raise ValueError("scene entry is not an object")
        name = _coerce(data.get("name"), "Scene") or "Scene"
        layers: list[Layer] = []
        seen: set[str] = set()
        raw = data.get("layers")
        for index, entry in enumerate(raw if isinstance(raw, list) else []):
            try:
                layer = Layer.from_dict(entry)
            except (ValueError, TypeError) as exc:
                if warnings is not None:
                    warnings.append(
                        f"scene \"{name}\": skipped layer {index + 1} ({exc})")
                continue
            if layer.id in seen:
                # Duplicate ids make every lookup by id pick the wrong layer.
                layer.id = new_id("layer")
                if warnings is not None:
                    warnings.append(
                        f"scene \"{name}\": layer {index + 1} repeated an id; "
                        "it was given a new one")
            seen.add(layer.id)
            layers.append(layer)
        raw_blurs = data.get("blur_regions")
        blur_regions: list[tuple[float, float, float, float]] = []
        if isinstance(raw_blurs, list):
            for entry in raw_blurs:
                quad = _quad(entry, (-1.0, -1.0, 0.0, 0.0))
                if quad[0] >= 0.0 and quad[2] > 0.0 and quad[3] > 0.0:
                    x = geometry.clamp(quad[0], 0.0, 1.0)
                    y = geometry.clamp(quad[1], 0.0, 1.0)
                    w = geometry.clamp(quad[2], 0.0, 1.0 - x)
                    h = geometry.clamp(quad[3], 0.0, 1.0 - y)
                    if w > 0.002 and h > 0.002:
                        blur_regions.append((x, y, w, h))
        return cls(
            id=_ident(data.get("id"), "scene"),
            name=name,
            layers=layers,
            transition=_coerce(data.get("transition"), "cut"),
            transition_ms=max(100, min(5000, _coerce(data.get("transition_ms"), 500))),
            playlist=PlaylistConfig.from_dict(data.get("playlist")),
            layout=_coerce(data.get("layout"), ""),
            blur_regions=blur_regions,
        )

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name,
                "layers": [l.to_dict() for l in self.layers],
                "transition": self.transition,
                "transition_ms": self.transition_ms,
                "playlist": asdict(self.playlist),
                "layout": self.layout,
                "blur_regions": [list(r) for r in self.blur_regions]}

    def add_layer(self, layer: Layer) -> Layer:
        # An explicit positive z wins; 0 means "put it on top".
        if layer.z <= 0:
            layer.z = max([l.z for l in self.layers], default=0) + 1
        self.layers.append(layer)
        return layer

    def layer(self, layer_id: str) -> Layer | None:
        return next((l for l in self.layers if l.id == layer_id), None)

    def remove_layer(self, layer_id: str) -> None:
        self.layers = [l for l in self.layers if l.id != layer_id]

    def ordered(self) -> list[Layer]:
        return sorted((l for l in self.layers if l.visible), key=lambda l: l.z)


@dataclass
class VoiceChangerConfig:
    """Real-time microphone Voice Changer settings (reusable for Karaoke vocals)."""

    enabled: bool = False
    preset: str = "off"
    pitch_semitones: float = 0.0     # -12.0 .. +12.0
    robot_depth: float = 0.0         # 0.0 .. 1.0
    robot_hz: float = 65.0           # 20.0 .. 180.0
    chorus_depth: float = 0.0        # 0.0 .. 1.0
    flanger_depth: float = 0.0       # 0.0 .. 1.0
    radio_amount: float = 0.0        # 0.0 .. 1.0
    bitcrush: float = 0.0            # 0.0 .. 1.0
    tone: float = 0.0                # -1.0 (dark/underwater) .. +1.0 (bright/air)
    alien_lfo: float = 0.0           # 0.0 .. 1.0
    echo_intensity: float = 0.0      # 0.0 .. 0.95
    echo_delay_ms: int = 180         # 20 .. 600
    echo_feedback: float = 0.25      # 0.0 .. 0.78
    reverb_level: float = 0.0        # 0.0 .. 1.0
    reverb_room: float = 0.55        # 0.1 .. 0.98
    mix: float = 1.0                 # 0.0 .. 1.0
    hear_self: bool = False          # Live low-latency headphone monitor of transformed voice only

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "VoiceChangerConfig":
        cfg = _coerce_fields(cls, data)
        cfg.enabled = bool(cfg.enabled)
        cfg.preset = (cfg.preset or "off").strip().lower()[:32] or "off"
        cfg.pitch_semitones = geometry.clamp(cfg.pitch_semitones, -12.0, 12.0)
        cfg.robot_depth = geometry.clamp(cfg.robot_depth, 0.0, 1.0)
        cfg.robot_hz = geometry.clamp(cfg.robot_hz, 20.0, 180.0)
        cfg.chorus_depth = geometry.clamp(cfg.chorus_depth, 0.0, 1.0)
        cfg.flanger_depth = geometry.clamp(cfg.flanger_depth, 0.0, 1.0)
        cfg.radio_amount = geometry.clamp(cfg.radio_amount, 0.0, 1.0)
        cfg.bitcrush = geometry.clamp(cfg.bitcrush, 0.0, 1.0)
        cfg.tone = geometry.clamp(cfg.tone, -1.0, 1.0)
        cfg.alien_lfo = geometry.clamp(cfg.alien_lfo, 0.0, 1.0)
        cfg.echo_intensity = geometry.clamp(cfg.echo_intensity, 0.0, 0.95)
        cfg.echo_delay_ms = max(20, min(600, int(cfg.echo_delay_ms)))
        cfg.echo_feedback = geometry.clamp(cfg.echo_feedback, 0.0, 0.78)
        cfg.reverb_level = geometry.clamp(cfg.reverb_level, 0.0, 1.0)
        cfg.reverb_room = geometry.clamp(cfg.reverb_room, 0.1, 0.98)
        cfg.mix = geometry.clamp(cfg.mix, 0.0, 1.0)
        cfg.hear_self = bool(cfg.hear_self)
        return cfg


@dataclass
class AudioConfig:
    mic_device: str = ""
    mic_gain_db: float = 0.0
    mic_muted: bool = False
    # Off unless the user asks for the microphone.  A media bed used to drag
    # the microphone into the graph even when the box was unchecked.
    mic_enabled: bool = False
    # Voice processing on the microphone (webrtcdsp): stationary-noise
    # suppression ("off", "low", "moderate", "high", "very-high") and
    # automatic gain.  Measured on pink noise: -6/-12/-18/-21 dB.
    mic_denoise: str = "moderate"
    mic_auto_gain: bool = False
    mic_echo_cancel: bool = False
    mic_neural_denoise: bool = False
    media_file: str = ""
    media_loop: bool = True      # a single media file restarts; a playlist wraps round
    media_repeat: str = ""       # "" (use media_loop) | "all" | "one" | "off"
    media_gain_db: float = 0.0
    media_muted: bool = False
    media_monitor: bool = False  # hear background music locally without monitoring mic
    # Extra audio files played after ``media_file`` in order (or shuffled).
    media_playlist: list[str] = field(default_factory=list)
    media_shuffle: bool = False
    # Gate/compressor ("off", "gate", "compressor", "broadcast") and equaliser
    # ("flat", "voice", "warm", "bright", "bass-cut") on the microphone.
    mic_dynamics: str = "off"
    mic_eq: str = "flat"
    # Per-source sync offsets: audio held back by this many milliseconds, so a
    # microphone that runs ahead of a slow capture card lines up with it.
    mic_delay_ms: int = 0
    desktop_delay_ms: int = 0
    media_delay_ms: int = 0
    # Audio output: a monitor so the streamer hears the mix, a virtual
    # microphone (other apps record it), and an opt-in virtual speaker (route
    # specific apps to stream without leaking Discord/pings or causing loops).
    monitor_device: str = ""
    virtual_mic: bool = False
    virtual_mic_route: str = "no_desktop"  # "no_desktop" | "voice" | "master"
    virtual_mic_name: str = ""             # "" -> "AnyCam Microphone"
    virtual_mic_channels: int = 2          # 2 (stereo) | 1 (mono)
    virtual_speaker: bool = False
    virtual_speaker_name: str = ""         # "" -> "AnyCam Virtual Speaker"
    virtual_speaker_hear_locally: bool = True
    virtual_speaker_output_device: str = ""  # "" -> default hardware speakers
    # Desktop audio: a PipeWire/PulseAudio monitor source ("what you hear").
    desktop_device: str = ""
    desktop_gain_db: float = 0.0
    desktop_muted: bool = False
    # Real-time microphone Voice Changer (pitch, robot, chorus, radio, echo, reverb).
    voice_changer: VoiceChangerConfig = field(default_factory=VoiceChangerConfig)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AudioConfig":
        audio = _coerce_fields(cls, data, skip=("media_playlist", "voice_changer"))
        audio.voice_changer = VoiceChangerConfig.from_dict(
            data.get("voice_changer") if isinstance(data, dict) else None
        )
        raw = data.get("media_playlist") if isinstance(data, dict) else None
        audio.media_playlist = [item for item in raw if isinstance(item, str) and item] \
            if isinstance(raw, list) else []
        denoise = audio.mic_denoise.strip().lower()
        audio.mic_denoise = denoise if denoise in (
            "off", "low", "moderate", "high", "very-high") else "moderate"
        audio.mic_dynamics = audio.mic_dynamics.strip().lower() \
            if audio.mic_dynamics.strip().lower() in ("off", "gate", "compressor", "broadcast") \
            else "off"
        audio.mic_eq = audio.mic_eq.strip().lower() \
            if audio.mic_eq.strip().lower() in ("flat", "voice", "warm", "bright", "bass-cut") \
            else "flat"
        rep = audio.media_repeat.strip().lower()
        audio.media_repeat = rep if rep in ("", "all", "one", "off") else ""
        route = audio.virtual_mic_route.strip().lower()
        audio.virtual_mic_route = route if route in ("no_desktop", "voice", "master") else "no_desktop"
        audio.virtual_mic_name = audio.virtual_mic_name.strip()[:48]
        audio.virtual_mic_channels = 1 if int(audio.virtual_mic_channels) == 1 else 2
        audio.virtual_speaker_name = audio.virtual_speaker_name.strip()[:48]
        audio.virtual_speaker_output_device = audio.virtual_speaker_output_device.strip()
        for gain in ("mic_gain_db", "media_gain_db", "desktop_gain_db"):
            setattr(audio, gain, geometry.clamp(getattr(audio, gain), -60.0, 24.0))
        for name in ("mic_delay_ms", "desktop_delay_ms", "media_delay_ms"):
            setattr(audio, name, max(0, min(2000, int(getattr(audio, name)))))
        return audio


_VALID_ENCODERS = frozenset({
    "auto", "nvenc", "nvenc_h264", "nvenc_h265", "nvenc_hevc", "nvenc_av1",
    "h264", "h265", "hevc", "av1", "nvh265", "nvav1", "hevc_nvenc", "av1_nvenc",
    "vaapi", "va", "vaapi_h264", "va_h264", "vaapi_h265", "va_h265",
    "vaapi_hevc", "vaapi_av1", "va_av1", "cpu", "x264", "software",
})
_VALID_SCREEN_FLIPS = frozenset({
    "automatic", "none", "clockwise", "rotate-180", "counterclockwise",
    "horizontal-flip", "vertical-flip", "upper-left-diagonal", "upper-right-diagonal",
})


@dataclass
class StreamTarget:
    """One streaming platform destination with its own toggle and credentials."""

    platform: str = "custom"
    enabled: bool = False
    server_url: str = ""
    stream_key: str = ""
    label: str = ""

    def publish_url(self) -> str:
        from . import streaming

        return streaming.build_target_url(self.platform, self.server_url, self.stream_key)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "StreamTarget":
        if not isinstance(data, dict):
            return cls()
        platform = str(data.get("platform") or "custom").strip().lower()
        enabled = bool(data.get("enabled", False))
        server_url = credentials.reveal(str(data.get("server_url") or "").strip())
        stream_key = credentials.reveal(str(data.get("stream_key") or "").strip())
        label = str(data.get("label") or "").strip()[:60]
        return cls(
            platform=platform,
            enabled=enabled,
            server_url=server_url,
            stream_key=stream_key,
            label=label,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "enabled": bool(self.enabled),
            "server_url": self.server_url,
            "stream_key": self.stream_key,
            "label": self.label,
        }


@dataclass
class OutputConfig:
    canvas_w: int = 1920
    canvas_h: int = 1080
    fps: int = 60
    vcam_device: str = "/dev/video10"
    # Additional loopback devices fed alongside ``vcam_device`` (multi-vcam).
    vcam_extra_devices: list[str] = field(default_factory=list)
    # Number of PipeWire camera nodes to publish when PipeWire backend is active (1..4).
    vcam_pipewire_count: int = 1
    # Where the virtual camera is published: "v4l2" (the loopback device,
    # which every app can open), "pipewire" (a PipeWire camera node: no
    # driver or root, but only apps with PipeWire camera support list it) or
    # "both".
    vcam_backend: str = "v4l2"
    # Whether the held virtual camera follows the canvas when the app starts.
    # The Virtual camera button writes it, so "off" survives a restart.
    vcam_enabled: bool = True
    # Portal screen captures: automatic follows the compositor's orientation
    # tag.  rotate-180 / vertical-flip / none are explicit corrections for a
    # share that is wrong.
    screen_flip: str = "automatic"
    # Empty means "follow the XDG video directory".  The field used to be
    # ignored: recordings always went to ~/Videos/AnyCam regardless.
    record_dir: str = ""
    rtmp_url: str = ""
    # Optional per-output resolution and FPS overrides (0 = follow canvas).
    record_w: int = 0
    record_h: int = 0
    record_fps: int = 0
    stream_w: int = 0
    stream_h: int = 0
    stream_fps: int = 0
    vcam_w: int = 0
    vcam_h: int = 0
    vcam_fps: int = 0
    # Optional NDI output name (requires gst-plugin-ndi / ndisink when non-empty).
    ndi_name: str = ""
    # Wake the capture engine only while an external app consumes the virtual camera.
    vcam_on_demand: bool = False
    # Optional read-only LAN MJPEG viewer (/watch) on the local HTTPS server (off by default).
    lan_watch_enabled: bool = False
    # Video bitrate in kbit/s for recordings and for the stream; 0 follows the
    # codec and canvas size.  The disk guard stops a recording when the folder
    # has less than ``record_min_free_mb`` MiB left (0 turns the guard off).
    record_bitrate_kbps: int = 0
    stream_bitrate_kbps: int = 0
    record_min_free_mb: int = 500
    # Let a paired phone switch scenes, mute and record from its browser (/remote).
    phone_control: bool = False
    # More destinations that receive the same encode as ``rtmp_url``.
    rtmp_extra_urls: list[str] = field(default_factory=list)
    # Structured per-platform multistream destinations (YouTube, Twitch, TikTok, etc.).
    stream_targets: list[StreamTarget] = field(default_factory=list)
    # H.264 encoder for recordings: auto prefers NVENC when a working NVIDIA
    # driver/plugin is present, nvenc forces it, and cpu forces x264.
    encoder: str = "auto"
    # Where the AI effects' ONNX models run: "cpu" (default) or "gpu" (CUDA,
    # only when onnxruntime has the CUDA provider).  ANYCAM_EFFECTS_DEVICE
    # overrides it.
    effects_device: str = "cpu"
    # Run the AI effects (and effect packs) in a separate process, so a crash
    # in a model never reaches the canvas, the recording or the stream.
    # Off by default: measured 21-27 ms/frame through the worker vs 0-5 ms
    # in-process at 1080p (audit item 7); packs still always isolate.
    effects_isolated: bool = False
    # Person cut-out model: "mediapipe" (bundled) or "rvm" (Robust Video
    # Matting, used once downloaded from Settings).
    segmentation_model: str = "mediapipe"
    # Where layers are mixed: "auto" (GPU glvideomixer when a test frame
    # passes, else CPU) or "cpu" (the compositor element).  ANYCAM_CANVAS
    # overrides it.
    canvas_backend: str = "auto"

    def target_for(self, platform: str) -> StreamTarget:
        """Return (or create and append) the :class:`StreamTarget` for ``platform``."""
        pid = (platform or "custom").strip().lower()
        for target in self.stream_targets:
            if target.platform == pid:
                return target
        created = StreamTarget(platform=pid)
        self.stream_targets.append(created)
        return created

    def active_stream_urls(self) -> list[str]:
        """Deduplicated publish URLs for all enabled platforms (or legacy fallback)."""
        urls: list[str] = []
        for target in self.stream_targets:
            if not target.enabled:
                continue
            url = target.publish_url()
            if url and url not in urls:
                urls.append(url)
        if urls:
            return urls
        if self.stream_targets and any(t.publish_url() for t in self.stream_targets):
            # Targets exist and at least one is configured, but all are explicitly toggled off.
            return []
        legacy: list[str] = []
        if self.rtmp_url and self.rtmp_url.strip():
            legacy.append(self.rtmp_url.strip())
        for extra in self.rtmp_extra_urls:
            clean = (extra or "").strip()
            if clean and clean not in legacy:
                legacy.append(clean)
        return legacy

    def sync_legacy_stream_urls(self) -> None:
        """Keep ``rtmp_url`` and ``rtmp_extra_urls`` aligned with enabled ``stream_targets``."""
        active = self.active_stream_urls()
        if active:
            self.rtmp_url = active[0]
            self.rtmp_extra_urls = active[1:]
        elif any(t.publish_url() for t in self.stream_targets):
            # Preserve first configured target URL in rtmp_url only if none are enabled?
            # Leave rtmp_url empty when every platform toggle is explicitly OFF.
            self.rtmp_url = ""
            self.rtmp_extra_urls = []

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None,
                  warnings: list[str] | None = None) -> "OutputConfig":
        output = _coerce_fields(
            cls, data, skip=("rtmp_extra_urls", "vcam_extra_devices", "stream_targets"))
        raw = data.get("rtmp_extra_urls") if isinstance(data, dict) else None
        output.rtmp_extra_urls = ([credentials.reveal(url.strip()) for url in raw
                                   if isinstance(url, str) and url.strip()]
                                  if isinstance(raw, list) else [])
        raw_vcams = data.get("vcam_extra_devices") if isinstance(data, dict) else None
        output.vcam_extra_devices = ([dev.strip() for dev in raw_vcams
                                      if isinstance(dev, str) and dev.strip()]
                                     if isinstance(raw_vcams, list) else [])
        output.vcam_pipewire_count = max(1, min(4, int(output.vcam_pipewire_count)))
        output.rtmp_url = credentials.reveal(output.rtmp_url)
        raw_targets = data.get("stream_targets") if isinstance(data, dict) else None
        if isinstance(raw_targets, list):
            seen_platforms: set[str] = set()
            targets: list[StreamTarget] = []
            for item in raw_targets:
                target = StreamTarget.from_dict(item)
                if target.platform in seen_platforms:
                    continue
                seen_platforms.add(target.platform)
                targets.append(target)
            output.stream_targets = targets
        else:
            output.stream_targets = []
        if not output.stream_targets and (output.rtmp_url or output.rtmp_extra_urls):
            from . import streaming

            seen_p: set[str] = set()
            for legacy_url in [output.rtmp_url, *output.rtmp_extra_urls]:
                clean = (legacy_url or "").strip()
                if not clean:
                    continue
                pid, server, key = streaming.split_target_url(clean)
                if pid in seen_p:
                    continue
                seen_p.add(pid)
                output.stream_targets.append(
                    StreamTarget(platform=pid, enabled=True, server_url=server, stream_key=key)
                )
        defaults = cls()
        for name in ("record_bitrate_kbps", "stream_bitrate_kbps"):
            value = getattr(output, name)
            setattr(output, name, 0 if value <= 0 else max(500, min(200_000, value)))
        for name in ("record_w", "stream_w", "vcam_w"):
            val = int(getattr(output, name, 0) or 0)
            setattr(output, name, 0 if val < 2 else min(MAX_CANVAS[0], val) // 2 * 2)
        for name in ("record_h", "stream_h", "vcam_h"):
            val = int(getattr(output, name, 0) or 0)
            setattr(output, name, 0 if val < 2 else min(MAX_CANVAS[1], val) // 2 * 2)
        for name in ("record_fps", "stream_fps", "vcam_fps"):
            val = int(getattr(output, name, 0) or 0)
            setattr(output, name, 0 if val < 1 else min(MAX_FPS, val))
        output.ndi_name = str(output.ndi_name or "").strip()[:80]
        output.record_min_free_mb = max(0, min(1_000_000, output.record_min_free_mb))
        # A canvas or rate the encoder cannot use would only fail later.
        if output.canvas_w < 2 or output.canvas_h < 2:
            if warnings is not None:
                warnings.append(
                    f"canvas {output.canvas_w}x{output.canvas_h} reset to "
                    f"{defaults.canvas_w}x{defaults.canvas_h}")
            output.canvas_w, output.canvas_h = defaults.canvas_w, defaults.canvas_h
        if output.fps < 1:
            if warnings is not None:
                warnings.append(f"frame rate {output.fps} reset to {defaults.fps}")
            output.fps = defaults.fps
        if output.vcam_backend not in ("v4l2", "pipewire", "both"):
            output.vcam_backend = defaults.vcam_backend
        if output.canvas_backend not in ("auto", "cpu"):
            output.canvas_backend = defaults.canvas_backend
        enc = output.encoder.strip().lower()
        output.encoder = enc if enc in _VALID_ENCODERS else defaults.encoder
        dev = output.effects_device.strip().lower()
        output.effects_device = dev if dev in ("cpu", "gpu") else defaults.effects_device
        seg = output.segmentation_model.strip().lower()
        output.segmentation_model = seg if seg in ("mediapipe", "rvm") else defaults.segmentation_model
        flip = output.screen_flip.strip().lower()
        output.screen_flip = flip if flip in _VALID_SCREEN_FLIPS else defaults.screen_flip
        return output


# Largest canvas and rate the window offers; a hand-edited file may hold more.
MAX_CANVAS = (7680, 4320)
MAX_FPS = 240


def normalize_output(output: "OutputConfig", warnings: list[str] | None = None) -> None:
    """Make the canvas something the encoder can run, saying what changed.

    H.264 4:2:0 needs even sizes (the engine refuses odd ones on every start,
    and the project is saved, so it would refuse on every launch), and an
    absurd size or rate would only exhaust memory.
    """
    width = min(max(2, output.canvas_w), MAX_CANVAS[0]) // 2 * 2
    height = min(max(2, output.canvas_h), MAX_CANVAS[1]) // 2 * 2
    fps = min(max(1, output.fps), MAX_FPS)
    if (width, height, fps) != (output.canvas_w, output.canvas_h, output.fps):
        if warnings is not None:
            warnings.append(
                f"canvas {output.canvas_w}x{output.canvas_h}@{output.fps} "
                f"changed to {width}x{height}@{fps}")
        output.canvas_w, output.canvas_h, output.fps = width, height, fps


@dataclass
class GuestConfig:
    """Remote Guests (browser-based two-way WebRTC) settings."""

    port: int = 8444
    public_url: str = ""
    stun_url: str = (
        "stun:stun.l.google.com:19302, "
        "stun:stun1.l.google.com:19302, "
        "stun:stun.cloudflare.com:3478"
    )
    turn_url: str = ""
    turn_username: str = ""
    turn_credential: str = ""
    ice_transport_policy: str = "all"   # "all" | "relay"
    invite_ttl_minutes: int = 60
    max_guests: int = 4
    return_video: str = "camera"        # "camera" | "canvas" | "off"
    return_audio: bool = True
    panel_audio: bool = True            # True -> N-1 mix-minus (guests hear each other + host)
    auto_add_layer: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "GuestConfig":
        cfg = _coerce_fields(cls, data)
        cfg.port = 0 if cfg.port == 0 else max(1024, min(65535, int(cfg.port)))
        cfg.public_url = str(cfg.public_url or "").strip().rstrip("/")[:256]
        cfg.stun_url = str(cfg.stun_url or "").strip()[:512]
        cfg.turn_url = str(cfg.turn_url or "").strip()[:512]
        cfg.turn_username = str(cfg.turn_username or "").strip()[:128]
        cfg.turn_credential = credentials.reveal(str(cfg.turn_credential or ""))
        pol = str(cfg.ice_transport_policy or "all").strip().lower()
        cfg.ice_transport_policy = pol if pol in ("all", "relay") else "all"
        cfg.invite_ttl_minutes = max(1, min(1440, int(cfg.invite_ttl_minutes)))
        cfg.max_guests = max(1, min(8, int(cfg.max_guests)))
        rv = str(cfg.return_video or "camera").strip().lower()
        cfg.return_video = rv if rv in ("camera", "canvas", "off") else "camera"
        cfg.return_audio = bool(cfg.return_audio)
        cfg.panel_audio = bool(cfg.panel_audio)
        cfg.auto_add_layer = bool(cfg.auto_add_layer)
        return cfg


_SOUNDBOARD_CATEGORIES = ("Hype", "Comedy", "Game", "Alerts", "SFX", "Custom")
_SOUNDBOARD_SOUND_KINDS = ("builtin", "file", "none")
_SOUNDBOARD_REACTION_KINDS = (
    "none",
    "preset",
    "emoji-burst",
    "emoji-rain",
    "emoji-radial",
    "callout-badge",
    "stamp-slam",
    "shockwave-ring",
    "screen-flash",
)


@dataclass
class SoundboardPad:
    """One triggerable soundboard pad paired with an optional visual reaction."""

    id: str
    name: str
    category: str = "Hype"          # Hype | Comedy | Alerts | SFX | Custom
    icon: str = "🔊"
    color: str = "#5eead0"
    sound_kind: str = "builtin"     # builtin | file | none
    sound_source: str = "airhorn"   # built-in synth key or local audio path
    volume: float = 1.0             # 0.0 .. 2.0
    reaction_kind: str = "none"     # none | preset | emoji-burst | callout-badge | screen-flash
    reaction_preset: str = ""       # particles.PRESETS key when reaction_kind == "preset"
    reaction_emoji: str = ""        # emoji(s) for burst / badge / accent pop
    reaction_text: str = ""         # optional callout banner text
    reaction_duration: float = 2.5  # 0.4 .. 8.0 s
    reaction_flash: bool = False    # optional subtle edge/screen flash accent

    @classmethod
    def from_dict(cls, data: Any) -> "SoundboardPad":
        if not isinstance(data, dict):
            raise ValueError("soundboard pad entry is not an object")
        pad_id = _ident(data.get("id"), "pad")
        raw_name = data.get("name")
        name = raw_name.strip()[:48] if isinstance(raw_name, str) and raw_name.strip() else "Pad"
        pad = cls(id=pad_id, name=name)
        for item in fields(cls):
            if item.name in ("id", "name") or item.name not in data:
                continue
            setattr(pad, item.name, _coerce(data[item.name], getattr(pad, item.name)))
        if pad.category not in _SOUNDBOARD_CATEGORIES:
            pad.category = "Custom"
        pad.icon = (pad.icon or "🔊").strip()[:8] or "🔊"
        color = (pad.color or "#5eead0").strip()
        pad.color = color if re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", color) else "#5eead0"
        sk = pad.sound_kind.strip().lower()
        pad.sound_kind = sk if sk in _SOUNDBOARD_SOUND_KINDS else "builtin"
        pad.sound_source = pad.sound_source.strip()
        pad.volume = geometry.clamp(pad.volume, 0.0, 2.0)
        rk = pad.reaction_kind.strip().lower()
        pad.reaction_kind = rk if rk in _SOUNDBOARD_REACTION_KINDS else "none"
        pad.reaction_preset = pad.reaction_preset.strip()[:64]
        pad.reaction_emoji = pad.reaction_emoji.strip()[:24]
        pad.reaction_text = pad.reaction_text.strip()[:48]
        pad.reaction_duration = geometry.clamp(pad.reaction_duration, 0.4, 8.0)
        pad.reaction_flash = bool(pad.reaction_flash)
        return pad

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def default_soundboard_pads() -> list[SoundboardPad]:
    """Return the 24 built-in studio soundboard pads with matched realistic SFX & visual reactions."""
    return [
        # ---- Hype (6) ------------------------------------------------------
        SoundboardPad(
            id="sb_airhorn", name="Airhorn", category="Hype", icon="🎺", color="#f97316",
            sound_kind="builtin", sound_source="airhorn", volume=0.95,
            reaction_kind="shockwave-ring", reaction_emoji="🎺", reaction_duration=2.4, reaction_flash=True,
        ),
        SoundboardPad(
            id="sb_applause", name="Applause", category="Hype", icon="👏", color="#22c55e",
            sound_kind="builtin", sound_source="applause", volume=1.0,
            reaction_kind="preset", reaction_preset="confetti-cannon",
            reaction_emoji="👏", reaction_duration=3.2,
        ),
        SoundboardPad(
            id="sb_crowd_cheer", name="Crowd Cheer", category="Hype", icon="🙌", color="#10b981",
            sound_kind="builtin", sound_source="crowd_cheer", volume=1.0,
            reaction_kind="preset", reaction_preset="party-streamers",
            reaction_emoji="🙌 🔥", reaction_text="HYPE!", reaction_duration=3.2,
        ),
        SoundboardPad(
            id="sb_victory", name="Victory", category="Hype", icon="🏆", color="#eab308",
            sound_kind="builtin", sound_source="victory", volume=1.0,
            reaction_kind="preset", reaction_preset="fireworks",
            reaction_emoji="🏆", reaction_text="VICTORY!", reaction_duration=3.5,
        ),
        SoundboardPad(
            id="sb_drumroll", name="Drumroll", category="Hype", icon="🥁", color="#f59e0b",
            sound_kind="builtin", sound_source="drumroll", volume=1.0,
            reaction_kind="preset", reaction_preset="stage-spotlights",
            reaction_emoji="🥁", reaction_text="DRUMROLL...", reaction_duration=2.7,
        ),
        SoundboardPad(
            id="sb_cash_register", name="Cha-Ching!", category="Hype", icon="💸", color="#16a34a",
            sound_kind="builtin", sound_source="cash_register", volume=1.0,
            reaction_kind="preset", reaction_preset="money",
            reaction_emoji="💸 💰", reaction_text="CHA-CHING!", reaction_duration=2.8,
        ),
        # ---- Comedy (7) ----------------------------------------------------
        SoundboardPad(
            id="sb_rimshot", name="Ba-Dum-Tss", category="Comedy", icon="🥁", color="#38bdf8",
            sound_kind="builtin", sound_source="rimshot", volume=1.0,
            reaction_kind="preset", reaction_preset="spotlight-flash",
            reaction_emoji="🥁", reaction_text="BA-DUM-TSS!", reaction_duration=2.2,
        ),
        SoundboardPad(
            id="sb_sad_trombone", name="Sad Trombone", category="Comedy", icon="😢", color="#6366f1",
            sound_kind="builtin", sound_source="sad_trombone", volume=1.0,
            reaction_kind="emoji-rain", reaction_emoji="😢 🎺", reaction_duration=3.0,
        ),
        SoundboardPad(
            id="sb_crickets", name="Crickets", category="Comedy", icon="🦗", color="#84cc16",
            sound_kind="builtin", sound_source="crickets", volume=1.0,
            reaction_kind="callout-badge", reaction_emoji="🦗", reaction_text="*CRICKETS*",
            reaction_duration=2.8,
        ),
        SoundboardPad(
            id="sb_boing", name="Boing", category="Comedy", icon="🌀", color="#06b6d4",
            sound_kind="builtin", sound_source="boing", volume=1.0,
            reaction_kind="emoji-radial", reaction_emoji="🌀 😂", reaction_text="BOING!",
            reaction_duration=2.0,
        ),
        SoundboardPad(
            id="sb_vine_boom", name="Vine Boom", category="Comedy", icon="💥", color="#ef4444",
            sound_kind="builtin", sound_source="vine_boom", volume=1.1,
            reaction_kind="shockwave-ring", reaction_emoji="💥", reaction_duration=1.8, reaction_flash=True,
        ),
        SoundboardPad(
            id="sb_laugh_pop", name="Pop Cascade", category="Comedy", icon="😂", color="#f59e0b",
            sound_kind="builtin", sound_source="laugh_pop", volume=1.0,
            reaction_kind="emoji-burst", reaction_emoji="😂 🤣", reaction_duration=2.6,
        ),
        SoundboardPad(
            id="sb_record_scratch", name="Record Scratch", category="Comedy", icon="💿", color="#ec4899",
            sound_kind="builtin", sound_source="record_scratch", volume=1.0,
            reaction_kind="stamp-slam", reaction_emoji="💿", reaction_text="HOLD UP!",
            reaction_duration=1.8, reaction_flash=True,
        ),
        # ---- Game (5) ------------------------------------------------------
        SoundboardPad(
            id="sb_buzzer", name="Wrong Buzzer", category="Game", icon="❌", color="#dc2626",
            sound_kind="builtin", sound_source="buzzer", volume=1.0,
            reaction_kind="stamp-slam", reaction_emoji="❌", reaction_text="WRONG!",
            reaction_duration=1.8, reaction_flash=True,
        ),
        SoundboardPad(
            id="sb_correct_chime", name="Correct!", category="Game", icon="✅", color="#22c55e",
            sound_kind="builtin", sound_source="correct_chime", volume=1.0,
            reaction_kind="callout-badge", reaction_emoji="✅ ✨", reaction_text="CORRECT!",
            reaction_duration=2.2, reaction_flash=True,
        ),
        SoundboardPad(
            id="sb_countdown_tick", name="3-2-1 Go!", category="Game", icon="⏱️", color="#3b82f6",
            sound_kind="builtin", sound_source="countdown_tick", volume=1.0,
            reaction_kind="callout-badge", reaction_emoji="⏱️", reaction_text="3 · 2 · 1 · GO!",
            reaction_duration=2.9,
        ),
        SoundboardPad(
            id="sb_level_up", name="Level Up", category="Game", icon="⭐", color="#a855f7",
            sound_kind="builtin", sound_source="level_up", volume=1.0,
            reaction_kind="preset", reaction_preset="party-streamers",
            reaction_emoji="⭐", reaction_text="LEVEL UP!", reaction_duration=2.5,
        ),
        SoundboardPad(
            id="sb_power_up", name="Power Up", category="Game", icon="⚡", color="#8b5cf6",
            sound_kind="builtin", sound_source="power_up", volume=1.0,
            reaction_kind="preset", reaction_preset="neon-pulse-rings",
            reaction_emoji="⚡ 🔥", reaction_text="POWER UP!", reaction_duration=2.4, reaction_flash=True,
        ),
        # ---- Alerts (3) ----------------------------------------------------
        SoundboardPad(
            id="sb_studio_ding", name="Studio Ding", category="Alerts", icon="🔔", color="#14b8a6",
            sound_kind="builtin", sound_source="studio_ding", volume=1.0,
            reaction_kind="callout-badge", reaction_emoji="🔔", reaction_text="ALERT",
            reaction_duration=2.2,
        ),
        SoundboardPad(
            id="sb_notification", name="Smooth Ping", category="Alerts", icon="💬", color="#0ea5e9",
            sound_kind="builtin", sound_source="notification", volume=1.0,
            reaction_kind="callout-badge", reaction_emoji="💬", reaction_text="NEW MESSAGE",
            reaction_duration=2.0,
        ),
        SoundboardPad(
            id="sb_doorbell", name="Doorbell", category="Alerts", icon="🚪", color="#f97316",
            sound_kind="builtin", sound_source="doorbell", volume=1.0,
            reaction_kind="callout-badge", reaction_emoji="🚪", reaction_text="SOMEONE'S HERE!",
            reaction_duration=2.4,
        ),
        # ---- SFX (3) -------------------------------------------------------
        SoundboardPad(
            id="sb_drama_sting", name="Drama Sting", category="SFX", icon="😱", color="#dc2626",
            sound_kind="builtin", sound_source="drama_sting", volume=1.0,
            reaction_kind="stamp-slam", reaction_emoji="😱", reaction_text="PLOT TWIST!",
            reaction_duration=2.4, reaction_flash=True,
        ),
        SoundboardPad(
            id="sb_cinematic_whoosh", name="Whoosh", category="SFX", icon="🌪️", color="#38bdf8",
            sound_kind="builtin", sound_source="cinematic_whoosh", volume=1.0,
            reaction_kind="preset", reaction_preset="shooting-stars",
            reaction_emoji="🌪️", reaction_duration=1.8, reaction_flash=True,
        ),
        SoundboardPad(
            id="sb_laser_zap", name="Plasma Zap", category="SFX", icon="⚡", color="#06b6d4",
            sound_kind="builtin", sound_source="laser_zap", volume=0.95,
            reaction_kind="preset", reaction_preset="stage-lightning",
            reaction_emoji="⚡", reaction_duration=1.8, reaction_flash=True,
        ),
    ]


@dataclass
class SoundboardConfig:
    """Studio Soundboard & Animation Reactions settings."""

    gain_db: float = 0.0
    muted: bool = False
    local_monitor: bool = True
    reactions_enabled: bool = True
    pads: list[SoundboardPad] = field(default_factory=default_soundboard_pads)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SoundboardConfig":
        if not isinstance(data, dict):
            return cls()
        cfg = _coerce_fields(cls, data, skip=("pads",))
        cfg.gain_db = geometry.clamp(cfg.gain_db, -60.0, 20.0)
        cfg.muted = bool(cfg.muted)
        cfg.local_monitor = bool(cfg.local_monitor)
        cfg.reactions_enabled = bool(cfg.reactions_enabled)
        if "pads" in data and isinstance(data["pads"], list):
            parsed: list[SoundboardPad] = []
            seen: set[str] = set()
            for entry in data["pads"]:
                try:
                    pad = SoundboardPad.from_dict(entry)
                except (ValueError, TypeError):
                    continue
                if pad.id in seen:
                    pad.id = new_id("pad")
                seen.add(pad.id)
                parsed.append(pad)
            cfg.pads = parsed
        else:
            cfg.pads = default_soundboard_pads()
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return {
            "gain_db": self.gain_db,
            "muted": self.muted,
            "local_monitor": self.local_monitor,
            "reactions_enabled": self.reactions_enabled,
            "pads": [pad.to_dict() for pad in self.pads],
        }


@dataclass
class KaraokeConfig:
    """Studio Karaoke Mode settings (vocal remover, key/tempo, synced lyrics)."""

    enabled: bool = False
    vocal_cut: float = 0.85          # 0.0 .. 1.0 (audiokaraoke level)
    key_semitones: int = 0           # -6 .. +6
    tempo: float = 1.0               # 0.75 .. 1.25
    lyric_offset_s: float = 0.0      # -5.0 .. +5.0
    theme: str = "neon"              # neon | gold | ktv | glass
    lyrics_file: str = ""            # optional explicit .lrc/.srt/.txt path
    auto_vocal_fx: bool = True       # engage Karaoke Hall mic FX when Karaoke turns on

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "KaraokeConfig":
        cfg = _coerce_fields(cls, data)
        cfg.enabled = bool(cfg.enabled)
        cfg.vocal_cut = geometry.clamp(cfg.vocal_cut, 0.0, 1.0)
        cfg.key_semitones = max(-6, min(6, int(cfg.key_semitones)))
        cfg.tempo = geometry.clamp(cfg.tempo, 0.75, 1.25)
        cfg.lyric_offset_s = geometry.clamp(cfg.lyric_offset_s, -5.0, 5.0)
        th = (cfg.theme or "neon").strip().lower()
        cfg.theme = th if th in ("neon", "gold", "ktv", "glass") else "neon"
        cfg.lyrics_file = (cfg.lyrics_file or "").strip()
        cfg.auto_vocal_fx = bool(cfg.auto_vocal_fx)
        return cfg


@dataclass
class MillionaireConfig:
    """'Who Wants to Be a Millionaire' live TV game show settings."""

    currency: str = "$"              # $ | € | £ | pts
    sound_fx: bool = True            # play synchronized soundboard + reaction cues
    show_ladder: bool = True         # show 15-tier money ladder on canvas
    hide_spoiler: bool = False       # hide correct answer hint in host deck (solo play)
    custom_pack_path: str = ""       # optional JSON custom question pack path

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "MillionaireConfig":
        cfg = _coerce_fields(cls, data)
        cur = (cfg.currency or "$").strip()
        cfg.currency = cur if cur in ("$", "€", "£", "pts") else "$"
        cfg.sound_fx = bool(cfg.sound_fx)
        cfg.show_ladder = bool(cfg.show_ladder)
        cfg.hide_spoiler = bool(cfg.hide_spoiler)
        cfg.custom_pack_path = (cfg.custom_pack_path or "").strip()
        return cfg


@dataclass
class Project:
    name: str = "AnyCam project"
    output: OutputConfig = field(default_factory=OutputConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    editor: EditorConfig = field(default_factory=EditorConfig)
    motion: MotionConfig = field(default_factory=MotionConfig)
    guests: GuestConfig = field(default_factory=GuestConfig)
    soundboard: SoundboardConfig = field(default_factory=SoundboardConfig)
    karaoke: KaraokeConfig = field(default_factory=KaraokeConfig)
    millionaire: MillionaireConfig = field(default_factory=MillionaireConfig)
    scenes: list[Scene] = field(default_factory=list)
    active_scene: str = ""
    # What loading had to drop or repair; never written back to the file.
    load_warnings: list[str] = field(default_factory=list, repr=False,
                                     compare=False)

    @property
    def scene(self) -> Scene:
        for s in self.scenes:
            if s.id == self.active_scene:
                return s
        if not self.scenes:
            self.scenes.append(Scene(new_id("scene"), "Scene 1"))
        self.active_scene = self.scenes[0].id
        return self.scenes[0]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "output": asdict(self.output),
            "audio": asdict(self.audio),
            "editor": asdict(self.editor),
            "motion": asdict(self.motion),
            "guests": asdict(self.guests),
            "soundboard": self.soundboard.to_dict(),
            "karaoke": asdict(self.karaoke),
            "millionaire": asdict(self.millionaire),
            "scenes": [s.to_dict() for s in self.scenes],
            "active_scene": self.active_scene,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Project":
        if not isinstance(data, dict):
            raise ValueError("a project file must contain a JSON object")
        warnings: list[str] = []
        scenes: list[Scene] = []
        seen: set[str] = set()
        raw = data.get("scenes")
        for index, entry in enumerate(raw if isinstance(raw, list) else []):
            try:
                scene = Scene.from_dict(entry, warnings)
            except (ValueError, TypeError) as exc:
                warnings.append(f"skipped scene {index + 1} ({exc})")
                continue
            if scene.id in seen:
                scene.id = new_id("scene")
                warnings.append(
                    f"scene \"{scene.name}\" repeated an id; it was given a new one")
            seen.add(scene.id)
            scenes.append(scene)
        raw_active = data.get("active_scene")
        if isinstance(raw_active, int) and not isinstance(raw_active, bool):
            active_scene = str(raw_active)
        elif isinstance(raw_active, str):
            active_scene = raw_active
        else:
            active_scene = ""
        p = cls(
            name=_coerce(data.get("name"), "AnyCam project"),
            output=OutputConfig.from_dict(data.get("output"), warnings),
            audio=AudioConfig.from_dict(data.get("audio")),
            editor=EditorConfig.from_dict(data.get("editor")),
            motion=MotionConfig.from_dict(data.get("motion")),
            guests=GuestConfig.from_dict(data.get("guests")),
            soundboard=SoundboardConfig.from_dict(data.get("soundboard")),
            karaoke=KaraokeConfig.from_dict(data.get("karaoke")),
            millionaire=MillionaireConfig.from_dict(data.get("millionaire")),
            scenes=scenes,
            active_scene=active_scene,
        )
        normalize_output(p.output, warnings)
        if not p.scenes:
            p.scenes = [Scene(new_id("scene"), "Scene 1")]
            p.active_scene = p.scenes[0].id
        if p.active_scene not in {scene.id for scene in p.scenes}:
            p.active_scene = p.scenes[0].id
        p.load_warnings = warnings
        return p

    def save(self, path: str | Path) -> Path:
        """Write the project atomically, owner-only, keeping one backup.

        A crash mid-write used to leave a truncated JSON file that the next
        autosave replaced with defaults.  The previous good file is kept as
        ``.bak`` and the new one is renamed into place.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps(protected_project(self.to_dict()), indent=2) + "\n").encode("utf-8")
        temp = path.with_name(path.name + ".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(payload)
            while view:  # os.write may write less than asked
                view = view[os.write(fd, view):]
            os.fsync(fd)
            os.close(fd)
            fd = -1
            if path.exists() and _is_readable_project(path):
                # Only a file that still parses is worth keeping as the backup.
                # Write .bak atomically with mode 0600 so secrets are never world-readable.
                try:
                    _write_private_atomic(
                        path.with_name(path.name + ".bak"), path.read_bytes())
                except OSError:
                    pass
            os.replace(temp, path)
        except BaseException:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return path

    @classmethod
    def load(cls, path: str | Path) -> "Project":
        migrate_secrets(path)
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def _write_private_atomic(path: Path, payload: bytes) -> None:
    """Write ``payload`` to ``path`` atomically with mode 0600 and fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(payload)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temp, path)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _is_readable_project(path: Path) -> bool:
    """Whether ``path`` holds a JSON object, i.e. is a usable backup."""
    try:
        return isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
    except (OSError, ValueError):
        return False


def two_camera_scene(left_source: str, right_source: str,
                     name: str = "Two cameras") -> Scene:
    """A ready-made side-by-side scene for two V4L2 camera devices."""
    scene = Scene(new_id("scene"), name)
    scene.add_layer(Layer(
        new_id("layer"), "camera", "Camera 1", source=left_source,
        box=(0.0, 0.0, 0.5, 1.0), z=1,
    ))
    scene.add_layer(Layer(
        new_id("layer"), "camera", "Camera 2", source=right_source,
        box=(0.5, 0.0, 0.5, 1.0), z=2,
    ))
    return scene


def camera_grid_scene(slots: list[str], name: str = "Camera grid",
                      columns: int = 2) -> Scene:
    """A 2x2-style grid with one camera per configurable slot.

    ``slots`` is read in row-major order (top-left, top-right, bottom-left,
    bottom-right for two columns).  An empty string leaves that cell empty, so
    three cameras can occupy any three of the four cells.  The returned scene
    contains ordinary camera layers; they can be moved or re-deviced like any
    other layer.
    """
    cells = [str(value or "").strip() for value in slots]
    if not any(cells):
        raise ValueError("camera grid needs at least one device")
    columns = max(1, min(int(columns), len(cells)))
    rows = (len(cells) + columns - 1) // columns
    cell_w = 1.0 / columns
    cell_h = 1.0 / rows
    scene = Scene(new_id("scene"), name)
    for index, source in enumerate(cells):
        if not source:
            continue
        row, column = divmod(index, columns)
        scene.add_layer(Layer(
            new_id("layer"), "camera", f"Camera {index + 1}", source=source,
            box=(column * cell_w, row * cell_h, cell_w, cell_h), z=index + 1,
        ))
    return scene


def empty_project(name: str = "AnyCam") -> Project:
    """First-run project: one empty single-camera preset.

    The canvas shows a single slot with a ``+`` until the user picks a source;
    no camera is opened just because the app started.
    """
    project = Project(name=name)
    scene = Scene(new_id("scene"), "Camera", layout="full")
    project.scenes = [scene]
    project.active_scene = scene.id
    return project


def default_project(name: str = "AnyCam") -> Project:
    """A usable starter scene: full-frame camera + AnyCam title + LIVE badge."""
    project = Project(name=name)
    scene = Scene(new_id("scene"), "Camera")
    scene.add_layer(Layer(new_id("layer"), "camera", "StreamCam", source="", z=1))
    scene.add_layer(Layer(
        new_id("layer"), "text", "Title", source="AnyCam",
        box=(0.035, 0.045, 0.34, 0.095), z=10, font_size=0.062,
        style="badge", color="#ffffff", background="#101418cc",
    ))
    scene.add_layer(Layer(
        new_id("layer"), "text", "Live", source="LIVE",
        box=(0.845, 0.055, 0.12, 0.065), z=11, font_size=0.036,
        style="badge", color="#5eead0", background="#101418cc",
    ))
    project.scenes = [scene]
    project.active_scene = scene.id
    return project


_QUOTED_URL = re.compile(r'"((?:rtmps?|srt|rtsps?|https?)://[^"\\]+)"', re.IGNORECASE)


def scrub_secrets_in_file(path: str | Path) -> bool:
    """Move the secrets in one saved file to the keyring; True when the file was rewritten.

    A file that parses is protected field by field.  One that does not (a
    ``.corrupt`` copy) has every quoted URL in it protected as text.  Nothing
    changes when no keyring works: the file keeps its secrets, as before.
    """
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False
    if "://" not in raw and '"stream_targets"' not in raw:
        return False
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if isinstance(data, dict):
        out = json.dumps(protected_project(data), indent=2) + "\n"
    elif data is None:
        out = _QUOTED_URL.sub(
            lambda m: '"' + credentials.protect(m.group(1), stream=m.group(1).lower().startswith("rtmp"),
                                                label="AnyCam stream key") + '"', raw)
    else:
        return False
    if out == raw or (data is not None and json.loads(out) == data):
        return False
    temp = path.with_name(path.name + ".tmp")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(out)
        os.replace(temp, path)
    except OSError:
        return False
    return True


def migrate_secrets(path: str | Path) -> bool:
    """Scrub a project file and its ``.bak`` and ``.corrupt`` copies (see above)."""
    path = Path(path)
    changed = False
    for candidate in (path, path.with_name(path.name + ".bak"), path.with_name(path.name + ".corrupt")):
        changed = scrub_secrets_in_file(candidate) or changed
    return changed


def protected_layer(layer: dict[str, Any]) -> dict[str, Any]:
    """A layer's saved form with its URL secrets moved to the keyring."""
    if layer.get("kind") == "network" and isinstance(layer.get("source"), str):
        layer = dict(layer, source=credentials.protect(layer["source"], label="AnyCam camera password"))
    return layer


def protected_scene(scene: dict[str, Any]) -> dict[str, Any]:
    return dict(scene, layers=[protected_layer(layer) for layer in scene.get("layers", [])])


def protected_project(data: dict[str, Any]) -> dict[str, Any]:
    """``Project.to_dict()`` as it is written to a file: no stream key, SRT passphrase
    or camera password in it, only references into the desktop keyring."""
    output = dict(data.get("output", {}))
    label = "AnyCam stream key"
    if isinstance(output.get("rtmp_url"), str):
        output["rtmp_url"] = credentials.protect(output["rtmp_url"], stream=True, label=label)
    if isinstance(output.get("rtmp_extra_urls"), list):
        output["rtmp_extra_urls"] = [
            credentials.protect(url, stream=True, label=label) if isinstance(url, str) else url
            for url in output["rtmp_extra_urls"]]
    if isinstance(output.get("stream_targets"), list):
        safe_targets = []
        for item in output["stream_targets"]:
            if not isinstance(item, dict):
                continue
            copy = dict(item)
            if isinstance(copy.get("server_url"), str) and copy["server_url"]:
                copy["server_url"] = credentials.protect(
                    copy["server_url"], stream=copy.get("platform") == "custom", label=label)
            if isinstance(copy.get("stream_key"), str) and copy["stream_key"]:
                copy["stream_key"] = credentials.protect_value(copy["stream_key"], label=label)
            safe_targets.append(copy)
        output["stream_targets"] = safe_targets
    guests = dict(data.get("guests", {})) if isinstance(data.get("guests"), dict) else None
    if guests is not None and isinstance(guests.get("turn_credential"), str) and guests["turn_credential"]:
        guests["turn_credential"] = credentials.protect_value(
            guests["turn_credential"], label="AnyCam TURN credential")
    out_dict = dict(data, output=output,
                    scenes=[protected_scene(scene) for scene in data.get("scenes", [])])
    if guests is not None:
        out_dict["guests"] = guests
    return out_dict


def save_scene_preset(scene: Scene, directory: str | Path) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    # A scene name is user text: strip anything that could leave the directory
    # or produce an unusable filename.
    safe = re.sub(r"[^a-z0-9._-]+", "-", scene.name.strip().lower()).strip("-.") or "scene"
    path = directory / f"{safe}.anycam-scene.json"
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            existing_id = existing.get("id") if isinstance(existing, dict) else None
        except (OSError, ValueError):
            existing_id = None
        if existing_id is not None and existing_id != scene.id:
            suffix = re.sub(r"[^a-z0-9_-]+", "", scene.id.lower())[:12] or "2"
            path = directory / f"{safe}-{suffix}.anycam-scene.json"
    # Layer sources can carry credentials (rtsp://user:pass@...): owner-only
    # and atomic, exactly like Project.save, never world-readable or torn.
    payload = (json.dumps(protected_scene(scene.to_dict()), indent=2) + "\n").encode("utf-8")
    _write_private_atomic(path, payload)
    return path


def load_scene_preset(path: str | Path,
                      warnings: list[str] | None = None) -> Scene:
    return Scene.from_dict(json.loads(Path(path).read_text(encoding="utf-8")), warnings)
