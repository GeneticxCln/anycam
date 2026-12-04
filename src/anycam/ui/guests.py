"""Host-side Remote Guests lifecycle, scene integration, and UI actions."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from ..guest_dialog import RemoteGuestsDialog
from ..model import Layer, new_id

# Non-overlapping PiP slots for up to 8 simultaneous remote guests.
_MULTI_GUEST_SLOTS: tuple[tuple[float, float, float, float], ...] = (
    (0.58, 0.05, 0.38, 0.38),   # Guest 1: top-right
    (0.58, 0.47, 0.38, 0.38),   # Guest 2: bottom-right
    (0.04, 0.47, 0.38, 0.38),   # Guest 3: bottom-left
    (0.04, 0.05, 0.38, 0.38),   # Guest 4: top-left
    (0.31, 0.05, 0.38, 0.38),   # Guest 5: top-center
    (0.31, 0.47, 0.38, 0.38),   # Guest 6: bottom-center
    (0.04, 0.26, 0.38, 0.38),   # Guest 7: mid-left
    (0.58, 0.26, 0.38, 0.38),   # Guest 8: mid-right
)


class GuestsMixin:
    """Manages the Remote Guests WebRTC signaling service and native guest layers."""

    def _guest_link(self, *, quiet: bool = False):
        """Return the running ``GuestService``, starting it on first use."""
        if self._guest_service is not None and self._guest_service.running:
            return self._guest_service
        from ..guests.server import default_guest_service

        cfg = self.project.guests
        service = self._guest_service or default_guest_service(
            on_event=self._guest_events.event.emit,
            port=int(cfg.port),
            public_url=cfg.public_url,
            stun_url=cfg.stun_url,
            turn_url=cfg.turn_url,
            turn_username=cfg.turn_username,
            turn_credential=cfg.turn_credential,
            ice_transport_policy=cfg.ice_transport_policy,
            max_guests=int(cfg.max_guests),
            invite_ttl_s=float(cfg.invite_ttl_minutes) * 60.0,
            return_video_enabled=cfg.return_video != "off",
            return_audio_enabled=bool(cfg.return_audio),
            panel_audio=bool(getattr(cfg, "panel_audio", True)),
        )
        try:
            service.start()
        except Exception as exc:  # noqa: BLE001
            self.log_event(f"guests: {exc}")
            if quiet or self.headless:
                self._status(f"Remote Guests unavailable: {exc}")
            else:
                QMessageBox.warning(
                    self, "Remote Guests",
                    f"Could not start the Remote Guests server:\n{exc}")
            return None
        self._guest_service = service
        self._start_guest_health_timer()
        self._sync_guest_return_feeds()
        self.log_event(f"guests: listening on {service.base_url()}")
        return service

    def _start_guest_health_timer(self) -> None:
        timer = getattr(self, "_guest_health_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(2500)
            timer.timeout.connect(self._poll_guest_health)
            self._guest_health_timer = timer
        if not timer.isActive():
            timer.start()

    def _poll_guest_health(self) -> None:
        service = self._guest_service
        if service is not None and service.running:
            service.check_peer_health()

    def _apply_guest_config(self) -> None:
        """Push ``project.guests`` settings to the running service and engine."""
        service = self._guest_service
        cfg = self.project.guests
        if service is not None:
            service.configure(
                public_url=cfg.public_url,
                stun_url=cfg.stun_url,
                turn_url=cfg.turn_url,
                turn_username=cfg.turn_username,
                turn_credential=cfg.turn_credential,
                ice_transport_policy=cfg.ice_transport_policy,
                max_guests=int(cfg.max_guests),
                invite_ttl_s=float(cfg.invite_ttl_minutes) * 60.0,
                return_video_enabled=cfg.return_video != "off",
                return_audio_enabled=bool(cfg.return_audio),
                panel_audio=bool(getattr(cfg, "panel_audio", True)),
            )
            for info in service.store.list_sessions(include_terminal=False):
                service.set_host_controls(
                    info["guest_id"],
                    send_host_video=cfg.return_video != "off",
                    send_host_audio=bool(cfg.return_audio),
                )
        self._sync_guest_return_feeds()

    def _sync_guest_return_feeds(self) -> None:
        """Attach or pause host return video & mix-minus audio taps based on active guests."""
        engine = self.engine
        service = self._guest_service
        if engine is None or service is None:
            return
        sessions = service.store.list_sessions(include_terminal=False)
        has_active = any(s["state"] != "waiting" for s in sessions)
        cfg = self.project.guests
        if not has_active:
            if hasattr(engine, "drop_guest_return_video"):
                engine.drop_guest_return_video()
            if hasattr(engine, "drop_guest_return_audio"):
                engine.drop_guest_return_audio()
            return
        if hasattr(engine, "ensure_guest_return_video"):
            ret_ch = engine.ensure_guest_return_video(cfg.return_video)
            service.set_return_video_channel(ret_ch)
        if cfg.return_audio and hasattr(engine, "ensure_guest_return_audio"):
            engine.ensure_guest_return_audio()
        elif hasattr(engine, "drop_guest_return_audio"):
            engine.drop_guest_return_audio()

    def open_remote_guests(self) -> RemoteGuestsDialog | None:
        """Open (or raise) the Remote Guests host control dialog."""
        service = self._guest_link()
        if service is None:
            return None
        dlg = self._guest_dialog
        if dlg is not None:
            try:
                dlg.refresh()
                dlg.show()
                dlg.raise_()
                dlg.activateWindow()
                return dlg
            except RuntimeError:
                self._guest_dialog = None
        dlg = RemoteGuestsDialog(self, service, self)
        self._guest_dialog = dlg
        dlg.finished.connect(lambda _res=0, d=dlg: self._guest_dialog_closed(d))
        if not self.headless:
            dlg.show()
        return dlg

    def _guest_dialog_closed(self, dialog) -> None:
        if self._guest_dialog is dialog:
            self._guest_dialog = None
        delete = getattr(dialog, "deleteLater", None)
        if callable(delete):
            delete()

    def _stop_guest_link(self) -> None:
        timer = getattr(self, "_guest_health_timer", None)
        if timer is not None:
            timer.stop()
        dlg, self._guest_dialog = self._guest_dialog, None
        if dlg is not None:
            try:
                dlg.close()
            except Exception:  # noqa: BLE001
                pass
        service, self._guest_service = self._guest_service, None
        if service is not None:
            service.stop()

    def _guest_display_name(self, guest_id: str) -> str:
        service = self._guest_service
        if service is not None:
            sess = service.store.get(guest_id)
            if sess is not None:
                return sess.name
        return guest_id or "Guest"

    def _next_guest_box(self) -> tuple[float, float, float, float]:
        """Fill the first empty slot of the active multi-slot layout, else pick a PiP slot."""
        from ..layouts import layout_preset

        preset = layout_preset(getattr(self.scene, "layout", ""))
        if preset is not None and len(preset.boxes) > 1:
            slot_fn = getattr(self, "_slot_layers", None)
            if callable(slot_fn):
                filled = slot_fn(preset)
                for idx, sbox in enumerate(preset.boxes):
                    if idx not in filled:
                        return sbox
            else:
                used = {tuple(round(v, 4) for v in layer.box) for layer in self.scene.layers}
                for sbox in preset.boxes:
                    if tuple(round(v, 4) for v in sbox) not in used:
                        return sbox
        occupied = [layer.box for layer in self.scene.layers if layer.kind == "guest"]
        for slot in _MULTI_GUEST_SLOTS:
            if not any(
                abs(box[0] - slot[0]) < 0.05 and abs(box[1] - slot[1]) < 0.05
                for box in occupied
            ):
                return slot
        return _MULTI_GUEST_SLOTS[len(occupied) % len(_MULTI_GUEST_SLOTS)]

    # -------------------------------------------------------- host actions
    def ensure_guest_layer(self, guest_id: str, *, box=None) -> Layer | None:
        """Add (or select) the native ``kind='guest'`` layer for ``guest_id`` without rebuild."""
        for existing in self.scene.layers:
            if existing.kind == "guest" and existing.source == guest_id:
                self.preview.select_layer(existing.id)
                return existing
        name = f"{self._guest_display_name(guest_id)} (Guest)"
        default_box = box or self._next_guest_box()
        layer = Layer(new_id("layer"), "guest", name, source=guest_id, box=default_box, z=0)
        self.scene.add_layer(layer)
        self._refresh_layers()
        self.preview.select_layer(layer.id)
        self._mark_dirty()
        if self.engine is not None:
            if (getattr(self.engine, "audio_mixer", None) is None
                    and (not getattr(self, "headless", False)
                         or getattr(self, "recording", False)
                         or getattr(self, "live", False))):
                # Camera-only scenes may have started without an audio mixer;
                # rebuild in live/interactive sessions so the guest's audio joins the mix.
                self.restart_engine()
            else:
                attached = self.engine.add_layer(layer)
                if not attached:
                    self.restart_engine()
        return layer

    def _remove_guest_layers(self, guest_id: str) -> int:
        """Cleanly detach and remove all scene layers belonging to ``guest_id`` without rebuild."""
        removed = 0
        for scene in self.project.scenes:
            targets = [layer for layer in scene.layers
                       if layer.kind == "guest" and layer.source == guest_id]
            for layer in targets:
                if scene is self.scene and self.engine is not None:
                    self.engine.detach_layer(layer.id, pin=False)
                scene.remove_layer(layer.id)
                removed += 1
        if removed:
            self._refresh_layers()
            self._mark_dirty()
        return removed

    def accept_remote_guest(self, guest_id: str) -> bool:
        service = self._guest_service
        if service is None:
            return False
        # Prepare return feeds BEFORE accepting so the host feed is ready the instant ICE connects.
        if self.engine is not None:
            cfg = self.project.guests
            if hasattr(self.engine, "ensure_guest_return_video"):
                ret_ch = self.engine.ensure_guest_return_video(cfg.return_video)
                service.set_return_video_channel(ret_ch)
            if cfg.return_audio and hasattr(self.engine, "ensure_guest_return_audio"):
                self.engine.ensure_guest_return_audio()
        session = service.accept_guest(guest_id)
        if session is None:
            return False
        if self.project.guests.auto_add_layer:
            self.ensure_guest_layer(guest_id)
        self._status(f"Accepted remote guest: {session.name}")
        if self._guest_dialog is not None:
            self._guest_dialog.refresh()
        return True

    def reject_remote_guest(self, guest_id: str) -> bool:
        service = self._guest_service
        if service is None:
            return False
        session = service.reject_guest(guest_id)
        if session is None:
            return False
        self._status(f"Declined remote guest: {session.name}")
        if self._guest_dialog is not None:
            self._guest_dialog.refresh()
        return True

    def disconnect_remote_guest(self, guest_id: str) -> bool:
        service = self._guest_service
        if service is None:
            return False
        session = service.disconnect_guest(guest_id)
        self._remove_guest_layers(guest_id)
        self._sync_guest_return_feeds()
        if session is not None:
            self._status(f"Disconnected remote guest: {session.name}")
        if self._guest_dialog is not None:
            self._guest_dialog.refresh()
        return session is not None

    def set_remote_guest_controls(
        self,
        guest_id: str,
        *,
        host_video_muted: bool | None = None,
        host_audio_muted: bool | None = None,
        send_host_video: bool | None = None,
        send_host_audio: bool | None = None,
    ) -> bool:
        service = self._guest_service
        if service is None:
            return False
        session = service.set_host_controls(
            guest_id,
            host_video_muted=host_video_muted,
            host_audio_muted=host_audio_muted,
            send_host_video=send_host_video,
            send_host_audio=send_host_audio,
        )
        if session is None:
            return False
        # Mirror independent audio mute onto any native scene layer.
        # Note: host_video_muted is enforced via GuestPeer's video valve rather than
        # layer.visible so hiding a guest's video NEVER silences their audio!
        if host_audio_muted is not None:
            for layer in self.scene.layers:
                if layer.kind == "guest" and layer.source == guest_id:
                    layer.muted = bool(host_audio_muted)
                    if self.engine is not None:
                        self.engine.set_layer_volume(layer.id, layer.volume, layer.muted)
            self._refresh_layers()
        if self._guest_dialog is not None:
            self._guest_dialog.refresh()
        return True

    def _on_guest_event(self, event: str, guest_id: str, detail: str) -> None:
        """Remote Guest events delivered safely on the Qt GUI thread."""
        name = detail or self._guest_display_name(guest_id)
        messages = {
            "waiting": f"Remote guest waiting for approval: {name}",
            "accepted": f"Remote guest accepted: {name}",
            "connecting": f"Remote guest connecting: {name}",
            "connected": f"Remote guest connected: {name}",
            "streaming": f"Remote guest live: {name}",
            "reconnecting": f"Remote guest reconnecting: {name}",
            "left": f"Remote guest left: {name}",
            "disconnected": f"Remote guest disconnected: {name}",
            "failed": f"Remote guest connection failed ({guest_id}): {detail}",
        }
        msg = messages.get(event)
        if msg:
            self.log_event(f"guest {guest_id}: {msg}")
            self._status(msg)
        if event in ("left", "disconnected"):
            self._remove_guest_layers(guest_id)
            self._sync_guest_return_feeds()
        elif event in ("connected", "streaming"):
            self._sync_guest_return_feeds()
        if self._guest_dialog is not None:
            self._guest_dialog.refresh()


__all__ = ["GuestsMixin"]
