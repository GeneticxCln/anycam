"""The compositor graph, its frame counter and the preview branches."""
from __future__ import annotations

import sys
import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst  # noqa: E402

from .. import geometry  # noqa: E402
from ..model import Effects, Layer  # noqa: E402
from ..sources import (SourceChain, apply_effects, background_chain,  # noqa: E402
                         caps_filter, caps_string, gl_rack_elements,
                         make)
from ..engine.encoders import (ENCODER_FACTORIES, ENCODER_PARSERS, ENCODER_BITRATES, ENCODER_LABELS, encoder_bitrate, nvenc_available, _probe_nvenc, _va_encodes, va_factory, va_present, EncoderPlan, _requested_codec, _wants_va, encoder_plan, recording_codec, EncodedFeed, force_keyframe)  # noqa: E402,F401
from ..engine.report import (EngineReport)  # noqa: E402,F401
from ..engine.audio_helpers import (MIC_DENOISE_LEVELS, mic_dsp_wanted, describe_mic_dsp, mic_dsp_elements)  # noqa: E402,F401
from ..engine.canvas_helpers import (GL_MIXER_LATENCY_NS, canvas_requested, gl_canvas_problem, _empty_drawing)  # noqa: E402,F401

Gst.init(None)


class CanvasMixin:
    """The compositor graph, its frame counter and the preview branches."""

    # The largest preview frame.  Every frame is copied once into Python
    # (PyGObject maps a buffer into new ``bytes``), so its size is paid per
    # frame on the GUI thread; above this the widget upscales it on paint,
    # which costs less than the bigger copy.
    PREVIEW_MAX = (960, 540)

    # ------------------------------------------------------------------ build
    def _link_to_mixer(self, chain: SourceChain, pad: Gst.Pad, layer: Layer | None = None):
        """Link a chain's output into a mixer pad, uploading it for the GPU canvas.

        The upload elements join the chain, so state sync, disposal and probe
        cleanup treat them like the rest of the layer.  identity drops the
        allocation query: glupload's udmabuf pool is imported as EGLImages,
        which NVIDIA rejects (the texture stays black).
        """
        if self.canvas_backend == "gpu":
            no_pool = make("identity", None, drop_allocation=True)
            upload = make("glupload")
            self._add(no_pool, upload, sync=False)
            chain.add(no_pool, upload)
            if not (chain.tail.link(no_pool) and no_pool.link(upload)):
                raise RuntimeError("could not upload a layer to the GPU canvas")
            chain.tail = upload
            crop = tuple(getattr(layer, "crop", None) or (0.0, 0.0, 0.0, 0.0))
            symmetric = len(crop) < 4 or abs(float(crop[0]) - float(crop[2])) < 1e-6
            if symmetric and layer is not None:
                _fit, _fh, _fv, rotation, _zoom, pan = geometry.layer_transform(layer)
                if rotation != 0 or abs(pan[0] - 0.5) > 1e-6 or abs(pan[1] - 0.5) > 1e-6:
                    symmetric = False
            gl_rack = (gl_rack_elements(mirror_on_gpu=symmetric)
                       if chain.effects.get("balance") is not None else None)
            if gl_rack:
                # The colour step (and mirror) as shaders (see apply_effects).
                gl_elements = [gl_rack["gl_balance"]] + (
                    [gl_rack["gl_flip"]] if "gl_flip" in gl_rack else [])
                self._add(*gl_elements, sync=False)
                chain.add(*gl_elements)
                previous = upload
                for element in gl_elements:
                    if not previous.link(element):
                        raise RuntimeError("could not add the GPU colour step")
                    previous = element
                chain.tail = gl_elements[-1]
                chain.effects.update(gl_rack)
                apply_effects(chain.effects, getattr(layer, "effects", None) or Effects())
        return chain.output_pad.link(pad)

    def _build_background(self) -> None:
        """Create the one compositor pad that is never removed."""
        assert self.compositor is not None
        chain = background_chain(self.canvas_w, self.canvas_h, self.fps)
        self._background_chain = chain
        self.chains.append(chain)
        self._add(*chain.elements)
        self._link(chain.elements)
        pad = self.compositor.request_pad_simple("sink_%u")
        if pad is None:
            raise RuntimeError("compositor refused the background pad")
        pad.set_property("xpos", 0)
        pad.set_property("ypos", 0)
        pad.set_property("width", self.canvas_w)
        pad.set_property("height", self.canvas_h)
        pad.set_property("zorder", 0)
        pad.set_property("alpha", 1.0)
        if self._link_to_mixer(chain, pad) != Gst.PadLinkReturn.OK:
            raise RuntimeError("could not link the AnyCam standby background")
        self._background_pad = pad
        print(
            f"[background] live AnyCam standby "
            f"{self.canvas_w}x{self.canvas_h}@{self.fps} zorder=0",
            file=sys.stderr, flush=True)

    def _attach_reaction_overlay(self):
        """Lazily attach the top-most (zorder=9999) reaction overlay pad without rebuilding.

        Keeping the pad detached until a reaction actually triggers gives true
        0% CPU/GPU overhead and zero compositor latency impact when idle.
        """
        existing = getattr(self, "_reaction_overlay", None)
        if existing is not None:
            return existing
        if (self.pipeline is None or self.compositor is None
                or getattr(self, "_stopped", False) or getattr(self, "_stopping", False)):
            return None
        from .. import reactions
        from ..sources import SourceChain

        gen = getattr(self, "_reaction_overlay_gen", 0) + 1
        self._reaction_overlay_gen = gen
        source = reactions.ReactionOverlaySource(
            f"reaction_overlay_src_{gen}",
            self.canvas_w,
            self.canvas_h,
            fps=min(int(self.fps), reactions.DEFAULT_FPS),
        )
        caps = caps_filter(
            f"video/x-raw,format=RGBA,width={source.width},height={source.height}",
        )
        chain = SourceChain()
        chain.add(source.appsrc, caps)
        chain.tail = caps
        chain.cleanup.append(source.stop)
        chain.control = source
        self._add(*chain.elements, sync=False)
        pad = None
        try:
            self._link(chain.elements)
            pad = self.compositor.request_pad_simple("sink_%u")
            if pad is None:
                raise RuntimeError("compositor refused the reaction overlay pad")
            pad.set_property("xpos", 0)
            pad.set_property("ypos", 0)
            pad.set_property("width", self.canvas_w)
            pad.set_property("height", self.canvas_h)
            pad.set_property("zorder", 9999)
            pad.set_property("alpha", 1.0)
            if self._link_to_mixer(chain, pad) != Gst.PadLinkReturn.OK:
                raise RuntimeError("could not link the reaction overlay pad")
        except Exception:
            try:
                source.stop()
            except Exception:  # noqa: BLE001
                pass
            if pad is not None:
                try:
                    peer = pad.get_peer()
                    if peer is not None:
                        peer.unlink(pad)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self.compositor.release_request_pad(pad)
                except Exception:  # noqa: BLE001
                    pass
            for el in chain.elements:
                el.set_state(Gst.State.NULL)
                if self.pipeline is not None and el.get_parent() is self.pipeline:
                    self.pipeline.remove(el)
            raise
        self._reaction_chain = chain
        self._reaction_overlay = source
        self._reaction_pad = pad
        self.chains.append(chain)
        source.attach_compositor_pad(pad)
        for el in reversed(chain.elements):
            self._sync_state(el)
        return source

    def _detach_reaction_overlay(self) -> None:
        """Detach and remove the reaction overlay pad when idle (0% idle overhead)."""
        source = getattr(self, "_reaction_overlay", None)
        chain = getattr(self, "_reaction_chain", None)
        pad = getattr(self, "_reaction_pad", None)
        self._reaction_overlay = None
        self._reaction_chain = None
        self._reaction_pad = None
        if source is not None:
            try:
                source.stop()
            except Exception:  # noqa: BLE001
                pass
        if chain is not None:
            if chain in self.chains:
                self.chains.remove(chain)
            # Stop upstream-to-downstream (appsrc first) so no thread pushes into an unlinked pad
            for el in chain.elements:
                try:
                    el.set_state(Gst.State.NULL)
                except Exception:  # noqa: BLE001
                    pass
        if pad is not None:
            try:
                peer = pad.get_peer()
                if peer is not None:
                    peer.unlink(pad)
            except Exception:  # noqa: BLE001
                pass
            if self.compositor is not None:
                try:
                    self.compositor.release_request_pad(pad)
                except Exception:  # noqa: BLE001
                    pass
        if chain is not None and self.pipeline is not None:
            for el in reversed(chain.elements):
                try:
                    if el.get_parent() is self.pipeline:
                        self.pipeline.remove(el)
                except Exception:  # noqa: BLE001
                    pass

    def service_reactions(self) -> None:
        """Auto-detach the reaction overlay once all bursts finish."""
        source = getattr(self, "_reaction_overlay", None)
        if source is None:
            return
        claim = getattr(source, "claim_detach", None)
        if callable(claim):
            if claim():
                self._detach_reaction_overlay()
        elif source.ready_to_detach:
            self._detach_reaction_overlay()

    def trigger_reaction_pad(self, pad) -> bool:
        """Fire a synchronized visual reaction from a ``SoundboardPad`` (zero rebuild)."""
        if getattr(self, "_stopped", False) or getattr(self, "_stopping", False):
            return False
        if (getattr(pad, "reaction_kind", "none") or "none").strip().lower() == "none":
            return False
        overlay_src = self._attach_reaction_overlay()
        if overlay_src is None:
            return False
        return bool(overlay_src.trigger_pad(pad))

    def trigger_reaction(self, **kwargs) -> bool:
        """Fire an ad-hoc visual reaction on the top-most reaction pad."""
        if getattr(self, "_stopped", False) or getattr(self, "_stopping", False):
            return False
        if str(kwargs.get("kind", "none") or "none").strip().lower() == "none":
            return False
        overlay_src = self._attach_reaction_overlay()
        if overlay_src is None:
            return False
        return bool(overlay_src.trigger(**kwargs))

    def clear_reactions(self) -> None:
        """Immediately dismiss all active visual reactions and return to 0% idle overhead."""
        overlay_src = getattr(self, "_reaction_overlay", None)
        if overlay_src is not None:
            overlay_src.clear()
            self._detach_reaction_overlay()

    def _sync_standby_label(self) -> None:
        """Show the standby "AnyCam" caption only while nothing is on the canvas.

        The standby slate sits behind every layer.  Its caption used to show
        through any transparent area (a chroma-keyed region, the bands around a
        fitted picture), so it is hidden as soon as a visible source exists.
        """
        chain = self._background_chain
        label = None
        if chain is not None:
            label = next((element for element in chain.elements
                          if element.get_name() == "background_label"), None)
        if label is None:
            return
        occupied = any(layer.visible and layer.id in self._layer_pads
                       for layer in self.scene.layers)
        label.set_property("silent", occupied)

    def _build_frame_counter(self) -> None:
        """Count canvas frames without entering Python per frame.

        A pad probe here made every canvas frame take Python's GIL; a gdb
        sample caught the compositor thread waiting for it while the GUI held
        it.  A fakesink straight on the output tee (no queue, no thread)
        counts in C; ``_frame_count`` reads its ``stats`` when sampled.
        """
        assert self.tee is not None
        sink = make("fakesink", "frame_counter", sync=False,
                    enable_last_sample=False, silent=True)
        sink.set_property("async", False)
        self._add(sink)
        tee_pad = self.tee.request_pad_simple("src_%u")
        if tee_pad is None or tee_pad.link(sink.get_static_pad("sink")) != Gst.PadLinkReturn.OK:
            raise RuntimeError("could not attach the canvas frame counter")
        self._frame_counter = sink

    @staticmethod
    def _rendered(sink) -> int:
        if sink is None:
            return 0
        try:
            return int(sink.get_property("stats").get_value("rendered") or 0)
        except Exception:  # noqa: BLE001 - a disposed sink counts nothing
            return 0

    @property
    def _frame_count(self) -> int:
        """Canvas frames since the last reset (start)."""
        return self._frame_base + self._rendered(self._frame_counter) - self._frame_zero

    @_frame_count.setter
    def _frame_count(self, value: int) -> None:
        self._frame_zero = self._rendered(getattr(self, "_frame_counter", None))
        self._frame_base = int(value)

    def _attach_tee_branch(self, tee: Gst.Element, elements: list[Gst.Element],
                           *, count_branch: bool = False) -> Gst.Pad:
        """Add, link, sync and attach a complete branch to ``tee`` safely.

        On a running (PLAYING) pipeline, downstream elements are added with
        ``sync=False``, linked end-to-end, and synced downstream-to-upstream
        BEFORE linking and activating the new tee src pad so no buffer can hit
        an unlinked pad and post a fatal ``not-linked`` error.
        """
        assert self.pipeline is not None
        assert elements
        self._add(*elements, sync=False)
        try:
            self._link(elements)
        except Exception:
            for element in reversed(elements):
                element.set_state(Gst.State.NULL)
                if element.get_parent() is self.pipeline:
                    self.pipeline.remove(element)
            raise
        for element in reversed(elements):
            self._sync_state(element)
        tee_pad = tee.request_pad_simple("src_%u")
        if (tee_pad is None
                or tee_pad.link(elements[0].get_static_pad("sink")) != Gst.PadLinkReturn.OK):
            if tee_pad is not None:
                try:
                    tee.release_request_pad(tee_pad)
                except Exception:  # noqa: BLE001
                    pass
            for element in reversed(elements):
                element.set_state(Gst.State.NULL)
                if element.get_parent() is self.pipeline:
                    self.pipeline.remove(element)
            raise RuntimeError(f"could not attach {elements[0].get_name()} to {tee.get_name()}")
        try:
            tee_pad.set_active(True)
        except Exception:  # noqa: BLE001
            pass
        if count_branch:
            self._branch_count += 1
        return tee_pad

    def _branch(self, name: str, max_buffers: int = 4,
                max_time_ns: int = 200_000_000) -> Gst.Element:
        assert self.tee is not None
        queue = make("queue", f"queue_{name}", max_size_buffers=max_buffers,
                     max_size_time=max_time_ns)
        self._add(queue, sync=False)
        tee_pad = self.tee.request_pad_simple("src_%u")
        if tee_pad is None or tee_pad.link(queue.get_static_pad("sink")) != Gst.PadLinkReturn.OK:
            if tee_pad is not None:
                try:
                    self.tee.release_request_pad(tee_pad)
                except Exception:  # noqa: BLE001
                    pass
            if self.pipeline is not None and queue.get_parent() is self.pipeline:
                self.pipeline.remove(queue)
            raise RuntimeError(f"could not create {name} branch")
        self._sync_state(queue)
        try:
            tee_pad.set_active(True)
        except Exception:  # noqa: BLE001
            pass
        self._branch_count += 1
        return queue

    def _preview_size(self) -> tuple[int, int]:
        """The preview frame size: the widget's shown size, at most PREVIEW_MAX.

        A smaller widget gets a smaller frame (a cheaper copy and paint).
        Only the preview is scaled: canvas, recording and the virtual camera
        keep the project resolution.  Never larger than the canvas.
        """
        limit_w, limit_h = self.preview_target or self.PREVIEW_MAX
        limit_w = max(2, min(int(limit_w), self.PREVIEW_MAX[0]))
        limit_h = max(2, min(int(limit_h), self.PREVIEW_MAX[1]))
        scale = min(1.0, limit_w / max(1, self.canvas_w),
                    limit_h / max(1, self.canvas_h))
        width = max(2, int(self.canvas_w * scale) // 2 * 2)
        height = max(2, int(self.canvas_h * scale) // 2 * 2)
        return width, height

    def set_preview_target(self, width: int, height: int) -> bool:
        """Follow a resized preview widget without rebuilding the graph.

        The capsfilter after ``videoscale`` is changed in place; videoscale
        renegotiates on the next buffer.  True when the size changed.
        """
        previous = self._preview_size()
        self.preview_target = (int(width), int(height))
        size = self._preview_size()
        if size == previous:
            return False
        caps = self._preview_caps
        if caps is not None:
            text = caps_string(size[0], size[1], self.fps)
            if getattr(self, "_preview_caps_on_gpu", False):
                text = text.replace("video/x-raw,", "video/x-raw(memory:GLMemory),", 1)
            caps.set_property("caps", Gst.Caps.from_string(text))
        return True

    def ensure_guest_return_video(self, mode: str = "camera") -> str:
        """Provide the host's return video channel for remote guests without rebuilding.

        * ``"camera"``: returns the active host webcam's ``SourcePool`` channel
          directly (zero extra decode/encode, and the guest sees the host's own
          camera instead of an echo of themselves in the composed scene).  Falls
          back to the composed canvas tap when no physical camera is active.
        * ``"canvas"``: taps ``self.tee`` into ``GUEST_RETURN_VIDEO_CHANNEL``.
        * ``"off"``: closes the return video valve so zero CPU is spent.
        """
        from ..guests import GUEST_RETURN_FPS, GUEST_RETURN_SIZE, GUEST_RETURN_VIDEO_CHANNEL

        chosen = (mode or "camera").strip().lower()
        valve = getattr(self, "_guest_return_video_valve", None)
        if chosen == "off":
            if valve is not None:
                valve.set_property("drop", True)
            return GUEST_RETURN_VIDEO_CHANNEL
        if chosen == "camera" and self.pipeline is not None and not self._stopped:
            for layer in self.scene.layers:
                if (layer.kind == "camera" and layer.visible
                        and layer.id not in self.skip_layers
                        and layer.id in self._layer_specs):
                    if valve is not None:
                        valve.set_property("drop", True)
                    return self.pool.channel_for(self._layer_specs[layer.id])
        # Canvas tap (either explicitly requested or fallback when no host camera layer is live)
        if self.pipeline is None or self.tee is None or self._stopped:
            return GUEST_RETURN_VIDEO_CHANNEL
        if valve is not None:
            valve.set_property("drop", False)
            return GUEST_RETURN_VIDEO_CHANNEL
        if Gst.ElementFactory.find("intervideosink") is None:
            return GUEST_RETURN_VIDEO_CHANNEL
        w, h = GUEST_RETURN_SIZE
        fps = min(self.fps, GUEST_RETURN_FPS)
        q = make("queue", "guest_ret_video_q", max_size_buffers=2,
                 max_size_bytes=0, max_size_time=0)
        q.set_property("leaky", 2)
        valve = make("valve", "guest_ret_video_valve", drop=False)
        conv = make("videoconvert", "guest_ret_video_conv")
        scale = make("videoscale", "guest_ret_video_scale", add_borders=True)
        rate = make("videorate", "guest_ret_video_rate")
        caps = caps_filter(
            f"video/x-raw,format=I420,width={w},height={h},"
            f"pixel-aspect-ratio=1/1,framerate={fps}/1",
            "guest_ret_video_caps",
        )
        sink = make("intervideosink", "guest_ret_video_sink",
                    channel=GUEST_RETURN_VIDEO_CHANNEL, sync=False)
        sink.set_property("async", False)
        self._attach_tee_branch(
            self.tee, [q, valve, conv, scale, rate, caps, sink], count_branch=True)
        self._guest_return_video_valve = valve
        return GUEST_RETURN_VIDEO_CHANNEL

    def drop_guest_return_video(self) -> None:
        """Pause the canvas return-video tap when no remote guests are connected."""
        valve = getattr(self, "_guest_return_video_valve", None)
        if valve is not None:
            valve.set_property("drop", True)

    def _build_preview(self) -> None:
        if self.preview_gl_sink is not None and self._build_gl_preview():
            self.preview_backend = "gpu"
            return
        self._build_image_preview()
        self.preview_backend = "image"

    def _build_gl_preview(self) -> bool:
        """Canvas -> texture -> the window's Qt Quick video item.

        No frame enters Python and the GUI thread only composites.  The
        identity drops the allocation query: otherwise glupload proposes a
        udmabuf pool upstream and imports those buffers as EGLImages, which
        NVIDIA rejects ("<image> and <target> are incompatible"), leaving the
        item transparent.  Without the pool glupload uses a plain texture
        upload.
        """
        if Gst.ElementFactory.find("qml6glsink") is None:
            return False
        sink = Gst.ElementFactory.make("qml6glsink", "preview_gl_sink")
        if sink is None:
            return False
        sink.set_property("sync", False)
        # A sink that waits for preroll behind a queue on the canvas tee
        # deadlocks startup: it parks in its preroll wait, the mixer blocks in
        # a query on that queue, and the pipeline never reaches PLAYING.
        sink.set_property("async", False)
        try:
            attached = bool(self.preview_gl_sink(sink))
        except Exception as exc:  # noqa: BLE001 - the image preview takes over
            print(f"[preview] GPU preview unavailable: {exc}", file=sys.stderr, flush=True)
            attached = False
        if not attached:
            return False
        if getattr(self, "_gl_tee", None) is not None:
            # GPU canvas: the mixed texture goes straight to the preview, with
            # no download and no second upload.  Sinks start first, so the
            # mixer's GL context is created shared with Qt's.
            queue = make("queue", "queue_preview", max_size_buffers=1,
                         max_size_time=0, max_size_bytes=0)
            queue.set_property("leaky", 2)
            self._add(queue, sink)
            tee_pad = self._gl_tee.request_pad_simple("src_%u")
            if tee_pad is None or tee_pad.link(queue.get_static_pad("sink")) != Gst.PadLinkReturn.OK:
                raise RuntimeError("could not branch the GPU preview off the GL canvas")
            self._link([queue, sink])
            self._branch_count += 1
            self._preview_gl_sink_element = sink
            self._build_cpu_preview_tap(gl=True)
            return True
        queue = self._branch("preview", max_buffers=1, max_time_ns=0)
        queue.set_property("leaky", 2)
        no_pool = make("identity", "preview_no_pool", drop_allocation=True)
        upload = make("glupload", "preview_gl_upload")
        convert = make("glcolorconvert", "preview_gl_convert")
        self._add(no_pool, upload, convert, sink)
        self._link([queue, no_pool, upload, convert, sink])
        self._preview_gl_sink_element = sink
        self._build_cpu_preview_tap(gl=False)
        return True

    def _build_cpu_preview_tap(self, *, gl: bool) -> None:
        """A small CPU branch feeding _on_preview_sample alongside the GPU view.

        Motion detection and the floating panel are fed from on_frame, which
        only fires from this appsink; with _appsink=None they got zero frames
        under the GPU preview (audit item 4).

        On the GPU canvas the frame is scaled to preview size on the GPU and
        only that small texture is downloaded.  Scaling the canvas's full-size
        downloaded frames on the CPU, beside the encoder reading the same
        frames, segfaulted inside the scaler in about half of the runs once an
        NVENC recording was active (GPU preview, GPU canvas); the same graph
        with x264, or without the tap, never crashed.
        """
        preview_w, preview_h = self._preview_size()
        self._preview_caps_on_gpu = gl
        sink = make("appsink", "preview_cpu_sink", emit_signals=True,
                    max_buffers=2, drop=True, sync=False)
        # Not async, for the same preroll deadlock as the GPU preview sink.
        sink.set_property("async", False)
        if gl:
            queue = make("queue", "queue_preview_cpu", max_size_buffers=1,
                         max_size_time=0, max_size_bytes=0)
            queue.set_property("leaky", 2)
            scale = make("glcolorscale", "preview_cpu_glscale")
            caps = caps_filter(
                caps_string(preview_w, preview_h, self.fps).replace(
                    "video/x-raw,", "video/x-raw(memory:GLMemory),", 1),
                "preview_caps")
            download = make("gldownload", "preview_cpu_download")
            raw = caps_filter("video/x-raw,format=RGBA", "preview_cpu_format")
            self._add(queue, scale, caps, download, raw, sink)
            tee_pad = self._gl_tee.request_pad_simple("src_%u")
            if tee_pad is None or tee_pad.link(queue.get_static_pad("sink")) != Gst.PadLinkReturn.OK:
                raise RuntimeError("could not branch the CPU preview tap off the GL canvas")
            self._link([queue, scale, caps, download, raw, sink])
            self._branch_count += 1
        else:
            head = self._branch("preview_cpu", max_buffers=1, max_time_ns=0)
            head.set_property("leaky", 2)
            # The tee already carries RGBA, so only a scale is needed.
            scale = make("videoscale")
            caps = caps_filter(caps_string(preview_w, preview_h, self.fps), "preview_caps")
            self._add(scale, caps, sink)
            self._link([head, scale, caps, sink])
        self._preview_caps = caps
        self._on(sink, "new-sample", self._on_preview_sample)
        self._appsink = sink
        self._pending_sample = None

    @property
    def preview_gl_frames(self) -> int:
        """Frames the GPU preview's sink rendered (read from its stats)."""
        return self._rendered(getattr(self, "_preview_gl_sink_element", None))

    def _build_image_preview(self) -> None:
        # One buffered frame, leaking downstream instead of blocking: when the
        # window gains focus or is resized the GUI thread can stall for a
        # moment, and a blocking queue would then lock the compositor up.
        # ``leaky=2`` drops the oldest queued frame, so the preview always
        # shows the newest one instead of replaying stale frames.
        queue = self._branch("preview", max_buffers=1, max_time_ns=0)
        queue.set_property("leaky", 2)

        convert = make("videoconvert")
        format_caps = caps_filter("video/x-raw,format=RGBA", "preview_format")
        scale = make("videoscale")
        preview_w, preview_h = self._preview_size()
        caps = caps_filter(caps_string(preview_w, preview_h, self.fps), "preview_caps")
        self._preview_caps = caps
        sink = make("appsink", "preview_sink", emit_signals=True,
                    max_buffers=2, drop=True, sync=False)
        sink.set_property("async", False)
        self._add(convert, format_caps, scale, caps, sink)
        self._link([queue, convert, format_caps, scale, caps, sink])
        # The streaming thread only stores the newest sample.  Delivery to
        # ``on_frame`` happens from pump() on the caller's thread, which keeps
        # Qt calls on the main thread and works for the headless demo too.
        self._on(sink, "new-sample", self._on_preview_sample)
        self._appsink = sink
        self._pending_sample = None

    def _log_preview_problem(self, message: str) -> None:
        """Report a frame the preview cannot paint instead of showing black.

        The streaming thread can hit one bad buffer per frame, so keep the log
        readable by printing at most one message a second.
        """
        self._preview_problem_count += 1
        now = time.monotonic()
        if now - self._preview_problem_at < 1.0:
            return
        self._preview_problem_at = now
        print(f"[preview] dropped frame: {message}", file=sys.stderr, flush=True)

    def _on_preview_sample(self, sink):
        """Keep the newest sample, rejecting the obviously malformed ones.

        Deliberately no ``map()`` here: mapping the composited buffer in the
        appsink callback (and again in the GUI to actually read it) doubles the
        per-frame work on the streaming thread and adds seconds of lag.  The
        GUI maps once in ``_on_frame`` and reports mapping/short-frame errors.
        """
        sample = sink.emit("pull-sample")
        if sample is None:
            self._log_preview_problem("appsink returned no sample")
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        caps = sample.get_caps()
        if buf is None or caps is None or caps.get_size() == 0:
            self._log_preview_problem("sample without buffer or caps")
            return Gst.FlowReturn.OK
        structure = caps.get_structure(0)
        if not (structure.has_field("width") and structure.has_field("height")):
            self._log_preview_problem(
                f"caps without dimensions: {structure.to_string()}")
            return Gst.FlowReturn.OK
        width = int(structure.get_value("width"))
        height = int(structure.get_value("height"))
        if width <= 0 or height <= 0:
            self._log_preview_problem(f"invalid preview size {width}x{height}")
            return Gst.FlowReturn.OK
        if str(structure.get_value("format")) not in ("RGBA", "RGB"):
            self._log_preview_problem(
                f"unexpected preview format {structure.get_value('format')!r}")
            return Gst.FlowReturn.OK
        self._pending_sample = sample  # newest frame wins
        return Gst.FlowReturn.OK

    def deliver_frame(self) -> bool:
        """Hand the newest preview sample to ``on_frame`` (caller's thread)."""
        sample = self._pending_sample
        if sample is None:
            return False
        self._pending_sample = None
        if not self._preview_gate_open:
            expected = {
                layer_id for layer_id, pad in self._layer_pads.items()
                if float(pad.get_property("alpha")) > 0.0
            }
            if (not expected.issubset(self._pads_with_data)
                    and time.monotonic() < self._preview_gate_deadline):
                # The compositor can emit background frames before every visible
                # layer has produced its first buffer; showing one flashes the
                # preview black.  Hold delivery until all visible pads are live
                # (bounded by the deadline so a stalled source cannot freeze
                # the preview).
                return False
            self._preview_gate_open = True
            # The pending sample was composited while some pads were blank;
            # drop it so the first shown frame contains every layer.
            return False
        if self.on_frame is not None:
            try:
                self.on_frame(sample)
            except Exception as exc:  # a bad consumer must not kill streaming
                self.report.error = f"frame callback failed: {exc}"
                return False
        return True
