"""Remote Guests: browser-based two-way live WebRTC video & audio for AnyCam.

A host creates an expiring invitation link and shares it with one or more
guests. Each guest opens the link in a modern browser, previews their camera
and microphone, enters a display name, and waits in the host's lobby until
explicitly accepted. Once accepted, an isolated bidirectional GStreamer
``webrtcbin`` pipeline exchanges live video and audio:

* Guest -> Host: decoded into ``intervideosink`` (``guest_channel(guest_id)``)
  and ``interaudiosink`` (``guest_audio_channel(guest_id)``) so every guest
  appears as a native ``kind="guest"`` AnyCam source with zero canvas rebuild.
* Host -> Guest: reads the host's return video (host webcam channel or program
  canvas) and mix-minus host microphone audio fanned out to each guest's own
  exclusive ``guest_return_audio_channel(guest_id)`` so multiple concurrent
  guests all receive 100% continuous audio with zero feedback loops.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlsplit

GUEST_PORT = 8444
# Normalized receive frame size (16:9, letterboxed/pillarboxed on receive) so
# guest portrait/landscape changes never break layer crop/fit geometry.
GUEST_SIZE = (1280, 720)
GUEST_RETURN_SIZE = (1280, 720)
GUEST_RETURN_FPS = 30

GUEST_RETURN_VIDEO_CHANNEL = "anycam-guest-return-video"
GUEST_RETURN_AUDIO_CHANNEL = "anycam-guest-return-audio"

DEFAULT_STUN_URL = (
    "stun:stun.l.google.com:19302, "
    "stun:stun1.l.google.com:19302, "
    "stun:stun.cloudflare.com:3478"
)

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_URI_SPLIT_RE = re.compile(r"[\s,;]+")


def guest_channel(guest_id: str) -> str:
    """The ``intervideosink``/``intervideosrc`` channel for one guest's video."""
    return "anycam-guest-" + _SAFE_ID_RE.sub("_", guest_id or "none")


def guest_audio_channel(guest_id: str) -> str:
    """The ``interaudiosink``/``interaudiosrc`` channel for one guest's studio mixer audio."""
    return guest_channel(guest_id) + "-audio"


def guest_panel_audio_channel(guest_id: str) -> str:
    """Dedicated per-guest audio tap for N-1 panel mix-minus (never competes with AnyCamEngine)."""
    return guest_channel(guest_id) + "-panel"


def guest_return_audio_channel(guest_id: str) -> str:
    """Dedicated per-guest mix-minus return audio channel (prevents adapter stealing)."""
    return "anycam-guest-ret-audio-" + _SAFE_ID_RE.sub("_", guest_id or "none")


def sanitize_display_name(raw: str | None, default: str = "Guest") -> str:
    """Normalize a browser-supplied guest display name safely for UI and logs."""
    text = _CONTROL_RE.sub(" ", str(raw or "")).strip()
    text = re.sub(r"\s+", " ", text)[:48].strip()
    return text or default


def normalize_ice_url(url: str | None, *, allowed_schemes: tuple[str, ...]) -> str:
    """Validate and normalize a STUN or TURN URI, returning ``""`` if invalid."""
    raw = str(url or "").strip()
    if not raw or any(ch.isspace() for ch in raw):
        return ""
    scheme, sep, rest = raw.partition(":")
    scheme_l = scheme.lower()
    if not sep or scheme_l not in allowed_schemes or not rest:
        return ""
    # Allow both RFC 7064/7065 form (stun:host:port) and GStreamer form (stun://host:port)
    host_part = rest[2:] if rest.startswith("//") else rest
    if not host_part or "/" in host_part.split("?", 1)[0]:
        return ""
    return f"{scheme_l}:{host_part}"


def parse_ice_urls(raw: str | None, *, allowed_schemes: tuple[str, ...]) -> list[str]:
    """Parse one or more comma/semicolon/whitespace-separated STUN or TURN URIs."""
    text = str(raw or "").strip()
    if not text:
        return []
    seen: list[str] = []
    for part in _URI_SPLIT_RE.split(text):
        norm = normalize_ice_url(part, allowed_schemes=allowed_schemes)
        if norm and norm not in seen:
            seen.append(norm)
    return seen


def gstreamer_stun_uri(stun_url: str | None) -> str:
    """Convert ``stun:host:port`` into GStreamer webrtcbin's ``stun://host:port``."""
    norm = normalize_ice_url(stun_url, allowed_schemes=("stun", "stuns"))
    if not norm:
        return ""
    scheme, _, rest = norm.partition(":")
    return f"{scheme}://{rest}"


def gstreamer_turn_uri(turn_url: str | None, username: str = "",
                       credential: str = "") -> str:
    """Convert TURN config into GStreamer webrtcbin's ``turn(s)://user:pass@host:port``."""
    norm = normalize_ice_url(turn_url, allowed_schemes=("turn", "turns"))
    if not norm:
        return ""
    scheme, _, rest = norm.partition(":")
    # Strip any embedded credentials before re-encoding explicitly
    if "@" in rest:
        rest = rest.split("@", 1)[1]
    if username or credential:
        auth = f"{quote(username, safe='')}:{quote(credential, safe='')}@"
    else:
        auth = ""
    return f"{scheme}://{auth}{rest}"


def normalize_public_url(url: str | None) -> str:
    """Validate an optional host-configured public HTTPS base URL for invites."""
    raw = str(url or "").strip().rstrip("/")
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return ""
    return f"https://{parsed.netloc}{parsed.path}".rstrip("/")


__all__ = [
    "DEFAULT_STUN_URL",
    "GUEST_PORT",
    "GUEST_RETURN_AUDIO_CHANNEL",
    "GUEST_RETURN_FPS",
    "GUEST_RETURN_SIZE",
    "GUEST_RETURN_VIDEO_CHANNEL",
    "GUEST_SIZE",
    "gstreamer_stun_uri",
    "gstreamer_turn_uri",
    "guest_audio_channel",
    "guest_channel",
    "guest_panel_audio_channel",
    "guest_return_audio_channel",
    "normalize_ice_url",
    "normalize_public_url",
    "parse_ice_urls",
    "sanitize_display_name",
]
