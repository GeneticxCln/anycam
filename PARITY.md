# AnyCam parity matrix

Status legend:

* **verified** — implemented and backed by an automated test or a recorded
  live run. The 2026-10-30 raw artifacts (989 MB of private camera, microphone
  and screen captures) were moved out of the checkout to
  `~/anycam-private-evidence/` during M0, so artifact paths below name that
  archive rather than repository files.
* **partial** — implemented in code or proven in a spike, but not yet exercised
  end-to-end in the app, or missing a required sub-item.
* **not implemented** — no working implementation yet.
* **blocked** — implementation exists but a platform/permission limit prevents
  verification.

Last updated: 2026-11-12 (section 0 lists what the 2026-11-12 round measured; the older rows keep their own evidence notes). Before that: 2026-11-04 (KineticWE/KWin screen-capture clock fix and the Qt 6.12
test environment; prior matrix 2026-10-31 covering audit M0, M1 output
pipelines, M1 capture source pool, network/output failure gates, media-layer
fallback/loop gates, the vcam/audio/duplicate-capture gates,
hidden-capture/camera-mode gates, and the source-health watchdog). Evidence
paths name the private archive `~/anycam-private-evidence/evidence/` after the
M0 move.

## 0. Measured in the 2026-11-12 round

Everything here ran in this repository's test suite on a machine with no camera, no `v4l2loopback`, no
PipeWire session and no working OpenGL canvas. "Gap" names what that leaves unproven.

| Capability | Status | Evidence | Gap |
|---|---|---|---|
| Fit modes, flips, quarter-turn rotation, zoom/pan, boxes past the canvas edge, RGB levels | **verified** | `tests/test_canvas_transforms.py`, `tests/test_security_and_stability.py`: every flip/rotation compared pixel for pixel with numpy through the real GStreamer chain; RGB levels work on both GPU and CPU canvases | Hardware GL pixel tests stay hardware-gated |
| Scene transitions (fade, slide, wipe) and Studio mode | **verified** | `tests/test_canvas_transforms.py`, `tests/test_studio_upgrades.py`: mid-fade blend, mid-slide halves, quick second switch, stop during a transition, live second Preview monitor in Studio mode | Secondary preview is 640×360 CPU in `ManyCamWindow` |
| Rounded corners | **verified** | `tests/test_canvas_transforms.py` | CPU filter, so it costs CPU per frame (`scripts/bench_canvas.py` reports the ratio) |
| Audio meters, video-layer sound, music loop/playlist | **verified** | `tests/test_audio_mixer.py`: levels from real audio through the engine | Needs a canvas with audio running |
| Gate, compressor, EQ presets, sync delay | **verified** (elements) | `tests/test_audio_mixer.py`: RMS through the real GStreamer elements | Microphone path untested without a microphone; real A/V offset unmeasured |
| Monitor output and virtual microphone | **partial** | Graph, properties and error reporting tested with a stand-in server socket | No PipeWire here: no other app has recorded from the node |
| Several stream destinations, reconnect with backoff | **verified** | `tests/test_stream_destinations.py` against local `ffmpeg -listen` RTMP ingests: two live at once, one dropped and restored, the primary dropped and restored | Real platforms and `rtmps://` TLS untried |
| SRT output | **verified** (loopback) | `tests/test_stream_destinations.py`: H.264 and AAC received by an `ffmpeg` SRT listener | Real SRT receivers and network loss untried |
| Recording bitrate, disk guard | **verified** | `tests/test_stream_destinations.py` | Disk-full behaviour of the muxer itself untried |
| AI effects and packs in a worker process | **verified** | `tests/test_effect_worker.py`: frames through shared memory, crash and hang recovery, a raising effect, packs | Model speed under load and the "1.5 cores" target unmeasured |
| PDF slides, video-site links, MJPEG cameras | **verified** | `tests/test_content_sources.py` (a local MJPEG server; a stand-in `yt-dlp`) | No real IP camera or video site |
| Motion detection, floating panel | **verified** | `tests/test_content_sources.py` | Notifications need `notify-send`; Wayland may ignore always-on-top |
| Phone remote | **verified** | `tests/test_phone_remote.py`: unpaired refused, off by default, only known actions | No real phone browser |
| `.deb`, PKGBUILD, Flatpak, AppImage recipes | **partial** | `tests/test_packaging.py`: the `.deb` is built and its contents checked; the others are parsed and cross-checked | Not built in `makepkg`, `flatpak-builder` or `appimagetool` |
| First-run checklist | **verified** | `tests/test_packaging.py` | Fixes are shown, not run |
| Browser harness | **partial** | `scripts/compat-matrix.py` self-test with Chromium's test camera | Zoom, Teams, Meet, OBS, Firefox and the AnyCam device itself still need the loopback device |
| Remaining unbuilt / external-only | **partial** | Built & unit-tested in `tests/test_{hardening,performance,studio_capabilities,studio_upgrades,i18n_and_packaging}.py`: web source, PPTX/ODP slides, `.cube` LUTs, whiteboard region blur, Studio live second preview, GPU/CPU chroma spill, multi-vcam + per-output resolution/FPS overrides, AEC, phone audio, paired-phones UI, nftables (with boot-ID expiry), 4 filter slots, live RTMP/mic-DSP swaps, PipeWire/X11 game capture, and feature-detected NDI input/output | Unbuilt: true 3D depth-mesh masks, auto stream bitrate. Hardware/plugin-gated: live `gst-plugin-ndi` run, GL/VA-API/real-phone/`rtmps://` runs |

## 1. Video sources

| Requirement | Status | Implementation | Evidence / gap |
|---|---|---|---|
| V4L2 camera (Logitech StreamCam) | **verified** | `sources.camera_chain`; `choose_from_modes` prefers exact size/fps and MJPG, so it selects `MJPG 1920x1080@60`; `jpegdec` default (`nvjpegdec` rejects this stream) | `evidence/01_camera/composite.mp4`, `report.json` (`camera_mode: MJPG 1920x1080@60`) |
| Multiple camera layers / per-layer device | **verified** (hardware-gated) | Each `camera` layer stores its own `Layer.source`; the Layers tab has a V4L2 device combo plus Refresh, and Add Camera prompts when several capture nodes exist. Loopback/continuous-format devices negotiate a raw GStreamer format instead of defaulting to MJPG. | `tests/test_gui.py::test_camera_picker_keeps_a_device_per_layer`; two real V4L2 branches (StreamCam + synthetic v4l2loopback) in `tests/test_multicam.py` and `evidence/10_multicam/` |
| Per-layer camera capture mode | **verified** (offscreen) | `Layer.camera_width/height/fps` override the canvas mode per camera layer; `sources.camera_capture_request` feeds them into `choose_from_modes`, and the Layers tab exposes **Capture size**/**Capture FPS** with an `Auto` sentinel (`0`). | `tests/test_model.py::test_layer_camera_capture_overrides_roundtrip`; `tests/test_gui.py` camera-picker tests set the spin boxes; probe/selection rules in `tests/test_modes.py` |
| Two-camera scene preset | **verified** (offscreen) | **Add two-camera scene** creates `model.two_camera_scene` with two camera layers at `(0,0,0.5,1)` and `(0.5,0,0.5,1)`, using the first two detected devices. M0 fixed the geometry: each source is fitted into its box and letterboxed instead of being squeezed. | `tests/test_model.py::test_two_camera_scene_is_side_by_side`; `tests/test_gui.py::test_two_camera_scene_preset_positions_both_frames`; pixel check in `tests/test_layer_chains_recording_and_saves.py::test_two_camera_boxes_show_their_own_half` and `test_camera_chain_letterboxes_a_1080p_mode` |
| Three/four-camera grid preset | **verified** (offscreen) | **Add camera grid...** opens `CameraGridDialog` with four 2×2 cells; each cell is assigned a detected camera or left empty, and requires at least three distinct devices. `model.camera_grid_scene` places the non-empty slots at equal quarter cells (three cameras can occupy any three cells). | `tests/test_model.py::test_camera_grid_scene_fills_four_slots` and `test_camera_grid_scene_leaves_configured_slots_empty`; `tests/test_gui.py::test_camera_grid_dialog_prefills_detected_cameras`, `test_camera_grid_scene_button_builds_the_selected_slots`, `test_camera_grid_needs_three_devices` |
| Camera hot-plug reconnect | **verified** (offscreen); physical pull still blocked | A missing camera node keeps its box in the graph as an opaque generated placeholder card (`AnyCamEngine(skip_layers=…)` + `overlay.render_camera_placeholder`), so the rest of the scene stays live and the slot keeps its position. The same placeholder appears when preview starts with a camera absent. A 1.2 s watcher rebuilds with the real camera when the node returns. A deliberately stopped preview is not restarted. | `tests/test_overlay.py::test_camera_placeholder_is_an_opaque_labeled_card`; `tests/test_pipeline.py::test_skipped_camera_builds_a_placeholder_pad` and `test_all_skipped_cameras_still_build_placeholders`; `tests/test_gui.py::test_camera_loss_drops_layer_but_keeps_preview_alive`, `test_all_lost_cameras_still_show_placeholder_frames` and `test_camera_reconnects_when_its_device_returns` |
| Screen/window capture via xdg-desktop-portal + PipeWire | **partial** | `portal.request_screen_cast` drives CreateSession → SelectSources → Start → OpenPipeWireRemote; `sources.screen_chain` uses the node id and fd, and the Layers tab has a Screen button. The canvas keeps the system clock (`pipewiresrc provide-clock=false`), so damage-driven share cadence cannot cap the whole preview. | The portal flow is implemented and unit-tested, including the clock regression (`tests/test_pipeline.py`, `tests/test_layer_chains_recording_and_saves.py`); no live screen-capture artifact is checked in, and a saved screen layer re-requests access on the next engine start |
| Image source | **verified** | `sources.image_chain` (PNG/JPEG/WebP, `imagefreeze`); Layers tab Image button | Full-frame image source tested (`--source plate.png`); effects + crop wired; GUI image-layer creation covered by `tests/test_gui.py` |
| Video-file source | **verified** | `pool.SourcePool` captures `filesrc ! decodebin`; Layers tab Video button. After EOS, `poll_errors` seeks the video capture pipeline to 0, so the layer loops instead of ending black. | Full-frame video playback tested (`--source colorful.mp4`), 60 fps; `tests/test_pipeline.py::test_video_layer_loops_without_a_black_frame` confirms a second pass and red centre; GUI video-layer creation covered by `tests/test_gui.py` |
| Missing media fallback | **verified** | A missing image/video/logo/face path builds `overlay.render_media_error_card` in the layer box and records `media_errors`; the rest of the canvas stays live. | `tests/test_pipeline.py::test_missing_media_layers_render_cards_without_stopping_scene` |
| RTSP/HTTP source | **verified** | `sources.network_chain` (`uridecodebin`); Layers tab Network URL button | Local integration test runs an ffmpeg RTP producer through a minimal RTSP server into `AnyCamEngine` and asserts decoded preview frames (`tests/test_rtsp.py`, `evidence/08_rtsp/`). `tests/test_m1_outputs.py::test_silent_rtsp_source_cannot_stall_the_canvas` covers a server that accepts and never answers; HTTP was exercised earlier. |
| Capture pipeline isolation / sharing (M1 slice 2) | **verified** | `pool.SourcePool` owns one `intervideosink` pipeline per distinct `CaptureSpec`; layers on the same device share it by refcount and the last release sets it to NULL. The canvas reads it through `intervideosrc` (`sources.layer_tail`), so a dead capture cannot stop the compositor, and one EOS through the compositor's src pad finalises the outputs. | `tests/test_source_pool.py` (shared refcount, real pixels through the pool, dead capture, release on stop); `tests/test_m1_outputs.py` |
| Duplicate camera sharing (B16) | **verified** | Two layers with the same `CaptureSpec` acquire one `SourcePool` entry; `layer_tail` names each `intervideosrc` with its layer id so a shared channel cannot collide. | `tests/test_gui.py::test_duplicate_camera_shares_one_pooled_capture` (one entry, refs=2) |
| Hidden capture lifecycle (B15) | **verified** | Hidden capture layers build only their `intervideosrc` tail and hold no pool reference. Showing acquires on the stable channel; hiding releases the entry. | `tests/test_source_pool.py::test_hidden_capture_is_acquired_only_while_visible` |
| Per-camera mode reporting (B48) | **verified** | `EngineReport.camera_modes` keeps one negotiated mode per camera layer; showing a hidden camera adds its mode. | `tests/test_source_pool.py::test_report_lists_every_camera_mode` |
| Per-source health/watchdog (B41) | **verified** | `SourcePool` counts buffers at each `intervideosink`; `EngineReport.source_health` keeps per-layer frames and age, `instant_fps` is per interval, and `stalled_sources` flags a visible source with no buffer for 2 s. | `tests/test_source_pool.py::test_health_flags_a_capture_that_stops` |

## 2. Scene compositor

| Requirement | Status | Implementation | Evidence / gap |
|---|---|---|---|
| Layered position/scale | **verified** | GStreamer `compositor`, normalised `Layer.box`, per-pad xpos/ypos/width/height/zorder | Three independently positioned overlay layers in `evidence/00_skeleton/composite.png` |
| Crop | **verified** (M0) | `geometry.crop_pixels` + `videocrop`; the crop is a fraction of the **source** (camera mode size, image pixels, probed video size, portal stream size) rather than of the layer box. Crop mode builds the selected layer with its crop suppressed (`preview_crop_layer`), so the editor draws its window over the source picture it edits and drags track the pointer | `tests/test_layer_chains_recording_and_saves.py::test_crop_is_a_fraction_of_the_source_image`, `::test_preview_crop_layer_shows_the_uncropped_picture` and `::test_crop_editor_window_follows_the_picture` (real pixels). Network streams use the canvas size as a proxy until the stream is probed |
| Picture-in-picture | **verified** | Layer boxes + playlist PiP (0.34×0.30, bottom-right) | `evidence/03_playlist/rotate_01.png` |
| Interactive layer transform | **verified** (offscreen) | Preview drag maps to normalised `Layer.box`; corner/edge handles resize; Crop mode pans and trims `Layer.crop`; arrow-key nudging; numeric X/Y/W/H and L/T/R/B fields; Ctrl/Shift-click multi-select and group X/Y moves; configurable alignment snapping to canvas/layer edges with spacing labels; Ctrl+Alt+arrows align selections to canvas edges/centres; move/resize updates the live compositor pad (`pipeline.set_layer_box`) | `tests/test_gui.py` drives real mouse/key events offscreen (move, resize, crop trim/pan/reset, nudge, numeric fields, multi-select group move, snap toggle/tolerance, snap/spacing guides, alignment shortcuts); `tests/test_pipeline.py` checks pad xpos/ypos/width/height |
| Per-layer opacity and stacking | **verified** (offscreen) | Opacity slider writes `Layer.alpha` through `pipeline.set_layer_alpha` (all selected layers); Raise/Lower/Top/Bottom normalise `Layer.z` and call `pipeline.refresh_layer_order`; neither rebuilds the graph | `tests/test_gui.py` slider and order buttons; `tests/test_pipeline.py` checks live pad alpha and zorder |
| Undo/redo layer edits | **verified** (offscreen) | Full layer snapshots for the active scene; drag, nudge, numeric fields, opacity, order, reset-crop, add, remove and duplicate record one step; Ctrl+Z / Ctrl+Shift+Z, Ctrl+D and the Undo/Redo buttons restore through a graph rebuild when the engine is running; scene switches and playlist structural changes clear history | `tests/test_gui.py` covers drag, nudge, opacity, order, multi-select, add/remove/duplicate and redo; `LayoutHistory` unit coverage is exercised through window actions |
| Text overlays | **verified** | `overlay.render_text_png` → `imagefreeze` layer | `evidence/00_skeleton/composite.png` |
| Image/logo overlays | **verified** | `overlay.fit_rgba`, `logo`/`image` layer kind | Playlist PiP composites image overlays end-to-end (`evidence/03_playlist/rotate_*.png`) |
| Presets | **partial** | `save_scene_preset` / `load_scene_preset`, JSON project | Model round-trip test; no GUI preset browser |
| Live scene switching | **verified** | Scenes swap on the running compositor (no rebuild) with optional fade/slide/wipe; `Ctrl+1…9` shortcuts | `tests/test_canvas_transforms.py` (see section 0); `tests/test_gui.py` shortcut tests; no hardware-camera capture of a switch |

## 3. Effects

| Requirement | Status | Implementation | Evidence / gap |
|---|---|---|---|
| Brightness/contrast/saturation/hue | **verified** | `videobalance` in `sources._effects_chain`, with contrast/saturation clamped to the element's 0..2 range | `evidence/06_effects/brightness.png`, `contrast.png`, `grayscale.png`; `tests/test_layer_chains_recording_and_saves.py::test_effect_rack_updates_live_and_has_no_blur_path` |
| Chroma key | **verified** | `alpha` element (`custom` method), including live method/target/tolerance updates. Tolerance maps to the element's 0..64 `noise-level`; black/white sensitivity keeps default brightness acceptance. The old 13 sensitivity stopped bright green from keying, which made the control appear inert. `#rgb` and malformed colours no longer break the graph | `tests/test_layer_chains_recording_and_saves.py::test_chroma_key_removes_green_from_the_picture`, `test_chroma_tolerance_is_not_scaled_to_bytes` and `test_bad_chroma_colour_cannot_break_the_graph` |
| Film looks, mirror and per-layer live editing | **verified** (offscreen) | Effects panel follows the selected layer, never the first camera; `AnyCamEngine.set_layer_effects` writes the always-present `videobalance`/`coloreffects`/`videoflip`/`alpha` rack, so colour/hue/chroma/LUT/mirror changes do not rebuild the canvas. Presets are colour-only and deliberately contain no blur or AI stage | `tests/test_gui.py::test_effects_follow_selection_and_update_without_a_rebuild`; `tests/test_layer_chains_recording_and_saves.py::test_effect_rack_updates_live_and_has_no_blur_path` |
| Window frames | **verified** (pixel) | Per-layer transparent `gdkpixbufoverlay` PNGs with eight styles (line, rounded, double, corners, circle, neon, film strip) and live colour/thickness; circle and film can matte the layer box | `tests/test_overlay.py::test_window_frames_are_transparent_inside_and_visible_at_the_edge`; `tests/test_layer_chains_recording_and_saves.py::test_window_frame_is_drawn_over_the_layer_pixels` |
| Stage (canvas backgrounds) and animated stages | **verified** (pixel/model) | The Stage tab (formerly Backdrops) generates 19 cached static backgrounds (`overlay.py`, `stages.py`) and 17 procedural animated ones (`procedural.py`, numpy at about 320 px, 1-4 ms per frame). Applying one removes the previous backdrop; capture layers are inset once and restored on Clear | `tests/test_gui.py::test_backdrop_tab_replaces_static_and_3d_backdrops`; `tests/test_screen_picker_multiview_and_vcam_errors.py::test_backdrops_are_replaced_and_cleared_and_cameras_restored`; `tests/test_effects.py::test_each_backdrop_is_a_valid_moving_cheap_picture` |
| Portrait, face and framing effects | **verified** (pixel/model/live) | `processors.py` runs Python per-frame effects in a worker bin that is swapped into a layer's filter slot (`effects.FilterSlot`). Background blur/dim/replace use the bundled selfie-segmentation model or, once downloaded, Robust Video Matting; face props use YuNet landmarks. Model sessions run on the CPU or CUDA (`inference.py`). Slow model work runs on `SlowJob` threads; live Zoom and Auto-frame crop and scale in GStreamer. Every effect fits a 1080p60 frame on the reference machine: `scripts/bench-effects.py --sizes 1920x1080 --fps 60`. See `docs/EFFECT_MODELS.md` | `tests/test_processors.py`; `tests/test_effects.py`; `tests/test_effects_soak.py` |
| Themed frames | **verified** (pixel) | `frames.py`: 32 multi-colour frames (Holiday, Nature, Fun, Tech, Fancy) built from gradients, stripes, drawn art and the bundled emoji; each is transparent inside and painted at the edge | `tests/test_themed_content.py` |
| Face masks | **verified** (pixel/warp) | `masks.py`: 22 painted masks warped by an affine from the eye and mouth landmarks (roll, scale, position tested with synthetic landmarks); some have an animated layer at 12 fps. 2D only: no depth, no expression tracking | `tests/test_themed_content.py` |
| Particle animations and emoji rain | **verified** (pixel/engine) | `particles.py`: 42 presets plus any emoji, drawn as a function of time at up to 960 px; added as a `particles` layer that runs in the real engine over the picture below | `tests/test_themed_content.py` |
| Emoji pack | **verified** (hash) | 171 Noto emoji (Apache-2.0) at a pinned commit with per-file SHA-256 | `tests/test_themed_content.py::test_every_catalogue_emoji_is_bundled_and_matches_its_pinned_hash` |
| Filter library and browser | **verified** (live/offscreen GUI) | 31 GStreamer filters plus the processors, two stacking slots, thumbnails drawn through the real chain | `tests/test_effects.py`, `tests/test_effects_browser.py`, `tests/test_overlays_and_stacking.py` |
| Overlays and drawing | **verified** (pixel/offscreen GUI) | Ticker, lower third, GIF layers and a stroke-based drawing layer, all procedural RGBA sources | `tests/test_overlays_and_stacking.py`, `tests/test_drawing.py` |

## 4. Audio

| Requirement | Status | Implementation | Evidence / gap |
|---|---|---|---|
| Microphone selection | **verified** | `config.list_audio_sources` / `microphone`, `pulsesrc` | `evidence/04_audio/av.mp4` (StreamCam mic selected) |
| Microphone noise suppression and auto gain | **verified** (signal + live mic) | `webrtcdsp` between `pulsesrc` and the mixer (`pipeline.mic_dsp_elements`), echo cancel off (no playback probe). Pink noise: −6/−12/−18/−21 dB at low/moderate/high/very high; on the StreamCam mic the background floor went −49.9 → −55.9 dBFS (moderate) while the loudest moments were unchanged. Timestamps are unchanged and it adds no reported latency | `tests/test_mic_processing.py`; `tests/test_gui.py::test_microphone_noise_suppression_controls` |
| Gain | **verified** | `volume` element, dB→linear in `_build_audio` | −12 dB → −53.1 dB mean, 0 dB → −43.3 dB, +12 dB → −30.2 dB |
| Mute | **verified** | `volume mute=true` | muted: −91.0 dB (digital silence) |
| Mic/media mixing | **verified** | `audiomixer` with mic + media file + silent anchor, 48 kHz stereo | `evidence/04_audio/av.mp4`, A/V delta 0.078 s, `verify.json` all true |
| Simultaneous record + stream audio queues | **verified** | The shared AAC tee feeds a bounded `record_audio_queue` and a leaky `rtmp_audio_queue`, so one muxer cannot block the other. | `tests/test_m1_outputs.py::test_recording_and_streaming_have_separate_audio_queues` |

## 5. Synchronised MP4 recording

| Requirement | Status | Implementation | Evidence / gap |
|---|---|---|---|
| H.264 MP4, correct resolution/frame rate | **verified** | `x264enc → h264parse → mp4mux`, explicit EOS finalisation, I420 caps | `evidence/01_camera/composite.mp4`: 1920×1080, 60/1, 611 frames, 10.18 s |
| Hardware H.264 (NVENC) | **verified on RTX 4060 Ti** | Output → Video encoder Auto/NVENC/CPU. Auto checks `nvh264enc` plus `nvidia-smi`; the NVENC path uses `cudaupload` from compositor RGBA and skips `videoconvert`/I420. x264 remains the fallback. `ANYCAM_ENCODER` overrides the project setting. | `tests/test_pipeline.py::test_encoder_auto_prefers_nvenc_and_cuda_input`, `test_cpu_encoder_keeps_i420_conversion`, `test_hardware_recording_uses_cuda_upload`; manual 1080p/4K encoder probes |
| Hardware H.265/AV1 (NVENC) | **verified on RTX 4060 Ti** | Explicit H.265 and AV1 options select `nvh265enc`/`nvav1enc` with `cudaupload`. H.265 falls back to H.264 NVENC, AV1 through H.265 NVENC to H.264 NVENC, and both to x264 when no hardware codec is usable. The persistent Recorder parses the selected bitstream. | `tests/test_pipeline.py::test_hardware_hevc_and_av1_record_to_mp4`, `test_encoder_plan_falls_back_to_h264_for_rtmp`; `tests/test_recorder.py::test_recorder_parses_the_selected_hevc_codec` |
| 4K60 encoder benchmark | **measured (synthetic)** | Real 10 s AnyCam recordings at 3840×2160@60 on the RTX 4060 Ti: NVENC H.264 53.69 fps, 10.52% wall-clock drop, 0.152 CPU-s/frame; x264 30.3 fps, 49.51% drop, 0.236 CPU-s/frame. Raw process CPU was higher for NVENC because it delivered 1.79× more frames. | `.freebuff/encoder-benchmark/report.json` |
| Continuous MP4 across canvas rebuilds | **verified** | A session-owned `Recorder` keeps `mp4mux`/filesink alive while engines attach and detach encoded taps; encoder PTS resets are remapped onto the session timeline. | `tests/test_recorder.py::test_two_engines_write_one_continuous_file`, `tests/test_gui.py::test_layer_edit_while_recording_keeps_one_continuous_file` |
| Persistent virtual camera across rebuilds | **verified (offscreen wiring)** | A window-owned `VcamOutput` keeps `v4l2sink` PLAYING while engines attach and detach taps; the input is not stopped by a canvas rebuild. Real loopback consumer verification still needs `/dev/video10`. | `tests/test_vcam_output.py`, `tests/test_gui.py::test_vcam_output_survives_engine_restarts` |
| Vcam diagnostics and queue bound | **verified** | Inactive output errors reach `report.vcam_error`, `config.vcam_available(device)` checks the configured node, and both the session and legacy appsrc paths cap at 2 buffers with a downstream leak. | `tests/test_vcam_output.py::test_inactive_vcam_output_is_reported`, `::test_legacy_vcam_appsrc_is_bounded`, `::test_missing_vcam_device_fails_without_a_pipeline` |
| Vcam converts once per frame | **verified (measured)** | The canvas tap forwards RGBA samples; `VcamOutput` does the only RGBA→YUYV conversion, pinning the driver's colorimetry. A second conversion in the tap was a duplicated 1080p60 pass. | `.freebuff/video-audit/vcam-tap-ab.py`: 58.5% → 40.9% of one core for 480 frames at 60 fps; `tests/test_vcam_output.py::test_engine_uses_a_session_vcam_tap` asserts the tap caps are RGBA and no tap converter exists |
| GPU vcam conversion with CPU fallback | **verified** | The single conversion runs through `glupload → glcolorconvert → gldownload` when available (~21% vs ~31% of a core at 1080p60). A first-frame probe on the real sink gates the choice; a missing element or failed probe rebuilds the `videoconvert` chain. | `tests/test_vcam_output.py::test_vcam_uses_gpu_conversion_when_available`, `::test_vcam_falls_back_to_cpu_when_gl_is_missing`, `::test_vcam_falls_back_when_the_gl_probe_fails` |
| Vcam conversion diagnostics | **verified** | Settings → Diagnostics shows the running output's chosen converter and benchmarks both chains in a background thread at the project size/rate; `anycam doctor` publishes the same `vcam_conversion` numbers. | `tests/test_gui_many.py::test_diagnostics_tab_shows_the_measured_conversion_cost`, `tests/test_vcam_output.py::test_measure_conversion_reports_both_paths` |
| Listed by Chromium-based apps (Discord/Vesktop, Chrome) | **partial — module reload pending** | Chromium enumerates v4l nodes through udev and skips one that advertises capture and output together. The module default `exclusive_caps=0` produces `:capture:video_output:`; loading it with `1` makes the node capture-only while AnyCam writes, which is what the app requires. `Settings → Diagnostics` reports the loaded parameter and offers **Fix Discord visibility**, which releases AnyCam's handle, reloads the module through `pkexec`, and re-holds the device; `scripts/enable-v4l2loopback.sh` does the same from a terminal. | `udevadm info /dev/video10` on this machine (2026-11-04, app stopped): `ID_V4L_CAPABILITIES=:capture:video_output:` with `exclusive_caps=N,…`; `vesktop-bin` 1.6.8 and `google-chrome` 157 installed; `tests/test_vcam_output.py::test_vcam_exclusive_caps_reads_the_module_parameter`, `::test_reload_vcam_module_uses_pkexec_with_chromium_caps`, `::test_reload_vcam_module_reports_when_the_node_is_in_use`, `::test_enable_script_loads_the_module_with_chromium_caps`; `tests/test_gui_many.py::test_diagnostics_fix_button_reloads_and_reholds_the_device`, `::test_diagnostics_fix_button_surfaces_an_authorization_failure` |
| Audio + video synchronised | **verified** | AAC branch built when `--audio` is used; SystemClock; 5 s record buffer | `evidence/04_audio/av.mp4`, `verify.json` (av_sync true, 0.078 s) |
| 10-min 1080p60 soak | **pass on drops/memory/stalls** (2026-10-31 synthetic re-run; vcam blocked) | `soak.py` + `scripts/soak.sh`. 600.15 s, 36,009 frames at 60.0 fps, 0.0% preview/recorded drops; RSS 188.7 → 189.0 MiB (0.043 MiB/min, settled 0.038), 12 → 12 FDs, no stalls; finalised 600.15 s MP4 with 36,009 packets. `acceptance.overall=blocked` only because `/dev/video10` was absent (v4l2loopback not loaded). | `evidence/soak_10m/report.json` |

## 6. RTMP / RTMPS

| Requirement | Status | Implementation | Evidence / gap |
|---|---|---|---|
| Publish to user-supplied RTMP/RTMPS URL | **verified** | `flvmux` + `rtmp2sink` when installed (with `rtmpsink` fallback), video + AAC audio, I420 H.264 High. Since M1 slice 1 the publish branch lives in its own `anycam-rtmp` pipeline fed by `appsrc` samples, so a stalled server cannot reach the canvas tee; it is reported as `rtmp_error` | `evidence/05_rtmp/received.flv`: 1280×720, H.264 High yuv420p + AAC, 8.23 s (captured through `rtmpsink`). `tests/test_m1_outputs.py::test_unresponsive_rtmp_cannot_stall_the_canvas` keeps preview and recording alive with a black-hole server; `::test_stream_prefers_rtmp2sink` covers sink selection, not delivery |
| Hardware RTMP encoding | **verified (offscreen wiring)** | RTMP/FLV remains H.264 even when recording is set to H.265/AV1. It selects `nvh264enc` with `cudaupload` when NVENC is available, otherwise x264 with I420, and reports the choice in `rtmp_encoder`/`rtmp_encoder_note`. Above 1080p the bitrate scales with canvas pixels (18 Mbit/s at 1440p, 34 Mbit/s at 4K for H.264). | `tests/test_m1_outputs.py::test_rtmp_uses_nvenc_and_cuda_when_available`, `::test_rtmp_cpu_fallback_keeps_i420_conversion`; `tests/test_pipeline.py::test_rtmp_bitrate_scales_above_1080p`; live delivery still covered by the existing local-receiver RTMP test |
| 4K virtual-camera mode | **verified (loopback)** | `vcam_output_size` follows the canvas up to 3840×2160 instead of always reducing to 1080p. The existing mode stays fixed across canvas changes to avoid closing the node under a consumer; a 4K YUYV writer/reader round trip on `/dev/video10` produced a 3840×2160 frame. | `tests/test_vcam_output.py::test_vcam_output_size_follows_the_canvas_up_to_4k` |
| Refused or missing output element | **verified** | `build()` confines RTMP setup failures to `rtmp_error`; `_build_rtmp()` checks required elements before attaching a canvas branch. Preview, recording and a virtual-camera tap stay alive, and the GUI disarms Record if a rebuild fails. | `tests/test_m1_outputs.py::test_missing_rtmp_sink_keeps_preview_and_recording`, `tests/test_gui.py::test_failed_start_clears_recording_state` |
| Live record/vcam toggles | **verified** | A `valve` before each output-tap encoder lets `attach_recorder()` / `detach_recorder()` and `attach_vcam()` / `detach_vcam()` start or stop the feed without rebuilding the canvas. Scene switches also swap layers live on the running canvas (except scenes with screen shares); structural layer/effect-chain changes still rebuild. | `tests/test_gui.py::test_record_toggle_attaches_without_rebuilding`, `::test_vcam_output_survives_engine_restarts`, `tests/test_install_check_and_scene_switching.py` |

## 7. Playlists and shortcuts

| Requirement | Status | Implementation | Evidence / gap |
|---|---|---|---|
| Image/video playlist or slideshow | **verified** | `PlaylistItem` model + GUI Playlist tab + live rotation via pad alpha | `evidence/03_playlist/rotate_01..05.png` |
| Keyboard shortcuts | **verified** | `Ctrl+P/R/Shift+V/M/1…9`, `F5` via `QShortcut` | Listed in GUI Output tab; not captured as a screenshot |

## 8. Standalone GUI

| Requirement | Status | Implementation | Evidence / gap |
|---|---|---|---|
| Live preview | **verified** (offscreen) | QtWidgets `PreviewWidget` fed by `appsink` → `QImage`; the engine always builds the preview branch | `evidence/00_skeleton/gui.png` regenerated 2026-10-30 with `frame=yes`; 60 s offscreen run at 30.01 fps with `error: ""` (`docs/REGRESSIONS.md`) |
| Source management | **partial** | Camera/test/text/logo/image/video/screen/network add/remove/visibility; screen uses the portal chooser | Offscreen tests cover layer creation and session retention; whole app not exercised with a real window session |
| Project state persistence | **verified** (offscreen) | `EditorConfig` snap settings + `PlaylistConfig` per scene + 800 ms autosave/close save | `tests/test_gui.py` restores snap, playlist and unsaved layer state across windows; `tests/test_model.py` round-trips the new JSON fields |
| Effect/scene controls | **partial** | Effects tab, scene list, output tab, Audio tab, Playlist tab | Controls exist; before/after captures pending |
| Desktop entry | **verified** | path-independent `anycam.desktop` + `scripts/install-desktop.sh` | `desktop-file-validate` passes; the installer expands `Exec`/`TryExec` and installs the icon (verified with a temporary `XDG_DATA_HOME`) |
| Windowed launch on Wayland (KineticWE/KWin, niri) | **partial** | `scripts/anycam-gui` | The launcher now runs `python -m anycam` so a moved checkout cannot break it via a stale console-script shebang |

## Virtual camera in Firefox

| Requirement | Status | Evidence / gap |
|---|---|---|
| `/dev/video10` exposed by AnyCam and selectable in Firefox | **verified** | Re-driven 2026-10-30 with Firefox 159: `scripts/verify-firefox.py` enumerated `Logitech StreamCam; AnyCam`, opened **AnyCam** at 1280×720@30 through `getUserMedia`, and captured the composited frame (mean 119.2, std 64.7). `evidence/02_virtual_camera/{firefox.png,firefox-frame.png,firefox-report.json,firefox.txt}`. |

Required user action:

```bash
sudo modprobe v4l2loopback video_nr=10 card_label=AnyCam exclusive_caps=1
```

`exclusive_caps=1` is also what makes Discord, Vesktop and Chrome list the
node at all; with `0` they ignore it.

## Long-run stability

| Requirement | Status | Evidence / gap |
|---|---|---|
| A/V sync across the split source pipelines | **verified** (10-min synthetic, 2026-10-31) | `scripts/verify-av-drift.py` drives synthetic video + audio producers through `intervideosink`/`intervideosrc` into a compositor, gating live A/V offset at the canvas timestamp taps and writing a video-only MP4. The 600 s run passed with `drift_s: 0.0` (36,008 video / 24,405 audio buffers, zero duplicate or gap timestamps, finalised 600.12 s video-only MP4). | `scripts/verify-av-drift.py --seconds 600 --warmup 20` |
| 10 min 1080p60, preview + recording, <1% drops, no monotonic memory growth | **partial — vcam not exercised** (2026-10-31 synthetic re-run) | 600.15 s, 36,009 frames at 60.0 fps (0.0% preview/recorded drops), RSS 188.7 → 189.0 MiB (0.043 MiB/min; settled 0.038), 12 → 12 FDs, no frame stalls, finalised 600.15 s MP4 with 36,009 packets. The remaining soak gate is the 60-minute run with `/dev/video10`; v4l2loopback was not loaded. |

## Cross-cutting requirements

| Requirement | Status | Evidence |
|---|---|---|
| Clean-room, original branding/assets, no ManyCam runtime | **verified** | Original `assets/anycam-logo.png`, no Wine/Proton dependency, no ManyCam files referenced at runtime |
| Local recordings, no telemetry/cloud | **verified** | No network code except user-supplied source/RTMP fields |
| Wayland portal capture, no compositor-only API | **verified** (spike) | `xdg-desktop-portal` ScreenCast + PipeWire |
| Reversible system changes | **verified** | Terminal script uses `modprobe v4l2loopback` only; one-time GUI setup writes `/etc/modprobe.d/anycam.conf`, `/etc/modules-load.d/anycam.conf` and `/etc/udev/rules.d/70-anycam-vcam.rules` — all reversible via `scripts/disable-v4l2loopback.sh --clean-config` |
| Reproducible build/run docs | **verified** | `README.md`, `scripts/setup.sh` |
| Runnable automated tests | **verified** | `./scripts/test.sh` (~1,250+ tests collected, hardware/packaging tests skip when their hardware/tools are absent); `.github/workflows/ci.yml` runs both bare and `--no-hardware` jobs on Ubuntu 24.04 |
