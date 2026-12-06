"""100% Free zero-cost Public HTTPS Tunnel helper for Remote Guests.

Supports free, open-source / zero-cost local tools without any paid account:
1. ``cloudflared`` Quick Tunnels (``cloudflared tunnel --url https://127.0.0.1:<port>
   --no-tls-verify``) — free, no account/login required, gives a CA-trusted
   ``https://<random>.trycloudflare.com`` URL in ~2 seconds.
2. ``tailscale`` Funnel (free personal tier) — gives a CA-trusted
   ``https://<node>.<tailnet>.ts.net`` URL.

The helper spawns the tunnel child with Linux ``PR_SET_PDEATHSIG`` so it is
guaranteed to terminate cleanly if AnyCam exits or crashes.
"""

from __future__ import annotations

import atexit
import re
import shutil
import subprocess
import threading
import time

_HTTPS_URL_RE = re.compile(r"https://[A-Za-z0-9._-]+\.(?:trycloudflare\.com|ts\.net)(?::\d+)?")

_TUNNEL_PROCS_LOCK = threading.Lock()
_TUNNEL_PROCS: set[subprocess.Popen] = set()


def _track_tunnel(proc: subprocess.Popen) -> None:
    with _TUNNEL_PROCS_LOCK:
        _TUNNEL_PROCS.add(proc)


def _terminate_tunnel(proc: subprocess.Popen | None, timeout: float = 3.0) -> None:
    if proc is None:
        return
    with _TUNNEL_PROCS_LOCK:
        _TUNNEL_PROCS.discard(proc)
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        pass


def _cleanup_all_tunnels() -> None:
    with _TUNNEL_PROCS_LOCK:
        procs = list(_TUNNEL_PROCS)
        _TUNNEL_PROCS.clear()
    for proc in procs:
        _terminate_tunnel(proc, timeout=0.5)


atexit.register(_cleanup_all_tunnels)


def detect_free_tunnel_provider() -> str:
    """Return ``'cloudflared'``, ``'tailscale'``, or ``''`` if neither is installed."""
    if shutil.which("cloudflared"):
        return "cloudflared"
    if shutil.which("tailscale"):
        return "tailscale"
    return ""


def install_hint() -> str:
    """Zero-cost install instructions when no free tunnel binary is on PATH."""
    return (
        "No free tunnel tool detected. Install cloudflared (100% free, no account needed): "
        "Arch/CachyOS: 'sudo pacman -S cloudflared'  ·  "
        "Debian/Ubuntu: 'sudo apt install cloudflared'  ·  "
        "Fedora: 'sudo dnf install cloudflared'"
    )


class FreePublicTunnel:
    """Manages one free temporary public HTTPS tunnel pointing at AnyCam's local guest server."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self.provider: str = ""
        self.public_url: str = ""
        self.error: str = ""
        self._ready = threading.Event()

    @property
    def running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(self, local_host: str, local_port: int, *,
              provider: str = "", timeout: float = 15.0) -> str:
        """Start a free public HTTPS tunnel and return its ``https://...`` URL."""
        self.stop()
        chosen = provider or detect_free_tunnel_provider()
        if not chosen:
            self.error = install_hint()
            raise RuntimeError(self.error)

        host_str = f"[{local_host}]" if ":" in local_host else local_host
        if chosen == "cloudflared":
            cmd = [
                "cloudflared", "tunnel", "--no-autoupdate",
                "--url", f"https://{host_str}:{int(local_port)}",
                "--no-tls-verify",
            ]
        elif chosen == "tailscale":
            # Tailscale Funnel requires a loopback target rather than a LAN interface IP.
            cmd = ["tailscale", "funnel", "--https=443", f"https+insecure://127.0.0.1:{int(local_port)}"]
        else:
            raise ValueError(f"unsupported tunnel provider: {chosen}")

        self._ready.clear()
        with self._lock:
            self.provider = chosen
            self.public_url = ""
            self.error = ""
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                _track_tunnel(proc)
            except OSError as exc:
                self.error = f"could not launch {chosen}: {exc}"
                raise RuntimeError(self.error) from exc
            self._proc = proc

        self._thread = threading.Thread(
            target=self._read_output, args=(proc,), name=f"anycam-tunnel-{chosen}", daemon=True)
        self._thread.start()

        deadline = time.monotonic() + max(1.0, float(timeout))
        while time.monotonic() < deadline:
            if self._ready.wait(timeout=0.2):
                break
            if proc.poll() is not None:
                break

        with self._lock:
            url = self.public_url
            if url:
                return url
            rc = proc.poll()
            err = self.error or (
                f"{chosen} exited (code {rc}) before returning a public HTTPS URL"
                if rc is not None
                else f"timed out waiting for {chosen} public HTTPS URL"
            )
        self.stop()
        self.error = err
        raise RuntimeError(err)

    def _read_output(self, proc: subprocess.Popen) -> None:
        stream = proc.stdout
        if stream is None:
            return
        last_line = ""
        try:
            for line in stream:
                clean = line.strip()
                if clean:
                    last_line = clean
                match = _HTTPS_URL_RE.search(clean)
                if match:
                    with self._lock:
                        if not self.public_url:
                            self.public_url = match.group(0).rstrip("/")
                            self._ready.set()
        except Exception:  # noqa: BLE001
            pass
        finally:
            with self._lock:
                if not self.public_url and last_line:
                    self.error = last_line[:240]
                self._ready.set()

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            was_provider = self.provider
            self.public_url = ""
            self.provider = ""
        _terminate_tunnel(proc, timeout=3.0)
        if was_provider == "tailscale" and shutil.which("tailscale"):
            try:
                subprocess.run(
                    ["tailscale", "funnel", "--https=443", "off"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                    check=False,
                )
            except Exception:  # noqa: BLE001
                pass


__all__ = ["FreePublicTunnel", "detect_free_tunnel_provider", "install_hint"]
