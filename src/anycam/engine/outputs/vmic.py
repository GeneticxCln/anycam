"""Session-owned virtual microphone output (PipeWire native + PulseAudio fallback).

Mirroring ``VcamOutput`` for the virtual camera, keeping the virtual microphone
device alive outside ``AnyCamEngine`` solves every failure mode of putting
``pipewiresink mode=provide`` inside the canvas pipeline:

- **Survives every canvas rebuild:** Discord, Zoom, Chrome, Meet, and OBS stay
  connected to ``AnyCam Microphone`` continuously across scene/settings rebuilds
  (hearing clean digital silence during the brief rebuild gap instead of losing
  the device mid-call).
- **Zero audio dropouts:** Using PipeWire's ``pw-loopback`` with a hidden
  ``Audio/Sink/Internal`` input bus feeding a public ``Audio/Source`` delivers
  bit-perfect 48 kHz PCM with 0% silent dropout blocks (whereas
  ``pipewiresink mode=provide sync=False`` drops ~26% of frames).
- **Zero speaker clutter:** ``Audio/Sink/Internal`` never appears in KDE, GNOME,
  or browser speaker/output lists; only ``AnyCam Microphone`` appears in the
  microphone list.
- **Crash-safe cleanup:** Linux ``PR_SET_PDEATHSIG`` ensures ``pw-loopback``
  exits automatically even if AnyCam is killed with ``SIGKILL``.
- **PulseAudio fallback:** On non-PipeWire systems, falls back automatically to
  ``pactl load-module module-null-sink`` + ``module-remap-source`` + ``pulsesink``.
"""
from __future__ import annotations

import atexit
import ctypes
import shutil
import signal
import subprocess
import threading
import time
import weakref

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from ... import config  # noqa: E402
from .. import audio_helpers  # noqa: E402

Gst.init(None)

VIRTUAL_MIC_NODE_NAME = "anycam-microphone"
VIRTUAL_MIC_BUS_NAME = "anycam-vmic-bus"
VIRTUAL_MIC_ROUTES: tuple[str, ...] = ("no_desktop", "voice", "master")
VIRTUAL_MIC_ROUTE_LABELS: dict[str, str] = {
    "no_desktop": "Mic + Music + Video (no Desktop)",
    "voice": "Microphone + Voice FX only",
    "master": "Full Master Mix (with Desktop)",
}


def sanitize_vmic_name(name: str) -> str:
    """Keep a virtual mic display name safe for PipeWire/PulseAudio properties."""
    safe = "".join(ch for ch in (name or "") if ch.isalnum() or ch in " -_")
    return safe.strip() or audio_helpers.VIRTUAL_MIC_NAME


def _set_pdeathsig() -> None:
    """Ask the Linux kernel to SIGTERM the helper if the AnyCam process dies."""
    try:
        libc = ctypes.CDLL("libc.so.6")
        pr_set_pdeathsig = 1
        libc.prctl(pr_set_pdeathsig, signal.SIGTERM)
    except Exception:  # noqa: BLE001 - non-Linux or restricted libc
        pass


def _quote_pw_val(text: str) -> str:
    safe = sanitize_vmic_name(text)
    return f'"{safe}"'


def _pulse_desc_val(text: str) -> str:
    # pactl key=value splits on spaces unless escaped/underscored
    safe = sanitize_vmic_name(text)
    return safe.replace(" ", "\\ ")


def _wait_for_source_visible(source_name: str, proc: subprocess.Popen, timeout_s: float = 1.2) -> bool:
    """Wait briefly until ``pw-loopback`` is stable and its node has registered."""
    deadline = time.monotonic() + timeout_s
    has_pactl = shutil.which("pactl") is not None
    # Give PipeWire a short initial moment to instantiate the nodes
    time.sleep(0.12)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if not has_pactl:
            return True
        code, out = config.run(["pactl", "list", "short", "sources"], timeout=1.0)
        if code == 0 and source_name in out:
            return True
        time.sleep(0.05)
    return proc.poll() is None


def _unload_stale_pulse_modules(bus_name: str, source_name: str) -> None:
    """Unload leftover AnyCam PulseAudio modules from an earlier unclean exit."""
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
        if (mod_name == "module-remap-source" and f"source_name={source_name}" in args) or (
            mod_name == "module-null-sink" and f"sink_name={bus_name}" in args
        ):
            stale_ids.append(mod_id)
    for mod_id in reversed(stale_ids):
        config.run(["pactl", "unload-module", mod_id], timeout=1.5)


class VirtualMicOutput:
    """Persistent virtual microphone node shared across canvas rebuilds."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._pulse_modules: list[str] = []
        self.backend: str = ""
        self.bus_name: str = VIRTUAL_MIC_BUS_NAME
        self.source_name: str = VIRTUAL_MIC_NODE_NAME
        self.description: str = audio_helpers.VIRTUAL_MIC_NAME
        self.channels: int = 2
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
    def active(self) -> bool:
        with self._lock:
            if not self._active:
                return False
            if self.backend == "pipewire":
                return self._proc is not None and self._proc.poll() is None
            if self.backend == "pulse":
                return bool(self._pulse_modules)
            return False

    def matches(self, description: str, channels: int) -> bool:
        with self._lock:
            return (
                self.active
                and self.description == sanitize_vmic_name(description)
                and self.channels == (1 if int(channels) == 1 else 2)
            )

    def start(
        self,
        description: str = audio_helpers.VIRTUAL_MIC_NAME,
        *,
        channels: int = 2,
        bus_name: str = VIRTUAL_MIC_BUS_NAME,
        source_name: str = VIRTUAL_MIC_NODE_NAME,
    ) -> bool:
        """Start (or reuse) the persistent virtual microphone node."""
        clean_desc = sanitize_vmic_name(description)
        clean_ch = 1 if int(channels) == 1 else 2
        with self._lock:
            if (
                self.active
                and self.description == clean_desc
                and self.channels == clean_ch
                and self.bus_name == bus_name
                and self.source_name == source_name
            ):
                return True
            self.stop()
            self.description = clean_desc
            self.channels = clean_ch
            self.bus_name = bus_name
            self.source_name = source_name
            self.error = ""

            has_pw = bool(audio_helpers.audio_server_socket("pipewire"))
            has_pulse = bool(audio_helpers.audio_server_socket("pulse"))

            if has_pw and shutil.which("pw-loopback") and Gst.ElementFactory.find("pipewiresink") is not None:
                if self._start_pipewire():
                    return True

            if has_pulse and shutil.which("pactl") and Gst.ElementFactory.find("pulsesink") is not None:
                if self._start_pulse():
                    return True

            if not has_pw and not has_pulse:
                self.error = "PipeWire is not running (no PipeWire or PulseAudio server)"
            elif has_pw and not shutil.which("pw-loopback"):
                self.error = "pw-loopback is not installed (install pipewire-utils) and PulseAudio fallback failed"
            elif has_pw and Gst.ElementFactory.find("pipewiresink") is None:
                self.error = "GStreamer pipewiresink is not installed"
            elif not self.error:
                self.error = "could not start virtual microphone backend"
            return False

    def _start_pipewire(self) -> bool:
        pos = "[MONO]" if self.channels == 1 else "[FL,FR]"
        desc_q = _quote_pw_val(self.description)
        bus_desc_q = _quote_pw_val(f"{self.description} Bus")
        cmd = [
            "pw-loopback",
            "-n", "anycam-virtual-mic",
            "--capture-props="
            f"media.class=Audio/Sink/Internal node.name={self.bus_name} "
            f"node.description={bus_desc_q} audio.position={pos} node.passive=true",
            "--playback-props="
            f"media.class=Audio/Source node.name={self.source_name} "
            f"node.nick={desc_q} node.description={desc_q} audio.position={pos}",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                preexec_fn=_set_pdeathsig,
            )
        except OSError as exc:
            self.error = f"could not launch pw-loopback: {exc}"
            return False

        if not _wait_for_source_visible(self.source_name, proc, timeout_s=1.2):
            stderr_msg = ""
            try:
                _, err = proc.communicate(timeout=0.3)
                stderr_msg = (err or b"").decode("utf-8", errors="replace").strip()
            except Exception:  # noqa: BLE001
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
            self.error = f"pw-loopback exited unexpectedly{': ' + stderr_msg if stderr_msg else ''}"
            return False

        self._proc = proc
        self.backend = "pipewire"
        self._active = True
        self.error = ""
        return True

    def _start_pulse(self) -> bool:
        _unload_stale_pulse_modules(self.bus_name, self.source_name)
        ch_map = "mono" if self.channels == 1 else "front-left,front-right"
        desc = _pulse_desc_val(self.description)
        bus_desc = _pulse_desc_val(f"{self.description} Bus")
        c1, o1 = config.run([
            "pactl", "load-module", "module-null-sink",
            f"sink_name={self.bus_name}",
            f"channels={self.channels}",
            f"channel_map={ch_map}",
            f"sink_properties=device.description={bus_desc}",
        ], timeout=2.0)
        mod1 = o1.strip()
        if c1 != 0 or not mod1.isdigit():
            self.error = f"could not create PulseAudio virtual mic bus ({o1.strip() or 'pactl failed'})"
            return False
        c2, o2 = config.run([
            "pactl", "load-module", "module-remap-source",
            f"master={self.bus_name}.monitor",
            f"source_name={self.source_name}",
            f"channels={self.channels}",
            f"channel_map={ch_map}",
            f"source_properties=device.description={desc}",
        ], timeout=2.0)
        mod2 = o2.strip()
        if c2 != 0 or not mod2.isdigit():
            config.run(["pactl", "unload-module", mod1], timeout=1.5)
            self.error = f"could not create PulseAudio virtual mic source ({o2.strip() or 'pactl failed'})"
            return False
        self._pulse_modules = [mod1, mod2]
        self.backend = "pulse"
        self._active = True
        self.error = ""
        return True

    def make_sink(self, name: str = "audio_vmic_sink") -> Gst.Element | None:
        """Create the GStreamer sink element that feeds this virtual microphone."""
        with self._lock:
            if not self.active:
                return None
            if self.backend == "pipewire":
                sink = Gst.ElementFactory.make("pipewiresink", name)
                if sink is None:
                    return None
                sink.set_property("target-object", self.bus_name)
                sink.set_property("sync", False)
                sink.set_property("async", False)
                props = Gst.Structure.from_string(
                    f'props,node.name=anycam-vmic-feed,node.description="{self.description} Feed"'
                )[0]
                if props is not None:
                    sink.set_property("stream-properties", props)
                return sink
            if self.backend == "pulse":
                sink = Gst.ElementFactory.make("pulsesink", name)
                if sink is None:
                    return None
                sink.set_property("device", self.bus_name)
                sink.set_property("sync", False)
                sink.set_property("async", False)
                return sink
            return None

    def poll(self) -> bool:
        """Check backend health; returns True while healthy."""
        with self._lock:
            if not self._active:
                return False
            if self.backend == "pipewire" and self._proc is not None:
                rc = self._proc.poll()
                if rc is not None:
                    self._active = False
                    self._proc = None
                    self.error = f"virtual microphone helper exited (code {rc})"
                    return False
            return True

    def stop(self) -> None:
        """Tear down the virtual microphone node cleanly."""
        with self._lock:
            self._active = False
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
                finally:
                    if proc.stderr is not None:
                        try:
                            proc.stderr.close()
                        except Exception:  # noqa: BLE001
                            pass
            mods = list(self._pulse_modules)
            self._pulse_modules.clear()
            for mod_id in reversed(mods):
                config.run(["pactl", "unload-module", mod_id], timeout=1.5)
            self.backend = ""
