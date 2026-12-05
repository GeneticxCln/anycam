"""Host UI, recovery, and real headless Firefox browser E2E tests for Remote Guests."""

from __future__ import annotations

import http.client
import json
import shutil
import socket
import ssl
import subprocess
import time
from pathlib import Path

import pytest

from anycam import model
from anycam.guests.server import GuestService


def _https_json(host: str, port: int, method: str, path: str,
                body: dict | None = None, headers: dict[str, str] | None = None):
    ctx = ssl._create_unverified_context()
    conn = http.client.HTTPSConnection(host, port, timeout=5.0, context=ctx)
    try:
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw.decode("utf-8")) if raw else {}
    finally:
        conn.close()


def test_remote_guests_host_ui_accept_reject_controls_and_zero_rebuild(tmp_path):
    pytest.importorskip("PySide6")
    pytest.importorskip("gi")
    from PySide6.QtWidgets import QApplication

    from anycam.ui.window import AnyCamWindow

    app = QApplication.instance() or QApplication([])
    proj = model.Project()
    proj.output.canvas_w = 320
    proj.output.canvas_h = 180
    proj.output.fps = 15
    proj.output.canvas_backend = "cpu"
    proj.output.vcam_enabled = False
    proj.audio.mic_enabled = False
    proj.guests.port = 0
    proj.guests.return_video = "canvas"
    proj.guests.return_audio = True
    proj.guests.auto_add_layer = True
    scene = model.Scene("s_ui", "Main", [
        model.Layer("bg_test", "test", "Host", source="smpte", box=(0.0, 0.0, 1.0, 1.0), z=1),
    ])
    proj.scenes = [scene]
    proj.active_scene = scene.id

    class StubPeer:
        def __init__(self, session):
            self.session = session
            self.controls = []
            self.stopped = False
            self.closed = False
            self.frames = 10
            self.last_frame = time.monotonic()
            self.error = ""
            self.return_video_channel = ""

        def answer(self, offer_sdp: str) -> str:
            return "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"

        def add_ice_candidate(self, mline: int, cand: str) -> bool:
            return True

        def apply_controls(self, **kwargs) -> None:
            self.controls.append(kwargs)

        def set_return_video_channel(self, ch: str) -> None:
            self.return_video_channel = ch

        def stop(self) -> None:
            self.stopped = True
            self.closed = True

    win = AnyCamWindow(proj)
    win.headless = True
    svc = GuestService(
        cert_dir=tmp_path / "certs",
        host="127.0.0.1",
        port=0,
        on_event=win._guest_events.event.emit,
        peer_factory=StubPeer,
    )
    win._guest_service = svc
    try:
        win.start_engine()
        assert win.engine is not None
        initial_engine = win.engine
        initial_pipeline = win.engine.pipeline

        dlg = win.open_remote_guests()
        assert dlg is not None
        assert svc.running

        # Generate invite via dialog UI
        dlg.uses_spin.setValue(3)
        dlg._generate_invite()
        url = dlg.link_edit.text()
        assert "/guest#invite=" in url
        token = url.split("#invite=", 1)[1]

        # 1. Guest A joins and is REJECTED -> no layer added
        st, joined_a = _https_json("127.0.0.1", svc.port, "POST", "/api/guest/join",
                                   {"token": token, "name": "Uninvited"})
        assert st == 200
        app.processEvents()
        assert win.reject_remote_guest(joined_a["guest_id"]) is True
        app.processEvents()
        assert not any(layer.kind == "guest" for layer in win.scene.layers)

        # 2. Guest B joins and is ACCEPTED -> auto-added as native layer with ZERO rebuild
        st, joined_b = _https_json("127.0.0.1", svc.port, "POST", "/api/guest/join",
                                   {"token": token, "name": "Alice"})
        assert st == 200
        gid_b = joined_b["guest_id"]
        auth_b = {"Authorization": f"Bearer {joined_b['credential']}"}
        app.processEvents()
        assert win.accept_remote_guest(gid_b) is True
        app.processEvents()
        assert win.engine is initial_engine
        assert win.engine.pipeline is initial_pipeline

        guest_layer = next((layer for layer in win.scene.layers if layer.kind == "guest"), None)
        assert guest_layer is not None
        assert guest_layer.source == gid_b
        assert guest_layer.id in win.engine._layer_pads

        # Offer + ICE restart reconnection keeps canvas intact (no rebuild)
        st, ans = _https_json("127.0.0.1", svc.port, "POST", "/api/guest/offer",
                              {"sdp": "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"}, auth_b)
        assert st == 200 and ans["type"] == "answer"
        first_peer = svc.peers[gid_b]
        st, ans2 = _https_json("127.0.0.1", svc.port, "POST", "/api/guest/offer",
                               {"sdp": "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n", "ice_restart": True}, auth_b)
        assert st == 200 and ans2["type"] == "answer"
        assert first_peer.stopped is True
        assert win.engine.pipeline is initial_pipeline

        # Independent audio vs video mute controls
        assert win.set_remote_guest_controls(gid_b, host_audio_muted=True) is True
        assert guest_layer.muted is True
        assert guest_layer.visible is True
        assert svc.store.get(gid_b).host_video_muted is False

        assert win.set_remote_guest_controls(gid_b, host_audio_muted=False, host_video_muted=True) is True
        assert guest_layer.muted is False
        assert guest_layer.visible is True   # layer stays visible so audio stays live!
        assert svc.store.get(gid_b).host_video_muted is True

        # Host return feed settings applied cleanly
        dlg.return_video_combo.setCurrentIndex(dlg.return_video_combo.findData("off"))
        dlg._apply_settings()
        assert win.project.guests.return_video == "off"

        # Disconnect guest -> cleanly removes layer without canvas rebuild
        assert win.disconnect_remote_guest(gid_b) is True
        app.processEvents()
        assert not any(layer.kind == "guest" for layer in win.scene.layers)
        assert win.engine is initial_engine
        assert win.engine.pipeline is initial_pipeline

        # 3. Multi-guest concurrent admission: 3 simultaneous guests get distinct non-overlapping boxes
        _, multi_url = svc.create_invite(label="Panel", max_uses=4)
        multi_tok = multi_url.split("#invite=", 1)[1]
        gids = []
        for gname in ("Guest One", "Guest Two", "Guest Three"):
            st, j = _https_json("127.0.0.1", svc.port, "POST", "/api/guest/join",
                                {"token": multi_tok, "name": gname})
            assert st == 200
            gids.append(j["guest_id"])
            assert win.accept_remote_guest(j["guest_id"]) is True
        app.processEvents()
        guest_layers = [layer for layer in win.scene.layers if layer.kind == "guest"]
        assert len(guest_layers) == 3
        assert len({layer.box for layer in guest_layers}) == 3, "multi-guest layers overlapped!"
        assert win.engine.pipeline is initial_pipeline

        # Disconnecting guest 2 keeps guests 1 & 3 alive with zero canvas rebuild
        assert win.disconnect_remote_guest(gids[1]) is True
        app.processEvents()
        remaining = [layer.source for layer in win.scene.layers if layer.kind == "guest"]
        assert set(remaining) == {gids[0], gids[2]}
        assert win.engine.pipeline is initial_pipeline
    finally:
        win.close()
        app.processEvents()


# ------------------------------------------- Real Headless Firefox E2E driver
class _MarionetteClient:
    """Minimal zero-dependency Marionette protocol v3 client for real Firefox E2E tests."""

    def __init__(self, port: int, timeout: float = 40.0) -> None:
        self._sock: socket.socket | None = None
        self._msg_id = 0
        self._buf = b""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=25.0)
                self._sock = s
                break
            except OSError:
                time.sleep(0.15)
        if self._sock is None:
            raise RuntimeError("Firefox Marionette did not become reachable")
        self._sock.settimeout(25.0)
        hello = self._recv()
        assert hello.get("marionetteProtocol") == 3
        self.cmd("WebDriver:NewSession", {"acceptInsecureCerts": True})

    def _recv(self):
        assert self._sock is not None
        while b":" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise EOFError("Marionette closed")
            self._buf += chunk
        len_part, self._buf = self._buf.split(b":", 1)
        length = int(len_part)
        while len(self._buf) < length:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise EOFError("Marionette truncated")
            self._buf += chunk
        payload, self._buf = self._buf[:length], self._buf[length:]
        return json.loads(payload.decode("utf-8"))

    def cmd(self, name: str, params: dict | None = None):
        assert self._sock is not None
        self._msg_id += 1
        mid = self._msg_id
        encoded = json.dumps([0, mid, name, params or {}]).encode("utf-8")
        self._sock.sendall(f"{len(encoded)}:".encode("ascii") + encoded)
        while True:
            reply = self._recv()
            if isinstance(reply, list) and len(reply) == 4 and reply[0] == 1 and reply[1] == mid:
                err, result = reply[2], reply[3]
                if err is not None:
                    raise RuntimeError(f"Marionette {name} failed: {err}")
                return result

    def execute_js(self, script: str, args: list | None = None):
        res = self.cmd("WebDriver:ExecuteScript", {"script": script, "args": args or []})
        return res.get("value") if isinstance(res, dict) else res

    def close(self) -> None:
        if self._sock is not None:
            try:
                self.cmd("WebDriver:DeleteSession", {})
            except Exception:  # noqa: BLE001
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _launch_firefox(tmp_path: Path, cert_path: Path | None = None, *, deny_media: bool = False):
    prof = tmp_path / f"ff_prof_{time.time_ns()}"
    prof.mkdir(parents=True)
    if cert_path is not None and cert_path.is_file():
        subprocess.run(
            ["certutil", "-N", "--empty-password", "-d", f"sql:{prof}"],
            check=True, capture_output=True, timeout=10,
        )
        subprocess.run(
            ["certutil", "-A", "-n", "anycam-e2e", "-t", "C,,",
             "-i", str(cert_path), "-d", f"sql:{prof}"],
            check=True, capture_output=True, timeout=10,
        )
    mport = _free_port()
    prefs = [
        f'user_pref("marionette.port", {mport});',
        'user_pref("marionette.enabled", true);',
        'user_pref("media.autoplay.default", 0);',
        'user_pref("media.peerconnection.ice.loopback", true);',
    ]
    if deny_media:
        prefs.append('user_pref("media.navigator.streams.fake", false);')
        prefs.append('user_pref("permissions.default.camera", 2);')
        prefs.append('user_pref("permissions.default.microphone", 2);')
    else:
        prefs.append('user_pref("media.navigator.streams.fake", true);')
        prefs.append('user_pref("media.navigator.permission.disabled", true);')
    (prof / "user.js").write_text("\n".join(prefs) + "\n", encoding="utf-8")
    proc = subprocess.Popen(
        ["firefox", "--headless", "--no-remote", "--marionette", "--profile", str(prof)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return proc, mport


@pytest.mark.timeout(90)
def test_real_browser_firefox_two_way_webrtc_e2e(tmp_path):
    """True end-to-end: real Firefox browser <-> HTTPS GuestService <-> GStreamer AnyCamEngine."""
    if not shutil.which("firefox") or not shutil.which("certutil"):
        pytest.skip("firefox and certutil are required for real browser E2E test")
    gi = pytest.importorskip("gi")
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst

    Gst.init(None)
    if Gst.ElementFactory.find("webrtcbin") is None:
        pytest.skip("webrtcbin unavailable")

    from anycam.engine.controller import AnyCamEngine
    from anycam.engine.source_pool import SourcePool

    proj = model.Project()
    proj.output.canvas_w = 320
    proj.output.canvas_h = 180
    proj.output.fps = 15
    proj.output.canvas_backend = "cpu"
    proj.output.vcam_enabled = False
    proj.audio.mic_enabled = False
    scene = model.Scene("s_e2e", "Live", [
        model.Layer("host_cam", "test", "Host", source="smpte", box=(0.0, 0.0, 1.0, 1.0), z=1),
    ])
    proj.scenes = [scene]
    proj.active_scene = scene.id

    pool = SourcePool()
    engine = AnyCamEngine(proj, scene=scene, pool=pool, vcam=False, preview=True, audio=True)
    cert_dir = tmp_path / "certs"
    service = GuestService(
        cert_dir=cert_dir,
        host="127.0.0.1",
        port=0,
        stun_url="",  # pure loopback ICE for deterministic offline E2E
    )
    ff_proc = None
    client = None
    try:
        engine.start()
        t0 = time.monotonic()
        while time.monotonic() - t0 < 5.0 and engine._frame_count < 3:
            engine.pump(30)
            time.sleep(0.05)
        ret_ch = engine.ensure_guest_return_video("canvas")
        service.set_return_video_channel(ret_ch)
        service.start()

        _, invite_url = service.create_invite(label="Firefox E2E")
        cert_file = cert_dir / "phone-cert.pem"
        ff_proc, mport = _launch_firefox(tmp_path, cert_file, deny_media=False)
        client = _MarionetteClient(mport)

        # 1. Guest opens invitation link in real Firefox over HTTPS
        client.cmd("WebDriver:Navigate", {"url": invite_url})

        # Wait for lobby + local fake camera preview to produce frames
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            ready = client.execute_js(
                "const v = document.getElementById('lobby-video');"
                "return Boolean(v && !document.getElementById('lobby-view').hidden && v.videoWidth > 0);"
            )
            if ready:
                break
            time.sleep(0.15)
        assert ready, "Firefox lobby camera preview did not start"

        # 2. Guest enters display name and clicks Join Studio Session
        client.execute_js(
            "document.getElementById('guest-name').value = 'Firefox Guest';"
            "document.getElementById('join-btn').click();"
        )

        # Wait for guest to appear in host waiting room with JPEG preview
        gid = ""
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            sessions = service.store.list_sessions(include_terminal=False)
            if sessions and sessions[0]["state"] == "waiting":
                gid = sessions[0]["guest_id"]
                break
            time.sleep(0.1)
        assert gid, "Firefox guest never reached host waiting room"
        sess = service.store.get(gid)
        assert sess is not None and sess.name == "Firefox Guest"
        assert sess.preview_jpeg.startswith(b"\xff\xd8")

        # 3. Host accepts guest & adds native kind='guest' layer to running AnyCamEngine
        assert service.accept_guest(gid) is not None
        guest_layer = model.Layer("layer_ff", "guest", "Firefox Guest", source=gid,
                                  box=(0.5, 0.0, 0.5, 0.5), z=5)
        scene.add_layer(guest_layer)
        assert engine.add_layer(guest_layer) is True

        # 4. Verify REAL TWO-WAY live video:
        #    - Guest -> Host: GuestPeer receives real decoded frames from Firefox!
        #    - Host -> Guest: Firefox #host-video receives real host frames (videoWidth > 0)!
        host_rx_ok = False
        browser_rx_ok = False
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            engine.pump(30)
            stats = service.peer_stats(gid)
            if stats["frames"] >= 5:
                host_rx_ok = True
            bw = client.execute_js(
                "const hv = document.getElementById('host-video');"
                "return {w: hv ? hv.videoWidth : 0, h: hv ? hv.videoHeight : 0, "
                "rs: hv ? hv.readyState : 0, st: document.getElementById('status-pill').textContent};"
            )
            if bw and bw.get("w", 0) > 0 and bw.get("rs", 0) >= 2:
                browser_rx_ok = True
            if host_rx_ok and browser_rx_ok:
                break
            time.sleep(0.15)
        assert host_rx_ok, f"AnyCam did not receive video from Firefox (stats={service.peer_stats(gid)})"
        assert browser_rx_ok, f"Firefox did not receive host video (last={bw})"

        # 5. Guest opens live in-stage Devices panel & toggles mic in browser UI
        client.execute_js("document.getElementById('stage-devices-btn').click();")
        panel_open = client.execute_js(
            "const p = document.getElementById('stage-devices-panel');"
            "return Boolean(p && !p.hidden && document.getElementById('stage-cam-select').options.length >= 1);"
        )
        assert panel_open, "Live in-stage Devices switcher did not open or populate"

        client.execute_js("document.getElementById('stage-mic-btn').click();")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and service.store.get(gid).guest_audio_enabled:
            time.sleep(0.1)
        assert service.store.get(gid).guest_audio_enabled is False

        # 6. Host disconnects guest -> Firefox cleanly exits to disconnected view & stops camera
        service.disconnect_guest(gid, reason="E2E finished")
        deadline = time.monotonic() + 6.0
        disconnected_ui = False
        while time.monotonic() < deadline:
            disconnected_ui = bool(client.execute_js(
                "return !document.getElementById('error-view').hidden;"
            ))
            if disconnected_ui:
                break
            time.sleep(0.1)
        assert disconnected_ui, "Firefox did not transition to disconnected view after host disconnect"
    finally:
        if client is not None:
            client.close()
        if ff_proc is not None:
            ff_proc.terminate()
            try:
                ff_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                ff_proc.kill()
        service.stop()
        engine.stop()
        pool.stop()


@pytest.mark.timeout(90)
def test_real_browser_firefox_permission_denial_and_invalid_link(tmp_path):
    """Real Firefox verifies safe handling of missing/invalid invites and denied permissions."""
    if not shutil.which("firefox") or not shutil.which("certutil"):
        pytest.skip("firefox and certutil are required for real browser E2E test")
    cert_dir = tmp_path / "certs"
    service = GuestService(cert_dir=cert_dir, host="127.0.0.1", port=0, stun_url="")
    ff_proc = None
    client = None
    try:
        service.start()
        cert_file = cert_dir / "phone-cert.pem"
        ff_proc, mport = _launch_firefox(tmp_path, cert_file, deny_media=True)
        client = _MarionetteClient(mport)

        # Missing token shows safe error screen
        client.cmd("WebDriver:Navigate", {"url": f"https://127.0.0.1:{service.port}/guest"})
        deadline = time.monotonic() + 8.0
        err_text = ""
        while time.monotonic() < deadline:
            err_text = client.execute_js(
                "return document.getElementById('error-view').hidden ? '' : "
                "document.getElementById('error-title').textContent;"
            ) or ""
            if err_text:
                break
            time.sleep(0.1)
        assert "Missing invitation link" in err_text

        # Valid link with denied/missing camera/mic shows clear recovery message
        # Navigate through about:blank first so the browser does a full document load
        # (same-URL #fragment navigation does not reload the document).
        client.cmd("WebDriver:Navigate", {"url": "about:blank"})
        _, url = service.create_invite(label="Denied Test")
        client.cmd("WebDriver:Navigate", {"url": url})
        # Always verify the explicit NotAllowedError permission-denial branch in guest.js
        # (on headless CI VMs without /dev/video*, getUserMedia rejects with NotFoundError first).
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if client.execute_js("return !document.getElementById('lobby-view').hidden;"):
                break
            time.sleep(0.1)
        # Wait briefly for boot()'s initial media attempt to settle, then override getUserMedia
        # and trigger a fresh openLocalMedia() (guest.js's openMediaSeq also guards stale calls).
        settle = time.monotonic() + 3.0
        while time.monotonic() < settle:
            if client.execute_js(
                "return !document.getElementById('media-error-box').hidden "
                "|| !!(document.getElementById('lobby-video').srcObject);"
            ):
                break
            time.sleep(0.1)
        client.execute_js(
            "navigator.mediaDevices.getUserMedia = () => Promise.reject("
            "  Object.assign(new Error('Permission denied'), {name: 'NotAllowedError'}));"
            "openLocalMedia();"
        )
        media_notice = ""
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            media_notice = client.execute_js(
                "const b = document.getElementById('media-error-box');"
                "return (b && !b.hidden) ? b.textContent : '';"
            ) or ""
            if "permission was denied" in media_notice.lower():
                break
            time.sleep(0.1)
        assert "permission was denied" in media_notice.lower()

        # Invalid token join attempt shows clear error message in join-error-box
        client.cmd("WebDriver:Navigate", {"url": "about:blank"})
        client.cmd("WebDriver:Navigate", {"url": f"https://127.0.0.1:{service.port}/guest#invite=bogus-invalid-token"})
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if client.execute_js("return !document.getElementById('lobby-view').hidden;"):
                break
            time.sleep(0.1)
        client.execute_js("document.getElementById('join-btn').click();")
        join_err = ""
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            join_err = client.execute_js(
                "const b = document.getElementById('join-error-box');"
                "return (b && !b.hidden) ? b.textContent : '';"
            ) or ""
            if join_err:
                break
            time.sleep(0.1)
        assert "invalid" in join_err.lower()
    finally:
        if client is not None:
            client.close()
        if ff_proc is not None:
            ff_proc.terminate()
            try:
                ff_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                ff_proc.kill()
        service.stop()
