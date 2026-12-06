"""Loading, saving and autosaving the project."""
from __future__ import annotations


import json
import os
import shutil
from pathlib import Path


from PySide6.QtWidgets import QFileDialog

from .. import config, credentials, effect_worker, model, repair, streaming
from ..model import (Project, default_project, load_scene_preset, new_id)
from .theme import STYLE  # noqa: F401
from .layout_history import LayoutHistory  # noqa: F401
from .preview import PreviewWidget, _PreviewOverlay  # noqa: F401
from .dialogs import CameraGridDialog, OverlayDialog, _slider_row  # noqa: F401


class ProjectIOMixin:
    """Loading, saving and autosaving the project."""

    def _project_target(self) -> Path:
        """The file the project is read from and autosaved to."""
        return getattr(self, "project_file", None) or config.project_path()

    def _load_saved_project(self) -> Project:
        path = config.current_project_path()
        self.project_file = path
        if not path.exists():
            return default_project()
        try:
            project = Project.load(path)
            if project.load_warnings:
                # Tolerant loading kept what was usable; say what was not.
                self._load_warning = (
                    f"Loaded {path.name} with repairs: "
                    + "; ".join(project.load_warnings[:3])
                    + (f" (+{len(project.load_warnings) - 3} more)"
                       if len(project.load_warnings) > 3 else ""))
            return project
        except Exception as exc:  # noqa: BLE001 - a corrupt save must not brick the app
            return self._recover_project(path, exc)

    def _recover_project(self, path: Path, exc: Exception) -> Project:
        """The project file does not load: set it aside, offer the last good copy, else defaults.

        The unreadable file goes to ``set-aside/`` (never deleted), because the next
        autosave would otherwise write over the only copy.
        """
        backup = path.with_name(path.name + ".bak")
        backup_ok = backup.exists() and not repair.readable_object(backup)
        moved = repair.set_aside(path)
        if moved is not None:
            model.scrub_secrets_in_file(moved)
        where = f" (kept in {moved})" if moved is not None else ""
        if backup_ok and self._offer_backup(path):
            try:
                project = Project.load(backup)
            except Exception:  # noqa: BLE001 - fall through to defaults
                project = None
            if project is not None:
                try:
                    shutil.copy2(backup, path)
                except OSError:
                    pass
                self._load_warning = (f"Could not load {path.name}: {exc}. Restored the last good "
                                      f"copy{where}.")
                return project
        self._load_warning = f"Could not load {path}: {exc}. Using defaults{where}."
        return default_project()

    def _offer_backup(self, path: Path) -> bool:
        """Ask whether to restore the last good copy; automatic where no one can answer."""
        from PySide6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance()
        if app is None or app.platformName() in ("offscreen", "minimal"):
            return True
        answer = QMessageBox.question(
            None, "Project could not be loaded",
            f"{path.name} could not be read. Restore the last good copy?\n\n"
            "The unreadable file is kept in your config folder (set-aside).")
        return answer == QMessageBox.StandardButton.Yes

    def _write_project(self) -> Path:
        """Synchronise the widgets into the model and save the project."""
        self._store_playlist_state()
        self.project.output.canvas_w = self._even(self.width_spin.value())
        self.project.output.canvas_h = self._even(self.height_spin.value())
        self.project.output.fps = self.fps_spin.value()
        self.project.output.vcam_device = self.vcam_edit.text().strip()
        self.project.output.encoder = str(
            self.encoder_combo.currentData() or "auto").lower()
        self.project.output.screen_flip = str(
            self.screen_flip_combo.currentData() or "automatic")
        self.project.output.rtmp_url = self.rtmp_edit.text().strip()
        self.project.audio.mic_enabled = self.audio_on
        self.project.audio.media_file = self.media_edit.text().strip()
        self.project.editor.snap_enabled = self.preview.snap_enabled
        self.project.editor.snap_px = self.preview.snap_px
        # Never persist blank Effects() while temporary tray "Bypass effects" is active.
        if bool(getattr(self, "_effects_bypassed", False)):
            saved = getattr(self, "_bypass_saved_effects", None) or {}
            swapped: list[tuple[model.Layer, model.Effects]] = []
            for scene in self.project.scenes:
                for layer in scene.layers:
                    if layer.id in saved:
                        swapped.append((layer, layer.effects))
                        layer.effects = model.Effects.from_dict(saved[layer.id])
            try:
                return self.project.save(self._project_target())
            finally:
                for layer, bypassed_fx in swapped:
                    layer.effects = bypassed_fx
        return self.project.save(self._project_target())

    def save_project(self) -> None:
        try:
            path = self._write_project()
        except Exception as exc:  # noqa: BLE001 - a failed save must not crash the UI
            self._status(f"Could not save project: {exc}")
            return
        self._dirty = False
        self._autosave_timer.stop()
        self._status(f"Saved project to {path}")

    def _mark_dirty(self) -> None:
        if not self._persist or self.headless:
            return
        self._dirty = True
        self._autosave_timer.start()

    def _autosave(self) -> None:
        if (not self._persist or self.headless or not self._dirty
                or getattr(self, "_closing", False)):
            return
        if getattr(self, "_ui_blocked", 0):
            self._autosave_timer.start()
            return
        try:
            self._write_project()
        except Exception as exc:  # noqa: BLE001 - keep the edit in memory
            self._status(f"Autosave failed: {exc}")
            return
        self._dirty = False

    def _save_if_needed(self) -> None:
        self._autosave_timer.stop()
        if not self._persist or self.headless or not self._dirty:
            return
        try:
            self._write_project()
            self._dirty = False
        except Exception as exc:  # noqa: BLE001 - closing must still work
            self._status(f"Could not save project: {exc}")

    def reload_project(self, path: Path | str | None = None) -> bool:
        """Re-read a project file (default: the current one) and refresh the controls.

        Returns whether the project was loaded.
        """
        path = Path(path) if path else self._project_target()
        if not path.exists():
            self._status(f"No saved project at {path}")
            return False
        try:
            project = Project.load(path)
        except Exception as exc:  # noqa: BLE001
            self._status(f"Could not load {path}: {exc}")
            return False
        if getattr(self, "recording", False) and hasattr(self, "toggle_record"):
            self.toggle_record()
        if (hasattr(self, "preview")
                and getattr(self.preview, "edit_mode", "move") == "draw"
                and hasattr(self, "toggle_draw")):
            self.toggle_draw(False)
        was_running = self.engine is not None
        if was_running:
            self.stop_engine()
        # Reloading must never auto-publish a saved RTMP URL.
        self.live = False
        if hasattr(self, "_sync_live_buttons"):
            self._sync_live_buttons()
        elif hasattr(self, "live_button"):
            self.live_button.setText("Go Live")
        self.update_stream_status()
        self._close_screen_sessions()
        for scene in project.scenes:
            for layer in scene.layers:
                if layer.kind == "camera" and layer.source:
                    layer.source = config.camera_identity(layer.source)
        self.project = project
        self._dirty = False
        self._autosave_timer.stop()
        self._clear_history()
        self._sync_layout_combo()
        if hasattr(self, "_sync_layout_controls"):
            self._sync_layout_controls()
        self._refresh_scenes()
        self._refresh_scene_list()
        self._refresh_layers()
        self._load_playlist_state()
        for spin, value in ((self.width_spin, self.project.output.canvas_w),
                            (self.height_spin, self.project.output.canvas_h),
                            (self.fps_spin, self.project.output.fps)):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        flip_index = self.screen_flip_combo.findData(
            self.project.output.screen_flip)
        self.screen_flip_combo.blockSignals(True)
        self.screen_flip_combo.setCurrentIndex(flip_index if flip_index >= 0 else 0)
        self.screen_flip_combo.blockSignals(False)
        self.screen_rotate_button.blockSignals(True)
        self.screen_rotate_button.setChecked(
            self.project.output.screen_flip == "rotate-180")
        self.screen_rotate_button.blockSignals(False)
        encoder_index = self.encoder_combo.findData(
            str(self.project.output.encoder or "auto").lower())
        self.encoder_combo.blockSignals(True)
        self.encoder_combo.setCurrentIndex(
            encoder_index if encoder_index >= 0 else 0)
        self.encoder_combo.blockSignals(False)
        canvas_index = self.canvas_combo.findData(self.project.output.canvas_backend)
        self.canvas_combo.blockSignals(True)
        self.canvas_combo.setCurrentIndex(max(0, canvas_index))
        self.canvas_combo.blockSignals(False)
        backend_index = self.vcam_backend_combo.findData(self._vcam_backend())
        self.vcam_backend_combo.blockSignals(True)
        self.vcam_backend_combo.setCurrentIndex(max(0, backend_index))
        self.vcam_backend_combo.blockSignals(False)
        self._update_vcam_note()
        for edit, value in ((self.vcam_edit, self.project.output.vcam_device),
                            (self.rtmp_edit, self.project.output.rtmp_url),
                            (self.media_edit, self.project.audio.media_file)):
            edit.blockSignals(True)
            edit.setText(value)
            edit.blockSignals(False)
        # The audio widgets mirror the model too; they used to keep the values
        # from the project that was open before the reload.
        self.audio_on = bool(self.project.audio.mic_enabled)
        self.audio_check.blockSignals(True)
        self.audio_check.setChecked(self.audio_on)
        self.audio_check.blockSignals(False)
        self.mic_gain_slider.blockSignals(True)
        self.mic_gain_slider.setValue(int(self.project.audio.mic_gain_db))
        self.mic_gain_slider.blockSignals(False)
        self.mic_gain_label.setText(f"{self.project.audio.mic_gain_db:+.0f} dB")
        self.mute_check.blockSignals(True)
        self.mute_check.setChecked(self.project.audio.mic_muted)
        self.mute_check.blockSignals(False)
        self.media_gain_slider.blockSignals(True)
        self.media_gain_slider.setValue(int(self.project.audio.media_gain_db))
        self.media_gain_slider.blockSignals(False)
        self.media_gain_label.setText(f"{self.project.audio.media_gain_db:+.0f} dB")
        if hasattr(self, "mic_combo"):
            mic = self.project.audio.mic_device or config.microphone()
            mic_index = self.mic_combo.findData(mic)
            if mic_index < 0 and mic:
                self.mic_combo.addItem(mic, mic)
                mic_index = self.mic_combo.count() - 1
            self.mic_combo.blockSignals(True)
            self.mic_combo.setCurrentIndex(mic_index if mic_index >= 0 else 0)
            self.mic_combo.blockSignals(False)
        if hasattr(self, "desktop_combo"):
            desktop = self.project.audio.desktop_device or ""
            desk_index = self.desktop_combo.findData(desktop)
            if desk_index < 0 and desktop:
                self.desktop_combo.addItem(desktop, desktop)
                desk_index = self.desktop_combo.count() - 1
            self.desktop_combo.blockSignals(True)
            self.desktop_combo.setCurrentIndex(desk_index if desk_index >= 0 else 0)
            self.desktop_combo.blockSignals(False)
        if hasattr(self, "backdrop_status"):
            backdrops = self._active_backdrops()
            self.backdrop_status.setText(
                backdrops[-1].name if backdrops else "No stage selected")
        self._load_extended_widgets()
        for combo, value in ((self.denoise_combo, self.project.audio.mic_denoise),
                             (self.effects_device_combo, self.project.output.effects_device),
                             (self.segmentation_combo, self.project.output.segmentation_model)):
            index = combo.findData(value)
            combo.blockSignals(True)
            combo.setCurrentIndex(index if index >= 0 else 0)
            combo.blockSignals(False)
        self.auto_gain_check.blockSignals(True)
        self.auto_gain_check.setChecked(bool(self.project.audio.mic_auto_gain))
        self.auto_gain_check.blockSignals(False)
        if hasattr(self, "echo_cancel_check"):
            self.echo_cancel_check.blockSignals(True)
            self.echo_cancel_check.setChecked(bool(getattr(self.project.audio, "mic_echo_cancel", False)))
            self.echo_cancel_check.blockSignals(False)
        if hasattr(self, "transient_denoise_check"):
            self.transient_denoise_check.blockSignals(True)
            self.transient_denoise_check.setChecked(bool(getattr(self.project.audio, "mic_neural_denoise", False)))
            self.transient_denoise_check.blockSignals(False)
        from .. import inference, segment

        inference.set_preference(self.project.output.effects_device)
        segment.set_model(self.project.output.segmentation_model)
        self._update_effects_device_note()
        self._update_segmentation_note()
        # State that belonged to the project that was open before.
        self._backdrop_insets.clear()
        if hasattr(self, "_forget_lost_cameras"):
            self._forget_lost_cameras()
        else:
            self._lost_cameras.clear()
        self._effects_bypassed = False
        if hasattr(self, "_bypass_saved_effects"):
            self._bypass_saved_effects.clear()
        if hasattr(self, "_music_pending_resume"):
            self._music_pending_resume = None
        if hasattr(self, "_music_last_sig"):
            self._music_last_sig = ()
        self.preview.canvas_size = (self.project.output.canvas_w,
                                    self.project.output.canvas_h)
        if not bool(self.project.audio.virtual_mic) and hasattr(self, "_finish_vmic_output"):
            self._finish_vmic_output()
        if (not bool(getattr(self.project.audio, "virtual_speaker", False))
                and hasattr(self, "_finish_vspeaker_bus")):
            self._finish_vspeaker_bus()
        self._sync_output_controls()
        if hasattr(self, "_sync_live_buttons"):
            self._sync_live_buttons()
        self._sync_editor_controls()
        repaired = (f" · repaired: {'; '.join(project.load_warnings[:2])}"
                    if project.load_warnings else "")
        self.project_file = path
        config.remember_project_path(path)
        self._status(f"Loaded project from {path}{repaired}")
        if was_running:
            self.start_engine()
        return True

    # ------------------------------------------------------- files and presets
    def open_project(self, path: Path | str | None = None) -> bool:
        """Open a project file (asks for one when ``path`` is not given)."""
        if not path:
            chosen, _ = QFileDialog.getOpenFileName(
                self, "Open project", str(self._project_target().parent),
                "AnyCam projects (*.json);;All files (*)")
            if not chosen:
                return False
            path = chosen
        # What is on screen belongs to the file that is open now: keep it.
        if getattr(self, "_dirty", False) and self._persist and not self.headless:
            self._autosave()
        return self.reload_project(path)

    def save_project_as(self, path: Path | str | None = None) -> bool:
        """Save the project under a new name and keep working in that file."""
        if not path:
            chosen, _ = QFileDialog.getSaveFileName(
                self, "Save project as", str(self._project_target()),
                "AnyCam projects (*.json)")
            if not chosen:
                return False
            path = chosen
        path = Path(path)
        if path.suffix.lower() != ".json":
            path = path.with_suffix(path.suffix + ".json")
        previous = getattr(self, "project_file", None)
        self.project_file = path
        try:
            written = self._write_project()
        except Exception as exc:  # noqa: BLE001 - a failed save must not crash the UI
            self.project_file = previous
            self._status(f"Could not save project: {exc}")
            return False
        config.remember_project_path(written)
        self._dirty = False
        self._autosave_timer.stop()
        self._status(f"Saved project to {written}")
        return True

    def export_scene(self, scene_id: str = "", path: Path | str | None = None) -> bool:
        """Write one scene as a shareable preset file."""
        scene = next((s for s in self.project.scenes
                      if s.id == (scene_id or self.project.active_scene)), None)
        if scene is None:
            return False
        if not path:
            chosen, _ = QFileDialog.getSaveFileName(
                self, "Export scene", f"{scene.name}.anycam-scene.json",
                "AnyCam scenes (*.anycam-scene.json)")
            if not chosen:
                return False
            path = chosen
        path = Path(path)
        payload = scene.to_dict()
        # Scrub inline credentials from shareable scene presets so an exported
        # RTSP/HTTP network layer never leaks passwords or keyring references.
        for item in payload.get("layers", ()):
            if isinstance(item, dict) and item.get("kind") == "network":
                source = str(item.get("source") or "")
                if source:
                    item["source"] = config.redact_text(source, source)
        temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, indent=2) + "\n")
            os.chmod(temp, 0o600)
            os.replace(temp, path)
            written = path
        except OSError as exc:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            self._status(f"Could not export {scene.name}: {exc}")
            return False
        self._status(f"Exported {scene.name} to {written}")
        return True

    def import_scene(self, path: Path | str | None = None) -> bool:
        """Add a scene preset file as a new scene."""
        if not path:
            chosen, _ = QFileDialog.getOpenFileName(
                self, "Import scene", "", "AnyCam scenes (*.anycam-scene.json *.json)")
            if not chosen:
                return False
            path = chosen
        warnings: list[str] = []
        try:
            scene = load_scene_preset(path, warnings)
        except Exception as exc:  # noqa: BLE001 - a bad file is reported, not raised
            self._status(f"Could not import {path}: {exc}")
            return False
        # Fresh ids: the file may be imported twice, or come from this project.
        scene.id = new_id("scene")
        renamed = {}
        for layer in scene.layers:
            renamed[layer.id] = layer.id = new_id("layer")
        scene.playlist.layer_ids = [renamed.get(i, i) for i in scene.playlist.layer_ids]
        scene.playlist.durations = {
            renamed.get(k, k): v for k, v in scene.playlist.durations.items()
        }
        self._append_scene(scene)
        extra = f" ({len(warnings)} repaired)" if warnings else ""
        self._status(f"Imported scene {scene.name}{extra}")
        return True

    def _load_extended_widgets(self) -> None:
        """Mirror the settings added after the first windows (stream, recording, audio
        processing, music playlist, AI isolation, motion) from the loaded project."""
        out, audio = self.project.output, self.project.audio

        def quietly(widget, setter):
            widget.blockSignals(True)
            setter(widget)
            widget.blockSignals(False)

        quietly(self.stream_bitrate, lambda w: w.setValue(out.stream_bitrate_kbps))
        preset, key = streaming.split_url(out.rtmp_url)
        quietly(self.stream_preset, lambda w: w.setCurrentIndex(max(0, w.findData(preset))))
        quietly(self.stream_key_edit, lambda w: w.setText(
            key if preset != "custom" and not credentials.has_reference(key) else ""))
        self.extra_list.clear()
        self.extra_list.addItems([config.redact_url(u) for u in out.rtmp_extra_urls])
        if hasattr(self, "_sync_all_platform_widgets"):
            self._sync_all_platform_widgets()
        quietly(self.record_dir_edit, lambda w: w.setText(out.record_dir))
        quietly(self.record_bitrate, lambda w: w.setValue(out.record_bitrate_kbps))
        quietly(self.record_min_free, lambda w: w.setValue(out.record_min_free_mb))
        for prefix in ("stream", "record", "vcam"):
            for suffix in ("w", "h", "fps"):
                spin = getattr(self, f"{prefix}_{suffix}_spin", None)
                if spin is not None:
                    val = int(getattr(out, f"{prefix}_{suffix}", 0) or 0)
                    quietly(spin, lambda w, v=val: w.setValue(v))
        if hasattr(self, "vcam_extra_edit"):
            quietly(self.vcam_extra_edit, lambda w: w.setText(", ".join(out.vcam_extra_devices)))
        if hasattr(self, "vcam_pw_count"):
            quietly(self.vcam_pw_count, lambda w: w.setValue(int(out.vcam_pipewire_count)))
        if hasattr(self, "ndi_name_edit"):
            quietly(self.ndi_name_edit, lambda w: w.setText(str(out.ndi_name or "")))
        if hasattr(self, "vcam_on_demand_check"):
            quietly(self.vcam_on_demand_check, lambda w: w.setChecked(bool(out.vcam_on_demand)))
        if hasattr(self, "_sync_vcam_consumer_monitor"):
            self._sync_vcam_consumer_monitor()
        if hasattr(self, "lan_watch_check"):
            quietly(self.lan_watch_check, lambda w: w.setChecked(bool(out.lan_watch_enabled)))
        if self._phone_service is not None:
            self._phone_service.watch_enabled = bool(out.lan_watch_enabled)
        if hasattr(self, "_update_lan_watch_note"):
            self._update_lan_watch_note()
        self._update_record_free()
        quietly(self.effects_isolated_check, lambda w: w.setChecked(out.effects_isolated))
        effect_worker.set_isolation(out.effects_isolated)
        quietly(self.dynamics_combo, lambda w: w.setCurrentIndex(max(0, w.findData(audio.mic_dynamics))))
        quietly(self.eq_combo, lambda w: w.setCurrentIndex(max(0, w.findData(audio.mic_eq))))
        for field, spin in self.delay_spins.items():
            quietly(spin, lambda w, f=field: w.setValue(int(getattr(audio, f))))
        quietly(self.monitor_combo, lambda w: w.setCurrentIndex(max(0, w.findData(audio.monitor_device))))
        quietly(self.virtual_mic_check, lambda w: w.setChecked(audio.virtual_mic))
        if hasattr(self, "vmic_route_combo"):
            quietly(self.vmic_route_combo, lambda w: w.setCurrentIndex(
                max(0, w.findData(getattr(audio, "virtual_mic_route", "no_desktop")))))
        if hasattr(self, "vmic_channels_combo"):
            quietly(self.vmic_channels_combo, lambda w: w.setCurrentIndex(
                max(0, w.findData(1 if int(getattr(audio, "virtual_mic_channels", 2) or 2) == 1 else 2))))
        if hasattr(self, "vmic_name_edit"):
            quietly(self.vmic_name_edit, lambda w: w.setText(str(getattr(audio, "virtual_mic_name", "") or "")))
        if hasattr(self, "virtual_speaker_check"):
            quietly(self.virtual_speaker_check,
                    lambda w: w.setChecked(bool(getattr(audio, "virtual_speaker", False))))
        if hasattr(self, "vspeaker_hear_check"):
            quietly(self.vspeaker_hear_check,
                    lambda w: w.setChecked(bool(getattr(audio, "virtual_speaker_hear_locally", True))))
        if hasattr(self, "vspeaker_out_combo"):
            quietly(self.vspeaker_out_combo, lambda w: w.setCurrentIndex(
                max(0, w.findData(str(getattr(audio, "virtual_speaker_output_device", "") or "")))))
        if hasattr(self, "vspeaker_name_edit"):
            quietly(self.vspeaker_name_edit,
                    lambda w: w.setText(str(getattr(audio, "virtual_speaker_name", "") or "")))
        quietly(self.media_loop_check, lambda w: w.setChecked(audio.media_loop))
        quietly(self.media_shuffle_check, lambda w: w.setChecked(audio.media_shuffle))
        self.music_list.clear()
        self.music_list.addItems(audio.media_playlist)
        if hasattr(self, "motion_check"):
            self.load_motion_widgets()
        if hasattr(self, "phone_control_check"):
            quietly(self.phone_control_check, lambda w: w.setChecked(out.phone_control))
        if self._phone_service is not None:
            self._phone_service.control_enabled = bool(out.phone_control)
        if hasattr(self, "_stop_window_music_player"):
            self._stop_window_music_player()
            self._music_player = None
        self._millionaire_game = None
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()
        if hasattr(self, "_sync_music_ui"):
            self._sync_music_ui()
        if hasattr(self, "_sync_soundboard_ui"):
            self._sync_soundboard_ui()
        if hasattr(self, "_sync_voice_changer_ui"):
            self._sync_voice_changer_ui()
        if hasattr(self, "_sync_karaoke_ui"):
            self._sync_karaoke_ui()
        if hasattr(self, "_sync_millionaire_ui"):
            self._sync_millionaire_ui()
