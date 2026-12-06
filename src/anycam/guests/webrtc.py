"""Bidirectional GStreamer ``webrtcbin`` peer + multi-guest return audio fanout.

Each remote guest runs inside its own isolated GStreamer pipeline so network
hiccups, ICE restarts, or disconnects never disturb AnyCam's main compositor.

Multi-guest mix-minus audio fanout (:class:`ReturnAudioFanout`):
GStreamer's ``interaudiosink``/``interaudiosrc`` uses a consuming adapter
queue: if two guests read the same channel, each steals half the other's audio.
``ReturnAudioFanout`` reads ``GUEST_RETURN_AUDIO_CHANNEL`` once and tees it
onto a dedicated ``guest_return_audio_channel(guest_id)`` per active guest so
every concurrent guest receives 100% continuous mix-minus host audio.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstSdp", "1.0")
gi.require_version("GstWebRTC", "1.0")
from gi.repository import Gst, GstSdp, GstWebRTC  # noqa: E402

from . import (  # noqa: E402
    GUEST_RETURN_AUDIO_CHANNEL,
    GUEST_RETURN_FPS,
    GUEST_RETURN_SIZE,
    GUEST_RETURN_VIDEO_CHANNEL,
    GUEST_SIZE,
    gstreamer_stun_uri,
    gstreamer_turn_uri,
    guest_audio_channel,
    guest_channel,
    guest_panel_audio_channel,
    guest_return_audio_channel,
    parse_ice_urls,
)
from .media_hub import MixMinusAudioHub, SharedReturnVideoEncoder  # noqa: E402,F401

Gst.init(None)

_GPU_DECODER_PREFIXES = ("nv", "va", "vulkan", "v4l2sl", "qsv", "d3d")
_AUTOPLUG_SKIP = 2  # GstAutoplugSelectResult.SKIP


def prepare_guest_offer(sdp: str) -> str:
    """Strip 3GPP video-orientation extension so mobile browsers rotate pixels."""
    lines = [
        line for line in sdp.replace("\r\n", "\n").split("\n")
        if "urn:3gpp:video-orientation" not in line
    ]
    return "\r\n".join(lines).rstrip("\r\n") + "\r\n"


@dataclass(frozen=True)
class OfferMediaSlot:
    index: int
    kind: str            # "video" | "audio"
    codec: str           # "VP8" | "H264" | "OPUS"
    payload_type: int
    clock_rate: int
    can_send_back: bool
    stereo: bool = False


def parse_offer_media(sdp_text: str) -> list[OfferMediaSlot]:
    """Parse an SDP offer's media lines in order (pure Python, memory-safe)."""
    sections: list[tuple[str, list[str]]] = []
    current_kind: str | None = None
    current_lines: list[str] = []
    for raw in sdp_text.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("m="):
            if current_kind is not None:
                sections.append((current_kind, current_lines))
            current_kind = line[2:].split(" ", 1)[0].lower()
            current_lines = []
        elif current_kind is not None:
            current_lines.append(line)
    if current_kind is not None:
        sections.append((current_kind, current_lines))

    slots: list[OfferMediaSlot] = []
    for idx, (kind, lines) in enumerate(sections):
        if kind not in ("video", "audio"):
            continue
        can_send_back = True
        rtpmap: dict[str, tuple[int, int]] = {}
        fmtp: dict[int, str] = {}
        for line in lines:
            if line in ("a=sendonly", "a=inactive"):
                can_send_back = False
            elif line in ("a=sendrecv", "a=recvonly"):
                can_send_back = True
            elif line.startswith("a=rtpmap:"):
                val = line[len("a=rtpmap:"):].strip()
                pt_str, _, rest = val.partition(" ")
                if not pt_str.isdigit() or not rest:
                    continue
                parts = rest.split("/")
                enc = parts[0].upper()
                clock = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else (
                    90000 if kind == "video" else 48000
                )
                if enc not in rtpmap:
                    rtpmap[enc] = (int(pt_str), clock)
            elif line.startswith("a=fmtp:"):
                val = line[len("a=fmtp:"):].strip()
                pt_str, _, rest = val.partition(" ")
                if pt_str.isdigit():
                    fmtp[int(pt_str)] = rest.lower()

        if kind == "video":
            for pref in ("VP8", "H264"):
                if pref in rtpmap:
                    pt, clock = rtpmap[pref]
                    slots.append(OfferMediaSlot(idx, "video", pref, pt, clock, can_send_back))
                    break
        elif kind == "audio" and "OPUS" in rtpmap:
            pt, clock = rtpmap["OPUS"]
            params = fmtp.get(pt, "")
            want_stereo = ("sprop-stereo=1" in params) or ("stereo=1" in params)
            slots.append(OfferMediaSlot(idx, "audio", "OPUS", pt, clock, can_send_back, stereo=want_stereo))
    return slots


class ReturnAudioFanout:
    """Broadcasts one host mix-minus ``interaudiosrc`` to N exclusive per-guest channels."""

    def __init__(self, source_channel: str = GUEST_RETURN_AUDIO_CHANNEL) -> None:
        self.source_channel = source_channel
        self._lock = threading.RLock()
        self._pipeline: Gst.Pipeline | None = None
        self._tee: Gst.Element | None = None
        self._branches: dict[str, tuple[Gst.Pad, Gst.Element, Gst.Element]] = {}

    def _ensure_started(self) -> bool:
        if self._pipeline is not None:
            return True
        src = Gst.ElementFactory.make("interaudiosrc", "fanout_src")
        tee = Gst.ElementFactory.make("tee", "fanout_tee")
        if src is None or tee is None:
            return False
        src.set_property("channel", self.source_channel)
        src.set_property("buffer-time", 120 * Gst.MSECOND)
        src.set_property("latency-time", 20 * Gst.MSECOND)
        tee.set_property("allow-not-linked", True)
        pipe = Gst.Pipeline.new("anycam-guest-audio-fanout")
        pipe.add(src)
        pipe.add(tee)
        if not src.link(tee):
            return False
        if pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            pipe.set_state(Gst.State.NULL)
            return False
        self._pipeline = pipe
        self._tee = tee
        return True

    def add_guest(self, guest_id: str) -> str:
        """Ensure a dedicated return audio branch exists for ``guest_id``; return its channel."""
        ch = guest_return_audio_channel(guest_id)
        with self._lock:
            if guest_id in self._branches:
                return ch
            if not self._ensure_started() or self._pipeline is None or self._tee is None:
                return self.source_channel
            q = Gst.ElementFactory.make("queue", f"fan_q_{guest_id}")
            sink = Gst.ElementFactory.make("interaudiosink", f"fan_sink_{guest_id}")
            if q is None or sink is None:
                return self.source_channel
            q.set_property("leaky", 2)
            q.set_property("max-size-buffers", 4)
            q.set_property("max-size-bytes", 0)
            q.set_property("max-size-time", 0)
            sink.set_property("channel", ch)
            sink.set_property("sync", False)
            sink.set_property("async", False)
            self._pipeline.add(q)
            self._pipeline.add(sink)
            if not q.link(sink):
                self._pipeline.remove(q)
                self._pipeline.remove(sink)
                return self.source_channel
            sink.sync_state_with_parent()
            q.sync_state_with_parent()
            tpad = self._tee.request_pad_simple("src_%u")
            qpad = q.get_static_pad("sink")
            if tpad is None or qpad is None or tpad.link(qpad) != Gst.PadLinkReturn.OK:
                if tpad is not None:
                    self._tee.release_request_pad(tpad)
                q.set_state(Gst.State.NULL)
                sink.set_state(Gst.State.NULL)
                self._pipeline.remove(q)
                self._pipeline.remove(sink)
                return self.source_channel
            self._branches[guest_id] = (tpad, q, sink)
            return ch

    def remove_guest(self, guest_id: str) -> None:
        with self._lock:
            entry = self._branches.pop(guest_id, None)
            pipe = self._pipeline
            tee = self._tee
            no_more = not self._branches
        if entry is not None and pipe is not None and tee is not None:
            tpad, q, sink = entry
            done = threading.Event()

            def _unlink_cb(pad, _info):
                peer = pad.get_peer()
                if peer is not None:
                    pad.unlink(peer)
                done.set()
                return Gst.PadProbeReturn.REMOVE

            try:
                tpad.add_probe(Gst.PadProbeType.IDLE, _unlink_cb)
                done.wait(timeout=0.5)
            except Exception:  # noqa: BLE001
                pass
            try:
                peer = tpad.get_peer()
                if peer is not None:
                    tpad.unlink(peer)
                tee.release_request_pad(tpad)
            except Exception:  # noqa: BLE001
                pass
            for el in (q, sink):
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
            self._tee = None
            self._branches.clear()
        if pipe is not None:
            pipe.set_state(Gst.State.NULL)


class GuestPeer:
    """One bidirectional WebRTC peer connection for a single remote guest."""

    def __init__(
        self,
        guest_id: str,
        *,
        return_video_channel: str = GUEST_RETURN_VIDEO_CHANNEL,
        return_audio_channel: str = GUEST_RETURN_AUDIO_CHANNEL,
        return_size: tuple[int, int] = GUEST_RETURN_SIZE,
        return_fps: int = GUEST_RETURN_FPS,
        receive_size: tuple[int, int] = GUEST_SIZE,
        stun_url: str = "",
        turn_url: str = "",
        turn_username: str = "",
        turn_credential: str = "",
        ice_transport_policy: str = "all",
        send_host_video: bool = True,
        send_host_audio: bool = True,
        host_video_muted: bool = False,
        host_audio_muted: bool = False,
        shared_video_encoder: SharedReturnVideoEncoder | None = None,
        on_ice_candidate: Callable[[int, str], None] | None = None,
        on_event: Callable[[str, str], None] | None = None,
        on_preview: Callable[[bytes], None] | None = None,
    ) -> None:
        self.guest_id = guest_id
        self.channel = guest_channel(guest_id)
        self.audio_channel = guest_audio_channel(guest_id)
        self.panel_audio_channel = guest_panel_audio_channel(guest_id)
        self.return_video_channel = return_video_channel
        self.return_audio_channel = return_audio_channel
        self.return_size = return_size
        self.return_fps = max(10, min(60, int(return_fps)))
        self.receive_size = receive_size
        self.stun_urls = parse_ice_urls(stun_url, allowed_schemes=("stun", "stuns"))
        self.turn_urls = parse_ice_urls(turn_url, allowed_schemes=("turn", "turns"))
        self.turn_username = turn_username
        self.turn_credential = turn_credential
        self.ice_transport_policy = (
            "relay" if str(ice_transport_policy or "").strip().lower() == "relay" else "all"
        )
        self.send_host_video = bool(send_host_video)
        self.send_host_audio = bool(send_host_audio)
        self.host_video_muted = bool(host_video_muted)
        self.host_audio_muted = bool(host_audio_muted)
        self._shared_video_encoder = shared_video_encoder
        self._shared_video_subscribed = False
        self._shared_appsrc: Gst.Element | None = None
        self.on_ice_candidate = on_ice_candidate
        self.on_event = on_event
        self.on_preview = on_preview
        self._last_preview_at = 0.0
        self._preview_busy = False

        self.pipeline: Gst.Pipeline | None = None
        self.webrtc: Gst.Element | None = None
        self._return_video_src: Gst.Element | None = None
        self._return_video_valve: Gst.Element | None = None
        self._return_audio_vol: Gst.Element | None = None
        self._in_video_valve: Gst.Element | None = None
        self._in_audio_vol: Gst.Element | None = None

        self.frames = 0
        self.audio_buffers = 0
        self.last_frame = 0.0
        self.local_candidates = 0
        self.remote_candidates = 0
        self.has_relay_candidate = False
        self.has_srflx_candidate = False
        self.ice_state = "new"
        self.error = ""
        self.closed = False
        self._video_linked = False
        self._audio_linked = False
        self._remote_desc_set = False
        self._pending_ice: list[tuple[int, str]] = []
        self._lock = threading.RLock()
        self._handlers: list[tuple[Gst.Object, int]] = []
        self._probes: list[tuple[Gst.Pad, int]] = []

    # ------------------------------------------------------------ signaling
    def answer(self, offer_sdp: str, timeout: float = 10.0) -> str:
        """Accept a guest's SDP offer, wire return streams, and return SDP answer."""
        cleaned = prepare_guest_offer(offer_sdp)
        result, message = GstSdp.SDPMessage.new_from_text(cleaned)
        if result != GstSdp.SDPResult.OK:
            raise ValueError("guest sent an unreadable SDP offer")
        slots = parse_offer_media(cleaned)
        if not slots:
            raise ValueError("guest SDP offer has no supported video or audio media")

        pipeline = Gst.Pipeline.new(f"guest-{self.guest_id}")
        webrtc = Gst.ElementFactory.make("webrtcbin", "webrtc")
        if webrtc is None:
            raise RuntimeError("GStreamer webrtcbin is not installed")
        webrtc.set_property("bundle-policy", GstWebRTC.WebRTCBundlePolicy.MAX_BUNDLE)
        webrtc.set_property("latency", 100)
        if self.ice_transport_policy == "relay" and self.turn_urls:
            try:
                webrtc.set_property(
                    "ice-transport-policy", GstWebRTC.WebRTCICETransportPolicy.RELAY
                )
            except Exception:  # noqa: BLE001
                pass

        if self.stun_urls:
            stun = gstreamer_stun_uri(self.stun_urls[0])
            if stun:
                webrtc.set_property("stun-server", stun)
        for t_url in self.turn_urls:
            turn = gstreamer_turn_uri(t_url, self.turn_username, self.turn_credential)
            if turn:
                webrtc.emit("add-turn-server", turn)

        pipeline.add(webrtc)

        sent_video = False
        sent_audio = False
        for slot in slots:
            if slot.kind == "video" and slot.can_send_back and not sent_video:
                if self._attach_return_video(pipeline, webrtc, slot):
                    sent_video = True
            elif slot.kind == "audio" and slot.can_send_back and not sent_audio:
                if self._attach_return_audio(pipeline, webrtc, slot):
                    sent_audio = True

        with self._lock:
            if self.closed:
                pipeline.set_state(Gst.State.NULL)
                raise RuntimeError("guest peer was stopped")
            self.pipeline = pipeline
            self.webrtc = webrtc

        self._connect(webrtc, "pad-added", self._on_webrtc_pad)
        self._connect(webrtc, "on-ice-candidate", self._on_local_ice)
        self._connect(webrtc, "notify::connection-state", self._on_connection_state)
        self._connect(webrtc, "notify::ice-connection-state", self._on_ice_state)
        bus = pipeline.get_bus()
        if bus is not None:
            bus.set_sync_handler(self._on_bus)

        if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            self.stop()
            raise RuntimeError("guest WebRTC pipeline failed to start")

        offer = GstWebRTC.WebRTCSessionDescription.new(
            GstWebRTC.WebRTCSDPType.OFFER, message)
        self._call(webrtc, "set-remote-description", offer, timeout)
        with self._lock:
            self._remote_desc_set = True
            queued = list(self._pending_ice)
            self._pending_ice.clear()
        for mline, cand in queued:
            webrtc.emit("add-ice-candidate", mline, cand)

        answer = self._call(webrtc, "create-answer", None, timeout, "answer")
        self._call(webrtc, "set-local-description", answer, timeout)
        return answer.sdp.as_text()

    def add_ice_candidate(self, mline_index: int, candidate: str) -> bool:
        """Feed a trickle ICE candidate from the guest's browser into webrtcbin."""
        if not candidate:
            return True
        if "\r" in candidate or "\n" in candidate:
            return False
        self.remote_candidates += 1
        if " typ relay" in candidate:
            self.has_relay_candidate = True
        elif " typ srflx" in candidate:
            self.has_srflx_candidate = True
        with self._lock:
            if self.closed:
                return False
            if not self._remote_desc_set or self.webrtc is None:
                self._pending_ice.append((int(mline_index), candidate))
                return True
            wb = self.webrtc
        try:
            wb.emit("add-ice-candidate", int(mline_index), candidate)
            return True
        except Exception:  # noqa: BLE001
            return False

    # --------------------------------------------------------- live controls
    def apply_controls(
        self,
        *,
        host_video_muted: bool | None = None,
        host_audio_muted: bool | None = None,
        send_host_video: bool | None = None,
        send_host_audio: bool | None = None,
    ) -> None:
        with self._lock:
            if host_video_muted is not None:
                self.host_video_muted = bool(host_video_muted)
                if self._in_video_valve is not None:
                    self._in_video_valve.set_property("drop", self.host_video_muted)
            if host_audio_muted is not None:
                self.host_audio_muted = bool(host_audio_muted)
                if self._in_audio_vol is not None:
                    self._in_audio_vol.set_property("mute", self.host_audio_muted)
            if send_host_video is not None:
                self.send_host_video = bool(send_host_video)
                if self._return_video_valve is not None:
                    self._return_video_valve.set_property("drop", not self.send_host_video)
                if self.send_host_video and self._shared_video_encoder is not None:
                    self._shared_video_encoder.request_keyframe()
            if send_host_audio is not None:
                self.send_host_audio = bool(send_host_audio)
                if self._return_audio_vol is not None:
                    self._return_audio_vol.set_property("mute", not self.send_host_audio)

    def set_return_video_channel(self, channel: str) -> None:
        """Retarget the outgoing host video source live without rebuilding WebRTC."""
        with self._lock:
            self.return_video_channel = channel or GUEST_RETURN_VIDEO_CHANNEL
            src = self._return_video_src
        if src is not None:
            try:
                src.set_property("channel", self.return_video_channel)
            except Exception:  # noqa: BLE001
                pass

    def _push_shared_vp8(self, raw: bytes, duration: int) -> None:
        with self._lock:
            if self.closed or self._shared_appsrc is None or not self.send_host_video:
                return
            src = self._shared_appsrc
        try:
            buf = Gst.Buffer.new_wrapped(raw)
            if duration and duration != Gst.CLOCK_TIME_NONE:
                buf.duration = duration
            src.emit("push-buffer", buf)
        except Exception:  # noqa: BLE001
            pass

    def _attach_shared_return_video(
        self, pipeline: Gst.Pipeline, webrtc: Gst.Element, slot: OfferMediaSlot
    ) -> bool:
        """Consume pre-encoded VP8 frames from SharedReturnVideoEncoder (zero extra encode)."""
        enc = self._shared_video_encoder
        if enc is None or slot.codec != "VP8":
            return False
        src = Gst.ElementFactory.make("appsrc", f"sh_vsrc_{slot.index}")
        valve = Gst.ElementFactory.make("valve", f"sh_vvalve_{slot.index}")
        q = Gst.ElementFactory.make("queue", f"sh_vq_{slot.index}")
        pay = Gst.ElementFactory.make("rtpvp8pay", f"sh_vp8pay_{slot.index}")
        rtp_caps = Gst.ElementFactory.make("capsfilter", f"sh_vrtpcaps_{slot.index}")
        elements = [src, valve, q, pay, rtp_caps]
        if any(el is None for el in elements):
            return False
        assert src is not None and valve is not None and q is not None
        assert pay is not None and rtp_caps is not None
        src.set_property("is-live", True)
        src.set_property("format", Gst.Format.TIME)
        src.set_property("do-timestamp", True)
        src.set_property("block", False)
        src.set_property("max-buffers", 3)
        try:
            src.set_property("leaky-type", 2)
        except Exception:  # noqa: BLE001
            pass
        src.set_property("caps", Gst.Caps.from_string(enc.caps_string))
        valve.set_property("drop", not self.send_host_video)
        q.set_property("leaky", 2)
        q.set_property("max-size-buffers", 3)
        q.set_property("max-size-bytes", 0)
        q.set_property("max-size-time", 0)
        pay.set_property("pt", slot.payload_type)
        try:
            pay.set_property("picture-id-mode", 2)
        except Exception:  # noqa: BLE001
            pass
        rtp_caps.set_property(
            "caps",
            Gst.Caps.from_string(
                f"application/x-rtp,media=video,encoding-name=VP8,"
                f"payload={slot.payload_type},clock-rate={slot.clock_rate}"
            ),
        )
        for el in elements:
            pipeline.add(el)
        if not all(u.link(d) for u, d in zip(elements, elements[1:])) or not rtp_caps.link(webrtc):
            for el in elements:
                pipeline.remove(el)
            return False
        self._shared_appsrc = src
        self._return_video_valve = valve
        # Forward browser RTCP PLI/FIR upstream GstForceKeyUnit events into the shared encoder
        # (rate-limited to 250 ms) so packet loss or initial connect recovers immediately.
        pay_src = pay.get_static_pad("src")
        if pay_src is not None:
            last_pli = [0.0]

            def _on_pli(_pad, info):
                ev = info.get_event()
                if ev is not None and ev.type == Gst.EventType.CUSTOM_UPSTREAM:
                    st = ev.get_structure()
                    if st is not None and st.get_name() == "GstForceKeyUnit":
                        now = time.monotonic()
                        if now - last_pli[0] >= 0.25:
                            last_pli[0] = now
                            enc.request_keyframe()
                return Gst.PadProbeReturn.OK

            pid = pay_src.add_probe(Gst.PadProbeType.EVENT_UPSTREAM, _on_pli)
            if pid:
                self._probes.append((pay_src, pid))
        if enc.subscribe(self.guest_id, self._push_shared_vp8):
            self._shared_video_subscribed = True
            return True
        self._shared_appsrc = None
        for el in elements:
            pipeline.remove(el)
        return False

    # ---------------------------------------------------- outgoing branches
    def _attach_return_video(
        self, pipeline: Gst.Pipeline, webrtc: Gst.Element, slot: OfferMediaSlot
    ) -> bool:
        if self._shared_video_encoder is not None and slot.codec == "VP8":
            if self._attach_shared_return_video(pipeline, webrtc, slot):
                return True
        w, h = self.return_size
        fps = self.return_fps
        src = Gst.ElementFactory.make("intervideosrc", f"ret_vsrc_{slot.index}")
        conv = Gst.ElementFactory.make("videoconvert", f"ret_vconv_{slot.index}")
        scale = Gst.ElementFactory.make("videoscale", f"ret_vscale_{slot.index}")
        rate = Gst.ElementFactory.make("videorate", f"ret_vrate_{slot.index}")
        raw_caps = Gst.ElementFactory.make("capsfilter", f"ret_vcaps_{slot.index}")
        valve = Gst.ElementFactory.make("valve", f"ret_vvalve_{slot.index}")
        q = Gst.ElementFactory.make("queue", f"ret_vq_{slot.index}")

        enc = None
        pay = None
        enc_name = slot.codec
        if slot.codec == "VP8":
            enc = Gst.ElementFactory.make("vp8enc", f"ret_vp8_{slot.index}")
            pay = Gst.ElementFactory.make("rtpvp8pay", f"ret_vp8pay_{slot.index}")
            if enc is not None:
                enc.set_property("deadline", 1)
                enc.set_property("cpu-used", 6)
                enc.set_property("target-bitrate", 1_500_000)
                enc.set_property("keyframe-max-dist", fps * 2)
                try:
                    enc.set_property("error-resilient", 1)
                except Exception:  # noqa: BLE001
                    pass
            if pay is not None:
                pay.set_property("pt", slot.payload_type)
                try:
                    pay.set_property("picture-id-mode", 2)
                except Exception:  # noqa: BLE001
                    pass
        else:
            enc = Gst.ElementFactory.make("x264enc", f"ret_x264_{slot.index}")
            h264_caps = Gst.ElementFactory.make("capsfilter", f"ret_h264caps_{slot.index}")
            pay = Gst.ElementFactory.make("rtph264pay", f"ret_h264pay_{slot.index}")
            if enc is not None:
                enc.set_property("tune", "zerolatency")
                enc.set_property("speed-preset", "ultrafast")
                enc.set_property("bitrate", 1500)
                enc.set_property("key-int-max", fps * 2)
            if h264_caps is not None:
                h264_caps.set_property(
                    "caps",
                    Gst.Caps.from_string("video/x-h264,profile=constrained-baseline"),
                )
            if pay is not None:
                pay.set_property("pt", slot.payload_type)
                pay.set_property("config-interval", 1)

        rtp_caps = Gst.ElementFactory.make("capsfilter", f"ret_vrtpcaps_{slot.index}")
        elements = (
            [src, conv, scale, rate, raw_caps, valve, q, enc, pay, rtp_caps]
            if slot.codec == "VP8"
            else [src, conv, scale, rate, raw_caps, valve, q, enc, h264_caps, pay, rtp_caps]
        )
        if any(el is None for el in elements):
            return False

        assert src is not None and scale is not None and raw_caps is not None
        assert valve is not None and q is not None and rtp_caps is not None
        src.set_property("channel", self.return_video_channel)
        src.set_property("timeout", Gst.SECOND)
        scale.set_property("add-borders", True)
        raw_caps.set_property(
            "caps",
            Gst.Caps.from_string(
                f"video/x-raw,format=I420,width={w},height={h},"
                f"pixel-aspect-ratio=1/1,framerate={fps}/1"
            ),
        )
        valve.set_property("drop", not self.send_host_video)
        q.set_property("leaky", 2)
        q.set_property("max-size-buffers", 2)
        q.set_property("max-size-bytes", 0)
        q.set_property("max-size-time", 0)
        rtp_caps.set_property(
            "caps",
            Gst.Caps.from_string(
                f"application/x-rtp,media=video,encoding-name={enc_name},"
                f"payload={slot.payload_type},clock-rate={slot.clock_rate}"
            ),
        )

        for el in elements:
            pipeline.add(el)
        for up, down in zip(elements, elements[1:]):
            if not up.link(down):
                for el in elements:
                    pipeline.remove(el)
                return False
        if not rtp_caps.link(webrtc):
            for el in elements:
                pipeline.remove(el)
            return False

        self._return_video_src = src
        self._return_video_valve = valve
        return True

    def _attach_return_audio(
        self, pipeline: Gst.Pipeline, webrtc: Gst.Element, slot: OfferMediaSlot
    ) -> bool:
        src = Gst.ElementFactory.make("interaudiosrc", f"ret_asrc_{slot.index}")
        conv = Gst.ElementFactory.make("audioconvert", f"ret_aconv_{slot.index}")
        res = Gst.ElementFactory.make("audioresample", f"ret_ares_{slot.index}")
        raw_caps = Gst.ElementFactory.make("capsfilter", f"ret_acaps_{slot.index}")
        vol = Gst.ElementFactory.make("volume", f"ret_avol_{slot.index}")
        q = Gst.ElementFactory.make("queue", f"ret_aq_{slot.index}")
        enc = Gst.ElementFactory.make("opusenc", f"ret_opus_{slot.index}")
        pay = Gst.ElementFactory.make("rtpopuspay", f"ret_opuspay_{slot.index}")
        rtp_caps = Gst.ElementFactory.make("capsfilter", f"ret_artpcaps_{slot.index}")
        elements = [src, conv, res, raw_caps, vol, q, enc, pay, rtp_caps]
        if any(el is None for el in elements):
            return False

        assert src is not None and raw_caps is not None and vol is not None
        assert q is not None and enc is not None and pay is not None and rtp_caps is not None
        src.set_property("channel", self.return_audio_channel)
        src.set_property("buffer-time", 120 * Gst.MSECOND)
        src.set_property("latency-time", 20 * Gst.MSECOND)
        channels = 2 if slot.stereo else 1
        raw_caps.set_property(
            "caps",
            Gst.Caps.from_string(f"audio/x-raw,format=S16LE,rate=48000,channels={channels}"),
        )
        vol.set_property("mute", not self.send_host_audio)
        q.set_property("leaky", 2)
        q.set_property("max-size-buffers", 4)
        q.set_property("max-size-bytes", 0)
        q.set_property("max-size-time", 0)
        enc.set_property("bitrate", 64000)
        pay.set_property("pt", slot.payload_type)
        rtp_caps.set_property(
            "caps",
            Gst.Caps.from_string(
                f"application/x-rtp,media=audio,encoding-name=OPUS,"
                f"payload={slot.payload_type},clock-rate={slot.clock_rate}"
            ),
        )

        for el in elements:
            pipeline.add(el)
        for up, down in zip(elements, elements[1:]):
            if not up.link(down):
                for el in elements:
                    pipeline.remove(el)
                return False
        if not rtp_caps.link(webrtc):
            for el in elements:
                pipeline.remove(el)
            return False

        self._return_audio_vol = vol
        return True

    # ---------------------------------------------------- incoming branches
    def _on_webrtc_pad(self, _webrtc, pad: Gst.Pad) -> None:
        if pad.get_direction() != Gst.PadDirection.SRC:
            return
        with self._lock:
            if self.closed or self.pipeline is None:
                return
            pipeline = self.pipeline
        decode = Gst.ElementFactory.make("decodebin")
        if decode is None:
            self.error = "GStreamer decodebin is not installed"
            self._emit("failed", self.error)
            return
        self._connect(decode, "autoplug-select", self._autoplug_select)
        self._connect(decode, "pad-added", self._on_decoded_pad)
        pipeline.add(decode)
        decode.sync_state_with_parent()
        sink_pad = decode.get_static_pad("sink")
        if sink_pad is None or pad.link(sink_pad) != Gst.PadLinkReturn.OK:
            decode.set_state(Gst.State.NULL)
            pipeline.remove(decode)
            self.error = "could not link incoming guest WebRTC stream"
            self._emit("failed", self.error)

    @staticmethod
    def _autoplug_select(_bin, _pad, _caps, factory) -> int:
        name = factory.get_name()
        klass = factory.get_metadata("klass") or ""
        if "Decoder" in klass and name.startswith(_GPU_DECODER_PREFIXES):
            return _AUTOPLUG_SKIP
        return 0

    def _link_fakesink(self, pipeline: Gst.Pipeline, pad: Gst.Pad) -> None:
        sink = Gst.ElementFactory.make("fakesink")
        if sink is None:
            return
        sink.set_property("sync", False)
        pipeline.add(sink)
        sink.sync_state_with_parent()
        sp = sink.get_static_pad("sink")
        if sp is not None:
            pad.link(sp)

    def _on_decoded_pad(self, _decode, pad: Gst.Pad) -> None:
        caps = pad.get_current_caps() or pad.query_caps(None)
        name = caps.get_structure(0).get_name() if caps and caps.get_size() else ""
        with self._lock:
            if self.closed or self.pipeline is None:
                return
            pipeline = self.pipeline
            route_video = name.startswith("video/") and not self._video_linked
            route_audio = name.startswith("audio/") and not self._audio_linked
            if route_video:
                self._video_linked = True
            elif route_audio:
                self._audio_linked = True
        if route_video:
            self._link_incoming_video(pipeline, pad)
        elif route_audio:
            self._link_incoming_audio(pipeline, pad)
        else:
            self._link_fakesink(pipeline, pad)

    def _link_incoming_video(self, pipeline: Gst.Pipeline, pad: Gst.Pad) -> None:
        w, h = self.receive_size
        factories = ("queue", "videoconvert", "videoscale", "capsfilter", "valve", "intervideosink")
        elements = [Gst.ElementFactory.make(f) for f in factories]
        if any(el is None for el in elements):
            with self._lock:
                self._video_linked = False
            self._link_fakesink(pipeline, pad)
            return
        q, _conv, scale, cf, valve, sink = elements
        assert q is not None and scale is not None and cf is not None and valve is not None and sink is not None
        q.set_property("leaky", 2)
        q.set_property("max-size-buffers", 2)
        q.set_property("max-size-bytes", 0)
        q.set_property("max-size-time", 0)
        scale.set_property("add-borders", True)
        cf.set_property(
            "caps",
            Gst.Caps.from_string(
                f"video/x-raw,format=I420,width={w},height={h},pixel-aspect-ratio=1/1"
            ),
        )
        valve.set_property("drop", self.host_video_muted)
        sink.set_property("channel", self.channel)
        sink.set_property("sync", False)
        for el in elements:
            pipeline.add(el)
        linked = all(u.link(d) for u, d in zip(elements, elements[1:]))
        probe_entry = None
        if linked:
            for el in elements:
                el.sync_state_with_parent()
            sp = sink.get_static_pad("sink")
            if sp is not None:
                pid = sp.add_probe(Gst.PadProbeType.BUFFER, self._on_video_frame)
                with self._lock:
                    if self.closed:
                        sp.remove_probe(pid)
                        return
                    probe_entry = (sp, pid)
                    self._probes.append(probe_entry)
            qs = q.get_static_pad("sink")
            if qs is None or pad.link(qs) != Gst.PadLinkReturn.OK:
                linked = False
        if linked:
            with self._lock:
                self._in_video_valve = valve
            return
        if probe_entry is not None:
            with self._lock:
                if probe_entry in self._probes:
                    self._probes.remove(probe_entry)
            try:
                probe_entry[0].remove_probe(probe_entry[1])
            except Exception:  # noqa: BLE001
                pass
        for el in elements:
            el.set_state(Gst.State.NULL)
            pipeline.remove(el)
        with self._lock:
            self._video_linked = False
        self._link_fakesink(pipeline, pad)

    def _link_incoming_audio(self, pipeline: Gst.Pipeline, pad: Gst.Pad) -> None:
        # Tee decoded guest audio after the host mute volume so AnyCamEngine
        # (studio mixer) and MixMinusAudioHub (N-1 panel audio) each get an
        # exclusive interaudiosink channel with 100% of samples (zero stealing).
        factories = ("queue", "audioconvert", "audioresample", "capsfilter", "volume", "tee")
        elements = [Gst.ElementFactory.make(f) for f in factories]
        q_main = Gst.ElementFactory.make("queue")
        sink_main = Gst.ElementFactory.make("interaudiosink")
        q_panel = Gst.ElementFactory.make("queue")
        sink_panel = Gst.ElementFactory.make("interaudiosink")
        all_els = [*elements, q_main, sink_main, q_panel, sink_panel]
        if any(el is None for el in all_els):
            with self._lock:
                self._audio_linked = False
            self._link_fakesink(pipeline, pad)
            return
        q, _conv, _res, cf, vol, tee = elements
        assert q is not None and cf is not None and vol is not None and tee is not None
        assert q_main is not None and sink_main is not None and q_panel is not None and sink_panel is not None
        for bq in (q, q_main, q_panel):
            bq.set_property("leaky", 2)
            bq.set_property("max-size-buffers", 4)
            bq.set_property("max-size-bytes", 0)
            bq.set_property("max-size-time", 0)
        cf.set_property(
            "caps",
            Gst.Caps.from_string("audio/x-raw,format=F32LE,rate=48000,channels=2"),
        )
        vol.set_property("mute", self.host_audio_muted)
        tee.set_property("allow-not-linked", True)
        sink_main.set_property("channel", self.audio_channel)
        sink_main.set_property("sync", False)
        sink_panel.set_property("channel", self.panel_audio_channel)
        sink_panel.set_property("sync", False)
        for el in all_els:
            pipeline.add(el)
        linked = (
            all(u.link(d) for u, d in zip(elements, elements[1:]))
            and q_main.link(sink_main)
            and q_panel.link(sink_panel)
            and tee.link(q_main)
            and tee.link(q_panel)
        )
        probe_entry = None
        if linked:
            for el in all_els:
                el.sync_state_with_parent()
            sp = sink_main.get_static_pad("sink")
            if sp is not None:
                pid = sp.add_probe(Gst.PadProbeType.BUFFER, self._on_audio_buffer)
                with self._lock:
                    if self.closed:
                        sp.remove_probe(pid)
                        return
                    probe_entry = (sp, pid)
                    self._probes.append(probe_entry)
            qs = q.get_static_pad("sink")
            if qs is None or pad.link(qs) != Gst.PadLinkReturn.OK:
                linked = False
        if linked:
            with self._lock:
                self._in_audio_vol = vol
            return
        if probe_entry is not None:
            with self._lock:
                if probe_entry in self._probes:
                    self._probes.remove(probe_entry)
            try:
                probe_entry[0].remove_probe(probe_entry[1])
            except Exception:  # noqa: BLE001
                pass
        for el in all_els:
            el.set_state(Gst.State.NULL)
            pipeline.remove(el)
        with self._lock:
            self._audio_linked = False
        self._link_fakesink(pipeline, pad)

    # ------------------------------------------------------------ callbacks
    def _encode_i420_preview(self, raw: bytes, w: int, h: int) -> None:
        try:
            import io

            import numpy as np
            from PIL import Image

            y_end = w * h
            uv_w, uv_h = w // 2, h // 2
            uv_size = uv_w * uv_h
            if len(raw) < y_end + 2 * uv_size:
                return
            y = np.frombuffer(raw, dtype=np.uint8, count=y_end).reshape((h, w))
            u = np.frombuffer(raw, dtype=np.uint8, offset=y_end, count=uv_size).reshape((uv_h, uv_w))
            v = np.frombuffer(raw, dtype=np.uint8, offset=y_end + uv_size, count=uv_size).reshape((uv_h, uv_w))
            # Downsample Y by 2x to match chroma plane directly (fast 640x360 -> 192x108 thumbnail!)
            y2 = y[::2, ::2].astype(np.float32)
            u2 = u.astype(np.float32) - 128.0
            v2 = v.astype(np.float32) - 128.0
            r = np.clip(y2 + 1.402 * v2, 0, 255).astype(np.uint8)
            g = np.clip(y2 - 0.344136 * u2 - 0.714136 * v2, 0, 255).astype(np.uint8)
            b = np.clip(y2 + 1.772 * u2, 0, 255).astype(np.uint8)
            rgb = np.stack([r, g, b], axis=-1)
            img = Image.fromarray(rgb, mode="RGB").resize((192, 108), Image.Resampling.BILINEAR)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=68)
            cb = self.on_preview
            if cb is not None and not self.closed:
                cb(out.getvalue())
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._preview_busy = False

    def _on_video_frame(self, pad, info):
        self.frames += 1
        now = time.monotonic()
        self.last_frame = now
        if self.frames == 1:
            self._emit("streaming", "")
        if (self.on_preview is not None
                and not self._preview_busy
                and (now - self._last_preview_at) >= 2.5):
            buf = info.get_buffer()
            if buf is not None:
                ok, map_info = buf.map(Gst.MapFlags.READ)
                if ok:
                    raw = bytes(map_info.data)
                    buf.unmap(map_info)
                    w, h = self.receive_size
                    self._last_preview_at = now
                    self._preview_busy = True
                    threading.Thread(
                        target=self._encode_i420_preview,
                        args=(raw, w, h),
                        name=f"anycam-guest-thumb-{self.guest_id}",
                        daemon=True,
                    ).start()
        return Gst.PadProbeReturn.OK

    def _on_audio_buffer(self, _pad, _info):
        self.audio_buffers += 1
        return Gst.PadProbeReturn.OK

    def _on_local_ice(self, _webrtc, mline_index: int, candidate: str) -> None:
        with self._lock:
            closed = self.closed
        if closed or not candidate:
            return
        self.local_candidates += 1
        if " typ relay" in candidate:
            self.has_relay_candidate = True
        elif " typ srflx" in candidate:
            self.has_srflx_candidate = True
        cb = self.on_ice_candidate
        if cb is not None:
            try:
                cb(int(mline_index), str(candidate))
            except Exception as exc:  # noqa: BLE001
                print(f"[guest] ICE callback failed: {exc}", file=sys.stderr, flush=True)

    def _on_connection_state(self, webrtc, _pspec) -> None:
        state = webrtc.get_property("connection-state")
        if state == GstWebRTC.WebRTCPeerConnectionState.CONNECTED:
            self.ice_state = "connected"
            if self._shared_video_encoder is not None and self._shared_video_subscribed:
                self._shared_video_encoder.request_keyframe()
            self._emit("connected", "")
        elif state == GstWebRTC.WebRTCPeerConnectionState.DISCONNECTED:
            self.ice_state = "disconnected"
            self._emit("reconnecting", "")
        elif state == GstWebRTC.WebRTCPeerConnectionState.FAILED:
            self.ice_state = "failed"
            self.error = self.error or "WebRTC peer connection failed"
            self._emit("failed", self.error)
        elif state == GstWebRTC.WebRTCPeerConnectionState.CLOSED:
            self.ice_state = "closed"
            self._emit("disconnected", "")

    def _on_ice_state(self, webrtc, _pspec) -> None:
        state = webrtc.get_property("ice-connection-state")
        if state == GstWebRTC.WebRTCICEConnectionState.CONNECTED:
            self.ice_state = "connected"
        elif state == GstWebRTC.WebRTCICEConnectionState.COMPLETED:
            self.ice_state = "completed"
        elif state == GstWebRTC.WebRTCICEConnectionState.CHECKING:
            self.ice_state = "checking"
        elif state == GstWebRTC.WebRTCICEConnectionState.DISCONNECTED:
            self.ice_state = "disconnected"
            self._emit("reconnecting", "")
        elif state == GstWebRTC.WebRTCICEConnectionState.FAILED:
            self.ice_state = "failed"
            self.error = self.error or "ICE connectivity failed (configure TURN if behind strict NAT)"
            self._emit("failed", self.error)

    def _on_bus(self, _bus, message):
        if message.type == Gst.MessageType.ERROR:
            err, debug = message.parse_error()
            self.error = f"{err.message} ({debug})"
            print(f"[guest] {self.guest_id}: {self.error}", file=sys.stderr, flush=True)
            self._emit("failed", err.message)
        return Gst.BusSyncReply.DROP

    # ------------------------------------------------------------ utilities
    @staticmethod
    def _call(webrtc: Gst.Element, signal: str, argument, timeout: float,
              field: str | None = None):
        done = threading.Event()
        promise = Gst.Promise.new_with_change_func(lambda *_args: done.set())
        webrtc.emit(signal, argument, promise)
        if not done.wait(timeout):
            promise.interrupt()
            raise TimeoutError(f"webrtcbin timed out on {signal}")
        if promise.wait() != Gst.PromiseResult.REPLIED:
            raise RuntimeError(f"{signal} did not produce a reply")
        reply = promise.get_reply()
        if reply is not None and reply.has_field("error"):
            err = reply.get_value("error")
            raise RuntimeError(f"{signal} failed: {getattr(err, 'message', err)}")
        if field is None:
            return None
        if reply is None or not reply.has_field(field):
            raise RuntimeError(f"{signal} returned no {field}")
        value = reply.get_value(field)
        if hasattr(value, "copy"):
            value = value.copy()
        del reply
        promise = None  # noqa: F841
        return value

    def _connect(self, obj: Gst.Object, signal: str, handler) -> None:
        hid = obj.connect(signal, handler)
        with self._lock:
            if self.closed:
                disconnect = True
            else:
                self._handlers.append((obj, hid))
                disconnect = False
        if disconnect:
            try:
                obj.disconnect(hid)
            except Exception:  # noqa: BLE001
                pass

    def _emit(self, event: str, detail: str = "") -> None:
        with self._lock:
            closed = self.closed
        if self.on_event is not None and not closed:
            try:
                self.on_event(event, detail)
            except Exception as exc:  # noqa: BLE001
                print(f"[guest] event handler failed: {exc}", file=sys.stderr, flush=True)

    def stop(self) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            pipeline, self.pipeline = self.pipeline, None
            self.webrtc = None
            self._return_video_src = None
            self._return_video_valve = None
            self._return_audio_vol = None
            self._in_video_valve = None
            self._in_audio_vol = None
            self._shared_appsrc = None
            shared_enc = self._shared_video_encoder if self._shared_video_subscribed else None
            self._shared_video_subscribed = False
            handlers = list(self._handlers)
            self._handlers.clear()
            probes = list(self._probes)
            self._probes.clear()
        if shared_enc is not None:
            try:
                shared_enc.unsubscribe(self.guest_id, callback=self._push_shared_vp8)
            except TypeError:
                try:
                    shared_enc.unsubscribe(self.guest_id)
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
        for pad, pid in probes:
            try:
                pad.remove_probe(pid)
            except Exception:  # noqa: BLE001
                pass
        for obj, hid in handlers:
            try:
                obj.disconnect(hid)
            except Exception:  # noqa: BLE001
                pass
        if pipeline is not None:
            bus = pipeline.get_bus()
            if bus is not None:
                bus.set_sync_handler(None)
            pipeline.set_state(Gst.State.NULL)


__all__ = [
    "GuestPeer",
    "OfferMediaSlot",
    "ReturnAudioFanout",
    "parse_offer_media",
    "prepare_guest_offer",
]
