"""Invitation tokens, waiting-room state machine, and SSE event queues."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

from . import sanitize_display_name

ACTIVE_GUEST_STATES = frozenset({"waiting", "accepted", "connecting", "live", "reconnecting"})
STREAM_ALLOWED_STATES = frozenset({"accepted", "connecting", "live", "reconnecting"})
TERMINAL_GUEST_STATES = frozenset({"rejected", "disconnected"})

DEFAULT_INVITE_TTL_S = 3600.0
DEFAULT_MAX_GUESTS = 4
DEFAULT_WAITING_TIMEOUT_S = 300.0   # unattended waiting-room guests expire after 5 min
RATE_WINDOW_S = 60.0
RATE_MAX_ATTEMPTS = 15
MAX_TRACKED_IPS = 1024
MAX_QUEUED_EVENTS = 128
MAX_PREVIEW_JPEG_BYTES = 64 * 1024


class GuestAuthError(Exception):
    """Structured error raised when an invite join is refused."""

    def __init__(self, code: str, message: str, status: int = 403) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Invite:
    invite_id: str
    token_hash: str
    token: str                          # kept in RAM for host "Copy link", never logged
    label: str
    created_at: float
    expires_at: float
    max_uses: int = 1
    uses: int = 0
    revoked: bool = False

    def is_expired(self, now: float | None = None) -> bool:
        return (time.time() if now is None else now) >= self.expires_at

    def is_usable(self, now: float | None = None) -> bool:
        return not self.revoked and not self.is_expired(now) and self.uses < self.max_uses

    def to_public_dict(self, now: float | None = None) -> dict:
        t = time.time() if now is None else now
        remaining = max(0, int(self.expires_at - t))
        return {
            "invite_id": self.invite_id,
            "label": self.label,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "remaining_s": remaining,
            "max_uses": self.max_uses,
            "uses": self.uses,
            "revoked": self.revoked,
            "expired": self.is_expired(t),
            "usable": self.is_usable(t),
        }


@dataclass
class GuestSession:
    guest_id: str
    invite_id: str
    name: str
    secret_hash: str
    state: str = "waiting"
    created_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    remote_addr: str = ""
    # Guest-side controls reported by browser
    guest_video_enabled: bool = True
    guest_audio_enabled: bool = True
    # Host-side independent controls
    host_video_muted: bool = False
    host_audio_muted: bool = False
    send_host_video: bool = True
    send_host_audio: bool = True
    # Live telemetry
    ice_state: str = "new"
    resolution: tuple[int, int] = (0, 0)
    fps: float = 0.0
    error: str = ""
    preview_jpeg: bytes = b""
    # Outbound SSE event buffer + single-active-stream generation counter
    _events: deque[tuple[int, str, dict]] = field(
        default_factory=lambda: deque(maxlen=MAX_QUEUED_EVENTS), repr=False)
    _seq: int = field(default=0, repr=False)
    _sse_gen: int = field(default=0, repr=False)
    _cond: threading.Condition = field(default_factory=threading.Condition, repr=False)

    def register_sse(self) -> int:
        """Claim the single SSE slot for this guest, superseding any earlier SSE stream."""
        with self._cond:
            self._sse_gen += 1
            gen = self._sse_gen
            self._cond.notify_all()
            return gen

    def is_sse_current(self, gen: int) -> bool:
        with self._cond:
            return self._sse_gen == gen

    def push_event(self, event_type: str, payload: dict) -> int:
        with self._cond:
            self._seq += 1
            seq = self._seq
            self._events.append((seq, event_type, dict(payload)))
            self._cond.notify_all()
            return seq

    def read_events(self, after_seq: int, timeout: float = 15.0,
                    sse_gen: int | None = None) -> list[tuple[int, str, dict]]:
        with self._cond:
            items = [ev for ev in self._events if ev[0] > after_seq]
            if (not items
                    and self.state not in TERMINAL_GUEST_STATES
                    and (sse_gen is None or self._sse_gen == sse_gen)):
                self._cond.wait(timeout=timeout)
                items = [ev for ev in self._events if ev[0] > after_seq]
            return items

    def wake_streams(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def to_status_dict(self) -> dict:
        return {
            "guest_id": self.guest_id,
            "invite_id": self.invite_id,
            "name": self.name,
            "state": self.state,
            "created_at": self.created_at,
            "last_seen": self.last_seen,
            "guest_video_enabled": self.guest_video_enabled,
            "guest_audio_enabled": self.guest_audio_enabled,
            "host_video_muted": self.host_video_muted,
            "host_audio_muted": self.host_audio_muted,
            "send_host_video": self.send_host_video,
            "send_host_audio": self.send_host_audio,
            "ice_state": self.ice_state,
            "resolution": list(self.resolution),
            "fps": round(self.fps, 1),
            "error": self.error,
            "has_preview": bool(self.preview_jpeg),
        }


class GuestSessionStore:
    """Thread-safe store for invite tokens, waiting-room guests, and active sessions."""

    def __init__(self, *, max_guests: int = DEFAULT_MAX_GUESTS,
                 default_ttl_s: float = DEFAULT_INVITE_TTL_S,
                 waiting_timeout_s: float = DEFAULT_WAITING_TIMEOUT_S,
                 clock=time.time) -> None:
        self._lock = threading.RLock()
        self._clock = clock
        self._max_guests = max(1, min(8, int(max_guests)))
        self._default_ttl_s = max(60.0, float(default_ttl_s))
        self._waiting_timeout_s = max(15.0, float(waiting_timeout_s))
        self._invites: dict[str, Invite] = {}
        self._sessions: dict[str, GuestSession] = {}
        self._attempts: OrderedDict[str, deque[float]] = OrderedDict()

    @property
    def max_guests(self) -> int:
        with self._lock:
            return self._max_guests

    def set_limits(self, *, max_guests: int | None = None,
                   default_ttl_s: float | None = None,
                   waiting_timeout_s: float | None = None) -> None:
        with self._lock:
            if max_guests is not None:
                self._max_guests = max(1, min(8, int(max_guests)))
            if default_ttl_s is not None:
                self._default_ttl_s = max(60.0, float(default_ttl_s))
            if waiting_timeout_s is not None:
                self._waiting_timeout_s = max(15.0, float(waiting_timeout_s))

    # --------------------------------------------------------------- invites
    def create_invite(self, *, label: str = "", ttl_seconds: float | None = None,
                      max_uses: int = 1) -> tuple[Invite, str]:
        """Mint a fresh CSPRNG 192-bit invite token with explicit expiry."""
        now = float(self._clock())
        ttl = self._default_ttl_s if ttl_seconds is None else max(30.0, min(86400.0, float(ttl_seconds)))
        uses = max(1, min(8, int(max_uses)))
        raw_token = secrets.token_urlsafe(24)  # 192 bits of entropy
        invite_id = "inv_" + secrets.token_hex(6)
        invite = Invite(
            invite_id=invite_id,
            token_hash=_sha256_hex(raw_token),
            token=raw_token,
            label=sanitize_display_name(label, default="Guest Invite") if label else "",
            created_at=now,
            expires_at=now + ttl,
            max_uses=uses,
        )
        with self._lock:
            self._invites[invite_id] = invite
        return invite, raw_token

    def revoke_invite(self, invite_id: str) -> bool:
        with self._lock:
            invite = self._invites.get(invite_id)
            if invite is None:
                return False
            invite.revoked = True
            invite.token = ""
            return True

    def revoke_all_invites(self) -> int:
        with self._lock:
            count = 0
            for invite in self._invites.values():
                if not invite.revoked:
                    invite.revoked = True
                    invite.token = ""
                    count += 1
            return count

    def list_invites(self, *, include_inactive: bool = False) -> list[dict]:
        now = float(self._clock())
        with self._lock:
            out = []
            for invite in self._invites.values():
                if not include_inactive and not invite.is_usable(now):
                    continue
                out.append(invite.to_public_dict(now))
            return sorted(out, key=lambda item: item["created_at"], reverse=True)

    def get_invite_token(self, invite_id: str) -> str:
        now = float(self._clock())
        with self._lock:
            invite = self._invites.get(invite_id)
            if invite is None or not invite.is_usable(now):
                return ""
            return invite.token

    def expire_stale_waiting(self) -> list[GuestSession]:
        """Expire unattended waiting-room guests so they cannot pin capacity slots."""
        now = float(self._clock())
        expired: list[GuestSession] = []
        with self._lock:
            for sess in list(self._sessions.values()):
                if sess.state == "waiting" and (now - sess.created_at) >= self._waiting_timeout_s:
                    sess.state = "disconnected"
                    sess.secret_hash = ""
                    sess.error = "Waiting-room request timed out."
                    sess.last_seen = now
                    expired.append(sess)
        for sess in expired:
            sess.push_event("disconnected", {"reason": sess.error})
            sess.wake_streams()
        return expired

    def prune_expired(self) -> int:
        """Remove old expired/revoked invites, stale waiting guests, and terminal sessions."""
        self.expire_stale_waiting()
        now = float(self._clock())
        removed = 0
        with self._lock:
            for iid in list(self._invites):
                inv = self._invites[iid]
                if (inv.revoked or inv.is_expired(now)) and (now - inv.created_at) > 3600.0:
                    del self._invites[iid]
                    removed += 1
            for gid in list(self._sessions):
                sess = self._sessions[gid]
                if sess.state in TERMINAL_GUEST_STATES and (now - sess.last_seen) > 300.0:
                    del self._sessions[gid]
                    removed += 1
            for addr in list(self._attempts):
                q = self._attempts[addr]
                while q and (now - q[0]) > RATE_WINDOW_S:
                    q.popleft()
                if not q:
                    del self._attempts[addr]
        return removed

    # --------------------------------------------------------------- joining
    def _check_rate_limit(self, remote_addr: str, now: float) -> None:
        key = remote_addr or "unknown"
        q = self._attempts.get(key)
        if q is None:
            while len(self._attempts) >= MAX_TRACKED_IPS:
                self._attempts.popitem(last=False)
            q = deque()
            self._attempts[key] = q
        else:
            self._attempts.move_to_end(key)
        while q and (now - q[0]) > RATE_WINDOW_S:
            q.popleft()
        if len(q) >= RATE_MAX_ATTEMPTS:
            raise GuestAuthError(
                "rate_limited",
                "Too many join attempts. Please wait a minute and try again.",
                status=429,
            )
        q.append(now)

    def active_count(self) -> int:
        self.expire_stale_waiting()
        with self._lock:
            return sum(1 for s in self._sessions.values() if s.state in ACTIVE_GUEST_STATES)

    def join(self, token: str, display_name: str, *,
             remote_addr: str = "",
             send_host_video: bool = True,
             send_host_audio: bool = True) -> tuple[GuestSession, str]:
        """Validate an invite token and admit the guest into the waiting room."""
        self.expire_stale_waiting()
        now = float(self._clock())
        raw_token = str(token or "").strip()
        with self._lock:
            self._check_rate_limit(remote_addr, now)
            if not raw_token or len(raw_token) > 256:
                raise GuestAuthError(
                    "invalid_token",
                    "This invitation link is invalid. Ask the host for a new link.",
                    status=403,
                )
            digest = _sha256_hex(raw_token)
            matched: Invite | None = None
            for invite in self._invites.values():
                if hmac.compare_digest(invite.token_hash, digest):
                    matched = invite
                    break
            if matched is None:
                raise GuestAuthError(
                    "invalid_token",
                    "This invitation link is invalid. Ask the host for a new link.",
                    status=403,
                )
            if matched.revoked:
                raise GuestAuthError(
                    "revoked_token",
                    "This invitation link has been revoked by the host.",
                    status=403,
                )
            if matched.is_expired(now):
                raise GuestAuthError(
                    "expired_token",
                    "This invitation link has expired. Ask the host for a fresh link.",
                    status=410,
                )
            if matched.uses >= matched.max_uses:
                raise GuestAuthError(
                    "token_used",
                    "This invitation link has already been used.",
                    status=403,
                )
            active = sum(1 for s in self._sessions.values() if s.state in ACTIVE_GUEST_STATES)
            if active >= self._max_guests:
                raise GuestAuthError(
                    "limit_reached",
                    f"The host studio is full (max {self._max_guests} remote guests).",
                    status=503,
                )
            matched.uses += 1
            if matched.uses >= matched.max_uses:
                matched.token = ""  # no longer shareable once consumed
            guest_id = "guest_" + secrets.token_hex(6)
            secret = secrets.token_urlsafe(24)
            session = GuestSession(
                guest_id=guest_id,
                invite_id=matched.invite_id,
                name=sanitize_display_name(display_name),
                secret_hash=_sha256_hex(secret),
                state="waiting",
                created_at=now,
                last_seen=now,
                remote_addr=remote_addr,
                send_host_video=bool(send_host_video),
                send_host_audio=bool(send_host_audio),
            )
            self._sessions[guest_id] = session
            return session, f"{guest_id}.{secret}"

    def authenticate(self, credential: str) -> GuestSession | None:
        """Verify ``<guest_id>.<secret>`` in constant time (rejects revoked/terminal sessions)."""
        raw = str(credential or "").strip()
        guest_id, dot, secret = raw.partition(".")
        if not dot or not guest_id or not secret:
            return None
        digest = _sha256_hex(secret)
        with self._lock:
            session = self._sessions.get(guest_id)
            if session is None or not session.secret_hash or session.state in TERMINAL_GUEST_STATES:
                return None
            if not hmac.compare_digest(session.secret_hash, digest):
                return None
            session.last_seen = float(self._clock())
            return session

    def get(self, guest_id: str) -> GuestSession | None:
        with self._lock:
            return self._sessions.get(guest_id)

    def list_sessions(self, *, include_terminal: bool = False) -> list[dict]:
        self.expire_stale_waiting()
        with self._lock:
            items = [
                s.to_status_dict() for s in self._sessions.values()
                if include_terminal or s.state not in TERMINAL_GUEST_STATES
            ]
            return sorted(items, key=lambda item: item["created_at"])

    # -------------------------------------------------------- state transitions
    def accept(self, guest_id: str, *, ice_servers: list[dict] | None = None,
               ice_transport_policy: str = "all") -> GuestSession | None:
        with self._lock:
            session = self._sessions.get(guest_id)
            if session is None or session.state != "waiting":
                return None
            session.state = "accepted"
            session.error = ""
            session.last_seen = float(self._clock())
        session.push_event("accepted", {
            "guest_id": session.guest_id,
            "ice_servers": list(ice_servers or []),
            "ice_transport_policy": ice_transport_policy,
            "send_host_video": session.send_host_video,
            "send_host_audio": session.send_host_audio,
        })
        return session

    def reject(self, guest_id: str, reason: str = "Declined by host.") -> GuestSession | None:
        with self._lock:
            session = self._sessions.get(guest_id)
            if session is None or session.state in TERMINAL_GUEST_STATES:
                return None
            session.state = "rejected"
            session.secret_hash = ""    # revoke bearer credential immediately
            session.error = reason
            session.last_seen = float(self._clock())
        session.push_event("rejected", {"reason": reason})
        session.wake_streams()
        return session

    def mark_state(self, guest_id: str, state: str, *, ice_state: str | None = None,
                   error: str | None = None) -> GuestSession | None:
        with self._lock:
            session = self._sessions.get(guest_id)
            if session is None:
                return None
            if session.state in TERMINAL_GUEST_STATES and state != session.state:
                return session
            session.state = state
            if state in TERMINAL_GUEST_STATES:
                session.secret_hash = ""
            if ice_state is not None:
                session.ice_state = ice_state
            if error is not None:
                session.error = error
            session.last_seen = float(self._clock())
        if state in TERMINAL_GUEST_STATES:
            session.wake_streams()
        return session

    def disconnect(self, guest_id: str, reason: str = "Disconnected by host.") -> GuestSession | None:
        with self._lock:
            session = self._sessions.get(guest_id)
            if session is None:
                return None
            already_terminal = session.state in TERMINAL_GUEST_STATES
            session.state = "disconnected"
            session.secret_hash = ""    # revoke bearer credential immediately
            if reason:
                session.error = reason
            session.last_seen = float(self._clock())
        if not already_terminal:
            session.push_event("disconnected", {"reason": reason})
        session.wake_streams()
        return session

    def update_guest_media(self, guest_id: str, *,
                           video_enabled: bool | None = None,
                           audio_enabled: bool | None = None,
                           preview_jpeg: bytes | None = None) -> GuestSession | None:
        with self._lock:
            session = self._sessions.get(guest_id)
            if session is None or session.state in TERMINAL_GUEST_STATES:
                return None
            if video_enabled is not None:
                session.guest_video_enabled = bool(video_enabled)
            if audio_enabled is not None:
                session.guest_audio_enabled = bool(audio_enabled)
            if preview_jpeg is not None and len(preview_jpeg) <= MAX_PREVIEW_JPEG_BYTES:
                session.preview_jpeg = bytes(preview_jpeg)
            session.last_seen = float(self._clock())
            return session

    def update_host_controls(self, guest_id: str, *,
                             host_video_muted: bool | None = None,
                             host_audio_muted: bool | None = None,
                             send_host_video: bool | None = None,
                             send_host_audio: bool | None = None) -> GuestSession | None:
        with self._lock:
            session = self._sessions.get(guest_id)
            if session is None or session.state in TERMINAL_GUEST_STATES:
                return None
            if host_video_muted is not None:
                session.host_video_muted = bool(host_video_muted)
            if host_audio_muted is not None:
                session.host_audio_muted = bool(host_audio_muted)
            if send_host_video is not None:
                session.send_host_video = bool(send_host_video)
            if send_host_audio is not None:
                session.send_host_audio = bool(send_host_audio)
            payload = {
                "host_video_muted": session.host_video_muted,
                "host_audio_muted": session.host_audio_muted,
                "send_host_video": session.send_host_video,
                "send_host_audio": session.send_host_audio,
            }
        session.push_event("controls", payload)
        return session

    def close_all(self, reason: str = "Host ended the session.") -> list[str]:
        with self._lock:
            active_ids = [
                gid for gid, sess in self._sessions.items()
                if sess.state not in TERMINAL_GUEST_STATES
            ]
        for gid in active_ids:
            self.disconnect(gid, reason=reason)
        return active_ids


__all__ = [
    "ACTIVE_GUEST_STATES",
    "DEFAULT_INVITE_TTL_S",
    "DEFAULT_MAX_GUESTS",
    "DEFAULT_WAITING_TIMEOUT_S",
    "GuestAuthError",
    "GuestSession",
    "GuestSessionStore",
    "Invite",
    "MAX_PREVIEW_JPEG_BYTES",
    "STREAM_ALLOWED_STATES",
    "TERMINAL_GUEST_STATES",
]
