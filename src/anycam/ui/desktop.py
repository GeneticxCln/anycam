"""Tray icon, global shortcuts and in-window shortcuts."""
from __future__ import annotations



from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QTextEdit,
)

from .theme import STYLE  # noqa: F401
from .layout_history import LayoutHistory  # noqa: F401
from .preview import PreviewWidget, _PreviewOverlay  # noqa: F401
from .dialogs import CameraGridDialog, OverlayDialog, _slider_row  # noqa: F401


_TRAY_BADGE_COLORS = {
    "idle": "#64748b",       # slate grey
    "live": "#22c55e",       # live green
    "bypass": "#f59e0b",     # amber: live with effects bypassed
    "recording": "#f43f5e",  # crimson: recording active
}


def _badged_tray_icon(base: QIcon, state: str) -> QIcon:
    """Overlay a crisp status dot onto the base tray icon (grey/green/amber/red)."""
    size = 32
    pix = base.pixmap(size, size)
    if pix.isNull():
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
    out = QPixmap(pix)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    dot = QRectF(size - 11.5, size - 11.5, 10.0, 10.0)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#0b0d12"))
    painter.drawEllipse(dot.adjusted(-1.5, -1.5, 1.5, 1.5))
    painter.setBrush(QColor(_TRAY_BADGE_COLORS.get(state, _TRAY_BADGE_COLORS["idle"])))
    painter.drawEllipse(dot)
    painter.end()
    return QIcon(out)


class DesktopMixin:
    """Tray icon, global shortcuts and in-window shortcuts."""

    # ---------------------------------------------------- desktop integration
    def start_desktop_integration(self) -> None:
        """A tray icon and global shortcuts through the portal, when present."""
        from PySide6.QtWidgets import QSystemTrayIcon

        from .. import shortcuts

        if self._tray is None and QSystemTrayIcon.isSystemTrayAvailable():
            icon = self.windowIcon()
            if icon.isNull():
                icon = QIcon.fromTheme("camera-web", QIcon.fromTheme("camera-video"))
            self._tray_base_icon = icon
            self._tray_state = ""
            tray = QSystemTrayIcon(icon, self)
            tray.setToolTip("AnyCam")
            menu = QMenu(self)
            menu.aboutToShow.connect(lambda: self._fill_tray_menu(menu))
            self._fill_tray_menu(menu)
            tray.setContextMenu(menu)
            tray.activated.connect(self._tray_activated)
            tray.show()
            self._tray = tray
            self._update_tray_status()
        if self._global_shortcuts is None:
            self._global_shortcuts = shortcuts.GlobalShortcuts(
                self._on_global_shortcut, log=self.log_event,
                on_state=self._update_global_shortcuts_label)
            self._global_shortcuts.start()
        self._update_global_shortcuts_label()

    def _tray_status_key(self) -> str:
        if getattr(self, "recording", False):
            return "recording"
        if getattr(self, "engine", None) is None:
            return "idle"
        if getattr(self, "_effects_bypassed", False):
            return "bypass"
        return "live"

    def _update_tray_status(self) -> None:
        tray = getattr(self, "_tray", None)
        if tray is None:
            return
        state = self._tray_status_key()
        if state == getattr(self, "_tray_state", ""):
            return
        self._tray_state = state
        base = getattr(self, "_tray_base_icon", None) or self.windowIcon()
        if base is not None and not base.isNull():
            tray.setIcon(_badged_tray_icon(base, state))
        labels = {
            "idle": "AnyCam — idle",
            "live": "AnyCam — live",
            "bypass": "AnyCam — live (effects bypassed)",
            "recording": "AnyCam — recording",
        }
        tray.setToolTip(labels.get(state, "AnyCam"))

    def toggle_effects_bypass(self) -> bool:
        """Temporarily bypass all layer effects live, or restore them."""
        from dataclasses import asdict

        from ..model import Effects

        bypassed = not bool(getattr(self, "_effects_bypassed", False))
        self._effects_bypassed = bypassed
        saved = getattr(self, "_bypass_saved_effects", None)
        if saved is None:
            saved = self._bypass_saved_effects = {}
        if bypassed:
            saved.clear()
            for scene in self.project.scenes:
                for layer in scene.layers:
                    saved[layer.id] = asdict(layer.effects)
                    layer.effects = Effects()
            self._status("Effects bypassed")
        else:
            for scene in self.project.scenes:
                for layer in scene.layers:
                    if layer.id in saved:
                        layer.effects = Effects.from_dict(saved[layer.id])
            saved.clear()
            self._status("Effects restored")
        if hasattr(self, "_sync_effects_controls"):
            self._sync_effects_controls()
        if self.engine is not None:
            self.restart_engine()
        self._update_tray_status()
        return bypassed

    def restore_bypassed_effects(self, *, restart: bool = False) -> bool:
        """Restore real layer effects before teardown so bypass never wipes saved effects."""
        if not bool(getattr(self, "_effects_bypassed", False)):
            return False
        from ..model import Effects

        saved = getattr(self, "_bypass_saved_effects", None) or {}
        for scene in self.project.scenes:
            for layer in scene.layers:
                if layer.id in saved:
                    layer.effects = Effects.from_dict(saved[layer.id])
        saved.clear()
        self._effects_bypassed = False
        if restart and self.engine is not None:
            self.restart_engine()
        self._update_tray_status()
        return True

    def _stop_desktop_integration(self) -> None:
        tray, self._tray = self._tray, None
        if tray is not None:
            tray.hide()
            tray.deleteLater()
        keys, self._global_shortcuts = self._global_shortcuts, None
        if keys is not None:
            keys.close()

    def _tray_activated(self, reason) -> None:
        from PySide6.QtWidgets import QSystemTrayIcon

        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_window_visible()

    def _toggle_window_visible(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _fill_tray_menu(self, menu: QMenu) -> None:
        """Rebuilt each time it opens, so the checks and scenes are current."""
        menu.clear()
        shown = self.isVisible() and not self.isMinimized()
        menu.addAction("Hide AnyCam" if shown else "Show AnyCam",
                       self._toggle_window_visible)
        menu.addSeparator()
        for label, checked, slot in (
                ("Virtual camera", self.vcam_on, self.toggle_vcam),
                ("Record", self.recording, self.toggle_record),
                ("Bypass effects", bool(getattr(self, "_effects_bypassed", False)),
                 self.toggle_effects_bypass),
                ("Mute microphone", bool(self.project.audio.mic_muted), self.toggle_mic_mute)):
            action = menu.addAction(label, slot)
            action.setCheckable(True)
            action.setChecked(bool(checked))
        scenes = menu.addMenu("Scenes")
        for index, scene in enumerate(self.project.scenes):
            action = scenes.addAction(scene.name, lambda i=index: self.switch_scene(i))
            action.setCheckable(True)
            action.setChecked(scene.id == self.project.active_scene)
        menu.addSeparator()
        menu.addAction("Quit AnyCam", self.close)

    def _on_global_shortcut(self, shortcut: str) -> None:
        """A portal global shortcut, pressed while any app has focus."""
        if getattr(self, "_ui_blocked", 0):
            self.log_event(f"global shortcut ignored while busy: {shortcut}")
            return
        self.log_event(f"global shortcut: {shortcut}")
        if shortcut.startswith("scene-") and shortcut[6:].isdigit():
            index = int(shortcut[6:]) - 1
            if 0 <= index < len(self.project.scenes):
                self.switch_scene(index)
        elif shortcut in ("scene-next", "scene-previous"):
            ids = [scene.id for scene in self.project.scenes]
            if ids:
                current = ids.index(self.project.active_scene) if self.project.active_scene in ids else 0
                step = 1 if shortcut == "scene-next" else -1
                self.switch_scene((current + step) % len(ids))
        elif shortcut == "mute":
            self.toggle_mic_mute()
        elif shortcut == "record":
            self.toggle_record()
        elif shortcut == "vcam":
            self.toggle_vcam()
        self._update_global_shortcuts_label()

    def _update_global_shortcuts_label(self) -> None:
        label = getattr(self, "global_shortcuts_label", None)
        if label is None:
            return
        keys = self._global_shortcuts
        if keys is None:
            text = "Global shortcuts: not started."
        elif keys.state == "bound":
            text = ("Global shortcuts (work while other apps have focus): Ctrl+Alt+1…9 "
                    "scenes, Ctrl+Alt+N / P next / previous scene, Ctrl+Alt+M mute, "
                    "Ctrl+Alt+R record, Ctrl+Alt+V virtual camera. Change them in "
                    "your desktop's shortcut settings.")
        elif keys.state == "binding":
            text = "Global shortcuts: waiting for the desktop to confirm them…"
        else:
            text = f"Global shortcuts unavailable ({keys.state.removeprefix('failed: ')}); "\
                   "the shortcuts above work while AnyCam has focus."
        label.setText(text)

    def _hotkey_actions(self) -> dict:
        """Action id -> what it does (the keys come from ``anycam.hotkeys``)."""
        actions = {
            "preview": self.toggle_engine,
            "record": self.toggle_record,
            "vcam": self.toggle_vcam,
            "snapshot": self.snapshot,
            "mute": self.toggle_mic_mute,
            "undo": self._shortcut_undo,
            "redo": self._shortcut_redo,
            "redo-alt": self._shortcut_redo,
            "duplicate": self.duplicate_layer,
            "lock": self._toggle_selected_lock,
            "next-scene": lambda: self._step_scene(1),
            "previous-scene": lambda: self._step_scene(-1),
            "align-left": lambda: self._align_layers("left"),
            "align-right": lambda: self._align_layers("right"),
            "align-top": lambda: self._align_layers("top"),
            "align-bottom": lambda: self._align_layers("bottom"),
            "align-hcenter": lambda: self._align_layers("hcenter"),
            "align-vcenter": lambda: self._align_layers("vcenter"),
        }
        for index in range(1, 10):
            actions[f"scene-{index}"] = lambda i=index - 1: self.switch_scene(i)
        for index in range(1, 13):
            actions[f"soundboard-{index}"] = lambda i=index - 1: self.trigger_soundboard_index(i)
        actions["soundboard-stop"] = self.stop_soundboard
        actions["voice-toggle"] = self.toggle_voice_changer
        actions["voice-off"] = lambda: self.set_voice_preset("off")
        actions["karaoke-toggle"] = self.toggle_karaoke_mode
        return actions

    def _shortcut_undo(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QPlainTextEdit, QTextEdit)) and not focus.isReadOnly():
            focus.undo()
            return
        self.undo()

    def _shortcut_redo(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QPlainTextEdit, QTextEdit)) and not focus.isReadOnly():
            focus.redo()
            return
        self.redo()

    def _toggle_selected_lock(self) -> None:
        layer = self.preview.selected_layer()
        if layer is not None:
            self.set_layer_locked(layer.id, not layer.locked)

    def _step_scene(self, step: int) -> None:
        ids = [scene.id for scene in self.project.scenes]
        if ids:
            current = ids.index(self.project.active_scene) if self.project.active_scene in ids else 0
            self.switch_scene((current + step) % len(ids))

    def _install_shortcuts(self) -> None:
        """Keyboard shortcuts for the actions an operator needs mid-stream.

        The keys are the defaults of ``anycam.hotkeys`` unless the user chose
        others; calling this again replaces the old bindings.
        """
        from .. import hotkeys

        for old in getattr(self, "shortcuts", []):
            old.setEnabled(False)
            old.deleteLater()
        self.shortcuts = []
        keys = hotkeys.current()
        for action, callback in self._hotkey_actions().items():
            key = keys.get(action, "")
            if not key:
                continue
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(callback)
            shortcut.setObjectName(f"hotkey-{action}")
            self.shortcuts.append(shortcut)

    def set_hotkeys(self, mapping: dict[str, str]) -> dict[str, list[str]]:
        """Save and apply a new key map; returns the keys bound twice (still applied)."""
        from .. import hotkeys

        hotkeys.save({**hotkeys.DEFAULTS, **mapping})
        self._install_shortcuts()
        return hotkeys.conflicts(hotkeys.current())
