"""Multi-guest shared media hubs: N-1 Mix-Minus Panel Audio & 1x Shared Video Encoder.

Both hubs run in tiny, isolated GStreamer pipelines independent of AnyCam's
main compositor so joining/leaving guests never cause a canvas rebuild:

* :class:`MixMinusAudioHub` reads the host's mix-minus microphone ONCE and
  each active guest's dedicated ``guest_panel_audio_channel(id)`` ONCE, then
  mixes ``host + all OTHER guests`` (strictly excluding self!) onto each
  guest's dedicated ``guest_return_audio_channel(id)``.
* :class:`SharedReturnVideoEncoder` encodes the host return video ONCE into
  VP8 and fans out the encoded frames to every VP8 guest peer (1x encode cost
  whether 1 or 8 guests are connected), issuing an automatic keyframe on every
  new subscriber.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo  # noqa: E402

from . import (  # noqa: E402
    GUEST_RETURN_AUDIO_CHANNEL,
    GUEST_RETURN_FPS,
    GUEST_RETURN_SIZE,
    GUEST_RETURN_VIDEO_CHANNEL,
    guest_panel_audio_channel,
    guest_return_audio_channel,
)

Gst.init(None)

_AUDIO_CAPS = "audio/x-raw,format=F32LE,rate=48000,channels=2"


def _unlink_tee_branch(pipeline: Gst.Pipeline, tee: Gst.Element,
                       tee_pad: Gst.Pad, elements: list[Gst.Element],
                       mixer: Gst.Element | None = None,
                       mixer_pad: Gst.Pad | None = None) -> None:
    """Safely detach a branch from a running ``tee`` (and optional ``audiomixer``)."""
    done = threading.Event()

    def _cb(pad, _info):
        peer = pad.get_peer()
        if peer is not None:
            pad.unlink(peer)
        done.set()
        return Gst.PadProbeReturn.REMOVE

    try:
        tee_pad.add_probe(Gst.PadProbeType.IDLE, _cb)
        done.wait(timeout=0.4)
    except Exception:  # noqa: BLE001
        pass
    try:
        peer = tee_pad.get_peer()
        if peer is not None:
            tee_pad.unlink(peer)
        tee.release_request_pad(tee_pad)
    except Exception:  # noqa: BLE001
        pass
    if mixer is not None and mixer_pad is not None:
        try:
            peer = mixer_pad.get_peer()
            if peer is not None:
                peer.unlink(mixer_pad)
            mixer.release_request_pad(mixer_pad)
        except Exception:  # noqa: BLE001
            pass
    for el in reversed(elements):
        try:
            el.set_state(Gst.State.NULL)
            if el.get_parent() is pipeline:
                pipeline.remove(el)
        except Exception:  # noqa: BLE001
            pass


class MixMinusAudioHub:
    """Per-guest N-1 mix-minus audio hub (host mic + all OTHER guests, never self)."""

    def __init__(self, host_channel: str = GUEST_RETURN_AUDIO_CHANNEL,
                 *, panel_audio: bool = True) -> None:
        self.host_channel = host_channel
        self.panel_audio = bool(panel_audio)
        self._lock = threading.RLock()
        self._pipeline: Gst.Pipeline | None = None
        self._host_tee: Gst.Element | None = None
        # guest_id -> {"out_mixer": el, "out_elements": [el], "in_elements": [el], "in_tee": el, "host_branch": (...)}
        self._guests: dict[str, dict] = {}
        # (src_guest_id, dst_guest_id) -> (tee_pad, queue, mixer_pad)
        self._cross_links: dict[tuple[str, str], tuple[Gst.Pad, Gst.Element, Gst.Pad]] = {}

    def _ensure_started(self) -> bool:
        if self._pipeline is not None:
            return True
        src = Gst.ElementFactory.make("interaudiosrc", "mm_host_src")
        conv = Gst.ElementFactory.make("audioconvert", "mm_host_conv")
        res = Gst.ElementFactory.make("audioresample", "mm_host_res")
        cf = Gst.ElementFactory.make("capsfilter", "mm_host_caps")
        tee = Gst.ElementFactory.make("tee", "mm_host_tee")
        if any(el is None for el in (src, conv, res, cf, tee)):
            return False
        assert src is not None and cf is not None and tee is not None
        src.set_property("channel", self.host_channel)
        src.set_property("buffer-time", 120 * Gst.MSECOND)
        src.set_property("latency-time", 20 * Gst.MSECOND)
        cf.set_property("caps", Gst.Caps.from_string(_AUDIO_CAPS))
        tee.set_property("allow-not-linked", True)

        pipe = Gst.Pipeline.new("anycam-guest-mix-minus")
        els = [src, conv, res, cf, tee]
        for el in els:
            pipe.add(el)
        if not all(u.link(d) for u, d in zip(els, els[1:])):
            return False
        if pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            pipe.set_state(Gst.State.NULL)
            return False
        self._pipeline = pipe
        self._host_tee = tee
        return True

    def _link_tee_to_mixer(
        self, tee: Gst.Element, mixer: Gst.Element, name: str
    ) -> tuple[Gst.Pad, Gst.Element, Gst.Pad] | None:
        pipe = self._pipeline
        if pipe is None:
            return None
        q = Gst.ElementFactory.make("queue", name)
        if q is None:
            return None
        q.set_property("leaky", 2)
        q.set_property("max-size-buffers", 4)
        q.set_property("max-size-bytes", 0)
        q.set_property("max-size-time", 0)
        pipe.add(q)
        mpad = mixer.request_pad_simple("sink_%u")
        qsrc = q.get_static_pad("src")
        if mpad is None or qsrc is None or qsrc.link(mpad) != Gst.PadLinkReturn.OK:
            if mpad is not None:
                mixer.release_request_pad(mpad)
            pipe.remove(q)
            return None
        q.sync_state_with_parent()
        tpad = tee.request_pad_simple("src_%u")
        qsink = q.get_static_pad("sink")
        if tpad is None or qsink is None or tpad.link(qsink) != Gst.PadLinkReturn.OK:
            if tpad is not None:
                tee.release_request_pad(tpad)
            qsrc.unlink(mpad)
            mixer.release_request_pad(mpad)
            q.set_state(Gst.State.NULL)
            pipe.remove(q)
            return None
        return tpad, q, mpad

    def add_guest(self, guest_id: str, panel_in_channel: str | None = None) -> str:
        """Register ``guest_id`` and return its exclusive N-1 mix-minus output channel."""
        out_ch = guest_return_audio_channel(guest_id)
        in_ch = panel_in_channel or guest_panel_audio_channel(guest_id)
        with self._lock:
            if guest_id in self._guests:
                return out_ch
            if not self._ensure_started() or self._pipeline is None or self._host_tee is None:
                return self.host_channel
            pipe = self._pipeline

            # 1. Guest's personal output mixer -> interaudiosink(guest_return_audio_channel(id))
            mixer = Gst.ElementFactory.make("audiomixer", f"mm_mix_{guest_id}")
            out_cf = Gst.ElementFactory.make("capsfilter", f"mm_outcaps_{guest_id}")
            out_sink = Gst.ElementFactory.make("interaudiosink", f"mm_outsink_{guest_id}")
            if any(el is None for el in (mixer, out_cf, out_sink)):
                return self.host_channel
            assert mixer is not None and out_cf is not None and out_sink is not None
            mixer.set_property("ignore-inactive-pads", False)
            out_cf.set_property("caps", Gst.Caps.from_string(_AUDIO_CAPS))
            out_sink.set_property("channel", out_ch)
            out_sink.set_property("sync", False)
            out_sink.set_property("async", False)
            out_els = [mixer, out_cf, out_sink]
            for el in out_els:
                pipe.add(el)
            if not (mixer.link(out_cf) and out_cf.link(out_sink)):
                for el in out_els:
                    pipe.remove(el)
                return self.host_channel
            for el in reversed(out_els):
                el.sync_state_with_parent()

            # Feed host microphone into this guest's output mixer
            host_branch = self._link_tee_to_mixer(self._host_tee, mixer, f"mm_host_q_{guest_id}")
            if host_branch is None:
                for el in reversed(out_els):
                    el.set_state(Gst.State.NULL)
                    pipe.remove(el)
                return self.host_channel

            # 2. Guest's incoming panel audio -> tee (to feed all OTHER guests, never self!)
            in_src = Gst.ElementFactory.make("interaudiosrc", f"mm_insrc_{guest_id}")
            in_conv = Gst.ElementFactory.make("audioconvert", f"mm_inconv_{guest_id}")
            in_res = Gst.ElementFactory.make("audioresample", f"mm_inres_{guest_id}")
            in_cf = Gst.ElementFactory.make("capsfilter", f"mm_incaps_{guest_id}")
            in_tee = Gst.ElementFactory.make("tee", f"mm_intee_{guest_id}")
            in_els: list[Gst.Element] = []
            if all(el is not None for el in (in_src, in_conv, in_res, in_cf, in_tee)):
                assert in_src is not None and in_cf is not None and in_tee is not None
                in_src.set_property("channel", in_ch)
                in_src.set_property("buffer-time", 120 * Gst.MSECOND)
                in_src.set_property("latency-time", 20 * Gst.MSECOND)
                in_cf.set_property("caps", Gst.Caps.from_string(_AUDIO_CAPS))
                in_tee.set_property("allow-not-linked", True)
                in_els = [in_src, in_conv, in_res, in_cf, in_tee]
                for el in in_els:
                    pipe.add(el)
                if all(u.link(d) for u, d in zip(in_els, in_els[1:])):
                    for el in reversed(in_els):
                        el.sync_state_with_parent()
                else:
                    for el in in_els:
                        pipe.remove(el)
                    in_els = []
                    in_tee = None
            else:
                in_tee = None

            self._guests[guest_id] = {
                "out_mixer": mixer,
                "out_elements": out_els,
                "host_branch": host_branch,
                "in_elements": in_els,
                "in_tee": in_tee,
            }

            # 3. Wire N-1 cross-links with every OTHER active guest (if panel_audio is enabled)
            if self.panel_audio:
                self._wire_panel_links_locked()
            return out_ch

    def _wire_panel_links_locked(self) -> None:
        for src_id, src_info in self._guests.items():
            src_tee = src_info.get("in_tee")
            if src_tee is None:
                continue
            for dst_id, dst_info in self._guests.items():
                if src_id == dst_id:
                    continue  # NEVER feed a guest back into themselves!
                key = (src_id, dst_id)
                if key in self._cross_links:
                    continue
                branch = self._link_tee_to_mixer(
                    src_tee, dst_info["out_mixer"], f"mm_x_{src_id}_to_{dst_id}"
                )
                if branch is not None:
                    self._cross_links[key] = branch

    def _clear_panel_links_locked(self) -> None:
        pipe = self._pipeline
        if pipe is None:
            self._cross_links.clear()
            return
        for (src_id, dst_id), (tpad, q, mpad) in list(self._cross_links.items()):
            src_info = self._guests.get(src_id)
            dst_info = self._guests.get(dst_id)
            if src_info and dst_info and src_info.get("in_tee") is not None:
                _unlink_tee_branch(
                    pipe, src_info["in_tee"], tpad, [q],
                    mixer=dst_info["out_mixer"], mixer_pad=mpad,
                )
            self._cross_links.pop((src_id, dst_id), None)

    def set_panel_audio(self, enabled: bool) -> None:
        """Toggle N-1 guest-to-guest panel audio live without rebuilding peers."""
        want = bool(enabled)
        with self._lock:
            if self.panel_audio == want:
                return
            self.panel_audio = want
            if self._pipeline is None:
                return
            if want:
                self._wire_panel_links_locked()
            else:
                self._clear_panel_links_locked()

    def remove_guest(self, guest_id: str) -> None:
        with self._lock:
            info = self._guests.get(guest_id)
            pipe = self._pipeline
            if info is None:
                return
            # 1. Remove every cross-link involving guest_id
            for key in [k for k in self._cross_links if guest_id in k]:
                tpad, q, mpad = self._cross_links.pop(key)
                src_id, dst_id = key
                src_info = self._guests.get(src_id)
                dst_info = self._guests.get(dst_id)
                if pipe is not None and src_info and dst_info and src_info.get("in_tee") is not None:
                    _unlink_tee_branch(
                        pipe, src_info["in_tee"], tpad, [q],
                        mixer=dst_info["out_mixer"], mixer_pad=mpad,
                    )
            # 2. Detach host_tee -> guest mixer branch
            self._guests.pop(guest_id, None)
            no_more = not self._guests
            if pipe is not None and self._host_tee is not None:
                htpad, hq, hmpad = info["host_branch"]
                _unlink_tee_branch(
                    pipe, self._host_tee, htpad, [hq],
                    mixer=info["out_mixer"], mixer_pad=hmpad,
                )
                for el in reversed(info["in_elements"]):
                    try:
                        el.set_state(Gst.State.NULL)
                        if el.get_parent() is pipe:
                            pipe.remove(el)
                    except Exception:  # noqa: BLE001
                        pass
                for el in reversed(info["out_elements"]):
                    try:
                        el.set_state(Gst.State.NULL)
                        if el.get_parent() is pipe:
                            pipe.remove(el)
                    except Exception:  # noqa: BLE001
                        pass
        if no_more:
            self.stop()

    def stop(self) -> None:
        with self._lock:
            pipe, self._pipeline = self._pipeline, None
            self._host_tee = None
            self._guests.clear()
            self._cross_links.clear()
        if pipe is not None:
            pipe.set_state(Gst.State.NULL)


class SharedReturnVideoEncoder:
    """Encodes the host return video ONCE into VP8 and fans it out to all VP8 guests."""

    def __init__(self, channel: str = GUEST_RETURN_VIDEO_CHANNEL, *,
                 size: tuple[int, int] = GUEST_RETURN_SIZE,
                 fps: int = GUEST_RETURN_FPS) -> None:
        self.channel = channel
        self.size = (int(size[0]), int(size[1]))
        self.fps = max(10, min(60, int(fps)))
        self._lock = threading.RLock()
        self._pipeline: Gst.Pipeline | None = None
        self._src: Gst.Element | None = None
        self._enc: Gst.Element | None = None
        self._sink: Gst.Element | None = None
        self._handler_id: int = 0
        self._subscribers: dict[str, Callable[[bytes, int], None]] = {}
        self.encoded_frames = 0

    @property
    def caps_string(self) -> str:
        w, h = self.size
        return f"video/x-vp8,width={w},height={h},framerate={self.fps}/1"

    def _ensure_started_locked(self) -> bool:
        if self._pipeline is not None:
            return True
        w, h = self.size
        src = Gst.ElementFactory.make("intervideosrc", "sh_ret_vsrc")
        conv = Gst.ElementFactory.make("videoconvert", "sh_ret_vconv")
        scale = Gst.ElementFactory.make("videoscale", "sh_ret_vscale")
        rate = Gst.ElementFactory.make("videorate", "sh_ret_vrate")
        cf = Gst.ElementFactory.make("capsfilter", "sh_ret_vcaps")
        q = Gst.ElementFactory.make("queue", "sh_ret_vq")
        enc = Gst.ElementFactory.make("vp8enc", "sh_ret_vp8")
        sink = Gst.ElementFactory.make("appsink", "sh_ret_vsink")
        els = [src, conv, scale, rate, cf, q, enc, sink]
        if any(el is None for el in els):
            return False
        assert src is not None and scale is not None and cf is not None
        assert q is not None and enc is not None and sink is not None
        src.set_property("channel", self.channel)
        src.set_property("timeout", Gst.SECOND)
        scale.set_property("add-borders", True)
        cf.set_property(
            "caps",
            Gst.Caps.from_string(
                f"video/x-raw,format=I420,width={w},height={h},"
                f"pixel-aspect-ratio=1/1,framerate={self.fps}/1"
            ),
        )
        q.set_property("leaky", 2)
        q.set_property("max-size-buffers", 2)
        q.set_property("max-size-bytes", 0)
        q.set_property("max-size-time", 0)
        enc.set_property("deadline", 1)
        enc.set_property("cpu-used", 6)
        enc.set_property("target-bitrate", 1_500_000)
        enc.set_property("keyframe-max-dist", self.fps * 2)
        try:
            enc.set_property("error-resilient", 1)
        except Exception:  # noqa: BLE001
            pass
        sink.set_property("emit-signals", True)
        sink.set_property("max-buffers", 2)
        sink.set_property("drop", True)
        sink.set_property("sync", False)
        sink.set_property("async", False)

        pipe = Gst.Pipeline.new("anycam-guest-shared-vp8")
        for el in els:
            pipe.add(el)
        if not all(u.link(d) for u, d in zip(els, els[1:])):
            return False
        hid = sink.connect("new-sample", self._on_sample)
        if pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            sink.disconnect(hid)
            pipe.set_state(Gst.State.NULL)
            return False
        self._pipeline = pipe
        self._src = src
        self._enc = enc
        self._sink = sink
        self._handler_id = hid
        return True

    def _on_sample(self, sink: Gst.Element):
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        if buf is None:
            return Gst.FlowReturn.OK
        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            raw = bytes(info.data)
            duration = int(buf.duration)
        finally:
            buf.unmap(info)
        self.encoded_frames += 1
        with self._lock:
            callbacks = list(self._subscribers.values())
        for cb in callbacks:
            try:
                cb(raw, duration)
            except Exception:  # noqa: BLE001
                pass
        return Gst.FlowReturn.OK

    def request_keyframe(self) -> None:
        with self._lock:
            enc = self._enc
        if enc is None:
            return
        src_pad = enc.get_static_pad("src")
        if src_pad is None:
            return
        try:
            ev = GstVideo.video_event_new_upstream_force_key_unit(
                Gst.CLOCK_TIME_NONE, True, 0
            )
            src_pad.send_event(ev)
        except Exception:  # noqa: BLE001
            pass

    def subscribe(self, guest_id: str, callback: Callable[[bytes, int], None]) -> bool:
        with self._lock:
            if not self._ensure_started_locked():
                return False
            self._subscribers[guest_id] = callback
        self.request_keyframe()
        return True

    def unsubscribe(self, guest_id: str, callback: Callable[[bytes, int], None] | None = None) -> None:
        with self._lock:
            if callback is not None and self._subscribers.get(guest_id) is not callback:
                return
            self._subscribers.pop(guest_id, None)
            if not self._subscribers:
                self._stop_locked()

    def _stop_locked(self) -> None:
        pipe, self._pipeline = self._pipeline, None
        self._src = None
        self._enc = None
        if pipe is not None:
            try:
                pipe.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass

    def set_channel(self, channel: str) -> None:
        with self._lock:
            self.channel = channel or GUEST_RETURN_VIDEO_CHANNEL
            src = self._src
        if src is not None:
            try:
                src.set_property("channel", self.channel)
            except Exception:  # noqa: BLE001
                pass
            self.request_keyframe()

    def stop(self) -> None:
        with self._lock:
            pipe, self._pipeline = self._pipeline, None
            sink, self._sink = self._sink, None
            hid, self._handler_id = self._handler_id, 0
            self._src = None
            self._enc = None
            self._subscribers.clear()
        if sink is not None and hid:
            try:
                sink.disconnect(hid)
            except Exception:  # noqa: BLE001
                pass
        if pipe is not None:
            pipe.set_state(Gst.State.NULL)


__all__ = ["MixMinusAudioHub", "SharedReturnVideoEncoder"]
