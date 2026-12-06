"""Face detection for AnyCam's face-tracked effects.

Uses YuNet (OpenCV Zoo, Apache-2.0) via ONNX Runtime. The model is bundled
at ``src/anycam/assets/models/yunet.onnx`` so the feature works offline. Detection is
deliberately decoupled from the GStreamer pipeline: callers feed it frames and
receive normalised bounding boxes, which the GUI can use to position an overlay
or spotlight. This keeps the heavy inference off the 60 fps compositor thread.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np

from . import config

MODEL_ENV = "ANYCAM_FACE_MODEL"
DEFAULT_MODEL = config.assets_dir() / "models" / "yunet.onnx"
_STRIDES = (8, 16, 32)


@dataclass(frozen=True)
class HeadPose:
    """Estimated 3D head orientation in radians from facial landmarks."""

    yaw: float        # -left .. +right
    pitch: float      # -up .. +down
    roll: float       # counter-clockwise .. clockwise


def estimate_head_pose(
    landmarks: tuple[tuple[float, float], ...] | list[tuple[float, float]] | None,
) -> HeadPose:
    """Estimate (yaw, pitch, roll) in radians from YuNet's 5 landmarks.

    Landmarks order: left eye, right eye, nose tip, left mouth, right mouth.
    Uses eye-line angle for roll, nose horizontal asymmetry for yaw, and
    vertical nose-to-mouth proportion for pitch.
    """
    import math

    if not landmarks or len(landmarks) < 5:
        return HeadPose(0.0, 0.0, 0.0)
    (lx, ly), (rx, ry), (nx, ny), (mlx, mly), (mrx, mry) = landmarks[:5]
    dx = rx - lx
    dy = ry - ly
    eye_dist = math.hypot(dx, dy)
    if eye_dist < 1e-6:
        return HeadPose(0.0, 0.0, 0.0)
    roll = math.atan2(dy, dx)
    # Rotate nose and mouth centre into the de-rolled face frame centred between eyes.
    c, s = math.cos(-roll), math.sin(-roll)
    ex, ey = 0.5 * (lx + rx), 0.5 * (ly + ry)
    mx, my = 0.5 * (mlx + mrx), 0.5 * (mly + mry)
    nx_r = ((nx - ex) * c - (ny - ey) * s) / eye_dist
    ny_r = ((nx - ex) * s + (ny - ey) * c) / eye_dist
    my_r = ((mx - ex) * s + (my - ey) * c) / eye_dist
    yaw = max(-0.75, min(0.75, nx_r * 1.45))
    pitch_ratio = ny_r / max(0.35, my_r) if my_r > 1e-4 else 0.52
    pitch = max(-0.55, min(0.55, (pitch_ratio - 0.52) * 1.6))
    return HeadPose(yaw=float(yaw), pitch=float(pitch), roll=float(roll))


def estimate_expression(
    frame_rgb: np.ndarray | None,
    landmarks: tuple[tuple[float, float], ...] | list[tuple[float, float]] | None,
) -> tuple[float, float]:
    """Return ``(mouth_open, smile)`` in 0..1 from face landmarks and optional frame."""
    import math

    if not landmarks or len(landmarks) < 5:
        return 0.0, 0.0
    (lx, ly), (rx, ry), (_nx, _ny), (mlx, mly), (mrx, mry) = landmarks[:5]
    eye_dist = math.hypot(rx - lx, ry - ly)
    mouth_w = math.hypot(mrx - mlx, mry - mly)
    if eye_dist < 1e-6:
        return 0.0, 0.0
    # Smile widens the mouth relative to inter-ocular distance (neutral ~0.72, wide ~1.05).
    smile = max(0.0, min(1.0, (mouth_w / eye_dist - 0.72) / 0.35))
    mouth_open = 0.0
    if frame_rgb is not None and frame_rgb.ndim >= 2 and frame_rgb.size > 0:
        h, w = frame_rgb.shape[:2]
        # Handle both normalised (0..1) and pixel-space landmarks.
        norm = max(lx, rx, mlx, mrx) <= 1.5 and max(ly, ry, mly, mry) <= 1.5
        cx = int(round(0.5 * (mlx + mrx) * (w if norm else 1.0)))
        cy = int(round(0.5 * (mly + mry) * (h if norm else 1.0)))
        span = max(3, int(round(mouth_w * (w if norm else 1.0) * 0.28)))
        x0, x1 = max(0, cx - span), min(w, cx + span)
        y0, y1 = max(0, cy - span), min(h, cy + span)
        if x1 > x0 + 2 and y1 > y0 + 2:
            patch = frame_rgb[y0:y1, x0:x1]
            luma = patch.mean(axis=2) if patch.ndim == 3 else patch.astype(np.float32)
            # An open mouth has a dark interior band compared to surrounding skin/lips.
            edge_luma = float(np.percentile(luma, 80))
            core_luma = float(np.percentile(luma, 15))
            if edge_luma > 25.0:
                contrast = (edge_luma - core_luma) / max(edge_luma, 1.0)
                mouth_open = max(0.0, min(1.0, (contrast - 0.35) / 0.45))
    return float(mouth_open), float(smile)


@dataclass
class Face:
    x: float          # normalised 0..1
    y: float
    w: float
    h: float
    score: float
    # Eye, eye, nose tip, mouth corner, mouth corner, normalised 0..1.  The
    # first eye is the one on the left of the picture.  None if the model gave
    # no landmarks.
    landmarks: tuple[tuple[float, float], ...] | None = None


class FaceDetector:
    MAX_SIDE = 640

    def __init__(self, model_path: str | Path | None = None,
                 input_size: tuple[int, int] | None = None):
        self.input_size = input_size
        self._session = None
        self._model_path = Path(model_path or os.environ.get(MODEL_ENV) or DEFAULT_MODEL)
        if not self._model_path.exists():
            raise FileNotFoundError(f"face model not found: {self._model_path}")
        try:
            import onnxruntime  # noqa: F401, WPS433
        except ImportError as exc:
            raise RuntimeError("onnxruntime is required for face detection") from exc
        from . import inference

        self._session = inference.session(self._model_path)
        inp = self._session.get_inputs()[0]
        self._input_name = inp.name
        self._output_names = [output.name for output in self._session.get_outputs()]
        if self.input_size is None:
            shape = getattr(inp, "shape", None) or ()
            if (len(shape) == 4 and isinstance(shape[2], int) and isinstance(shape[3], int)
                    and shape[2] > 0 and shape[3] > 0):
                self.input_size = (int(shape[3]), int(shape[2]))

    @property
    def available(self) -> bool:
        return self._session is not None

    def detect(self, frame_rgb: np.ndarray, score_threshold: float = 0.6,
               nms_threshold: float = 0.4, top_k: int = 5) -> list[Face]:
        """Detect faces in an RGB frame. Returns normalised boxes.

        YuNet expects a raw BGR image (no mean subtraction or scaling) whose
        dimensions are a multiple of 32.  The bounding-box head predicts
        centre offsets and log-size relative to each feature-map cell, so the
        decoder below follows OpenCV's ``FaceDetectorYN`` exactly.
        """
        if self._session is None or frame_rgb is None or frame_rgb.size == 0:
            return []
        h, w = frame_rgb.shape[:2]
        if h < 2 or w < 2:
            return []
        if self.input_size is not None:
            iw, ih = self.input_size
            resized = _resize(frame_rgb, (iw, ih))
        else:
            # YuNet is fully convolutional: keep the frame's native aspect
            # ratio and only shrink frames larger than MAX_SIDE instead of
            # stretching a 384x216 webcam sample up to 640x640 (4.9x pixels).
            longest = max(w, h)
            if longest > self.MAX_SIDE:
                scale = self.MAX_SIDE / float(longest)
                iw, ih = max(32, int(round(w * scale))), max(32, int(round(h * scale)))
                resized = _resize(frame_rgb, (iw, ih))
            else:
                iw, ih = w, h
                resized = frame_rgb
        rgb = _as_rgb(resized)
        bgr = np.ascontiguousarray(rgb[:, :, ::-1], dtype=np.float32)
        padded = _pad_to_divisor(bgr, 32)
        ph, pw = padded.shape[:2]
        blob = np.transpose(padded, (2, 0, 1))[None, ...]
        try:
            outs = self._session.run(None, {self._input_name: blob})
            faces = _decode(outs, self._output_names, iw, ih, pw, ph, score_threshold)
        except Exception:  # noqa: BLE001 - corrupt/incompatible model must not crash stream
            return []
        return _nms(faces, nms_threshold, top_k)


def _as_rgb(frame: np.ndarray) -> np.ndarray:
    if frame.ndim == 2:
        return np.repeat(frame[:, :, None], 3, axis=2)
    return frame[:, :, :3]


def _resize(img: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    from PIL import Image

    pil = Image.fromarray(np.ascontiguousarray(img))
    pil = pil.resize(size, Image.BILINEAR)
    return np.asarray(pil)


def _pad_to_divisor(img: np.ndarray, divisor: int) -> np.ndarray:
    h, w = img.shape[:2]
    ph = ((h - 1) // divisor + 1) * divisor
    pw = ((w - 1) // divisor + 1) * divisor
    if (ph, pw) == (h, w):
        return img
    padded = np.zeros((ph, pw, img.shape[2]), dtype=img.dtype)
    padded[:h, :w] = img
    return padded


def _output(outs: list[np.ndarray], names: list[str], name: str, fallback: int) -> np.ndarray:
    if name in names:
        return outs[names.index(name)]
    return outs[fallback]


def _decode(outs: list[np.ndarray], names: list[str], width: int, height: int,
            padded_width: int, padded_height: int,
            score_threshold: float) -> list[Face]:
    """Decode YuNet's cls/obj/bbox heads into normalised face boxes."""
    results: list[Face] = []
    for index, stride in enumerate(_STRIDES):
        try:
            cls = _output(outs, names, f"cls_{stride}", index).reshape(-1)
            obj = _output(outs, names, f"obj_{stride}", index + len(_STRIDES)).reshape(-1)
            bbox = _output(outs, names, f"bbox_{stride}", index + 2 * len(_STRIDES)).reshape(-1, 4)
            kps = None
            if f"kps_{stride}" in names:
                kps = outs[names.index(f"kps_{stride}")].reshape(-1, 10)
        except (IndexError, ValueError, TypeError):
            continue
        # The exported model emits probabilities already; OpenCV clamps them
        # and takes the geometric mean instead of adding a sigmoid here.
        cls = np.clip(cls, 0.0, 1.0)
        obj = np.clip(obj, 0.0, 1.0)
        scores = np.sqrt(cls * obj)
        cols = padded_width // stride
        rows = padded_height // stride
        for i in np.flatnonzero(scores >= score_threshold):
            row, col = divmod(int(i), max(1, cols))
            if row >= rows:
                continue
            cell = bbox[i]
            cx = (col + float(cell[0])) * stride
            cy = (row + float(cell[1])) * stride
            bw = float(np.exp(np.clip(float(cell[2]), -20.0, 20.0))) * stride
            bh = float(np.exp(np.clip(float(cell[3]), -20.0, 20.0))) * stride
            if not (math.isfinite(cx) and math.isfinite(cy) and math.isfinite(bw) and math.isfinite(bh)):
                continue
            x = (cx - bw / 2.0) / width
            y = (cy - bh / 2.0) / height
            w = bw / width
            h = bh / height
            x1, y1 = max(0.0, x), max(0.0, y)
            x2, y2 = min(1.0, x + w), min(1.0, y + h)
            if x2 - x1 <= 0.0 or y2 - y1 <= 0.0:
                continue
            landmarks = None
            if kps is not None:
                pts = tuple(
                    (((col + float(kps[i, 2 * j])) * stride) / width,
                     ((row + float(kps[i, 2 * j + 1])) * stride) / height)
                    for j in range(5))
                if all(math.isfinite(px) and math.isfinite(py) for px, py in pts):
                    landmarks = pts
            results.append(Face(x=x1, y=y1, w=x2 - x1, h=y2 - y1,
                                score=float(scores[i]), landmarks=landmarks))
    return results


def _nms(faces: Iterable[Face], iou_threshold: float, top_k: int = 5) -> list[Face]:
    faces = sorted(faces, key=lambda f: f.score, reverse=True)
    kept: list[Face] = []
    for f in faces:
        if all(_iou(f, k) < iou_threshold for k in kept):
            kept.append(f)
            if len(kept) >= top_k:
                break
    return kept


def _iou(a: Face, b: Face) -> float:
    ax1, ay1, ax2, ay2 = a.x, a.y, a.x + a.w, a.y + a.h
    bx1, by1, bx2, by2 = b.x, b.y, b.x + b.w, b.y + b.h
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = a.w * a.h + b.w * b.h - inter
    return inter / union if union > 0 else 0.0


def model_available() -> bool:
    return Path(os.environ.get(MODEL_ENV) or DEFAULT_MODEL).exists()


_SHARED: dict = {}
_SHARED_LOCK = __import__("threading").Lock()


def shared_detector() -> "FaceDetector | None":
    """One detector for every effect (the session is loaded once), or None.

    ``None`` when the model or onnxruntime is missing; callers then skip the
    face-dependent part instead of failing the layer.
    """
    with _SHARED_LOCK:
        if "detector" not in _SHARED:
            try:
                _SHARED["detector"] = FaceDetector()
            except Exception:  # noqa: BLE001 - optional feature
                _SHARED["detector"] = None
        return _SHARED["detector"]


def reset_shared() -> None:
    """Drop the shared detector (the effects device changed)."""
    with _SHARED_LOCK:
        _SHARED.clear()


def _register_reset() -> None:
    from . import inference

    inference.on_change(reset_shared)


_register_reset()
