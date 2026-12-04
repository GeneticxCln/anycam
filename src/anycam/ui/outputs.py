"""Recording, streaming, the virtual camera and snapshots."""
from __future__ import annotations


import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt

from PySide6.QtWidgets import (
    QMessageBox,
)

from .. import config, crashguard, overlay, streaming
from ..engine.outputs.recorder import Recorder
from ..engine.outputs.vcam import VcamOutput
from ..pipeline import recording_codec
from .theme import STYLE  # noqa: F401
from .layout_history import LayoutHistory  # noqa: F401
from .preview import PreviewWidget, _PreviewOverlay  # noqa: F401
from .dialogs import CameraGridDialog, OverlayDialog, _slider_row  # noqa: F401


class OutputsMixin:
    """Recording, streaming, the virtual camera and snapshots."""

    def _resolved_stream_urls(self) -> list[str]:
        """Collect all active stream URLs from enabled platform toggles and manual RTMP/extra fields."""
        urls: list[str] = list(self.project.output.active_stream_urls())
        manual = self.rtmp_edit.text().strip() if hasattr(self, "rtmp_edit") else ""
        if manual and manual not in urls:
            # Manual RTMP edit takes precedence as primary if user typed directly into rtmp_edit.
            if not urls:
                urls.append(manual)
            else:
                urls.insert(0, manual)
        for extra in getattr(self.project.output, "rtmp_extra_urls", ()):
            clean = (extra or "").strip()
            if clean and clean not in urls:
                urls.append(clean)
        return urls

    def _sync_live_buttons(self) -> None:
        urls = self._resolved_stream_urls()
        count = len([u for u in urls if not streaming.validate_stream_url(u)])
        suffix = f" ({count})" if count >= 2 else ""
        label = f"Stop stream{suffix}" if self.live else f"Go Live{suffix}"
        if hasattr(self, "live_button"):
            self.live_button.setText(label)
        top_btn = getattr(self, "topbar_live_button", None)
        if top_btn is not None:
            top_btn.setText(f"Stop live{suffix}" if self.live else f"Go Live{suffix}")
        insp_btn = getattr(self, "inspector_live_button", None)
        if insp_btn is not None:
            insp_btn.setText(label)

    def toggle_live(self) -> None:
        """Start/stop publishing without touching preview or recording."""
        urls = self._resolved_stream_urls()
        url = urls[0] if urls else ""
        extras = urls[1:] if len(urls) > 1 else []
        if not self.live and not url:
            self._status("Enable and configure a streaming platform (or RTMP URL) before going live")
            tabs = getattr(self, "side_tabs", None)
            idx = getattr(self, "_stream_inspector_index", None)
            if tabs is not None and idx is not None:
                tabs.setCurrentIndex(idx)
            return
        if not self.live:
            for candidate in urls:
                problem = streaming.validate_stream_url(candidate)
                if problem:
                    self._status(f"Cannot go live: {problem}")
                    return
        self.live = not self.live
        self._sync_live_buttons()
        if self.engine is not None:
            if self.live:
                needs_audio = self._project_needs_audio()
                attach = getattr(self.engine, "attach_rtmp", None)
                can_live_attach = (
                    callable(attach)
                    and (not needs_audio or self.engine.audio_mixer is not None)
                )
                if can_live_attach and attach(url, list(extras)):
                    self._rtmp_error_shown = ""
                    target_desc = (
                        f"{len(urls)} platforms" if len(urls) > 1 else config.redact_url(url))
                    self._status(f"Publishing to {target_desc}")
                    return
                if can_live_attach and getattr(self.engine.report, "rtmp_error", ""):
                    err = self.engine.report.rtmp_error
                    self.live = False
                    self._sync_live_buttons()
                    self._status(f"Cannot go live: {err}")
                    return
                self.restart_engine()
                if self.live and self.engine is None:
                    self.live = False
                    self._sync_live_buttons()
                    return
                target_desc = (
                    f"{len(urls)} platforms" if len(urls) > 1 else config.redact_url(url))
                self._status(f"Publishing to {target_desc}")
            else:
                detach = getattr(self.engine, "detach_rtmp", None)
                if callable(detach) and detach():
                    self._rtmp_error_shown = ""
                    if hasattr(self, "update_stream_status"):
                        self.update_stream_status()
                else:
                    self.restart_engine()
                self._status("Stream stopped")
        else:
            if self.live:
                target_desc = (
                    f"{len(urls)} platforms" if len(urls) > 1 else config.redact_url(url))
                self._status(f"Will publish to {target_desc} when preview starts")
            else:
                self._status("Stream stopped")

    # --------------------------------------------------------------- engine
    def _record_path(self) -> Path:
        """Path for the current recording session (one file, no segments)."""
        if self._recording_path:
            return Path(self._recording_path)
        stamp = self._session_stamp or overlay.timestamped_name("anycam", "")
        self._session_stamp = stamp
        # A canvas resize starts a new file (see _rotate_recording): -2, -3, ...
        suffix = f"-{self._segment_index + 1}" if self._segment_index else ""
        path = (config.recordings_dir(self.project.output.record_dir)
                / f"{stamp}{suffix}.mp4")
        self._recording_path = str(path)
        return path

    def _project_needs_audio(self, recorder=None) -> bool:
        """True whenever any configured input, layer, output or recorder needs the audio mixer."""
        audio = self.project.audio
        sb = getattr(self.project, "soundboard", None)
        if (self.audio_on or bool(audio.media_file) or bool(audio.media_playlist)
                or bool(getattr(audio, "media_monitor", False))
                or bool(audio.desktop_device) or bool(audio.monitor_device)
                or bool(audio.virtual_mic)
                or bool(getattr(audio, "virtual_speaker", False))
                or bool(getattr(sb, "local_monitor", False))
                or (getattr(self, "_guest_service", None) is not None
                    and bool(getattr(self._guest_service, "running", False)))):
            return True
        if recorder is not None and getattr(recorder, "has_audio", False):
            return True
        return any(layer.kind in ("video", "phone", "guest") for layer in self.scene.layers)

    def _record_mode(self) -> tuple[int, int, int]:
        out = self.project.output
        w = int(getattr(out, "record_w", 0) or 0) or int(out.canvas_w)
        h = int(getattr(out, "record_h", 0) or 0) or int(out.canvas_h)
        fps = int(getattr(out, "record_fps", 0) or 0) or int(out.fps)
        return max(2, w // 2 * 2), max(2, h // 2 * 2), max(1, fps)

    def _start_recorder(self) -> bool:
        if self._recorder is not None:
            return True
        path = self._record_path()
        recorder = Recorder()
        audio = self._project_needs_audio()
        width, height, fps = self._record_mode()
        if not recorder.start(str(path), width, height, fps,
                              audio=audio,
                              codec=recording_codec(self.project.output.encoder)):
            self._status(f"Recording could not start: {recorder.error}")
            return False
        self._recorder = recorder
        self._recording_path = str(path)
        return True

    def _rotate_recording(self) -> None:
        """Close the current file and continue in a new one.

        One MP4 has a single picture size.  Feeding frames of another size
        into it corrupts or aborts the recording, so a resize ends the file
        (it is saved and listed) and the rebuilt canvas records into the next.
        """
        if self.engine is not None:
            self.engine.detach_recorder()
        self._finish_recorder()
        self._segment_index += 1

    def _finish_recorder(self) -> None:
        recorder = self._recorder
        if recorder is None:
            return
        self._recorder = None
        report = self._run_with_ui(recorder.stop, allow_closing=True)
        self._recording_path = ""
        if not isinstance(report, dict):
            self.log_event("recording: finalisation timed out")
            self._status("Recording finalisation timed out")
            return
        path = str(report.get("path") or "")
        if report.get("ok") and path:
            if path not in self.recording_segments:
                self.recording_segments.append(path)
            warning = str(report.get("warning") or "")
            self._status(f"Saved {path}" + (f" ({warning})" if warning else ""))
            if not getattr(self, "_closing", False) and not getattr(self, "_torn_down", False):
                self._check_recording(path, bool(report.get("finalised", True)))
        else:
            self._status(
                f"Recording failed: {report.get('error') or 'no frames'}")

    def _check_recording(self, path: str, finalised: bool) -> None:
        """Look at the file just written, say what is in it, and offer to play it."""
        from ..engine import verify

        summary = self._run_with_ui(lambda: verify.summarize_recording(path, finalised))
        if not isinstance(summary, dict):
            return
        self.last_recording_summary = summary
        self._status(verify.describe_recording(summary))
        self.log_event(verify.describe_recording(summary))
        self._offer_recording(summary)

    def _offer_recording(self, summary: dict) -> None:
        """A small notice with Play and Show in folder (not where nobody can click)."""
        from PySide6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance()
        if (getattr(self, "headless", False) or getattr(self, "_closing", False) or app is None
                or app.platformName() in ("offscreen", "minimal")):
            return
        from ..engine import verify

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information if summary["ok"] else QMessageBox.Icon.Warning)
        box.setWindowTitle("Recording saved" if summary["ok"] else "Recording problem")
        box.setText(verify.describe_recording(summary))
        play = box.addButton("Play", QMessageBox.ButtonRole.AcceptRole)
        folder = box.addButton("Show in folder", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def on_clicked(button) -> None:
            if button is play:
                self._open_recording(summary["path"], False)
            elif button is folder:
                self._open_recording(summary["path"], True)

        box.buttonClicked.connect(on_clicked)
        box.open()

    def _open_recording(self, path: str, folder: bool) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        target = str(Path(path).parent) if folder else path
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def show_vcam_hint(self, text: str) -> None:
        """Keep a dismissible hint above the preview until replaced."""
        self.vcam_hint.setText(text)
        self.vcam_hint.show()
        self.vcam_dismiss.show()
        self._status(text)

    def dismiss_vcam_hint(self) -> None:
        self.vcam_hint.hide()
        self.vcam_dismiss.hide()

    def _vcam_mode(self) -> tuple[int, int, int]:
        out = self.project.output
        w = int(getattr(out, "vcam_w", 0) or 0) or int(out.canvas_w)
        h = int(getattr(out, "vcam_h", 0) or 0) or int(out.canvas_h)
        fps = int(getattr(out, "vcam_fps", 0) or 0) or int(out.fps)
        return max(2, w // 2 * 2), max(2, h // 2 * 2), max(1, fps)

    def hold_vcam_device(self) -> bool:
        """Open the loopback node at launch so apps can select it early.

        No root prompt here: the button still runs the setup path when the
        device is missing.  The idle card in ``VcamOutput`` is what makes the
        node stream before the preview exists.
        """
        if self._vcam_output is not None and self._vcam_output.active:
            return True
        crashguard.stage("holding the virtual camera")
        device = self.project.output.vcam_device or config.loopback_device()
        width, height, fps = self._vcam_mode()
        output = VcamOutput()
        if not output.start(device, width, height, fps,
                            backend=self._vcam_backend()):
            return False
        self._vcam_output = output
        self._note_vcam_backend(output)
        return True

    def _vcam_backend(self) -> str:
        backend = str(getattr(self.project.output, "vcam_backend", "v4l2"))
        return backend if backend in ("v4l2", "pipewire", "both") else "v4l2"

    def _note_vcam_backend(self, output: VcamOutput) -> None:
        """Log what is published, and why a requested PipeWire node is not."""
        if getattr(output, "publishes_pipewire", False):
            self.log_event("virtual camera: PipeWire camera node “AnyCam” published")
        if getattr(output, "pipewire_error", ""):
            self.log_event(f"virtual camera: no PipeWire node ({output.pipewire_error})")
        self._update_vcam_note()

    def _update_vcam_note(self) -> None:
        note = getattr(self, "vcam_note", None)
        if note is None:
            return
        backend = self._vcam_backend()
        output = getattr(self, "_vcam_output", None)
        parts = []
        if backend in ("v4l2", "both"):
            parts.append("The loopback device is set up automatically on first "
                         "launch (one password prompt) and works in every app.")
        if backend in ("pipewire", "both"):
            parts.append("The PipeWire camera needs no driver, but browsers list "
                         "it only with PipeWire cameras enabled: Firefox "
                         "about:config media.webrtc.camera.allow-pipewire, "
                         "Chrome/Discord/Vesktop --enable-features=WebRtcPipeWireCamera.")
        if output is not None and output.active and getattr(output, "pipewire_error", ""):
            parts.append(f"PipeWire camera not published: {output.pipewire_error}.")
        parts.append("The camera source itself is chosen in Sources or the + menu.")
        note.setText(" ".join(parts))

    def _vcam_backend_changed(self) -> None:
        """Republish the virtual camera on the chosen backend(s) right away."""
        value = str(self.vcam_backend_combo.currentData() or "v4l2")
        if value == self._vcam_backend():
            return
        self.project.output.vcam_backend = value
        self._mark_dirty()
        output = self._vcam_output
        if output is not None and output.active:
            if self.engine is not None:
                self.engine.detach_vcam()
            self._finish_vcam_output()
            if value in ("v4l2", "both"):
                self.setup_vcam_if_needed()
            if self.hold_vcam_device() and self.vcam_on and self.engine is not None:
                self.engine.attach_vcam(self._vcam_output)
            if getattr(self._vcam_output, "publishes_v4l2", False):
                self.ensure_vcam_visible()
        self._update_vcam_note()
        self._status(f"Virtual camera: {self.vcam_backend_combo.currentText()}")

    def setup_vcam_if_needed(self) -> bool:
        """Offer the one-time system setup that makes Discord see AnyCam.

        Runs at launch, before the device is held (a reload needs it closed).
        One password prompt installs the driver settings permanently; every
        later launch is ready with no prompt.  True when the camera is ready.
        """
        if self._vcam_backend() == "pipewire":
            # A PipeWire node needs no kernel module and no root.
            return True
        dev = self.project.output.vcam_device or config.loopback_device()
        reason = config.vcam_setup_needed(dev)
        if not reason:
            return True
        self.log_event(f"virtual camera setup needed: {reason}")
        if self.headless:
            return False
        answer = QMessageBox.question(
            self, "Set up the virtual camera",
            "Discord, Vesktop, Chrome and other apps cannot see AnyCam's "
            f"virtual camera yet: {reason}.\n\n"
            "AnyCam can fix this once, for good. It installs the camera "
            "driver settings and reloads the driver; your password is asked "
            "one time. After that the camera is ready whenever AnyCam is "
            "open.\n\nSet it up now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if answer != QMessageBox.StandardButton.Yes:
            self._status("Virtual camera not set up: Discord will not list AnyCam")
            return False
        self._status("Setting up the virtual camera…")
        timed_out = object()
        try:
            error = self._run_with_ui(
                lambda: config.setup_vcam_system(dev),
                timeout=185.0, on_timeout=timed_out)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            error = str(exc)
        if error is timed_out:
            error = "the virtual camera setup timed out waiting for authorization"
        if error:
            self.log_event(f"virtual camera setup failed: {error}")
            QMessageBox.warning(self, "Virtual camera", f"The setup did not finish:\n{error}")
            return False
        self.log_event("virtual camera set up permanently (exclusive_caps=1)")
        self._status("Virtual camera ready: select AnyCam in Discord")
        return True

    def ensure_vcam_visible(self, device: str | None = None) -> None:
        """Make Chromium-based apps list the node AnyCam is feeding.

        ``exclusive_caps=1`` only advertises capture while a writer streams,
        but udev caches the capabilities from device-add time.  Without a
        change event Discord, Vesktop and Chrome keep skipping AnyCam even
        though the module parameter is correct.  This runs once per device and
        only asks for authorization when the cached value is actually wrong.
        """
        if self._vcam_backend() == "pipewire":
            return
        dev = (device or self.project.output.vcam_device
               or config.loopback_device())
        if dev in self._vcam_udev_attempted:
            return
        if config.vcam_exclusive_caps() is not True:
            return
        caps = config.vcam_udev_capabilities(dev)
        if caps is None or "capture" in caps:
            return
        self._vcam_udev_attempted.add(dev)
        result = self._vcam_udev_result = {}
        self._vcam_udev_timer.start()

        def run() -> None:
            # exclusive_caps only advertises capture once a buffer is flowing;
            # give the idle feed a moment to reach v4l2sink before rewiring.
            time.sleep(0.5)
            try:
                result["error"] = config.refresh_vcam_udev(dev)
            except Exception as exc:  # noqa: BLE001 - a hint must not crash the GUI
                result["error"] = str(exc)

        self._vcam_udev_thread = threading.Thread(
            target=run, name="anycam-vcam-udev", daemon=True)
        self._vcam_udev_thread.start()

    def _vcam_udev_poll(self) -> None:
        thread = self._vcam_udev_thread
        if thread is not None and thread.is_alive():
            return
        self._vcam_udev_timer.stop()
        error = str(self._vcam_udev_result.get("error") or "")
        if error:
            self.log_event(
                "virtual camera: Chromium visibility refresh failed — "
                f"{error}")
            return
        self.log_event(
            "virtual camera: announced to Chromium apps (Discord, Chrome)")
        if hasattr(self, "_refresh_diag_state"):
            self._refresh_diag_state()

    def feed_held_vcam(self) -> bool:
        """Make the device held at launch follow the canvas automatically.

        The "Virtual camera ready / start the preview" card is only a
        placeholder: once the engine exists, the held node should show the
        composed scene without a second button press.  The button still turns
        the feed off again.
        """
        output = self._vcam_output
        if output is None or not output.active:
            return False
        self.vcam_on = True
        if hasattr(self, "vcam_button"):
            self.vcam_button.setText("Virtual camera: on")
        if self.engine is not None and not self.engine.attach_vcam(output):
            self._status(self.engine.report.vcam_error
                         or "Virtual camera could not start")
            return False
        return True

    def enable_held_vcam(self) -> bool:
        """Alias for :meth:`feed_held_vcam` kept for callers and tests."""
        return self.feed_held_vcam()

    def note_vcam_consumers(self) -> None:
        """Warn about apps that opened the node before AnyCam fed it.

        That open fails with EIO and the app shows nothing until it re-opens
        the camera; nothing outside the app can repair it.
        """
        output = self._vcam_output
        if output is None or not output.device:
            return
        names = config.vcam_consumers(output.device)
        if not names:
            return
        label = ", ".join(names[:2]) + ("…" if len(names) > 2 else "")
        self.show_vcam_hint(
            f"{label} already had {Path(output.device).name} open before AnyCam "
            "started feeding it. If it shows no picture, re-select “AnyCam” "
            "in that app's camera list.")

    def _start_vcam_output(self, setup: bool = False) -> bool:
        device = self.project.output.vcam_device or config.loopback_device()
        width, height, fps = self._vcam_mode()
        output = self._vcam_output
        if output is not None and output.active:
            matches = getattr(output, "matches", None)
            serves = (matches(device, self._vcam_backend()) if callable(matches)
                      else output.device == device)
            if not output.error and serves:
                # Keep the node open while the canvas changes.  OBS's Linux
                # virtual camera is a separate output with one fixed mode;
                # reopening v4l2sink for every canvas resize kills the handle
                # Discord is reading.  The engine tap scales into this mode.
                if self._vcam_canvas_size != (width, height):
                    self._vcam_canvas_size = (width, height)
                    out_w = int(getattr(output, "width", width))
                    out_h = int(getattr(output, "height", height))
                    if (out_w, out_h) != (width, height):
                        self.log_event(
                            f"virtual camera: canvas {width}×{height} scaled to "
                            f"{out_w}×{out_h}")
                return True
            # A sink error leaves the pipeline object alive but dead; a
            # changed device needs new caps.  Only those justify a reopen.
            output.stop()
            self._vcam_output = None
        output = VcamOutput()
        backend = self._vcam_backend()
        if setup and backend != "pipewire" and not Path(device).exists():
            # Creating the device asks polkit, which can take a minute; run the
            # start off the UI thread so the window stays alive meanwhile.
            started = self._run_with_ui(
                lambda: output.start(device, width, height, fps, setup=True,
                                     backend=backend),
                timeout=65.0)
        else:
            started = output.start(device, width, height, fps,
                                   setup=setup and backend != "pipewire",
                                   backend=backend)
        if not started:
            self.log_event(
                f"virtual camera: {output.error or 'could not start'}")
            self._status(output.error or "Virtual camera could not start")
            return False
        self._vcam_output = output
        self._vcam_canvas_size = (width, height)
        out_w = int(getattr(output, "width", width))
        out_h = int(getattr(output, "height", height))
        if (out_w, out_h) != (width, height):
            self.log_event(
                f"virtual camera: canvas {width}×{height} scaled to "
                f"{out_w}×{out_h}")
        self._note_vcam_backend(output)
        if not self.headless and getattr(output, "publishes_v4l2", True):
            self.ensure_vcam_visible(device)
        if bool(getattr(self.project.output, "vcam_on_demand", False)):
            self._sync_vcam_consumer_monitor()
        return True

    def _recover_vcam(self) -> bool:
        """Repair a virtual camera that dropped while the canvas kept running.

        A v4l2sink error only kills that output pipeline; it is not the user
        turning the camera off.  Flipping ``vcam_on`` in response made every
        later rebuild build without the tap, so the held node sat on the dark
        "ready" card and Discord showed a black camera until the button was
        pressed again.  Rebuild the output and reattach it instead, throttled
        so a device that stays unavailable does not spin the GUI thread.
        """
        if not self.vcam_on or self.engine is None:
            return False
        now = time.monotonic()
        if now - self._vcam_retry_at < 2.0:
            return False
        self._vcam_retry_at = now
        output = self._vcam_output
        if output is not None and (not output.active or output.error):
            self.log_event(
                f"virtual camera: rebuilding output after "
                f"{output.error or 'sink stopped'}")
            self._finish_vcam_output()
            output = None
        if output is None:
            if not self._start_vcam_output(setup=False):
                return False
            output = self._vcam_output
        if output is None:
            return False
        if not self.engine.attach_vcam(output):
            self.log_event(
                f"virtual camera: reattach failed "
                f"({self.engine.report.vcam_error or 'no canvas tap'})")
            return False
        self._vcam_error_shown = ""
        self.vcam_button.setText("Virtual camera: on")
        self.log_event("virtual camera: recovered and re-attached to the canvas")
        self._status("Virtual camera re-attached to the canvas")
        return True

    def _vcam_extra_changed(self, *_args) -> None:
        edit = getattr(self, "vcam_extra_edit", None)
        if edit is not None:
            self.project.output.vcam_extra_devices = [
                part.strip() for part in edit.text().split(",") if part.strip()
            ]
        spin = getattr(self, "vcam_pw_count", None)
        if spin is not None:
            self.project.output.vcam_pipewire_count = max(1, min(4, int(spin.value())))
        self._mark_dirty()
        if self.vcam_on and self.engine is not None:
            self._sync_extra_vcams()

    def _sync_extra_vcams(self) -> None:
        """Start/stop additional virtual camera outputs alongside the primary one."""
        self._stop_extra_vcams()
        if not self.vcam_on:
            return
        # Match the primary vcam's active negotiated mode so _on_vcam_sample()
        # buffers never fail negotiation on extra outputs after a resolution change.
        primary = getattr(self, "_vcam_output", None)
        if primary is not None and getattr(primary, "width", 0) and getattr(primary, "height", 0):
            width = int(primary.width)
            height = int(primary.height)
            fps = int(getattr(primary, "fps", 0) or self._vcam_mode()[2])
        else:
            width, height, fps = self._vcam_mode()
        backend = self._vcam_backend()
        primary_dev = self.project.output.vcam_device or config.loopback_device()
        outputs: list[VcamOutput] = []
        if backend in ("v4l2", "both"):
            for dev in getattr(self.project.output, "vcam_extra_devices", ()):
                if not dev or dev == primary_dev:
                    continue
                extra = VcamOutput()
                if extra.start(dev, width, height, fps, setup=False, backend="v4l2"):
                    outputs.append(extra)
                else:
                    self.log_event(f"extra virtual camera {dev}: {extra.error or 'unavailable'}")
        if backend in ("pipewire", "both"):
            count = max(1, min(4, int(getattr(self.project.output, "vcam_pipewire_count", 1))))
            for idx in range(2, count + 1):
                extra = VcamOutput()
                if extra.start("", width, height, fps, setup=False, backend="pipewire",
                               node_name=f"anycam-{idx}", description=f"AnyCam {idx}"):
                    outputs.append(extra)
                else:
                    self.log_event(f"extra PipeWire camera {idx}: {extra.error or 'unavailable'}")
        self._extra_vcam_outputs = outputs
        if self.engine is not None and hasattr(self.engine, "attach_extra_vcams"):
            self.engine.attach_extra_vcams(outputs)

    def _stop_extra_vcams(self) -> None:
        extras = list(getattr(self, "_extra_vcam_outputs", ()))
        self._extra_vcam_outputs = []
        if self.engine is not None and hasattr(self.engine, "detach_extra_vcams"):
            self.engine.detach_extra_vcams()
        for out in extras:
            try:
                out.stop()
            except Exception:  # noqa: BLE001
                pass

    def _finish_vcam_output(self) -> None:
        self._stop_vcam_consumer_monitor()
        self._stop_extra_vcams()
        output = self._vcam_output
        self._vcam_output = None
        self._vcam_canvas_size = None
        if output is None:
            return
        report = self._run_with_ui(output.stop, allow_closing=True) or {}
        if isinstance(report, dict) and report.get("error"):
            self._status(str(report["error"]))

    # ---------------------------------------- session-owned virtual microphone
    def _start_vmic_output(self) -> bool:
        """Start (or reuse) the persistent virtual microphone node across rebuilds."""
        from ..engine.outputs.vmic import VirtualMicOutput

        audio = self.project.audio
        desc = str(getattr(audio, "virtual_mic_name", "") or "").strip() or "AnyCam Microphone"
        channels = 1 if int(getattr(audio, "virtual_mic_channels", 2) or 2) == 1 else 2
        output = getattr(self, "_vmic_output", None)
        if output is not None and output.matches(desc, channels):
            return True
        if output is None:
            output = VirtualMicOutput()
            self._vmic_output = output
        return output.start(desc, channels=channels)

    def _finish_vmic_output(self) -> None:
        output = getattr(self, "_vmic_output", None)
        self._vmic_output = None
        if output is None:
            return
        try:
            output.stop()
        except Exception:  # noqa: BLE001
            pass

    def toggle_virtual_mic(self, enabled: bool | None = None) -> bool:
        """Turn the persistent virtual microphone on/off live with zero canvas rebuild."""
        audio = self.project.audio
        target = (not bool(audio.virtual_mic)) if enabled is None else bool(enabled)
        audio.virtual_mic = target
        self._mark_dirty()
        if hasattr(self, "virtual_mic_check"):
            self.virtual_mic_check.blockSignals(True)
            self.virtual_mic_check.setChecked(target)
            self.virtual_mic_check.blockSignals(False)
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()
        if self.engine is None:
            if not target:
                self._finish_vmic_output()
            return target
        if not target:
            if hasattr(self.engine, "detach_vmic"):
                self.engine.detach_vmic()
            self._finish_vmic_output()
            self._status("Virtual microphone off")
            return False
        if not self._start_vmic_output():
            err = self._vmic_output.error if self._vmic_output is not None else "could not start virtual microphone"
            if getattr(self.engine, "report", None) is not None:
                self.engine.report.virtual_mic = ""
                self.engine.report.virtual_mic_error = err
            self._status(f"Virtual microphone unavailable: {err}")
            return False
        if getattr(self.engine, "audio_mixer", None) is not None and hasattr(self.engine, "attach_vmic"):
            if self.engine.attach_vmic(self._vmic_output):
                self._status(f"Virtual microphone live: {self._vmic_output.description}")
                return True
        self.restart_engine()
        return True

    def _apply_virtual_mic_settings(self, *, device_changed: bool = False) -> None:
        """Apply virtual mic route/name/channel edits live without rebuilding the canvas."""
        if not self.project.audio.virtual_mic or self.engine is None:
            return
        if device_changed:
            if hasattr(self.engine, "detach_vmic"):
                self.engine.detach_vmic()
            if not self._start_vmic_output():
                err = self._vmic_output.error if self._vmic_output is not None else "could not restart virtual mic"
                if getattr(self.engine, "report", None) is not None:
                    self.engine.report.virtual_mic = ""
                    self.engine.report.virtual_mic_error = err
                return
        elif self._vmic_output is None or not self._vmic_output.active:
            if not self._start_vmic_output():
                return
        if getattr(self.engine, "audio_mixer", None) is not None and hasattr(self.engine, "attach_vmic"):
            self.engine.attach_vmic(self._vmic_output)
        else:
            self.restart_engine()

    # ---------------------------------------- session-owned virtual speaker
    def _start_vspeaker_bus(self) -> bool:
        """Start (or reuse) the persistent opt-in virtual speaker sink across rebuilds."""
        from ..engine.outputs.vspeaker import VIRTUAL_SPEAKER_NAME, VirtualSpeakerBus

        audio = self.project.audio
        desc = str(getattr(audio, "virtual_speaker_name", "") or "").strip() or VIRTUAL_SPEAKER_NAME
        target = str(getattr(audio, "virtual_speaker_output_device", "") or "").strip()
        # Avoid double-monitoring if Master Monitor is already playing the mix locally
        hear_locally = bool(getattr(audio, "virtual_speaker_hear_locally", True)) and not bool(audio.monitor_device)
        bus = getattr(self, "_vspeaker_bus", None)
        if bus is not None and bus.matches(desc, target, hear_locally):
            return True
        if bus is None:
            bus = VirtualSpeakerBus()
            self._vspeaker_bus = bus
        return bus.start(desc, target_sink=target, hear_locally=hear_locally)

    def _finish_vspeaker_bus(self) -> None:
        bus = getattr(self, "_vspeaker_bus", None)
        self._vspeaker_bus = None
        if bus is None:
            return
        try:
            bus.stop(restore_apps=True)
        except Exception:  # noqa: BLE001
            pass

    def toggle_virtual_speaker(self, enabled: bool | None = None) -> bool:
        """Toggle the opt-in Virtual Speaker bus on/off."""
        audio = self.project.audio
        target = (not bool(getattr(audio, "virtual_speaker", False))) if enabled is None else bool(enabled)
        audio.virtual_speaker = target
        self._mark_dirty()
        if hasattr(self, "virtual_speaker_check"):
            self.virtual_speaker_check.blockSignals(True)
            self.virtual_speaker_check.setChecked(target)
            self.virtual_speaker_check.blockSignals(False)
        if hasattr(self, "_sync_dock_audio_controls"):
            self._sync_dock_audio_controls()
        if self.engine is None:
            if not target:
                self._finish_vspeaker_bus()
            if hasattr(self, "_refresh_vspeaker_apps"):
                self._refresh_vspeaker_apps()
            return target
        if not target:
            self._finish_vspeaker_bus()
            self.restart_engine()
            if hasattr(self, "_refresh_vspeaker_apps"):
                self._refresh_vspeaker_apps()
            self._status("Virtual speaker off (routed apps restored)")
            return False
        if not self._start_vspeaker_bus():
            err = self._vspeaker_bus.error if self._vspeaker_bus is not None else "could not start virtual speaker"
            if getattr(self.engine, "report", None) is not None:
                self.engine.report.virtual_speaker = ""
                self.engine.report.virtual_speaker_error = err
            self._status(f"Virtual speaker unavailable: {err}")
            return False
        self.restart_engine()
        if hasattr(self, "_refresh_vspeaker_apps"):
            self._refresh_vspeaker_apps()
        self._status(f"Virtual speaker live: {self._vspeaker_bus.description}")
        return True

    # ---------------------------------------- on-demand loopback wake/sleep
    def _sync_vcam_consumer_monitor(self) -> None:
        """Start or stop watching v4l2loopback consumer apps when on-demand mode is enabled."""
        from ..engine.outputs.loopback_watch import LoopbackConsumerMonitor

        wanted = (
            bool(getattr(self.project.output, "vcam_on_demand", False))
            and not getattr(self, "headless", False)
            and not getattr(self, "_closing", False)
        )
        if not wanted:
            self._stop_vcam_consumer_monitor()
            return
        device = self.project.output.vcam_device or config.loopback_device()
        current = getattr(self, "_vcam_consumer_monitor", None)
        if current is not None and current.device == device:
            return
        self._stop_vcam_consumer_monitor()
        self._vcam_consumer_count = 0
        self._vcam_idle_since = 0.0
        self._vcam_consumer_dirty = False
        monitor = LoopbackConsumerMonitor(device, self._on_vcam_consumer_event)
        monitor.start()
        self._vcam_consumer_monitor = monitor
        timer = getattr(self, "_vcam_on_demand_timer", None)
        if timer is None:
            from PySide6.QtCore import QTimer
            timer = self._vcam_on_demand_timer = QTimer(self)
            timer.timeout.connect(self._poll_vcam_on_demand)
        if not timer.isActive():
            timer.start(400)

    def _stop_vcam_consumer_monitor(self) -> None:
        timer = getattr(self, "_vcam_on_demand_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        monitor = getattr(self, "_vcam_consumer_monitor", None)
        self._vcam_consumer_monitor = None
        self._vcam_consumer_dirty = False
        self._vcam_idle_since = 0.0
        if monitor is not None:
            monitor.stop()

    def _on_vcam_consumer_event(self, count: int) -> None:
        """Called on the watcher thread when external consumer count changes."""
        self._vcam_consumer_count = max(0, int(count))
        self._vcam_consumer_dirty = True

    def _poll_vcam_on_demand(self) -> None:
        """Apply on-demand wake/sleep decisions safely on the Qt GUI thread."""
        if not bool(getattr(self.project.output, "vcam_on_demand", False)):
            return
        if getattr(self, "_closing", False) or getattr(self, "_ui_blocked", 0):
            return
        count = int(getattr(self, "_vcam_consumer_count", 0))
        if getattr(self, "_vcam_consumer_dirty", False):
            self._vcam_consumer_dirty = False
            self.log_event(f"virtual camera consumers: {count}")
        if count > 0:
            self._vcam_idle_since = 0.0
            if self.engine is None and self.vcam_on:
                self.log_event("virtual camera consumer connected: waking capture engine")
                self.start_engine()
        else:
            # Only sleep automatically while hidden in the tray (never interrupt an open studio).
            in_tray = (not self.isVisible()) or self.isMinimized()
            if (in_tray and self.engine is not None and not self.recording and not self.live):
                now = time.monotonic()
                if not getattr(self, "_vcam_idle_since", 0.0):
                    self._vcam_idle_since = now
                elif now - self._vcam_idle_since >= 2.5:
                    self._vcam_idle_since = 0.0
                    self.log_event("virtual camera idle in tray: sleeping capture engine")
                    self.stop_engine()
            else:
                self._vcam_idle_since = 0.0

    def toggle_record(self) -> None:
        if self.recording:
            self.recording = False
            self.record_button.setText("Record")
            if self.engine is not None:
                self.engine.detach_recorder()
            self._finish_recorder()
            return
        try:
            rec_dir = config.recordings_dir(self.project.output.record_dir)
        except OSError as exc:
            self._status(f"Recording not started: folder unavailable ({exc})")
            return
        problem = config.disk_guard(rec_dir, self.project.output.record_min_free_mb)
        if problem:
            self._status(f"Recording not started: {problem}")
            return
        self.recording = True
        self._segment_index = 0
        self.recording_segments = []
        self._session_stamp = overlay.timestamped_name("anycam", "")
        self._recording_path = ""
        self.record_button.setText("Stop recording")
        if self.engine is not None:
            if not self._start_recorder():
                self.recording = False
                self.record_button.setText("Record")
                return
            tap_codec = self.engine.record_codec()
            if tap_codec is not None and tap_codec != self._recorder.codec:
                # The encoder in the running canvas was chosen before the
                # encoder setting changed; only a rebuild can switch codec.
                self.restart_engine()
                if self.engine is not None:
                    self._status(f"Recording to {self._recording_path}")
                return
            if not self.engine.attach_recorder(self._recorder):
                self.recording = False
                self.record_button.setText("Record")
                self._finish_recorder()
                self._status("Recording could not attach to the running canvas")
                return
            self._status(f"Recording to {self._recording_path}")
        elif not self._start_recorder():
            self.recording = False
            self.record_button.setText("Record")
        else:
            self._status(f"Recording to {self._recording_path}")

    DISK_CHECK_EVERY_S = 5.0

    def check_disk_guard(self, now: float | None = None) -> bool:
        """Stop a recording that is about to fill the disk; True when it did."""
        import time as _time

        now = _time.monotonic() if now is None else now
        if not self.recording or now - getattr(self, "_disk_checked", 0.0) < self.DISK_CHECK_EVERY_S:
            return False
        self._disk_checked = now
        try:
            rec_dir = config.recordings_dir(self.project.output.record_dir)
        except OSError as exc:
            self.toggle_record()
            self._status(f"Recording stopped: folder unavailable ({exc})")
            return True
        problem = config.disk_guard(rec_dir, self.project.output.record_min_free_mb)
        if not problem:
            return False
        self.toggle_record()
        self._status(f"Recording stopped and saved: {problem}")
        self.log_event(f"recording stopped by the disk guard: {problem}")
        return True

    def toggle_vcam(self) -> None:
        self.vcam_on = not self.vcam_on
        # The user's choice, kept for the next launch (a failed start below
        # clears ``vcam_on`` but is not a choice).
        if self.project.output.vcam_enabled != self.vcam_on:
            self.project.output.vcam_enabled = self.vcam_on
            self._mark_dirty()
        self.vcam_button.setText("Virtual camera: on" if self.vcam_on else "Virtual camera")
        self.project.output.vcam_device = (self.vcam_edit.text().strip()
                                           or config.loopback_device())
        if not self.vcam_on:
            self._stop_extra_vcams()
            if self.engine is not None:
                self.engine.detach_vcam()
            # The node stays open with the idle card so the next application
            # can select it without waiting for the preview.
            return
        if self.engine is None:
            # A loopback writer with no canvas has nothing to push: the sink
            # never starts streaming, so a consumer that opens the device gets
            # EIO and no camera at all.  The button starts the preview it
            # needs instead of leaving an empty device behind.
            self.start_engine()
            if self.engine is not None and self.vcam_on:
                return
            self.vcam_on = False
            self.vcam_button.setText("Virtual camera")
            self._finish_vcam_output()
            return
        # Clicking the button is a request to use the virtual camera, so use
        # the same pkexec setup path as an engine start.  Without setup=True a
        # missing v4l2loopback device only produced a modprobe instruction.
        if not self._start_vcam_output(setup=True):
            self.vcam_on = False
            self.vcam_button.setText("Virtual camera")
            return
        if not self.engine.attach_vcam(self._vcam_output):
            self.vcam_on = False
            self.vcam_button.setText("Virtual camera")
            self._finish_vcam_output()
            return
        self._sync_extra_vcams()

    def snapshot(self) -> None:
        image = self.preview.image
        if self.preview.gpu_live and self.preview.video_view is not None:
            # The GPU preview has no CPU frame: read back what it shows, at
            # the size it shows it (the image preview saved its preview-size
            # frame too).
            view = self.preview.video_view
            grabbed = view.grabFramebuffer()
            # The framebuffer is in device pixels but may not say so
            # (devicePixelRatio 1.0 on a 1.5x screen): scale by the width.
            ratio = grabbed.width() / max(1, view.width())
            rect = self.preview.canvas_rect()
            image = grabbed.copy(int(rect.x() * ratio), int(rect.y() * ratio),
                                 int(rect.width() * ratio), int(rect.height() * ratio))
        if image is None or image.isNull():
            self._status("No frame to snapshot")
            return
        try:
            path = config.recordings_dir(self.project.output.record_dir) / overlay.timestamped_name("anycam-snapshot", ".png")
        except OSError as exc:
            self._status(f"Snapshot failed: {exc}")
            return
        # QImage.save reports failure (unwritable folder, full disk) only
        # through its result; the status bar claimed success regardless.
        if not image.save(str(path)):
            self._status(f"Snapshot could not be written to {path}")
            return
        self._status(f"Snapshot saved to {path}")
