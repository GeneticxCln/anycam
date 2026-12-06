"""The canvas tap that feeds the persistent recorder (and one-shot recordings)."""
from __future__ import annotations

import os
from pathlib import Path

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst  # noqa: E402

from ...engine.outputs.recorder import Recorder  # noqa: E402
from ...sources import (caps_filter, make)
from ...engine.encoders import (ENCODER_FACTORIES, ENCODER_PARSERS, ENCODER_BITRATES, ENCODER_LABELS, encoder_bitrate, nvenc_available, _probe_nvenc, _va_encodes, va_factory, va_present, EncoderPlan, _requested_codec, _wants_va, encoder_plan, recording_codec, EncodedFeed, force_keyframe)  # noqa: E402,F401
from ...engine.report import (EngineReport)  # noqa: E402,F401
from ...engine.audio_helpers import (MIC_DENOISE_LEVELS, mic_dsp_wanted, describe_mic_dsp, mic_dsp_elements)  # noqa: E402,F401
from ...engine.canvas_helpers import (GL_MIXER_LATENCY_NS, canvas_requested, gl_canvas_problem, _empty_drawing)  # noqa: E402,F401

Gst.init(None)


class RecordTapMixin:
    """The canvas tap that feeds the persistent recorder (and one-shot recordings)."""

    def _encoder_preference(self) -> str:
        """Environment override first, then the saved project setting."""
        env = os.environ.get("ANYCAM_ENCODER", "").strip().lower()
        if env:
            return env
        return str(getattr(self.project.output, "encoder", "auto")
                   or "auto").strip().lower()

    def _make_encoder(self, plan: EncoderPlan, name: str, *,
                      purpose: str = "record") -> Gst.Element:
        """Instantiate the selected encoder without leaking codec details."""
        bitrate = plan.bitrate
        if purpose == "rtmp":
            rtmp_w, rtmp_h, _rtmp_fps = self._output_format("rtmp")
            bitrate = encoder_bitrate(plan.codec, rtmp_w, rtmp_h)
        chosen = int(getattr(self.project.output,
                             "stream_bitrate_kbps" if purpose == "rtmp" else "record_bitrate_kbps", 0))
        if chosen > 0:
            bitrate = chosen              # kbit/s, like the codec defaults
        if plan.hardware and plan.factory.startswith("va"):
            # VA-API encoders: constant bitrate, a keyframe every 2 s, and the
            # fastest target usage (live, like NVENC's zerolatency/p4).
            encoder = make(plan.factory, name)
            for prop, value in (("bitrate", bitrate), ("rate-control", "cbr"),
                                ("key-int-max", 60), ("target-usage", 7)):
                if encoder.find_property(prop) is not None:
                    try:
                        encoder.set_property(prop, value)
                    except (TypeError, ValueError):
                        pass
            return encoder
        if plan.hardware:
            encoder = make(plan.factory, name, bitrate=bitrate,
                           zerolatency=True, preset="p4")
            if encoder.find_property("gop-size") is not None:
                gop = max(1, min(60, int(self.fps) * 2))
                try:
                    encoder.set_property("gop-size", gop)
                except (TypeError, ValueError):
                    pass
            return encoder
        return make(plan.factory, name, speed_preset="veryfast",
                    tune="zerolatency", bitrate=bitrate, key_int_max=60)

    @staticmethod
    def _make_parser(plan: EncoderPlan, name: str) -> Gst.Element:
        """Create the bitstream parser mp4mux needs for the chosen codec."""
        if plan.parser == "av1parse":
            return make(plan.parser, name)
        return make(plan.parser, name, config_interval=-1)

    def _output_format(self, purpose: str) -> tuple[int, int, int]:
        """Target ``(width, height, fps)`` for ``record`` or ``stream`` (0 = follow canvas)."""
        out = self.project.output
        prefix = "stream" if purpose == "rtmp" else "record"
        w = int(getattr(out, f"{prefix}_w", 0) or 0) or self.canvas_w
        h = int(getattr(out, f"{prefix}_h", 0) or 0) or self.canvas_h
        fps = int(getattr(out, f"{prefix}_fps", 0) or 0) or self.fps
        return max(2, w // 2 * 2), max(2, h // 2 * 2), max(1, fps)

    def _output_scale_elements(self, purpose: str, prefix: str) -> list[Gst.Element]:
        """Insert videoscale/videorate when an output overrides canvas size or FPS."""
        w, h, fps = self._output_format(purpose)
        if (w, h, fps) == (self.canvas_w, self.canvas_h, self.fps):
            return []
        from ...sources import caps_string

        return [
            make("videoscale", f"{prefix}_out_scale", method=2),
            make("videorate", f"{prefix}_out_rate"),
            caps_filter(caps_string(w, h, fps, "RGBA"), f"{prefix}_out_caps"),
        ]

    def _make_record_encoder(self) -> tuple[Gst.Element, bool]:
        """Return the recording encoder and whether its input is GPU memory."""
        rec_w, rec_h, _rec_fps = self._output_format("record")
        plan = encoder_plan(self._encoder_preference(),
                            width=rec_w, height=rec_h)
        self._record_plan = plan
        self.report.encoder = plan.factory
        self.report.video_codec = plan.codec
        self.report.encoder_note = plan.note
        return self._make_encoder(plan, "record_encoder"), plan.hardware

    @staticmethod
    def _encoder_input(hardware: bool, prefix: str, factory: str = "") -> list[Gst.Element]:
        """Keep compositor RGBA out of the CPU format-conversion path.

        ``nvh264enc`` accepts system RGBA directly.  When CUDA is present,
        ``cudaupload`` moves that frame into CUDA memory once and the encoder
        consumes it there, avoiding ``videoconvert`` and an I420 copy.  x264
        still needs the explicit CPU I420 conversion.
        """
        if hardware and factory.startswith("va"):
            # VA-API: vapostproc uploads and converts on the GPU; without it,
            # convert to NV12 on the CPU (what the encoders accept).
            if Gst.ElementFactory.find("vapostproc") is not None:
                return [make("vapostproc", f"{prefix}_va_upload")]
            return [make("videoconvert", f"{prefix}_convert"),
                    caps_filter("video/x-raw,format=NV12", f"{prefix}_nv12")]
        if hardware:
            if Gst.ElementFactory.find("cudaupload") is not None:
                return [make("cudaupload", f"{prefix}_cuda_upload")]
            return []
        return [make("videoconvert", f"{prefix}_convert"),
                # Fixed colorimetry: constant SPS for the whole recording.
                caps_filter("video/x-raw,format=I420,colorimetry=bt709", f"{prefix}_raw")]

    def _build_recorder_tap(self) -> None:
        """Feed encoded samples to the persistent recorder.

        The recorder owns mp4mux and the file for the whole session, so this
        branch can be destroyed and recreated with the canvas without
        finalising the MP4.
        """
        if self.recorder is None or self.pipeline is None or self.tee is None:
            return
        if self._recorder_valve is not None:
            self._recorder_valve.set_property("drop", False)
            return
        queue = make("queue", "queue_record", max_size_buffers=4,
                     max_size_time=200_000_000)
        queue.set_property("leaky", 2)
        valve = make("valve", "record_valve", drop=False)
        enc, hardware = self._make_record_encoder()
        rec_w, rec_h, _rec_fps = self._output_format("record")
        plan = self._record_plan or encoder_plan(
            self._encoder_preference(),
            width=rec_w, height=rec_h)
        scale_path = self._output_scale_elements("record", "record")
        pixel_path = self._encoder_input(hardware, "record", plan.factory)
        parse = self._make_parser(plan, "record_parse_tap")
        # Encoded frames are never dropped here (the leaky queue in front of
        # the encoder is where this graph sheds load).
        sink = make("appsink", "record_tap_sink", emit_signals=True,
                    max_buffers=16, drop=False, sync=False)
        sink.set_property("async", False)
        self._on(sink, "new-sample", self._on_record_sample)
        self._attach_tee_branch(
            self.tee, [queue, valve, *scale_path, *pixel_path, enc, parse, sink],
            count_branch=True)
        self._recorder_valve = valve
        self._record_encoder = enc
        self._record_tap_format = self._output_format("record")

        tee = self._audio_tee()
        if tee is not None:
            self._attach_record_audio_tap(tee)

    def _attach_record_audio_tap(self, tee: Gst.Element) -> None:
        if self.pipeline is None or self.pipeline.get_by_name("record_audio_sink") is not None:
            return
        audio_queue = make("queue", "record_audio_queue",
                           max_size_buffers=8, max_size_time=1 * Gst.SECOND)
        audio_queue.set_property("leaky", 2)
        audio_sink = make("appsink", "record_audio_sink", emit_signals=True,
                          max_buffers=4, drop=True, sync=False)
        audio_sink.set_property("async", False)
        self._on(audio_sink, "new-sample", self._on_record_audio_sample)
        self._attach_tee_branch(tee, [audio_queue, audio_sink])

    def attach_recorder(self, recorder: Recorder) -> bool:
        """Start feeding the existing canvas into ``recorder`` without a rebuild."""
        if self.pipeline is None or self._stopped:
            return False
        if self._recorder_valve is not None:
            if (self._record_plan is not None
                    and getattr(recorder, "codec", None)
                    and recorder.codec != self._record_plan.codec):
                return False
            tap_fmt = getattr(self, "_record_tap_format", None)
            if tap_fmt is not None and tap_fmt != self._output_format("record"):
                return False
            if (getattr(recorder, "has_audio", False)
                    and self.pipeline.get_by_name("record_audio_sink") is None
                    and self._audio_tee() is None):
                return False
        # Begin the recorder epoch BEFORE exposing self.recorder so the unvalved
        # record_audio_sink streaming thread cannot push a pre-epoch audio sample.
        self.record_path = str(recorder.path)
        reattaching = self._recorder_valve is not None
        if getattr(recorder, "begin_epoch", None) is not None and self.pipeline is not None:
            try:
                recorder.begin_epoch(require_keyframe=reattaching)
            except TypeError:
                recorder.begin_epoch()
        self.recorder = recorder
        if not reattaching:
            self._build_recorder_tap()
        else:
            if (getattr(recorder, "has_audio", False)
                    and self.pipeline.get_by_name("record_audio_sink") is None):
                tee = self._audio_tee()
                if tee is not None:
                    self._attach_record_audio_tap(tee)
            # Ask for a fresh IDR keyframe BEFORE opening the valve; Recorder drops
            # any leading delta frames until the IDR arrives so the file starts cleanly.
            self._request_record_keyframe()
            self._recorder_valve.set_property("drop", False)
        if self._recorder_valve is not None:
            return True
        self.recorder = None
        return False

    def _request_record_keyframe(self) -> bool:
        """Ask the recording encoder for a keyframe (with fresh headers)."""
        return force_keyframe(self._record_encoder)

    def _bind_recorder(self) -> None:
        """Tell the recorder this canvas is about to feed it.

        A new canvas restarts its timestamps, and the recorder needs to know
        so video and audio continue from the same point of the file.
        """
        recorder = self.recorder
        if recorder is None:
            return
        try:
            recorder.request_keyframe = self._request_record_keyframe
        except AttributeError:
            pass
        begin = getattr(recorder, "begin_epoch", None)
        if begin is not None:
            begin()

    def record_codec(self) -> str | None:
        """Codec of the recording tap this canvas was built with, if any."""
        if self._recorder_valve is None or self._record_plan is None:
            return None
        return self._record_plan.codec

    def detach_recorder(self) -> None:
        """Stop feeding encoded samples to the recorder, leaving the file open."""
        if self._recorder_valve is not None:
            self._recorder_valve.set_property("drop", True)
        self.recorder = None
        # The file now belongs to whoever owns the recorder.  A stale path made
        # stop() report it as this engine's own (unfinalised) recording.
        self.record_path = ""

    def _on_record_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is not None and self.recorder is not None:
            self.recorder.push_video(sample)
        return Gst.FlowReturn.OK

    def _on_record_audio_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is not None and self.recorder is not None:
            self.recorder.push_audio(sample)
        return Gst.FlowReturn.OK

    def _build_recording(self) -> None:
        queue = self._branch("record")
        enc, hardware = self._make_record_encoder()
        plan = self._record_plan or encoder_plan(
            self._encoder_preference(),
            width=self.canvas_w, height=self.canvas_h)
        pixel_path = self._encoder_input(hardware, "record", plan.factory)
        parse = self._make_parser(plan, "record_parse")
        # Buffer encoded video while mux waits for the first audio buffer, so a
        # slow microphone wake-up cannot block the tee and starve the preview.
        buffer = make("queue", "record_buffer", max_size_buffers=0,
                      max_size_bytes=0, max_size_time=5 * Gst.SECOND)
        # Fragmented MP4 is playable up to the last fragment if the process
        # dies.  faststart wrote the whole file to /tmp first, so a crash left
        # a 0-byte recording and the data stayed in tmpfs until reboot.
        mux = make("mp4mux", "record_mux", fragment_duration=500)
        Path(self.record_path).parent.mkdir(parents=True, exist_ok=True)
        sink = make("filesink", "record_sink", location=self.record_path)
        self._add(*pixel_path, enc, parse, buffer, mux, sink)
        self._link([queue, *pixel_path, enc, parse, buffer])
        video_pad = mux.request_pad_simple("video_%u")
        if (video_pad is None
                or buffer.get_static_pad("src").link(video_pad) != Gst.PadLinkReturn.OK):
            raise RuntimeError("could not link encoded video into mp4mux")
        if not mux.link(sink):
            raise RuntimeError("could not link mp4mux into filesink")
        self._record_sink = sink
        tee = self._audio_tee()
        if tee is not None:
            # Keep the muxer behind its own queue.  Without this, a slow
            # mp4mux waits on the shared audio tee and can stall the separate
            # RTMP muxer (and the recording) during simultaneous output.
            audio_queue = make("queue", "record_audio_queue",
                               max_size_buffers=8, max_size_time=1 * Gst.SECOND)
            self._add(audio_queue, sync=False)
            tpad = tee.request_pad_simple("src_%u")
            apad = mux.request_pad_simple("audio_%u")
            if (tpad is None or apad is None
                    or tpad.link(audio_queue.get_static_pad("sink"))
                    != Gst.PadLinkReturn.OK
                    or audio_queue.get_static_pad("src").link(apad)
                    != Gst.PadLinkReturn.OK):
                if tpad is not None:
                    try:
                        tee.release_request_pad(tpad)
                    except Exception:  # noqa: BLE001
                        pass
                if apad is not None:
                    try:
                        mux.release_request_pad(apad)
                    except Exception:  # noqa: BLE001
                        pass
                if self.pipeline is not None and audio_queue.get_parent() is self.pipeline:
                    audio_queue.set_state(Gst.State.NULL)
                    self.pipeline.remove(audio_queue)
                raise RuntimeError("could not link shared audio into mp4mux")
            self._sync_state(audio_queue)
