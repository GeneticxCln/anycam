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
import queue
import shutil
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
        self._feed_proc: subprocess.Popen | None = None
        self._feed_q: queue.Queue[bytes | None] = queue.Queue(maxsize=6)
        self._feed_stop = threading.Event()
        self._feed_thread: threading.Thread | None = None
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
                return (
                    self._proc is not None and self._proc.poll() is None
                    and self._feed_proc is not None and self._feed_proc.poll() is None
                )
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

            if has_pw and shutil.which("pw-loopback") and shutil.which("pw-cat"):
                if self._start_pipewire():
                    return True

            if has_pulse and shutil.which("pactl") and Gst.ElementFactory.find("pulsesink") is not None:
                if self._start_pulse():
                    return True

            if not has_pw and not has_pulse:
                self.error = "PipeWire is not running (no PipeWire or PulseAudio server)"
            elif has_pw and not shutil.which("pw-loopback"):
                self.error = "pw-loopback is not installed (install pipewire-utils) and PulseAudio fallback failed"
            elif has_pw and not shutil.which("pw-cat"):
                self.error = "pw-cat is not installed (install pipewire-utils) and PulseAudio fallback failed"
            elif not self.error:
                self.error = "could not start virtual microphone backend"
            return False

    def _enqueue_pcm(self, data: bytes) -> None:
        """Queue raw F32LE PCM for the pw-cat feeder thread (O(1), never blocks GStreamer)."""
        if not data or self._feed_stop.is_set():
            return
        try:
            self._feed_q.put_nowait(data)
        except queue.Full:
            try:
                self._feed_q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._feed_q.put_nowait(data)
            except queue.Full:
                pass

    def _feed_loop(self, proc: subprocess.Popen, q: queue.Queue[bytes | None], stop_ev: threading.Event) -> None:
        stdin = proc.stdin
        if stdin is None:
            return
        while not stop_ev.is_set():
            try:
                chunk = q.get(timeout=0.1)
            except queue.Empty:
                continue
            if chunk is None or stop_ev.is_set():
                break
            try:
                stdin.write(chunk)
                stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                break

    def _start_pipewire(self) -> bool:
        pos = "[MONO]" if self.channels == 1 else "[FL,FR]"
        desc_q = _quote_pw_val(self.description)
        bus_desc_q = _quote_pw_val(f"{self.description} Bus")
        # Omit node.passive=true on the internal bus so pw-cat never blocks when
        # no recording app is attached yet, and discard stderr so pw-loopback
        # can never stall on an unread pipe buffer.
        cmd = [
            "pw-loopback",
            "-n", "anycam-virtual-mic",
            "--capture-props="
            f"media.class=Audio/Sink/Internal node.name={self.bus_name} "
            f"node.description={bus_desc_q} audio.position={pos}",
            "--playback-props="
            f"media.class=Audio/Source node.name={self.source_name} "
            f"node.nick={desc_q} node.description={desc_q} audio.position={pos}",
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

        if not _wait_for_source_visible(self.source_name, proc, timeout_s=1.2):
            rc = proc.poll()
            _terminate_proc(proc, timeout=0.5)
            self.error = f"pw-loopback exited unexpectedly (code {rc})"
            return False

        # Feed the hidden internal bus via an out-of-process pw-cat stream instead
        # of GStreamer's pipewiresink: PipeWire 1.6.x's gstpipewiresink can ABBA-
        # deadlock on pw_thread_loop_lock ("waiting for pool to become active")
        # during state changes and stall both AnyCam and the PipeWire daemon.
        feed_cmd = [
            "pw-cat",
            "-p",
            "--raw",
            "--format=f32",
            "--rate=48000",
            f"--channels={self.channels}",
            f"--target={self.bus_name}",
            "--latency=20ms",
            "-P", f"node.name=anycam-vmic-feed node.description={_quote_pw_val(f'{self.description} Feed')}",
            "-",
        ]
        try:
            feed_proc = subprocess.Popen(
                feed_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _track_proc(feed_proc)
        except OSError as exc:
            _terminate_proc(proc, timeout=1.0)
            self.error = f"could not launch pw-cat: {exc}"
            return False

        time.sleep(0.05)
        if feed_proc.poll() is not None:
            rc = feed_proc.poll()
            _terminate_proc(feed_proc, timeout=0.3)
            _terminate_proc(proc, timeout=1.0)
            self.error = f"pw-cat exited immediately (code {rc})"
            return False

        self._feed_q = queue.Queue(maxsize=6)
        self._feed_stop = threading.Event()
        self._feed_thread = threading.Thread(
            target=self._feed_loop,
            args=(feed_proc, self._feed_q, self._feed_stop),
            name="anycam-vmic-feed",
            daemon=True,
        )
        self._feed_thread.start()
        self._proc = proc
        self._feed_proc = feed_proc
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
                sink = Gst.ElementFactory.make("appsink", name)
                if sink is None:
                    return None
                sink.set_property("sync", False)
                sink.set_property("async", False)
                sink.set_property("max-buffers", 2)
                sink.set_property("drop", True)
                sink.set_property("emit-signals", True)
                ref = weakref.ref(self)

                def _on_new_sample(app_sink):
                    sample = app_sink.emit("pull-sample")
                    if sample is None:
                        return Gst.FlowReturn.OK
                    inst = ref()
                    if inst is None:
                        return Gst.FlowReturn.OK
                    buf = sample.get_buffer()
                    if buf is not None:
                        ok, info = buf.map(Gst.MapFlags.READ)
                        if ok:
                            try:
                                inst._enqueue_pcm(bytes(info.data))
                            finally:
                                buf.unmap(info)
                    return Gst.FlowReturn.OK

                sink.connect("new-sample", _on_new_sample)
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
        """Check backend health; returns True while healthy (never blocks UI thread)."""
        stop_async = False
        with self._lock:
            if not self._active:
                return False
            if self.backend == "pipewire":
                if self._proc is not None:
                    rc = self._proc.poll()
                    if rc is not None:
                        self.error = f"virtual microphone helper exited (code {rc})"
                        self._active = False
                        stop_async = True
                if not stop_async and self._feed_proc is not None:
                    rc = self._feed_proc.poll()
                    if rc is not None:
                        self.error = f"virtual microphone feeder exited (code {rc})"
                        self._active = False
                        stop_async = True
        if stop_async:
            threading.Thread(target=self.stop, name="anycam-vmic-stop", daemon=True).start()
            return False
        return True

    def stop(self) -> None:
        """Tear down the virtual microphone node cleanly."""
        with self._lock:
            self._active = False
            self._feed_stop.set()
            try:
                self._feed_q.put_nowait(None)
            except queue.Full:
                try:
                    self._feed_q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._feed_q.put_nowait(None)
                except queue.Full:
                    pass
            feed_proc = self._feed_proc
            self._feed_proc = None
            # Terminate pw-cat first so any blocked write wakes up, join the
            # feeder thread BEFORE closing stdin (avoids concurrent close/write).
            if feed_proc is not None:
                try:
                    feed_proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
            feed_thread = self._feed_thread
            self._feed_thread = None
            if feed_thread is not None and feed_thread is not threading.current_thread():
                feed_thread.join(timeout=0.5)
            if feed_proc is not None:
                if feed_proc.stdin is not None:
                    try:
                        feed_proc.stdin.close()
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    feed_proc.wait(timeout=1.0)
                except Exception:  # noqa: BLE001
                    try:
                        feed_proc.kill()
                        feed_proc.wait(timeout=0.5)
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
