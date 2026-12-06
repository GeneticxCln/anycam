"""Remote Guests studio dialog and Qt signal bridge for AnyCam."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


class GuestEvents(QObject):
    """Marshals Remote Guest network & GStreamer callbacks onto the Qt GUI thread."""

    event = Signal(str, str, str)


class _GuestCard(QFrame):
    """One waiting or connected remote guest row with preview & independent controls."""

    def __init__(self, info: dict, preview_jpeg: bytes, in_scene: bool,
                 stats: dict, callbacks: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setObjectName("guestCard")
        gid = info["guest_id"]
        state = info["state"]

        root = QHBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(12)

        # Thumbnail preview
        thumb = QLabel()
        thumb.setFixedSize(128, 72)
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb.setStyleSheet(
            "background:#0d1018; border:1px solid #2b3245; border-radius:6px; color:#94a3b8; font-size:11px;"
        )
        if preview_jpeg:
            pix = QPixmap()
            if pix.loadFromData(preview_jpeg):
                thumb.setPixmap(pix.scaled(
                    128, 72, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation))
            else:
                thumb.setText("No preview")
        else:
            thumb.setText("Live" if state == "live" else "Preview")
        root.addWidget(thumb)

        # Info + controls column
        col = QVBoxLayout()
        col.setSpacing(6)

        header = QHBoxLayout()
        name_lbl = QLabel(str(info.get("name") or "Guest"))
        name_lbl.setTextFormat(Qt.TextFormat.PlainText)
        name_lbl.setStyleSheet("font-weight: 700;")
        state_labels = {
            "waiting": ("Waiting for approval", "#f59e0b"),
            "accepted": ("Accepted — connecting…", "#38bdf8"),
            "connecting": ("Connecting…", "#38bdf8"),
            "live": ("Live", "#22c55e"),
            "reconnecting": ("Reconnecting…", "#f59e0b"),
        }
        st_text, st_col = state_labels.get(state, (state.title(), "#94a3b8"))
        status_lbl = QLabel(st_text)
        status_lbl.setStyleSheet(f"color:{st_col}; font-weight:600; font-size:12px;")
        header.addWidget(name_lbl)
        header.addWidget(status_lbl)
        header.addStretch(1)
        cam_tag = "Cam On" if info.get("guest_video_enabled", True) else "Cam Off"
        mic_tag = "Mic On" if info.get("guest_audio_enabled", True) else "Mic Muted"
        path_tag = ""
        if state in ("live", "connecting", "reconnecting"):
            if stats.get("has_relay_candidate"):
                path_tag = " · TURN Relay"
            elif stats.get("has_srflx_candidate"):
                path_tag = " · STUN"
            elif stats.get("frames", 0) > 0:
                path_tag = " · Direct"
            if stats.get("frames", 0) > 0:
                path_tag += f" ({stats['frames']}f)"
        media_lbl = QLabel(f"{cam_tag} · {mic_tag}{path_tag}")
        media_lbl.setStyleSheet("color:#94a3b8; font-size:11px;")
        header.addWidget(media_lbl)
        col.addLayout(header)

        if info.get("error"):
            err_lbl = QLabel(str(info["error"]))
            err_lbl.setWordWrap(True)
            err_lbl.setStyleSheet("color:#f87171; font-size:11px;")
            col.addWidget(err_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        if state == "waiting":
            accept_btn = QPushButton("Accept")
            accept_btn.setObjectName("primary")
            accept_btn.clicked.connect(lambda _=False, g=gid: callbacks["accept"](g))
            reject_btn = QPushButton("Reject")
            reject_btn.setObjectName("danger")
            reject_btn.clicked.connect(lambda _=False, g=gid: callbacks["reject"](g))
            btn_row.addWidget(accept_btn)
            btn_row.addWidget(reject_btn)
            btn_row.addStretch(1)
        else:
            if not in_scene:
                add_btn = QPushButton("+ Add to Scene")
                add_btn.clicked.connect(lambda _=False, g=gid: callbacks["add_layer"](g))
                btn_row.addWidget(add_btn)
            else:
                scene_lbl = QLabel("In Scene ✓")
                scene_lbl.setStyleSheet("color:#4ade80; font-weight:600; font-size:11px;")
                btn_row.addWidget(scene_lbl)

            vid_btn = QPushButton("Guest Video: Off" if info.get("host_video_muted") else "Guest Video: On")
            vid_btn.setCheckable(True)
            vid_btn.setChecked(not bool(info.get("host_video_muted")))
            vid_btn.clicked.connect(
                lambda checked, g=gid: callbacks["controls"](g, host_video_muted=not checked))
            btn_row.addWidget(vid_btn)

            aud_btn = QPushButton("Guest Audio: Muted" if info.get("host_audio_muted") else "Guest Audio: On")
            aud_btn.setCheckable(True)
            aud_btn.setChecked(not bool(info.get("host_audio_muted")))
            aud_btn.clicked.connect(
                lambda checked, g=gid: callbacks["controls"](g, host_audio_muted=not checked))
            btn_row.addWidget(aud_btn)

            ret_v_btn = QPushButton("Send Cam: On" if info.get("send_host_video", True) else "Send Cam: Off")
            ret_v_btn.setCheckable(True)
            ret_v_btn.setChecked(bool(info.get("send_host_video", True)))
            ret_v_btn.clicked.connect(
                lambda checked, g=gid: callbacks["controls"](g, send_host_video=checked))
            btn_row.addWidget(ret_v_btn)

            ret_a_btn = QPushButton("Send Mic: On" if info.get("send_host_audio", True) else "Send Mic: Off")
            ret_a_btn.setCheckable(True)
            ret_a_btn.setChecked(bool(info.get("send_host_audio", True)))
            ret_a_btn.clicked.connect(
                lambda checked, g=gid: callbacks["controls"](g, send_host_audio=checked))
            btn_row.addWidget(ret_a_btn)

            btn_row.addStretch(1)
            disc_btn = QPushButton("Disconnect")
            disc_btn.setObjectName("danger")
            disc_btn.clicked.connect(lambda _=False, g=gid: callbacks["disconnect"](g))
            btn_row.addWidget(disc_btn)

        col.addLayout(btn_row)
        root.addLayout(col, 1)


class RemoteGuestsDialog(QDialog):
    """Host control center for inviting, admitting, and managing Remote Guests."""

    def __init__(self, window, service, parent: QWidget | None = None) -> None:
        super().__init__(parent or window)
        self.setWindowTitle("Remote Guests — Two-Way Browser Studio")
        self.resize(760, 620)
        self._window = window
        self._service = service
        self._last_invite_url = ""

        root = QVBoxLayout(self)
        root.setSpacing(12)

        # --- Invite link panel ---
        invite_box = QGroupBox("Invitation Link")
        inv_layout = QVBoxLayout(invite_box)

        row1 = QHBoxLayout()
        self.label_edit = QLineEdit()
        self.label_edit.setPlaceholderText("Optional label (e.g. Co-host, Interview)")
        self.ttl_combo = QComboBox()
        for text, mins in (("15 min", 15), ("1 hour", 60), ("4 hours", 240), ("24 hours", 1440)):
            self.ttl_combo.addItem(text, mins)
        default_ttl = int(getattr(window.project.guests, "invite_ttl_minutes", 60))
        idx = self.ttl_combo.findData(default_ttl)
        if idx >= 0:
            self.ttl_combo.setCurrentIndex(idx)
        self.uses_spin = QSpinBox()
        self.uses_spin.setRange(1, 8)
        self.uses_spin.setValue(1)
        self.uses_spin.setPrefix("Uses: ")
        self.gen_btn = QPushButton("Generate Invite Link")
        self.gen_btn.setObjectName("primary")
        self.gen_btn.clicked.connect(self._generate_invite)

        row1.addWidget(self.label_edit, 1)
        row1.addWidget(self.ttl_combo)
        row1.addWidget(self.uses_spin)
        row1.addWidget(self.gen_btn)
        inv_layout.addLayout(row1)

        row2 = QHBoxLayout()
        self.link_edit = QLineEdit()
        self.link_edit.setReadOnly(True)
        self.link_edit.setPlaceholderText("Click 'Generate Invite Link' to create a unique guest URL…")
        self.copy_btn = QPushButton("Copy Link")
        self.copy_btn.setEnabled(False)
        self.copy_btn.clicked.connect(self._copy_link)
        self.revoke_btn = QPushButton("Revoke All")
        self.revoke_btn.setObjectName("danger")
        self.revoke_btn.clicked.connect(self._revoke_all)
        row2.addWidget(self.link_edit, 1)
        row2.addWidget(self.copy_btn)
        row2.addWidget(self.revoke_btn)
        inv_layout.addLayout(row2)

        self.server_note = QLabel()
        self.server_note.setWordWrap(True)
        self.server_note.setTextFormat(Qt.TextFormat.PlainText)
        self.server_note.setStyleSheet("color:#94a3b8; font-size:11px;")
        inv_layout.addWidget(self.server_note)
        root.addWidget(invite_box)

        # --- Guests waiting room & live roster ---
        roster_box = QGroupBox("Guests (Waiting Room & Live)")
        roster_layout = QVBoxLayout(roster_box)
        self.empty_label = QLabel("No guests yet. Share an invitation link — guests appear here for approval.")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setStyleSheet("color:#94a3b8; padding:18px;")
        roster_layout.addWidget(self.empty_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_container = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(8)
        self.cards_layout.addStretch(1)
        self.scroll.setWidget(self.cards_container)
        self.scroll.setVisible(False)
        roster_layout.addWidget(self.scroll, 1)
        root.addWidget(roster_box, 1)

        # --- Host return feed & STUN/TURN settings ---
        cfg_box = QGroupBox("Host Return Feed & Network (STUN / TURN / HTTPS)")
        cfg_form = QFormLayout(cfg_box)
        gcfg = window.project.guests

        feed_row = QHBoxLayout()
        self.return_video_combo = QComboBox()
        self.return_video_combo.addItem("Host Camera (Recommended)", "camera")
        self.return_video_combo.addItem("Program Canvas", "canvas")
        self.return_video_combo.addItem("Off (No Return Video)", "off")
        rv_idx = self.return_video_combo.findData(gcfg.return_video)
        if rv_idx >= 0:
            self.return_video_combo.setCurrentIndex(rv_idx)
        self.return_audio_check = QCheckBox("Send Host Mic (Mix-Minus)")
        self.return_audio_check.setChecked(bool(gcfg.return_audio))
        self.panel_audio_check = QCheckBox("Guests hear each other (N-1 Panel)")
        self.panel_audio_check.setToolTip(
            "True per-guest N-1 mix-minus: every guest hears the host + all other guests without their own echo")
        self.panel_audio_check.setChecked(bool(getattr(gcfg, "panel_audio", True)))
        self.auto_add_check = QCheckBox("Auto-add accepted guest to scene")
        self.auto_add_check.setChecked(bool(gcfg.auto_add_layer))
        feed_row.addWidget(self.return_video_combo)
        feed_row.addWidget(self.return_audio_check)
        feed_row.addWidget(self.panel_audio_check)
        feed_row.addWidget(self.auto_add_check)
        cfg_form.addRow("Return feed:", feed_row)

        pub_row = QHBoxLayout()
        self.public_url_edit = QLineEdit(gcfg.public_url)
        self.public_url_edit.setPlaceholderText("Optional https://... (auto-filled by Free Tunnel or custom proxy)")
        self.tunnel_btn = QPushButton("Start Free Public Tunnel")
        self.tunnel_btn.setToolTip(
            "100% free public HTTPS URL via cloudflared (no account) or tailscale funnel — zero browser TLS warning")
        self.tunnel_btn.clicked.connect(self._toggle_free_tunnel)
        pub_row.addWidget(self.public_url_edit, 1)
        pub_row.addWidget(self.tunnel_btn)
        cfg_form.addRow("Public HTTPS URL:", pub_row)

        ice_row = QHBoxLayout()
        self.stun_edit = QLineEdit(gcfg.stun_url)
        self.stun_edit.setPlaceholderText("stun:stun.l.google.com:19302 (comma-separated)")
        self.turn_edit = QLineEdit(gcfg.turn_url)
        self.turn_edit.setPlaceholderText("turn:host:3478?transport=udp, turns:host:5349?transport=tcp")
        self.relay_only_check = QCheckBox("Force TURN Relay")
        self.relay_only_check.setToolTip(
            "Require TURN relay candidates only (useful behind strict firewalls or to hide peer IPs)")
        self.relay_only_check.setChecked(getattr(gcfg, "ice_transport_policy", "all") == "relay")
        ice_row.addWidget(self.stun_edit, 1)
        ice_row.addWidget(self.turn_edit, 1)
        ice_row.addWidget(self.relay_only_check)
        cfg_form.addRow("STUN / TURN:", ice_row)

        cred_row = QHBoxLayout()
        self.turn_user_edit = QLineEdit(gcfg.turn_username)
        self.turn_user_edit.setPlaceholderText("TURN username")
        self.turn_pass_edit = QLineEdit(gcfg.turn_credential)
        self.turn_pass_edit.setPlaceholderText("TURN credential (stored in keyring)")
        self.turn_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.max_guests_spin = QSpinBox()
        self.max_guests_spin.setRange(1, 8)
        self.max_guests_spin.setValue(int(gcfg.max_guests))
        self.max_guests_spin.setPrefix("Max: ")
        self.apply_cfg_btn = QPushButton("Apply Settings")
        self.apply_cfg_btn.clicked.connect(self._apply_settings)
        cred_row.addWidget(self.turn_user_edit, 1)
        cred_row.addWidget(self.turn_pass_edit, 1)
        cred_row.addWidget(self.max_guests_spin)
        cred_row.addWidget(self.apply_cfg_btn)
        cfg_form.addRow("TURN Auth:", cred_row)
        root.addWidget(cfg_box)

        # Bottom bar
        bottom = QHBoxLayout()
        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet("color:#94a3b8; font-size:12px;")
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.close)
        bottom.addWidget(self.summary_label, 1)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def _generate_invite(self) -> None:
        ttl_min = int(self.ttl_combo.currentData() or 60)
        uses = int(self.uses_spin.value())
        label = self.label_edit.text().strip()
        info, url = self._service.create_invite(
            label=label, ttl_seconds=ttl_min * 60.0, max_uses=uses)
        self._last_invite_url = url
        self.link_edit.setText(url)
        self.copy_btn.setEnabled(bool(url))
        self._window.log_event(
            f"guests: created invite {info['invite_id']} (ttl={ttl_min}m, max_uses={uses})")
        self._copy_link()
        self.refresh()

    def _copy_link(self) -> None:
        text = self.link_edit.text().strip()
        if not text:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        self._window._status("Copied Remote Guest invitation link to clipboard")

    def _revoke_all(self) -> None:
        count = self._service.store.revoke_all_invites()
        self.link_edit.clear()
        self.copy_btn.setEnabled(False)
        self._window._status(f"Revoked {count} active guest invite(s)")
        self.refresh()

    def _toggle_free_tunnel(self) -> None:
        st = self._service.tunnel_status()
        if st.get("running"):
            self._service.stop_free_tunnel()
            self.public_url_edit.setText(self._service.public_url)
            self._window.project.guests.public_url = self._service.public_url
            self._window._status("Stopped free public HTTPS tunnel")
            self.refresh()
            return
        if not st.get("available_provider"):
            self._window._status(st.get("install_hint") or "Install cloudflared for free public HTTPS tunnels")
            self.server_note.setText(st.get("install_hint") or self.server_note.text())
            return
        self.tunnel_btn.setEnabled(False)
        self.tunnel_btn.setText("Starting tunnel…")
        try:
            url = self._service.start_free_tunnel()
            self.public_url_edit.setText(url)
            self._window.project.guests.public_url = url
            self._window._mark_dirty()
            self._window._status(f"Free public HTTPS tunnel active: {url}")
        except Exception as exc:  # noqa: BLE001
            self._window._status(f"Free tunnel failed: {exc}")
            self.server_note.setText(f"Free tunnel error: {exc}")
        finally:
            self.tunnel_btn.setEnabled(True)
            self.refresh()

    def _apply_settings(self) -> None:
        cfg = self._window.project.guests
        cfg.return_video = str(self.return_video_combo.currentData() or "camera")
        cfg.return_audio = bool(self.return_audio_check.isChecked())
        cfg.panel_audio = bool(self.panel_audio_check.isChecked())
        cfg.auto_add_layer = bool(self.auto_add_check.isChecked())
        cfg.public_url = self.public_url_edit.text().strip().rstrip("/")
        cfg.stun_url = self.stun_edit.text().strip()
        cfg.turn_url = self.turn_edit.text().strip()
        cfg.turn_username = self.turn_user_edit.text().strip()
        cfg.turn_credential = self.turn_pass_edit.text()
        cfg.ice_transport_policy = "relay" if self.relay_only_check.isChecked() else "all"
        cfg.max_guests = int(self.max_guests_spin.value())
        cfg.invite_ttl_minutes = int(self.ttl_combo.currentData() or 60)
        self._window._mark_dirty()
        self._window._apply_guest_config()
        self._window._status("Updated Remote Guests network & return-feed settings")
        self.refresh()

    def refresh(self) -> None:
        if self._service is None:
            return
        active_invites = self._service.store.list_invites(include_inactive=False)
        fp = (self._service.fingerprint or "")[:23]
        base = self._service.base_url() if self._service.running else "(not running)"
        fw = self._service.firewall_hint() if hasattr(self._service, "firewall_hint") else ""
        note = (
            f"Listening at {base}  ·  Active invites: {len(active_invites)}"
            + (f"  ·  TLS SHA-256: {fp}…" if fp else "")
        )
        if hasattr(self._service, "tunnel_status"):
            tst = self._service.tunnel_status()
            if tst.get("running"):
                self.tunnel_btn.setText(f"Stop Free Tunnel ({tst['provider']})")
            elif tst.get("available_provider"):
                self.tunnel_btn.setText(f"Start Free Tunnel ({tst['available_provider']})")
            else:
                self.tunnel_btn.setText("Free Public Tunnel (Install Hint)")
        if fw:
            note += f"\nFirewall notice: {fw}"
        self.server_note.setText(note)

        sessions = self._service.store.list_sessions(include_terminal=False)
        self.summary_label.setText(
            f"{len(sessions)} / {self._service.store.max_guests} active guest(s)"
        )

        # Clear existing cards safely
        while self.cards_layout.count() > 1:
            item = self.cards_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        if not sessions:
            self.empty_label.setVisible(True)
            self.scroll.setVisible(False)
            return

        self.empty_label.setVisible(False)
        self.scroll.setVisible(True)
        callbacks = {
            "accept": self._window.accept_remote_guest,
            "reject": self._window.reject_remote_guest,
            "disconnect": self._window.disconnect_remote_guest,
            "add_layer": self._window.ensure_guest_layer,
            "controls": self._window.set_remote_guest_controls,
        }
        scene_guest_ids = {
            layer.source for layer in self._window.scene.layers if layer.kind == "guest"
        }
        for info in sessions:
            sess = self._service.store.get(info["guest_id"])
            preview = sess.preview_jpeg if sess is not None else b""
            stats = self._service.peer_stats(info["guest_id"])
            card = _GuestCard(
                info, preview, info["guest_id"] in scene_guest_ids, stats,
                callbacks, self.cards_container,
            )
            self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)


__all__ = ["GuestEvents", "RemoteGuestsDialog"]
