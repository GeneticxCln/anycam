"""The audio mixer, microphone and shared AAC tee."""
from __future__ import annotations

import threading
import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst  # noqa: E402

from .. import config  # noqa: E402
from ..sources import (caps_filter, make)
from ..engine.encoders import (ENCODER_FACTORIES, ENCODER_PARSERS, ENCODER_BITRATES, ENCODER_LABELS, encoder_bitrate, nvenc_available, _probe_nvenc, _va_encodes, va_factory, va_present, EncoderPlan, _requested_codec, _wants_va, encoder_plan, recording_codec, EncodedFeed, force_keyframe)  # noqa: E402,F401
from ..engine.report import (EngineReport)  # noqa: E402,F401
from ..engine.audio_helpers import (MIC_DENOISE_LEVELS, mic_dsp_wanted, echo_cancel_available, describe_mic_dsp, mic_dsp_elements, voice_elements, delay_element, describe_voice_fx, audio_server_socket, virtual_mic_properties, VIRTUAL_MIC_NAME)  # noqa: E402,F401
from ..engine.source_pool import audio_channel  # noqa: E402  # noqa: E402,F401
from ..engine.canvas_helpers import (GL_MIXER_LATENCY_NS, canvas_requested, gl_canvas_problem, _empty_drawing)  # noqa: E402,F401

Gst.init(None)

LEVEL_STALE_S = 0.6     # the level elements report every 100 ms


class AudioMixin:
    """The audio mixer, microphone and shared AAC tee."""

    def _mixer_input(self, name: str, gain_db: float, muted: bool, meter: bool = False,
                     delay_ms: int = 0, *, sync: bool = True,
                     mixer: Gst.Element | None = None, tee_name: str = ""):
        """Convert/resample one audio source and attach it to the mixer.

        ``delay_ms`` holds the source back (a sync offset).  Every input but the
        silent clock can carry a level meter; ``audio_levels()`` reads them.
        """
        target_mixer = mixer or getattr(self, "_content_mixer", None) or self.audio_mixer
        assert target_mixer is not None
        conv = make("audioconvert", f"{name}_conv")
        res = make("audioresample", f"{name}_resample")
        caps = caps_filter("audio/x-raw,format=F32LE,rate=48000,channels=2", f"{name}_caps")
        vol = make("volume", f"{name}_volume", volume=max(0.0, min(10.0, 10 ** (gain_db / 20.0))))
        vol.set_property("mute", bool(muted))
        elements: list[Gst.Element] = [conv, res, caps, vol]
        delay = delay_element(delay_ms, f"{name}_delay")
        if delay is not None:
            elements.append(delay)
        level = None
        if meter:
            level = make("level", f"{name}_level", interval=100_000_000, post_messages=True)
            elements.append(level)
        tap_tee = None
        if tee_name:
            tap_tee = make("tee", tee_name, allow_not_linked=True)
            mix_q = make("queue", f"{name}_mix_q", max_size_time=Gst.SECOND,
                         max_size_buffers=0, max_size_bytes=0)
            elements.extend([tap_tee, mix_q])
        tail = elements[-1]
        self._add(*elements, sync=False)
        pad = None
        try:
            self._link(elements)
            pad = target_mixer.request_pad_simple("sink_%u")
            if pad is None or tail.get_static_pad("src").link(pad) != Gst.PadLinkReturn.OK:
                raise RuntimeError(f"could not link {name} into the audio mixer")
        except Exception:
            for element in reversed(elements):
                element.set_state(Gst.State.NULL)
            if pad is not None:
                try:
                    target_mixer.release_request_pad(pad)
                except Exception:  # noqa: BLE001
                    pass
            if self.pipeline is not None:
                for element in reversed(elements):
                    if element.get_parent() is self.pipeline:
                        self.pipeline.remove(element)
            raise
        conv._mixer_elements = elements  # type: ignore[attr-defined]
        conv._mixer_pad = pad  # type: ignore[attr-defined]
        conv._mixer_owner = target_mixer  # type: ignore[attr-defined]
        if tap_tee is not None:
            conv._tap_tee = tap_tee  # type: ignore[attr-defined]
        if sync:
            for element in reversed(elements):
                self._sync_state(element)
        return conv, vol, level

    def _effective_desktop_device(self) -> str:
        """Desktop capture source: virtual speaker monitor when enabled, else desktop_device."""
        audio = self.project.audio
        if bool(getattr(audio, "virtual_speaker", False)):
            bus = getattr(self, "vspeaker_bus", None)
            if bus is not None and bus.active:
                return bus.monitor_source
            if bus is not None and bus.error:
                self.report.virtual_speaker_error = bus.error
        return str(audio.desktop_device or "").strip()

    def _build_audio(self) -> None:
        assert self.pipeline is not None
        # Not ignore_inactive_pads: when the mixer's first (timed) aggregation
        # runs before any input has delivered a buffer, every pad counts as
        # inactive, the mixer answers "we're EOS" and pauses its output task for
        # good.  The input that is still waiting for it then blocks in a query
        # on the mixer for ever (no audio, and engine.stop hangs in the audio
        # EOS push).  Measured with the GPU preview: 6 of 8 starts dead with
        # True, 0 of 8 with False.  A live mixer outputs at its deadline either
        # way, so a slow microphone does not stall it.
        desktop = self._effective_desktop_device()
        # 150 ms mixer latency accommodates GStreamer SoundTouch ``pitch`` (~82 ms
        # internal buffering without GST_QUERY_LATENCY reporting) + ``webrtcdsp``
        # so live Voice Changer audio is never dropped as late by audiomixer.
        # When cascaded (content_audio_mixer -> audio_mixer), put the 150 ms budget
        # on content_audio_mixer and only 20 ms on master audio_mixer so total mixer
        # latency stays ~170 ms instead of doubling to 300 ms!
        mixer = make(
            "audiomixer", "audio_mixer",
            ignore_inactive_pads=False,
            latency=(20 if desktop else 150) * Gst.MSECOND,
        )
        self._add(mixer)
        self.audio_mixer = mixer
        self._content_mixer = mixer
        self._pre_desktop_tee = None
        self._mic_raw_tee = None

        if bool(getattr(self.project.audio, "virtual_speaker", False)):
            bus = getattr(self, "vspeaker_bus", None)
            if bus is not None and bus.active:
                self.report.virtual_speaker = bus.description
                self.report.virtual_speaker_error = ""
            elif bus is None:
                self.report.virtual_speaker_error = "virtual speaker is not running"
        if desktop:
            # Separate pre-desktop bus so virtual mic "no_desktop" routing sends
            # Mic + Music + Video to call apps without echoing desktop audio back!
            content_mixer = make(
                "audiomixer", "content_audio_mixer",
                ignore_inactive_pads=False,
                latency=150 * Gst.MSECOND,
            )
            content_caps = caps_filter("audio/x-raw,format=F32LE,rate=48000,channels=2",
                                       "content_audio_caps")
            pre_tee = make("tee", "pre_desktop_audio_tee", allow_not_linked=True)
            bridge_q = make("queue", "pre_desktop_bridge_q", max_size_time=Gst.SECOND,
                            max_size_buffers=0, max_size_bytes=0)
            self._add(content_mixer, content_caps, pre_tee, bridge_q)
            self._link([content_mixer, content_caps, pre_tee, bridge_q])
            bpad = mixer.request_pad_simple("sink_%u")
            if bpad is None or bridge_q.get_static_pad("src").link(bpad) != Gst.PadLinkReturn.OK:
                raise RuntimeError("could not link pre-desktop audio bus into master mixer")
            self._content_mixer = content_mixer
            self._pre_desktop_tee = pre_tee

        # A silent always-on input keeps audiomixer producing buffers while a
        # USB/PipeWire microphone wakes up; without it mp4mux stalls the whole
        # tee (and the compositor) waiting for the first audio buffer.
        silence = make("audiotestsrc", "audio_clock", is_live=True, wave="silence")
        conv, _, _ = self._mixer_input("silence", 0.0, False)
        self._add(silence)
        self._link([silence, conv])
        self.report.audio_inputs.append("silence")
        self._audio_eos_pads.append(silence.get_static_pad("src"))
        # config.microphone() runs ``pactl``; do not pay for that (or block on
        # a stuck sound server) when the microphone is not even enabled.
        mic_name = ""
        if self.project.audio.mic_enabled:
            mic_name = self.project.audio.mic_device or config.microphone()
        if mic_name:
            src = make("pulsesrc", "mic", device=mic_name)
            try:
                src.set_property("buffer-time", 40_000)
                src.set_property("latency-time", 10_000)
            except Exception:  # noqa: BLE001
                pass
            conv, vol, _level = self._mixer_input(
                "mic", self.project.audio.mic_gain_db,
                self.project.audio.mic_muted, meter=True,
                delay_ms=self.project.audio.mic_delay_ms,
                tee_name="mic_raw_tee")
            self._mic_raw_tee = getattr(conv, "_tap_tee", None)
            self._add(src)
            echo_probe = ""
            if (getattr(self.project.audio, "mic_echo_cancel", False)
                    and echo_cancel_available()):
                echo_probe = self._build_echo_probe()
            vc_out: dict = {}
            mic_dsp = mic_dsp_elements(self.project.audio, echo_probe_name=echo_probe)
            v_fx = voice_elements(self.project.audio, vc_out=vc_out)
            dsp = [*mic_dsp, *v_fx]
            self._voice_changer_rack = vc_out.get("rack")
            if dsp:
                self._add(*dsp)
                self._link([src, *dsp, conv])
            else:
                self._link([src, conv])
            if mic_dsp:
                self.report.mic_processing = describe_mic_dsp(self.project.audio)
            elif mic_dsp_wanted(self.project.audio):
                self.report.mic_processing = (
                    "unavailable: GStreamer webrtcdsp is not installed")
            else:
                self.report.mic_processing = ""
            fx = describe_voice_fx(self.project.audio)
            if fx:
                self.report.mic_processing = ", ".join(
                    part for part in (self.report.mic_processing, fx) if part)
            self.mic_source = src
            self.mic_volume = vol
            self._mic_conv = conv
            self._mic_dsp_elements = list(dsp)
            self._audio_eos_pads.append(src.get_static_pad("src"))
            self.report.audio_inputs.append(f"mic:{mic_name}")

        if desktop:
            # Desktop audio joins the master mixer only (downstream of pre_desktop_tee).
            src = make("pulsesrc", "desktop_audio", device=desktop)
            try:
                src.set_property("buffer-time", 40_000)
                src.set_property("latency-time", 10_000)
            except Exception:  # noqa: BLE001
                pass
            conv, vol, _level = self._mixer_input(
                "desktop", self.project.audio.desktop_gain_db,
                self.project.audio.desktop_muted, meter=True,
                delay_ms=self.project.audio.desktop_delay_ms,
                mixer=mixer)
            self._add(src)
            self._link([src, conv])
            self.desktop_volume = vol
            self._audio_eos_pads.append(src.get_static_pad("src"))
            self.report.audio_inputs.append(f"desktop:{desktop}")

        self._build_media_bed()
        self._build_soundboard_audio()
        for layer in self.scene.layers:
            self.ensure_layer_audio(layer)

        # Give the shared mixer a consumer even in preview-only mode, so its
        # src pad is never unlinked and the audio tee can be tapped later by
        # the recorder/RTMP branches without rebuilding the graph.
        tee = self._audio_tee()
        if tee is not None:
            fs = make("fakesink", "audio_preview_sink", sync=False)
            fs.set_property("async", False)
            self._add(fs)
            tpad = tee.request_pad_simple("src_%u")
            if tpad is not None and tpad.link(fs.get_static_pad("sink")) == Gst.PadLinkReturn.OK:
                try:
                    tpad.set_active(True)
                except Exception:  # noqa: BLE001
                    pass

    def reconfigure_mic(self) -> bool:
        """Swap microphone DSP/EQ/dynamics live without rebuilding the canvas."""
        reconfig_lock = getattr(self, "_mic_reconfig_lock", None)
        if reconfig_lock is None:
            reconfig_lock = threading.Lock()
            self._mic_reconfig_lock = reconfig_lock
        with reconfig_lock:
            return self._reconfigure_mic_locked()

    def _reconfigure_mic_locked(self) -> bool:
        if (self.pipeline is None or getattr(self, "_stopped", False)
                or self.mic_source is None
                or getattr(self, "_mic_conv", None) is None):
            return False
        src = self.mic_source
        conv = self._mic_conv
        src_pad = src.get_static_pad("src")
        conv_sink = conv.get_static_pad("sink")
        if src_pad is None or conv_sink is None:
            return False
        old_dsp = list(getattr(self, "_mic_dsp_elements", ()))
        echo_probe = getattr(self, "_echo_probe_name", "")
        vc_out: dict = {}
        new_mic_dsp = mic_dsp_elements(self.project.audio, echo_probe_name=echo_probe)
        new_v_fx = voice_elements(self.project.audio, vc_out=vc_out)
        new_dsp = [*new_mic_dsp, *new_v_fx]
        result = {"ok": False}

        def do_swap() -> None:
            try:
                peer = src_pad.get_peer()
                if peer is not None:
                    src_pad.unlink(peer)
                conv_peer = conv_sink.get_peer()
                if conv_peer is not None:
                    conv_peer.unlink(conv_sink)
                for element in reversed(old_dsp):
                    element.set_state(Gst.State.NULL)
                    if element.get_parent() is self.pipeline:
                        self.pipeline.remove(element)
                if new_dsp:
                    self._add(*new_dsp, sync=False)
                    self._link([src, *new_dsp, conv])
                    for element in reversed(new_dsp):
                        element.sync_state_with_parent()
                else:
                    self._link([src, conv])
                self._mic_dsp_elements = list(new_dsp)
                self._voice_changer_rack = vc_out.get("rack")
                if new_mic_dsp:
                    desc = describe_mic_dsp(self.project.audio)
                elif mic_dsp_wanted(self.project.audio):
                    desc = "unavailable: GStreamer webrtcdsp is not installed"
                else:
                    desc = ""
                fx = describe_voice_fx(self.project.audio)
                if fx:
                    desc = ", ".join(part for part in (desc, fx) if part)
                self.report.mic_processing = desc
                result["ok"] = True
            except Exception:  # noqa: BLE001
                for element in reversed(new_dsp):
                    element.set_state(Gst.State.NULL)
                    if self.pipeline is not None and element.get_parent() is self.pipeline:
                        self.pipeline.remove(element)
                try:
                    if not src_pad.is_linked() and not conv_sink.is_linked():
                        src.link(conv)
                    self._mic_dsp_elements = []
                    self._voice_changer_rack = None
                except Exception:  # noqa: BLE001
                    pass
                result["ok"] = False

        _ret, state, pending = self.pipeline.get_state(0)
        if state == Gst.State.PLAYING or pending == Gst.State.PLAYING:
            # Never call set_state(NULL)/pipeline.remove() on the streaming thread
            # inside a pad probe (GStreamer stream-lock deadlock). Hold the src pad
            # blocked while this caller thread performs the state transitions safely.
            blocked = threading.Event()
            resume = threading.Event()
            claimed = threading.Lock()
            state_flag = {"blocked": False, "aborted": False}

            def on_block(_pad, _info):
                with claimed:
                    if state_flag["aborted"]:
                        return Gst.PadProbeReturn.REMOVE
                    state_flag["blocked"] = True
                blocked.set()
                resume.wait(2.5)
                return Gst.PadProbeReturn.REMOVE

            probe = src_pad.add_probe(Gst.PadProbeType.BLOCK_DOWNSTREAM, on_block)
            if blocked.wait(0.35):
                try:
                    do_swap()
                finally:
                    resume.set()
            else:
                with claimed:
                    already_blocked = state_flag["blocked"]
                    if not already_blocked:
                        state_flag["aborted"] = True
                if already_blocked:
                    try:
                        do_swap()
                    finally:
                        resume.set()
                else:
                    if probe:
                        try:
                            src_pad.remove_probe(probe)
                        except Exception:  # noqa: BLE001
                            pass
                    try:
                        src.set_state(Gst.State.PAUSED)
                    except Exception:  # noqa: BLE001
                        pass
                    do_swap()
                    try:
                        src.sync_state_with_parent()
                    except Exception:  # noqa: BLE001
                        pass
        else:
            do_swap()
        return result["ok"]

    # ------------------------------------------------------ video-layer sound
    def ensure_layer_audio(self, layer) -> bool:
        """Mix a video or phone layer's sound into the canvas audio (idempotent).

        File videos publish sound on an ``interaudiosink`` channel managed by
        ``SourcePool``; paired phones publish optional microphone audio directly
        on ``phone_audio_channel(device_id)``.  Returns True when attached.
        """
        kind = getattr(layer, "kind", "")
        if (self.audio_mixer is None or kind not in ("video", "phone", "guest")
                or not layer.source or Gst.ElementFactory.find("interaudiosrc") is None):
            return False
        if layer.id in self._layer_audio:
            return True
        if kind == "phone":
            from ..phone import phone_audio_channel

            channel = phone_audio_channel(layer.source)
        elif kind == "guest":
            from ..guests import guest_audio_channel

            channel = guest_audio_channel(layer.source)
        else:
            spec = self._layer_specs.get(layer.id)
            if spec is None:
                return False
            channel = audio_channel(self.pool.channel_for(spec))
        name = f"layeraudio_{layer.id}"
        src = make(
            "interaudiosrc", f"{name}_src",
            channel=channel,
            buffer_time=120 * Gst.MSECOND,
            latency_time=20 * Gst.MSECOND,
        )
        conv, vol, _level = self._mixer_input(
            name, 0.0, False, meter=True, sync=False)
        mixer_elements = list(getattr(conv, "_mixer_elements", (conv,)))
        mixer_pad = getattr(conv, "_mixer_pad", None)
        try:
            self._add(src, sync=False)
            self._link([src, conv])
        except Exception:
            for element in (*reversed(mixer_elements), src):
                element.set_state(Gst.State.NULL)
            mixer_owner = getattr(conv, "_mixer_owner", None) or self.audio_mixer
            if mixer_pad is not None and mixer_owner is not None:
                try:
                    mixer_owner.release_request_pad(mixer_pad)
                except Exception:  # noqa: BLE001
                    pass
            if self.pipeline is not None:
                for element in (*reversed(mixer_elements), src):
                    if element.get_parent() is self.pipeline:
                        self.pipeline.remove(element)
            raise
        self._layer_audio[layer.id] = (src, conv, vol)
        src_pad = src.get_static_pad("src")
        if src_pad is not None and src_pad not in self._audio_eos_pads:
            self._audio_eos_pads.append(src_pad)
        self.report.audio_inputs.append(f"layer:{layer.name}")
        self.apply_layer_audio(layer)
        # Sync downstream-to-upstream so every downstream element is ready
        # before interaudiosrc begins pushing buffers on a running canvas.
        for element in (*reversed(mixer_elements), src):
            self._sync_state(element)
        return True

    def apply_layer_audio(self, layer) -> None:
        """Push a layer's volume, mute and visibility onto its audio input."""
        entry = self._layer_audio.get(layer.id)
        if entry is None:
            return
        vol = entry[2]
        volume = max(0.0, min(4.0, float(getattr(layer, "volume", 1.0))))
        vol.set_property("volume", volume)
        vol.set_property("mute", bool(getattr(layer, "muted", False)) or not layer.visible)

    def set_layer_volume(self, layer_id: str, volume: float, muted: bool) -> bool:
        layer = self._find_layer(layer_id)
        if layer is None:
            return False
        layer.volume, layer.muted = float(volume), bool(muted)
        self.apply_layer_audio(layer)
        return layer_id in self._layer_audio

    def drop_layer_audio(self, layer_id: str) -> None:
        """Take a removed layer's sound out of the mixer."""
        entry = self._layer_audio.pop(layer_id, None)
        if entry is None or self.pipeline is None:
            return
        src = entry[0]
        src_pad = src.get_static_pad("src") if src is not None else None
        if src_pad is not None:
            self._audio_eos_pads = [p for p in self._audio_eos_pads if p is not src_pad]
        # Stop upstream-to-downstream (interaudiosrc first, then mixer chain)
        # so the source thread cannot push into an already-NULL downstream element.
        conv = entry[1] if len(entry) > 1 else None
        ordered: list[Gst.Element] = []
        if src is not None:
            ordered.append(src)
        for el in getattr(conv, "_mixer_elements", ()):
            if el not in ordered:
                ordered.append(el)
        prefix = f"layeraudio_{layer_id}_"
        for element in self.pipeline.children:
            if element.get_name().startswith(prefix) and element not in ordered:
                ordered.append(element)
        members = ordered
        for element in members:
            element.set_state(Gst.State.NULL)
        mixer_pads = []
        valid_mixers = {m for m in (self.audio_mixer, getattr(self, "_content_mixer", None)) if m is not None}
        for element in members:
            pad = element.get_static_pad("src")
            peer = pad.get_peer() if pad is not None else None
            if peer is None:
                continue
            pad.unlink(peer)
            owner = peer.get_parent_element()
            if owner in valid_mixers:
                mixer_pads.append((owner, peer))
        for owner, peer in mixer_pads:
            try:
                owner.release_request_pad(peer)
            except Exception:  # noqa: BLE001
                pass
        for element in members:
            if element.get_parent() is self.pipeline:
                self.pipeline.remove(element)

    # ------------------------------------------------------------- media bed
    def _configured_media_tracks(self) -> list[str]:
        audio = self.project.audio
        wanted: list[str] = []
        if audio.media_file:
            wanted.append(audio.media_file)
        wanted.extend(audio.media_playlist)
        return [item for item in wanted if item]

    def _effective_media_repeat(self) -> str:
        audio = self.project.audio
        explicit = str(getattr(audio, "media_repeat", "") or "").strip().lower()
        if explicit in ("all", "one", "off"):
            return explicit
        return "all" if bool(audio.media_loop) else "off"

    def _sync_now_playing_widgets(self) -> None:
        player = getattr(self, "music_player", None)
        if player is None:
            return
        title, artist, _path = player.current_metadata()
        for chain in getattr(self, "_layer_chains", {}).values():
            ctrl = getattr(chain, "control", None)
            if ctrl is not None and hasattr(ctrl, "set_music_track"):
                ctrl.set_music_track(title, artist)

    def _sync_media_report(self) -> None:
        player = getattr(self, "music_player", None)
        if player is None:
            return
        self._media_items = player.tracks
        self._media_index = max(0, player.index)
        if player.last_error:
            self.report.media_error = player.last_error
        elif player.state == "playing":
            self.report.media_error = ""
        base = [name for name in self.report.audio_inputs if not name.startswith("media:")]
        if player.finished:
            self.report.audio_inputs = base + ["media:(finished)"]
        elif player.current_path:
            self.report.audio_inputs = base + [f"media:{player.current_path}"]
        else:
            self.report.audio_inputs = base

    def _build_media_bed(self) -> None:
        """Isolated background music player bridged via ``interaudiosrc`` into the mixer."""
        from .. import music

        audio = self.project.audio
        wanted = self._configured_media_tracks()
        self._media_items = []
        self._media_index = 0
        self._media_eos = False
        self._media_eos_pad = None
        kcfg = getattr(self.project, "karaoke", None)
        shared = getattr(self, "_shared_music_player", None)
        if shared is not None:
            player = shared
            if hasattr(player, "update_monitor_routing"):
                player.update_monitor_routing(
                    monitor_device=str(audio.monitor_device or ""),
                    desktop_device=self._effective_desktop_device(),
                    master_monitor_active=bool(audio.monitor_device),
                )
            player.set_repeat(self._effective_media_repeat())
            player.set_shuffle(bool(audio.media_shuffle))
            player.set_gain_db(float(audio.media_gain_db))
            player.set_muted(bool(audio.media_muted))
            player.set_karaoke(
                enabled=bool(getattr(kcfg, "enabled", False)),
                vocal_cut=float(getattr(kcfg, "vocal_cut", 0.85)),
                key_semitones=int(getattr(kcfg, "key_semitones", 0)),
                tempo=float(getattr(kcfg, "tempo", 1.0)),
            )
            if not player.tracks and wanted:
                missing = player.set_tracks(wanted, autoplay=False)
                if missing:
                    self.report.media_error = f"media audio file not found: {missing[0]}"
        else:
            player = music.MusicPlayer(
                repeat=self._effective_media_repeat(),
                shuffle=bool(audio.media_shuffle),
                gain_db=float(audio.media_gain_db),
                muted=bool(audio.media_muted),
                local_monitor=bool(getattr(audio, "media_monitor", False)),
                monitor_device=str(audio.monitor_device or ""),
                desktop_device=self._effective_desktop_device(),
                karaoke_enabled=bool(getattr(kcfg, "enabled", False)),
                karaoke_vocal_cut=float(getattr(kcfg, "vocal_cut", 0.85)),
                karaoke_key_semitones=int(getattr(kcfg, "key_semitones", 0)),
                karaoke_tempo=float(getattr(kcfg, "tempo", 1.0)),
            )
            missing = player.set_tracks(wanted, autoplay=False)
            if missing:
                self.report.media_error = f"media audio file not found: {missing[0]}"
        self.music_player = player
        self._media_items = player.tracks
        self._media_index = max(0, player.index)

        if not music.interaudio_available():
            if wanted:
                self.report.media_error = "GStreamer interaudiosrc/interaudiosink is not installed"
            return

        # Always attach the lightweight interaudiosrc bed input when audio is built so
        # tracks can be added, played, paused, sought, or cleared live with ZERO rebuilds.
        # Keep buffer-time low (~120 ms instead of GStreamer's 1 s default) so play,
        # pause, skip, and seek respond immediately without a 2-second ring-buffer lag.
        src = make(
            "interaudiosrc", "media_audio_src",
            channel=player.channel,
            buffer_time=120 * Gst.MSECOND,
            latency_time=20 * Gst.MSECOND,
        )
        conv, vol, _level = self._mixer_input(
            "media", audio.media_gain_db, audio.media_muted,
            meter=True, delay_ms=audio.media_delay_ms,
        )
        self._add(src)
        self._link([src, conv])
        self.media_volume = vol
        self._media_src = src
        src_pad = src.get_static_pad("src")
        if src_pad is not None:
            self._audio_eos_pads.append(src_pad)
        self._sync_media_report()

    def _start_music_player(self) -> None:
        player = getattr(self, "music_player", None)
        if player is None:
            return
        if getattr(self, "_autoplay_music", True) and player.tracks and player.state != "playing":
            player.play()
        self._sync_media_report()
        self._sync_now_playing_widgets()
        self._sync_karaoke_widgets()

    def _stop_music_player(self) -> None:
        player = getattr(self, "music_player", None)
        if player is not None and getattr(self, "_owns_music_player", True):
            player.stop()

    def _sync_karaoke_widgets(self, *, demo_mode: bool | None = None, lyrics_track=None) -> None:
        """Push live MusicPlayer position and Karaoke settings to every ``karaoke`` layer."""
        chains = getattr(self, "_layer_chains", {})
        targets = [
            getattr(chain, "control", None)
            for chain in chains.values()
            if hasattr(getattr(chain, "control", None), "set_karaoke_state")
        ]
        if not targets:
            return
        kcfg = self.project.karaoke
        if demo_mode is not None:
            self._karaoke_demo_mode = bool(demo_mode)
        demo = bool(getattr(self, "_karaoke_demo_mode", False))
        player = getattr(self, "music_player", None)
        if player is not None:
            pos_s, dur_s = player.position_duration()
            title, artist, path = player.current_metadata()
            playing = player.state == "playing"
        else:
            pos_s, dur_s, title, artist, path, playing = 0.0, 0.0, "", "", "", False
        vocal_cut = float(kcfg.vocal_cut) if kcfg.enabled else 0.0
        key_st = int(kcfg.key_semitones) if kcfg.enabled else 0
        tempo = float(kcfg.tempo) if kcfg.enabled else 1.0
        for ctrl in targets:
            ctrl.set_karaoke_state(
                pos_s=pos_s,
                dur_s=dur_s,
                title=title,
                artist=artist,
                path=path,
                playing=playing,
                key_semitones=key_st,
                vocal_cut=vocal_cut,
                tempo=tempo,
                offset_s=float(kcfg.lyric_offset_s),
                theme=str(kcfg.theme or "neon"),
                lyrics_file=str(kcfg.lyrics_file or ""),
                demo_mode=demo,
                lyrics_track=lyrics_track,
            )

    def update_karaoke_settings(self, *, demo_mode: bool | None = None, lyrics_track=None) -> None:
        """Apply live Karaoke vocal remover, key, tempo, and lyric state with zero rebuild."""
        kcfg = self.project.karaoke
        player = getattr(self, "music_player", None)
        if player is not None:
            player.set_karaoke(
                enabled=bool(kcfg.enabled),
                vocal_cut=float(kcfg.vocal_cut),
                key_semitones=int(kcfg.key_semitones),
                tempo=float(kcfg.tempo),
            )
        self._sync_karaoke_widgets(demo_mode=demo_mode, lyrics_track=lyrics_track)

    def service_media(self) -> bool:
        """Poll the isolated music player bus for EOS, tags, and track errors."""
        player = getattr(self, "music_player", None)
        if (player is None
                or getattr(self, "_stopping", False)
                or self._stopped
                or self.pipeline is None):
            return False
        changed = player.poll()
        if changed or player.track_changed:
            player.track_changed = False
            self._sync_media_report()
            self._sync_now_playing_widgets()
            self._last_karaoke_sync = 0.0
        now = time.monotonic()
        if now - float(getattr(self, "_last_karaoke_sync", 0.0)) >= 0.25:
            self._last_karaoke_sync = now
            self._sync_karaoke_widgets()
        return changed

    # ---------------------------------------------- live zero-rebuild music API
    def music_play(self, index: int | None = None) -> bool:
        player = getattr(self, "music_player", None)
        if player is None:
            return False
        ok = player.play(index)
        self._sync_media_report()
        self._sync_now_playing_widgets()
        return ok

    def music_pause(self) -> bool:
        player = getattr(self, "music_player", None)
        return False if player is None else player.pause()

    def music_toggle_pause(self) -> str:
        player = getattr(self, "music_player", None)
        if player is None:
            return "stopped"
        state = player.toggle_pause()
        self._sync_media_report()
        self._sync_now_playing_widgets()
        return state

    def music_stop(self) -> None:
        player = getattr(self, "music_player", None)
        if player is not None:
            player.stop()
            self._sync_media_report()

    def music_next(self) -> bool:
        player = getattr(self, "music_player", None)
        if player is None:
            return False
        ok = player.next_track(manual=True)
        self._sync_media_report()
        self._sync_now_playing_widgets()
        return ok

    def music_prev(self) -> bool:
        player = getattr(self, "music_player", None)
        if player is None:
            return False
        ok = player.prev_track()
        self._sync_media_report()
        self._sync_now_playing_widgets()
        return ok

    def music_seek(self, seconds: float) -> bool:
        player = getattr(self, "music_player", None)
        return False if player is None else player.seek(seconds)

    def music_set_tracks(self, items: list[str], *, autoplay: bool = False, start_index: int = 0) -> list[str]:
        player = getattr(self, "music_player", None)
        if player is None:
            return []
        missing = player.set_tracks(items, autoplay=autoplay, start_index=start_index)
        self._sync_media_report()
        self._sync_now_playing_widgets()
        return missing

    def music_add_tracks(self, items: list[str], *, autoplay_if_idle: bool = False) -> int:
        player = getattr(self, "music_player", None)
        if player is None:
            return 0
        added = player.add_tracks(items, autoplay_if_idle=autoplay_if_idle)
        self._sync_media_report()
        self._sync_now_playing_widgets()
        return added

    def music_remove_track(self, index: int) -> bool:
        player = getattr(self, "music_player", None)
        if player is None:
            return False
        ok = player.remove_track(index)
        self._sync_media_report()
        self._sync_now_playing_widgets()
        return ok

    def music_move_track(self, index: int, delta: int) -> int:
        player = getattr(self, "music_player", None)
        if player is None:
            return -1
        pos = player.move_track(index, delta)
        self._sync_media_report()
        return pos

    def music_insert_next(self, items: list[str]) -> int:
        player = getattr(self, "music_player", None)
        if player is None:
            return 0
        added = player.insert_next(items)
        self._sync_media_report()
        self._sync_now_playing_widgets()
        return added

    def music_reorder_tracks(self, ordered_items: list[str]) -> bool:
        player = getattr(self, "music_player", None)
        if player is None:
            return False
        ok = player.reorder_tracks(ordered_items)
        self._sync_media_report()
        return ok

    def music_play_at(self, index: int, *, position_s: float = 0.0, paused: bool = False) -> bool:
        player = getattr(self, "music_player", None)
        if player is None:
            return False
        ok = player.play_at(index, position_s=position_s, paused=paused)
        self._sync_media_report()
        self._sync_now_playing_widgets()
        return ok

    def music_clear(self) -> None:
        player = getattr(self, "music_player", None)
        if player is not None:
            player.clear_tracks()
            self._sync_media_report()
            self._sync_now_playing_widgets()

    def music_set_repeat(self, mode: str) -> None:
        player = getattr(self, "music_player", None)
        self.project.audio.media_repeat = mode
        self.project.audio.media_loop = mode != "off"
        if player is not None:
            player.set_repeat(mode)

    def music_set_shuffle(self, enabled: bool) -> None:
        player = getattr(self, "music_player", None)
        self.project.audio.media_shuffle = bool(enabled)
        if player is not None:
            player.set_shuffle(bool(enabled))

    def music_set_local_monitor(self, enabled: bool) -> None:
        player = getattr(self, "music_player", None)
        self.project.audio.media_monitor = bool(enabled)
        if player is not None:
            player.set_local_monitor(
                bool(enabled),
                device=str(self.project.audio.monitor_device or ""),
                desktop_device=self._effective_desktop_device(),
                master_monitor_active=bool(self.report.audio_monitor),
            )

    def music_status(self) -> dict:
        player = getattr(self, "music_player", None)
        if player is None:
            return {
                "state": "stopped", "index": -1, "tracks": [],
                "title": "", "artist": "", "path": "",
                "pos_s": 0.0, "dur_s": 0.0,
                "repeat": self._effective_media_repeat(),
                "shuffle": bool(self.project.audio.media_shuffle),
                "local_monitor": bool(getattr(self.project.audio, "media_monitor", False)),
                "error": self.report.media_error,
                "monitor_error": "",
            }
        pos_s, dur_s = player.position_duration()
        title, artist, path = player.current_metadata()
        return {
            "state": player.state,
            "index": player.index,
            "tracks": player.tracks,
            "title": title,
            "artist": artist,
            "path": path,
            "pos_s": pos_s,
            "dur_s": dur_s,
            "repeat": player.repeat,
            "shuffle": player.shuffle,
            "local_monitor": player.local_monitor,
            "error": player.last_error,
            "monitor_error": player.monitor_error,
        }

    def audio_levels(self) -> dict[str, tuple[float, float]]:
        """Latest (peak dB, rms dB) per metered input ("mic", "desktop", "media", "master").

        A meter that stopped reporting (its source ended or was unplugged)
        reads silence, not the last value it happened to post.
        """
        now = time.monotonic()
        return {name: ((peak, loud) if now - when <= LEVEL_STALE_S else (-100.0, -100.0))
                for name, (peak, loud, when) in self._audio_levels.items()}

    def _audio_tee(self) -> Gst.Element | None:
        """Build the shared AAC encode chain once and return its tee.

        Both the recording and RTMP branches can pull an AAC stream from this
        tee, so enabling both at once does not try to link ``audio_mixer``'s
        single src pad twice.
        """
        if self.audio_tee is not None:
            return self.audio_tee
        if self.audio_mixer is None or not self.report.audio_inputs:
            return None
        master = make("level", "master_level", interval=100_000_000, post_messages=True)
        # Pin the mixer's output.  When the mixer aggregates before any input
        # has caps it outputs its default 44100 Hz and then switches to the
        # inputs' 48000 Hz; the AAC encoder follows with a new stream, and the
        # recorder (one audio track, one rate) ended its audio after the first
        # few buffers.  Seen with the GPU preview, whose slower start makes the
        # first aggregation early.
        mixer_caps = caps_filter("audio/x-raw,format=F32LE,rate=48000,channels=2",
                                 "audio_mixer_caps")
        raw = make("tee", "audio_raw_tee", allow_not_linked=True)
        queue = make("queue", "audio_encode_queue", max_size_time=2 * Gst.SECOND,
                     max_size_buffers=0, max_size_bytes=0)
        aconv = make("audioconvert", "audio_shared_conv")
        aenc = make("avenc_aac", "audio_shared_enc", bitrate=128000)
        aparse = make("aacparse", "audio_shared_parse")
        tee = make("tee", "audio_shared_tee", allow_not_linked=True)
        self._add(mixer_caps, master, raw, queue, aconv, aenc, aparse, tee)
        self._link([self.audio_mixer, mixer_caps, master, raw, queue, aconv, aenc, aparse, tee])
        self.audio_tee = tee
        self._audio_raw_tee = raw
        self._build_audio_outputs(raw)
        return tee

    @staticmethod
    def _default_audio_sink() -> str:
        """Name of the PulseAudio/PipeWire-Pulse default playback sink, or ""."""
        code, out = config.run(["pactl", "get-default-sink"], timeout=2.0)
        if code == 0 and out.strip():
            return out.strip().splitlines()[0].strip()
        sinks = config.list_audio_sinks()
        if len(sinks) == 1:
            return sinks[0].name
        return ""

    def _build_echo_probe(self) -> str:
        """Attach a ``webrtcechoprobe`` fed by the default speaker monitor for AEC."""
        if not echo_cancel_available() or not audio_server_socket("pulse"):
            return ""
        sink_name = self._default_audio_sink()
        if not sink_name:
            return ""
        monitor_src = f"{sink_name}.monitor"
        elements: list[Gst.Element] = []
        try:
            src = make("pulsesrc", "echo_ref_src", device=monitor_src)
            conv = make("audioconvert", "echo_ref_conv")
            res = make("audioresample", "echo_ref_resample")
            caps = caps_filter(
                "audio/x-raw,format=S16LE,layout=interleaved,rate=48000,channels=1",
                "echo_ref_caps")
            probe = make("webrtcechoprobe", "mic_echo_probe")
            sink = make("fakesink", "echo_ref_sink", sync=False)
            sink.set_property("async", False)
            elements = [src, conv, res, caps, probe, sink]
            self._add(*elements)
            self._link(elements)
            src_pad = src.get_static_pad("src")
            if src_pad is not None:
                self._audio_eos_pads.append(src_pad)
            self._echo_probe_name = "mic_echo_probe"
            return "mic_echo_probe"
        except Exception:  # noqa: BLE001
            for element in reversed(elements):
                try:
                    element.set_state(Gst.State.NULL)
                except Exception:  # noqa: BLE001
                    pass
                if self.pipeline is not None and element.get_parent() is self.pipeline:
                    try:
                        self.pipeline.remove(element)
                    except Exception:  # noqa: BLE001
                        pass
            self._echo_probe_name = ""
            return ""

    def _attach_audio_branch(
        self, raw: Gst.Element, name: str, sink: Gst.Element, *, channels: int = 2,
    ) -> tuple[Gst.Pad, list[Gst.Element]] | None:
        """raw tee -> queue -> convert -> resample -> caps -> ``sink``; returns ``(pad, elements)``."""
        ch = 1 if int(channels) == 1 else 2
        queue = make("queue", f"{name}_queue", max_size_time=Gst.SECOND,
                     max_size_buffers=0, max_size_bytes=0, leaky="downstream")
        conv = make("audioconvert", f"{name}_conv")
        res = make("audioresample", f"{name}_resample")
        caps = caps_filter(f"audio/x-raw,format=F32LE,rate=48000,channels={ch}", f"{name}_caps")
        elements = [queue, conv, res, caps, sink]
        self._add(*elements, sync=False)
        pad = None
        try:
            self._link(elements)
            for element in reversed(elements):
                self._sync_state(element)
            pad = raw.request_pad_simple("src_%u")
            if pad is None or pad.link(queue.get_static_pad("sink")) != Gst.PadLinkReturn.OK:
                raise RuntimeError(f"could not link {name} to audio tee")
            try:
                pad.set_active(True)
            except Exception:  # noqa: BLE001
                pass
            return pad, elements
        except Exception:  # noqa: BLE001
            for element in reversed(elements):
                element.set_state(Gst.State.NULL)
            if pad is not None:
                try:
                    raw.release_request_pad(pad)
                except Exception:  # noqa: BLE001
                    pass
            if self.pipeline is not None:
                for element in reversed(elements):
                    if element.get_parent() is self.pipeline:
                        self.pipeline.remove(element)
            return None

    def _audio_branch(self, raw: Gst.Element, name: str, sink: Gst.Element,
                      *, channels: int = 2) -> bool:
        """raw tee -> queue -> convert -> resample -> ``sink``; False when it cannot link."""
        return self._attach_audio_branch(raw, name, sink, channels=channels) is not None

    def _vmic_source_tee(self, raw: Gst.Element | None) -> Gst.Element | None:
        """Pick the tap point matching ``AudioConfig.virtual_mic_route``."""
        route = str(getattr(self.project.audio, "virtual_mic_route", "no_desktop") or "no_desktop").strip().lower()
        if route == "voice":
            return getattr(self, "_mic_raw_tee", None)
        if route == "no_desktop":
            return getattr(self, "_pre_desktop_tee", None) or raw
        return raw

    def detach_vmic(self) -> None:
        """Detach the live virtual microphone branch without rebuilding the canvas."""
        branch = getattr(self, "_vmic_branch", None)
        self._vmic_branch = None
        if branch is not None and self.pipeline is not None:
            tee, pad, elements = branch
            # Drop any silent-vmic EOS pad registered by attach_vmic()
            for element in elements:
                sp = element.get_static_pad("src") if element is not None else None
                if sp is not None and sp in self._audio_eos_pads:
                    self._audio_eos_pads = [p for p in self._audio_eos_pads if p is not sp]

            def _unlink_pad_only() -> None:
                if pad is not None:
                    peer = pad.get_peer()
                    if peer is not None:
                        try:
                            pad.unlink(peer)
                        except Exception:  # noqa: BLE001
                            pass

            if pad is not None:
                done = threading.Event()
                lock = threading.Lock()
                ran = {"done": False}

                def _on_idle(_pad, _info):
                    with lock:
                        if not ran["done"]:
                            ran["done"] = True
                            _unlink_pad_only()
                    done.set()
                    return Gst.PadProbeReturn.REMOVE

                probe = pad.add_probe(Gst.PadProbeType.IDLE, _on_idle)
                if not done.wait(0.4):
                    if probe:
                        try:
                            pad.remove_probe(probe)
                        except Exception:  # noqa: BLE001
                            pass
                    with lock:
                        if not ran["done"]:
                            ran["done"] = True
                            _unlink_pad_only()
                if tee is not None:
                    try:
                        tee.release_request_pad(pad)
                    except Exception:  # noqa: BLE001
                        pass
            # Always perform state transitions and bin removal on the caller
            # thread (never inside a GStreamer streaming-thread pad probe).
            for element in reversed(elements):
                try:
                    element.set_state(Gst.State.NULL)
                except Exception:  # noqa: BLE001
                    pass
            for element in reversed(elements):
                if self.pipeline is not None and element.get_parent() is self.pipeline:
                    try:
                        self.pipeline.remove(element)
                    except Exception:  # noqa: BLE001
                        pass
        self.vmic_output = None
        self.report.virtual_mic = ""
        self.report.virtual_mic_error = ""

    def attach_vmic(self, vmic_output) -> bool:
        """Attach a running persistent ``VirtualMicOutput`` live without rebuilding."""
        if self.pipeline is None or getattr(self, "_stopped", False) or self.audio_mixer is None:
            return False
        if vmic_output is None or not vmic_output.active:
            err = getattr(vmic_output, "error", "") if vmic_output is not None else ""
            if err:
                self.report.virtual_mic_error = err
            return False
        self.detach_vmic()
        self.vmic_output = vmic_output
        sink = vmic_output.make_sink("audio_vmic_sink")
        if sink is None:
            self.report.virtual_mic_error = "could not create virtual microphone audio sink"
            return False
        raw = getattr(self, "_audio_raw_tee", None)
        tap = self._vmic_source_tee(raw)
        ch = int(getattr(vmic_output, "channels", 2) or 2)
        if tap is not None:
            attached = self._attach_audio_branch(tap, "audio_vmic", sink, channels=ch)
            if attached is None:
                self.report.virtual_mic_error = "could not link the virtual microphone"
                return False
            pad, elements = attached
            self._vmic_branch = (tap, pad, elements)
        else:
            # Route is "voice" while microphone is disabled -> stream clean silence
            # rather than leaking music/desktop audio into a voice-only virtual mic.
            sil = make("audiotestsrc", "audio_vmic_silence", is_live=True, wave="silence")
            conv = make("audioconvert", "audio_vmic_conv")
            res = make("audioresample", "audio_vmic_resample")
            caps = caps_filter(f"audio/x-raw,format=F32LE,rate=48000,channels={1 if ch == 1 else 2}",
                               "audio_vmic_caps")
            elements = [sil, conv, res, caps, sink]
            self._add(*elements, sync=False)
            try:
                self._link(elements)
                for element in reversed(elements):
                    self._sync_state(element)
            except Exception:  # noqa: BLE001
                for element in reversed(elements):
                    element.set_state(Gst.State.NULL)
                    if element.get_parent() is self.pipeline:
                        self.pipeline.remove(element)
                self.report.virtual_mic_error = "could not link silent virtual microphone branch"
                return False
            sil_pad = sil.get_static_pad("src")
            if sil_pad is not None and sil_pad not in self._audio_eos_pads:
                self._audio_eos_pads.append(sil_pad)
            self._vmic_branch = (None, None, elements)
        self.report.virtual_mic = vmic_output.description
        self.report.virtual_mic_error = ""
        return True

    # ---------------------------------------------- guest return audio (mix-minus)
    def ensure_guest_return_audio(self) -> bool:
        """Tap the host's processed microphone onto ``GUEST_RETURN_AUDIO_CHANNEL``.

        Because ``_mic_raw_tee`` sits upstream of both ``_content_mixer`` and
        ``audio_mixer``, guest audio is strictly excluded (true mix-minus,
        preventing any echo/feedback loop back to remote guests).
        """
        if self.pipeline is None or self._stopped:
            return False
        valve = getattr(self, "_guest_return_audio_valve", None)
        if valve is not None:
            valve.set_property("drop", False)
            return True
        tee = getattr(self, "_mic_raw_tee", None)
        if tee is None or Gst.ElementFactory.find("interaudiosink") is None:
            return False
        from ..guests import GUEST_RETURN_AUDIO_CHANNEL

        q = make("queue", "guest_ret_audio_q", max_size_buffers=4,
                 max_size_bytes=0, max_size_time=0)
        q.set_property("leaky", 2)
        valve = make("valve", "guest_ret_audio_valve", drop=False)
        conv = make("audioconvert", "guest_ret_audio_conv")
        res = make("audioresample", "guest_ret_audio_res")
        caps = caps_filter("audio/x-raw,format=F32LE,rate=48000,channels=2", "guest_ret_audio_caps")
        sink = make("interaudiosink", "guest_ret_audio_sink",
                    channel=GUEST_RETURN_AUDIO_CHANNEL, sync=False)
        sink.set_property("async", False)
        self._attach_tee_branch(tee, [q, valve, conv, res, caps, sink])
        self._guest_return_audio_valve = valve
        return True

    def drop_guest_return_audio(self) -> None:
        """Pause the host-to-guest mix-minus return audio tap without a rebuild."""
        valve = getattr(self, "_guest_return_audio_valve", None)
        if valve is not None:
            valve.set_property("drop", True)

    def _build_audio_outputs(self, raw: Gst.Element) -> None:
        """The monitor (hear the mix) and the virtual microphone (other apps record it)."""
        audio = self.project.audio
        report = self.report
        if audio.monitor_device:
            device = "" if audio.monitor_device == "default" else audio.monitor_device
            # Feedback guard: monitoring to the device whose monitor source is
            # captured as desktop audio loops (audit item 9).  PulseAudio names
            # a sink's monitor source "<sink>.monitor".
            desktop = self._effective_desktop_device()
            monitor = (audio.monitor_device or "").strip()
            desktop_sink = desktop[:-8] if desktop.endswith(".monitor") else desktop
            resolved_monitor = monitor
            if desktop and monitor == "default":
                resolved_monitor = self._default_audio_sink()
            if desktop and resolved_monitor and (
                    resolved_monitor == desktop_sink or desktop == f"{resolved_monitor}.monitor"):
                report.audio_monitor_error = (
                    "monitor output would play into the desktop-audio capture "
                    "(feedback loop); monitor disabled")
            elif not audio_server_socket("pulse"):
                report.audio_monitor_error = "no PulseAudio/PipeWire-Pulse server is running"
            elif Gst.ElementFactory.find("pulsesink") is None:
                report.audio_monitor_error = "GStreamer pulsesink is not installed"
            else:
                sink = make("pulsesink", "audio_monitor_sink", sync=False)
                sink.set_property("async", False)
                if device:
                    sink.set_property("device", device)
                attached = self._attach_audio_branch(raw, "audio_monitor", sink)
                if attached is not None:
                    pad, elements = attached
                    self._audio_monitor_branch = (raw, pad, elements)
                    report.audio_monitor = device or "default output"
                    player = getattr(self, "music_player", None)
                    if player is not None and hasattr(player, "set_master_monitor_active"):
                        player.set_master_monitor_active(True)
                    sb_player = getattr(self, "soundboard_player", None)
                    if sb_player is not None and hasattr(sb_player, "set_master_monitor_active"):
                        sb_player.set_local_monitor(
                            sb_player.local_monitor,
                            master_monitor_active=True,
                        )
                else:
                    report.audio_monitor_error = "could not link the monitor output"
        if audio.virtual_mic:
            vmic = getattr(self, "vmic_output", None)
            if vmic is not None:
                if vmic.active:
                    self.attach_vmic(vmic)
                else:
                    report.virtual_mic_error = vmic.error or "virtual microphone is not active"
            elif not audio_server_socket("pipewire"):
                report.virtual_mic_error = "PipeWire is not running"
            elif Gst.ElementFactory.find("pipewiresink") is None:
                report.virtual_mic_error = "GStreamer pipewiresink is not installed"
            else:
                vmic_name = str(getattr(audio, "virtual_mic_name", "") or "").strip() or VIRTUAL_MIC_NAME
                vmic_ch = 1 if int(getattr(audio, "virtual_mic_channels", 2) or 2) == 1 else 2
                sink = make("pipewiresink", "audio_vmic_sink", sync=False, mode="provide")
                sink.set_property("async", False)
                props = Gst.Structure.from_string(virtual_mic_properties(vmic_name, channels=vmic_ch))[0]
                if props is not None:
                    sink.set_property("stream-properties", props)
                tap = self._vmic_source_tee(raw)
                if tap is None:
                    report.virtual_mic_error = "voice-only virtual mic requires microphone enabled"
                elif self._audio_branch(tap, "audio_vmic", sink, channels=vmic_ch):
                    report.virtual_mic = vmic_name
                else:
                    report.virtual_mic_error = "could not link the virtual microphone"
        if bool(getattr(audio.voice_changer, "hear_self", False)):
            self.set_voice_monitor(True)

    def set_mic_gain(self, db: float) -> None:
        self.project.audio.mic_gain_db = db
        if self.mic_volume is not None:
            self.mic_volume.set_property("volume", max(0.0, min(10.0, 10 ** (db / 20.0))))

    def set_mic_muted(self, muted: bool) -> None:
        self.project.audio.mic_muted = muted
        if self.mic_volume is not None:
            self.mic_volume.set_property("mute", bool(muted))

    def set_desktop_gain(self, db: float) -> None:
        self.project.audio.desktop_gain_db = db
        if self.desktop_volume is not None:
            self.desktop_volume.set_property("volume", max(0.0, min(10.0, 10 ** (db / 20.0))))

    def set_desktop_muted(self, muted: bool) -> None:
        self.project.audio.desktop_muted = muted
        if self.desktop_volume is not None:
            self.desktop_volume.set_property("mute", bool(muted))

    def set_media_gain(self, db: float) -> None:
        self.project.audio.media_gain_db = db
        if self.media_volume is not None:
            self.media_volume.set_property("volume", 10 ** (db / 20.0))
        player = getattr(self, "music_player", None)
        if player is not None:
            player.set_gain_db(db)

    def set_media_muted(self, muted: bool) -> None:
        self.project.audio.media_muted = muted
        if self.media_volume is not None:
            self.media_volume.set_property("mute", bool(muted))
        player = getattr(self, "music_player", None)
        if player is not None:
            player.set_muted(muted)

    # ------------------------------------------------------------- soundboard
    def _build_soundboard_audio(self) -> None:
        """Isolated polyphonic Soundboard player bridged via ``interaudiosrc``."""
        from .. import soundboard

        sb = self.project.soundboard
        audio = self.project.audio
        player = soundboard.SoundboardPlayer(
            gain_db=float(sb.gain_db),
            muted=bool(sb.muted),
            local_monitor=bool(sb.local_monitor),
            monitor_device=str(audio.monitor_device or ""),
            desktop_device=self._effective_desktop_device(),
        )
        self.soundboard_player = player
        if not soundboard.interaudio_available():
            return
        src = make(
            "interaudiosrc", "soundboard_audio_src",
            channel=player.channel,
            buffer_time=60 * Gst.MSECOND,
            latency_time=10 * Gst.MSECOND,
        )
        conv, vol, _level = self._mixer_input(
            "soundboard", sb.gain_db, sb.muted, meter=True,
        )
        self._add(src)
        self._link([src, conv])
        self.soundboard_volume = vol
        self._soundboard_src = src
        src_pad = src.get_static_pad("src")
        if src_pad is not None:
            self._audio_eos_pads.append(src_pad)

    def _stop_soundboard_player(self) -> None:
        player = getattr(self, "soundboard_player", None)
        if player is not None:
            player.shutdown()

    def trigger_soundboard_pad(self, pad) -> tuple[bool, bool]:
        """Fire both audio and synchronized visual reaction for ``pad``.

        Returns ``(audio_triggered, reaction_triggered)``. Never rebuilds the canvas.
        """
        audio_ok = False
        reaction_ok = False
        player = getattr(self, "soundboard_player", None)
        if player is not None:
            audio_ok = bool(player.trigger_pad(pad))
        if getattr(self.project.soundboard, "reactions_enabled", True):
            reaction_ok = bool(self.trigger_reaction_pad(pad))
        return audio_ok, reaction_ok

    def trigger_soundboard_by_id(self, pad_id_or_name: str) -> tuple[bool, bool]:
        """Find a pad by id, 1-based index, or case-insensitive name and trigger it."""
        query = str(pad_id_or_name or "").strip()
        if not query:
            return False, False
        pads = self.project.soundboard.pads
        target = None
        for pad in pads:
            if pad.id == query:
                target = pad
                break
        if target is None and query.isdigit():
            idx = int(query) - 1
            if 0 <= idx < len(pads):
                target = pads[idx]
        if target is None:
            low = query.lower()
            for pad in pads:
                if pad.name.strip().lower() == low or pad.sound_source.strip().lower() == low:
                    target = pad
                    break
        if target is None:
            return False, False
        return self.trigger_soundboard_pad(target)

    def stop_soundboard(self) -> None:
        """Panic stop: silence all soundboard voices and clear all active visual reactions."""
        player = getattr(self, "soundboard_player", None)
        if player is not None:
            player.stop_all()
        self.clear_reactions()

    def set_soundboard_gain(self, db: float) -> None:
        self.project.soundboard.gain_db = max(-60.0, min(20.0, float(db)))
        if getattr(self, "soundboard_volume", None) is not None:
            self.soundboard_volume.set_property("volume", 10 ** (self.project.soundboard.gain_db / 20.0))
        player = getattr(self, "soundboard_player", None)
        if player is not None:
            player.set_gain_db(self.project.soundboard.gain_db)

    def set_soundboard_muted(self, muted: bool) -> None:
        self.project.soundboard.muted = bool(muted)
        if getattr(self, "soundboard_volume", None) is not None:
            self.soundboard_volume.set_property("mute", bool(muted))
        player = getattr(self, "soundboard_player", None)
        if player is not None:
            player.set_muted(bool(muted))

    def set_soundboard_local_monitor(self, enabled: bool) -> None:
        self.project.soundboard.local_monitor = bool(enabled)
        player = getattr(self, "soundboard_player", None)
        if player is not None:
            player.set_local_monitor(
                bool(enabled),
                device=str(self.project.audio.monitor_device or ""),
                desktop_device=self._effective_desktop_device(),
                master_monitor_active=bool(self.report.audio_monitor),
            )

    # --------------------------------------------------------- voice changer
    def update_voice_changer(self) -> bool:
        """Apply live Voice Changer preset/sliders without rebuilding the canvas.

        When the Voice Changer rack is already active on the mic chain, updates
        every parameter atomically in place (zero pad blocking, zero dropout).
        Toggling Off <-> On uses ``reconfigure_mic()`` to insert/remove the rack.
        """
        from .. import voice_changer

        if self.pipeline is None or getattr(self, "_stopped", False):
            return False
        vc = self.project.audio.voice_changer
        want_active = voice_changer.voice_changer_active(vc)
        rack = getattr(self, "_voice_changer_rack", None)
        if want_active and rack is not None:
            rack.apply(vc)
            desc = describe_mic_dsp(self.project.audio)
            fx = describe_voice_fx(self.project.audio)
            if fx:
                desc = ", ".join(part for part in (desc, fx) if part)
            self.report.mic_processing = desc
            return True
        if not want_active and rack is None:
            return True
        return self.reconfigure_mic()

    def _detach_tee_branch(self, branch: tuple | None) -> None:
        """Safely unlink and remove a dynamically attached tee branch without pipeline rebuild."""
        if branch is None or self.pipeline is None:
            return
        tee, pad, elements = branch

        def _unlink_pad() -> None:
            if pad is not None:
                peer = pad.get_peer()
                if peer is not None:
                    try:
                        pad.unlink(peer)
                    except Exception:  # noqa: BLE001
                        pass

        if pad is not None:
            done = threading.Event()
            lock = threading.Lock()
            ran = {"done": False}

            def _on_idle(_pad, _info):
                with lock:
                    if not ran["done"]:
                        ran["done"] = True
                        _unlink_pad()
                done.set()
                return Gst.PadProbeReturn.REMOVE

            probe = pad.add_probe(Gst.PadProbeType.IDLE, _on_idle)
            if not done.wait(0.35):
                if probe:
                    try:
                        pad.remove_probe(probe)
                    except Exception:  # noqa: BLE001
                        pass
                with lock:
                    if not ran["done"]:
                        ran["done"] = True
                        _unlink_pad()
            if tee is not None:
                try:
                    tee.release_request_pad(pad)
                except Exception:  # noqa: BLE001
                    pass
        for element in reversed(elements):
            try:
                element.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass
            if self.pipeline is not None and element.get_parent() is self.pipeline:
                try:
                    self.pipeline.remove(element)
                except Exception:  # noqa: BLE001
                    pass

    def detach_audio_monitor(self) -> None:
        """Detach the Master Monitor output live without rebuilding the camera/audio pipeline."""
        branch = getattr(self, "_audio_monitor_branch", None)
        self._audio_monitor_branch = None
        self._detach_tee_branch(branch)
        self.report.audio_monitor = ""
        self.report.audio_monitor_error = ""
        player = getattr(self, "music_player", None)
        if player is not None and hasattr(player, "set_master_monitor_active"):
            player.set_master_monitor_active(False)
        sb_player = getattr(self, "soundboard_player", None)
        if sb_player is not None and hasattr(sb_player, "set_master_monitor_active"):
            sb_player.set_local_monitor(
                sb_player.local_monitor,
                master_monitor_active=False,
            )

    def detach_voice_monitor(self) -> None:
        """Detach the live low-latency 'Hear Myself' voice monitor branch without rebuild."""
        branch = getattr(self, "_voice_monitor_branch", None)
        self._voice_monitor_branch = None
        self._detach_tee_branch(branch)
        self.report.voice_monitor = ""
        self.report.voice_monitor_error = ""

    def set_voice_monitor(self, enabled: bool) -> bool:
        """Toggle live low-latency headphone monitoring of ONLY the transformed mic voice."""
        self.project.audio.voice_changer.hear_self = bool(enabled)
        if not enabled:
            self.detach_voice_monitor()
            if self.report.audio_monitor or getattr(self, "_audio_monitor_branch", None) is not None:
                # Master Monitor was routing the user's own mic to speakers/headphones:
                # detach it live (zero rebuild) so Hear Myself Off immediately silences self-monitoring.
                self.detach_audio_monitor()
                self.project.audio.monitor_device = ""
            return True
        if self.pipeline is None or getattr(self, "_stopped", False):
            return False
        if getattr(self, "_voice_monitor_branch", None) is not None:
            return True
        report = self.report
        if report.audio_monitor:
            # Master Monitor already routes the full mix (including the live
            # transformed mic) to the output device — reuse it cleanly so we
            # don't create a double-voice slapback echo or show a false error.
            report.voice_monitor = f"via Master Monitor ({report.audio_monitor})"
            report.voice_monitor_error = ""
            return True
        tee = getattr(self, "_mic_raw_tee", None)
        if tee is None:
            report.voice_monitor = ""
            report.voice_monitor_error = "enable Microphone to hear your live voice"
            return False
        audio = self.project.audio
        desktop = self._effective_desktop_device()
        monitor = (audio.monitor_device or "default").strip()
        desktop_sink = desktop[:-8] if desktop.endswith(".monitor") else desktop
        resolved_monitor = self._default_audio_sink() if (desktop and monitor == "default") else monitor
        if desktop and resolved_monitor and (
                resolved_monitor == desktop_sink or desktop == f"{resolved_monitor}.monitor"):
            report.voice_monitor = ""
            report.voice_monitor_error = (
                "voice monitor disabled (would loop into desktop audio capture)"
            )
            return False
        if not audio_server_socket("pulse"):
            report.voice_monitor = ""
            report.voice_monitor_error = "no PulseAudio/PipeWire-Pulse server is running"
            return False
        if Gst.ElementFactory.find("pulsesink") is None:
            report.voice_monitor = ""
            report.voice_monitor_error = "GStreamer pulsesink is not installed"
            return False

        gen = getattr(self, "_voice_monitor_gen", 0) + 1
        self._voice_monitor_gen = gen
        sink = make("pulsesink", f"voice_monitor_sink_{gen}", sync=False)
        sink.set_property("async", False)
        # Low-latency headphone monitoring (~30 ms buffer, 10 ms period)
        try:
            sink.set_property("buffer-time", 30_000)
            sink.set_property("latency-time", 10_000)
        except Exception:  # noqa: BLE001
            pass
        device = "" if monitor in ("", "default") else monitor
        if device:
            sink.set_property("device", device)
        attached = self._attach_audio_branch(tee, f"voice_monitor_{gen}", sink, channels=2)
        if attached is None:
            report.voice_monitor = ""
            report.voice_monitor_error = "could not attach live voice monitor"
            return False
        pad, elements = attached
        self._voice_monitor_branch = (tee, pad, elements)
        report.voice_monitor = device or "headphones / speakers"
        report.voice_monitor_error = ""
        return True
