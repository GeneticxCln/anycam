"""Bidirectional GStreamer webrtcbin tests for Remote Guests."""

from __future__ import annotations

import threading
import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gst", "1.0")
gi.require_version("GstSdp", "1.0")
gi.require_version("GstWebRTC", "1.0")
from gi.repository import Gst, GstSdp, GstWebRTC  # noqa: E402

from anycam.guests.webrtc import GuestPeer, parse_offer_media, prepare_guest_offer  # noqa: E402

Gst.init(None)


def _promise_call(wb, sig, arg, field=None, timeout=8.0):
    done = threading.Event()
    p = Gst.Promise.new_with_change_func(lambda *_: done.set())
    wb.emit(sig, arg, p)
    assert done.wait(timeout), f"timeout waiting for {sig}"
    assert p.wait() == Gst.PromiseResult.REPLIED
    reply = p.get_reply()
    if field is None:
        return None
    val = reply.get_value(field)
    return val.copy() if hasattr(val, "copy") else val


def test_parse_offer_media_handles_video_and_audio_orders():
    sdp_text = (
        "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
        "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=sendrecv\r\na=rtpmap:111 opus/48000/2\r\n"
        "m=video 9 UDP/TLS/RTP/SAVPF 98 96\r\na=sendrecv\r\n"
        "a=extmap:4 urn:3gpp:video-orientation\r\n"
        "a=rtpmap:98 H264/90000\r\na=rtpmap:96 VP8/90000\r\n"
    )
    cleaned = prepare_guest_offer(sdp_text)
    assert "urn:3gpp:video-orientation" not in cleaned
    slots = parse_offer_media(cleaned)
    assert len(slots) == 2
    assert slots[0].kind == "audio" and slots[0].codec == "OPUS" and slots[0].payload_type == 111
    assert slots[1].kind == "video" and slots[1].codec == "VP8" and slots[1].payload_type == 96


def test_guest_peer_bidirectional_video_and_audio_flow():
    if Gst.ElementFactory.find("webrtcbin") is None:
        pytest.skip("webrtcbin unavailable")

    ret_v_ch = "test-guest-ret-v-1"
    ret_a_ch = "test-guest-ret-a-1"

    # Producer simulating AnyCam host's return video + mix-minus audio
    host_prod = Gst.parse_launch(
        f"videotestsrc is-live=true pattern=smpte ! "
        f"video/x-raw,format=I420,width=320,height=180,framerate=15/1 ! "
        f"intervideosink channel={ret_v_ch} sync=false "
        f"audiotestsrc is-live=true wave=sine ! "
        f"audio/x-raw,format=F32LE,rate=48000,channels=2 ! "
        f"interaudiosink channel={ret_a_ch} sync=false"
    )

    # Simulated guest browser webrtcbin sending video + audio and receiving host video + audio
    browser = Gst.parse_launch(
        "webrtcbin name=wb bundle-policy=max-bundle "
        "videotestsrc is-live=true pattern=ball ! "
        "video/x-raw,width=320,height=180,framerate=15/1 ! "
        "vp8enc deadline=1 ! rtpvp8pay pt=96 ! "
        "application/x-rtp,media=video,encoding-name=VP8,payload=96,clock-rate=90000 ! wb. "
        "audiotestsrc is-live=true wave=ticks ! audioconvert ! audioresample ! "
        "opusenc ! rtpopuspay pt=111 ! "
        "application/x-rtp,media=audio,encoding-name=OPUS,payload=111,clock-rate=48000 ! wb."
    )
    wb_browser = browser.get_by_name("wb")
    browser_rx_video: list[int] = []
    browser_rx_audio: list[int] = []

    def on_browser_pad(_wb, pad):
        if pad.get_direction() != Gst.PadDirection.SRC:
            return
        caps = pad.get_current_caps() or pad.query_caps(None)
        media = caps.get_structure(0).get_string("media") if caps and caps.get_size() else ""
        sink = Gst.ElementFactory.make("fakesink")
        sink.set_property("sync", False)
        browser.add(sink)
        sink.sync_state_with_parent()
        pad.link(sink.get_static_pad("sink"))
        bucket = browser_rx_video if media == "video" else browser_rx_audio
        sink.get_static_pad("sink").add_probe(
            Gst.PadProbeType.BUFFER,
            lambda *_a, b=bucket: (b.append(1), Gst.PadProbeReturn.OK)[1],
        )

    wb_browser.connect("pad-added", on_browser_pad)

    peer_events: list[tuple[str, str]] = []
    peer = GuestPeer(
        "guest_e2e_1",
        return_video_channel=ret_v_ch,
        return_audio_channel=ret_a_ch,
        return_size=(320, 180),
        return_fps=15,
        receive_size=(320, 180),
        on_ice_candidate=lambda mline, cand: wb_browser.emit("add-ice-candidate", mline, cand),
        on_event=lambda ev, detail: peer_events.append((ev, detail)),
    )
    wb_browser.connect("on-ice-candidate", lambda _w, m, c: peer.add_ice_candidate(m, c))

    try:
        host_prod.set_state(Gst.State.PLAYING)
        browser.set_state(Gst.State.PLAYING)

        offer = _promise_call(wb_browser, "create-offer", None, "offer")
        _promise_call(wb_browser, "set-local-description", offer)
        answer_sdp = peer.answer(offer.sdp.as_text())
        assert answer_sdp.count("a=sendrecv") == 2

        res, ans_msg = GstSdp.SDPMessage.new_from_text(answer_sdp)
        assert res == GstSdp.SDPResult.OK
        ans_desc = GstWebRTC.WebRTCSessionDescription.new(
            GstWebRTC.WebRTCSDPType.ANSWER, ans_msg)
        _promise_call(wb_browser, "set-remote-description", ans_desc)

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if (peer.frames >= 3 and peer.audio_buffers >= 3
                    and len(browser_rx_video) >= 3 and len(browser_rx_audio) >= 3):
                break
            time.sleep(0.05)

        assert peer.frames >= 3, f"host did not receive guest video (frames={peer.frames})"
        assert peer.audio_buffers >= 3, f"host did not receive guest audio (bufs={peer.audio_buffers})"
        assert len(browser_rx_video) >= 3, f"guest did not receive host video ({len(browser_rx_video)})"
        assert len(browser_rx_audio) >= 3, f"guest did not receive host audio ({len(browser_rx_audio)})"

        # Independent mute / video controls apply live without breaking pipeline
        peer.apply_controls(
            host_video_muted=True,
            host_audio_muted=True,
            send_host_video=False,
            send_host_audio=False,
        )
        assert peer.host_video_muted is True
        assert peer.host_audio_muted is True
        assert peer.send_host_video is False
        assert peer.send_host_audio is False
        peer.apply_controls(
            host_video_muted=False,
            host_audio_muted=False,
            send_host_video=True,
            send_host_audio=True,
        )
        # Live return channel retarget works without rebuild
        peer.set_return_video_channel("test-guest-ret-v-2")
        assert peer.return_video_channel == "test-guest-ret-v-2"
    finally:
        peer.stop()
        browser.set_state(Gst.State.NULL)
        host_prod.set_state(Gst.State.NULL)
        assert peer.closed is True


def test_guest_integrates_as_native_anycam_layer_with_host_return_video():
    """Guest joins and leaves a running AnyCamEngine with zero canvas rebuild."""
    if Gst.ElementFactory.find("webrtcbin") is None:
        pytest.skip("webrtcbin unavailable")
    from anycam import model
    from anycam.engine.controller import AnyCamEngine
    from anycam.engine.source_pool import SourcePool

    proj = model.Project()
    proj.output.canvas_w = 320
    proj.output.canvas_h = 180
    proj.output.fps = 15
    proj.output.canvas_backend = "cpu"
    proj.output.vcam_enabled = False
    proj.audio.mic_enabled = False
    host_layer = model.Layer("host_cam", "test", "Host", source="smpte", box=(0.0, 0.0, 1.0, 1.0), z=1)
    scene = model.Scene("s_guest", "Studio", [host_layer])
    proj.scenes = [scene]
    proj.active_scene = scene.id

    pool = SourcePool()
    engine = AnyCamEngine(proj, scene=scene, pool=pool, vcam=False, preview=True, audio=True)

    # Browser with AUDIO first, VIDEO second (verifies Chrome-style m-line order too!)
    browser = Gst.parse_launch(
        "webrtcbin name=wb bundle-policy=max-bundle "
        "audiotestsrc is-live=true wave=ticks ! audioconvert ! audioresample ! "
        "opusenc ! rtpopuspay pt=111 ! "
        "application/x-rtp,media=audio,encoding-name=OPUS,payload=111,clock-rate=48000 ! wb. "
        "videotestsrc is-live=true pattern=ball ! "
        "video/x-raw,width=320,height=180,framerate=15/1 ! "
        "vp8enc deadline=1 ! rtpvp8pay pt=96 ! "
        "application/x-rtp,media=video,encoding-name=VP8,payload=96,clock-rate=90000 ! wb."
    )
    wb_browser = browser.get_by_name("wb")
    browser_rx_video: list[int] = []

    def on_browser_pad(_wb, pad):
        if pad.get_direction() != Gst.PadDirection.SRC:
            return
        caps = pad.get_current_caps() or pad.query_caps(None)
        media = caps.get_structure(0).get_string("media") if caps and caps.get_size() else ""
        sink = Gst.ElementFactory.make("fakesink")
        sink.set_property("sync", False)
        browser.add(sink)
        sink.sync_state_with_parent()
        pad.link(sink.get_static_pad("sink"))
        if media == "video":
            sink.get_static_pad("sink").add_probe(
                Gst.PadProbeType.BUFFER,
                lambda *_a: (browser_rx_video.append(1), Gst.PadProbeReturn.OK)[1],
            )

    wb_browser.connect("pad-added", on_browser_pad)
    peer = None
    try:
        engine.start()
        assert engine.pipeline is not None
        # Wait for host canvas to produce frames
        t0 = time.monotonic()
        while time.monotonic() - t0 < 5.0 and engine._frame_count < 3:
            engine.pump(30)
            time.sleep(0.05)
        assert engine._frame_count >= 3
        initial_pipeline = engine.pipeline

        # Attach host return video without rebuilding canvas
        ret_ch = engine.ensure_guest_return_video("canvas")
        assert engine.pipeline is initial_pipeline

        # Connect WebRTC guest
        guest_id = "guest_studio_1"
        peer = GuestPeer(
            guest_id,
            return_video_channel=ret_ch,
            return_size=(320, 180),
            return_fps=15,
            receive_size=(320, 180),
            on_ice_candidate=lambda mline, cand: wb_browser.emit("add-ice-candidate", mline, cand),
        )
        wb_browser.connect("on-ice-candidate", lambda _w, m, c: peer.add_ice_candidate(m, c))
        browser.set_state(Gst.State.PLAYING)

        offer = _promise_call(wb_browser, "create-offer", None, "offer")
        _promise_call(wb_browser, "set-local-description", offer)
        answer_sdp = peer.answer(offer.sdp.as_text())
        res, ans_msg = GstSdp.SDPMessage.new_from_text(answer_sdp)
        assert res == GstSdp.SDPResult.OK
        _promise_call(
            wb_browser, "set-remote-description",
            GstWebRTC.WebRTCSessionDescription.new(GstWebRTC.WebRTCSDPType.ANSWER, ans_msg),
        )

        # Add guest as a native AnyCam layer LIVE (zero rebuild!)
        guest_layer = model.Layer(
            "layer_guest_1", "guest", "Alice (Guest)", source=guest_id,
            box=(0.5, 0.0, 0.5, 0.5), crop=(0.05, 0.0, 0.05, 0.0), z=5,
        )
        scene.add_layer(guest_layer)
        assert engine.add_layer(guest_layer) is True
        assert engine.pipeline is initial_pipeline
        assert guest_layer.id in engine._layer_pads
        assert guest_layer.id in engine._layer_audio

        # Verify independent position/crop/visibility/volume/effects on guest layer
        engine.set_layer_box(guest_layer.id, (0.25, 0.25, 0.5, 0.5))
        assert guest_layer.box == (0.25, 0.25, 0.5, 0.5)
        assert engine.set_layer_crop(guest_layer.id) is True
        assert engine.set_layer_volume(guest_layer.id, 0.75, True) is True
        assert engine.set_layer_volume(guest_layer.id, 1.0, False) is True
        engine.set_layer_visible(guest_layer.id, False)
        assert guest_layer.visible is False
        engine.set_layer_visible(guest_layer.id, True)
        assert guest_layer.visible is True

        # Wait for two-way live frames (host -> guest AND guest -> host -> canvas!)
        deadline = time.monotonic() + 8.0
        frames_before = engine._frame_count
        while time.monotonic() < deadline:
            engine.pump(30)
            if peer.frames >= 3 and len(browser_rx_video) >= 3 and engine._frame_count > frames_before + 3:
                break
            time.sleep(0.05)
        assert peer.frames >= 3
        assert len(browser_rx_video) >= 3
        assert engine._frame_count > frames_before + 3
        assert engine.report.error == ""

        # Clean removal of guest keeps host canvas running with zero restart!
        engine.detach_layer(guest_layer.id, pin=False)
        peer.stop()
        peer = None
        engine.drop_guest_return_video()
        engine.drop_guest_return_audio()
        frames_after_drop = engine._frame_count
        t1 = time.monotonic()
        while time.monotonic() - t1 < 3.0 and engine._frame_count <= frames_after_drop + 2:
            engine.pump(30)
            time.sleep(0.05)
        assert engine._frame_count > frames_after_drop + 2
        assert engine.pipeline is initial_pipeline
        assert engine.report.error == ""
    finally:
        if peer is not None:
            peer.stop()
        browser.set_state(Gst.State.NULL)
        engine.stop()
        pool.stop()


def test_return_audio_fanout_delivers_full_audio_to_multiple_concurrent_guests():
    """2+ concurrent guests must each receive 100% continuous mix-minus audio (no stealing)."""
    import numpy as np

    from anycam.guests.webrtc import ReturnAudioFanout

    src_ch = "test-mg-fanout-src"
    prod = Gst.parse_launch(
        f"audiotestsrc is-live=true wave=sine volume=0.8 ! "
        f"audio/x-raw,format=F32LE,rate=48000,channels=2 ! "
        f"interaudiosink channel={src_ch} sync=false"
    )
    fanout = ReturnAudioFanout(src_ch)
    consumers = []
    nonzero = [0, 0, 0]
    try:
        prod.set_state(Gst.State.PLAYING)
        channels = [fanout.add_guest(f"guest_{i}") for i in range(3)]
        for i, ch in enumerate(channels):
            c = Gst.parse_launch(f"interaudiosrc channel={ch} ! fakesink name=s sync=false")

            def _probe(_pad, info, idx=i):
                buf = info.get_buffer()
                ok, m = buf.map(Gst.MapFlags.READ)
                if ok:
                    arr = np.frombuffer(m.data, dtype=np.float32)
                    if float(np.max(np.abs(arr))) > 0.05:
                        nonzero[idx] += 1
                    buf.unmap(m)
                return Gst.PadProbeReturn.OK

            c.get_by_name("s").get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, _probe)
            c.set_state(Gst.State.PLAYING)
            consumers.append(c)

        time.sleep(0.8)
        assert all(n >= 20 for n in nonzero), f"audio stolen/starved across guests: {nonzero}"

        # Removing guest 1 leaves guests 0 and 2 running cleanly
        consumers[1].set_state(Gst.State.NULL)
        fanout.remove_guest("guest_1")
        before = (nonzero[0], nonzero[2])
        time.sleep(0.4)
        assert nonzero[0] > before[0] + 5 and nonzero[2] > before[1] + 5
    finally:
        for c in consumers:
            c.set_state(Gst.State.NULL)
        fanout.stop()
        prod.set_state(Gst.State.NULL)


def test_mix_minus_audio_hub_n_minus_1_zero_self_echo():
    """Guest B hears Guest A loudly, while Guest A receives strict silence (zero self-echo)."""
    import numpy as np

    from anycam.guests import guest_panel_audio_channel
    from anycam.guests.media_hub import MixMinusAudioHub

    host_ch = "test-mm-host-sil"
    g_a_panel = guest_panel_audio_channel("panel_a")
    g_b_panel = guest_panel_audio_channel("panel_b")

    # Host is silent; Guest A speaks loud 440 Hz tone; Guest B is silent.
    prods = Gst.parse_launch(
        f"audiotestsrc is-live=true wave=silence ! audio/x-raw,format=F32LE,rate=48000,channels=2 ! interaudiosink channel={host_ch} sync=false "
        f"audiotestsrc is-live=true wave=sine freq=440 volume=0.8 ! audio/x-raw,format=F32LE,rate=48000,channels=2 ! interaudiosink channel={g_a_panel} sync=false "
        f"audiotestsrc is-live=true wave=silence ! audio/x-raw,format=F32LE,rate=48000,channels=2 ! interaudiosink channel={g_b_panel} sync=false"
    )
    hub = MixMinusAudioHub(host_ch, panel_audio=True)
    peaks = {"a": 0.0, "b": 0.0}
    consumers = []
    try:
        prods.set_state(Gst.State.PLAYING)
        ch_a = hub.add_guest("panel_a", g_a_panel)
        ch_b = hub.add_guest("panel_b", g_b_panel)

        for key, ch in (("a", ch_a), ("b", ch_b)):
            c = Gst.parse_launch(f"interaudiosrc channel={ch} ! fakesink name=s sync=false")

            def _probe(_pad, info, k=key):
                buf = info.get_buffer()
                ok, m = buf.map(Gst.MapFlags.READ)
                if ok:
                    arr = np.frombuffer(m.data, dtype=np.float32)
                    p = float(np.max(np.abs(arr))) if arr.size else 0.0
                    if p > peaks[k]:
                        peaks[k] = p
                    buf.unmap(m)
                return Gst.PadProbeReturn.OK

            c.get_by_name("s").get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, _probe)
            c.set_state(Gst.State.PLAYING)
            consumers.append(c)

        time.sleep(0.9)
        assert peaks["b"] > 0.15, f"Guest B did not hear Guest A in N-1 panel mix (peak={peaks['b']})"
        assert peaks["a"] < 0.005, f"Guest A heard their own echo! (peak={peaks['a']})"

        # Turning off panel_audio live stops Guest A -> Guest B cross-feed
        hub.set_panel_audio(False)
        time.sleep(0.3)
        peaks["b"] = 0.0
        time.sleep(0.5)
        assert peaks["b"] < 0.005, f"Panel audio still leaking after disable (peak={peaks['b']})"
    finally:
        for c in consumers:
            c.set_state(Gst.State.NULL)
        hub.stop()
        prods.set_state(Gst.State.NULL)


def test_shared_return_video_encoder_and_live_jpeg_preview():
    """One SharedReturnVideoEncoder feeds 2 GuestPeers simultaneously + live JPEG previews emit."""
    if Gst.ElementFactory.find("webrtcbin") is None:
        pytest.skip("webrtcbin unavailable")
    from anycam.guests.media_hub import SharedReturnVideoEncoder

    ret_ch = "test-shared-enc-host"
    host_prod = Gst.parse_launch(
        f"videotestsrc is-live=true pattern=smpte ! "
        f"video/x-raw,format=I420,width=320,height=180,framerate=15/1 ! "
        f"intervideosink channel={ret_ch} sync=false"
    )
    shared_enc = SharedReturnVideoEncoder(ret_ch, size=(320, 180), fps=15)
    browsers = []
    peers = []
    rx_video = [0, 0]
    previews: list[bytes] = []
    try:
        host_prod.set_state(Gst.State.PLAYING)
        for i in range(2):
            b = Gst.parse_launch(
                "webrtcbin name=wb bundle-policy=max-bundle "
                "videotestsrc is-live=true pattern=ball ! "
                "video/x-raw,width=320,height=180,framerate=15/1 ! "
                "vp8enc deadline=1 ! rtpvp8pay pt=96 ! "
                "application/x-rtp,media=video,encoding-name=VP8,payload=96,clock-rate=90000 ! wb."
            )
            wb = b.get_by_name("wb")

            def _on_pad(_wb, pad, pipe=b, idx=i):
                if pad.get_direction() != Gst.PadDirection.SRC:
                    return
                sink = Gst.ElementFactory.make("fakesink")
                sink.set_property("sync", False)
                pipe.add(sink)
                sink.sync_state_with_parent()
                pad.link(sink.get_static_pad("sink"))
                sink.get_static_pad("sink").add_probe(
                    Gst.PadProbeType.BUFFER,
                    lambda *_a, k=idx: (rx_video.__setitem__(k, rx_video[k] + 1), Gst.PadProbeReturn.OK)[1],
                )

            wb.connect("pad-added", _on_pad)
            p = GuestPeer(
                f"sh_guest_{i}",
                return_video_channel=ret_ch,
                return_size=(320, 180),
                return_fps=15,
                receive_size=(320, 180),
                shared_video_encoder=shared_enc,
                on_ice_candidate=lambda m, c, w=wb: w.emit("add-ice-candidate", m, c),
                on_preview=lambda jpg: previews.append(jpg),
            )
            wb.connect("on-ice-candidate", lambda _w, m, c, peer=p: peer.add_ice_candidate(m, c))
            b.set_state(Gst.State.PLAYING)
            offer = _promise_call(wb, "create-offer", None, "offer")
            _promise_call(wb, "set-local-description", offer)
            ans_sdp = p.answer(offer.sdp.as_text())
            res, ans_msg = GstSdp.SDPMessage.new_from_text(ans_sdp)
            assert res == GstSdp.SDPResult.OK
            _promise_call(
                wb, "set-remote-description",
                GstWebRTC.WebRTCSessionDescription.new(GstWebRTC.WebRTCSDPType.ANSWER, ans_msg),
            )
            browsers.append(b)
            peers.append(p)

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if (rx_video[0] >= 3 and rx_video[1] >= 3
                    and peers[0].frames >= 2 and peers[1].frames >= 2 and len(previews) >= 1):
                break
            time.sleep(0.05)

        assert shared_enc.encoded_frames >= 3
        assert rx_video[0] >= 3 and rx_video[1] >= 3, f"shared encoder did not feed both guests: {rx_video}"
        assert peers[0].frames >= 2 and peers[1].frames >= 2
        assert previews and previews[0].startswith(b"\xff\xd8"), "live JPEG preview thumbnail was not emitted"
    finally:
        for p in peers:
            p.stop()
        for b in browsers:
            b.set_state(Gst.State.NULL)
        shared_enc.stop()
        host_prod.set_state(Gst.State.NULL)
