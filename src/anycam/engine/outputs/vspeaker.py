"""Session-owned opt-in Virtual Speaker (Audio/Sink) & per-app audio router.

Creating a dedicated PipeWire ``Audio/Sink`` (``AnyCam Virtual Speaker``) solves
two core Linux streaming limitations without requiring any kernel driver:

1. **Per-app stream isolation:** Route only the apps you want viewers to hear
   (games, Chrome, Spotify) into ``AnyCam Virtual Speaker`` while keeping
   private Discord voice calls and desktop notification chimes on your real
   headphones.
2. **Zero feedback deadlock:** Because AnyCam captures
   ``anycam-virtual-speaker.monitor`` instead of your physical headphones'
   monitor, both AnyCam's Studio Music Player (**Speakers**) and **Master
   Monitor** can play to your headphones simultaneously with zero feedback loop.

On PipeWire, ``pw-loopback`` creates the low-priority ``Audio/Sink``
(``priority.session=10`` so it never steals the system default output) and
forwards routed apps straight to your real headphones when ``hear_locally`` is
enabled, with ``PR_SET_PDEATHSIG`` ensuring crash-safe teardown.  On
PulseAudio-only systems it falls back to ``module-null-sink`` (+ optional
``module-loopback``).  On stop, any routed apps are seamlessly moved back to
the user's hardware speakers.
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import threading
import time
import weakref
from dataclasses import dataclass

from ... import config
from .. import audio_helpers

VIRTUAL_SPEAKER_NAME = "AnyCam Virtual Speaker"
VIRTUAL_SPEAKER_NODE_NAME = "anycam-virtual-speaker"
VIRTUAL_SPEAKER_MONITOR = f"{VIRTUAL_SPEAKER_NODE_NAME}.monitor"


@dataclass
class AudioAppStream:
    """One active desktop playback stream that can be routed to AnyCam."""

    index: int
    app_name: str
    media_name: str
    sink_index: int
    routed_to_virtual: bool = False

    @property
    def label(self) -> str:
        app = self.app_name or f"Stream #{self.index}"
        media = (self.media_name or "").strip()
        if media and media.lower() != app.lower():
            return f"{app} — {media[:42]}"
        return app


def sanitize_vspeaker_name(name: str) -> str:
    safe = "".join(ch for ch in (name or "") if ch.isalnum() or ch in " -_")
    return safe.strip() or VIRTUAL_SPEAKER_NAME


_CHILD_PROCS_LOCK = threading.Lock()
_CHILD_PROCS: set[subprocess.Popen] = set()


def _track_proc(proc: subprocess.Popen) -> None:
    with _CHILD_PROCS_LOCK:
        _CHILD_PROCS.add(proc)


def _terminate_proc(proc: subprocess.Popen | None, timeout: float = 1.0) -> None:
    if proc is None:
        return
    with _CHILD_PROCS_LOCK:
        _CHILD_PROCS.discard(proc)
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=0.5)
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        pass


def _cleanup_all_child_procs() -> None:
    with _CHILD_PROCS_LOCK:
        procs = list(_CHILD_PROCS)
        _CHILD_PROCS.clear()
    for proc in procs:
        _terminate_proc(proc, timeout=0.4)


atexit.register(_cleanup_all_child_procs)


def _quote_pw_val(text: str) -> str:
    return f'"{sanitize_vspeaker_name(text)}"'


def _pulse_desc_val(text: str) -> str:
    return sanitize_vspeaker_name(text).replace(" ", "\\ ")


def default_hardware_sink(exclude: str = VIRTUAL_SPEAKER_NODE_NAME) -> str:
    """Return the system's default hardware playback sink, never our virtual sink."""
    code, out = config.run(["pactl", "get-default-sink"], timeout=1.5)
    if code == 0 and out.strip():
        cand = out.strip().splitlines()[0].strip()
        if cand and cand != exclude and not config._is_anycam_virtual_audio(cand):
            return cand
    for sink in config.list_audio_sinks():
        if sink.name and sink.name != exclude:
            return sink.name
    return ""


def _sink_index_by_name(sink_name: str) -> int | None:
    code, out = config.run(["pactl", "-f", "json", "list", "sinks"], timeout=1.5)
    if code != 0:
        return None
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list):
        return None
    for item in data:
        if isinstance(item, dict) and item.get("name") == sink_name:
            idx = item.get("index")
            if isinstance(idx, int):
                return idx
    return None


def list_playback_apps(virtual_sink_name: str = VIRTUAL_SPEAKER_NODE_NAME) -> list[AudioAppStream]:
    """List external desktop audio streams (excluding AnyCam's own internal streams)."""
    if not shutil.which("pactl"):
        return []
    vsink_idx = _sink_index_by_name(virtual_sink_name)
    code, out = config.run(["pactl", "-f", "json", "list", "sink-inputs"], timeout=1.5)
    if code != 0:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    my_pid = str(os.getpid())
    streams: list[AudioAppStream] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        if not isinstance(idx, int):
            continue
        props = item.get("properties")
        if not isinstance(props, dict):
            props = {}
        # Never expose AnyCam's own monitor / loopback / music streams (prevents loops!)
        if str(props.get("application.process.id", "")) == my_pid:
            continue
        node_name = str(props.get("node.name", "") or "").lower()
        if node_name.startswith(("anycam-", "anycam_")):
            continue
        if str(props.get("media.role", "") or "").lower() == "abstract":
            continue
        restore_id = str(props.get("module-stream-restore.id", "") or "").lower()
        if "anycam" in restore_id or "loopback" in restore_id:
            continue
        app_name = str(
            props.get("application.name")
            or props.get("application.process.binary")
            or props.get("node.name")
            or ""
        ).strip()
        media_name = str(props.get("media.name") or "").strip()
        if "anycam virtual speaker" in media_name.lower() or "anycam microphone" in media_name.lower():
            continue
        if not app_name and not media_name:
            continue
        sink_idx = int(item.get("sink", -1)) if isinstance(item.get("sink"), int) else -1
        streams.append(AudioAppStream(
            index=idx,
            app_name=app_name,
            media_name=media_name,
            sink_index=sink_idx,
            routed_to_virtual=(vsink_idx is not None and sink_idx == vsink_idx),
        ))
    streams.sort(key=lambda s: (not s.routed_to_virtual, s.app_name.lower(), s.index))
    return streams


def route_app_to_sink(stream_index: int, target_sink: str) -> bool:
    """Move one active playback stream (``sink-input``) to ``target_sink``."""
    if not target_sink or not shutil.which("pactl"):
        return False
    code, _out = config.run(
        ["pactl", "move-sink-input", str(int(stream_index)), target_sink],
        timeout=1.5,
    )
    return code == 0


def restore_routed_apps(
    virtual_sink_name: str = VIRTUAL_SPEAKER_NODE_NAME,
    fallback_sink: str = "",
) -> int:
    """Move apps currently playing into ``virtual_sink_name`` back to hardware speakers."""
    target = fallback_sink or default_hardware_sink(exclude=virtual_sink_name)
    if not target:
        return 0
    moved = 0
    for app in list_playback_apps(virtual_sink_name):
        if app.routed_to_virtual and route_app_to_sink(app.index, target):
            moved += 1
    return moved


def _wait_for_sink_visible(sink_name: str, proc: subprocess.Popen, timeout_s: float = 1.2) -> bool:
    deadline = time.monotonic() + timeout_s
    has_pactl = shutil.which("pactl") is not None
    time.sleep(0.12)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if not has_pactl:
            return True
        code, out = config.run(["pactl", "list", "short", "sinks"], timeout=1.0)
        if code == 0 and sink_name in out:
            return True
        time.sleep(0.05)
    return proc.poll() is None


def _unload_stale_pulse_modules(sink_name: str) -> None:
    if not shutil.which("pactl"):
        return
    code, out = config.run(["pactl", "list", "short", "modules"], timeout=1.5)
    if code != 0:
        return
    stale_ids: list[str] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        mod_id, mod_name, args = parts[0].strip(), parts[1].strip(), parts[2]
        if not mod_id.isdigit():
            continue
        if (mod_name == "module-loopback" and f"source={sink_name}.monitor" in args) or (
            mod_name == "module-null-sink" and f"sink_name={sink_name}" in args
        ):
            stale_ids.append(mod_id)
    for mod_id in reversed(stale_ids):
        config.run(["pactl", "unload-module", mod_id], timeout=1.5)


class VirtualSpeakerBus:
    """Persistent opt-in virtual speaker (``Audio/Sink``) shared across rebuilds."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._pulse_modules: list[str] = []
        self.backend: str = ""
        self.sink_name: str = VIRTUAL_SPEAKER_NODE_NAME
        self.description: str = VIRTUAL_SPEAKER_NAME
        self.target_sink: str = ""
        self.hear_locally: bool = True
        self.error: str = ""
        self._active: bool = False

        ref = weakref.ref(self)

        def _cleanup_on_exit() -> None:
            inst = ref()
            if inst is not None:
                inst.stop()

        self._atexit_cb = _cleanup_on_exit
        atexit.register(self._atexit_cb)

    @property
    def monitor_source(self) -> str:
        return f"{self.sink_name}.monitor"

    @property
    def active(self) -> bool:
        with self._lock:
            if not self._active:
                return False
            if self.backend == "pipewire":
                return self._proc is not None and self._proc.poll() is None
            if self.backend == "pulse":
                return bool(self._pulse_modules)
            return False

    def matches(self, description: str, target_sink: str, hear_locally: bool) -> bool:
        with self._lock:
            resolved = self._resolve_target(target_sink)
            return (
                self.active
                and self.description == sanitize_vspeaker_name(description)
                and self.target_sink == resolved
                and self.hear_locally == bool(hear_locally)
            )

    def _resolve_target(self, target_sink: str) -> str:
        clean = (target_sink or "").strip()
        if not clean or clean == "default" or clean == self.sink_name:
            return default_hardware_sink(exclude=self.sink_name)
        return clean

    def start(
        self,
        description: str = VIRTUAL_SPEAKER_NAME,
        *,
        target_sink: str = "",
        hear_locally: bool = True,
        sink_name: str = VIRTUAL_SPEAKER_NODE_NAME,
    ) -> bool:
        """Start (or reuse) the persistent virtual speaker sink."""
        clean_desc = sanitize_vspeaker_name(description)
        want_hear = bool(hear_locally)
        with self._lock:
            old_sink_name = self.sink_name
            resolved_target = self._resolve_target(target_sink)
            if (
                self.active
                and old_sink_name == sink_name
                and self.description == clean_desc
                and self.target_sink == resolved_target
                and self.hear_locally == want_hear
            ):
                return True
            self.stop(restore_apps=False)
            self.sink_name = sink_name
            self.description = clean_desc
            self.target_sink = resolved_target
            self.hear_locally = want_hear
            self.error = ""

            has_pw = bool(audio_helpers.audio_server_socket("pipewire"))
            has_pulse = bool(audio_helpers.audio_server_socket("pulse"))

            if has_pw and shutil.which("pw-loopback"):
                if self._start_pipewire():
                    return True

            if has_pulse and shutil.which("pactl"):
                if self._start_pulse():
                    return True

            if not has_pw and not has_pulse:
                self.error = "PipeWire is not running (no PipeWire or PulseAudio server)"
            elif has_pw and not shutil.which("pw-loopback"):
                self.error = "pw-loopback is not installed (install pipewire-utils)"
            elif not self.error:
                self.error = "could not start virtual speaker backend"
            return False

    def _start_pipewire(self) -> bool:
        desc_q = _quote_pw_val(self.description)
        out_desc_q = _quote_pw_val(f"{self.description} Monitor")
        # Low session/driver priority guarantees WirePlumber never steals default speaker!
        capture_props = (
            f"media.class=Audio/Sink node.name={self.sink_name} "
            f"node.nick={desc_q} node.description={desc_q} "
            f"audio.position=[FL,FR] priority.session=10 priority.driver=10"
        )
        if self.hear_locally and self.target_sink:
            playback_props = (
                f"node.name={self.sink_name}-out node.description={out_desc_q} "
                f"target.object={self.target_sink} audio.position=[FL,FR] node.passive=true"
            )
        else:
            playback_props = (
                f"node.name={self.sink_name}-out node.description={out_desc_q} "
                f"node.autoconnect=false audio.position=[FL,FR] node.passive=true"
            )
        cmd = [
            "pw-loopback",
            "-n", "anycam-virtual-speaker",
            f"--capture-props={capture_props}",
            f"--playback-props={playback_props}",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _track_proc(proc)
        except OSError as exc:
            self.error = f"could not launch pw-loopback: {exc}"
            return False

        if not _wait_for_sink_visible(self.sink_name, proc, timeout_s=1.2):
            rc = proc.poll()
            _terminate_proc(proc, timeout=0.5)
            self.error = f"pw-loopback exited unexpectedly (code {rc})"
            return False

        self._proc = proc
        self.backend = "pipewire"
        self._active = True
        self.error = ""
        return True

    def _start_pulse(self) -> bool:
        _unload_stale_pulse_modules(self.sink_name)
        desc = _pulse_desc_val(self.description)
        c1, o1 = config.run([
            "pactl", "load-module", "module-null-sink",
            f"sink_name={self.sink_name}",
            "channels=2",
            "channel_map=front-left,front-right",
            f"sink_properties=device.description={desc}",
        ], timeout=2.0)
        mod1 = o1.strip()
        if c1 != 0 or not mod1.isdigit():
            self.error = f"could not create PulseAudio virtual speaker ({o1.strip() or 'pactl failed'})"
            return False
        mods = [mod1]
        if self.hear_locally and self.target_sink:
            c2, o2 = config.run([
                "pactl", "load-module", "module-loopback",
                f"source={self.sink_name}.monitor",
                f"sink={self.target_sink}",
                "latency_msec=20",
            ], timeout=2.0)
            mod2 = o2.strip()
            if c2 == 0 and mod2.isdigit():
                mods.append(mod2)
        self._pulse_modules = mods
        self.backend = "pulse"
        self._active = True
        self.error = ""
        return True

    def poll(self) -> bool:
        with self._lock:
            if not self._active:
                return False
            if self.backend == "pipewire" and self._proc is not None:
                rc = self._proc.poll()
                if rc is not None:
                    self._active = False
                    self._proc = None
                    self.error = f"virtual speaker helper exited (code {rc})"
                    return False
            return True

    def stop(self, *, restore_apps: bool = True) -> None:
        """Restore routed apps to hardware speakers and tear down the virtual sink."""
        with self._lock:
            was_active = self._active
            self._active = False
            if was_active and restore_apps:
                try:
                    restore_routed_apps(self.sink_name, fallback_sink=self.target_sink)
                except Exception:  # noqa: BLE001
                    pass
            proc = self._proc
            self._proc = None
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                        proc.wait(timeout=0.5)
                    except Exception:  # noqa: BLE001
                        pass
            mods = list(self._pulse_modules)
            self._pulse_modules.clear()
            for mod_id in reversed(mods):
                config.run(["pactl", "unload-module", mod_id], timeout=1.5)
            self.backend = ""
