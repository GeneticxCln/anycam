"""Isolated GStreamer background music player feeding the canvas audio mixer.

Running music decoding in its own ``Gst.Pipeline`` bridged into the main canvas
via ``interaudiosink`` -> ``interaudiosrc`` solves every failure mode of putting
``uridecodebin`` inside the live video/audio compositor pipeline:

- A corrupt or unsupported file reports an error and skips to the next track
  instead of crashing or deadlocking the camera, recording, or RTMP stream.
- Stopping or switching tracks tears down in milliseconds instead of waiting
  for the main pipeline's 4-second EOS timeout.
- Play, pause, stop, next/previous, seek, queue editing, shuffle, repeat modes,
  and music-only local speaker monitoring all apply live with zero canvas
  rebuilds.
- Real GStreamer tag messages (ID3/Vorbis/MP4 ``title`` & ``artist``) update
  the UI and live ``NowPlayingWidget`` overlays automatically.
"""
from __future__ import annotations

import math
import random
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from . import config  # noqa: E402
from .engine import audio_helpers  # noqa: E402

Gst.init(None)

AUDIO_EXTENSIONS: tuple[str, ...] = (
    ".wav", ".mp3", ".ogg", ".oga", ".opus", ".flac", ".m4a", ".aac",
    ".webm", ".mka", ".wma", ".aiff", ".aif", ".wv", ".ape", ".mp2",
    ".ac3", ".spx", ".caf",
)
AUDIO_FILE_FILTER = (
    "Audio (*.wav *.mp3 *.ogg *.oga *.opus *.flac *.m4a *.aac *.webm *.mka "
    "*.wma *.aiff *.aif *.wv *.ape *.mp2 *.ac3 *.spx *.caf)"
)
REPEAT_MODES: tuple[str, ...] = ("all", "one", "off")


def available_audio_codecs() -> list[str]:
    """Return human-readable audio formats decoded by installed GStreamer plugins."""
    checks = (
        ("MP3", ("mpg123audiodec", "avdec_mp3")),
        ("AAC / M4A", ("faad", "avdec_aac")),
        ("FLAC", ("flacdec", "avdec_flac")),
        ("Opus", ("opusdec", "avdec_opus")),
        ("Ogg Vorbis", ("vorbisdec", "avdec_vorbis")),
        ("WAV", ("wavparse",)),
        ("AIFF", ("aiffparse",)),
        ("ALAC", ("avdec_alac",)),
        ("WMA", ("avdec_wmav2", "avdec_wmapro")),
        ("WavPack", ("wavpackdec", "avdec_wavpack")),
        ("APE", ("avdec_ape",)),
        ("AC-3 / E-AC-3", ("a52dec", "avdec_ac3", "avdec_eac3")),
        ("DTS", ("avdec_dca",)),
        ("Speex", ("speexdec",)),
    )
    found: list[str] = []
    for label, factories in checks:
        if any(Gst.ElementFactory.find(f) is not None for f in factories):
            found.append(label)
    return found


def is_stream_uri(item: str) -> bool:
    text = (item or "").strip().lower()
    return text.startswith(("http://", "https://"))


def normalize_track_item(item: str) -> str:
    text = (item or "").strip()
    if not text:
        return ""
    if is_stream_uri(text):
        return text
    return str(Path(text).expanduser())


def track_display_name(item: str) -> str:
    text = (item or "").strip()
    if not text:
        return ""
    if is_stream_uri(text):
        parsed = urlsplit(text)
        tail = Path(parsed.path).name if parsed.path and parsed.path != "/" else ""
        return tail or parsed.netloc or text
    return Path(text).stem


def to_gst_uri(item: str) -> str:
    text = (item or "").strip()
    if is_stream_uri(text):
        return text
    return Path(text).expanduser().resolve().as_uri()


def format_duration(seconds: float) -> str:
    secs = max(0, int(seconds))
    hours, rem = divmod(secs, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def interaudio_available() -> bool:
    return (Gst.ElementFactory.find("interaudiosink") is not None
            and Gst.ElementFactory.find("interaudiosrc") is not None)


class MusicPlayer:
    """Self-contained live music player with queue, transport, seek, tags, and local monitor."""

    def __init__(
        self,
        *,
        channel: str | None = None,
        repeat: str = "all",
        shuffle: bool = False,
        gain_db: float = 0.0,
        muted: bool = False,
        local_monitor: bool = False,
        monitor_device: str = "",
        desktop_device: str = "",
        master_monitor_active: bool = False,
        karaoke_enabled: bool = False,
        karaoke_vocal_cut: float = 0.85,
        karaoke_key_semitones: int = 0,
        karaoke_tempo: float = 1.0,
    ) -> None:
        self._lock = threading.RLock()
        self.channel = channel or f"anycam_music_{uuid.uuid4().hex[:10]}"
        self._tracks: list[str] = []
        self._play_order: list[int] = []
        self._order_pos: int = -1
        self._index: int = -1
        self._state: str = "stopped"   # stopped | playing | paused
        self._repeat: str = repeat if repeat in REPEAT_MODES else "all"
        self._shuffle: bool = bool(shuffle)
        self._gain_db: float = float(gain_db)
        self._muted: bool = bool(muted)
        self._local_monitor: bool = bool(local_monitor)
        self._monitor_device: str = str(monitor_device or "").strip()
        self._desktop_device: str = str(desktop_device or "").strip()
        self._master_monitor_active: bool = bool(master_monitor_active)
        self._karaoke_enabled: bool = bool(karaoke_enabled)
        self._karaoke_vocal_cut: float = max(0.0, min(1.0, float(karaoke_vocal_cut)))
        self._karaoke_key_semitones: int = max(-6, min(6, int(karaoke_key_semitones)))
        self._karaoke_tempo: float = max(0.75, min(1.25, float(karaoke_tempo)))

        self._pipeline: Gst.Pipeline | None = None
        self._bus: Gst.Bus | None = None
        self._mon_volume: Gst.Element | None = None
        self._karaoke_el: Gst.Element | None = None
        self._pitch_el: Gst.Element | None = None
        self._pos_query_el: Gst.Element | None = None
        self._last_pos_s: float = 0.0
        self._last_dur_s: float = 0.0
        self._consecutive_errors: int = 0
        self._finished: bool = False

        self.title: str = ""
        self.artist: str = ""
        self.album: str = ""
        self.last_error: str = ""
        self.monitor_error: str = ""
        self.track_changed: bool = False

    # ------------------------------------------------------------ properties
    @property
    def tracks(self) -> list[str]:
        with self._lock:
            return list(self._tracks)

    @property
    def index(self) -> int:
        with self._lock:
            return self._index

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def repeat(self) -> str:
        with self._lock:
            return self._repeat

    @property
    def shuffle(self) -> bool:
        with self._lock:
            return self._shuffle

    @property
    def local_monitor(self) -> bool:
        with self._lock:
            return self._local_monitor

    @property
    def current_path(self) -> str:
        with self._lock:
            if 0 <= self._index < len(self._tracks):
                return self._tracks[self._index]
            return ""

    @property
    def finished(self) -> bool:
        with self._lock:
            return self._finished

    def current_metadata(self) -> tuple[str, str, str]:
        """Return ``(title, artist, path)`` for the active track."""
        with self._lock:
            path = self.current_path
            if not path:
                return "", "", ""
            title = self.title or track_display_name(path)
            artist = self.artist or ("Internet Radio" if is_stream_uri(path) else "AnyCam Music")
            return title, artist, path

    # ------------------------------------------------------------ queue ops
    def _rebuild_order(self, *, anchor_index: int | None = None, avoid_first: int | None = None) -> None:
        n = len(self._tracks)
        if n == 0:
            self._play_order = []
            self._order_pos = -1
            self._index = -1
            return
        order = list(range(n))
        if self._shuffle and n > 1:
            random.shuffle(order)
            if anchor_index is not None and anchor_index in order:
                order.remove(anchor_index)
                order.insert(0, anchor_index)
            elif avoid_first is not None and order[0] == avoid_first:
                order.append(order.pop(0))
        self._play_order = order
        if anchor_index is not None and anchor_index in order:
            self._order_pos = order.index(anchor_index)
            self._index = anchor_index
        else:
            self._order_pos = 0
            self._index = order[0]

    def set_tracks(self, items: list[str], *, autoplay: bool = False, start_index: int | None = None) -> list[str]:
        """Replace the queue; returns missing local file paths (non-fatal)."""
        with self._lock:
            found: list[str] = []
            missing: list[str] = []
            for raw in items:
                norm = normalize_track_item(raw)
                if not norm:
                    continue
                if is_stream_uri(norm) or Path(norm).exists():
                    found.append(norm)
                else:
                    missing.append(raw)
            if missing:
                self.last_error = f"media audio file not found: {missing[0]}"
            elif not found:
                self.last_error = ""
            self._tracks = found
            self._consecutive_errors = 0
            self._finished = False
            if not found:
                self._teardown_pipeline()
                self._state = "stopped"
                self._index = -1
                self._play_order = []
                self._order_pos = -1
                self.title = self.artist = self.album = ""
                self.track_changed = True
                return missing
            if start_index is not None:
                anchor: int | None = max(0, min(int(start_index), len(found) - 1))
            else:
                anchor = 0 if not self._shuffle else None
            self._rebuild_order(anchor_index=anchor)
            if autoplay:
                self._start_current()
            else:
                self._teardown_pipeline()
                self._state = "stopped"
                self._reset_track_meta()
            return missing

    def add_tracks(self, items: list[str], *, autoplay_if_idle: bool = False) -> int:
        with self._lock:
            was_empty = len(self._tracks) == 0
            added = 0
            for raw in items:
                norm = normalize_track_item(raw)
                if not norm:
                    continue
                if is_stream_uri(norm) or Path(norm).exists():
                    self._tracks.append(norm)
                    new_idx = len(self._tracks) - 1
                    self._play_order.append(new_idx)
                    added += 1
                else:
                    self.last_error = f"media audio file not found: {raw}"
            if added and was_empty:
                self._rebuild_order(anchor_index=0 if not self._shuffle else None)
                self._reset_track_meta()
                if autoplay_if_idle:
                    self._start_current()
            elif added and self._shuffle:
                # Preserve already-played prefix and shuffle only upcoming + new tracks
                new_indices = list(range(len(self._tracks) - added, len(self._tracks)))
                pos = max(0, min(self._order_pos, len(self._play_order) - 1)) if self._play_order else 0
                played_prefix = self._play_order[:pos + 1] if self._play_order else ([self._index] if self._index >= 0 else [])
                upcoming = [i for i in self._play_order[pos + 1:] if i not in new_indices] + new_indices
                random.shuffle(upcoming)
                self._play_order = played_prefix + upcoming
                self._order_pos = max(0, len(played_prefix) - 1)
            return added

    def remove_track(self, idx: int) -> bool:
        with self._lock:
            if not (0 <= idx < len(self._tracks)):
                return False
            was_playing = self._state == "playing"
            removing_current = idx == self._index
            del self._tracks[idx]
            if not self._tracks:
                self._teardown_pipeline()
                self._state = "stopped"
                self._index = -1
                self._play_order = []
                self._order_pos = -1
                self.title = self.artist = self.album = ""
                self.track_changed = True
                return True
            if removing_current:
                new_anchor = min(idx, len(self._tracks) - 1)
                self._rebuild_order(anchor_index=new_anchor)
                if was_playing:
                    self._start_current()
                else:
                    self._teardown_pipeline()
                    self._state = "stopped"
                    self._reset_track_meta()
            else:
                new_current = self._index - 1 if idx < self._index else self._index
                self._rebuild_order(anchor_index=max(0, min(new_current, len(self._tracks) - 1)))
            return True

    def move_track(self, idx: int, delta: int) -> int:
        """Move track at ``idx`` by ``delta`` (-1 or +1). Returns new index or -1."""
        with self._lock:
            target = idx + int(delta)
            if not (0 <= idx < len(self._tracks) and 0 <= target < len(self._tracks)):
                return -1
            self._tracks[idx], self._tracks[target] = self._tracks[target], self._tracks[idx]
            if self._index == idx:
                self._index = target
            elif self._index == target:
                self._index = idx
            if not self._shuffle:
                self._play_order = list(range(len(self._tracks)))
                self._order_pos = self._index
            else:
                self._rebuild_order(anchor_index=self._index if self._index >= 0 else None)
            return target

    def insert_next(self, items: list[str]) -> int:
        """Insert tracks directly after the active track (Play Next)."""
        with self._lock:
            valid: list[str] = []
            for raw in items:
                norm = normalize_track_item(raw)
                if not norm:
                    continue
                if is_stream_uri(norm) or Path(norm).exists():
                    valid.append(norm)
            if not valid:
                return 0
            if not self._tracks or self._index < 0:
                return self.add_tracks(valid, autoplay_if_idle=False)
            insert_at = min(len(self._tracks), self._index + 1)
            for offset, item in enumerate(valid):
                self._tracks.insert(insert_at + offset, item)
            # Rebuild play order while keeping current track first and newly inserted items right next!
            if not self._shuffle:
                self._play_order = list(range(len(self._tracks)))
                self._order_pos = self._index
            else:
                new_indices = list(range(insert_at, insert_at + len(valid)))
                # Shift old indices >= insert_at up by len(valid)
                shift = len(valid)
                shifted = [i + shift if i >= insert_at else i for i in self._play_order]
                pos = shifted.index(self._index) if self._index in shifted else 0
                self._play_order = shifted[:pos + 1] + new_indices + shifted[pos + 1:]
                self._order_pos = pos
            return len(valid)

    def reorder_tracks(self, ordered_items: list[str]) -> bool:
        """Apply a new queue order (e.g. after drag-and-drop) without interrupting playback."""
        with self._lock:
            cur_path = self.current_path
            cleaned: list[str] = []
            for raw in ordered_items:
                norm = normalize_track_item(raw)
                if norm and (is_stream_uri(norm) or Path(norm).exists()):
                    cleaned.append(norm)
            if not cleaned:
                return False
            self._tracks = cleaned
            if cur_path and cur_path in cleaned:
                self._index = cleaned.index(cur_path)
            else:
                self._index = min(max(0, self._index), len(cleaned) - 1)
            if not self._shuffle:
                self._play_order = list(range(len(cleaned)))
                self._order_pos = self._index
            else:
                self._rebuild_order(anchor_index=self._index)
            return True

    def clear_tracks(self) -> None:
        with self._lock:
            self._teardown_pipeline()
            self._tracks.clear()
            self._play_order.clear()
            self._order_pos = -1
            self._index = -1
            self._state = "stopped"
            self._finished = False
            self.title = self.artist = self.album = ""
            self.last_error = ""
            self.track_changed = True

    # ------------------------------------------------------------ transport
    def _reset_track_meta(self) -> None:
        path = self.current_path
        self.title = track_display_name(path) if path else ""
        self.artist = ("Internet Radio" if is_stream_uri(path) else "AnyCam Music") if path else ""
        self.album = ""
        self._last_pos_s = 0.0
        self._last_dur_s = 0.0
        self.track_changed = True

    def _can_monitor_locally(self) -> tuple[bool, str]:
        if not self._local_monitor:
            return False, ""
        if self._master_monitor_active:
            return False, "music is already heard via Master Monitor"
        desktop = self._desktop_device.strip()
        monitor = (self._monitor_device or "default").strip()
        desktop_sink = desktop[:-8] if desktop.endswith(".monitor") else desktop
        resolved = monitor
        if desktop and monitor == "default":
            code, out = config.run(["pactl", "get-default-sink"], timeout=1.5)
            if code == 0 and out.strip():
                resolved = out.strip().splitlines()[0].strip()
        if desktop and resolved and (resolved == desktop_sink or desktop == f"{resolved}.monitor"):
            return False, "local music monitor disabled (would loop into desktop audio capture)"
        if not audio_helpers.audio_server_socket("pulse"):
            return False, "no PulseAudio/PipeWire-Pulse server is running"
        if Gst.ElementFactory.find("pulsesink") is None:
            return False, "GStreamer pulsesink is not installed"
        return True, ""

    def _build_pipeline_for(self, item: str, *, allow_monitor: bool = True) -> Gst.Pipeline:
        pipe = Gst.Pipeline.new(f"anycam_music_{uuid.uuid4().hex[:6]}")
        decode = Gst.ElementFactory.make("uridecodebin", "music_decode")
        conv = Gst.ElementFactory.make("audioconvert", "music_conv")
        res = Gst.ElementFactory.make("audioresample", "music_res")
        caps = Gst.ElementFactory.make("capsfilter", "music_caps")
        tee = Gst.ElementFactory.make("tee", "music_tee")
        q_mix = Gst.ElementFactory.make("queue", "music_mix_q")
        inter = Gst.ElementFactory.make("interaudiosink", "music_inter_sink")
        if any(e is None for e in (decode, conv, res, caps, tee, q_mix, inter)):
            raise RuntimeError("missing GStreamer elements for music player")

        decode.set_property("uri", to_gst_uri(item))
        caps.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=F32LE,rate=48000,channels=2"))
        tee.set_property("allow-not-linked", True)
        q_mix.set_property("max-size-time", Gst.SECOND)
        q_mix.set_property("max-size-buffers", 0)
        q_mix.set_property("max-size-bytes", 0)
        inter.set_property("channel", self.channel)
        inter.set_property("sync", True)
        inter.set_property("async", False)

        self._karaoke_el = None
        self._pitch_el = None
        self._pos_query_el = caps
        fx_chain: list[Gst.Element] = [conv, res, caps]
        if self._karaoke_enabled:
            if Gst.ElementFactory.find("audiokaraoke") is not None:
                kel = Gst.ElementFactory.make("audiokaraoke", "music_karaoke")
                if kel is not None:
                    kel.set_property("level", float(self._karaoke_vocal_cut))
                    kel.set_property("mono-level", float(self._karaoke_vocal_cut))
                    kel.set_property("filter-band", 220.0)
                    kel.set_property("filter-width", 100.0)
                    self._karaoke_el = kel
                    fx_chain.append(kel)
            if Gst.ElementFactory.find("pitch") is not None:
                pel = Gst.ElementFactory.make("pitch", "music_pitch")
                if pel is not None:
                    pel.set_property("pitch", float(2.0 ** (self._karaoke_key_semitones / 12.0)))
                    pel.set_property("tempo", float(self._karaoke_tempo))
                    pel.set_property("rate", 1.0)
                    self._pitch_el = pel
                    fx_chain.append(pel)
            if self._karaoke_el is not None or self._pitch_el is not None:
                fx_conv = Gst.ElementFactory.make("audioconvert", "music_karaoke_conv")
                fx_res = Gst.ElementFactory.make("audioresample", "music_karaoke_res")
                fx_caps = Gst.ElementFactory.make("capsfilter", "music_karaoke_caps")
                if all(e is not None for e in (fx_conv, fx_res, fx_caps)):
                    fx_caps.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=F32LE,rate=48000,channels=2"))
                    fx_chain.extend([fx_conv, fx_res, fx_caps])

        for el in (decode, *fx_chain, tee, q_mix, inter):
            pipe.add(el)
        for a, b in zip(fx_chain, [*fx_chain[1:], tee]):
            if not a.link(b):
                raise RuntimeError(f"could not link music chain ({a.get_name()} -> {b.get_name()})")
        tpad = tee.request_pad_simple("src_%u")
        if tpad is None or tpad.link(q_mix.get_static_pad("sink")) != Gst.PadLinkReturn.OK:
            raise RuntimeError("could not link music tee to interaudiosink queue")
        if not q_mix.link(inter):
            raise RuntimeError("could not link music queue to interaudiosink")

        # Optional independent music-only local speaker preview (zero mic echo!)
        self._mon_volume = None
        if allow_monitor:
            can_mon, mon_err = self._can_monitor_locally()
            self.monitor_error = mon_err
        else:
            can_mon = False
        if can_mon:
            q_mon = Gst.ElementFactory.make("queue", "music_mon_q")
            m_vol = Gst.ElementFactory.make("volume", "music_mon_vol")
            m_conv = Gst.ElementFactory.make("audioconvert", "music_mon_conv")
            m_res = Gst.ElementFactory.make("audioresample", "music_mon_res")
            m_sink = Gst.ElementFactory.make("pulsesink", "music_mon_sink")
            if all(e is not None for e in (q_mon, m_vol, m_conv, m_res, m_sink)):
                q_mon.set_property("max-size-time", Gst.SECOND)
                q_mon.set_property("max-size-buffers", 0)
                q_mon.set_property("max-size-bytes", 0)
                gain = self._gain_db if math.isfinite(self._gain_db) else 0.0
                m_vol.set_property("volume", max(0.0, min(10.0, 10 ** (gain / 20.0))))
                m_vol.set_property("mute", bool(self._muted))
                m_sink.set_property("sync", True)
                m_sink.set_property("async", False)
                if self._monitor_device and self._monitor_device != "default":
                    m_sink.set_property("device", self._monitor_device)
                mon_elements = (q_mon, m_vol, m_conv, m_res, m_sink)
                for el in mon_elements:
                    pipe.add(el)
                mpad = tee.request_pad_simple("src_%u")
                if (mpad is not None
                        and mpad.link(q_mon.get_static_pad("sink")) == Gst.PadLinkReturn.OK
                        and q_mon.link(m_vol) and m_vol.link(m_conv)
                        and m_conv.link(m_res) and m_res.link(m_sink)):
                    self._mon_volume = m_vol
                else:
                    # Remove the half-linked branch so it cannot post not-linked
                    # errors or hold the tee pad for the rest of the track.
                    if mpad is not None:
                        peer = mpad.get_peer()
                        if peer is not None:
                            mpad.unlink(peer)
                        tee.release_request_pad(mpad)
                    for el in mon_elements:
                        el.set_state(Gst.State.NULL)
                        pipe.remove(el)
                    self.monitor_error = "could not link local music speaker monitor"

        def on_pad(_bin, pad):
            pcaps = pad.get_current_caps() or pad.query_caps(None)
            if pcaps is None or pcaps.get_size() == 0:
                return
            name = pcaps.get_structure(0).get_name()
            if name.startswith("audio/"):
                sink_pad = conv.get_static_pad("sink")
                if sink_pad is not None and not sink_pad.is_linked():
                    pad.link(sink_pad)
            else:
                # Drain embedded cover art / video streams so demuxers never stall
                drop = Gst.ElementFactory.make("fakesink", None)
                if drop is not None:
                    drop.set_property("sync", False)
                    drop.set_property("async", False)
                    pipe.add(drop)
                    drop.sync_state_with_parent()
                    sink_pad = drop.get_static_pad("sink")
                    if sink_pad is not None:
                        pad.link(sink_pad)

        decode.connect("pad-added", on_pad)
        return pipe

    def _teardown_pipeline(self) -> None:
        pipe = self._pipeline
        self._pipeline = None
        self._bus = None
        self._mon_volume = None
        self._karaoke_el = None
        self._pitch_el = None
        self._pos_query_el = None
        if pipe is not None:
            try:
                pipe.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass

    def _start_current(self) -> bool:
        self._teardown_pipeline()
        if not (0 <= self._index < len(self._tracks)):
            self._state = "stopped"
            return False
        item = self._tracks[self._index]
        self._reset_track_meta()
        self._finished = False
        if not is_stream_uri(item) and not Path(item).exists():
            self.last_error = f"media audio file not found: {item}"
            self._state = "stopped"
            return False
        try:
            pipe = self._build_pipeline_for(item)
            self._pipeline = pipe
            self._bus = pipe.get_bus()
            res = pipe.set_state(Gst.State.PLAYING)
            if res == Gst.StateChangeReturn.FAILURE and self._mon_volume is not None:
                # If the local speaker monitor device failed to open (e.g.
                # unplugged headphones or stopped PulseAudio daemon), keep the
                # stream music playing without the local monitor branch.
                self._teardown_pipeline()
                pipe = self._build_pipeline_for(item, allow_monitor=False)
                self._pipeline = pipe
                self._bus = pipe.get_bus()
                self.monitor_error = "local music speaker monitor could not open audio output"
                res = pipe.set_state(Gst.State.PLAYING)
            if res == Gst.StateChangeReturn.FAILURE:
                self._teardown_pipeline()
                self.last_error = f"could not start audio track: {track_display_name(item)}"
                self._state = "stopped"
                return False
            self._state = "playing"
            self.last_error = ""
            return True
        except Exception as exc:  # noqa: BLE001
            self._teardown_pipeline()
            self.last_error = f"could not start audio track: {exc}"
            self._state = "stopped"
            return False

    def play(self, index: int | None = None) -> bool:
        with self._lock:
            if not self._tracks:
                return False
            self._consecutive_errors = 0
            if index is not None:
                if not (0 <= index < len(self._tracks)):
                    return False
                self._index = index
                if index in self._play_order:
                    self._order_pos = self._play_order.index(index)
                return self._start_current()
            if self._state == "paused" and self._pipeline is not None:
                self._pipeline.set_state(Gst.State.PLAYING)
                self._state = "playing"
                return True
            if self._index < 0 or self._index >= len(self._tracks):
                self._rebuild_order(anchor_index=0 if not self._shuffle else None)
            return self._start_current()

    def play_at(self, index: int, *, position_s: float = 0.0, paused: bool = False) -> bool:
        """Start track ``index`` and seek to ``position_s`` (for session resume)."""
        with self._lock:
            if not self.play(index):
                return False
            pos = max(0.0, float(position_s or 0.0))
            if pos > 0.25 and not is_stream_uri(self.current_path) and self._pipeline is not None:
                # Wait briefly for preroll so the seek lands accurately on the new decoder
                self._pipeline.get_state(int(1.0 * Gst.SECOND))
                self.seek(pos)
            if paused:
                self.pause()
            return True

    def pause(self) -> bool:
        with self._lock:
            if self._pipeline is None or self._state != "playing":
                return False
            self._pipeline.set_state(Gst.State.PAUSED)
            self._state = "paused"
            return True

    def toggle_pause(self) -> str:
        with self._lock:
            if self._state == "playing":
                self.pause()
            else:
                self.play()
            return self._state

    def stop(self) -> None:
        with self._lock:
            self._teardown_pipeline()
            self._state = "stopped"
            self._last_pos_s = 0.0

    def next_track(self, *, manual: bool = True) -> bool:
        with self._lock:
            if not self._tracks:
                return False
            if not manual and self._repeat == "one":
                return self._start_current()
            if not self._play_order:
                self._rebuild_order()
            next_pos = self._order_pos + 1
            if next_pos >= len(self._play_order):
                if not manual and self._repeat == "off":
                    self._teardown_pipeline()
                    self._state = "stopped"
                    self._finished = True
                    return False
                last_idx = self._index
                self._rebuild_order(avoid_first=last_idx if len(self._tracks) > 1 else None)
                next_pos = 0
            self._order_pos = next_pos
            self._index = self._play_order[next_pos]
            return self._start_current()

    def prev_track(self) -> bool:
        with self._lock:
            if not self._tracks:
                return False
            # Restart current track if more than 3 seconds in
            pos, _dur = self.position_duration()
            if self._state in ("playing", "paused") and pos > 3.0:
                return self.seek(0.0)
            if not self._play_order:
                self._rebuild_order()
            prev_pos = (self._order_pos - 1) % len(self._play_order)
            self._order_pos = prev_pos
            self._index = self._play_order[prev_pos]
            return self._start_current()

    def seek(self, seconds: float) -> bool:
        with self._lock:
            if self._pipeline is None or self._state == "stopped":
                return False
            # GStreamer's pitch element scales downstream timestamps by 1/tempo;
            # seeking upstream of pitch (on _pos_query_el) or converting keeps
            # seeks anchored to original song seconds.
            target_s = max(0.0, float(seconds))
            scale = float(self._karaoke_tempo) if self._pitch_el is not None else 1.0
            target_ns = max(0, int((target_s / max(0.5, scale)) * Gst.SECOND))
            ok = bool(self._pipeline.seek_simple(
                Gst.Format.TIME,
                Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                target_ns,
            ))
            if ok:
                self._last_pos_s = target_s
            return ok

    def position_duration(self) -> tuple[float, float]:
        with self._lock:
            if self._pipeline is None or self._state == "stopped":
                return 0.0, self._last_dur_s
            # Query upstream of ``pitch`` when available so Karaoke tempo
            # scaling (0.75x..1.25x) never distorts song/LRC timestamps.
            q_el = self._pos_query_el or self._pipeline
            ok_p, pos = q_el.query_position(Gst.Format.TIME)
            ok_d, dur = q_el.query_duration(Gst.Format.TIME)
            if not ok_p or pos < 0 or pos == Gst.CLOCK_TIME_NONE:
                ok_p, pos = self._pipeline.query_position(Gst.Format.TIME)
                if ok_p and pos >= 0 and pos != Gst.CLOCK_TIME_NONE and self._pitch_el is not None:
                    pos = int(pos * float(self._karaoke_tempo))
            if not ok_d or dur <= 0 or dur == Gst.CLOCK_TIME_NONE:
                ok_d, dur = self._pipeline.query_duration(Gst.Format.TIME)
                if ok_d and dur > 0 and dur != Gst.CLOCK_TIME_NONE and self._pitch_el is not None:
                    dur = int(dur * float(self._karaoke_tempo))
            if ok_p and pos >= 0 and pos != Gst.CLOCK_TIME_NONE:
                self._last_pos_s = pos / float(Gst.SECOND)
            if ok_d and dur > 0 and dur != Gst.CLOCK_TIME_NONE:
                self._last_dur_s = dur / float(Gst.SECOND)
            return self._last_pos_s, self._last_dur_s

    # ------------------------------------------------------------ live options
    def set_repeat(self, mode: str) -> None:
        with self._lock:
            m = (mode or "all").strip().lower()
            self._repeat = m if m in REPEAT_MODES else "all"

    def set_shuffle(self, enabled: bool) -> None:
        with self._lock:
            new_val = bool(enabled)
            if new_val == self._shuffle:
                return
            self._shuffle = new_val
            if self._tracks:
                anchor = self._index if 0 <= self._index < len(self._tracks) else 0
                self._rebuild_order(anchor_index=anchor)

    def set_gain_db(self, db: float) -> None:
        with self._lock:
            val = float(db)
            if val != val or abs(val) == float("inf"):
                return
            self._gain_db = max(-60.0, min(20.0, val))
            if self._mon_volume is not None:
                self._mon_volume.set_property("volume", max(0.0, min(10.0, 10 ** (self._gain_db / 20.0))))

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            self._muted = bool(muted)
            if self._mon_volume is not None:
                self._mon_volume.set_property("mute", self._muted)

    def set_master_monitor_active(self, active: bool) -> None:
        with self._lock:
            want = bool(active)
            changed = (want != self._master_monitor_active)
            self._master_monitor_active = want
            if not changed:
                return
            # Avoid double-monitoring slapback echo immediately when Master Monitor
            # turns on while a track is playing: mute local pulsesink live in 0 ms!
            if self._mon_volume is not None:
                self._mon_volume.set_property("mute", bool(self._muted or want))
            elif not want and self._local_monitor and self._state in ("playing", "paused") and self._pipeline is not None:
                # Master Monitor just turned off and local monitor wasn't attached yet.
                self.set_local_monitor(True, master_monitor_active=False)

    def update_monitor_routing(
        self,
        *,
        monitor_device: str | None = None,
        desktop_device: str | None = None,
        master_monitor_active: bool | None = None,
    ) -> None:
        """Keep shared MusicPlayer's feedback-loop guard synced across engine rebuilds."""
        with self._lock:
            if monitor_device is not None:
                self._monitor_device = str(monitor_device).strip()
            if desktop_device is not None:
                self._desktop_device = str(desktop_device).strip()
            if master_monitor_active is not None:
                self._master_monitor_active = bool(master_monitor_active)
            ok, err = self._can_monitor_locally()
            self.monitor_error = err if self._local_monitor else ""
            if self._mon_volume is not None:
                self._mon_volume.set_property("mute", bool(self._muted or not ok))

    def set_local_monitor(self, enabled: bool, *, device: str | None = None,
                          desktop_device: str | None = None,
                          master_monitor_active: bool | None = None) -> None:
        with self._lock:
            self._local_monitor = bool(enabled)
            if device is not None:
                self._monitor_device = str(device).strip()
            if desktop_device is not None:
                self._desktop_device = str(desktop_device).strip()
            if master_monitor_active is not None:
                self._master_monitor_active = bool(master_monitor_active)
            # Re-open current track at the same position so pulsesink attaches/detaches cleanly
            if self._state in ("playing", "paused") and self._pipeline is not None:
                pos, _dur = self.position_duration()
                was_paused = self._state == "paused"
                if self._start_current():
                    if pos > 0.25 and not is_stream_uri(self.current_path) and self._pipeline is not None:
                        # Wait briefly for preroll so the seek lands instead of resetting to 0:00
                        self._pipeline.get_state(int(1.0 * Gst.SECOND))
                        self.seek(pos)
                    if was_paused:
                        self.pause()
            elif not self._local_monitor:
                self.monitor_error = ""
            else:
                _ok, self.monitor_error = self._can_monitor_locally()

    def set_karaoke(
        self,
        *,
        enabled: bool | None = None,
        vocal_cut: float | None = None,
        key_semitones: int | None = None,
        tempo: float | None = None,
    ) -> None:
        """Update live Karaoke vocal remover, key shift, and tempo."""
        with self._lock:
            was_enabled = self._karaoke_enabled
            if enabled is not None:
                self._karaoke_enabled = bool(enabled)
            if vocal_cut is not None:
                self._karaoke_vocal_cut = max(0.0, min(1.0, float(vocal_cut)))
            if key_semitones is not None:
                self._karaoke_key_semitones = max(-6, min(6, int(key_semitones)))
            if tempo is not None:
                self._karaoke_tempo = max(0.75, min(1.25, float(tempo)))

            # Fast atomic in-place update when Karaoke DSP is already in the pipeline
            if self._karaoke_enabled == was_enabled:
                if self._karaoke_el is not None:
                    self._karaoke_el.set_property("level", float(self._karaoke_vocal_cut))
                    self._karaoke_el.set_property("mono-level", float(self._karaoke_vocal_cut))
                if self._pitch_el is not None:
                    self._pitch_el.set_property("pitch", float(2.0 ** (self._karaoke_key_semitones / 12.0)))
                    self._pitch_el.set_property("tempo", float(self._karaoke_tempo))
                return

            # Toggled Off <-> On while playing: seamlessly reopen at current position
            if self._state in ("playing", "paused") and self._pipeline is not None:
                pos, _dur = self.position_duration()
                was_paused = self._state == "paused"
                if self._start_current():
                    if pos > 0.25 and not is_stream_uri(self.current_path) and self._pipeline is not None:
                        self._pipeline.get_state(int(1.0 * Gst.SECOND))
                        self.seek(pos)
                    if was_paused:
                        self.pause()

    # ------------------------------------------------------------ bus polling
    def poll(self) -> bool:
        """Drain music bus messages (EOS, ERROR, TAG). Returns True if track advanced/changed."""
        with self._lock:
            bus = self._bus
            if bus is None:
                return False
            changed = False
            while True:
                msg = bus.pop_filtered(
                    Gst.MessageType.EOS | Gst.MessageType.ERROR | Gst.MessageType.TAG
                )
                if msg is None:
                    break
                if msg.type == Gst.MessageType.TAG:
                    tags = msg.parse_tag()
                    ok_t, title = tags.get_string("title")
                    ok_a, artist = tags.get_string("artist")
                    ok_al, album = tags.get_string("album")
                    if ok_t and title and title.strip() != self.title:
                        self.title = title.strip()
                        self.track_changed = True
                        changed = True
                    if ok_a and artist and artist.strip() != self.artist:
                        self.artist = artist.strip()
                        self.track_changed = True
                        changed = True
                    if ok_al and album:
                        self.album = album.strip()
                elif msg.type == Gst.MessageType.EOS:
                    self._consecutive_errors = 0
                    self.next_track(manual=False)
                    changed = True
                    break
                elif msg.type == Gst.MessageType.ERROR:
                    err, _debug = msg.parse_error()
                    src_name = msg.src.get_name() if msg.src is not None else ""
                    if src_name == "music_mon_sink":
                        # Local speaker monitor failed asynchronously (e.g. unplugged headphones):
                        # keep stream music playing without the monitor branch instead of skipping tracks.
                        pos, _dur = self.position_duration()
                        was_paused = self._state == "paused"
                        self._local_monitor = False
                        self.monitor_error = f"local music monitor stopped: {err.message}"
                        if self._start_current():
                            if pos > 0.25 and not is_stream_uri(self.current_path) and self._pipeline is not None:
                                self._pipeline.get_state(int(1.0 * Gst.SECOND))
                                self.seek(pos)
                            if was_paused:
                                self.pause()
                        changed = True
                        break
                    bad_name = track_display_name(self.current_path) or "track"
                    self.last_error = f"Could not play {bad_name}: {err.message}"
                    self._consecutive_errors += 1
                    self._teardown_pipeline()
                    if len(self._tracks) > 1 and self._consecutive_errors < len(self._tracks):
                        # Skip past any immediately-missing files to the next playable track
                        advanced = False
                        while self._consecutive_errors < len(self._tracks):
                            if self.next_track(manual=True):
                                advanced = True
                                break
                            self._consecutive_errors += 1
                        if not advanced:
                            self._state = "stopped"
                    else:
                        self._state = "stopped"
                    changed = True
                    break
            return changed
