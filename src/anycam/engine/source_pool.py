"""Ref-counted capture pipelines for the M1 source split.

Every capture source owns a pipeline of its own and publishes into the canvas
through ``intervideosink``/``intervideosrc``.  Two layers that watch the same
device share one capture, and the capture is torn down when the last layer
releases it, so a hidden or deleted layer gives the hardware back.

The canvas only ever sees a normalised RGBA frame at the source's native size;
per-layer crop, effects and letterboxing stay in the canvas (``sources.layer_tail``).
That is what makes the capture shareable in the first place.

Important: ``intervideosrc`` negotiates a 30/1 source pad by default and
silently drops every second frame of a 60 fps producer.  ``layer_tail`` pins the
canvas rate for exactly this reason.
"""
from __future__ import annotations

import itertools
import os
import sys
import threading
import time
from pathlib import Path
from dataclasses import dataclass, field

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from .. import config
from ..guests import GUEST_SIZE, guest_channel
from ..phone import PHONE_SIZE, phone_channel
from ..sources import (
    TEST_PATTERNS,
    _gst_raw_format,
    _loopback_mode,
    camera_capture_request,
    camera_modes,
    camera_probe_error,
    caps_filter,
    choose_from_modes,
    jpeg_decoder,
    make,
    make_optional,
    is_mjpeg_stream,
    video_has_audio,
    video_size,
)

CAPTURE_KINDS = ("camera", "test", "video", "network", "screen", "phone", "guest")
# A canvas rebuild releases every capture and immediately acquires it again.
# Re-creating a screencast's pipewiresrc on a static window gives the rebuilt
# canvas no frames until the window repaints, which is a black screen.  Keep a
# released screen capture alive for a moment so the rebuild reuses the running
# source (and the frame it already has).
SCREEN_IDLE_GRACE_S = 5.0
# A removed camera/video/network layer keeps its capture for a while so a quick
# undo or re-add is a relink.  After this the device is given back; holding a
# webcam open (LED on, busy for other apps) for the whole session was a leak.
# Portal screen captures are exempt: a new one means a new picker prompt.
RETAIN_GRACE_S = 30.0


@dataclass(frozen=True)
class CaptureSpec:
    """What to capture, before any per-layer crop/effect/box is applied."""

    kind: str
    source: str = ""
    width: int = 0
    height: int = 0
    fps: int = 30
    fd: int = -1
    expected: tuple[int, int] | None = None


@dataclass
class Entry:
    """One live capture pipeline."""

    spec: CaptureSpec
    channel: str
    pipeline: Gst.Pipeline
    refs: int = 0
    source_size: tuple[int, int] = (0, 0)
    camera_mode: str = ""
    probe_error: str = ""
    screen_error: str = ""
    error: str = ""
    loops: int = 0
    loop: bool = True
    paused: bool = False
    finished: bool = False
    last_pos_s: float = 0.0
    last_dur_s: float = 0.0
    frames: int = 0
    last_frame: float = 0.0
    # Set when the last ref was released; a screen capture stays alive until
    # the grace expires so a rebuild can take it over instead of re-opening
    # the damage-driven portal stream.
    idle_since: float = 0.0
    # A removed layer retains its capture for the whole app lifetime.  The
    # device/stream must stay open so re-adding the source is a relink, not a
    # new capture (on Wayland a new pipewiresrc means a new portal prompt).
    retained: bool = False
    # When the last reference was released while retained (expiry clock).
    retained_since: float = 0.0
    # Pad probes on this pipeline; their closures hold the entry, so they are
    # removed at teardown or the dead pipeline is never freed.
    probes: list = field(default_factory=list)
    # GObject signal handlers (object, handler_id) disconnected at teardown so
    # their closures (which capture the pipeline) never keep it alive.
    handlers: list = field(default_factory=list)
    # Reconnect state of a network stream (see SourcePool.poll_errors).
    failures: int = 0
    restarts: int = 0
    restart_at: float = 0.0
    restarting: bool = False
    frames_at_restart: int = 0
    closed: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    _fd_closed: bool = False

    def teardown(self) -> None:
        with self.lock:
            self.closed = True
            self.pipeline.set_state(Gst.State.NULL)
            for pad, probe in self.probes:
                try:
                    pad.remove_probe(probe)
                except Exception:  # noqa: BLE001
                    pass
            self.probes.clear()
            for obj, handler_id in self.handlers:
                try:
                    obj.disconnect(handler_id)
                except Exception:  # noqa: BLE001
                    pass
            self.handlers.clear()
            if self.spec.kind == "screen" and self.spec.fd >= 0 and not self._fd_closed:
                self._fd_closed = True
                try:
                    os.close(self.spec.fd)
                except OSError:
                    pass

    def as_dict(self) -> dict:
        return {
            "kind": self.spec.kind,
            "channel": self.channel,
            "refs": self.refs,
            "source_size": list(self.source_size),
            "loops": self.loops,
            "frames": self.frames,
            "error": self.error,
        }


@dataclass
class _Built:
    elements: list[Gst.Element]
    size: tuple[int, int]
    camera_mode: str = ""
    probe_error: str = ""
    check: Gst.Element | None = None
    check_size: tuple[int, int] | None = None
    dynamic_from: Gst.Element | None = None
    # True when the source may carry sound: _build adds an audio branch that
    # ends in an ``interaudiosink`` the canvas mixer reads (see audio_channel).
    audio: bool = False


def audio_channel(channel: str) -> str:
    """Name of the inter-audio channel that carries a video capture's sound."""
    return f"{channel}-audio"


def _link_all(elements: list[Gst.Element], dynamic_from: Gst.Element | None) -> None:
    for first, second in zip(elements, elements[1:]):
        if first is dynamic_from:
            continue
        if not first.link(second):
            raise RuntimeError(
                f"could not link {first.get_name()} -> {second.get_name()} in a capture pipeline"
            )


def _capped_video_size(native: tuple[int, int] | None, max_w: int, max_h: int) -> tuple[int, int]:
    """Keep video decode RGBA frames within canvas bounds (avoids 4K CPU RGBA overhead)."""
    cw, ch = max(2, int(max_w) // 2 * 2), max(2, int(max_h) // 2 * 2)
    if not native or native[0] <= 0 or native[1] <= 0:
        return (cw, ch)
    nw, nh = int(native[0]), int(native[1])
    if nw <= cw and nh <= ch:
        return (max(2, nw // 2 * 2), max(2, nh // 2 * 2))
    scale = min(cw / nw, ch / nh)
    return (max(2, int(round(nw * scale)) // 2 * 2),
            max(2, int(round(nh * scale)) // 2 * 2))


def _drain_pad(pipeline: Gst.Pipeline, pad: Gst.Pad) -> None:
    """Link an unused decodebin pad (subtitles, secondary audio, cover art) to fakesink.

    A network reconnect re-creates decodebin's pads; reuse an idle drain sink
    from an earlier connection instead of piling up a new fakesink each time.
    """
    sink = None
    iterator = pipeline.iterate_elements()
    while True:
        ok, element = iterator.next()
        if ok != Gst.IteratorResult.OK:
            break
        if element.get_name().startswith("anycam_drain_"):
            spad = element.get_static_pad("sink")
            if spad is not None and not spad.is_linked():
                sink = element
                break
    if sink is None:
        sink = Gst.ElementFactory.make("fakesink", f"anycam_drain_{id(pad):x}")
        if sink is None:
            return
        sink.set_property("sync", False)
        sink.set_property("async", False)
        pipeline.add(sink)
    sink.sync_state_with_parent()
    sink_pad = sink.get_static_pad("sink")
    if sink_pad is not None:
        pad.link(sink_pad)


def _on_decode_pad_added(_bin, pad, pipeline: Gst.Pipeline,
                         video_target: Gst.Element,
                         audio_head: Gst.Element | None) -> None:
    """Route the first video & audio pads from decodebin and drain any extra streams."""
    caps = pad.get_current_caps() or pad.query_caps(None)
    if caps is None or caps.get_size() == 0:
        return
    media = caps.get_structure(0).get_name()
    if media.startswith(("video/", "image/")):
        sink = video_target.get_static_pad("sink")
        if sink is not None and not sink.is_linked():
            pad.link(sink)
            return
    elif media.startswith("audio/") and audio_head is not None:
        sink = audio_head.get_static_pad("sink")
        if sink is not None and not sink.is_linked():
            pad.link(sink)
            return
    _drain_pad(pipeline, pad)


def _gl_screen_available() -> bool:
    """Whether the screen path can upload DMA-BUF frames through OpenGL."""
    return all(
        Gst.ElementFactory.find(name) is not None
        for name in ("glupload", "glcolorconvert", "gldownload")
    )


def capture_spec(layer, canvas_w: int, canvas_h: int, fps: int, *,
                 screen_fd: int = -1,
                 screen_size: tuple[int, int] | None = None) -> CaptureSpec:
    """Describe the capture a layer needs, independent of its box and crop."""
    kind = layer.kind
    if kind == "camera":
        width, height, rate = camera_capture_request(layer, canvas_w, canvas_h, fps)
        device = layer.source or config.camera_device()
        # Key the capture by the mode the camera will really use, not by the
        # request: a 1080p camera runs the same mode under a 1080p and a 4K
        # canvas, and a different key reopened the device on every resize.
        modes = camera_modes(device)
        if modes:
            mode = choose_from_modes(modes, width, height, rate)
            width, height, rate = mode.width, mode.height, mode.fps
        return CaptureSpec("camera", device, width, height, rate)
    if kind == "screen":
        node = None
        if layer.source:
            try:
                node = int(layer.source)
            except ValueError:
                node = None
        if node is None:
            raise RuntimeError("screen layer requires a PipeWire node id from the portal")
        # Some portal/compositor combinations report 1x1 (or 0x0) for a valid
        # stream.  Asking pipewiresrc for that size makes it fail; leaving it
        # unknown lets _screen scale to the canvas instead -- and, importantly,
        # stops the size probe from comparing a real 3831x2100 window against
        # the canvas fallback and reporting a bogus "portal stream" mismatch.
        expected = screen_size
        if expected and (expected[0] <= 1 or expected[1] <= 1):
            expected = None
        return CaptureSpec("screen", str(node), canvas_w, canvas_h, fps,
                           fd=screen_fd, expected=expected)
    if kind == "video":
        # filesrc does not expand "~"; the missing-file check upstream does.
        source = str(Path(layer.source).expanduser()) if layer.source else ""
        return CaptureSpec("video", source, canvas_w, canvas_h, fps)
    if kind == "network":
        return CaptureSpec("network", layer.source, canvas_w, canvas_h, fps)
    if kind == "phone":
        # A paired phone always arrives letterboxed into PHONE_SIZE, so the
        # layer's crop and fit hold across rotations and reconnects.
        return CaptureSpec("phone", layer.source, PHONE_SIZE[0], PHONE_SIZE[1], fps)
    if kind == "guest":
        # Remote WebRTC guests arrive letterboxed into GUEST_SIZE on their
        # isolated intervideosink channel; disconnects never stall the canvas.
        return CaptureSpec("guest", layer.source, GUEST_SIZE[0], GUEST_SIZE[1], fps)
    pattern = str(getattr(layer, "source", "") or "").strip().lower()
    if pattern not in TEST_PATTERNS:
        pattern = "ball"
    return CaptureSpec("test", pattern, canvas_w, canvas_h, fps)


class SourcePool:
    """Owns one capture pipeline per distinct :class:`CaptureSpec`."""

    def __init__(self) -> None:
        self._entries: dict[CaptureSpec, Entry] = {}
        self._counter = itertools.count(1)
        # Keep the channel assignment after an entry is released.  A hidden
        # layer keeps its intervideosrc alive and reconnects to the same
        # channel when it is shown again.
        self._channels: dict[CaptureSpec, str] = {}
        self._camera_aliases: dict[str, str] = {}
        self._started = False
        self._lock = threading.RLock()
        self._sweep_timer: threading.Timer | None = None
        self._sweep_due = 0.0
        # Optional sink for session events (the GUI routes these to the
        # Diagnostics log).  Kept as a callback so the pool stays UI-free.
        self.log_event = None

    def _schedule_sweep(self, delay: float) -> None:
        """Schedule a background sweep so retained/idle entries expire even when stopped."""
        delay = max(0.05, float(delay))
        due = time.monotonic() + delay
        with self._lock:
            if self._sweep_timer is not None and self._sweep_due <= due:
                return
            if self._sweep_timer is not None:
                self._sweep_timer.cancel()
            timer = threading.Timer(delay, self._run_scheduled_sweep)
            timer.daemon = True
            self._sweep_timer = timer
            self._sweep_due = due
            timer.start()

    def _run_scheduled_sweep(self) -> None:
        with self._lock:
            self._sweep_timer = None
            self._sweep_due = 0.0
        self.sweep()
        now = time.monotonic()
        next_delay: float | None = None
        with self._lock:
            for entry in self._entries.values():
                if entry.refs > 0:
                    continue
                if entry.retained and entry.spec.kind != "screen" and entry.retained_since:
                    remaining = RETAIN_GRACE_S - (now - entry.retained_since)
                    next_delay = remaining if next_delay is None else min(next_delay, remaining)
                elif entry.idle_since:
                    remaining = SCREEN_IDLE_GRACE_S - (now - entry.idle_since)
                    next_delay = remaining if next_delay is None else min(next_delay, remaining)
        if next_delay is not None:
            self._schedule_sweep(max(0.1, next_delay + 0.05))

    def _canonical_camera(self, source: str) -> str:
        """Stable key for a camera across /dev/v4l/by-id aliases and USB re-enumeration."""
        if not source:
            return source
        real = ""
        try:
            if os.path.exists(source):
                real = os.path.realpath(source)
        except OSError:
            real = ""
        with self._lock:
            existing = self._camera_aliases.get(source)
            if existing is not None:
                if real:
                    self._camera_aliases[real] = existing
                return existing
            if real:
                existing = self._camera_aliases.get(real)
                if existing is not None:
                    self._camera_aliases[source] = existing
                    return existing
            # Prefer a stable /dev/v4l/by-id or by-path symlink over a volatile /dev/videoN
            canonical = source if source.startswith("/dev/v4l/") else (real or source)
            self._camera_aliases[source] = canonical
            if real:
                self._camera_aliases[real] = canonical
            return canonical

    # ------------------------------------------------------------------ public
    def _resolve(self, spec: CaptureSpec, *, claim: bool = False,
                 teardown_out: list[Entry] | None = None) -> CaptureSpec:
        """The spec whose entry serves ``spec``.

        A camera device can only be opened once.  Two layers on the same node
        with different requested modes (per-layer size or rate) therefore share
        the first capture; opening a second pipeline on the busy device failed.
        When acquiring (``claim``), an *unused* capture of another mode on the
        device (kept alive for a rebuild, or retained for a re-add) is closed
        instead, so a deliberate mode change takes effect.
        """
        if spec.kind != "camera" or spec in self._entries:
            return spec
        target = self._canonical_camera(spec.source)
        for other, entry in list(self._entries.items()):
            if other.kind != "camera" or self._canonical_camera(other.source) != target:
                continue
            if not claim or entry.refs > 0:
                return other
            del self._entries[other]
            if teardown_out is not None:
                teardown_out.append(entry)
            else:
                entry.teardown()
        return spec

    def _note(self, message: str) -> None:
        callback = self.log_event
        if callback is None:
            return
        try:
            callback(message)
        except Exception:  # noqa: BLE001 - logging must not break a capture
            pass

    def acquire(self, spec: CaptureSpec) -> Entry:
        self.sweep()
        to_teardown: list[Entry] = []
        with self._lock:
            spec = self._resolve(spec, claim=True, teardown_out=to_teardown)
            entry = self._entries.get(spec)
            if entry is not None and entry.error and entry.refs == 0:
                # A capture that failed is never handed out again (a camera that
                # errored must be reopened, not reused from the rebuild grace).
                to_teardown.append(entry)
                del self._entries[spec]
                entry = None
            if entry is not None:
                if entry.refs == 0 and entry.idle_since:
                    self._note(f"{spec.kind} capture reused after a rebuild ({entry.channel})")
                elif entry.refs == 0 and entry.retained:
                    self._note(f"capture reused after re-add ({entry.channel})")
                entry.idle_since = 0.0
                entry.retained = False
                entry.refs += 1
                result = entry
            else:
                result = None
        for old in to_teardown:
            old.teardown()
        if result is not None:
            return result
        # Re-check under lock; if a conflicting entry needs teardown (e.g. V4L2
        # camera mode change), tear it down BEFORE building/starting the new one
        # so the V4L2 device does not fail with EBUSY.
        while True:
            to_teardown2: list[Entry] = []
            with self._lock:
                spec = self._resolve(spec, claim=True, teardown_out=to_teardown2)
                entry = self._entries.get(spec)
                if entry is not None and entry.error and entry.refs == 0:
                    to_teardown2.append(entry)
                    del self._entries[spec]
                    entry = None
                if to_teardown2:
                    pass  # Release lock, tear down conflicting devices, then retry.
                else:
                    if entry is None:
                        entry = self._build(spec)
                        self._entries[spec] = entry
                        if self._started:
                            with entry.lock:
                                if not entry.closed:
                                    res = entry.pipeline.set_state(Gst.State.PLAYING)
                                    if res == Gst.StateChangeReturn.FAILURE and not entry.error:
                                        bus = entry.pipeline.get_bus()
                                        msg = (bus.pop_filtered(Gst.MessageType.ERROR)
                                               if bus is not None else None)
                                        if msg is not None:
                                            err, debug = msg.parse_error()
                                            secrets = ((entry.spec.source,)
                                                       if entry.spec.kind == "network" else ())
                                            entry.error = config.redact_text(
                                                f"{err.message} ({debug})", *secrets)
                                            print(f"[capture-error] {entry.channel} {entry.error}",
                                                  file=sys.stderr, flush=True)
                                        else:
                                            entry.error = f"could not start {spec.kind} capture"
                    entry.idle_since = 0.0
                    entry.retained = False
                    entry.refs += 1
                    return entry
            for old in to_teardown2:
                old.teardown()

    def pin(self, spec: CaptureSpec) -> None:
        """Keep a capture alive when its last visible layer is removed.

        Removal is not teardown: the source element and its device/portal
        stream must stay alive so adding the source back only relinks it.
        ``stop()`` still releases every retained capture at app exit.
        """
        with self._lock:
            entry = self._entries.get(self._resolve(spec))
            if entry is None:
                return
            entry.retained = True
            entry.idle_since = 0.0
            entry.retained_since = time.monotonic()
            self._note(f"capture retained for re-add ({entry.channel})")

    def release(self, spec: CaptureSpec, *, linger: bool = False) -> None:
        """Drop one reference.  ``linger`` (a canvas rebuild) keeps an unused
        camera running for a moment so the rebuilt canvas takes it over
        instead of closing and reopening the device."""
        dropped: Entry | None = None
        with self._lock:
            spec = self._resolve(spec)
            entry = self._entries.get(spec)
            if entry is None or entry.refs <= 0:
                # An unmatched release must not drive the count negative: the next
                # acquire would then start at zero and be torn down under its user.
                return
            entry.refs -= 1
            if entry.refs > 0:
                return
            if entry.retained and not entry.error:
                # The layer was removed, not hidden.  Keep the pipeline PLAYING
                # (and the device/portal stream open) for the re-add window.
                entry.idle_since = 0.0
                entry.retained_since = time.monotonic()
                if entry.spec.kind != "screen":
                    self._schedule_sweep(RETAIN_GRACE_S + 0.1)
                return
            if entry.spec.kind == "screen" or (
                    linger and entry.spec.kind == "camera" and not entry.error):
                entry.idle_since = time.monotonic()
                self._note(f"{entry.spec.kind} capture kept alive for the next rebuild "
                           f"({entry.channel})")
                self._schedule_sweep(SCREEN_IDLE_GRACE_S + 0.1)
                return
            del self._entries[spec]
            dropped = entry
        if dropped is not None:
            dropped.teardown()

    def discard(self, spec: CaptureSpec) -> None:
        """Drop a released capture immediately (a removed layer's source).

        Removal is final, unlike a canvas rebuild: do not keep an idle screen
        capture around for a layer that no longer exists.  A capture shared
        with another layer stays alive for its remaining references.
        """
        dropped: Entry | None = None
        with self._lock:
            spec = self._resolve(spec)
            entry = self._entries.get(spec)
            if entry is None or entry.refs > 0 or entry.retained:
                return
            del self._entries[spec]
            dropped = entry
            self._note(f"capture released on removal ({entry.channel})")
        if dropped is not None:
            dropped.teardown()

    def sweep(self) -> None:
        """Tear down screen/retained captures whose grace window has expired."""
        now = time.monotonic()
        expired: list[tuple[Entry, str]] = []
        with self._lock:
            for spec, entry in list(self._entries.items()):
                if entry.refs > 0:
                    continue
                if entry.error:
                    del self._entries[spec]
                    expired.append((entry, f"failed {entry.spec.kind} capture released ({entry.channel})"))
                    continue
                if entry.retained:
                    if (entry.spec.kind == "screen" or not entry.retained_since
                            or now - entry.retained_since < RETAIN_GRACE_S):
                        continue
                    del self._entries[spec]
                    expired.append((entry, f"removed capture released ({entry.channel})"))
                    continue
                if not entry.idle_since:
                    continue
                if now - entry.idle_since < SCREEN_IDLE_GRACE_S:
                    continue
                del self._entries[spec]
                expired.append((entry, f"idle {entry.spec.kind} capture released ({entry.channel})"))
        for entry, note in expired:
            entry.teardown()
            self._note(note)

    def probe_size(self, spec: CaptureSpec) -> tuple[int, int]:
        """The native frame size a capture for ``spec`` will have.

        A hidden layer builds its canvas tail before its capture exists.  It
        must still use the real source size: crop fractions and the fit are
        computed from it, and the canvas-sized request is only right when the
        camera happens to deliver exactly that mode.
        """
        with self._lock:
            entry = self._entries.get(self._resolve(spec))
        if entry is not None:
            return entry.source_size
        fallback = spec.expected or (max(2, spec.width), max(2, spec.height))
        try:
            if spec.kind == "camera":
                device = spec.source or config.camera_device()
                modes = camera_modes(device)
                mode = choose_from_modes(modes, spec.width, spec.height,
                                         spec.fps)
                if not modes:
                    mode = _loopback_mode(device, spec.width, spec.height,
                                          spec.fps) or mode
                return (mode.width, mode.height)
            if spec.kind == "video":
                return _capped_video_size(video_size(spec.source), spec.width, spec.height)
        except Exception:  # noqa: BLE001 - a probe must never block a build
            pass
        return fallback

    def channel_for(self, spec: CaptureSpec) -> str:
        """Stable channel for a spec, even while its capture is released."""
        # Every camera spec on one device shares a channel, so a layer built
        # before another layer's capture existed still finds the shared feed.
        key = (CaptureSpec("camera", self._canonical_camera(spec.source))
               if spec.kind == "camera" else spec)
        with self._lock:
            channel = self._channels.get(key)
            if channel is None:
                channel = f"anycam-src-{next(self._counter)}"
                self._channels[key] = channel
            return channel

    def start(self) -> None:
        with self._lock:
            self._started = True
            entries = list(self._entries.values())
        for entry in entries:
            with entry.lock:
                if entry.closed:
                    continue
                res = entry.pipeline.set_state(Gst.State.PLAYING)
                if res == Gst.StateChangeReturn.FAILURE and not entry.error:
                    entry.error = f"could not start {entry.spec.kind} capture"

    def stop(self) -> None:
        with self._lock:
            self._started = False
            if self._sweep_timer is not None:
                self._sweep_timer.cancel()
                self._sweep_timer = None
                self._sweep_due = 0.0
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            entry.teardown()

    def entry(self, spec: CaptureSpec) -> Entry | None:
        with self._lock:
            return self._entries.get(self._resolve(spec))

    def entries(self) -> list[Entry]:
        with self._lock:
            return list(self._entries.values())

    def poll_errors(self) -> None:
        self.sweep()
        with self._lock:
            entries = list(self._entries.values())
        for entry in entries:
            bus = entry.pipeline.get_bus()
            if bus is None:
                continue
            while True:
                msg = bus.pop_filtered(
                    Gst.MessageType.ERROR | Gst.MessageType.EOS)
                if msg is None:
                    break
                if msg.type == Gst.MessageType.ERROR:
                    err, debug = msg.parse_error()
                    # A network source's URL (camera password included) is
                    # often quoted by the failing element.
                    # Only a network source can carry a secret (user:pass@).
                    # A device or file path is the useful part of the message:
                    # masked it read 'Could not open resource: ***'.
                    secrets = ((entry.spec.source,)
                               if entry.spec.kind == "network" else ())
                    text = config.redact_text(
                        f"{err.message} ({debug})", *secrets)
                    # Keep the first error: a failing source follows its real
                    # reason ('No such file') with a generic 'state change
                    # failed', which used to replace it.
                    if not entry.error:
                        entry.error = text
                    print(f"[capture-error] {entry.channel} {text}",
                          file=sys.stderr, flush=True)
                    self._schedule_restart(entry)
                elif entry.spec.kind == "video" and not entry.error:
                    with entry.lock:
                        if entry.closed:
                            continue
                        if entry.loop:
                            # File video loops seamlessly by seeking the capture
                            # pipeline itself, so the canvas never flashes black.
                            if entry.pipeline.seek_simple(
                                Gst.Format.TIME,
                                Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                                0,
                            ):
                                entry.loops += 1
                                entry.finished = False
                            else:
                                entry.error = "video loop could not seek to the start"
                        else:
                            entry.finished = True
                            entry.paused = True
                            entry.pipeline.set_state(Gst.State.PAUSED)
                elif entry.spec.kind == "network":
                    # A dropped stream ends the pipeline; the canvas would
                    # sit on the last frame for ever.
                    if not entry.error:
                        entry.error = "the stream ended"
                    self._schedule_restart(entry)
            self._maybe_restart(entry)

    # Reconnect a network stream after it fails or ends: 1, 2, 4 ... 30 s.
    RESTART_MAX_S = 30.0
    # A stream that delivered this many frames since its last restart was
    # healthy, so its next failure starts the backoff again from one second.
    HEALTHY_FRAMES = 25

    def _schedule_restart(self, entry: Entry) -> None:
        if entry.spec.kind != "network" or entry.restart_at or entry.restarting:
            return
        if entry.frames - entry.frames_at_restart >= self.HEALTHY_FRAMES:
            entry.failures = 0
        entry.failures += 1
        delay = min(self.RESTART_MAX_S, 2.0 ** (entry.failures - 1))
        entry.restart_at = time.monotonic() + delay
        self._note(f"network source {entry.channel} lost; reconnecting in {delay:.0f} s")

    def _maybe_restart(self, entry: Entry) -> None:
        if (not entry.restart_at or entry.restarting or entry.closed
                or time.monotonic() < entry.restart_at):
            return
        entry.restarting = True

        def reconnect() -> None:
            # NULL can block on a hung server: keep it off the caller's thread.
            try:
                with entry.lock:
                    if entry.closed:
                        return
                    entry.pipeline.set_state(Gst.State.NULL)
                    if entry.closed:
                        return
                    entry.error = ""
                    entry.restart_at = 0.0
                    entry.restarts += 1
                    entry.frames_at_restart = entry.frames
                    entry.pipeline.set_state(Gst.State.PLAYING)
                    self._note(f"network source {entry.channel} reconnecting")
            finally:
                entry.restarting = False

        threading.Thread(target=reconnect, daemon=True,
                         name=f"anycam-reconnect-{entry.channel}").start()

    def errors(self) -> dict[str, str]:
        with self._lock:
            entries = list(self._entries.values())
        return {entry.channel: entry.error for entry in entries if entry.error and entry.refs > 0}

    # ------------------------------------------------- live video transport
    def set_entry_loop(self, spec: CaptureSpec, loop: bool) -> bool:
        entry = self.entry(spec)
        if entry is None:
            return False
        entry.loop = bool(loop)
        return True

    def play_entry(self, spec: CaptureSpec) -> bool:
        entry = self.entry(spec)
        if entry is None or entry.closed:
            return False
        with entry.lock:
            if entry.finished:
                entry.pipeline.seek_simple(
                    Gst.Format.TIME,
                    Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                    0,
                )
                entry.finished = False
            entry.paused = False
            entry.pipeline.set_state(Gst.State.PLAYING)
        return True

    def pause_entry(self, spec: CaptureSpec) -> bool:
        entry = self.entry(spec)
        if entry is None or entry.closed:
            return False
        with entry.lock:
            entry.paused = True
            entry.pipeline.set_state(Gst.State.PAUSED)
        return True

    def toggle_pause_entry(self, spec: CaptureSpec) -> str:
        entry = self.entry(spec)
        if entry is None or entry.closed:
            return "stopped"
        if entry.paused or entry.finished:
            self.play_entry(spec)
            return "playing"
        self.pause_entry(spec)
        return "paused"

    def restart_entry(self, spec: CaptureSpec) -> bool:
        entry = self.entry(spec)
        if entry is None or entry.closed:
            return False
        with entry.lock:
            entry.finished = False
            entry.paused = False
            entry.pipeline.set_state(Gst.State.PLAYING)
            ok = bool(entry.pipeline.seek_simple(
                Gst.Format.TIME,
                Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                0,
            ))
            if ok:
                entry.last_pos_s = 0.0
            return ok

    def seek_entry(self, spec: CaptureSpec, seconds: float) -> bool:
        entry = self.entry(spec)
        if entry is None or entry.closed:
            return False
        with entry.lock:
            target_ns = max(0, int(float(seconds) * Gst.SECOND))
            ok = bool(entry.pipeline.seek_simple(
                Gst.Format.TIME,
                Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
                target_ns,
            ))
            if ok:
                entry.last_pos_s = max(0.0, float(seconds))
                entry.finished = False
            return ok

    def entry_position_duration(self, spec: CaptureSpec) -> tuple[float, float]:
        entry = self.entry(spec)
        if entry is None or entry.closed:
            return 0.0, 0.0
        ok_p, pos = entry.pipeline.query_position(Gst.Format.TIME)
        ok_d, dur = entry.pipeline.query_duration(Gst.Format.TIME)
        if ok_p and pos >= 0 and pos != Gst.CLOCK_TIME_NONE:
            entry.last_pos_s = pos / float(Gst.SECOND)
        if ok_d and dur > 0 and dur != Gst.CLOCK_TIME_NONE:
            entry.last_dur_s = dur / float(Gst.SECOND)
        return entry.last_pos_s, entry.last_dur_s

    # ------------------------------------------------------------------ build
    @staticmethod
    def _add_audio_branch(pipeline: Gst.Pipeline, channel: str, *,
                          sync: bool = False) -> Gst.Element:
        """queue -> convert -> resample -> 48 kHz stereo -> interaudiosink; returns the head."""
        elements = [make("queue", max_size_buffers=0, max_size_bytes=0,
                         max_size_time=2 * Gst.SECOND),
                    make("audioconvert"), make("audioresample"),
                    caps_filter("audio/x-raw,format=F32LE,rate=48000,channels=2"),
                    make("interaudiosink", channel=channel, sync=sync)]
        for element in elements:
            pipeline.add(element)
        _link_all(elements, None)
        return elements[0]

    def _build(self, spec: CaptureSpec) -> Entry:
        channel = self.channel_for(spec)
        built = self._elements(spec)
        sink = make("intervideosink", f"{channel}-sink", channel=channel)
        if spec.kind in ("screen", "camera"):
            # A live capture pipeline is a producer for the canvas, not a
            # renderer.  sync=False avoids holding PipeWire buffers on static
            # screencasts and prevents >20 ms USB/MJPEG jitter from dropping
            # live camera frames via GstBaseSink max-lateness/QoS.
            sink.set_property("sync", False)
            sink.set_property("qos", False)
        built.elements.append(sink)
        pipeline = Gst.Pipeline.new(channel)
        for element in built.elements:
            pipeline.add(element)
        _link_all(built.elements, built.dynamic_from)
        if built.dynamic_from is not None:
            index = built.elements.index(built.dynamic_from)
            audio_head = None
            if built.audio and Gst.ElementFactory.find("interaudiosink") is not None:
                # Pace file audio with its video instead of racing ahead to EOS.
                audio_head = self._add_audio_branch(
                    pipeline, audio_channel(channel),
                    sync=spec.kind in ("video", "file"))
            pad_added_id = built.dynamic_from.connect(
                "pad-added", _on_decode_pad_added,
                pipeline, built.elements[index + 1], audio_head)
        else:
            pad_added_id = None
        entry = Entry(spec=spec, channel=channel, pipeline=pipeline,
                      source_size=built.size, camera_mode=built.camera_mode,
                      probe_error=built.probe_error)
        if pad_added_id is not None:
            entry.handlers.append((built.dynamic_from, pad_added_id))
        sink_pad = sink.get_static_pad("sink")
        if sink_pad is not None:
            def on_buffer(_pad, _info, entry=entry):
                # This is the producer side.  Once the capture stops, the
                # canvas-side intervideosrc may repeat its last frame, so it
                # cannot be used to detect a stalled source.
                entry.frames += 1
                entry.last_frame = time.monotonic()
                return Gst.PadProbeReturn.OK

            entry.probes.append(
                (sink_pad, sink_pad.add_probe(Gst.PadProbeType.BUFFER, on_buffer)))
        if built.check is not None and built.check_size is not None:
            self._watch_size(built.check, built.check_size, entry)
        return entry

    def _watch_size(self, element: Gst.Element, expected: tuple[int, int],
                    entry: Entry) -> None:  # probe is tracked on the entry
        pad = element.get_static_pad("src")
        if pad is None:
            return
        probe_ref: list[int] = [0]

        def on_buffer(probe_pad, _info):
            caps = probe_pad.get_current_caps()
            if caps is None or caps.get_size() == 0:
                return Gst.PadProbeReturn.OK
            struct = caps.get_structure(0)
            got = (int(struct.get_value("width")), int(struct.get_value("height")))
            # Compare the shape, not the exact size: the portal reports logical
            # pixels while the buffer is physical (HiDPI scale).
            got_ratio = got[0] / got[1] if got[1] else 0.0
            want_ratio = expected[0] / expected[1] if expected[1] else 0.0
            if want_ratio and abs(got_ratio - want_ratio) > 0.02 * want_ratio:
                entry.screen_error = (
                    f"screen layer captured {got[0]}x{got[1]} but the portal "
                    f"stream is {expected[0]}x{expected[1]}"
                )
            entry.probes = [p for p in entry.probes if p != (probe_pad, probe_ref[0])]
            return Gst.PadProbeReturn.REMOVE

        probe_id = pad.add_probe(Gst.PadProbeType.BUFFER, on_buffer)
        probe_ref[0] = probe_id
        if probe_id:
            entry.probes.append((pad, probe_id))

    def _elements(self, spec: CaptureSpec) -> _Built:
        if spec.kind == "camera":
            return self._camera(spec)
        if spec.kind == "test":
            return self._test(spec)
        if spec.kind == "video":
            return self._file(spec)
        if spec.kind == "network":
            return self._network(spec)
        if spec.kind == "screen":
            return self._screen(spec)
        if spec.kind == "phone":
            return self._phone(spec)
        if spec.kind == "guest":
            return self._guest(spec)
        raise RuntimeError(f"no capture pipeline for layer kind '{spec.kind}'")

    @staticmethod
    def _camera(spec: CaptureSpec) -> _Built:
        device = spec.source or config.camera_device()
        modes = camera_modes(device)
        mode = choose_from_modes(modes, spec.width, spec.height, spec.fps)
        if not modes:
            mode = _loopback_mode(device, spec.width, spec.height, spec.fps) or mode
        elements: list[Gst.Element] = [
            make("v4l2src", device=device, do_timestamp=True, io_mode="mmap")
        ]
        if mode.pixel_format in ("MJPG", "JPEG"):
            elements.append(caps_filter(
                f"image/jpeg,width={mode.width},height={mode.height},framerate={mode.framerate}"))
            elements.append(jpeg_decoder())
        elif mode.pixel_format == "H264":
            elements.append(caps_filter(
                f"video/x-h264,width={mode.width},height={mode.height},framerate={mode.framerate}"))
            elements.extend([make("h264parse"), make("avdec_h264")])
        else:
            fmt = _gst_raw_format(mode.pixel_format)
            elements.append(caps_filter(
                f"video/x-raw,format={fmt},width={mode.width},height={mode.height},"
                f"framerate={mode.framerate}"))
        elements.append(make("videoconvert"))
        # The capture frame is normalised here; crop/fit belong to the layer.
        elements.append(caps_filter(
            f"video/x-raw,format=RGBA,width={mode.width},height={mode.height},"
            f"framerate={mode.framerate}"))
        return _Built(elements, (mode.width, mode.height),
                      camera_mode=f"{mode.pixel_format} {mode.width}x{mode.height}@{mode.fps}",
                      probe_error=camera_probe_error(device))

    @staticmethod
    def _test(spec: CaptureSpec) -> _Built:
        width = max(2, spec.width)
        height = max(2, spec.height)
        pattern = spec.source if spec.source in TEST_PATTERNS else "ball"
        elements: list[Gst.Element] = [
            make("videotestsrc", is_live=True, pattern=pattern),
            make("videoconvert"),
            caps_filter(f"video/x-raw,format=RGBA,width={width},height={height},"
                        f"framerate={spec.fps}/1"),
        ]
        return _Built(elements, (width, height))

    @staticmethod
    def _file(spec: CaptureSpec) -> _Built:
        from .. import sources as _sources

        _sources.ensure_working_video_decoders()
        width, height = _capped_video_size(video_size(spec.source), spec.width, spec.height)
        decode = make("decodebin")
        elements: list[Gst.Element] = [
            make("filesrc", location=str(spec.source)),
            decode,
            make("queue", max_size_buffers=0, max_size_bytes=0,
                 max_size_time=2 * Gst.SECOND),
            make("videoconvert"),
            make("videoscale"),
            make("videorate", skip_to_first=True),
            # Square pixels: without them videoscale meets a different-shaped
            # target by changing the pixel aspect ratio, which the compositor
            # ignores, so a 4:3 stream came out stretched to 16:9.  With
            # pixel-aspect-ratio=1/1 it is letterboxed instead.
            caps_filter(f"video/x-raw,format=RGBA,width={width},height={height},"
                        f"pixel-aspect-ratio=1/1,framerate={spec.fps}/1"),
        ]
        # An audio branch with nothing linked would stop the pipeline ever reaching
        # EOS, and the clip would not loop; only a file with sound gets one.
        return _Built(elements, (width, height), dynamic_from=decode,
                      audio=video_has_audio(spec.source))

    @staticmethod
    def _network(spec: CaptureSpec) -> _Built:
        from .. import sources as _sources

        _sources.ensure_working_video_decoders()
        width = max(2, spec.width)
        height = max(2, spec.height)
        if is_mjpeg_stream(spec.source) and Gst.ElementFactory.find("multipartdemux") is not None:
            # Phone and IP cameras ("IP Webcam", most CCTV) send MJPEG as a
            # multipart HTTP stream; uridecodebin cannot type it and waits for ever.
            demux = make("multipartdemux")
            elements = [
                make("souphttpsrc", location=spec.source, is_live=True, do_timestamp=True),
                demux,
                make("jpegdec"),
                make("videoconvert"),
                make("videoscale"),
                make("videorate"),
                caps_filter(f"video/x-raw,format=RGBA,width={width},height={height},"
                            f"pixel-aspect-ratio=1/1,framerate={spec.fps}/1"),
            ]
            return _Built(elements, (width, height), dynamic_from=demux)
        decode = make("uridecodebin", uri=spec.source)
        elements: list[Gst.Element] = [
            decode,
            make("videoconvert"),
            make("videoscale"),
            make("videorate"),
            # Square pixels: without them videoscale meets a different-shaped
            # target by changing the pixel aspect ratio, which the compositor
            # ignores, so a 4:3 stream came out stretched to 16:9.  With
            # pixel-aspect-ratio=1/1 it is letterboxed instead.
            caps_filter(f"video/x-raw,format=RGBA,width={width},height={height},"
                        f"pixel-aspect-ratio=1/1,framerate={spec.fps}/1"),
        ]
        return _Built(elements, (width, height), dynamic_from=decode)

    @staticmethod
    def _phone(spec: CaptureSpec) -> _Built:
        """Read a paired phone's channel (fed by ``anycam.phone.webrtc``).

        Until the phone connects, and a second after it goes away, the channel
        gives black frames; the canvas never waits on the network.
        """
        width, height = spec.width or PHONE_SIZE[0], spec.height or PHONE_SIZE[1]
        elements: list[Gst.Element] = [
            make("intervideosrc", channel=phone_channel(spec.source), timeout=Gst.SECOND),
            caps_filter(f"video/x-raw,format=I420,width={width},height={height},"
                        f"framerate={spec.fps}/1"),
            make("videoconvert"),
            caps_filter(f"video/x-raw,format=RGBA,width={width},height={height},"
                        f"framerate={spec.fps}/1"),
        ]
        return _Built(elements, (width, height))

    @staticmethod
    def _guest(spec: CaptureSpec) -> _Built:
        """Read a remote WebRTC guest's channel (fed by ``anycam.guests.webrtc``).

        Until the guest's WebRTC stream arrives, and after they disconnect, the
        channel delivers black frames without blocking or restarting the canvas.
        """
        width, height = spec.width or GUEST_SIZE[0], spec.height or GUEST_SIZE[1]
        elements: list[Gst.Element] = [
            make("intervideosrc", channel=guest_channel(spec.source), timeout=Gst.SECOND),
            caps_filter(f"video/x-raw,format=I420,width={width},height={height},"
                        f"framerate={spec.fps}/1"),
            make("videoconvert"),
            caps_filter(f"video/x-raw,format=RGBA,width={width},height={height},"
                        f"framerate={spec.fps}/1"),
        ]
        return _Built(elements, (width, height))

    @staticmethod
    def _screen(spec: CaptureSpec) -> _Built:
        node = int(spec.source)
        # niri 26.04 exports the screencast as DMA-BUF only.  Asking
        # pipewiresrc for the system-memory caps that videoconvert requires
        # fails with "no more input formats" (a black or dead screen layer).
        # Upload the DMA-BUF to GL and download it before videoconvert.
        # Do not let pipewiresrc impose its PipeWire clock on the capture
        # pipeline: the canvas owns presentation timing, and a clock that only
        # advances on screencast damage stalls the sink and starves the stream.
        props = {"do_timestamp": True, "path": str(node),
                 "provide_clock": False, "max_buffers": 3, "min_buffers": 1}
        if spec.fd >= 0:
            props["fd"] = int(spec.fd)
        print(f"[screen-chain] node={node} fd={spec.fd} expected={spec.expected}",
              file=sys.stderr, flush=True)
        src = make_optional("pipewiresrc", **props)
        expected = spec.expected or (max(2, spec.width), max(2, spec.height))
        elements: list[Gst.Element] = [src]
        # Same reason as sources.screen_chain: keep the newest frame and always
        # return the rest to PipeWire, so a slow consumer cannot empty the
        # producer's pool and stall the capture.  ``leaky=2`` (downstream)
        # drops the oldest queued frame, which is what keeps the picture live
        # after the window gains focus and the consumer briefly stalls.
        elements.append(make("queue", "screen_queue", leaky=2,
                             max_size_buffers=1, max_size_bytes=0,
                             max_size_time=0, silent=True))
        if _gl_screen_available():
            elements.extend([make("glupload"), make("glcolorconvert"),
                             make("gldownload")])
        else:
            # Compositors that only expose system-memory buffers still need
            # the deprecated copy path.
            src.set_property("always-copy", True)
        if Gst.ElementFactory.find("videoflip") is not None:
            elements.append(make("videoflip",
                                 method=config.screen_flip_method()))
        elements.extend([
            make("videoconvert"),
            caps_filter("video/x-raw,format=RGBA"),
            # The portal can report a size that does not match the negotiated
            # PipeWire stream (or 1x1).  Scale instead of failing negotiation.
            make("videoscale"),
            # Do not pin a framerate here.  On niri's DMA-BUF stream a final
            # framerate cap makes the capture emit one frame and then stall;
            # the canvas layer_tail already owns the output rate.
            # Square pixels (see _network): a share whose size the portal did
            # not report is letterboxed into the canvas, not stretched.
            caps_filter(f"video/x-raw,format=RGBA,width={expected[0]},height={expected[1]},"
                        "pixel-aspect-ratio=1/1"),
        ])
        # Only probe the size when the portal actually reported one.  With an
        # unknown (0x0) size, the stream is legitimately larger than the
        # canvas and is scaled here; comparing it would raise a false alarm.
        check_size = tuple(spec.expected) if spec.expected else None
        return _Built(elements, tuple(expected), check=src,
                      check_size=check_size)
