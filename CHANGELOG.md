# Changelog

All notable changes. Versions follow `pyproject.toml`; each `vX.Y.Z` tag publishes a GitHub Release.

## 1.15.1 - 2026-12-06

- **Crash, Deadlock & Data-Loss Elimination:**
  - Moved GStreamer state changes and filter-slot pad relinks off streaming threads (`src/anycam/engine/audio.py`, `src/anycam/effects.py`), serialized live mic reconfiguration, and replaced async-signal-unsafe `preexec_fn` hooks with fork-safe process tracking and `atexit` cleanup (`vmic.py`, `vspeaker.py`, `tunnel.py`).
  - Hardened continuous recording re-attach with IDR keyframe gating, DTS lock safety, and immediate UI error surfacing (`ENOSPC`/`EIO`); prevented V4L2 `EBUSY` on camera mode changes (`source_pool.py`); added `videorate` to 60 fps web layers; skipped unnecessary 4 s EOS waits on non-recording rebuilds; and hardened ONNX face/segmentation decoders, portrait RVM scaling, and inference-worker backoff.
- **Audio/Video Sync, Glitch & Visual Fixes:**
  - Cut cascaded audio mixer latency from 300 ms to 170 ms, clamped GStreamer gain, fixed instant master-monitor mute without slapback echo (`music.py`), filtered feedback monitor sources out of mic and virtual-speaker lists, and flushed stale FIR/delay tails on Voice FX stage re-enable (`voice_changer.py`).
  - Added a 2 s keyframe-request cooldown and deeper RTMP audio buffers for multistreaming, fixed Kick AWS IVS detection and query-string `/` splitting (`streaming.py`), eliminated animated scene-switch pad flashes, carried blur regions across scene switches, and fixed Pillow RGBA alpha-hole blending in Callout Badges, Karaoke bars, and Millionaire audience polls.
- **Latency, UI Responsiveness & Resource Usage:**
  - Eliminated `pactl` spawning during Voice FX slider drags, cached FreeType font lookups (`overlay.py`), cached static procedural widget buffers (`procedural.py`), capped portrait particle canvas sizes, throttled karaoke sync polling to 4 Hz, moved LAN `/watch` JPEG encoding off the Qt UI thread (`phone/server.py`), deduplicated soundboard decode threads, and bounded health history.
- **Remote Guests, Phone, Hardware & Security Hardening:**
  - Fixed guest reconnect peer-ownership races, `firewall_hint()` API calls, RTCP PLI/FIR keyframe forwarding, H.264 constrained-baseline return caps, double WebRTC start / early ICE buffering / Safari autoplay (`guest.js`), stale `openLocalMedia` overlap, and phone camera-flip audio track replacement (`phone.js`).
  - Made LAN TLS certificates Apple 397-day `SERVER_AUTH`-compliant (`phone/tls.py`), fixed quoted UFW detection & nftables fallthrough (`phone/firewall.py`), prevented RichText injection in guest labels, extended keyring protection to Instagram/token query parameters with locked-keyring short-circuiting (`credentials.py`), and hardened `crashguard.py` and oversized `ctl` requests.
- **UI Consistency, Packaging & Regression Prevention:**
  - Made layer duplication and live multistream destination edits hot-apply without canvas rebuilds, synced canvas/dock/scene/backdrop/bypass/reload state across the Studio UI, added `live` and `mic_enabled` to `anycam ctl`, and updated German translations (`de.json`) for all 24 Voice FX presets and 24 Soundboard pads.
  - Updated Debian/Arch packaging dependencies (`pulseaudio-utils`, `python3-pyside6.qtquickwidgets`, `pipewire-pulse`, `cloudflared`, `libnotify`), verified `guests/static/*` assets in `release.yml`, isolated `i18n` state across tests, and added 14 targeted regression tests (`tests/test_stability_and_edge_cases.py`).

## 1.15.0 - 2026-12-05

- **Studio Soundboard Acoustic Realism Overhaul & 24-Pad Expansion:**
  - Replaced synthetic tone generators in `src/anycam/soundboard.py` with a pure-NumPy acoustic DSP engine: 4 true-stereo FFT room impulse responses (`booth`, `club`, `hall`, `stadium`), spectral formant EQ, overlap-add STFT resonant sweeps, `1/f` pink noise, physical modal bells/bars/cymbals, Bessel-mode drums, cupped-palm multi-flam claps, and a synthetic vinyl funk-groove scrubber.
  - Rebuilt all 12 original sounds and added **12 new studio sounds (24 pads total)** across **6 categories** (adding **Game**): Crowd Cheer, Drumroll, Cash Register, Crickets, Cartoon Boing, Wrong Buzzer, Correct Chime, Countdown Tick, Power Up, Notification, Doorbell, and Cinematic Whoosh — with 40 ms cold-start pre-roll, 8 s idle tail, click-free `stop_all()` fade-out, and `local_monitor=True` out of the box.
  - Added **5 new synchronized on-canvas reaction styles** in `src/anycam/reactions.py` (**Emoji Cannon Burst**, **Emoji Falling Shower**, **Emoji 360° Explosion**, **Comic Stamp Slam**, and **Energy Shockwave Rings**), plus Soundboard live search, `+ Built-ins`, `Restore 24`, and `▶ Test Pad` live audition inside the Pad Editor (`src/anycam/ui/soundboard_panel.py`).
- **Voice Changer 24-Voice Expansion, Live "Hear Myself" Monitor & Studio Audio Fixes:**
  - Doubled the live Voice Changer from 12 to **24 voices** (`src/anycam/voice_changer.py`, `src/anycam/ui/voice_panel.py`) adding **Radio DJ**, **Titan**, **Darth Mask**, **Demon**, **Ghost**, **Helium**, **Fairy**, **Cyborg**, **8-Bit Retro**, **Pilot**, **Telephone**, and **Underwater**, backed by 3 new real-time NumPy DSP processors (**Tone** dark/bright phase-aligned filter, metallic sweeping **Flanger**, and **8-Bit Bitcrusher**) + live search filter + 3 new Fine-Tune sliders.
  - Added 1-click **🎧 Hear Myself** live low-latency voice-only headphone monitor (`set_voice_monitor()` / `detach_voice_monitor()` / zero-rebuild `detach_audio_monitor()` in `src/anycam/engine/audio.py`, plus `anycam ctl voice hear:on|off|toggle`), an inline **Microphone selector**, live **Input dB meter**, and **🔊 Test Voice** live GStreamer rack audition button right inside **SFX → Voice FX**.
  - Fixed **3 critical live-audio bugs**: set `audiomixer` & `content_audio_mixer` `latency=150 ms` so GStreamer SoundTouch `pitch` buffers are never dropped as late (0% dropouts vs 97% previously), fixed `config.microphone()` to respect the PipeWire/PulseAudio system default microphone (`pactl get-default-source`), and made Voice FX **Mic On/Off** mute/unmute live in place with **zero camera freeze**.

## 1.14.0 - 2026-12-04

- **Real-Time Studio Voice Changer:**
  - Added a live microphone Voice Changer (`src/anycam/voice_changer.py`, `src/anycam/ui/voice_panel.py`) combining native C GStreamer plugins (`pitch`, `audioecho`, `freeverb`) with a stateful NumPy DSP pad probe (time-aligned Radio/Megaphone FIR band-pass + overdrive, Robot ring modulator, Chorus/Vocal Doubler, and Alien LFO vibrato), with **0% CPU when Off** and zero-dropout live parameter tuning.
  - Added **12 built-in voice presets** (Natural, Studio Vocal, Deep Voice, Monster, Chipmunk, Robot, Walkie-Talkie, Megaphone, Cathedral, Cave Echo, Alien, Karaoke Hall), a dedicated **SFX → Voice FX** tab with quick Mic On/Off toggle, synced **Settings → Audio** preset selector, `Alt+Shift+V` hotkey, `anycam ctl voice <preset|off|toggle>`, and `Project.audio.voice_changer` persistence.
- **Studio Karaoke Mode:**
  - Added a complete live Karaoke studio (`src/anycam/karaoke.py`, `src/anycam/ui/karaoke_panel.py`): real-time `audiokaraoke` Vocal Remover + `pitch` Key Shift (`-6..+6` semitones) & Tempo (`75%..125%`) wired directly into `MusicPlayer` with song-anchored position/seek tracking, auto-enabled/auto-reverted Karaoke Hall mic FX, `.lrc` / Enhanced word-synced `.lrc` / `.srt` / `.txt` lyric parser (with live file-mtime reload, instrumental break timestamps, and automatic sidecar discovery), **Tap-to-Sync Lyric Editor** (Play/Pause, Restart `0:00`, `Ctrl+Space`, scroll-preserving in-place stamping), and a 30 fps glowing sweep `KaraokeWidget` teleprompter (`Music → Karaoke`, `Alt+Shift+K`, `anycam ctl karaoke`).
- **"Who Wants to Be a Millionaire" Live TV Game Show:**
  - Added a broadcast-grade interactive quiz show (`src/anycam/millionaire.py`, `src/anycam/ui/millionaire_panel.py`): 60 built-in tiered questions across 15 prize tiers, a full JSON Custom Question Pack Editor (with auto-commit on row switch & automatic persistence), 3 classic Lifelines (**50:50**, animated **Ask the Audience** poll, **30 s Phone-a-Friend** radial countdown with `"TIME'S UP!"` state), clean quiz audio/celebration cues, and a 24 fps hexagonal `MillionaireWidget` overlay with responsive **16:9 landscape & 9:16 portrait** layouts, click pass-through to cameras below, static-frame caching, **SFX → Quiz Show** Host Control Deck, and `anycam ctl millionaire`.
- **Full-Project Reliability, Audio Continuity & Polish Audit:**
  - Fixed **MusicPlayer song-change / restart / re-shuffle bug** across layout, orientation, resolution, and engine rebuilds by keeping a session-owned `MusicPlayer` alive across `restart_engine()` and respecting `autoplay_music=False`; fixed Shuffle `start_index` & `add_tracks()` history preservation, seek-bar groove clicks, Repeat-One preservation, and `http://`/`https://` stream URL validation.
  - Fixed Soundboard & Remote Guest audio on camera-only scenes (`_project_needs_audio()` + standalone local audio fallback while still firing on-canvas visual reactions), made custom Soundboard clip decode asynchronous (zero GUI freeze), fixed Reaction overlay alpha-race & portrait sizing, fixed Karaoke narrow-box crop crash & layer-add sync order, fixed KDE SVG window icon warnings, matched Studio Preview to portrait/landscape aspect ratios, and added full regression tests.

## 1.13.0 - 2026-12-04

- **Studio Soundboard with Synchronized On-Canvas Animation Reactions:**
  - Added a zero-dependency **Polyphonic Studio Soundboard** (`src/anycam/soundboard.py`) featuring **12 built-in procedural 48 kHz stereo SFX** (Airhorn, Applause, Victory Fanfare, Ba-Dum-Tss, Sad Trombone, Vine Boom, Laugh Pop, Record Scratch, Laser Zap, Level Up, Studio Ding, Drama Sting), custom local audio clip decoding (`.wav`, `.mp3`, `.ogg`, `.opus`, `.flac`, `.m4a`, etc.) inside a bounded 64 MB LRU cache (30 s clip cap), and a 16-voice NumPy mixer with smooth `tanh` soft-limiting.
  - Wired Soundboard audio via `interaudiosrc` directly into `AnyCamEngine._content_mixer` with a live level meter (plus an optional feedback-guarded **Hear locally** speaker monitor), so pads automatically flow into recordings, RTMP streams, virtual mic, remote guest return audio, and audio-reactive stage/widget effects with **zero canvas rebuilds**.
  - Added **Synchronized On-Canvas Visual Reactions** (`src/anycam/reactions.py`): overlapping timed bursts supporting all 40+ `particles.PRESETS` animations, physics-driven **Emoji Explosion Bursts**, elastic broadcast **Callout Badges**, and accent-colored **Screen Edge Flashes** on a dynamically attached `zorder=9999` overlay that survives scene switches and auto-detaches when idle for **0% idle CPU/GPU overhead**.
  - Added a Stream Deck-style **Soundboard (`SFX`)** inspector tab & left-rail grid icon (`src/anycam/ui/soundboard_panel.py`) with category filters, Pad Editor dialog (Add / Edit / Duplicate / Reorder / Delete / Restore Defaults), master gain/mute/local-monitor/reactions/**Stop All** controls, conflict-free `Alt+Shift+1..9` & `Alt+Shift+0` hotkeys, `anycam ctl soundboard <pad|stop>` CLI control, `Project.soundboard` persistence, and full German localization.

## 1.12.0 - 2026-12-04

- **Remote Guests — Browser-Based Two-Way Live Video & Audio (WebRTC):**
  - Added a complete native multi-guest WebRTC studio (`src/anycam/guests/`) using GStreamer `webrtcbin` with zero new Python dependencies: hosts generate expiring 192-bit invite links, preview and accept/reject guests in a waiting room (`RemoteGuestsDialog`), and receive each guest as a native `kind="guest"` AnyCam source (independent positioning, scaling, cropping, effects, overlays, visibility, and mixer volume/mute with **zero canvas rebuild** on join, reconnect, or disconnect).
  - Added a zero-install browser studio page (`/guest`) with pre-join green room (display name, camera/mic/quality pickers, live preview + mic level bar, permission-denial & invalid/expired link recovery), waiting lobby, live two-way stage (host feed + self PiP + mic/cam toggles + live in-stage **Devices** switcher using `RTCRtpSender.replaceTrack()` + automatic ICE restart).
  - Added **1x Shared Return-Video Encoder** (`SharedReturnVideoEncoder`, encoding host return video once into VP8 for all VP8 guests) and **True Per-Guest N-1 Panel Audio Mix-Minus** (`MixMinusAudioHub`, letting guests hear the host and each other with zero self-echo), plus live host-dialog preview thumbnails and automatic host-camera unplug fallback.
  - Hardened signaling security & recovery: TLS ≥ 1.2 + CSP + CSRF cross-origin guard + SDP/ICE input validation, keyring-protected TURN credentials, multi-STUN/TURN/TURNS & Force TURN Relay mode, 1-click **Free Public HTTPS Tunnel** helper (`cloudflared` / `tailscale`), waiting-room auto-expiry, immediate bearer revocation on reject/disconnect, single-SSE-per-guest cap, and a 30 s network-drop reconnect grace window + media-stall watchdog.
- **New `x6` and `x8` Multi-Camera / Multi-Guest Layouts:**
  - Added 4 new layouts in `src/anycam/layouts.py`: **`grid-3x2`** (`6× (3×2)`), **`spotlight-6`** (`6× main` — 1 large 16:9 stage + 5 guests), **`grid-4x2`** (`8× (4×2)`), and **`spotlight-8`** (`8× main` — 1 large stage + 7 guests), with `"guest"` included in `GRID_KINDS` so accepted remote guests snap directly into open layout slots.

## 1.11.2 - 2026-12-04

- **Hotfix for v1.11.1 Regressions:**
  - Fixed `attach_recorder()` calling `recorder.begin_epoch(self.pipeline)` with an extra argument (`TypeError` when starting recording).
  - Fixed `SourcePool.acquire()` preserving detailed GStreamer bus errors (including local file paths, while still redacting network credentials) when `set_state(PLAYING)` returns `FAILURE`.
  - Fixed `_handle_pipeline_error()` keeping placeholder status updates intact while avoiding reconnect timer resets when a camera is already quarantined.

## 1.11.1 - 2026-12-03

- **Camera Crash Recovery & Scene Resilience Overhaul:**
  - Fixed `attach_capture()` crashing with `AttributeError: 'SourceChain' object has no attribute 'framing'` on camera reconnect, added `Framing.set_source_size()` + `set_layer_crop()` to recompute `videocrop` and framing margins when camera resolution changes, and cleaned up placeholder chain hooks on reattach.
  - Made `SourcePool._canonical_camera()` retain a stable channel across USB disconnects and `/dev/videoN` re-enumeration so `intervideosink` and `intervideosrc` never desync after a UVC crash; evicted failed unreferenced entries immediately and hid unreferenced errors from quarantining healthy cameras; disabled `sync`/`qos` on live camera `intervideosink` and fixed signal/drain-sink leaks on reconnect.
  - Fixed the 16 ms `_camera_watch` timer-reset deadlock when Studio preview shares a pool entry, handled fatal main-canvas `report.error` via clean rebuilds, preserved incoming scene visibility during `switch_scene()` rollback, resolved default `source == ""` camera recovery + `/dev/videoN` V4L2 rescan + hidden-layer skip + backoff reset, and fixed `reset_wedged_camera_usb()` to use `privileged.run_as_root()`.
- **Full-Project Stability, AI Worker, Audio & UI Fixes:**
  - Fixed slim AI worker isolation (`FaceTrack._find()`, `PersonMask._work()`, portrait RVM shared-memory sizing, `notify_runtime_settings()` forwarding, and zero-size frame protection) plus `ProcessorRunner` dynamic caps sync and safe teardown.
  - Fixed microphone `TransientSpectralDenoiser` NaN/Inf recovery + probe exception guard, 4 s `engine.stop()` EOS hangs (echo probe & silent virtual mic), `reconfigure_mic()` AEC preservation & pause guard, streaming-thread `detach_vmic()` teardown, `attach_recorder()` A/V epoch race & resolution-change detection, RTMP locking/safe tee unlink/downscaled auto-bitrate, `_abort_build()` `qml6glsink` detach, and extra virtual camera sync.
  - Fixed duplicate `ManyCamWindow._tick()`, unmounted `recordings_dir()` startup crash, Virtual Speaker checklist `QListWidgetItem` use-after-free, RTMP keyring `stream_key` preservation when editing `server_url`, Web Source cross-thread Qt teardown / profile-before-page UAF / PTS stamping, `PhoneReceiver` bus-error close & probe cleanup, `FilterSlot` link-before-sync & watchdog locking, user `.cube` LUT visibility, `BassShockwave`/`StageFog`/`NeonStageFrame`/`Ticker`/widget/overlay/model/music-library edge-case crashes and leaks.

## 1.11.0 - 2026-12-03

- **Opt-In Virtual Speaker (`VirtualSpeakerBus`) & Per-App Stream Audio Router:**
  - Added a persistent session-owned Virtual Speaker (`src/anycam/engine/outputs/vspeaker.py`) creating a low-priority PipeWire `Audio/Sink` (`AnyCam Virtual Speaker`, `priority.session=10` so it never steals the system default output) with PulseAudio `module-null-sink` + `module-loopback` fallback, optional local headphone passthrough, and clean app restoration on stop.
  - Added a live **Route running apps to stream** checklist in the Audio panel (`VSpk` pill in the bottom Audio Mixer dock) so users can route individual desktop apps (Spotify, Chrome, games) into the stream while keeping private voice calls and notifications on their headphones, unlocking simultaneous desktop capture + Studio Music Player speaker monitoring with zero feedback loops.
- **Reworked Studio Music Player — Persistent Library, Playlists, Queue & 18 Codecs:**
  - Added a persistent, thread-safe music library (`src/anycam/music_library.py`) with recursive folder import, bulk file import, asynchronous metadata & album artwork extraction (`GstPbutils.Discoverer` / `ffprobe`), favorites, live search/filter, duplicate detection, custom playlists (create, rename, delete, add folders), drag-and-drop queue ordering, Play Next, shuffle/repeat, playback position resume across sessions, and 18 supported audio codecs.
- **Party Stage Pack (17 New Audio-Reactive Visuals):**
  - Wired live audio-level reactivity into `particles.Switcher`, `LaserBeams`, and animated backdrops (`sources.animation_chain()`).
  - Added 8 stage overlay animations (`stage-spotlights`, `stage-pyro`, `stage-fog`, `bass-shockwave`, `neon-stage-frame`, `crowd-glowsticks`, `stage-lightning`, `party-streamers`), 4 beat-reactive animated backdrops (`club-stage`, `disco-floor`, `festival-wall`, `synthwave-stage`), and 5 audio-reactive party widgets (`NeonSignWidget`, `VinylDeckWidget`, `BeatRingWidget`, `VuMeterWidget`, `HypeMeterWidget`) with full live editors and German translations.
- **PipeWire 1.6.x Deadlock Fix & CI Reliability:**
  - Replaced in-process GStreamer `pipewiresink` in `VirtualMicOutput` with a non-blocking `appsink` → out-of-process `pw-cat` feeder (eliminating the `gstpipewiresink.c` `pw_thread_loop_lock` ABBA deadlock that froze engine rebuilds and stalled PipeWire) and switched `pw-loopback` helpers to `stderr=DEVNULL` so unread stderr pipes can never stall the audio graph.
  - Hardened `MusicPlayer` local speaker monitor fallback when an output sink cannot open, guarded optional teardown hooks in `EngineMixin._teardown()`, and updated `--no-hardware` test fixtures to match headless GitHub CI runners cleanly.

## 1.10.0 - 2026-12-03

- **Persistent Virtual Microphone (`VirtualMicOutput`) & echo-free routing:**
  - Replaced in-pipeline `pipewiresink mode=provide` (which dropped ~26% of frames and disconnected calls on every canvas rebuild) with a session-owned `VirtualMicOutput` (`src/anycam/engine/outputs/vmic.py`) using PipeWire `pw-loopback` (`Audio/Sink/Internal` hidden bus → `Audio/Source` public microphone with zero speaker clutter, 0% dropouts, and `PR_SET_PDEATHSIG` crash-safe cleanup), plus automatic PulseAudio (`module-null-sink` + `module-remap-source`) fallback.
  - Added self-feedback loop filtering in `config.list_audio_sources()`, `list_audio_sinks()`, and `microphone()` so AnyCam never selects its own virtual mic or internal bus as an input or monitor.
  - Added live zero-rebuild **VMic** toggle pill in the bottom Audio Mixer dock, **Virtual mic feed** selector (`Mic + Music + Video (no Desktop)` default for zero call echo, `Microphone + Voice FX only`, `Full Master Mix`), Stereo/Mono format, custom device name, and `"virtual_mic"` in `anycam ctl state`.
- **Isolated Studio Music Player (`MusicPlayer` + Music tab):**
  - Moved background music playback into its own isolated GStreamer pipeline (`src/anycam/music.py`) bridged into the studio mixer via low-latency `interaudiosink`/`interaudiosrc` (`120 ms`), preventing corrupt/unsupported files from crashing or deadlocking the canvas and cutting stop latency from ~4.2 s to ~0.2 s.
  - Added a dedicated **Music** inspector tab and 7th left-rail icon (`src/anycam/ui/music_panel.py`) with live zero-rebuild Play/Pause/Stop/Next/Prev/Seek, queue reordering, stream URL support, Shuffle, Repeat (`All` / `One` / `Off`), music-only **Speakers** monitor (with desktop-feedback and Master-Monitor double-audio guards), and live ID3/Vorbis tag sync to `NowPlayingWidget`.
- **Video File Playback Overhaul:**
  - Added canvas-capped RGBA decode sizing (`_capped_video_size`), extra-pad draining to `fakesink`, native `GstPbutils.Discoverer` fallback when `ffprobe` is absent, bounded probe caches, automatic NVDEC fallback (`ensure_working_video_decoders()`) when NVIDIA `libnvcuvid` fails, instant decoder teardown on layer removal, low-latency video audio (`120 ms`), zero-rebuild playlist add/clear, live video transport controls (Play/Pause, frame-accurate Seek, Restart, Loop toggle, live `Replace video file…`), and automatic on-canvas error cards for corrupt clips.
- **Fireworks, Laser & Disco Animations, Audio-Reactive Widgets & Native Background Opacity:**
  - Upgraded **New Year's Fireworks** (7 shell shapes, 5 palettes, grand finale) and added 17 new festive, party, laser, and disco animations (`laser-fan`, `laser-strobe`, `disco-lights`, `laser-tunnel`, `laser-grid`, `champagne-fizz`, `confetti-cannon`, `aurora-ribbons`, `neon-pulse-rings`, `golden-bokeh`, `starfield-warp`, `sakura-gust`, and more) in `src/anycam/particles.py`.
  - Added 5 new animated widgets (`AlertBannerWidget`, `LiveBadgeWidget`, Cava audio-reactive `VisualizerWidget`, audio-reactive 3D `DiscoBallWidget`, `EventCountdownWidget`), 7 geometric card shapes, 8 color palettes, live audio-level feeding from `AnyCamEngine`, and a **Bg opacity (`0–100%`)** slider across all native widgets and all Rich Text card styles so widgets blend natively over video.
- **Software OpenGL (`llvmpipe`) Protection:**
  - Added `gl_renderer()` / `software_gl_renderer()` detection across GPU canvas, GPU preview, and VCam GL conversion so systems falling back to CPU software OpenGL (`llvmpipe`/`softpipe`/`swrast`/`lavapipe`/`swiftshader`) automatically use the fast CPU compositor instead of freezing on software GL threads.

## 1.9.1 - 2026-12-02

- **PipeWire virtual camera & libwebrtc compatibility:**
  - Disabled `pipewiresink`'s `use-bufferpool` (guarded via `find_property("use-bufferpool")` for PipeWire 1.0 compatibility on Ubuntu 24.04) and set `async=False`, eliminating the CPU `pipewirepool0` startup deadlock and `SPA_PARAM_BUFFERS` size-0 negotiation races with libwebrtc clients (Firefox, Chrome, Discord, Vesktop) with zero measurable GPU CPU or latency overhead at `1920×1080@60`.
  - Added explicit `pixel-aspect-ratio=1/1` to `VcamOutput.sink_caps` and `node.nick` to `pipewire_stream_properties()`.
  - Added a timeout-based CPU PipeWire deadlock regression test (`test_pipewire_camera_starts_cleanly_on_cpu_conversion`) verifying startup and live `pipewiresrc` frame delivery within 5 s.
  - Documented `Both` (`v4l2loopback` + PipeWire), Wayland vs X11, Flatpak/Snap portal camera notes, the full `vesktop --disable-features=WebRtcPipeWireCamera` workaround, and live Chrome 158 / Firefox 161 `1920×1080@60` browser-constraint evidence in `README.md`, `docs/MANUAL.md`, and `docs/EVIDENCE.md`.
- **Latency benchmark portability (`bench.py`):**
  - Replaced pad-probe buffer mutation in `run_latency_bench()` with a full-frame procedural stamped source so `anycam bench` works identically across GStreamer 1.24 / Ubuntu 24.04 (without `PadProbeInfo.set_buffer`) and GStreamer 1.28.

## 1.9.0 - 2026-12-02

- **Text & Broadcast Widgets Studio:**
  - Upgraded the Rich Text engine (`src/anycam/overlay.py`, `src/anycam/model.py`, `src/anycam/widgets.py`) with system font discovery, bold/italic, multi-line word-wrap, alignment (`left` / `center` / `right`), 8 broadcast styles (`badge`, `glass`, `neon`, `gradient`, `ribbon`, `caption`, `outline`, `plain`), configurable outline stroke, drop shadow, and live zero-rebuild editing via `RichTextOverlay`.
  - Added native live broadcast widgets (`src/anycam/widgets.py`): **Social Handle Callout** (rotating platform brand badges), **Live Goal Bar** (animated progress bar with `+1`/`+5`/`+10` quick controls & completion pulse), **Counter / 2-Team Scoreboard**, **Now Playing** (non-blocking Linux MPRIS / Spotify / AnyCam Music card with animated equalizer bars), and **Scannable QR Code Card** (`segno` / `qrencode`), plus upgraded **Lower Thirds** (5 new brand templates: `TikTok`, `Twitch`, `YouTube`, `Glass`, `Gradient`), **Timer** (`toggle_pause`, `add_seconds`, `finish_text`), and **Ticker** (live scroll speed).
  - Built a dedicated **Widgets** inspector (`src/anycam/ui/widgets_panel.py`) and 6th left-rail icon with an **Add** visual gallery (11 native + web widgets with TikTok 9:16 portrait-aware placement & StreamElements/Streamlabs/TikFinity CSS presets) and a live **Edit** panel with colour swatches, instant updates, and double-click-to-edit directly on the preview canvas.
- **Full-project audit & regression fixes:**
  - Made `ProceduralSource` and `web_chain()` start feeder threads lazily on GStreamer `appsrc` `need-data` with `weakref`-guarded loops and finalizers, eliminating worker thread leaks on unstarted or abandoned pipelines.
  - Enforced `pixel-aspect-ratio=1/1` and `add_borders=True` on the virtual camera tap (`taps.py`) so 9:16 TikTok vertical scenes pillarbox cleanly instead of stretching horizontally in 16:9 virtual cameras.
  - Preserved real layer effects when saving or quitting while tray **Bypass effects** is active (`desktop.py`, `project_io.py`, `engine_control.py`), added missing shutdown timer cleanup and immediate tray badge updates on `start_engine()`.
  - Made `NowPlayingWidget` MPRIS polling asynchronous (non-blocking) with clean `source="mpris"` isolation, added `validate_web_url()` enforcement in the Web Widget editor, enabled drop shadows on `plain` text, triggered crisp procedural widget rebuilds on canvas resize, synced light-theme `ToggleSwitch` tracks and manual extra RTMP live counts, passed row `stride` to the LAN `/watch` MJPEG encoder, and cleaned duplicate keys from `de.json`.

## 1.8.0 - 2026-12-02

- **Multi-platform streaming & TikTok Live integration:**
  - Added first-class **TikTok Live** support (editable regional RTMPS Server URL + masked Stream Key from TikTok LIVE Center) alongside **YouTube, Twitch, Kick, Facebook, Instagram, X (Twitter), Rumble, and Custom RTMP/SRT** in a unified `PLATFORMS` catalog (`src/anycam/streaming.py`).
  - Added keyring-protected `OutputConfig.stream_targets` (`StreamTarget`, `credentials.protect_value`, `scrub_secrets_in_file`) with seamless migration from legacy `rtmp_url`/`rtmp_extra_urls`.
  - Added an always-visible **PLATFORMS** badge toggle strip inside the main Studio monitor card, a dedicated **Stream** tab on the left vector-icon rail and Right Inspector, 2× HiDPI `QPainter` brand badges (`platform_badge_icon`), modern pill switches (`ToggleSwitch`), live per-platform status badges (`ARMED` / `LIVE` / `RETRY` / `ERROR`), hot-toggling during live broadcasts, and one-click `9:16` vertical resolution presets (`1080×1920`, `720×1280`).
- **TikTok 9:16 vertical layouts:**
  - Added **`TikTok 9:16`** (vertical full screen) and **`TikTok 2-stack`** (top camera + bottom screen/gameplay) presets to `LAYOUT_PRESETS` with distinct 9:16 phone-frame thumbnails; selecting a TikTok layout automatically switches the canvas to `1080×1920` and returning to a landscape layout restores your prior landscape resolution. Added `1080×1920 (9:16)` and `720×1280 (9:16)` to the top-bar resolution picker.
- **On-demand virtual camera wake/sleep & smart tray:**
  - Added `LoopbackConsumerMonitor` (`src/anycam/engine/outputs/loopback_watch.py`) using kernel `V4L2_EVENT_PRI_CLIENT_USAGE` (`VIDIOC_SUBSCRIBE_EVENT` + `poll(POLLPRI)` + `VIDIOC_DQEVENT`) with `/proc/<pid>/fd` fallback and opt-in **Sleep camera when idle in tray (wake on demand)** in Settings → Output.
  - Added status-badged tray icons (idle grey, live green, bypassed amber, recording crimson) and live **Bypass effects** in the tray menu.
- **Image quality, driverless LAN viewer & latency benchmark:**
  - Upgraded `touchup:night` with luminance-gated motion-adaptive temporal shadow denoising (preserving bright highlights without ghosting) and `touchup:smooth` with an ITU-R BT.601 YCbCr skin-tone mask + YuNet eye/mouth landmark preservation.
  - Added opt-in token-protected driverless LAN browser / MJPEG viewer (`/watch` and `/api/stream.mjpeg` over local HTTPS, off by default, capped at 6 clients, zero-cost when idle).
  - Added `anycam bench` CLI visual-barcode glass-to-glass latency benchmark (`--width`, `--height`, `--fps`, `--filter`, `--canvas`, `--vcam`, `--json`).

## 1.7.0 - 2026-12-02

- **Obsidian Broadcast Pro UI redesign:**
  - Rebuilt the studio window around a sleek top command bar (with live `Go Live`, `Record`, `Virtual cam`, `Studio` mode, and resolution/FPS selectors), slim 54 px left vector-icon rail, rounded hero Program monitor with floating action pill toolbar (`Select`, `Crop`, `Draw`, `Snapshot`, `Multi-view`, `Fullscreen`), segmented inspector tabs with clean underline `Browse | Adjust` sub-tabs, and a compact bottom dock pairing 16:9 Scene cards with a live **3-channel Audio Mixer** (`Mic`, `Desktop`, `Music`) featuring mute buttons, live gain sliders, and 12-segment LED dB meters.
  - Added live engine audio controls (`set_desktop_gain/muted`, `set_media_gain/muted`) so all three bottom-dock mixer channels adjust without rebuilding the canvas.
- **16 Design Bubble personalities & theme fidelity:**
  - Expanded Settings → Personality from 8 to 16 WCAG-AA-verified themes, switching the default to neutral **Obsidian Slate** and adding **Crimson Studio**, **Cyber Magenta**, **Nordic Frost**, **Lavender Mist**, **Copper Espresso**, **Matcha Olive**, and **Warm Sand** (second light mode alongside cobalt-accented **Paper Daylight**).
  - Removed all hardcoded mint accents across the canvas (`preview.py` selection outlines, handles, snap guides, blur-region boxes), layout/scene thumbnails, and web-source placeholders so every UI surface follows the active personality and **Mint Studio** remains the sole mint theme.
- **Audit fixes, UI wiring & hardening:**
  - Fixed live RTMP attach crash (`OutputConfig.rtmp_extra` → `rtmp_extra_urls`) when clicking **Go Live** while preview is running.
  - Wired GUI controls in Settings → Output/Stream for per-output Size/FPS overrides (`record`, `stream`, `vcam`) and `ndi_name`, and fixed `_start_recorder()`, recording rotation, and `_sync_extra_vcams()` to honour per-output overrides.
  - Added kernel boot-ID expiry for session-only `nftables` firewall rules so **Allow phones** reappears properly after reboot; moved Studio Preview teardown off the Qt UI thread; switched `WebPageGenerator` to an off-the-record in-memory `QWebEngineProfile`; fixed ghost `+` slot buttons during resize.
  - Added `autouse=True` `isolated_xdg_dirs` test fixture, fixed `test_effect_worker.py` env mutation and `test_recorder.py` HEVC hardware gating, removed `continue-on-error` on `test-keyring` and `pkgbuild` CI jobs, updated README with fresh UI screenshots, and reconciled `TODO.md` / `PARITY.md`.

## 1.6.0 - 2026-11-25

- **Major studio features:**
  - **Studio Mode live second Preview monitor:** Side-by-side live Preview for the staged next scene sharing `SourcePool` with Cut and Transition (lazily created while Studio mode is active).
  - **4 stackable live filter slots** per layer (expanded from 2), **GPU smoothstep chroma key + spill suppression** in `BALANCE_SHADER` (plus CPU spill suppression), **3D perspective head-pose & expression-aware face masks**, and **3D `.cube` LUT** support.
  - **New sources:** Web page source (`+ Web page`, optional `QtWebEngineWidgets` with transparent background & custom CSS), Window / Game capture (`+ Window / Game` for `obs-vkcapture`/PipeWire nodes, X11, and portal windows), feature-detected **NDI** input & output (`ndisrc`/`ndisink`), LibreOffice **PPTX/ODP slides**, and post-compositor **whiteboard region blur** (`Blur` tool in the Draw bar).
  - **Pro audio & outputs:** Live-swappable microphone DSP (`engine.reconfigure_mic()`), acoustic **echo cancellation** (`webrtcechoprobe` + `webrtcdsp`), real-time **transient & keyboard click suppressor**, optional **phone camera microphone audio**, **multiple virtual cameras** (extra loopback devices + multi-node PipeWire cameras), **per-output resolution & FPS overrides** (record, stream, vcam), and **live RTMP attach/detach** without canvas rebuild.
  - **Settings & Personality:** Reorganised Settings sidebar with live **Design Bubble** themes (8 built-in personalities including light theme `Paper Daylight`), **Paired phones** management UI (list, forget selected, forget all), actionable **first-run checklist**, and plain **nftables** firewall support.
- **Performance, security & hardening:**
  - Slim downscaled `InferenceWorker` IPC (~1–2 ms vs 21–27 ms full-frame) for isolated built-in AI effects, shared single-pass YuNet face detection across all 42 face/mask thumbnails, fast Pillow/numpy processor optimisations, and lazy Diagnostics cost measurement.
  - Audio-mix persistence across record/restart, fixed recording dialog Close handling, GPU-canvas stall fallback, masked RTMP URL input & scrubbed scene exports, DNS SSRF blocking in `content.py`, HTTPS-only model download redirects, IPv6 phone TLS/firewall support, stable camera `by-id`/`by-path` matching with UVC backoff & explicit USB reset, and PyGObject-safe writable `Gst.Buffer` probes.
- **i18n, packaging & CI:**
  - Expanded German translation (`de.json` + `QComboBox`, `QTableWidget`, spinbox, and `OverlayPanel` live translations), updated `.deb` / `PKGBUILD` / Flatpak recipes, added `shellcheck` + `.deb` smoke build in CI, and validated `workflow_dispatch` tags in `release.yml`.

## 1.5.1 - 2026-11-20

- **Security hardening:** Replaced pickle IPC across the untrusted effect-pack worker boundary with bounded
  JSON framing (`effect_worker.py`); hardened `yt-dlp`/`pdftoppm` invocations (`--ignore-config`, `--`, SSRF
  blocking); blocked path traversal in `emoji.load()`; made project `.bak` backups and OpenSSL TLS keys
  owner-only (`0600`) atomically; passed QR pairing secrets to `qrencode` via stdin instead of `argv`; added
  Slowloris request deadlines, pre-body auth checks, `frame-ancestors 'none'` / `X-Frame-Options: DENY`
  headers, and atomic pairing/session teardown in the phone HTTPS server; moved the default instance/control
  socket into `XDG_RUNTIME_DIR` (`0700`) with `UserAccessOption`; expanded URL/secret redaction.
- **Engine, streaming & recording stability:** Fixed dynamic tap attachment onto running `tee` pads and
  sync-before-link errors; fixed shutdown EOS deadlocks with media audio beds and video-layer audio; added
  thread locking, negative `dts` clamping, stale 1000-hour `dts` clearing, and bus polling in `Recorder`;
  fixed RTMP+audio linking (`flvmux` explicit `"video"`/`"audio"` request pads), mixed SRT primary + RTMP
  extra targets, SRT segment re-basing, canvas clock propagation to initial publishers, and reconnect/teardown
  races; fixed file A/V sync, `VcamOutput` thread safety and `"both"` fallback/upgrade, fractional V4L2
  framerates, HTTP Basic Auth MJPEG probing, CPU RGB levels, and `gl_preview` non-variadic `g_object_set_property`.
- **Effects, ML & GUI fixes:** Propagated GPU (`inference`) and RVM (`segment`) settings to isolated workers;
  fixed `RemoteProcessor`, `Background`, `SlowJob`, `FilterSlot`/`SwapGate`, and animated mask cache races
  and memory bloat; fixed GPU preview recovery use-after-free order (`stop_engine` before `disable_gpu`),
  cross-thread `diag_log` updates, re-entrant `_run_with_ui()` guards, overlapping `QGridLayout` controls in
  Settings → Output and Layers/Sources, classic UI `reload_project()`, Undo framing/animation restoration,
  scene/Studio/motion sync, `ManyCamWindow` `last-project` loading and no-autosave-on-launch, `OverlayPanel`
  and `PhonePairDialog` cleanup, `a11y` scrollbar Tab stops, Wayland `setDesktopFileName`, and `pkexec`
  `stdin=DEVNULL`.
- **Packaging, CLI, scripts & CI:** Made bare `anycam` default to launching the GUI; fixed `soak.py`,
  `compat.py`, `demo.py`, `.deb` runtime dependencies (`gstreamer1.0-x`, `ffmpeg`, GIR typelibs, `.dist-info`,
  512×512 icons), Arch `PKGBUILD`, `scripts/`, `web/` test pages, CI/release workflows, and `--no-hardware`
  test isolation.

## 1.5.0 - 2026-11-14

- **Keyring.** Stream keys (RTMP and extra destinations), SRT passphrases and stream ids, and network
  camera passwords are kept in the desktop keyring (Secret Service through libsecret), not in the project
  file. A saved project holds `${secret:<id>}` references; the app resolves them when it opens the file.
  Opening an older project moves its secrets across and scrubs the file, its `.bak` and its `.corrupt` copy.
  With no keyring the secret stays in the owner-only file, as before. A project opened on a computer whose
  keyring lacks the entry asks for the key again.
- **Crash safety.** Everything printed to stderr is also written to `~/.local/state/anycam/anycam.log`
  (masked, rotated), and a native crash leaves every thread's stack there. A marker file notices an unclean
  exit and the stage it happened in; the next start offers **safe mode** (`anycam gui --safe-mode`: CPU
  canvas, image preview, no virtual camera, phone link or AI effects; nothing is saved to the project).
  A project that will not load is moved to `set-aside/` (never deleted) and the last good `.bak` is offered.
  New: `anycam repair`. Diagnostics gets **Open log folder** and **Copy log**.
- **Encoder probing out of process.** `anycam encoders` encodes a few frames with every encoder in a child
  process; a crash or hang there cannot reach the app. NVENC is now judged by a real test encode, not by
  `nvidia-smi`. The answer is cached until the AnyCam version, GStreamer, the kernel or a graphics driver
  changes. Settings → Output lists only encoders that passed, says why the others did not, and can test again.
- **`anycam ctl`.** Drive the running window from a terminal or a key binding (`record`, `mute`,
  `scene <name>`, `state`, `list`, and every hotkey action). The instance socket is owner-only and the phone
  remote now runs through the same action table.
- **After Stop**, the window says how long the recording is, its size and picture size, and whether it has
  sound or was not closed cleanly, with **Play** and **Show in folder**.
- Housekeeping: test files are named after features, plans live in `plans/`, `docs/MANUAL.md` is the user
  guide, and the Flatpak and AppImage recipes (never built) moved to `packaging/unsupported/`. CI gains a
  real-keyring job and an Arch `makepkg` job (neither seen green on GitHub yet).

## 1.4.0 - 2026-11-12

- Audit fixes (2026-11-12, 11 items): the GPU preview no longer crashes on startup with an `ImportError`
  (`from . import gl_preview` had no module); switching scenes with the GPU preview no longer deadlocks the
  GUI thread (the preview sinks no longer wait for preroll, which stalled canvas startup; layer chains are
  stopped before they are unlinked, and layer audio unlinks before it stops); quitting
  with the GPU preview no longer blocks for >8 s (the shutdown flag is set after the engine step, even when
  it fails); motion detection and the floating panel get frames again under the GPU preview through a small
  CPU tap (on the GPU canvas it scales on the GPU and downloads a small texture: scaling full-size frames on
  the CPU segfaulted about every other run during an NVENC recording); recordings made with the GPU preview
  no longer lose their sound after the first few buffers (the audio mixer's output is pinned to 48000 Hz;
  an early first aggregation had made it 44100 Hz and then switched); a stale publisher can no longer flip a torn-down stream back to "live"; a reconnect now forces a
  keyframe from the retained encoder; effects no longer flash off while the worker starts or restarts (the
  last good frame is held); monitoring to the sink whose monitor source is the desktop capture no longer
  feeds back; a failed or timed-out `pdftoppm` render no longer leaves partial pages cached forever; and the
  PKGBUILD installs the AppStream metainfo only when the tarball has it and checks with `python-pytest`.
- **Changed:** AI effects now run in-process by default (measured 21–27 ms/frame through the worker against
  0–5 ms in-process at 1080p). Effect packs still always use a worker; **Settings → AI effects** can isolate
  all AI effects again.
- Audit fixes (2026-11-11): see `docs/REGRESSIONS.md` for the list. Highlights: the frame overlay is no
  longer re-rendered on every colour-slider change, "Allow phones" works with ufw on Debian/Ubuntu, capture
  errors keep the device or file path, `~/` video paths work, network streams reconnect with backoff,
  the phone link caps connections and remakes its certificate when the LAN address changes, the recorder
  reports whether a file was closed cleanly, and shutdown always saves the project.
- `anycam doctor` and `scripts/setup.sh` check one shared list of required GStreamer elements; the new
  `anycam elements` command prints the missing ones.
- The virtual camera's on/off choice is remembered across launches.
- CI runs `ruff` (defect rules) and reports coverage.
- Added `CONTRIBUTING.md`, `SECURITY.md` and `NOTICE`.
- Audio: a meter per input and for the output, the sound of video layers (volume, mute), music loop,
  shuffle and playlist, gate/compressor/EQ presets, sync offsets, a monitor output and a virtual microphone.
- Streaming: several destinations from one encode, each with status and reconnect (1–30 s backoff); YouTube,
  Twitch, Facebook and Kick presets; `rtmps://` and `srt://` addresses; SRT output; stream and recording
  bitrate; a disk guard that stops and saves a recording before the disk fills.
- Effect packs always run in a worker process, and AI effects can (off by default); a crash or hang there
  only costs the effect. Effect packs (`docs/EFFECT_PACKS.md`) and favourites.
- Content: PDF slides, video-site links through `yt-dlp`, MJPEG IP cameras, motion detection (switch scene,
  notification), a floating always-on-top panel.
- Phone remote (`/remote`) for scenes, mute and record over the paired HTTPS link; off until switched on.
- Packaging recipes (`packaging/`), `anycam check` and a first-run checklist, `scripts/compat-matrix.py`.
- Fixed: a silent video clip no longer stops looping; a GL conversion probe can no longer hang the
  diagnostics; the playlist timer follows the caller's clock.
- Layers have a fit mode (contain, cover, stretch), flips, a quarter-turn rotation, zoom and pan; zoom and
  pan change live. A layer box may leave the canvas (numeric entry), and RGB levels join the colour sliders
  (GPU canvas).
- Scenes arrive with a transition (fade, slide, wipe) and Studio mode stages the next scene for Cut or
  Transition. A "Rounded corners" filter and `scripts/bench_canvas.py`, a CPU-per-frame benchmark reported
  relative to a baseline run, were added.

## 1.3.2 - 2026-11-08

Review fixes (screen shares, CPU fallback, hidden GPU preview, frame loader) and a frame overlay that does
not need glycin.

## 1.3.1 - 2026-11-08

README with the known limitations spelled out.

## 1.3.0 - 2026-11-08

GPU canvas and preview, PipeWire camera output, tray icon and global shortcuts.

## 1.2.1 - 2026-11-07

The Stage and the virtual backgrounds are named apart.

## 1.2.0 - 2026-11-07

Microphone noise suppression, 1080p60 effects, optional CUDA for the AI models, Robust Video Matting cut-out
(downloaded on request).

## 1.1.0 - 2026-11-07

Phone camera by QR code and the one-time virtual camera setup.

## 1.0.3 / 1.0.2 / 1.0.1 - 2026-11-06 to 2026-11-07

Removed-layer disposal, camera reuse and usable camera modes (1.0.3); audit and live-check fixes (1.0.2);
first patch release (1.0.1).

## 1.0.0 - 2026-11-06

Effects, themed content, the About tab and the release workflow.
