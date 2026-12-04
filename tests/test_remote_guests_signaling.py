"""Tests for Remote Guests signaling, invite security, SSE events, and config persistence."""

from __future__ import annotations

import base64
import http.client
import json
import ssl
import threading
import time

import pytest

from anycam import model
from anycam.guests import (
    gstreamer_stun_uri,
    gstreamer_turn_uri,
    guest_audio_channel,
    guest_channel,
    normalize_ice_url,
    normalize_public_url,
    sanitize_display_name,
)
from anycam.guests.server import GuestService
from anycam.guests.session import GuestAuthError, GuestSessionStore


def _https_request(host: str, port: int, method: str, path: str,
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
        return resp.status, dict(resp.getheaders()), raw
    finally:
        conn.close()


def test_ice_and_channel_helpers():
    assert guest_channel("guest_123") == "anycam-guest-guest_123"
    assert guest_audio_channel("guest_123") == "anycam-guest-guest_123-audio"
    assert sanitize_display_name("  Alice \x00\n Bob  ") == "Alice Bob"
    assert sanitize_display_name("   ") == "Guest"

    assert normalize_ice_url("stun:stun.l.google.com:19302", allowed_schemes=("stun", "stuns")) == "stun:stun.l.google.com:19302"
    assert normalize_ice_url("stun://stun.example.com:3478", allowed_schemes=("stun", "stuns")) == "stun:stun.example.com:3478"
    assert normalize_ice_url("http://bad.example.com", allowed_schemes=("stun", "stuns")) == ""
    assert gstreamer_stun_uri("stun:stun.l.google.com:19302") == "stun://stun.l.google.com:19302"
    assert gstreamer_turn_uri("turns:turn.example.com:5349", "alice", "p@ss:word") == "turns://alice:p%40ss%3Aword@turn.example.com:5349"
    assert normalize_public_url("https://studio.example.com/anycam/") == "https://studio.example.com/anycam"
    assert normalize_public_url("http://insecure.example.com") == ""


def test_session_store_invite_validation_expiry_revocation_and_limits():
    now = [1000.0]
    store = GuestSessionStore(max_guests=2, default_ttl_s=120.0, clock=lambda: now[0])

    inv1, tok1 = store.create_invite(label="Interview", ttl_seconds=60.0, max_uses=1)
    assert len(tok1) >= 24
    assert inv1.is_usable(now[0])

    # Invalid token rejected
    with pytest.raises(GuestAuthError) as exc:
        store.join("wrong-token", "Mallory", remote_addr="10.0.0.1")
    assert exc.value.code == "invalid_token"

    # Valid join lands in waiting room (NOT accepted)
    sess1, cred1 = store.join(tok1, "Alice", remote_addr="10.0.0.2")
    assert sess1.state == "waiting"
    assert sess1.name == "Alice"
    assert store.authenticate(cred1) is sess1
    assert store.authenticate(f"{sess1.guest_id}.wrong") is None

    # Single-use token cannot be reused
    with pytest.raises(GuestAuthError) as exc:
        store.join(tok1, "Bob", remote_addr="10.0.0.3")
    assert exc.value.code == "token_used"

    # Expired invite rejected
    inv_exp, tok_exp = store.create_invite(ttl_seconds=30.0)
    now[0] += 35.0
    assert inv_exp.is_expired(now[0])
    with pytest.raises(GuestAuthError) as exc:
        store.join(tok_exp, "Late", remote_addr="10.0.0.4")
    assert exc.value.code == "expired_token"
    assert exc.value.status == 410

    # Revoked invite rejected
    inv_rev, tok_rev = store.create_invite(ttl_seconds=300.0)
    assert store.revoke_invite(inv_rev.invite_id) is True
    with pytest.raises(GuestAuthError) as exc:
        store.join(tok_rev, "Revoked", remote_addr="10.0.0.5")
    assert exc.value.code == "revoked_token"

    # Concurrent guest limit enforced (max_guests=2)
    _, tok_multi = store.create_invite(ttl_seconds=300.0, max_uses=5)
    sess2, _ = store.join(tok_multi, "Bob", remote_addr="10.0.0.6")
    assert store.active_count() == 2
    with pytest.raises(GuestAuthError) as exc:
        store.join(tok_multi, "Charlie", remote_addr="10.0.0.7")
    assert exc.value.code == "limit_reached"
    assert exc.value.status == 503

    # Disconnecting frees a slot
    store.disconnect(sess2.guest_id)
    assert store.active_count() == 1
    sess3, _ = store.join(tok_multi, "Charlie", remote_addr="10.0.0.8")
    assert sess3.state == "waiting"


def test_session_store_rate_limits_bruteforce():
    now = [5000.0]
    store = GuestSessionStore(clock=lambda: now[0])
    for _ in range(15):
        with pytest.raises(GuestAuthError) as exc:
            store.join("bad", "Attacker", remote_addr="192.0.2.99")
        assert exc.value.code == "invalid_token"
    with pytest.raises(GuestAuthError) as exc:
        store.join("bad", "Attacker", remote_addr="192.0.2.99")
    assert exc.value.code == "rate_limited"
    assert exc.value.status == 429


def test_guest_service_https_signaling_and_sse_lifecycle(tmp_path):
    events: list[tuple[str, str, str]] = []
    fake_peers: dict[str, object] = {}

    class FakePeer:
        def __init__(self, session):
            self.session = session
            self.offers: list[str] = []
            self.candidates: list[tuple[int, str]] = []
            self.controls: list[dict] = []
            self.stopped = False
            self.frames = 42
            self.last_frame = time.monotonic()
            self.closed = False
            self.error = ""
            fake_peers[session.guest_id] = self

        def answer(self, offer_sdp: str) -> str:
            self.offers.append(offer_sdp)
            # Emit a host trickle ICE candidate onto the guest's SSE queue
            self.session.push_event("ice", {"sdpMLineIndex": 0, "candidate": "candidate:1 1 UDP 1 127.0.0.1 5000 typ host"})
            return "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=AnyCam\r\nt=0 0\r\n"

        def add_ice_candidate(self, mline: int, cand: str) -> bool:
            self.candidates.append((mline, cand))
            return True

        def apply_controls(self, **kwargs) -> None:
            self.controls.append(kwargs)

        def stop(self) -> None:
            self.stopped = True
            self.closed = True

    service = GuestService(
        cert_dir=tmp_path / "certs",
        host="127.0.0.1",
        port=0,
        stun_url="stun:stun.l.google.com:19302",
        turn_url="turns:turn.example.com:5349",
        turn_username="user1",
        turn_credential="secret1",
        on_event=lambda ev, gid, detail: events.append((ev, gid, detail)),
        peer_factory=FakePeer,
    )
    service.start()
    try:
        # Health & invite URL fragment
        status, hdrs, raw = _https_request("127.0.0.1", service.port, "GET", "/api/guest/health")
        assert status == 200 and json.loads(raw) == {"ok": True}
        assert hdrs.get("X-Frame-Options") == "DENY"
        assert hdrs.get("X-Content-Type-Options") == "nosniff"

        invite_info, url = service.create_invite(label="Podcast")
        assert invite_info["usable"] is True
        assert f"https://127.0.0.1:{service.port}/guest#invite=" in url
        raw_token = url.split("#invite=", 1)[1]

        # Join guest with a tiny valid JPEG preview header
        tiny_jpeg = base64.b64encode(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\xff\xd9").decode("ascii")
        status, _, raw = _https_request("127.0.0.1", service.port, "POST", "/api/guest/join", {
            "token": raw_token,
            "name": "Dana",
            "video": True,
            "audio": False,
            "preview_jpeg": f"data:image/jpeg;base64,{tiny_jpeg}",
        })
        assert status == 200
        joined = json.loads(raw)
        gid = joined["guest_id"]
        auth = {"Authorization": f"Bearer {joined['credential']}"}
        assert joined["state"] == "waiting"
        assert service.store.get(gid).preview_jpeg.startswith(b"\xff\xd8")

        # Cannot send SDP offer BEFORE host accepts!
        status, _, raw = _https_request("127.0.0.1", service.port, "POST", "/api/guest/offer",
                                        {"sdp": "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"}, auth)
        assert status == 403
        assert json.loads(raw)["code"] == "not_accepted"

        # Status before acceptance hides TURN credentials
        status, _, raw = _https_request("127.0.0.1", service.port, "GET", "/api/guest/status", headers=auth)
        assert status == 200
        assert json.loads(raw)["ice_servers"] == []

        # Open SSE stream in background thread and verify live push of accept + ice + controls + disconnect
        sse_lines: list[str] = []
        sse_ready = threading.Event()

        def read_sse():
            ctx = ssl._create_unverified_context()
            conn = http.client.HTTPSConnection("127.0.0.1", service.port, timeout=5.0, context=ctx)
            try:
                conn.request("GET", "/api/guest/events", headers=auth)
                resp = conn.getresponse()
                assert resp.status == 200
                sse_ready.set()
                while True:
                    line = resp.readline()
                    if not line:
                        break
                    sse_lines.append(line.decode("utf-8").strip())
            finally:
                conn.close()

        sse_thread = threading.Thread(target=read_sse, daemon=True)
        sse_thread.start()
        assert sse_ready.wait(3.0)

        # Host accepts guest
        assert service.accept_guest(gid) is not None

        # Status now includes STUN + TURN servers
        status, _, raw = _https_request("127.0.0.1", service.port, "GET", "/api/guest/status", headers=auth)
        assert status == 200
        ice = json.loads(raw)["ice_servers"]
        assert len(ice) == 2
        assert ice[1]["username"] == "user1" and ice[1]["credential"] == "secret1"

        # Offer now succeeds and returns SDP answer
        status, _, raw = _https_request("127.0.0.1", service.port, "POST", "/api/guest/offer",
                                        {"sdp": "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"}, auth)
        assert status == 200
        assert json.loads(raw)["type"] == "answer"
        assert gid in fake_peers

        # Trickle ICE candidate forwarded to peer
        status, _, raw = _https_request("127.0.0.1", service.port, "POST", "/api/guest/ice",
                                        {"sdpMLineIndex": 0, "candidate": "candidate:0 1 UDP 1 192.0.2.1 4000 typ host"}, auth)
        assert status == 200 and json.loads(raw)["ok"] is True
        assert len(fake_peers[gid].candidates) == 1

        # Independent host mute controls propagated to peer + SSE
        service.set_host_controls(gid, host_audio_muted=True, send_host_video=False)
        assert fake_peers[gid].controls[-1]["host_audio_muted"] is True
        assert fake_peers[gid].controls[-1]["send_host_video"] is False

        # Host disconnects guest -> peer stopped and SSE closes cleanly
        service.disconnect_guest(gid, reason="Show ended")
        sse_thread.join(timeout=3.0)
        assert not sse_thread.is_alive()
        assert fake_peers[gid].stopped is True

        joined_sse = "\n".join(sse_lines)
        assert "event: snapshot" in joined_sse
        assert "event: accepted" in joined_sse
        assert "event: ice" in joined_sse
        assert "event: controls" in joined_sse
        assert "event: disconnected" in joined_sse
    finally:
        service.stop()


def test_guest_config_persistence_and_turn_keyring_protection(memory_keyring):
    proj = model.Project()
    proj.guests.turn_url = "turns:turn.example.com:5349"
    proj.guests.turn_username = "studio"
    proj.guests.turn_credential = "super-secret-turn-pass"
    proj.guests.public_url = "https://guest.example.com"
    proj.guests.max_guests = 3

    saved = model.protected_project(proj.to_dict())
    assert "super-secret-turn-pass" not in json.dumps(saved)
    assert saved["guests"]["turn_credential"].startswith("${secret:")

    restored = model.Project.from_dict(saved)
    assert restored.guests.turn_credential == "super-secret-turn-pass"
    assert restored.guests.turn_url == "turns:turn.example.com:5349"
    assert restored.guests.public_url == "https://guest.example.com"
    assert restored.guests.max_guests == 3


def test_security_csrf_credential_revocation_waiting_expiry_and_sse_supersede(tmp_path):
    # 1. Waiting-room auto-expiry frees capacity slots
    now = [1000.0]
    store = GuestSessionStore(max_guests=1, waiting_timeout_s=30.0, clock=lambda: now[0])
    _, tok = store.create_invite(max_uses=2)
    sess, cred = store.join(tok, "Idle Guest", remote_addr="10.0.0.1")
    assert store.active_count() == 1
    now[0] += 35.0
    assert store.active_count() == 0
    assert store.authenticate(cred) is None  # credential wiped on expiry!
    # Slot is now free for a second guest
    sess2, _ = store.join(tok, "Next Guest", remote_addr="10.0.0.2")
    assert sess2.state == "waiting"

    # 2. Live HTTPS CSRF guard, SDP/ICE sanitization, credential revocation, SSE supersede, multi-TURN
    service = GuestService(
        cert_dir=tmp_path / "certs",
        host="127.0.0.1",
        port=0,
        stun_url="stun:stun1.example.com:19302, stun:stun2.example.com:19302",
        turn_url="turn:turn.example.com:3478?transport=udp, turns:turn.example.com:5349?transport=tcp",
        turn_username="u",
        turn_credential="p",
        ice_transport_policy="relay",
    )
    service.start()
    try:
        ice = service.ice_servers()
        assert ice[0]["urls"] == ["stun:stun1.example.com:19302", "stun:stun2.example.com:19302"]
        assert ice[1]["urls"] == [
            "turn:turn.example.com:3478?transport=udp",
            "turns:turn.example.com:5349?transport=tcp",
        ]

        _, url = service.create_invite(max_uses=3)
        raw_token = url.split("#invite=", 1)[1]

        # Cross-origin POST refused (CSRF guard)
        st, _, raw = _https_request(
            "127.0.0.1", service.port, "POST", "/api/guest/join",
            {"token": raw_token, "name": "Evil"},
            headers={"Origin": "https://evil.example.org"},
        )
        assert st == 403 and json.loads(raw)["code"] == "forbidden_origin"

        st, _, raw = _https_request(
            "127.0.0.1", service.port, "POST", "/api/guest/join",
            {"token": raw_token, "name": "Evil2"},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert st == 403 and json.loads(raw)["code"] == "forbidden_origin"

        # Same-origin join succeeds
        st, _, raw = _https_request(
            "127.0.0.1", service.port, "POST", "/api/guest/join",
            {"token": raw_token, "name": "Alice"},
            headers={"Origin": f"https://127.0.0.1:{service.port}"},
        )
        assert st == 200
        joined = json.loads(raw)
        gid = joined["guest_id"]
        auth = {"Authorization": f"Bearer {joined['credential']}"}
        service.accept_guest(gid)

        # Oversized SDP rejected (400)
        st, _, _ = _https_request(
            "127.0.0.1", service.port, "POST", "/api/guest/offer",
            {"sdp": "v=0\r\n" + ("a" * 50000)}, headers=auth,
        )
        assert st == 400

        # CRLF-injected ICE candidate rejected (400)
        st, _, _ = _https_request(
            "127.0.0.1", service.port, "POST", "/api/guest/ice",
            {"sdpMLineIndex": 0, "candidate": "candidate:1 1 UDP 1 1.2.3.4 5 typ host\r\na=bad"},
            headers=auth,
        )
        assert st == 400

        # Opening a 2nd SSE stream supersedes and closes the 1st stream immediately
        first_closed = threading.Event()
        first_ready = threading.Event()

        def open_sse(ready_ev, closed_ev):
            ctx = ssl._create_unverified_context()
            conn = http.client.HTTPSConnection("127.0.0.1", service.port, timeout=5.0, context=ctx)
            try:
                conn.request("GET", "/api/guest/events", headers=auth)
                resp = conn.getresponse()
                assert resp.status == 200
                ready_ev.set()
                while resp.readline():
                    pass
            finally:
                conn.close()
                closed_ev.set()

        t1 = threading.Thread(target=open_sse, args=(first_ready, first_closed), daemon=True)
        t1.start()
        assert first_ready.wait(3.0)

        second_ready = threading.Event()
        second_closed = threading.Event()
        t2 = threading.Thread(target=open_sse, args=(second_ready, second_closed), daemon=True)
        t2.start()
        assert second_ready.wait(3.0)
        assert first_closed.wait(3.0), "superseding SSE stream did not close the earlier one"

        # Disconnect revokes bearer credential immediately
        service.disconnect_guest(gid)
        assert second_closed.wait(3.0)
        st, _, _ = _https_request("127.0.0.1", service.port, "GET", "/api/guest/status", headers=auth)
        assert st == 401
    finally:
        service.stop()


def test_network_drop_enters_reconnect_grace_and_recovers_or_expires(tmp_path):
    events: list[tuple[str, str, str]] = []
    peers: list[object] = []

    class FlakyPeer:
        def __init__(self, session):
            self.session = session
            self.stopped = False
            self.closed = False
            self.frames = 10
            self.last_frame = time.monotonic()
            self.error = ""
            peers.append(self)

        def answer(self, _sdp: str) -> str:
            return "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"

        def add_ice_candidate(self, _m: int, _c: str) -> bool:
            return True

        def stop(self) -> None:
            self.stopped = True
            self.closed = True

    service = GuestService(
        cert_dir=tmp_path / "certs",
        host="127.0.0.1",
        port=0,
        reconnect_grace_s=0.6,
        on_event=lambda ev, gid, detail: events.append((ev, gid, detail)),
        peer_factory=FlakyPeer,
    )
    service.start()
    try:
        _, url = service.create_invite()
        tok = url.split("#invite=", 1)[1]
        sess, cred = service.join_guest(token=tok, display_name="Maya")
        gid = sess.guest_id
        service.accept_guest(gid)
        service.handle_offer(gid, "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n")
        service._on_peer_event(gid, "connected", "")
        assert service.store.get(gid).state == "live"

        # Transient ICE failure -> enters "reconnecting" (NOT terminal "disconnected"!)
        service._on_peer_event(gid, "failed", "Wi-Fi dropped")
        assert service.store.get(gid).state == "reconnecting"
        assert service.store.authenticate(cred) is not None  # credential still valid during grace!

        # Guest recovers within grace window via ICE restart offer
        service.handle_offer(gid, "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n", ice_restart=True)
        service._on_peer_event(gid, "connected", "")
        assert service.store.get(gid).state == "live"
        assert len(peers) == 2

        # Second drop where guest does NOT return -> grace timer expires cleanly
        service._on_peer_event(gid, "failed", "Lost permanently")
        assert service.store.get(gid).state == "reconnecting"
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and service.store.get(gid).state != "disconnected":
            time.sleep(0.05)
        assert service.store.get(gid).state == "disconnected"
        assert service.store.authenticate(cred) is None
        assert any(ev == "disconnected" and g == gid for ev, g, _ in events)
    finally:
        service.stop()


def test_free_public_tunnel_helper_parses_url_and_cleans_up(monkeypatch, tmp_path):
    import io

    from anycam.guests import tunnel as tunnel_mod

    real_which = tunnel_mod.shutil.which
    svc = GuestService(cert_dir=tmp_path / "certs", host="127.0.0.1", port=0)
    svc.start()
    try:
        # When no tunnel binary is present, install_hint guides user to 100% free cloudflared
        monkeypatch.setattr(
            tunnel_mod.shutil, "which",
            lambda cmd: None if cmd in ("cloudflared", "tailscale") else real_which(cmd),
        )
        assert tunnel_mod.detect_free_tunnel_provider() == ""
        assert "cloudflared" in tunnel_mod.install_hint()

        # Simulated cloudflared quick tunnel emitting a free trycloudflare.com HTTPS URL
        terminated = []

        class FakePopen:
            def __init__(self, cmd, **_kwargs):
                self.cmd = cmd
                self._rc = None
                self.stdout = io.StringIO(
                    "2026-12-04 INF Requesting new quick Tunnel...\n"
                    "2026-12-04 INF |  https://demo-anycam-free.trycloudflare.com  |\n"
                )

            def poll(self):
                return self._rc

            def terminate(self):
                terminated.append(True)
                self._rc = 0

            def wait(self, timeout=None):
                return 0

        monkeypatch.setattr(
            tunnel_mod.shutil, "which",
            lambda cmd: "/usr/bin/cloudflared" if cmd == "cloudflared" else (None if cmd == "tailscale" else real_which(cmd)),
        )
        monkeypatch.setattr(tunnel_mod.subprocess, "Popen", FakePopen)

        pub = svc.start_free_tunnel()
        assert pub == "https://demo-anycam-free.trycloudflare.com"
        _, inv_url = svc.create_invite()
        assert inv_url.startswith("https://demo-anycam-free.trycloudflare.com/guest#invite=")
        svc.stop_free_tunnel()
        assert terminated == [True]
        assert svc.public_url == ""
    finally:
        svc.stop()
