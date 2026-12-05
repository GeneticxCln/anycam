"""Runtime configuration, paths and device discovery for AnyCam."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import privileged

APP_NAME = "AnyCam"
APP_ID = "anycam"
VERSION = "1.15.0"

CANVAS_W = 1920
CANVAS_H = 1080
CANVAS_FPS = 60


def _xdg(env: str, default: str) -> Path:
    value = os.environ.get(env)
    if value:
        path = Path(value)
        if path.is_absolute():
            return path
    return Path.home() / default


def _ensure_private_dir(path: Path) -> Path:
    existed = path.exists()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not existed:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def state_dir() -> Path:
    return _ensure_private_dir(_xdg("XDG_STATE_HOME", ".local/state") / APP_ID)


def config_dir() -> Path:
    return _ensure_private_dir(_xdg("XDG_CONFIG_HOME", ".config") / APP_ID)


def data_dir() -> Path:
    """User data that is not configuration (downloaded effect models)."""
    path = _xdg("XDG_DATA_HOME", ".local/share") / APP_ID
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_dir() -> Path:
    path = _xdg("XDG_CACHE_HOME", ".cache") / APP_ID
    path.mkdir(parents=True, exist_ok=True)
    return path


def xdg_videos_dir() -> Path:
    """The user's video directory.

    ``XDG_VIDEOS_DIR`` is normally set by the desktop session, but it is not a
    standard variable to read blindly: the location lives in
    ``user-dirs.dirs``.  Honour the environment first, then that file.
    """
    env = os.environ.get("XDG_VIDEOS_DIR")
    if env:
        return Path(env).expanduser()
    config_file = _xdg("XDG_CONFIG_HOME", ".config") / "user-dirs.dirs"
    try:
        for line in config_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("XDG_VIDEOS_DIR="):
                value = line.split("=", 1)[1].strip().strip('"')
                value = value.replace("$HOME", str(Path.home()))
                if value:
                    return Path(value).expanduser()
    except OSError:
        pass
    return Path.home() / "Videos"


def recordings_dir(base: str = "") -> Path:
    """Recording/snapshot directory, honouring the project's record_dir."""
    path = Path(base).expanduser() if base else xdg_videos_dir() / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def redact_url(url: str) -> str:
    """Hide a stream key before it reaches a report or a status bar."""
    if not url:
        return ""
    from urllib.parse import urlsplit, urlunsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        return "***"
    if not parts.scheme or not parts.netloc:
        return "***"
    segments = [segment for segment in parts.path.split("/") if segment]
    if segments:
        segments[-1] = "***"
    return urlunsplit((parts.scheme, host_of(url),
                       "/" + "/".join(segments) if segments else "", "", ""))


def host_of(url: str) -> str:
    """``host[:port]`` of a URL, without any ``user:password@`` part.

    ``urlsplit(...).netloc`` keeps the credentials, so using it as a label or
    in a redacted URL leaked an RTSP camera's password.
    """
    from urllib.parse import urlsplit

    try:
        netloc = urlsplit(url).netloc
    except ValueError:
        return ""
    return netloc.rpartition("@")[2]


# Greedy [^/\s]+@ strips up to the LAST '@' before '/' or whitespace, so
# passwords containing an unencoded '@' (rtsp://user:a@b@host/) are scrubbed.
_USERINFO = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)[^/\s]+@")
_SECRET_QUERY_PARAMS = frozenset({
    "passphrase", "streamid", "key", "token", "password", "pass", "pwd",
    "secret", "auth", "sig",
})


def redact_text(text: str, *urls: str) -> str:
    """Remove stream secrets from a free-form message.

    Element errors (``rtmp2sink``, ``uridecodebin``) often quote the location
    they were given, stream key and camera password included.  Mask every
    given URL, the secret pieces it carries, and any ``user:password@`` that
    appears in the text on its own.
    """
    if not text:
        return text
    from urllib.parse import unquote, urlsplit

    for url in urls:
        if not url:
            continue
        text = text.replace(url, redact_url(url))
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        # SRT passphrases and tokens travel in the query string.
        for pair in parts.query.split("&"):
            name, _, value = pair.partition("=")
            if name.lower() in _SECRET_QUERY_PARAMS:
                for candidate in (value, unquote(value)):
                    if len(candidate) >= 4:
                        text = text.replace(candidate, "***")
        # The userinfo pattern below removes ``user:pw@`` wherever it appears;
        # this catches the bare password (raw and URL-unquoted), including when
        # the password contains an unencoded '@'.
        passwords: set[str] = set()
        if parts.password:
            passwords.add(parts.password)
        if "@" in parts.netloc:
            userinfo = parts.netloc.rpartition("@")[0]
            if ":" in userinfo:
                passwords.add(userinfo.partition(":")[2])
        for pw in list(passwords):
            passwords.add(unquote(pw))
        for pw in sorted(passwords, key=len, reverse=True):
            if len(pw) >= 4:
                text = text.replace(pw, "***")
        segments = [segment for segment in parts.path.split("/") if segment]
        # A short last segment ("live") is a path, not a key; masking it would
        # garble unrelated words in the message.
        if parts.scheme and segments and len(segments[-1]) >= 6:
            text = text.replace(segments[-1], "***")
    return _USERINFO.sub(lambda match: match.group("scheme"), text)


def _write_private_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def screen_token_path() -> Path:
    return state_dir() / "screen-restore-token"


def load_screen_restore_token() -> str:
    """The portal restore token saved by an earlier launch, or ""."""
    try:
        return screen_token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_screen_restore_token(token: str) -> None:
    """Remember the portal's restore token (owner-only; it grants access).

    It lives beside the other state rather than in the project: it is a
    credential for this user's session, not part of a shareable project.
    """
    token = (token or "").strip()
    if not token:
        return
    try:
        _write_private_text(screen_token_path(), token + "\n")
    except OSError:
        pass


def project_path() -> Path:
    return config_dir() / "project.json"


def _last_project_pointer() -> Path:
    return config_dir() / "last-project"


def current_project_path() -> Path:
    """The project file in use: the last one opened or saved as, else the default."""
    try:
        chosen = Path(_last_project_pointer().read_text(encoding="utf-8").strip())
    except OSError:
        return project_path()
    return chosen if str(chosen) and chosen.is_file() else project_path()


def remember_project_path(path: Path) -> None:
    """Make ``path`` the project opened at the next launch (the default clears it)."""
    pointer = _last_project_pointer()
    try:
        resolved = Path(path).expanduser().resolve()
        if resolved == project_path().resolve():
            pointer.unlink(missing_ok=True)
        else:
            _write_private_text(pointer, str(resolved) + "\n")
    except OSError:
        pass


def assets_dir() -> Path:
    """Runtime assets shipped inside the package, with a checkout fallback."""
    packaged = Path(__file__).resolve().parent / "assets"
    if packaged.exists():
        return packaged
    return Path(__file__).resolve().parent.parent.parent / "assets"


def has_command(name: str) -> bool:
    return shutil.which(name) is not None


def run(cmd: list[str], timeout: float = 5.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)


_default_run = run


def _run_stdout(cmd: list[str], timeout: float = 5.0) -> tuple[int, str]:
    """Run ``cmd`` and return only stdout (honours monkeypatched ``config.run``)."""
    if run is not _default_run:
        return run(cmd, timeout=timeout)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout or ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)


def _video_sort_key(entry: Path) -> tuple[int, str]:
    match = re.search(r"video(\d+)$", entry.name, re.ASCII)
    return (int(match.group(1)) if match else 10**9, entry.name)


@dataclass
class CameraInfo:
    device: str
    name: str = ""
    formats: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"device": self.device, "name": self.name, "formats": self.formats}


_v4l2_ctl_noted = False


def _note_no_v4l2_ctl(reason: str) -> None:
    """Say once why no camera is listed (the tool is missing, not the camera)."""
    global _v4l2_ctl_noted
    if _v4l2_ctl_noted:
        return
    _v4l2_ctl_noted = True
    print(f"[config] cannot list cameras: v4l2-ctl did not run ({reason}); "
          "install v4l-utils", file=sys.stderr, flush=True)


def list_video_devices() -> list[CameraInfo]:
    """Enumerate V4L2 capture devices without importing GStreamer."""
    devices: list[CameraInfo] = []
    if not Path("/sys/class/video4linux").exists():
        return devices
    for entry in sorted(Path("/sys/class/video4linux").glob("video*"), key=_video_sort_key):
        dev = f"/dev/{entry.name}"
        try:
            name = (entry / "name").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            name = ""      # the node vanished (unplug) between glob and read
        code, out = run(["v4l2-ctl", "-d", dev, "--list-formats"])
        if code == 127:
            _note_no_v4l2_ctl(out)
        if code != 0 or not out.strip():
            continue
        formats = re.findall(r"\[\d+\]:\s+'([^']+)'", out)
        devices.append(CameraInfo(dev, name, formats))
    return devices


def camera_identity(device: str, *, by_id_dir: Path | None = None,
                    by_path_dir: Path | None = None) -> str:
    """Return the stable ``/dev/v4l/by-id`` (or ``by-path``) name for a V4L2 node.

    A USB camera usually comes back as a different ``/dev/videoN`` after a
    replug.  The by-id symlink carries the serial number (and by-path carries
    the physical USB port for cameras without serials), so storing that path
    lets a project reconnect without picking the camera again (audit B46).
    """
    if not device:
        return device
    search_dirs = [
        Path(by_id_dir) if by_id_dir is not None else Path("/dev/v4l/by-id"),
        Path(by_path_dir) if by_path_dir is not None else Path("/dev/v4l/by-path"),
    ]
    try:
        target = Path(device).resolve(strict=True)
    except OSError:
        return device
    for candidates in search_dirs:
        if not candidates.is_dir():
            continue
        try:
            links = sorted(
                candidates.iterdir(),
                key=lambda link: ("video-index0" not in link.name, link.name),
            )
        except OSError:
            continue
        for link in links:
            try:
                if link.resolve() == target:
                    return str(link)
            except OSError:
                continue
    return device


def camera_device(preferred: str | None = None) -> str:
    """Pick a usable camera: env override, then preferred, then first capture node."""
    for candidate in (preferred, os.environ.get("ANYCAM_CAMERA")):
        if candidate and Path(candidate).exists():
            return candidate
    devices = list_video_devices()
    own = loopback_device()  # once: it scans the devices again
    for cam in devices:
        # Never pick AnyCam's own v4l2loopback output as the default camera;
        # doing so would feed the compositor back into itself.
        if cam.formats and "anycam" not in (cam.name or "").lower() \
                and cam.device != own:
            return cam.device
    return "/dev/video0"


@dataclass
class AudioSource:
    name: str
    description: str
    is_monitor: bool = False

    def as_dict(self) -> dict:
        return {"name": self.name, "description": self.description, "monitor": self.is_monitor}


def _is_anycam_virtual_audio(name: str, description: str = "") -> bool:
    """True when a PipeWire/PulseAudio node is AnyCam's own virtual mic, speaker, or bus."""
    low_name = (name or "").strip().lower()
    low_desc = (description or "").strip().lower()
    if low_name.startswith((
        "anycam-microphone", "anycam_microphone", "anycam-vmic", "anycam_vmic",
        "anycam-virtual-speaker", "anycam_virtual_speaker", "anycam-vspeaker", "anycam_vspeaker",
    )):
        return True
    if low_desc in (
        "anycam microphone", "anycam microphone bus", "anycam virtual mic", "anycam mic bus",
        "anycam virtual speaker", "monitor of anycam virtual speaker",
    ):
        return True
    return False


def list_audio_sources(*, include_virtual: bool = False) -> list[AudioSource]:
    code, out = _run_stdout(["pactl", "-f", "json", "list", "sources"])
    if code != 0:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    sources = []
    for item in data:
        if not isinstance(item, dict):
            continue
        props = item.get("properties")
        if not isinstance(props, dict):
            props = {}
        name = item.get("name", "")
        description = item.get("description", "")
        if not isinstance(name, str) or not name:
            continue
        if not isinstance(description, str):
            description = ""
        if not include_virtual and _is_anycam_virtual_audio(name, description):
            continue
        is_monitor = (
            props.get("device.class") == "monitor"
            or name.endswith(".monitor")
            or description.startswith("Monitor of")
        )
        sources.append(AudioSource(name=name, description=description, is_monitor=is_monitor))
    return sources


def list_audio_sinks(*, include_virtual: bool = False) -> list[AudioSource]:
    """Playback devices (for the audio monitor); empty when pactl cannot list them."""
    code, out = _run_stdout(["pactl", "-f", "json", "list", "sinks"])
    if code != 0:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    sinks = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name", "")
        if not isinstance(name, str) or not name:
            continue
        description = item.get("description", "") if isinstance(item.get("description"), str) else ""
        if not include_virtual and _is_anycam_virtual_audio(name, description):
            continue
        sinks.append(AudioSource(name=name, description=description, is_monitor=False))
    return sinks


def default_audio_source() -> str:
    """Return the active PipeWire/PulseAudio default input source, or ''."""
    if not has_command("pactl"):
        return ""
    code, out = _run_stdout(["pactl", "get-default-source"], timeout=2.0)
    if code != 0:
        return ""
    return (out or "").strip()


def microphone() -> str:
    env = os.environ.get("ANYCAM_MIC")
    if env:
        return env
    sources = list_audio_sources()
    default_src = default_audio_source()
    if default_src:
        for source in sources:
            if source.name == default_src:
                if not source.is_monitor and not _is_anycam_virtual_audio(source.name, source.description):
                    return source.name
                break
    for source in sources:
        if _is_anycam_virtual_audio(source.name, source.description):
            continue
        desc = (source.description or "").lower()
        if not source.is_monitor and any(k in desc for k in ("microphone", "mic", "yeti", "streamcam")):
            return source.name
    for source in sources:
        if _is_anycam_virtual_audio(source.name, source.description):
            continue
        if not source.is_monitor:
            return source.name
    return ""


def _is_physical_video_node(name: str) -> bool:
    """True when sysfs shows ``name`` (e.g. 'video10') is a non-virtual device."""
    sys_entry = Path("/sys/class/video4linux") / name
    if not sys_entry.exists():
        return False
    try:
        real = str(sys_entry.resolve())
    except OSError:
        return False
    return "/devices/virtual/video4linux/" not in real


def loopback_device() -> str:
    """Return the first AnyCam/v4l2loopback node, or a free conventional slot."""
    env = os.environ.get("ANYCAM_VCAM")
    if env:
        return env
    for cam in list_video_devices():
        if "anycam" in (cam.name or "").lower():
            return cam.device
    if not Path("/dev/video10").exists() or not _is_physical_video_node("video10"):
        return "/dev/video10"
    # /dev/video10 belongs to a real hardware camera: pick an unused slot.
    for number in range(11, 64):
        candidate = f"/dev/video{number}"
        if not Path(candidate).exists():
            return candidate
    return ""


def screen_flip_method(value: str | None = None) -> str:
    """Orientation correction for portal screen captures.

    Automatic follows the ``image-orientation`` tag exposed by the
    compositor.  It deliberately does not force a rotation on KWin: rotating
    the captured source also flips AnyCam's preview and every vcam consumer.
    Precedence: an explicit setting (rotate-180, vertical-flip, none ...) from
    the Output settings, then ``ANYCAM_SCREEN_FLIP``, then automatic.  The
    project always stores a value, so its default ``automatic`` means "no
    explicit choice" and defers to the environment; it used to win over it.
    """
    env = os.environ.get("ANYCAM_SCREEN_FLIP", "")
    raw = env if value is None else value
    if str(raw or "").strip().lower() in ("", "auto", "automatic"):
        raw = env
    value = str(raw or "").strip().lower()
    aliases = {
        "": "automatic", "auto": "automatic", "180": "rotate-180",
        "rotate180": "rotate-180", "vertical": "vertical-flip",
        "vflip": "vertical-flip", "horizontal": "horizontal-flip",
        "hflip": "horizontal-flip", "none": "none",
    }
    method = aliases.get(value, value)
    allowed = {
        "automatic", "none", "clockwise", "rotate-180",
        "counterclockwise", "horizontal-flip", "vertical-flip",
        "upper-left-diagonal", "upper-right-diagonal",
    }
    if method not in allowed:
        method = "automatic"
    return method


def ensure_vcam_device(device: str | None = None, *, prompt: bool = True) -> str:
    """Make the v4l2loopback device exist, creating it when necessary.

    A virtual-camera app should not ask the user to run modprobe by hand.  The
    module needs root, so the first time we ask through ``pkexec`` (the normal
    polkit prompt) and only fall back to an explicit instruction when that is
    impossible or declined.  Returns "" on success, a reason otherwise.
    """
    dev = device or loopback_device()
    if Path(dev).exists():
        return ""
    match = re.search(r"video(\d+)$", dev, re.ASCII)
    if match is None:
        return f"virtual camera device {dev} does not exist"
    number = match.group(1)
    manual = (f"sudo modprobe v4l2loopback video_nr={number} "
              f"card_label=AnyCam exclusive_caps=1")
    if (not prompt or shutil.which("pkexec") is None
            or shutil.which("modprobe") is None):
        return f"{dev} is missing; load v4l2loopback first: {manual}"
    try:
        result = privileged.run_as_root(
            ["modprobe", "v4l2loopback", f"video_nr={number}",
             "card_label=AnyCam", "exclusive_caps=1"], timeout=60)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:  # noqa: BLE001
        return f"could not set up the virtual camera: {exc}"
    # The device node can take a moment to appear after the module loads.
    for _ in range(40):
        if Path(dev).exists():
            return ""
        time.sleep(0.05)
    detail = (result.stderr or result.stdout or "").strip()
    if result.returncode in (126, 127):
        return f"setting up the virtual camera was cancelled. Run: {manual}"
    return (f"virtual camera {dev} is still missing"
            + (f": {detail}" if detail else "") + f". Run: {manual}")


def vcam_exclusive_caps(
        path: str | None = "/sys/module/v4l2loopback/parameters/exclusive_caps",
        device: str | None = None,
) -> bool | None:
    """Whether the loaded module announces capture-only, as Chromium needs.

    Chromium-based clients (Discord, Chrome) enumerate v4l2 nodes through udev
    and ignore one that advertises capture and output together, which is what
    the module default (``exclusive_caps=0``) produces.  ``None`` means the
    parameter cannot be read (module not loaded).
    """
    if not path:
        return None
    try:
        values = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    flags = [value.strip() for value in values.split(",")]
    # The parameter is one value per device, in creation order.  AnyCam's
    # node is not always the module's first device: find its slot through
    # video_nr, and fall back to the first value only when it is not listed.
    index = 0
    match = re.search(r"video(\d+)$", str(device or loopback_device()), re.ASCII)
    if match is not None:
        try:
            numbers = [value.strip() for value in
                       (Path(path).parent / "video_nr").read_text(
                           encoding="utf-8", errors="replace").split(",")]
        except OSError:
            numbers = []
        if match.group(1) in numbers:
            index = numbers.index(match.group(1))
    return index < len(flags) and flags[index] == "Y"


def _udev_capture_only(caps: str | None) -> bool:
    """True when udev announces capture without video_output (what Chromium wants)."""
    if not caps:
        return False
    tokens = {tok for tok in caps.split(":") if tok}
    return "capture" in tokens and "video_output" not in tokens


def vcam_udev_capabilities(device: str | None = None) -> str | None:
    """The capabilities udev announces for the loopback node.

    Chromium-based apps enumerate V4L2 nodes through udev and skip a node that
    advertises video output as well as capture.  This is the value Discord and
    Chrome actually read, which can lag behind the module parameter because
    udev caches it from device-add time.
    """
    dev = device or loopback_device()
    if shutil.which("udevadm") is None:
        return None
    code, out = run(["udevadm", "info", "--query=property", "--name", dev])
    if code != 0:
        return None
    for line in out.splitlines():
        line = line.strip().removeprefix("E: ")
        if line.startswith("ID_V4L_CAPABILITIES="):
            return line.split("=", 1)[1].strip()
    return ""


def refresh_vcam_udev(device: str | None = None, *, prompt: bool = True) -> str:
    """Re-read the node's capabilities so Chromium apps list AnyCam.

    With ``exclusive_caps=1`` v4l2loopback only advertises capture while a
    writer streams, but udev caches the capabilities from device-add time.
    AnyCam therefore has to re-run ``v4l_id`` after its idle feed starts;
    without that Discord, Vesktop and Chrome keep skipping the node even
    though the module parameter is correct.  Returns "" on success.
    """
    dev = device or loopback_device()
    current = vcam_udev_capabilities(dev)
    if _udev_capture_only(current):
        return ""
    if trigger_vcam_uevent(dev):
        # The setup's udev rule lets the desktop user announce the change
        # without root; udev re-reads the capabilities asynchronously.
        for _ in range(40):
            current = vcam_udev_capabilities(dev)
            if _udev_capture_only(current):
                return ""
            time.sleep(0.05)
    match = re.search(r"video(\d+)$", dev, re.ASCII)
    if match is None:
        return f"virtual camera device {dev} is not a video node"
    number = match.group(1)
    manual = (f"sudo udevadm trigger --action=change "
              f"--sysname-match=video{number}")
    if shutil.which("udevadm") is None:
        return f"udevadm is missing; run: {manual}"
    if not prompt or shutil.which("pkexec") is None:
        return f"refreshing Chromium visibility needs root; run: {manual}"
    try:
        result = privileged.run_as_root(
            ["udevadm", "trigger", "--action=change",
             "--sysname-match", f"video{number}"], timeout=60)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return f"could not refresh Chromium visibility: {exc}"
    if result.returncode != 0:
        lines = (result.stderr or result.stdout or "").strip().splitlines()
        reason = lines[-1] if lines else f"pkexec exited {result.returncode}"
        if result.returncode in (126, 127):
            reason = ("authorization was cancelled or no polkit agent is "
                      "running")
        return f"{reason}. Run: {manual}"
    # udev updates the database asynchronously after the change event.
    for _ in range(40):
        current = vcam_udev_capabilities(dev)
        if _udev_capture_only(current):
            return ""
        time.sleep(0.05)
    return (f"{dev} still reports {current or 'no capabilities'}; "
            f"Chromium may not list it. Run: {manual}")


def other_virtual_cameras(device: str | None = None,
                          sysfs: str = "/sys/class/video4linux") -> list[str]:
    """Virtual camera nodes other than ``device`` (OBS's, another loopback).

    ``modprobe -r v4l2loopback`` removes every device the module created, so
    reloading it for AnyCam's node would also pull the camera out from under
    another application.  Virtual nodes live under ``devices/virtual``.
    """
    own = Path(device or loopback_device()).name
    found: list[str] = []
    try:
        entries = sorted(Path(sysfs).glob("video*"), key=_video_sort_key)
    except OSError:
        return found
    for entry in entries:
        if entry.name == own:
            continue
        try:
            real = str(entry.resolve())
            name = (entry / "name").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if "/devices/virtual/video4linux/" in real:
            found.append(f"/dev/{entry.name} ({name})" if name
                         else f"/dev/{entry.name}")
    return found


def reload_vcam_module(device: str | None = None, *,
                       prompt: bool = True) -> str:
    """Reload v4l2loopback with ``exclusive_caps=1`` (Chromium needs it).

    The caller must close every handle it holds on ``device`` first: the
    module cannot be unloaded while the node is open.  Any other application
    still holding it makes the unload fail, which is reported instead of
    retried.  Returns "" on success, a reason otherwise.
    """
    dev = device or loopback_device()
    match = re.search(r"video(\d+)$", dev, re.ASCII)
    if match is None:
        return f"virtual camera device {dev} is not a video node"
    number = match.group(1)
    load = (f"modprobe v4l2loopback video_nr={number} card_label=AnyCam "
            f"exclusive_caps=1")
    manual = f"sudo modprobe -r v4l2loopback && sudo {load}"
    others = other_virtual_cameras(dev)
    if others:
        return ("reloading v4l2loopback would also remove "
                + ", ".join(others)
                + "; close the apps using them and reload manually: " + manual)
    if shutil.which("modprobe") is None:
        return f"modprobe is missing; run: {manual}"
    if not prompt or shutil.which("pkexec") is None:
        return f"reloading needs root; run: {manual}"
    try:
        result = privileged.run_as_root(
            # One prompt for the unload and the load: pkexec authorises the
            # shell, which runs both steps only if the unload succeeds.
            ["/bin/sh", "-c", f"modprobe -r v4l2loopback && {load}"],
            timeout=120)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:  # noqa: BLE001
        return f"could not reload v4l2loopback: {exc}"
    if result.returncode != 0:
        lines = (result.stderr or result.stdout or "").strip().splitlines()
        reason = lines[-1] if lines else f"pkexec exited {result.returncode}"
        if result.returncode in (126, 127):
            reason = ("authorization was cancelled or no polkit agent is "
                      "running")
        return f"{reason}. Run: {manual}"
    # The parameter and the node are recreated by udev; give them a moment.
    for _ in range(60):
        if Path(dev).exists() and vcam_exclusive_caps(device=dev) is True:
            return ""
        time.sleep(0.05)
    return (f"v4l2loopback reloaded but {dev} still reports "
            f"exclusive_caps={vcam_exclusive_caps(device=dev)}. Run: {manual}")


# ------------------------------------------------- one-time system setup
# AnyCam's own files (the names scripts/enable-v4l2loopback.sh and older
# instructions used too, so the setup replaces a stale exclusive_caps=0).
VCAM_MODPROBE_CONF = Path("/etc/modprobe.d/anycam.conf")
VCAM_MODULES_LOAD = Path("/etc/modules-load.d/anycam.conf")
VCAM_UDEV_RULE = Path("/etc/udev/rules.d/70-anycam-vcam.rules")
# Exit code of the setup script when the config is installed but the module
# could not be reloaded because something still has the camera open.
VCAM_SETUP_BUSY = 3
# Exit code when the module reloaded but something else forced
# exclusive_caps back to 0 (another modprobe.d file).
VCAM_SETUP_OVERRIDDEN = 4

VCAM_SETUP_SCRIPT = r"""set -e
mkdir -p /etc/modules-load.d /etc/modprobe.d /etc/udev/rules.d
# Files an earlier AnyCam build of this setup wrote under another name.
rm -f /etc/modprobe.d/anycam-v4l2loopback.conf /etc/modules-load.d/anycam-v4l2loopback.conf
cat > {modprobe} <<'ANYCAM'
# Written by AnyCam: one virtual camera that Chromium apps (Discord,
# Vesktop, Chrome) can list.  exclusive_caps=1 is the part they need.
options v4l2loopback video_nr={number} card_label=AnyCam exclusive_caps=1
ANYCAM
cat > {modules} <<'ANYCAM'
# Written by AnyCam: load the virtual camera driver at boot.
v4l2loopback
ANYCAM
cat > {rule} <<'ANYCAM'
# Written by AnyCam: with exclusive_caps=1 the camera only offers capture
# while AnyCam writes to it, but udev remembers the capabilities from boot.
# Let the video group re-announce the device so apps see AnyCam without root.
ACTION=="add", SUBSYSTEM=="video4linux", ATTR{{name}}=="AnyCam", RUN+="/bin/sh -c 'chgrp video /sys%p/uevent; chmod 0664 /sys%p/uevent'"
ANYCAM
udevadm control --reload || true
slot_caps() {{
  [ -r /sys/module/v4l2loopback/parameters/exclusive_caps ] || return 0
  ec=$(cat /sys/module/v4l2loopback/parameters/exclusive_caps 2>/dev/null || true)
  vn=$(cat /sys/module/v4l2loopback/parameters/video_nr 2>/dev/null || true)
  idx=1
  if [ -n "$vn" ]; then
    i=1
    oldifs=$IFS
    IFS=,
    for n in $vn; do
      if [ "$n" = "{number}" ]; then
        idx=$i
        break
      fi
      i=$((i + 1))
    done
    IFS=$oldifs
  fi
  printf '%s\n' "$ec" | cut -d, -f"$idx"
}}
caps=$(slot_caps)
if [ "$caps" != "Y" ]; then
  if [ -d /sys/module/v4l2loopback ] && ! modprobe -r v4l2loopback; then
    exit {busy}
  fi
  modprobe v4l2loopback
  udevadm settle --timeout=5 || true
fi
uevent=/sys/class/video4linux/video{number}/uevent
if [ -e "$uevent" ]; then
  chgrp video "$uevent" && chmod 0664 "$uevent"
fi
caps=$(slot_caps)
[ "$caps" = "Y" ] || exit {overridden}
"""


def trigger_vcam_uevent(device: str | None = None) -> bool:
    """Ask udev to re-read the node's capabilities, without root.

    Works once the setup's udev rule made the node's ``uevent`` writable for
    the video group.  Chromium apps re-list cameras on that change event.
    """
    path = Path("/sys/class/video4linux") / Path(device or loopback_device()).name / "uevent"
    try:
        path.write_text("change\n", encoding="utf-8")
    except OSError:
        return False
    return True


def _module_values(line: str, option: str) -> list[str] | None:
    """The comma-separated values of ``option=`` on one modprobe line."""
    found = None
    for match in re.finditer(rf"\b{re.escape(option)}=([^\s]+)", line):
        found = [item.strip() for item in match.group(1).split(",")]
    return found


def _effective_exclusive_caps(config_text: str, index: int = 0) -> bool | None:
    """exclusive_caps as modprobe will apply it: the last value given wins.

    The option takes one value per loopback device (``exclusive_caps=0,1``);
    ``index`` picks the device's slot (see :func:`_device_slot`).  A slot the
    list does not reach is unset, which v4l2loopback treats as off.
    """
    value: bool | None = None
    for line in config_text.splitlines():
        line = line.split("#", 1)[0]
        if line.split()[:2] != ["options", "v4l2loopback"]:
            continue
        values = _module_values(line, "exclusive_caps")
        if values is None:
            continue
        slot = values[index] if index < len(values) else "0"
        value = slot.upper() in ("1", "Y", "YES", "TRUE")
    return value


def _device_slot(config_text: str, device: str) -> int:
    """Which per-device slot of the module options belongs to ``device``."""
    match = re.search(r"video(\d+)$", str(device or ""), re.ASCII)
    if match is None:
        return 0
    numbers: list[str] = []
    for line in config_text.splitlines():
        line = line.split("#", 1)[0]
        if line.split()[:2] == ["options", "v4l2loopback"]:
            numbers = _module_values(line, "video_nr") or numbers
    return numbers.index(match.group(1)) if match.group(1) in numbers else 0


def _vcam_configured_permanently(device: str | None = None) -> bool:
    """modprobe's effective config loads v4l2loopback with exclusive_caps=1."""
    code, out = run(["modprobe", "-c"]) if shutil.which("modprobe") else (1, "")
    if code != 0:
        return False
    return _effective_exclusive_caps(out, _device_slot(out, device or "")) is True


def vcam_caps_overrides(
    dirs: tuple[str, ...] = ("/etc/modprobe.d", "/usr/lib/modprobe.d", "/run/modprobe.d"),
    device: str | None = None,
) -> list[str]:
    """Config files other than AnyCam's that set exclusive_caps to 0."""
    found: list[str] = []
    for directory in dirs:
        try:
            files = sorted(Path(directory).glob("*.conf"))
        except OSError:
            continue
        for conf in files:
            if conf == VCAM_MODPROBE_CONF:
                continue
            try:
                text = conf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            slot = _device_slot(text, device or "")
            if _effective_exclusive_caps(text, slot) is False:
                found.append(str(conf))
    return found


def vcam_setup_needed(device: str | None = None) -> str:
    """Why the one-time virtual camera setup is still needed ("" if done)."""
    dev = device or loopback_device()
    caps = vcam_exclusive_caps(device=dev)
    if caps is None or not Path(dev).exists():
        return "the virtual camera driver is not loaded"
    if caps is not True:
        return "the driver is loaded without exclusive_caps=1, so Chromium apps skip it"
    if not _vcam_configured_permanently(dev):
        return "the driver settings are not permanent (lost at the next reboot)"
    uevent = Path("/sys/class/video4linux") / Path(dev).name / "uevent"
    if not os.access(uevent, os.W_OK):
        return "AnyCam cannot tell apps that the camera is ready"
    return ""


def setup_vcam_system(device: str | None = None) -> str:
    """Install the virtual camera permanently with one password prompt.

    Writes the modprobe and boot configs and the udev rule, then reloads
    v4l2loopback with ``exclusive_caps=1`` if it was loaded without it.  The
    caller must have closed its own handles on the device.  Returns "" on
    success, a reason otherwise.
    """
    dev = device or loopback_device()
    match = re.search(r"video(\d+)$", dev, re.ASCII)
    if match is None:
        return f"virtual camera device {dev} is not a video node"
    number = match.group(1)
    if vcam_exclusive_caps(device=dev) is not True:
        others = other_virtual_cameras(dev)
        if others:
            return ("setting up AnyCam's camera would remove "
                    + ", ".join(others) + "; close the apps using them first")
    script = VCAM_SETUP_SCRIPT.format(
        modprobe=VCAM_MODPROBE_CONF, modules=VCAM_MODULES_LOAD,
        rule=VCAM_UDEV_RULE, number=number, busy=VCAM_SETUP_BUSY,
        overridden=VCAM_SETUP_OVERRIDDEN)
    try:
        result = privileged.run_as_root(["/bin/sh", "-c", script])
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return f"could not set up the virtual camera: {exc}"
    if result.returncode == VCAM_SETUP_BUSY:
        return ("the settings are installed, but another app (Discord, a browser) "
                "has the virtual camera open, so the driver could not be "
                "reloaded. Close its camera and try again, or reboot")
    if result.returncode == VCAM_SETUP_OVERRIDDEN:
        overrides = vcam_caps_overrides(device=dev)
        return ("the driver was reloaded but another setting forces "
                "exclusive_caps=0" + (": " + ", ".join(overrides) if overrides else "")
                + ". Remove that line and run the setup again")
    if result.returncode != 0:
        return f"setup failed: {privileged.failure_reason(result)}"
    for _ in range(60):
        if not vcam_setup_needed(dev):
            return ""
        time.sleep(0.05)
    return f"setup ran but {vcam_setup_needed(dev)}"


def vcam_available(device: str | None = None) -> bool:
    dev = device or loopback_device()
    if not Path(dev).exists():
        return False
    code, out = run(["v4l2-ctl", "-d", dev, "--info"])
    return code == 0


def vcam_consumers(device: str | None = None, proc: str = "/proc") -> list[str]:
    """Names of the processes that currently have the loopback node open.

    Best effort: another user's descriptors are unreadable and are skipped.
    The GUI uses this both to tell the user when an app opened the node before
    AnyCam was feeding it (that open fails with ``EIO`` and needs a re-select)
    and to avoid converting frames nobody is watching.
    """
    target = os.path.realpath(device or loopback_device())
    names: list[str] = []
    mine = os.getpid()
    try:
        entries = list(Path(proc).iterdir())
    except OSError:
        return names
    for entry in entries:
        if not (entry.name.isascii() and entry.name.isdigit()) or int(entry.name) == mine:
            continue
        try:
            fds = list((entry / "fd").iterdir())
        except OSError:
            continue
        opened = False
        for fd in fds:
            try:
                if os.readlink(fd) == target:
                    opened = True
                    break
            except OSError:
                continue
        if not opened:
            continue
        try:
            name = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            name = ""
        if name and name not in names:
            names.append(name)
    return names


# The virtual camera follows the project canvas up to 4K.  It keeps that
# mode once started; re-negotiating the loopback device for every canvas
# change closes the node and leaves apps (Discord) on a dead handle.  A 4K
# canvas therefore gets a real 4K vcam instead of being reduced to 1080p.
VCAM_MAX_W = 3840
VCAM_MAX_H = 2160


def vcam_output_size(width: int, height: int) -> tuple[int, int]:
    """Fixed virtual-camera mode for a canvas, preserving its aspect ratio."""
    width = max(2, int(width))
    height = max(2, int(height))
    scale = min(1.0, VCAM_MAX_W / width, VCAM_MAX_H / height)
    out_w = max(2, int(round(width * scale)))
    out_h = max(2, int(round(height * scale)))
    # YUYV needs even dimensions in both axes.
    return out_w // 2 * 2, out_h // 2 * 2


def vcam_pixel_format(device: str) -> str:
    """Pick a GStreamer raw format the loopback device advertises.

    v4l2loopback supports YUYV on every build; NV12 is the fallback for
    devices that were created with a restricted format list.
    """
    code, out = run(["v4l2-ctl", "-d", device, "--list-formats"])
    if code == 0:
        formats = set(re.findall(r"\[\d+\]:\s+'([^']+)'", out))
        if "YUYV" in formats:
            return "YUY2"
        if "NV12" in formats:
            return "NV12"
    return "YUY2"


# GStreamer elements the app cannot run without ("a|b" means either one), and
# the ones that only switch a feature on.  scripts/setup.sh and ``anycam
# doctor`` both read these, so they cannot drift apart.
REQUIRED_ELEMENTS: tuple[str, ...] = (
    "appsink", "appsrc", "audiomixer", "audioconvert", "audioresample",
    "avenc_aac", "aacparse", "capsfilter", "compositor", "decodebin",
    "fakesink", "filesink", "filesrc", "flvmux", "gdkpixbufoverlay",
    "h264parse", "identity", "imagefreeze", "intervideosink", "intervideosrc",
    "jpegdec", "level", "mp4mux", "pngdec", "pulsesrc", "queue",
    "rtmp2sink|rtmpsink", "tee", "textoverlay", "uridecodebin", "v4l2sink",
    "v4l2src", "valve", "videobalance", "videoconvert", "videocrop",
    "videorate", "videoscale", "volume", "x264enc",
)
OPTIONAL_ELEMENTS: dict[str, str] = {
    "glvideomixer": "GPU canvas", "glupload": "GPU canvas and preview",
    "gldownload": "GPU canvas", "glcolorconvert": "GPU canvas",
    "glshader": "GPU colour looks", "qml6glsink": "GPU preview",
    "coloreffects": "film looks", "videoflip": "mirror and screen rotation",
    "webrtcdsp": "microphone noise suppression", "webrtcbin": "phone camera",
    "pipewiresrc": "screen sharing", "pipewiresink": "PipeWire virtual camera",
    "nvh264enc": "NVENC encoding", "vah264enc": "VA-API encoding",
}


def installed_elements() -> set[str] | None:
    """Names of the installed GStreamer elements (None: gst-inspect is missing)."""
    code, out = run(["gst-inspect-1.0"], timeout=30)
    if code != 0:
        return None
    return {match.group(1) for match in
            re.finditer(r"^\S+:\s+(\S+):", out, re.M)}


def check_elements(installed: set[str] | None = None) -> dict:
    """``{"missing": [...], "optional_missing": {...}}`` for this machine."""
    have = installed if installed is not None else installed_elements()
    if have is None:
        return {"missing": ["gst-inspect-1.0"], "optional_missing": {}}
    missing = [name for name in REQUIRED_ELEMENTS
               if not any(option in have for option in name.split("|"))]
    optional = {name: why for name, why in OPTIONAL_ELEMENTS.items()
                if name not in have}
    return {"missing": missing, "optional_missing": optional}


def system_summary() -> dict:
    code, gst = run(["gst-inspect-1.0", "--version"])
    return {
        "app": APP_NAME,
        "version": VERSION,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "gstreamer": gst.splitlines()[0].strip() if code == 0 and gst else "unavailable",
        "camera": camera_device(),
        "microphone": microphone(),
        "vcam": loopback_device(),
        "vcam_available": vcam_available(),
        "session": os.environ.get("XDG_SESSION_TYPE", ""),
        "desktop": os.environ.get("XDG_CURRENT_DESKTOP", ""),
    }


def disk_free_mb(path) -> int:
    """MiB free on the filesystem holding ``path`` (its nearest existing parent)."""
    import shutil

    target = Path(path).expanduser()
    while not target.exists() and target != target.parent:
        target = target.parent
    try:
        return int(shutil.disk_usage(target).free // (1024 * 1024))
    except OSError:
        return 1 << 30        # unknown: do not block a recording on a failed probe


def disk_guard(path, minimum_mb: int) -> str:
    """"" when ``path`` has at least ``minimum_mb`` MiB free, else a message."""
    if minimum_mb <= 0:
        return ""
    free = disk_free_mb(path)
    if free >= minimum_mb:
        return ""
    return f"only {free} MiB free where recordings are saved (the limit is {minimum_mb} MiB)"
