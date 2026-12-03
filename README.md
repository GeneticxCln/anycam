# AnyCam

**A Linux-native virtual camera studio.** Mix webcams, screens, phones, web overlays, slides, video, and effects into live scenes — and send the result to Discord, Chrome, OBS, an MP4 recording, NDI, or multi-destination live streams. Clean-room Linux-native (Python + GStreamer + PySide6): no ManyCam code or assets, no Wine.

![AnyCam studio interface in the default Obsidian Slate personality with multi-platform streaming badges, TikTok Live integration, scene cards, and 3-channel LED audio mixer](docs/screenshot.png)

## Modern Studio Workspace & 16 Personalities

AnyCam uses a broadcast-inspired studio layout built for fast live switching and minimal clutter:

- **Top Command Bar:** Project menu, Studio Mode (`Preview` + `Program` with `Cut` and `Transition`), live status pill, canvas resolution & FPS selectors (including `1080×1920` and `720×1280` 9:16 vertical presets), `Start/Stop preview`, `Virtual cam`, `Record`, `Go Live (N)`, and `Settings`.
- **Slim Left Icon Rail:** One-click switching across `Layouts`, `Effects`, `Stage`, `Scenes`, `Stream`, and `Widgets`, plus instant shortcuts for `Sources`, `Audio`, whiteboard `Draw`, `Phone (QR)`, and `Settings`.
- **Hero Program Monitor & Platform Strip:** Rounded canvas with a floating toolbar (`Select`, `Crop`, `Draw`, `Snapshot`, `Multi-view`, `Fullscreen`), double-click-to-edit on text/widget overlays, and an always-visible **PLATFORMS** badge strip (**YouTube, Twitch, TikTok Live, Kick, Facebook, Instagram, X, Rumble, Custom**) for one-click multistream arming and per-platform live status dots.
- **Text & Broadcast Widgets Studio:** Dedicated **Widgets** inspector (`Add` visual gallery + `Edit` live inspector) with **Rich Text** (system fonts, bold/italic, multi-line wrap, alignment, 8 broadcast styles including `glass`/`neon`/`gradient`/`ribbon`/`caption`, outline stroke, drop shadow), **Lower Thirds** (9 templates with instant slide-in replay), **Social Handle Callout** (rotating brand badges), **Live Goal Bar** (`+1`/`+5`/`+10` quick buttons & completion pulse), **Counter / 2-Team Scoreboard**, **Now Playing** (async Linux MPRIS / Spotify / AnyCam Music + animated equalizer), **Countdown Timer** (pause/play, `+1m`/`+5m`, finish banner), **Live Clock**, **News Ticker**, **QR Code Card**, and **Web Widgets** (StreamElements / Streamlabs / TikFinity / OBS Browser with transparent CSS presets). All native widgets update live with zero canvas rebuild and auto-position cleanly on both 16:9 landscape and 9:16 TikTok vertical scenes.
- **TikTok 9:16 Vertical Layouts:** Dedicated **TikTok 9:16** (vertical full screen) and **TikTok 2-stack** (top facecam + bottom screen/gameplay) layouts in the **Layouts** tab automatically switch the canvas to `1080×1920` and restore your landscape resolution when switching back.
- **Bottom Broadcast Dock:** Visual 16:9 **Scenes** deck paired side-by-side with a live **3-channel Audio Mixer** (`Mic`, `Desktop`, `Music`) with instant mute buttons, live gain sliders, and 12-segment LED dB meters.
- **16 Design Bubble Personalities:** Switch themes live in **Settings → Personality** — defaults to neutral **Obsidian Slate**, with 15 additional WCAG-AA palettes including two light modes (**Paper Daylight**, **Warm Sand**), **Ocean Cobalt**, **Crimson Studio**, **Midnight Neon**, **Solar Gold**, **Nordic Frost**, and optional **Mint Studio**.

| 16 Design Bubble Personalities | Light Mode (`Paper Daylight`) & TikTok 9:16 Layouts |
|---|---|
| ![AnyCam Settings Personality tab showing all 16 Design Bubbles](docs/screenshot-personalities.png) | ![AnyCam studio interface in Paper Daylight light mode showing Layouts including TikTok 9:16](docs/screenshot-light.png) |

## What it does

- **Scenes and layouts.** Cameras, Wayland/PipeWire screen shares, window/game capture (`obs-vkcapture`, gamescope, X11), images, video, network streams (RTSP/HTTP/MJPEG), feature-detected **NDI** input & output (`ndisrc`/`ndisink`), live **web pages** (optional `QtWebEngine`, off-the-record profile with transparent background & custom CSS), text, tickers, lower thirds, clocks, timers, GIFs, whiteboard drawings (with post-compositor region blur), and PDF/PPTX/ODP slides. Includes landscape multi-cam layouts (`1 cam`, `2 cams`, `3 cams`, `2×2`, `PiP`) plus **TikTok 9:16** and **TikTok 2-stack** vertical portrait layouts. Drag, resize, crop, rotate, flip, zoom, fit (`contain`, `cover`, `stretch`), lock, reorder, and undo. Switch scenes live with `Cut`, `Fade`, `Slide`, or `Wipe`, and use **Studio mode** for a live Preview monitor alongside Program.
- **Effects.** ~90 filters and effects (colour looks, RGB levels on GPU and CPU, distortions, retro TV, luminance-gated temporal low-light shadow denoise, YCbCr skin-masked touch-up with YuNet eye/mouth preservation, background blur/dim/replace, spotlight, auto-frame, rounded corners, GPU/CPU smoothstep chroma key with spill suppression, and `.cube` 3D LUTs), 22 perspective head-pose & expression-aware face masks, 32 themed frames, 42 animations, emoji, virtual backgrounds, and 36 stage backgrounds. Stack up to **4 live filter slots** per layer, star favourites, bypass all effects live from the tray menu, and install isolated third-party [effect packs](docs/EFFECT_PACKS.md).
- **Local AI.** Person cut-out, face tracking, and masks run 100% locally on ONNX Runtime (CPU or NVIDIA CUDA). MediaPipe selfie segmentation and YuNet face detection are bundled; Robust Video Matting is a one-click SHA-256-verified download. Optional worker-process isolation keeps your stream alive if a model crashes. See [docs/EFFECT_MODELS.md](docs/EFFECT_MODELS.md).
- **Audio.** Live 3-channel bottom-dock mixer (`Mic`, `Desktop`, `Music`) with segmented LED dB meters plus full studio controls in **Settings → Audio**: live-swappable microphone noise suppression, optional acoustic echo cancellation (`webrtcdsp`), transient/keyboard click suppressor, automatic gain, gate, compressor, and EQ presets; desktop audio; background music playlist with loop & shuffle; per-video & phone layer sound; per-source sync offsets; monitor output; and a PipeWire virtual microphone for other apps.
- **Multi-Platform Streaming & Outputs.** One or more V4L2 virtual cameras (with optional **on-demand tray sleep/wake** via `v4l2loopback` consumer events) and/or PipeWire camera nodes, driverless **LAN browser / MJPEG viewer** (`/watch`, opt-in & token-protected over local HTTPS), continuous MP4 recording across scene changes, single-encode multistreaming to **YouTube, Twitch, TikTok Live, Kick, Facebook, Instagram, X (Twitter), Rumble, and Custom `rtmp://`/`rtmps://`/`srt://`** with live platform toggles & hot-switching, optional NDI output, and **per-output resolution & FPS overrides** for Recording, Streaming, and Virtual Camera. Encoder: NVENC, VA-API, or x264, selected by a real out-of-process test encode.
- **Phone as a camera and remote.** Scan a QR code to stream your phone's camera (plus optional microphone audio) over local WebRTC — no app to install. Manage or forget paired phones in **Settings → General → Paired phones**. Enable **Phone remote** to let paired phones switch scenes, mute, and record from `/remote`.
- **Desktop integration.** Status-badged tray icon (idle grey, live green, bypassed amber, recording crimson) with one-click **Bypass effects**, Wayland portal global shortcuts, remappable local shortcuts, `anycam ctl` CLI remote control, `anycam bench` visual-barcode glass-to-glass latency benchmark, floating always-on-top mini-panel with round preview, motion detection (auto scene-switch + desktop notifications), German and English translations, and full accessible names across every control.

## Quick start

```bash
pip install anycam-1.11.1.tar.gz     # from the GitHub release, or from a checkout:
./scripts/setup.sh                  # creates .venv with system site-packages
./scripts/anycam-gui                # launch the studio (or: python -m anycam gui)
./scripts/install-desktop.sh        # optional: add AnyCam to your app menu
```

On first launch AnyCam shows an actionable checklist of what works on your machine and how to fix anything missing. Run it any time with `anycam check`, or from **Settings → General → Check this computer**.

Packaging recipes for Debian/Ubuntu (`.deb`) and Arch (`PKGBUILD`) are in [packaging/](packaging/); experimental Flatpak and AppImage recipes live in [packaging/unsupported/](packaging/unsupported/).

## Requirements

Developed on CachyOS (Arch), KDE/Wayland, NVIDIA, GStreamer 1.28, and used daily as a virtual camera in Discord and Telegram. Automated tests use synthetic sources and Qt offscreen; raw measurements live in [docs/EVIDENCE.md](docs/EVIDENCE.md), and a task-by-task user guide is in [docs/MANUAL.md](docs/MANUAL.md).

- Python 3.11+ and GStreamer with `base good bad ugly libav opengl pulse`
- PyGObject (from your distribution, not PyPI)
- PySide6 matching your system Qt (`pip install 'anycam[gui]'`), `numpy`, `Pillow`, `psutil`
- `onnxruntime` for portrait & face effects (`anycam[face]`; models bundled), or `onnxruntime-gpu[cuda,cudnn]` for NVIDIA GPU inference
- `xdg-desktop-portal` + PipeWire (screen capture), `ffmpeg`, `v4l-utils`
- `v4l2loopback` for `/dev/video*` virtual camera devices (one-time GUI setup)
- Optional: `poppler` (PDF slides), LibreOffice (`soffice`, PPTX/ODP slides), `PySide6-Addons` (`QtWebEngineWidgets`, web page sources), `gst-plugin-ndi` (NDI), `yt-dlp` (video-site links), `cryptography` & `segno` (`anycam[phone]`), `notify-send` (motion alerts)
- Optional GPU preview: `gst-plugin-qml6` with your **distribution's** PySide6 (pip's PySide6 bundles its own Qt, so AnyCam falls back to the CPU preview when pip PySide6 is used)

```bash
sudo pacman -S --needed python pyside6 python-gobject gst-plugins-{base,good,bad,ugly} \
  gst-libav gst-plugin-qml6 ffmpeg v4l-utils pipewire-pulse \
  xdg-desktop-portal python-numpy python-pillow python-psutil
```

**GPU preview & GPU canvas.** When `qml6glsink` loads, frames render directly from GStreamer into a Qt Quick texture (`preview: GPU preview (qml6glsink)` in the log; `ANYCAM_PREVIEW=image` forces CPU preview). **Settings → Output → Mix layers on: Automatic** mixes layers with `glvideomixer` after a live probe and falls back cleanly to CPU `compositor` if needed (`ANYCAM_CANVAS=cpu|gpu` overrides).

## Virtual camera

On first launch AnyCam offers a one-time setup (one password prompt) that writes `/etc/modprobe.d/anycam.conf` (`video_nr=10 card_label=AnyCam exclusive_caps=1`), `/etc/modules-load.d/anycam.conf`, and `/etc/udev/rules.d/70-anycam-vcam.rules`, then reloads the driver. `exclusive_caps=1` is required for Discord, Vesktop, and Chrome to list the camera; the udev rule lets AnyCam re-announce the device without root. Remove the three files (or run `scripts/disable-v4l2loopback.sh --clean-config`) to undo.

**PipeWire camera & `Both` mode (optional).** **Settings → Output → Publish as** can publish a PipeWire camera node ("AnyCam") alongside (**Both**) or instead of `v4l2loopback` — no driver, no root, no setup. Choosing **Both** publishes `/dev/video10` and the PipeWire camera node from a single colour conversion with no duplicate camera entries in Chrome or Firefox:

- **Wayland vs X11:** On Wayland, PipeWire (`org.freedesktop.portal.Camera`) is the natural camera path for portal-aware apps, while native X11 sessions and legacy apps typically read `/dev/video*` V4L2 directly. All live Chrome 158 / Firefox 161 browser checks in [docs/EVIDENCE.md](docs/EVIDENCE.md) ran under **KDE/Wayland** (`XDG_SESSION_TYPE=wayland`); X11 sessions are **(not run)**.
- **Browser flags:** Native Firefox uses V4L2 by default unless `media.webrtc.camera.allow-pipewire` is `true` in `about:config` (enabled by default in Fedora and Flatpak Firefox builds); Chromium/Chrome use V4L2 unless launched with `--enable-features=WebRtcPipeWireCamera`.
- **Flatpak / Snap browsers:** Sandboxed browsers access cameras through `xdg-desktop-portal` rather than direct `/dev/video*` device nodes (for Flatpak, verify camera access with `flatpak permissions devices camera`; for Snap, ensure the `camera` interface is connected). Using **Publish as: Both** (or **PipeWire**) exposes AnyCam through the PipeWire camera portal (`media.class=Video/Source`, `media.role=Camera`). Sandboxed Flatpak/Snap browser runs are **(not run)** on the reference machine.
- **Vesktop / Electron crash workaround:** If Vesktop (or another Electron/libwebrtc client) crashes or receives zero frames when opening a PipeWire camera node, keep **Publish as** on **Loopback device** or **Both** (with `exclusive_caps=1`) and launch Vesktop with:
  ```bash
  vesktop --disable-features=WebRtcPipeWireCamera
  ```
  This forces Electron onto the standard `/dev/video10` V4L2 capture path (or add `--disable-features=WebRtcPipeWireCamera` to `~/.config/vesktop/vesktop-flags.conf`).

## Recording and streaming

Recordings save to `~/Videos/AnyCam/` (or the folder in **Settings → Output → Recording**) as one continuous MP4 across scene changes, with optional video bitrate, per-output Size/FPS overrides, and a free-space guard that cleanly stops and saves the file before a disk fills.

**Stream inspector & Settings → Stream** provide branded cards and one-click toggles for **YouTube, Twitch, TikTok Live, Kick, Facebook, Instagram, X (Twitter), Rumble, and Custom `rtmp://`/`rtmps://`/`srt://`**, including TikTok's dynamic Server URL + Stream Key and one-click `9:16` vertical resolution presets (`1080×1920`, `720×1280`). All enabled platforms publish simultaneously from a single encode with live `Go Live (N)` attach/detach and hot-toggling. Dropped connections retry with exponential backoff (1–30 s) without interrupting recording or other destinations.

Headless CLI usage:

```bash
python -m anycam demo --seconds 60 --source camera --audio --record ~/Videos/AnyCam/s.mp4
python -m anycam demo --seconds 30 --source camera --rtmp rtmp://127.0.0.1:1935/live/anycam
```

## Phone camera and remote

Click the **Phone** icon in the left rail (or **Add → Phone camera**) to display a pairing QR code. Scan it on your phone, accept the one-time self-signed certificate prompt, and stream camera + optional microphone audio into any scene over LAN WebRTC. If `ufw`, `firewalld`, or `nftables` blocks port `8443`, **Allow phones** opens it via your desktop password prompt (with boot-aware expiry for session-only `nftables` rules).

Enable **Settings → General → Phone remote** to let paired phones switch scenes, mute, and toggle recording at `/remote`. See [docs/PHONE_CAMERA.md](docs/PHONE_CAMERA.md).

## Command line

| Command | What it does |
|---|---|
| `anycam gui` | launch the studio (`--ui classic` for legacy layout) |
| `anycam demo` | headless camera → composition → MP4, virtual camera, or RTMP |
| `anycam check` | actionable first-run checklist |
| `anycam doctor` | machine-readable prerequisites and conversion benchmarks |
| `anycam elements` | list missing GStreamer elements |
| `anycam sources` | list cameras and microphones |
| `anycam probe` | print detected system and devices as JSON |
| `anycam ctl <action>` | control the running window (`record`, `mute`, `scene <name>`, `state`, `list`) |
| `anycam encoders` | test-encode with every hardware/software encoder out of process |
| `anycam repair` | set aside corrupt project, hotkeys, or phones files safely |
| `anycam gui --safe-mode` | start with CPU canvas, image preview, and no vcam, phone link, or AI |
| `anycam bench` | visual-barcode glass-to-glass latency benchmark (`--width`, `--height`, `--fps`, `--filter`, `--vcam`, `--json`) |
| `anycam soak` | long-run stability test (frame drops, RSS, FDs, stalls) |

## Keyboard shortcuts

Defaults (all remappable in **Settings → Shortcuts**): `Ctrl+P` preview, `Ctrl+R` record, `Ctrl+Shift+V` virtual camera, `F5` snapshot, `Ctrl+M` mute, `Ctrl+1…9` scenes, `Ctrl+]` / `Ctrl+[` next / previous scene, `Ctrl+Z` / `Ctrl+Shift+Z` undo / redo, `Ctrl+D` duplicate, `Ctrl+L` lock, `Ctrl+Alt+arrows` align. Portal global shortcuts (KDE, Hyprland): `Ctrl+Alt+1…9` scenes, `Ctrl+Alt+N` / `P` next / previous, `Ctrl+Alt+M` mute, `Ctrl+Alt+R` record, `Ctrl+Alt+V` virtual camera.

## Privacy

Everything stays local: no telemetry, no accounts, no update checks. Stream keys, SRT passphrases, and camera passwords live in your desktop keyring (gnome-keyring, KWallet, or KeePassXC), falling back to owner-only (`0600`) project files. Web page overlays run in an off-the-record in-memory profile. Privileged actions are limited to user-triggered `pkexec` prompts for virtual camera setup, firewall port `8443`, or explicit USB camera reset. The only outbound network traffic is what you start: optional SHA-256-verified RVM model download, `yt-dlp` resolution (with DNS/IP SSRF blocking), web sources, and live streams you publish. Third-party effect packs always run inside a separate worker process.

## Known limitations

- **Optional runtime dependencies:** Web page sources require `PySide6-Addons` (`QtWebEngineWidgets`), PPTX/ODP slides require LibreOffice (`soffice`), NDI input/output requires `gst-plugin-ndi` + NDI runtime, and Robust Video Matting is a one-click download in **Settings → AI** (GPL-3.0).
- **Platform / browser behavior:** With `exclusive_caps=1`, Chromium/Discord list AnyCam only while AnyCam is running; Wayland compositors control portal restore tokens and may ignore always-on-top on the floating panel.
- **Packaging:** `.deb` and Arch `PKGBUILD` are built and tested in CI; Flatpak and AppImage recipes in `packaging/unsupported/` are validated structurally but not yet published to Flathub.
- **Hardware-specific verification:** Real-platform `rtmps://` TLS, Intel/AMD VA-API, and two-phone Android runs require those external devices/services (see [PARITY.md](PARITY.md)).

## Releases

**v1.11.1** is the latest tagged release; **Settings → About** shows the installed version and runtime details. Pushing a `vX.Y.Z` tag triggers [.github/workflows/release.yml](.github/workflows/release.yml) to build and publish the source tarball, wheel, `.deb`, Arch `.pkg.tar.zst`, and `SHA256SUMS`. See [CHANGELOG.md](CHANGELOG.md).

## Develop

```bash
scripts/setup.sh                    # venv, editable install, GStreamer & Qt checks
scripts/test.sh                     # full suite (1,400+ tests), Qt offscreen, isolated XDG dirs
scripts/test.sh --no-hardware       # masks cameras, loopback, audio & portal like CI
ruff check src tests scripts        # defect rules only
python scripts/bench_canvas.py      # relative CPU-per-frame canvas benchmark
python scripts/compat-matrix.py     # browser virtual-camera compatibility harness
```

[CONTRIBUTING.md](CONTRIBUTING.md) covers contribution rules and [SECURITY.md](SECURITY.md) covers vulnerability reporting.

## More

[PARITY.md](PARITY.md) (feature matrix with evidence), [TODO.md](TODO.md) (open work), [docs/](docs/) (manual, evidence, regressions, phone camera, effect models, effect packs), and `NOTICE.md` in `src/anycam/assets/models/` and `src/anycam/assets/emoji/` for third-party licences.

MIT licence. Emoji: Google Noto Emoji (Apache-2.0). Face detector: YuNet (Apache-2.0). Segmentation: MediaPipe selfie segmentation (Apache-2.0).
