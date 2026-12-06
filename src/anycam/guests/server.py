"""HTTPS + SSE signaling server for Remote Guests.

Reuses AnyCam's hardened TLS certificate helpers (:mod:`anycam.phone.tls`) and
anti-Slowloris deadline I/O, running entirely on background daemon threads with
no Qt imports.  Reports lifecycle changes to AnyCam via ``on_event(event,
guest_id, detail)``.
"""

from __future__ import annotations

import base64
import http.server
import io
import json
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from urllib.parse import urlsplit

from ..phone.tls import ensure_certificate, fingerprint, lan_address
from . import (
    DEFAULT_STUN_URL,
    GUEST_PORT,
    GUEST_RETURN_AUDIO_CHANNEL,
    GUEST_RETURN_VIDEO_CHANNEL,
    normalize_public_url,
    parse_ice_urls,
)
from .session import (
    DEFAULT_INVITE_TTL_S,
    DEFAULT_MAX_GUESTS,
    DEFAULT_WAITING_TIMEOUT_S,
    MAX_PREVIEW_JPEG_BYTES,
    STREAM_ALLOWED_STATES,
    TERMINAL_GUEST_STATES,
    GuestAuthError,
    GuestSession,
    GuestSessionStore,
)

MAX_BODY = 128 * 1024
MAX_SDP_BYTES = 48 * 1024
MAX_CONNECTIONS = 48
MAX_SSE_CLIENTS = 16
HANDSHAKE_TIMEOUT_S = 15.0
REQUEST_DEADLINE_S = 15.0
SSE_KEEPALIVE_S = 12.0
DEFAULT_RECONNECT_GRACE_S = 30.0
STALL_THRESHOLD_S = 10.0

STATIC_ROUTES = {
    "/": ("guest.html", "text/html; charset=utf-8"),
    "/guest": ("guest.html", "text/html; charset=utf-8"),
    "/guest.html": ("guest.html", "text/html; charset=utf-8"),
    "/guest.js": ("guest.js", "text/javascript; charset=utf-8"),
    "/guest.css": ("guest.css", "text/css; charset=utf-8"),
}

EventHandler = Callable[[str, str, str], None]


def _format_host(host: str) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _load_static(name: str) -> bytes:
    path = resources.files(__package__).joinpath("static", name)
    if path.is_file():
        return path.read_bytes()
    if name.endswith(".html"):
        return b"<!doctype html><html><head><meta charset='utf-8'><title>AnyCam Guest</title></head><body><h1>AnyCam Remote Guest</h1></body></html>"
    return b""


class _DeadlineRawIO(io.RawIOBase):
    """Readable socket stream capped by a wall-clock deadline (anti-Slowloris)."""

    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self._sock = sock
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("request deadline exceeded")
        self._sock.settimeout(remaining)
        try:
            return self._sock.recv_into(b)
        except ssl.SSLWantReadError:
            raise TimeoutError("request deadline exceeded") from None


class _GuestTLSServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, context: ssl.SSLContext | None,
                 service: "GuestService"):
        self.address_family = (
            socket.AF_INET6 if ":" in str(address[0]) else socket.AF_INET
        )
        self.context = context
        self.service = service
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def finish_request(self, request, client_address):
        if self.context is None:
            super().finish_request(request, client_address)
            return
        request.settimeout(HANDSHAKE_TIMEOUT_S)
        try:
            tls = self.context.wrap_socket(request, server_side=True)
        except (OSError, ssl.SSLError):
            return
        try:
            super().finish_request(tls, client_address)
        finally:
            try:
                tls.close()
            except OSError:
                pass

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError, ssl.SSLError)):
            return
        super().handle_error(request, client_address)


class _GuestHandler(http.server.BaseHTTPRequestHandler):
    server_version = "AnyCam"
    sys_version = ""
    server: _GuestTLSServer

    def setup(self) -> None:
        super().setup()
        self._deadline = time.monotonic() + REQUEST_DEADLINE_S
        self.connection.settimeout(REQUEST_DEADLINE_S)
        self.rfile = io.BufferedReader(_DeadlineRawIO(self.connection, self._deadline))

    def log_message(self, format, *args):  # noqa: A002
        return

    # ---------------------------------------------------------------- helpers
    def _send(self, status: int, body: bytes = b"",
              content_type: str = "application/json",
              headers: dict[str, str] | None = None) -> None:
        self.connection.settimeout(REQUEST_DEADLINE_S)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.close_connection:
            self.send_header("Connection", "close")
        if content_type.startswith("text/html"):
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; frame-ancestors 'none'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; "
                "media-src 'self' blob: mediastream:; "
                "connect-src 'self'",
            )
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)
        if self.close_connection:
            try:
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"))

    def _origin_allowed(self) -> bool:
        """Reject cross-site browser POSTs (CSRF guard on LAN/public endpoints)."""
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if fetch_site == "cross-site":
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        parsed = urlsplit(origin)
        if not parsed.netloc:
            return False
        allowed: set[str] = set()
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if host_hdr:
            allowed.add(host_hdr)
        service = self.server.service
        if service.host:
            allowed.add(f"{_format_host(service.host)}:{service.port}".lower())
        if service.public_url:
            pub = urlsplit(service.public_url)
            if pub.netloc:
                allowed.add(pub.netloc.lower())
        return parsed.netloc.lower() in allowed

    def _read_json(self) -> tuple[dict | None, int, str]:
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return None, 411, "chunked transfer encoding is not supported"
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return {}, 0, ""
        text = raw_len.strip()
        if not text or not text.isascii() or not text.isdigit():
            self.close_connection = True
            return None, 400, "invalid Content-Length"
        length = int(text)
        if length > MAX_BODY:
            self.close_connection = True
            return None, 413, "request body too large"
        if length == 0:
            return {}, 0, ""
        raw = self.rfile.read(length)
        if len(raw) < length:
            self.close_connection = True
            return None, 400, "incomplete request body"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None, 400, "malformed JSON body"
        if not isinstance(parsed, dict):
            return None, 400, "JSON body must be an object"
        return parsed, 0, ""

    def _guest(self) -> GuestSession | None:
        header = self.headers.get("Authorization") or ""
        scheme, _, cred = header.partition(" ")
        if scheme.lower() != "bearer":
            return None
        return self.server.service.store.authenticate(cred.strip())

    def _client_ip(self) -> str:
        if self.client_address:
            return str(self.client_address[0])
        return ""

    # ------------------------------------------------------------------ SSE
    def _serve_sse(self, session: GuestSession) -> None:
        service = self.server.service
        if not service._acquire_sse_slot():
            return self._json(503, {"error": "too many signaling streams", "code": "sse_limit"})
        self.close_connection = True
        sse_gen = session.register_sse()
        raw_last = self.headers.get("Last-Event-ID") or "0"
        try:
            last_seq = max(0, int(raw_last.strip()))
        except ValueError:
            last_seq = 0
        try:
            self.connection.settimeout(SSE_KEEPALIVE_S + 5.0)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            snapshot = json.dumps({
                "state": session.state,
                "ice_servers": service.ice_servers() if session.state in STREAM_ALLOWED_STATES else [],
                "ice_transport_policy": service.ice_transport_policy,
                "host_video_muted": session.host_video_muted,
                "host_audio_muted": session.host_audio_muted,
                "send_host_video": session.send_host_video,
                "send_host_audio": session.send_host_audio,
            })
            self.wfile.write(f"event: snapshot\ndata: {snapshot}\n\n".encode("utf-8"))
            self.wfile.flush()

            while (service.running
                   and session.state not in TERMINAL_GUEST_STATES
                   and session.is_sse_current(sse_gen)):
                events = session.read_events(last_seq, timeout=SSE_KEEPALIVE_S, sse_gen=sse_gen)
                if not service.running or not session.is_sse_current(sse_gen):
                    break
                if events:
                    for seq, ev_type, payload in events:
                        last_seq = max(last_seq, seq)
                        chunk = (
                            f"id: {seq}\n"
                            f"event: {ev_type}\n"
                            f"data: {json.dumps(payload)}\n\n"
                        ).encode("utf-8")
                        self.wfile.write(chunk)
                    self.wfile.flush()
                else:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            if session.is_sse_current(sse_gen):
                tail = session.read_events(last_seq, timeout=0.0, sse_gen=sse_gen)
                for seq, ev_type, payload in tail:
                    chunk = (
                        f"id: {seq}\n"
                        f"event: {ev_type}\n"
                        f"data: {json.dumps(payload)}\n\n"
                    ).encode("utf-8")
                    self.wfile.write(chunk)
                if tail:
                    self.wfile.flush()
        except OSError:
            pass
        finally:
            service._release_sse_slot()

    # ---------------------------------------------------------------- routes
    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/guest/health":
            return self._json(200, {"ok": True})
        if path == "/api/guest/status":
            session = self._guest()
            if session is None:
                return self._json(401, {"error": "unauthorized", "code": "unauthorized"})
            service = self.server.service
            payload = session.to_status_dict()
            payload["ice_servers"] = (
                service.ice_servers() if session.state in STREAM_ALLOWED_STATES else []
            )
            payload["ice_transport_policy"] = service.ice_transport_policy
            return self._json(200, payload)
        if path == "/api/guest/events":
            session = self._guest()
            if session is None:
                return self._json(401, {"error": "unauthorized", "code": "unauthorized"})
            return self._serve_sse(session)
        static = STATIC_ROUTES.get(path)
        if static is None:
            return self._send(404, b"not found", "text/plain")
        filename, content_type = static
        return self._send(200, _load_static(filename), content_type)

    def do_POST(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path not in (
            "/api/guest/join",
            "/api/guest/offer",
            "/api/guest/ice",
            "/api/guest/media",
            "/api/guest/leave",
        ):
            self.close_connection = True
            return self._json(404, {"error": "not found"})

        if not self._origin_allowed():
            self.close_connection = True
            return self._json(403, {"error": "cross-origin request refused", "code": "forbidden_origin"})

        session: GuestSession | None = None
        if path != "/api/guest/join":
            session = self._guest()
            if session is None:
                self.close_connection = True
                return self._json(401, {"error": "unauthorized", "code": "unauthorized"})

        data, err_status, err_msg = self._read_json()
        if data is None:
            return self._json(err_status, {"error": err_msg})

        service = self.server.service

        if path == "/api/guest/join":
            try:
                joined, credential = service.join_guest(
                    token=str(data.get("token") or ""),
                    display_name=str(data.get("name") or ""),
                    remote_addr=self._client_ip(),
                    video_enabled=bool(data.get("video", True)),
                    audio_enabled=bool(data.get("audio", True)),
                    preview_jpeg_b64=str(data.get("preview_jpeg") or ""),
                )
            except GuestAuthError as exc:
                return self._json(exc.status, {"error": exc.message, "code": exc.code})
            return self._json(200, {
                "guest_id": joined.guest_id,
                "credential": credential,
                "name": joined.name,
                "state": joined.state,
            })

        assert session is not None
        if path == "/api/guest/leave":
            service.guest_leave(session.guest_id)
            return self._json(200, {"ok": True})

        if path == "/api/guest/media":
            preview_bytes: bytes | None = None
            raw_b64 = data.get("preview_jpeg")
            if isinstance(raw_b64, str) and raw_b64:
                preview_bytes = _decode_preview_jpeg(raw_b64)
            service.update_guest_media(
                session.guest_id,
                video_enabled=data.get("video") if "video" in data else None,
                audio_enabled=data.get("audio") if "audio" in data else None,
                preview_jpeg=preview_bytes,
            )
            return self._json(200, {"ok": True})

        if path == "/api/guest/offer":
            if session.state not in STREAM_ALLOWED_STATES:
                return self._json(403, {
                    "error": "Waiting for host approval before connecting.",
                    "code": "not_accepted",
                })
            sdp = data.get("sdp")
            if (not isinstance(sdp, str)
                    or len(sdp) > MAX_SDP_BYTES
                    or "\x00" in sdp
                    or "v=0" not in sdp):
                return self._json(400, {"error": "invalid SDP offer", "code": "invalid_sdp"})
            try:
                answer_sdp = service.handle_offer(
                    session.guest_id, sdp, ice_restart=bool(data.get("ice_restart", False)))
            except ValueError as exc:
                return self._json(400, {"error": str(exc), "code": "invalid_sdp"})
            except Exception as exc:  # noqa: BLE001
                print(f"[guest] offer failed for {session.guest_id}: {exc}",
                      file=sys.stderr, flush=True)
                return self._json(503, {"error": "could not establish WebRTC session", "code": "webrtc_error"})
            return self._json(200, {"type": "answer", "sdp": answer_sdp})

        if path == "/api/guest/ice":
            if session.state not in STREAM_ALLOWED_STATES:
                return self._json(403, {"error": "session is not active", "code": "not_accepted"})
            candidate = data.get("candidate")
            mline = data.get("sdpMLineIndex")
            if candidate is None or candidate == "":
                return self._json(200, {"ok": True})
            if (not isinstance(candidate, str)
                    or len(candidate) > 1024
                    or "\r" in candidate
                    or "\n" in candidate
                    or "\x00" in candidate):
                return self._json(400, {"error": "invalid ICE candidate"})
            try:
                mline_idx = int(mline) if mline is not None else 0
            except (TypeError, ValueError):
                return self._json(400, {"error": "invalid sdpMLineIndex"})
            if mline_idx < 0 or mline_idx > 16:
                return self._json(400, {"error": "sdpMLineIndex out of range"})
            ok = service.handle_remote_ice(session.guest_id, mline_idx, candidate)
            return self._json(200, {"ok": ok})


def _decode_preview_jpeg(raw_b64: str) -> bytes | None:
    text = raw_b64.strip()
    if text.startswith("data:image/jpeg;base64,"):
        text = text.split(",", 1)[1]
    if len(text) > (MAX_PREVIEW_JPEG_BYTES * 2):
        return None
    try:
        decoded = base64.b64decode(text, validate=True)
    except Exception:  # noqa: BLE001
        return None
    if len(decoded) > MAX_PREVIEW_JPEG_BYTES or not decoded.startswith(b"\xff\xd8"):
        return None
    return decoded


class GuestService:
    """Host-side HTTPS signaling server + multi-guest session & WebRTC coordinator."""

    def __init__(self, *, cert_dir: Path,
                 on_event: EventHandler | None = None,
                 host: str | None = None,
                 port: int = GUEST_PORT,
                 public_url: str = "",
                 stun_url: str = DEFAULT_STUN_URL,
                 turn_url: str = "",
                 turn_username: str = "",
                 turn_credential: str = "",
                 ice_transport_policy: str = "all",
                 max_guests: int = DEFAULT_MAX_GUESTS,
                 invite_ttl_s: float = DEFAULT_INVITE_TTL_S,
                 waiting_timeout_s: float = DEFAULT_WAITING_TIMEOUT_S,
                 reconnect_grace_s: float = DEFAULT_RECONNECT_GRACE_S,
                 return_video_channel: str = GUEST_RETURN_VIDEO_CHANNEL,
                 return_audio_channel: str = GUEST_RETURN_AUDIO_CHANNEL,
                 return_video_enabled: bool = True,
                 return_audio_enabled: bool = True,
                 panel_audio: bool = True,
                 shared_video_encode: bool = True,
                 peer_factory=None) -> None:
        self.cert_dir = Path(cert_dir)
        self.on_event = on_event
        self.requested_host = host
        self.port = int(port)
        self.host = ""
        self.fingerprint = ""
        self.public_url = normalize_public_url(public_url)
        self.stun_url = ", ".join(parse_ice_urls(stun_url, allowed_schemes=("stun", "stuns")))
        self.turn_url = ", ".join(parse_ice_urls(turn_url, allowed_schemes=("turn", "turns")))
        self.turn_username = str(turn_username or "").strip()
        self.turn_credential = str(turn_credential or "")
        self.ice_transport_policy = (
            "relay" if str(ice_transport_policy or "").strip().lower() == "relay" else "all"
        )
        self.reconnect_grace_s = max(0.5, float(reconnect_grace_s))
        self.return_video_channel = return_video_channel
        self.return_audio_channel = return_audio_channel
        self.return_video_enabled = bool(return_video_enabled)
        self.return_audio_enabled = bool(return_audio_enabled)
        self.panel_audio = bool(panel_audio)
        self.shared_video_encode = bool(shared_video_encode)
        self._peer_factory = peer_factory
        self.store = GuestSessionStore(
            max_guests=max_guests,
            default_ttl_s=invite_ttl_s,
            waiting_timeout_s=waiting_timeout_s,
        )
        self._httpd: _GuestTLSServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._stopped = False
        self._sse_clients = 0
        self._audio_fanout = None
        self._video_encoder = None
        self._tunnel = None
        self._reconnect_timers: dict[str, threading.Timer] = {}
        self.peers: dict[str, object] = {}

    # -------------------------------------------------------------- lifecycle
    @property
    def running(self) -> bool:
        return self._httpd is not None

    def _acquire_sse_slot(self) -> bool:
        with self._lock:
            if self._sse_clients >= MAX_SSE_CLIENTS:
                return False
            self._sse_clients += 1
            return True

    def _release_sse_slot(self) -> None:
        with self._lock:
            self._sse_clients = max(0, self._sse_clients - 1)

    def start(self) -> None:
        if self._httpd is not None:
            return
        host = self.requested_host or lan_address()
        cert, key = ensure_certificate(self.cert_dir, host)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        try:
            httpd = _GuestTLSServer((host, self.port), _GuestHandler, context, self)
        except OSError as exc:
            raise RuntimeError(
                f"Remote Guests server cannot listen on {host}:{self.port} ({exc.strerror or exc})"
            ) from exc
        with self._lock:
            self._stopped = False
            self.host = host
            self.port = httpd.server_address[1]
            self.fingerprint = fingerprint(cert)
            self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever, name="anycam-guest-server", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            httpd, self._httpd = self._httpd, None
            peers = list(self.peers.values())
            self.peers.clear()
            timers = list(self._reconnect_timers.values())
            self._reconnect_timers.clear()
            fanout, self._audio_fanout = self._audio_fanout, None
            venc, self._video_encoder = self._video_encoder, None
            tunnel, self._tunnel = self._tunnel, None
        for timer in timers:
            timer.cancel()
        if tunnel is not None:
            try:
                tunnel.stop()
            except Exception:  # noqa: BLE001
                pass
        self.store.close_all("Host closed Remote Guests.")
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        for peer in peers:
            try:
                peer.stop()
            except Exception:  # noqa: BLE001
                pass
        if venc is not None:
            try:
                venc.stop()
            except Exception:  # noqa: BLE001
                pass
        if fanout is not None:
            try:
                fanout.stop()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ configuration
    def configure(self, *, public_url: str | None = None,
                  stun_url: str | None = None,
                  turn_url: str | None = None,
                  turn_username: str | None = None,
                  turn_credential: str | None = None,
                  ice_transport_policy: str | None = None,
                  max_guests: int | None = None,
                  invite_ttl_s: float | None = None,
                  return_video_channel: str | None = None,
                  return_audio_channel: str | None = None,
                  return_video_enabled: bool | None = None,
                  return_audio_enabled: bool | None = None,
                  panel_audio: bool | None = None) -> None:
        with self._lock:
            if public_url is not None:
                self.public_url = normalize_public_url(public_url)
            if stun_url is not None:
                self.stun_url = ", ".join(parse_ice_urls(stun_url, allowed_schemes=("stun", "stuns")))
            if turn_url is not None:
                self.turn_url = ", ".join(parse_ice_urls(turn_url, allowed_schemes=("turn", "turns")))
            if turn_username is not None:
                self.turn_username = str(turn_username).strip()
            if turn_credential is not None:
                self.turn_credential = str(turn_credential)
            if ice_transport_policy is not None:
                pol = str(ice_transport_policy).strip().lower()
                self.ice_transport_policy = "relay" if pol == "relay" else "all"
            if return_video_channel is not None:
                self.return_video_channel = return_video_channel
            if return_audio_channel is not None:
                self.return_audio_channel = return_audio_channel
            if return_video_enabled is not None:
                self.return_video_enabled = bool(return_video_enabled)
            if return_audio_enabled is not None:
                self.return_audio_enabled = bool(return_audio_enabled)
            if panel_audio is not None:
                self.panel_audio = bool(panel_audio)
                fanout = self._audio_fanout
            else:
                fanout = None
        if fanout is not None and panel_audio is not None:
            fanout.set_panel_audio(bool(panel_audio))
        self.store.set_limits(max_guests=max_guests, default_ttl_s=invite_ttl_s)

    def set_return_video_channel(self, channel: str) -> None:
        """Switch the host return video channel on shared encoder and active peers."""
        with self._lock:
            self.return_video_channel = channel or GUEST_RETURN_VIDEO_CHANNEL
            venc = self._video_encoder
            peers = list(self.peers.values())
        if venc is not None:
            try:
                venc.set_channel(self.return_video_channel)
            except Exception:  # noqa: BLE001
                pass
        for peer in peers:
            setter = getattr(peer, "set_return_video_channel", None)
            if callable(setter):
                try:
                    setter(self.return_video_channel)
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------- free public HTTPS tunnel
    def start_free_tunnel(self, *, provider: str = "", timeout: float = 15.0) -> str:
        """Start a 100% free public HTTPS tunnel (cloudflared / tailscale) to this server."""
        from .tunnel import FreePublicTunnel

        if not self.running:
            self.start()
        with self._lock:
            if self._tunnel is None:
                self._tunnel = FreePublicTunnel()
            tunnel = self._tunnel
            host = self.host or "127.0.0.1"
            port = self.port
        url = tunnel.start(host, port, provider=provider, timeout=timeout)
        with self._lock:
            self.public_url = normalize_public_url(url)
        return self.public_url

    def stop_free_tunnel(self) -> None:
        with self._lock:
            tunnel, self._tunnel = self._tunnel, None
            old_url = tunnel.public_url if tunnel is not None else ""
            if old_url and self.public_url == normalize_public_url(old_url):
                self.public_url = ""
        if tunnel is not None:
            tunnel.stop()

    def tunnel_status(self) -> dict:
        from .tunnel import detect_free_tunnel_provider, install_hint

        with self._lock:
            tunnel = self._tunnel
        if tunnel is not None and tunnel.running and tunnel.public_url:
            return {
                "running": True,
                "provider": tunnel.provider,
                "public_url": tunnel.public_url,
                "available_provider": detect_free_tunnel_provider(),
                "install_hint": "",
            }
        avail = detect_free_tunnel_provider()
        return {
            "running": False,
            "provider": "",
            "public_url": "",
            "available_provider": avail,
            "install_hint": "" if avail else install_hint(),
        }

    def base_url(self) -> str:
        if self.public_url:
            return self.public_url
        if not self.host:
            raise RuntimeError("Remote Guests server is not running")
        return f"https://{_format_host(self.host)}:{self.port}"

    def invite_url(self, raw_token: str) -> str:
        return f"{self.base_url()}/guest#invite={raw_token}"

    def create_invite(self, *, label: str = "", ttl_seconds: float | None = None,
                      max_uses: int = 1) -> tuple[dict, str]:
        invite, raw_token = self.store.create_invite(
            label=label, ttl_seconds=ttl_seconds, max_uses=max_uses)
        url = self.invite_url(raw_token) if (self.running or self.public_url) else ""
        return invite.to_public_dict(), url

    def ice_servers(self) -> list[dict]:
        """Standard WebRTC RTCIceServer list (supports multiple STUN & TURN/TURNS URIs)."""
        servers: list[dict] = []
        with self._lock:
            stuns = parse_ice_urls(self.stun_url, allowed_schemes=("stun", "stuns"))
            turns = parse_ice_urls(self.turn_url, allowed_schemes=("turn", "turns"))
            turn_user = self.turn_username
            turn_cred = self.turn_credential
        if stuns:
            servers.append({"urls": stuns})
        if turns:
            entry: dict = {"urls": turns}
            if turn_user:
                entry["username"] = turn_user
            if turn_cred:
                entry["credential"] = turn_cred
            servers.append(entry)
        return servers

    def firewall_hint(self) -> str:
        """Check local firewall status for this server's port (empty when open or unknown)."""
        if not self.port or self.public_url:
            return ""
        try:
            from ..phone import firewall

            if firewall.blocks(self.port, host=self.host):
                fw = firewall.backend() or "firewall"
                return f"Local {fw} may block TCP port {self.port} — allow it or start a Free Public Tunnel"
        except Exception:  # noqa: BLE001
            pass
        return ""

    # --------------------------------------------------------------- events
    def emit(self, event: str, guest_id: str, detail: str = "") -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event, guest_id, detail)
        except Exception as exc:  # noqa: BLE001
            print(f"[guest] event handler failed: {exc}", file=sys.stderr, flush=True)

    # -------------------------------------------------------- reconnect grace
    def _cancel_reconnect_timeout(self, guest_id: str) -> None:
        with self._lock:
            timer = self._reconnect_timers.pop(guest_id, None)
        if timer is not None:
            timer.cancel()

    def _schedule_reconnect_timeout(self, guest_id: str, reason: str) -> None:
        with self._lock:
            if self._stopped or guest_id in self._reconnect_timers:
                return

            def _expired() -> None:
                with self._lock:
                    self._reconnect_timers.pop(guest_id, None)
                sess = self.store.get(guest_id)
                if sess is None or sess.state != "reconnecting":
                    return
                self.disconnect_guest(
                    guest_id, reason=reason or "Connection lost (reconnect timed out).")

            timer = threading.Timer(self.reconnect_grace_s, _expired)
            timer.daemon = True
            self._reconnect_timers[guest_id] = timer
            timer.start()

    def check_peer_health(self) -> None:
        """Detect silent media stalls and expired waiting-room entries."""
        expired = self.store.expire_stale_waiting()
        for sess in expired:
            self.emit("disconnected", sess.guest_id, sess.name)
        now = time.monotonic()
        with self._lock:
            items = list(self.peers.items())
        for gid, peer in items:
            sess = self.store.get(gid)
            if sess is None or sess.state != "live" or not sess.guest_video_enabled:
                continue
            last_frame = float(getattr(peer, "last_frame", 0.0))
            frames = int(getattr(peer, "frames", 0))
            if frames > 0 and last_frame > 0.0 and (now - last_frame) >= STALL_THRESHOLD_S:
                self._enter_reconnecting(gid, "Guest video stalled; attempting automatic reconnect…")

    def _enter_reconnecting(self, guest_id: str, reason: str) -> None:
        sess = self.store.get(guest_id)
        if sess is None or sess.state in TERMINAL_GUEST_STATES:
            return
        self.store.mark_state(guest_id, "reconnecting", ice_state="disconnected", error=reason)
        sess.push_event("reconnect", {"reason": reason})
        self._drop_peer_async(guest_id)
        self._schedule_reconnect_timeout(guest_id, reason)
        self.emit("reconnecting", guest_id, sess.name)

    # ----------------------------------------------------------- signaling API
    def join_guest(self, *, token: str, display_name: str, remote_addr: str = "",
                   video_enabled: bool = True, audio_enabled: bool = True,
                   preview_jpeg_b64: str = "") -> tuple[GuestSession, str]:
        session, credential = self.store.join(
            token, display_name,
            remote_addr=remote_addr,
            send_host_video=self.return_video_enabled,
            send_host_audio=self.return_audio_enabled,
        )
        preview = _decode_preview_jpeg(preview_jpeg_b64) if preview_jpeg_b64 else None
        self.store.update_guest_media(
            session.guest_id,
            video_enabled=video_enabled,
            audio_enabled=audio_enabled,
            preview_jpeg=preview,
        )
        self.emit("waiting", session.guest_id, session.name)
        return session, credential

    def accept_guest(self, guest_id: str) -> GuestSession | None:
        session = self.store.accept(
            guest_id,
            ice_servers=self.ice_servers(),
            ice_transport_policy=self.ice_transport_policy,
        )
        if session is not None:
            self.emit("accepted", guest_id, session.name)
        return session

    def reject_guest(self, guest_id: str, reason: str = "Declined by host.") -> GuestSession | None:
        self._cancel_reconnect_timeout(guest_id)
        session = self.store.reject(guest_id, reason=reason)
        self._drop_peer(guest_id)
        if session is not None:
            self.emit("rejected", guest_id, session.name)
        return session

    def disconnect_guest(self, guest_id: str, reason: str = "Disconnected by host.") -> GuestSession | None:
        self._cancel_reconnect_timeout(guest_id)
        session = self.store.disconnect(guest_id, reason=reason)
        self._drop_peer(guest_id)
        if session is not None:
            self.emit("disconnected", guest_id, session.name)
        return session

    def guest_leave(self, guest_id: str) -> None:
        self._cancel_reconnect_timeout(guest_id)
        session = self.store.disconnect(guest_id, reason="Guest left the session.")
        self._drop_peer(guest_id)
        if session is not None:
            self.emit("left", guest_id, session.name)

    def update_guest_media(self, guest_id: str, *,
                           video_enabled: bool | None = None,
                           audio_enabled: bool | None = None,
                           preview_jpeg: bytes | None = None) -> GuestSession | None:
        session = self.store.update_guest_media(
            guest_id,
            video_enabled=video_enabled,
            audio_enabled=audio_enabled,
            preview_jpeg=preview_jpeg,
        )
        if session is not None:
            self.emit("media", guest_id, session.name)
        return session

    def set_host_controls(self, guest_id: str, *,
                          host_video_muted: bool | None = None,
                          host_audio_muted: bool | None = None,
                          send_host_video: bool | None = None,
                          send_host_audio: bool | None = None) -> GuestSession | None:
        session = self.store.update_host_controls(
            guest_id,
            host_video_muted=host_video_muted,
            host_audio_muted=host_audio_muted,
            send_host_video=send_host_video,
            send_host_audio=send_host_audio,
        )
        if session is None:
            return None
        with self._lock:
            peer = self.peers.get(guest_id)
        if peer is not None:
            apply_fn = getattr(peer, "apply_controls", None)
            if callable(apply_fn):
                try:
                    apply_fn(
                        host_video_muted=session.host_video_muted,
                        host_audio_muted=session.host_audio_muted,
                        send_host_video=session.send_host_video,
                        send_host_audio=session.send_host_audio,
                    )
                except Exception:  # noqa: BLE001
                    pass
        self.emit("controls", guest_id, session.name)
        return session

    # ------------------------------------------------------------ WebRTC hook
    def _ensure_guest_return_audio_channel(self, guest_id: str) -> str:
        from .media_hub import MixMinusAudioHub

        with self._lock:
            if self._audio_fanout is None:
                self._audio_fanout = MixMinusAudioHub(
                    self.return_audio_channel, panel_audio=self.panel_audio)
            fanout = self._audio_fanout
        return fanout.add_guest(guest_id)

    def _ensure_shared_video_encoder(self):
        if not self.shared_video_encode:
            return None
        from .media_hub import SharedReturnVideoEncoder

        with self._lock:
            if self._video_encoder is None:
                self._video_encoder = SharedReturnVideoEncoder(self.return_video_channel)
            return self._video_encoder

    def _release_guest_return_audio_channel(self, guest_id: str) -> None:
        with self._lock:
            fanout = self._audio_fanout
        if fanout is not None:
            try:
                fanout.remove_guest(guest_id)
            except Exception:  # noqa: BLE001
                pass

    def _default_peer_factory(self, session: GuestSession):
        from .webrtc import GuestPeer

        dedicated_audio_ch = self._ensure_guest_return_audio_channel(session.guest_id)
        shared_venc = self._ensure_shared_video_encoder()
        peer_holder: list = []

        def _on_ev(ev: str, detail: str) -> None:
            owner = peer_holder[0] if peer_holder else None
            self._on_peer_event(session.guest_id, ev, detail, peer=owner)

        peer = GuestPeer(
            session.guest_id,
            return_video_channel=self.return_video_channel,
            return_audio_channel=dedicated_audio_ch,
            stun_url=self.stun_url,
            turn_url=self.turn_url,
            turn_username=self.turn_username,
            turn_credential=self.turn_credential,
            ice_transport_policy=self.ice_transport_policy,
            send_host_video=session.send_host_video,
            send_host_audio=session.send_host_audio,
            host_video_muted=session.host_video_muted,
            host_audio_muted=session.host_audio_muted,
            shared_video_encoder=shared_venc,
            on_ice_candidate=lambda mline, cand: session.push_event(
                "ice", {"sdpMLineIndex": mline, "candidate": cand}),
            on_event=_on_ev,
            on_preview=lambda jpeg: self._on_peer_preview(session.guest_id, jpeg),
        )
        peer_holder.append(peer)
        return peer

    def _on_peer_preview(self, guest_id: str, jpeg: bytes) -> None:
        self.store.update_guest_media(guest_id, preview_jpeg=jpeg)

    def _on_peer_event(self, guest_id: str, event: str, detail: str, *, peer=None) -> None:
        if peer is not None:
            with self._lock:
                if self.peers.get(guest_id) is not peer:
                    return
        if event == "connected":
            self._cancel_reconnect_timeout(guest_id)
            self.store.mark_state(guest_id, "live", ice_state="connected", error="")
            self.emit("connected", guest_id, detail)
        elif event == "streaming":
            self._cancel_reconnect_timeout(guest_id)
            self.store.mark_state(guest_id, "live", ice_state="connected", error="")
            self.emit("streaming", guest_id, detail)
        elif event in ("reconnecting", "disconnected"):
            self._enter_reconnecting(guest_id, detail or "Network interrupted; waiting to reconnect…")
        elif event == "failed":
            # Keep session alive in "reconnecting" during grace window so the
            # browser's automatic ICE restart can recover without dropping the scene layer!
            self._enter_reconnecting(guest_id, detail or "ICE connection failed; retrying…")
        else:
            self.emit(event, guest_id, detail)

    def _drop_peer(self, guest_id: str, *, expected_peer=None) -> None:
        with self._lock:
            cur = self.peers.get(guest_id)
            if expected_peer is not None and cur is not expected_peer:
                peer = expected_peer
                release_audio = False
            else:
                peer = self.peers.pop(guest_id, None)
                release_audio = True
        if peer is not None:
            try:
                peer.stop()
            except Exception:  # noqa: BLE001
                pass
        if release_audio:
            with self._lock:
                still_empty = guest_id not in self.peers
            if still_empty:
                self._release_guest_return_audio_channel(guest_id)

    def _drop_peer_async(self, guest_id: str) -> None:
        with self._lock:
            peer = self.peers.pop(guest_id, None)
        if peer is not None:
            def _stop() -> None:
                try:
                    peer.stop()
                finally:
                    with self._lock:
                        still_empty = guest_id not in self.peers
                    if still_empty:
                        self._release_guest_return_audio_channel(guest_id)

            threading.Thread(
                target=_stop, name=f"anycam-guest-stop-{guest_id}", daemon=True
            ).start()

    def handle_offer(self, guest_id: str, offer_sdp: str, *, ice_restart: bool = False) -> str:
        session = self.store.get(guest_id)
        if session is None or session.state not in STREAM_ALLOWED_STATES:
            raise ValueError("guest session is not accepted")
        self._cancel_reconnect_timeout(guest_id)
        # Replace any previous peer cleanly (handles browser refresh or ICE restart).
        self._drop_peer(guest_id)
        factory = self._peer_factory or self._default_peer_factory
        peer = factory(session)
        with self._lock:
            if self._stopped or session.state in TERMINAL_GUEST_STATES:
                peer.stop()
                raise RuntimeError("guest service stopped")
            prev = self.peers.get(guest_id)
            self.peers[guest_id] = peer
        if prev is not None and prev is not peer:
            try:
                prev.stop()
            except Exception:  # noqa: BLE001
                pass
        self.store.mark_state(
            guest_id, "reconnecting" if ice_restart else "connecting",
            ice_state="checking", error="")
        try:
            answer_sdp = peer.answer(offer_sdp)
        except Exception:
            self._drop_peer(guest_id, expected_peer=peer)
            raise
        self.emit("connecting", guest_id, session.name)
        return answer_sdp

    def handle_remote_ice(self, guest_id: str, mline_index: int, candidate: str) -> bool:
        with self._lock:
            peer = self.peers.get(guest_id)
        if peer is None:
            return False
        add_ice = getattr(peer, "add_ice_candidate", None)
        if not callable(add_ice):
            return False
        return bool(add_ice(mline_index, candidate))

    def peer_stats(self, guest_id: str) -> dict:
        with self._lock:
            peer = self.peers.get(guest_id)
        if peer is None:
            return {"frames": 0, "connected": False, "ice_state": "none"}
        return {
            "frames": int(getattr(peer, "frames", 0)),
            "audio_buffers": int(getattr(peer, "audio_buffers", 0)),
            "last_frame": float(getattr(peer, "last_frame", 0.0)),
            "connected": not bool(getattr(peer, "closed", True)),
            "ice_state": str(getattr(peer, "ice_state", "")),
            "local_candidates": int(getattr(peer, "local_candidates", 0)),
            "remote_candidates": int(getattr(peer, "remote_candidates", 0)),
            "has_relay_candidate": bool(getattr(peer, "has_relay_candidate", False)),
            "has_srflx_candidate": bool(getattr(peer, "has_srflx_candidate", False)),
            "error": str(getattr(peer, "error", "")),
        }


def default_guest_service(on_event: EventHandler | None = None, **kwargs) -> GuestService:
    from .. import config

    return GuestService(
        cert_dir=config.config_dir() / "guests",
        on_event=on_event,
        **kwargs,
    )


__all__ = ["GuestService", "default_guest_service"]
