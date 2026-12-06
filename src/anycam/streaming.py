"""Streaming destinations: platform catalog, presets, and URL checks.

Pure helpers shared by the window, model, and engine so a typo is caught before
a broadcast, not after it fails on the server.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from . import credentials


@dataclass(frozen=True)
class PlatformSpec:
    """Metadata and ingest rules for a supported live-streaming platform."""

    id: str
    label: str
    short_label: str
    color: str
    default_server: str
    editable_server: bool = False
    vertical_friendly: bool = False
    server_placeholder: str = ""
    key_placeholder: str = "Stream key"
    help_hint: str = ""


# Ordered catalog shown in the Studio broadcast bar and Stream inspector.
PLATFORMS: dict[str, PlatformSpec] = {
    "youtube": PlatformSpec(
        id="youtube",
        label="YouTube",
        short_label="YT",
        color="#FF0000",
        default_server="rtmp://a.rtmp.youtube.com/live2",
        editable_server=False,
        key_placeholder="xxxx-xxxx-xxxx-xxxx-xxxx",
        help_hint="Copy your Stream Key from YouTube Studio → Go Live.",
    ),
    "twitch": PlatformSpec(
        id="twitch",
        label="Twitch",
        short_label="TW",
        color="#9146FF",
        default_server="rtmp://live.twitch.tv/app",
        editable_server=False,
        key_placeholder="live_xxxxxxxxx_xxxxxxxx",
        help_hint="Copy your Primary Stream Key from Twitch Creator Dashboard → Settings → Stream.",
    ),
    "tiktok": PlatformSpec(
        id="tiktok",
        label="TikTok Live",
        short_label="TT",
        color="#FE2C55",
        default_server="",
        editable_server=True,
        vertical_friendly=True,
        server_placeholder="rtmps://push-rtmp-l11-us.tiktokcdn.com/game",
        key_placeholder="stream-xxxxxxxxxxxxxxxxxxxx",
        help_hint="Copy both Server URL and Stream Key from TikTok LIVE Center (or LIVE Studio). Supports 9:16 vertical.",
    ),
    "kick": PlatformSpec(
        id="kick",
        label="Kick",
        short_label="KK",
        color="#53FC18",
        default_server="rtmps://fa723fc1b171.global-contribute.live-video.net:443/app",
        editable_server=True,
        server_placeholder="rtmps://fa723fc1b171.global-contribute.live-video.net:443/app",
        key_placeholder="sk_us-west-2_xxxxxxxx",
        help_hint="Copy Server URL and Stream Key from Kick Creator Dashboard → Settings → Stream Key.",
    ),
    "facebook": PlatformSpec(
        id="facebook",
        label="Facebook",
        short_label="FB",
        color="#1877F2",
        default_server="rtmps://live-api-s.facebook.com:443/rtmp",
        editable_server=False,
        key_placeholder="FB-xxxxxxxxxx-0-xxxxxx",
        help_hint="Copy your Stream Key from Facebook Live Producer.",
    ),
    "instagram": PlatformSpec(
        id="instagram",
        label="Instagram",
        short_label="IG",
        color="#E1306C",
        default_server="rtmps://live-upload.instagram.com:443/rtmp",
        editable_server=False,
        vertical_friendly=True,
        key_placeholder="17xxxxxxxxxx?s_bl=1&...",
        help_hint="Copy your Stream Key from Instagram Live Producer. Supports 9:16 vertical.",
    ),
    "x": PlatformSpec(
        id="x",
        label="X (Twitter)",
        short_label="X",
        color="#E2E8F0",
        default_server="",
        editable_server=True,
        server_placeholder="rtmps://va.pscp.tv:443/x",
        key_placeholder="Stream key",
        help_hint="Copy RTMP Server URL and Stream Key from X Media Studio → Producer.",
    ),
    "rumble": PlatformSpec(
        id="rumble",
        label="Rumble",
        short_label="RB",
        color="#85C742",
        default_server="",
        editable_server=True,
        server_placeholder="rtmp://live.rumble.com/live",
        key_placeholder="Stream key",
        help_hint="Copy Stream URL and Stream Key from Rumble → Go Live.",
    ),
    "custom": PlatformSpec(
        id="custom",
        label="Custom",
        short_label="RTMP",
        color="#64748B",
        default_server="",
        editable_server=True,
        server_placeholder="rtmp://host/live/key or srt://host:9000",
        key_placeholder="Optional key (or include in URL)",
        help_hint="Any rtmp://, rtmps://, or srt:// destination (Restream, Owncast, MediaMTX, etc.).",
    ),
}

PLATFORM_ORDER: tuple[str, ...] = tuple(PLATFORMS.keys())

# Backward-compatible (label, ingest URL base) mapping.
PRESETS: dict[str, tuple[str, str]] = {
    pid: (spec.label, spec.default_server) for pid, spec in PLATFORMS.items()
}

SCHEMES = ("rtmp", "rtmps", "srt")


def platform_spec(platform_id: str) -> PlatformSpec:
    """Return the :class:`PlatformSpec` for ``platform_id``, defaulting to custom."""
    return PLATFORMS.get((platform_id or "").strip().lower(), PLATFORMS["custom"])


def is_srt(url: str) -> bool:
    return (url or "").strip().lower().startswith("srt://")


def preset_url(preset: str, key: str, server_url: str = "") -> str:
    """Build the full publish URL for ``preset``, optional ``server_url``, and ``key``."""
    spec = platform_spec(preset)
    base = (server_url or "").strip().rstrip("/")
    if not base:
        base = spec.default_server.rstrip("/")
    clean_key = (key or "").strip().lstrip("/")
    if not base:
        return clean_key if "://" in clean_key else ""
    if not clean_key:
        return base
    # Avoid duplicating the key if the user pasted the full URL into server_url.
    if base.endswith("/" + clean_key):
        return base
    return f"{base}/{clean_key}"


def build_target_url(platform: str, server_url: str, stream_key: str) -> str:
    """Combine a platform's server URL and stream key into a complete publish URL."""
    spec = platform_spec(platform)
    server = (server_url or "").strip()
    key = (stream_key or "").strip()
    if spec.id == "custom":
        if not server and not key:
            return ""
        if server and not key:
            return server
        if key and "://" in key and not server:
            return key
        return preset_url("custom", key, server_url=server)
    effective_server = server if (spec.editable_server and server) else spec.default_server
    if not effective_server:
        return ""
    if not key:
        return ""
    return preset_url(spec.id, key, server_url=effective_server)


def detect_platform(url: str) -> str:
    """Infer the platform id from a full RTMP/RTMPS/SRT URL."""
    text = (url or "").strip()
    if not text:
        return "custom"
    for pid, spec in PLATFORMS.items():
        if spec.default_server and text.startswith(spec.default_server):
            return pid
    lower = text.lower()
    try:
        host = (urlsplit(lower).hostname or "").lower()
    except ValueError:
        host = ""
    if "tiktok" in host or "tiktokcdn" in host or "ttlivecdn" in host:
        return "tiktok"
    if "youtube" in host or "youtu.be" in host:
        return "youtube"
    if "kick.com" in host or "fa723fc1b171.global-contribute.live-video.net" in host:
        return "kick"
    if "twitch.tv" in host or host == "ingest.global-contribute.live-video.net" or host.endswith(".contribute.live-video.net"):
        return "twitch"
    if "facebook.com" in host or "fbcdn.net" in host:
        return "facebook"
    if "instagram.com" in host:
        return "instagram"
    if "pscp.tv" in host or "periscope.tv" in host or host.endswith(".x.com"):
        return "x"
    if "rumble.com" in host:
        return "rumble"
    return "custom"


def split_url(url: str) -> tuple[str, str]:
    """(preset id, key) when ``url`` matches a known fixed ingest base, else ("custom", url)."""
    text = (url or "").strip()
    for preset, spec in PLATFORMS.items():
        base = spec.default_server
        if base and text.startswith(base):
            return preset, text[len(base):].strip("/")
    return "custom", text


def split_target_url(url: str) -> tuple[str, str, str]:
    """Return ``(platform_id, server_url, stream_key)`` for any publish URL."""
    text = (url or "").strip()
    if not text:
        return "custom", "", ""
    pid = detect_platform(text)
    spec = platform_spec(pid)
    if spec.default_server and text.startswith(spec.default_server):
        key = text[len(spec.default_server):].strip("/")
        return pid, spec.default_server if spec.editable_server else "", key
    if pid != "custom" and not is_srt(text):
        # Split off the last path segment (before any ?query) as the stream key,
        # keeping scheme://host/app as server without breaking keys containing '/' in query params.
        q_pos = text.find("?")
        path_part = text[:q_pos] if q_pos >= 0 else text
        idx = path_part.rfind("/")
        scheme_end = text.find("://")
        if idx > (scheme_end + 3 if scheme_end >= 0 else 0):
            base = text[:idx]
            key = text[idx + 1:]
            # Make sure base still has an application path segment (not just scheme://host).
            if "/" in base[scheme_end + 3:]:
                return pid, base, key
    return pid, text, ""


def validate_stream_url(url: str) -> str:
    """Return "" when ``url`` can be published to, otherwise what is wrong with it."""
    text = (url or "").strip()
    if not text:
        return "the stream address is empty"
    if credentials.has_reference(text):
        return "the stream key is not in your keyring on this computer: enter it again"
    forbidden = " \t\r\n\"'`;|<>\\"
    if any(ch in forbidden or ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return "the stream address contains spaces or shell characters"
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return "the stream address is not a valid URL"
    if parts.scheme.lower() not in SCHEMES:
        return "the stream address must start with rtmp://, rtmps:// or srt://"
    if not parts.hostname:
        return "the stream address has no host"
    if port is not None and not 0 < port < 65536:
        return "the stream address has an invalid port"
    if parts.scheme.lower() == "srt":
        return "" if port else "an srt:// address needs a port, like srt://host:9000"
    if "&" in parts.netloc or "&" in parts.path or "&" in parts.fragment:
        return "the stream address contains spaces or shell characters"
    if parts.path.strip("/") == "":
        return "the stream address has no application or stream key"
    return ""
