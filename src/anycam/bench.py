"""End-to-end visual-barcode latency benchmark (``anycam bench``).

Stamps a high-contrast 36-bit black/white sequence barcode (4-bit magic + 32-bit
sequence number) along the top edge of incoming source frames.  The barcode
survives RGBA <-> YUY2 conversion and lets the output tap (preview or a real
``v4l2src`` loopback consumer) match every frame back to its exact arrival
timestamp to report mean / p50 / p95 / max latency in milliseconds.
"""
from __future__ import annotations

import argparse
import json
import math
import threading
import time
from typing import Any

import numpy as np

STAMP_MAGIC = 0xA  # 1010 binary prefix to reject unstamped/standby frames
STAMP_BITS = 36    # 4 magic bits + 32 sequence bits


def _bar_height(height: int) -> int:
    return max(4, int(height) // 40)


def stamp_frame(frame: np.ndarray, seq: int) -> None:
    """Draw a scale-invariant 36-bit B/W barcode across the top edge of an HxWx(3|4) frame."""
    h, w = frame.shape[:2]
    bh = _bar_height(h)
    if h < bh or w < STAMP_BITS * 2:
        return
    word = ((STAMP_MAGIC & 0xF) << 32) | (int(seq) & 0xFFFFFFFF)
    for idx in range(STAMP_BITS):
        bit = (word >> idx) & 1
        val = 255 if bit else 0
        x0 = (idx * w) // STAMP_BITS
        x1 = ((idx + 1) * w) // STAMP_BITS
        frame[0:bh, x0:x1, :3] = val
        if frame.shape[2] == 4:
            frame[0:bh, x0:x1, 3] = 255


def read_stamp(frame: np.ndarray) -> int | None:
    """Decode the 32-bit sequence number stamped by :func:`stamp_frame`, or None."""
    h, w = frame.shape[:2]
    bh = _bar_height(h)
    if h < bh or w < STAMP_BITS * 2:
        return None
    cy = bh // 2
    word = 0
    for idx in range(STAMP_BITS):
        cx = int(((idx + 0.5) * w) / STAMP_BITS)
        # Green channel (index 1) has highest luma weight and survives YUY2 and scaling cleanly.
        if int(frame[cy, cx, 1]) >= 128:
            word |= 1 << idx
    magic = (word >> 32) & 0xF
    if magic != STAMP_MAGIC:
        return None
    return word & 0xFFFFFFFF


def summarize_ms(samples: list[float]) -> dict[str, Any]:
    """Compute count, min, mean, p50, p95, max in milliseconds."""
    clean = sorted(float(x) for x in samples if math.isfinite(x) and x >= 0.0)
    if not clean:
        return {"count": 0, "min_ms": 0.0, "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    n = len(clean)
    return {
        "count": n,
        "min_ms": round(clean[0], 2),
        "mean_ms": round(sum(clean) / n, 2),
        "p50_ms": round(clean[n // 2], 2),
        "p95_ms": round(clean[min(n - 1, int(n * 0.95))], 2),
        "max_ms": round(clean[-1], 2),
    }


def run_latency_bench(
    *,
    seconds: float = 3.0,
    width: int = 640,
    height: int = 360,
    fps: int = 30,
    filter_name: str = "",
    canvas: str = "cpu",
    vcam_device: str = "",
) -> dict[str, Any]:
    """Measure end-to-end latency through a real AnyCamEngine pipeline."""
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import Gst  # noqa: E402

    from .demo import build_demo_project
    from .pipeline import AnyCamEngine

    Gst.init(None)
    project = build_demo_project("testsrc", width, height, fps)
    if filter_name and project.scene.layers:
        project.scene.layers[0].effects.filter = filter_name

    stamps: dict[int, float] = {}
    lock = threading.Lock()
    seq_counter = [0]
    preview_latencies_ms: list[float] = []
    vcam_latencies_ms: list[float] = []

    def on_preview_frame(sample) -> None:
        now = time.monotonic()
        buf = sample.get_buffer()
        caps = sample.get_caps()
        if buf is None or caps is None or caps.get_size() == 0:
            return
        st = caps.get_structure(0)
        fw = int(st.get_value("width"))
        fh = int(st.get_value("height"))
        fmt = str(st.get_string("format") or "RGBA")
        channels = 3 if fmt in ("RGB", "BGR") else 4
        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return
        try:
            arr = np.frombuffer(info.data, dtype=np.uint8)
            stride = ((fw * channels + 3) // 4) * 4
            if arr.size < stride * fh:
                return
            rows = arr[: stride * fh].reshape((fh, stride))
            frame = rows[:, : fw * channels].reshape((fh, fw, channels))
            decoded = read_stamp(frame)
        finally:
            buf.unmap(info)
        if decoded is not None:
            with lock:
                t0 = stamps.get(decoded)
            if t0 is not None:
                preview_latencies_ms.append((now - t0) * 1000.0)

    use_vcam = bool(vcam_device)
    engine = AnyCamEngine(
        project,
        preview=True,
        vcam=use_vcam,
        canvas=canvas,
        on_frame=on_preview_frame,
    ).build()

    # Attach buffer probe right after the source's RGBA capsfilter (pre-effects) so
    # the measured latency covers effects + compositing + preview/vcam output.
    def stamp_probe(_pad, probe_info):
        buf = probe_info.get_buffer()
        if buf is None:
            return Gst.PadProbeReturn.OK
        caps = _pad.get_current_caps()
        if caps is None or caps.get_size() == 0:
            return Gst.PadProbeReturn.OK
        st = caps.get_structure(0)
        fw = int(st.get_value("width"))
        fh = int(st.get_value("height"))
        fmt = str(st.get_string("format") or "RGBA")
        channels = 3 if fmt in ("RGB", "BGR") else 4
        ok, map_info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.PadProbeReturn.OK
        try:
            raw = np.frombuffer(map_info.data, dtype=np.uint8)
            expected = fw * fh * channels
            if raw.size < expected:
                return Gst.PadProbeReturn.OK
            frame = raw[:expected].reshape((fh, fw, channels)).copy()
        finally:
            buf.unmap(map_info)
        with lock:
            seq_counter[0] += 1
            seq = seq_counter[0]
            stamps[seq] = time.monotonic()
            if len(stamps) > 600:
                oldest = seq - 600
                stamps.pop(oldest, None)
        stamp_frame(frame, seq)
        payload = frame.tobytes()
        if buf.mini_object.is_writable() and buf.is_all_memory_writable():
            buf.fill(0, payload)
        else:
            setter = getattr(probe_info, "set_buffer", None)
            if setter is not None:
                out = buf.copy_deep()
                out.fill(0, payload)
                setter(out)
        return Gst.PadProbeReturn.OK

    # Stamp pre-effects on the first layer chain's RGBA capsfilter (elements[2] in test_chain),
    # falling back to chain tail or compositor sink pad.
    stamped_pad = None
    for chain in getattr(engine, "_layer_chains", {}).values():
        elems = list(getattr(chain, "elements", ()))
        target = elems[2] if len(elems) >= 3 else getattr(chain, "tail", None)
        if target is not None:
            pad = target.get_static_pad("src")
            if pad is not None:
                pad.add_probe(Gst.PadProbeType.BUFFER, stamp_probe)
                stamped_pad = pad
                break
    if stamped_pad is None and engine.compositor is not None:
        for pad in engine.compositor.sinkpads:
            if pad.get_name() != "sink_0":
                pad.add_probe(Gst.PadProbeType.BUFFER, stamp_probe)
                stamped_pad = pad
                break

    consumer_pipe = None
    if use_vcam:
        try:
            desc = (
                f"v4l2src device={vcam_device} ! videoconvert ! "
                f"video/x-raw,format=RGBA,width={width},height={height} ! "
                f"appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false"
            )
            consumer_pipe = Gst.parse_launch(desc)
            csink = consumer_pipe.get_by_name("sink")

            def on_vcam_sample(sink):
                now = time.monotonic()
                sample = sink.emit("pull-sample")
                if sample is None:
                    return Gst.FlowReturn.OK
                buf = sample.get_buffer()
                if buf is None:
                    return Gst.FlowReturn.OK
                ok, info = buf.map(Gst.MapFlags.READ)
                if not ok:
                    return Gst.FlowReturn.OK
                try:
                    arr = np.frombuffer(info.data, dtype=np.uint8)
                    if arr.size >= width * height * 4:
                        decoded = read_stamp(arr[: width * height * 4].reshape((height, width, 4)))
                        if decoded is not None:
                            with lock:
                                t0 = stamps.get(decoded)
                            if t0 is not None:
                                vcam_latencies_ms.append((now - t0) * 1000.0)
                finally:
                    buf.unmap(info)
                return Gst.FlowReturn.OK

            csink.connect("new-sample", on_vcam_sample)
        except Exception:  # noqa: BLE001
            consumer_pipe = None

    engine.start()
    if consumer_pipe is not None:
        consumer_pipe.set_state(Gst.State.PLAYING)
    try:
        end = time.monotonic() + max(0.5, float(seconds))
        while time.monotonic() < end:
            engine.pump(0)
            time.sleep(0.002)
    finally:
        if consumer_pipe is not None:
            consumer_pipe.set_state(Gst.State.NULL)
        report = engine.stop()

    delivered = int(report.get("frames", 0)) if isinstance(report, dict) else int(getattr(report, "frames", 0))
    measured_fps = float(report.get("fps", 0.0)) if isinstance(report, dict) else float(getattr(report, "fps", 0.0))
    result: dict[str, Any] = {
        "width": width,
        "height": height,
        "fps": fps,
        "canvas": engine.canvas_backend,
        "filter": filter_name or "none",
        "stamped_frames": seq_counter[0],
        "delivered_frames": delivered,
        "measured_fps": round(measured_fps, 2),
        "source_to_preview": summarize_ms(preview_latencies_ms),
    }
    if use_vcam:
        result["vcam_device"] = vcam_device
        result["source_to_vcam_consumer"] = summarize_ms(vcam_latencies_ms)
    return result


def format_report(report: dict[str, Any]) -> str:
    lines = [
        f"AnyCam latency benchmark ({report['width']}x{report['height']}@{report['fps']} "
        f"canvas={report['canvas']} filter={report['filter']})",
        f"  frames: {report['delivered_frames']} ({report['measured_fps']} fps, "
        f"{report['stamped_frames']} stamped)",
        f"  {'stage':28s} {'mean':>7s} {'p50':>7s} {'p95':>7s} {'max':>7s}  (ms)",
    ]
    for label, key in (
        ("source -> preview", "source_to_preview"),
        ("source -> vcam consumer", "source_to_vcam_consumer"),
    ):
        stats = report.get(key)
        if stats:
            lines.append(
                f"  {label:28s} {stats['mean_ms']:7.2f} {stats['p50_ms']:7.2f} "
                f"{stats['p95_ms']:7.2f} {stats['max_ms']:7.2f}  (n={stats['count']})"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="anycam bench",
        description="Measure end-to-end visual-barcode latency through AnyCam.",
    )
    parser.add_argument("--seconds", type=float, default=3.0, help="Benchmark duration in seconds")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--filter", default="", help="Optional filter id (e.g. touchup:night, touchup:smooth)")
    parser.add_argument("--canvas", choices=("cpu", "gpu"), default="cpu")
    parser.add_argument("--vcam", default="", help="Optional v4l2loopback device (e.g. /dev/video10)")
    parser.add_argument("--json", action="store_true", help="Print JSON report")
    args = parser.parse_args(argv)
    report = run_latency_bench(
        seconds=args.seconds,
        width=args.width,
        height=args.height,
        fps=args.fps,
        filter_name=args.filter,
        canvas=args.canvas,
        vcam_device=args.vcam,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_report(report))
    return 0 if report["source_to_preview"]["count"] > 0 else 1
