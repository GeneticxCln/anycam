"""Watch a v4l2loopback device for external consumer apps (Discord, Zoom, Chrome).

Uses v4l2loopback >= 0.13's ``V4L2_EVENT_PRI_CLIENT_USAGE`` kernel event via
``VIDIOC_SUBSCRIBE_EVENT`` + ``poll(POLLPRI)`` + ``VIDIOC_DQEVENT`` for instant,
zero-polling notifications, falling back to a lightweight ``/proc/<pid>/fd``
scan on older kernels/drivers.
"""
from __future__ import annotations

import errno
import fcntl
import os
import select
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path

# Verified against Linux <linux/videodev2.h> on x86_64/arm64 (LP64).
VIDIOC_SUBSCRIBE_EVENT = 0x4020565A
VIDIOC_DQEVENT = 0x80885659
V4L2_EVENT_PRIVATE_START = 0x08000000
V4L2_EVENT_SUB_FL_SEND_INITIAL = 0x00000001
# From v4l2loopback.h (v0.13+): V4L2_EVENT_PRI_CLIENT_USAGE
V4L2_EVENT_CLIENT_USAGE = V4L2_EVENT_PRIVATE_START + 0x08E00000 + 1

_SUB_STRUCT = struct.Struct("III5I")   # 32 bytes
_EV_SIZE = 136                         # sizeof(struct v4l2_event)
_EV_TYPE_COUNT = struct.Struct("I4xI") # type at offset 0, u.data[0:4] at offset 8


def count_proc_consumers(device: str, *, self_pid: int | None = None,
                         proc_root: Path = Path("/proc")) -> int:
    """Count external processes holding ``device`` open via ``/proc/<pid>/fd``."""
    try:
        target = os.path.realpath(device)
    except OSError:
        return 0
    if not target:
        return 0
    own = os.getpid() if self_pid is None else int(self_pid)
    pids: set[int] = set()
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return 0
    for entry in entries:
        name = entry.name
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == own:
            continue
        fd_dir = entry / "fd"
        try:
            for fd_link in fd_dir.iterdir():
                try:
                    if os.path.realpath(str(fd_link)) == target:
                        pids.add(pid)
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return len(pids)


class LoopbackConsumerMonitor:
    """Background monitor invoking ``callback(count)`` when external consumers change."""

    def __init__(
        self,
        device: str,
        callback: Callable[[int], None],
        *,
        poll_interval_s: float = 0.6,
    ) -> None:
        self.device = str(device)
        self._callback = callback
        self._poll_interval_s = max(0.15, float(poll_interval_s))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_count: int = -1
        self.mode: str = "idle"

    @property
    def last_count(self) -> int:
        return max(0, self._last_count)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="anycam-vcam-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)

    def _emit(self, count: int) -> None:
        count = max(0, int(count))
        if count != self._last_count:
            self._last_count = count
            try:
                self._callback(count)
            except Exception:  # noqa: BLE001
                pass

    def _run(self) -> None:
        while not self._stop.is_set():
            if not Path(self.device).exists():
                self.mode = "missing"
                self._stop.wait(1.0)
                continue
            if not self._run_kernel_events():
                self._run_proc_fallback()

    def _run_kernel_events(self) -> bool:
        try:
            fd = os.open(self.device, os.O_RDWR | os.O_NONBLOCK)
        except OSError:
            return False
        try:
            sub = bytearray(_SUB_STRUCT.pack(
                V4L2_EVENT_CLIENT_USAGE, 0, V4L2_EVENT_SUB_FL_SEND_INITIAL,
                0, 0, 0, 0, 0))
            try:
                fcntl.ioctl(fd, VIDIOC_SUBSCRIBE_EVENT, sub, True)
            except OSError:
                return False
            self.mode = "kernel-event"
            poller = select.poll()
            poller.register(fd, select.POLLPRI)
            while not self._stop.is_set():
                try:
                    ready = poller.poll(300)
                except OSError as exc:
                    if exc.errno == errno.EINTR:
                        continue
                    break
                if not ready:
                    continue
                if not (ready[0][1] & select.POLLPRI):
                    continue
                while not self._stop.is_set():
                    buf = bytearray(_EV_SIZE)
                    try:
                        fcntl.ioctl(fd, VIDIOC_DQEVENT, buf, True)
                    except OSError:
                        break
                    ev_type, count = _EV_TYPE_COUNT.unpack_from(buf, 0)
                    if ev_type == V4L2_EVENT_CLIENT_USAGE:
                        self._emit(count)
            return True
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def _run_proc_fallback(self) -> None:
        self.mode = "proc-scan"
        while not self._stop.is_set():
            if not Path(self.device).exists():
                return
            self._emit(count_proc_consumers(self.device))
            deadline = time.monotonic() + self._poll_interval_s
            while not self._stop.is_set() and time.monotonic() < deadline:
                self._stop.wait(min(0.15, max(0.01, deadline - time.monotonic())))
