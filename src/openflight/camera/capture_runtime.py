"""High-speed camera capture runtime for offline shot correlation."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import numbers
import queue
import sys
import threading
import time
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal, Mapping

import numpy as np

from openflight import gate_timing
from openflight.camera import light_judging, swing_exposure as sx
from openflight.camera.auto_exposure import ExposureObservation, measure_exposure
from openflight.camera.light_judging import SENSOR_BLACK_LEVEL_DN, capture_analysis_eligibility
from openflight.camera.optical_quality import controls_match, within_armed_profile
from openflight.camera.triggered_buffer import (
    CameraFrame,
    TriggeredCapture,
    TriggeredFrameBuffer,
    delivery_summary,
    pre_trigger_count_by_exposure,
    timing_summary,
    unpack_r8_frame,
    unpack_yuv420_y_plane,
)
from openflight.capture_trigger import CAPTURE_SOURCES, CaptureRequest
from openflight.gate_timing import GateEvent
from openflight.gpio_factory import ensure_lgpio_pin_factory

logger = logging.getLogger(__name__)

_settings_lock = threading.Lock()


def replace_settings(runtime, **changes) -> None:
    """Replace some of a runtime's settings without losing another thread's replace."""
    with _settings_lock:
        runtime.settings = replace(runtime.settings, **changes)


CameraCaptureStream = Literal["raw", "main-y"]

RASPBERRY_PI_DIST_PACKAGES = Path("/usr/lib/python3/dist-packages")
OV9281_VERTICAL_OFFSET_PATH = Path("/sys/module/ov9282/parameters/strip_y_offset")
SWING_EXPOSURE_EVERY_S = 1.0
# Once locked, the live ball is re-metered only after this long without a shot (owner, 30 Oct).
SWING_EXPOSURE_IDLE_RECHECK_S = 300.0
SWING_EXPOSURE_FRAMES = 3
SWING_EXPOSURE_LOOK_MAX_AGE_S = 5.0
SWING_EXPOSURE_DECISIONS_KEPT = 20
# New controls reach the frames a few frames late; a look sooner than this saw the old ones.
SWING_EXPOSURE_LOOK_SETTLE_S = 0.2
# Each full-resolution clip is about 25 MB in RAM; bounded against false-trigger storms.
MAX_PENDING_SAVES = 3
MAX_REMEMBERED_REJECTIONS = 64
EXPOSURE_SPLIT_DEFINITION = (
    "frames whose SensorTimestamp is at or before the trigger's CLOCK_BOOTTIME time; "
    "libcamera stamps SensorTimestamp on CLOCK_BOOTTIME at the start of the first "
    "row's exposure"
)


def _boottime_ns() -> int | None:
    """CLOCK_BOOTTIME now (libcamera's SensorTimestamp clock), or None where there is none."""
    clock = getattr(time, "CLOCK_BOOTTIME", None)
    if clock is None:
        return None
    try:
        return time.clock_gettime_ns(clock)
    except (AttributeError, OSError):
        return None


def vertical_crop_limits(width: int, height: int) -> dict[str, int] | None:
    """Return safe output-pixel crop limits for a supported sensor mode."""
    if (width, height) == (320, 200):
        # Keep five pixels of margin around the driver's centered +/-75 limit.
        return {"min_px": -70, "max_px": 70, "step_px": 10}
    if (width, height) == (640, 200):
        # The driver's 2:1 strip sampling permits +/-100 output rows.
        return {"min_px": -100, "max_px": 100, "step_px": 10}
    return None


@dataclass(frozen=True)
class CameraCaptureSettings:
    """Camera ring-buffer settings used for offline capture."""

    width: int = 640
    height: int = 400
    fps: float = 300.0
    pre_ms: float = 150.0
    post_ms: float = 50.0
    exposure_us: int = 1000
    gain: float = 4.0
    stream: CameraCaptureStream = "raw"
    rotate_180: bool = False
    mirror_horizontal: bool = False
    roll_correction_deg: float = 0.0
    scaler_crop: tuple[int, int, int, int] | None = None
    gpio_pin: int = 17
    match_tolerance_s: float = 0.75
    auto_exposure: bool = True
    auto_exposure_state_path: Path | None = None
    armed_profile: Mapping | None = None
    diagnostic_capture: bool = False
    setup_ball: Mapping | None = None
    # The confirmed placement box (x0, y0, x1, y1); None uses the fixed centre-lower box.
    hitting_zone: tuple[int, int, int, int] | None = None
    lens: Mapping | None = None
    # Setup light: 1280x800 resting-ball DN above black per us x gain; seeds the swing exposure.
    light_index_dn_per_us_gain: float | None = None
    sensor_limits_path: Path | None = None

    @property
    def enforced_profile(self) -> Mapping | None:
        """The qualified armed ceiling, unless this is a labelled diagnostic capture."""
        return None if self.diagnostic_capture else self.armed_profile

    @property
    def pre_frames(self) -> int:
        """Frames retained before the sound trigger."""
        return math.ceil(self.pre_ms * self.fps / 1000.0)

    @property
    def post_frames(self) -> int:
        """Frames retained after the sound trigger."""
        return math.ceil(self.post_ms * self.fps / 1000.0)


@dataclass(frozen=True)
class _ShotRestingBall:
    """A clip's resting frames and the ball look in force when it was taken."""

    sequence: int
    trigger_timestamp: float
    frames: tuple[CameraFrame, ...]
    look: Mapping | None


@dataclass(frozen=True)
class SavedCameraCapture:
    """A persisted camera capture and its timing metadata."""

    sequence: int
    trigger_timestamp: float
    completed_timestamp: float
    path: Path
    metadata: dict
    error: str | None = None

    @property
    def valid(self) -> bool:
        """Whether the capture was saved successfully."""
        return self.error is None


def parse_scaler_crop(value: str | None) -> tuple[int, int, int, int] | None:
    """Parse a Picamera2 ScalerCrop tuple."""
    if value is None:
        return None
    parts = [part.strip() for part in value.split(",")]
    if len(parts) != 4:
        raise ValueError("ScalerCrop must be X,Y,W,H")
    try:
        x, y, width, height = (int(part) for part in parts)
    except ValueError as exc:
        raise ValueError("ScalerCrop must contain integers") from exc
    if width <= 0 or height <= 0:
        raise ValueError("ScalerCrop width and height must be positive")
    return x, y, width, height


def _nearest_trigger_index(timestamps: list[float], impact: float, tolerance: float) -> int | None:
    candidates = [
        (abs(timestamp - impact), index)
        for index, timestamp in enumerate(timestamps)
        if abs(timestamp - impact) <= tolerance
    ]
    if not candidates:
        return None
    distance, index = min(candidates)
    if sum(math.isclose(delta, distance) for delta, _ in candidates) != 1:
        return None
    return index


def _delivery_note(delivery: Mapping) -> str:
    """The log's word on dropped frames: how many, where, and the callback's longest wait."""
    if not delivery.get("dropped_frames"):
        return ""
    where = ", ".join(
        f"{drop['frames_missing']} at {drop['frames_from_trigger_frame']:+d}"
        for drop in delivery["drops"]
    )
    stall = delivery.get("longest_callback_stall") or {}
    lag = delivery.get("delivery_lag_ms") or {}
    # a stall that began before the clip shows only as lag on its first frames
    return (
        f" ({delivery['dropped_frames']} frame(s) dropped, {where} frames from the trigger;"
        f" longest callback wait {stall.get('ms', 0.0):.0f} ms after frame"
        f" {stall.get('frames_from_trigger_frame', 0):+d}, delivery lag up to"
        f" {lag.get('max', 0.0):.0f} ms)"
    )


def _save_pgm(path: Path, image: np.ndarray) -> None:
    """Save a dependency-free grayscale preview."""
    with path.open("wb") as handle:
        handle.write(f"P5\n{image.shape[1]} {image.shape[0]}\n255\n".encode("ascii"))
        handle.write(image.tobytes())


def ensure_picamera2_import_path() -> bool:
    """Expose Raspberry Pi OS camera packages when running inside uv's venv."""
    path = str(RASPBERRY_PI_DIST_PACKAGES)
    if path in sys.path:
        return True
    if not RASPBERRY_PI_DIST_PACKAGES.exists():
        return False
    sys.path.append(path)
    return True


def resolved_camera_config(camera) -> dict | None:
    """What libcamera actually configured, as JSON-safe values; None if it cannot report."""
    try:
        config = camera.camera_configuration() or {}
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    try:
        out: dict = {}
        for stream in ("main", "raw"):
            block = config.get(stream) or {}
            out[stream] = {
                "size": _json_safe(block.get("size")) or [],
                "format": _json_safe(block.get("format")),
            }
        sensor = config.get("sensor") or {}
        out["sensor"] = {
            "output_size": _json_safe(sensor.get("output_size")) or [],
            "bit_depth": _json_safe(sensor.get("bit_depth")),
        }
        controls = config.get("controls") or {}
        out["controls"] = {
            key: _json_safe(value)
            for key, value in controls.items()
            if key in ("ExposureTime", "AnalogueGain", "FrameDurationLimits", "ScalerCrop")
        }
        return out
    except Exception:  # pylint: disable=broad-exception-caught
        return None


def _json_safe(value):
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, numbers.Integral):
        return int(value)
    if isinstance(value, numbers.Real):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_safe(item) for item in value]
    if all(hasattr(value, key) for key in ("x", "y", "width", "height")):
        return [_json_safe(getattr(value, key)) for key in ("x", "y", "width", "height")]
    if all(hasattr(value, key) for key in ("width", "height")):
        return [_json_safe(value.width), _json_safe(value.height)]
    return None


def camera_properties(camera) -> dict | None:
    """Return the camera properties reported for this configured startup."""
    names = (
        "Model",
        "PixelArraySize",
        "PixelArrayActiveAreas",
        "ScalerCropMaximum",
        "UnitCellSize",
    )
    try:
        properties = camera.camera_properties
        if callable(properties):
            properties = properties()
        return {name: _json_safe(properties.get(name)) for name in names}
    except Exception:  # pylint: disable=broad-exception-caught
        return None


def read_sensor_limits(camera) -> sx.SensorLimits | None:
    """The exposure and gain limits the configured camera reports for its mode."""
    try:
        controls = camera.camera_controls
        if callable(controls):
            controls = controls()
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    return sx.sensor_limits_from_controls(controls)


def _metadata_crop(value) -> tuple[int, int, int, int] | None:
    if value is None:
        return None
    if all(hasattr(value, key) for key in ("x", "y", "width", "height")):
        values = (value.x, value.y, value.width, value.height)
    else:
        try:
            values = tuple(value)
        except Exception:  # pylint: disable=broad-exception-caught
            return None
    if len(values) != 4:
        return None
    parsed = tuple(_exact_int(item) for item in values)
    if any(item is None for item in parsed) or parsed[2] <= 0 or parsed[3] <= 0:
        return None
    return parsed


def _metadata_int(value) -> int | None:
    parsed = _exact_int(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed


def _exact_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(numeric) or not numeric.is_integer():
        return None
    return int(numeric)


def _capture_mode_metadata(frames) -> dict:
    contexts: list[dict] = []
    context_by_id: dict[str, int] = {}
    context_indices: list[int | None] = []
    for frame in frames:
        if frame.capture_mode is None:
            context_indices.append(None)
            continue
        serialized = json.dumps(frame.capture_mode, sort_keys=True, separators=(",", ":"))
        context_id = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        if context_id not in context_by_id:
            context_by_id[context_id] = len(contexts)
            contexts.append({"id": context_id, "startup": deepcopy(frame.capture_mode)})
        context_indices.append(context_by_id[context_id])

    if not contexts:
        context_status = "unavailable"
    elif len(contexts) == 1 and all(index == 0 for index in context_indices):
        context_status = "uniform"
    else:
        context_status = "mixed_or_incomplete"
    return {
        "version": 1,
        "binding": "unverified",
        "context_status": context_status,
        "contexts": contexts,
        "frames": {
            "context_index": context_indices,
            "scaler_crop": [
                list(frame.scaler_crop) if frame.scaler_crop else None for frame in frames
            ],
            "frame_duration_us": [frame.frame_duration_us for frame in frames],
            "saved_width": [int(frame.image.shape[1]) for frame in frames],
            "saved_height": [int(frame.image.shape[0]) for frame in frames],
        },
        "unresolved": {
            "native_sampling": True,
            "optical_unit": True,
            "lens": True,
            "focus": True,
            "raw_scaler_crop_mapping": True,
        },
    }


class CameraCaptureRuntime:
    """Maintain a high-speed camera ring and save clips on sound-trigger edges."""

    def __init__(
        self,
        *,
        output_dir: str | Path,
        settings: CameraCaptureSettings | None = None,
        button_factory: Callable | None = None,
        use_gpio_trigger: bool = True,
        vertical_offset_path: str | Path = OV9281_VERTICAL_OFFSET_PATH,
        trigger_evidence_provider: Callable[[float], dict] | None = None,
        on_trigger_rejected: Callable[[dict], None] | None = None,
    ):
        self.output_dir = Path(output_dir).expanduser()
        self.settings = settings or CameraCaptureSettings()
        self._button_factory = button_factory
        self._use_gpio_trigger = use_gpio_trigger
        self._vertical_offset_path = Path(vertical_offset_path)
        self._trigger_evidence_provider = trigger_evidence_provider
        self._on_trigger_rejected = on_trigger_rejected
        self._trigger_rejections: deque[dict] = deque(maxlen=MAX_REMEMBERED_REJECTIONS)
        self._auto_exposure_state_path = (
            Path(self.settings.auto_exposure_state_path).expanduser()
            if self.settings.auto_exposure_state_path is not None
            else None
        )
        self._last_persisted_controls: tuple[int, float] | None = None
        self._remembered_light_index: float | None = None
        self._restore_auto_exposure_controls()
        self._camera = None
        self._resolved_config: dict | None = None
        self._startup_capture_mode: dict | None = None
        self._button = None
        self._previous_gate_callback_mono_ns: int | None = None
        self._ring = TriggeredFrameBuffer(self.settings.pre_frames, self.settings.post_frames)
        self._running = False
        self._sequence = 0
        self._worker: threading.Thread | None = None
        self._ready: queue.Queue[TriggeredCapture | None] = queue.Queue()
        self._captures: list[SavedCameraCapture] = []
        self._condition = threading.Condition()
        self._trigger_epochs: queue.Queue[float] = queue.Queue()
        self._trigger_auto_exposure: queue.Queue[dict] = queue.Queue()
        self._trigger_evidence: queue.Queue[dict | None] = queue.Queue()
        self._trigger_clocks: queue.Queue[dict] = queue.Queue()
        self._camera_control_lock = threading.Lock()
        self._controls_purpose = "capture"
        self._trigger_exposure_lock = threading.Lock()
        # Serializes whole triggers so their records queue in ring order.
        self._trigger_order_lock = threading.Lock()
        self._reconfigure_lock = threading.Lock()
        self._sensor_limits: sx.SensorLimits | None = None
        self._swing_policy: sx.SwingExposurePolicy | None = None
        self._ball_locator: Callable[[], Mapping | None] | None = None
        self._swing_decisions: deque[dict] = deque(maxlen=SWING_EXPOSURE_DECISIONS_KEPT)
        self._swing_thread: threading.Thread | None = None
        self._last_look_box: tuple | None = None
        self._last_look_box_at: float | None = None
        self._auto_exposure_stop = threading.Event()
        self._auto_exposure_lock = threading.Lock()
        self._auto_exposure_decision = sx.unavailable_decision(
            sx.Setting(self.settings.exposure_us, self.settings.gain),
            "Waiting for the camera's exposure limits",
        )
        self._auto_exposure_last_check_epoch: float | None = None
        self._auto_exposure_last_adjustment_epoch: float | None = None
        self._auto_exposure_capture_deferred = False
        self._metering_state: Literal["searching", "locked"] = "searching"
        self._metering_trigger: str | None = None
        self._last_metering_mono: float | None = None
        self._changed_since_lock = False
        self._search_generation = 0
        self._resting_balls: dict[int, _ShotRestingBall] = {}
        self._after_shot: _ShotRestingBall | None = None
        # Read without a lock by the ready light.
        self._last_frame_ns: int | None = None
        self._clip_started_at: float | None = None
        self._saving_since: float | None = None
        self._last_clip_s: float | None = None

    def start(self) -> None:
        """Start the camera and, optionally, the GPIO edge listener."""
        if self._running:
            return
        ensure_picamera2_import_path()
        try:
            from picamera2 import Picamera2  # pylint: disable=import-error,import-outside-toplevel
        except ImportError as exc:
            raise RuntimeError("picamera2 is required for --camera-capture") from exc

        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._camera = Picamera2()
        frame_duration_us = round(1_000_000 / self.settings.fps)
        config = self._camera.create_video_configuration(
            main={"size": (self.settings.width, self.settings.height), "format": "YUV420"},
            raw={"size": (self.settings.width, self.settings.height), "format": "R8"},
            controls={
                "AeEnable": False,
                "ExposureTime": self.settings.exposure_us,
                "AnalogueGain": self.settings.gain,
                "FrameDurationLimits": (frame_duration_us, frame_duration_us),
            },
            # Measured host/GIL stalls exhausted 8 buffers at both kiosk capture rates.
            buffer_count=16 if self.settings.fps <= 120.0 else 32,
            display=None,
            encode=None,
        )
        self._camera.configure(config)
        if self.settings.scaler_crop is not None:
            self._camera.set_controls({"ScalerCrop": self.settings.scaler_crop})
        self._resolved_config = resolved_camera_config(self._camera)
        # per-mode limits, read after configure, never assumed
        self.configure_swing_exposure(read_sensor_limits(self._camera))
        self._startup_capture_mode = self._capture_mode_startup_snapshot()
        self._camera.post_callback = self._on_frame
        self._running = True
        self._worker = threading.Thread(
            target=self._save_loop,
            name="camera-capture-save",
            daemon=True,
        )
        self._worker.start()
        try:
            seeded = None
            if self.settings.auto_exposure:
                # picamera2 sends controls set before start() with the first request,
                # so no frame is taken at the startup controls.
                seeded = self._seed_swing_exposure()
            self._camera.start()
            self._wait_for_prebuffer()
            if self.settings.auto_exposure:
                self._start_auto_exposure(seeded=seeded)
            if self._use_gpio_trigger:
                self._start_gpio_trigger()
        except Exception:
            self.stop()
            raise
        logger.info(
            "[CAMERA] Capture armed at %dx%d %.1ffps (%s, %d pre/%d post)",
            self.settings.width,
            self.settings.height,
            self.settings.fps,
            self.settings.stream,
            self.settings.pre_frames,
            self.settings.post_frames,
        )

    def stop(self) -> None:
        """Stop camera capture and release hardware resources."""
        self._running = False
        self._auto_exposure_stop.set()
        swing_thread, self._swing_thread = self._swing_thread, None
        if swing_thread is not None and swing_thread is not threading.current_thread():
            swing_thread.join(timeout=2.0)
        if self._button is not None:
            self._button.close()
            self._button = None
        if self._camera is not None:
            try:
                self._camera.stop()
                self._camera.close()
            finally:
                self._camera = None
        self._ready.put(None)
        if self._worker is not None:
            self._worker.join(timeout=3.0)
            if not self._worker.is_alive():
                self._worker = None

    def capture_preview_jpeg(self, quality: int = 80, max_width: int | None = None) -> bytes | None:
        """Encode the latest rolling-buffer frame as a preview JPEG.

        Reusing the compact raw frame avoids a second capture request and
        remains reliable in high-FPS modes where the processed YUV companion
        stream may not produce usable pixels.
        """
        if not self._running or self._camera is None:
            return None
        try:
            import cv2  # pylint: disable=import-error,import-outside-toplevel

            frame = self._ring.latest_frame
            if frame is None:
                return None
            image = np.ascontiguousarray(frame.image)
            if abs(self.settings.roll_correction_deg) > 1e-6:
                height, width = image.shape
                transform = cv2.getRotationMatrix2D(
                    (width / 2.0, height / 2.0),
                    -self.settings.roll_correction_deg,
                    1.0,
                )
                image = cv2.warpAffine(
                    image,
                    transform,
                    (width, height),
                    flags=cv2.INTER_LINEAR,
                    borderMode=cv2.BORDER_CONSTANT,
                    borderValue=0,
                )
            if max_width is not None and image.shape[1] > max_width:
                scale = max_width / image.shape[1]
                image = cv2.resize(
                    image,
                    (max_width, max(1, round(image.shape[0] * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            ok, encoded = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
            return encoded.tobytes() if ok else None
        except Exception:  # pylint: disable=broad-exception-caught
            logger.warning("[CAMERA] Preview capture failed", exc_info=True)
            return None

    def exposure_quality(self) -> dict:
        """Rate exposure in the center-lower hitting zone of the latest frame."""
        frame = self._ring.latest_frame
        image = frame.image if frame is not None else np.asarray([])
        return measure_exposure(image, zone_box=self.settings.hitting_zone).to_dict()

    @property
    def camera_analysis_eligible(self) -> bool:
        """Whether current lighting permits camera-derived shot metrics."""
        if not self.settings.auto_exposure:
            return self._manual_exposure_observation().acceptable
        with self._auto_exposure_lock:
            return self._auto_exposure_decision.analysis_eligible

    def auto_exposure_status(self) -> dict:
        """Return controller state for diagnostics and the operator UI."""
        return self._auto_exposure_payload(self._auto_exposure_snapshot())

    def _auto_exposure_snapshot(self, *, history: bool = True) -> dict:
        """The controls and controller state in force now; cheap enough for the frame lock."""
        settings = self.settings
        with self._auto_exposure_lock:
            decision = self._auto_exposure_decision
            payload = decision.to_dict()
            payload.update(
                {
                    "enabled": settings.auto_exposure,
                    "capture_deferred": self._auto_exposure_capture_deferred,
                    "metering_state": self._metering_state,
                    "metering_trigger": self._metering_trigger,
                    "last_check_timestamp": self._auto_exposure_last_check_epoch,
                    "last_adjustment_timestamp": self._auto_exposure_last_adjustment_epoch,
                    "sensor_limits": (
                        self._sensor_limits.to_dict() if self._sensor_limits else None
                    ),
                    "blur_ceiling_us": (
                        self._swing_policy.envelope.blur_ceiling_us if self._swing_policy else None
                    ),
                    "recent_decisions": list(self._swing_decisions) if history else None,
                    # the ball's verdict labels the clip, never withholds it
                    "analysis_eligibility": {
                        "rule": "resting_ball",
                        "eligible": decision.analysis_eligible,
                        "reason": (
                            None
                            if decision.analysis_eligible
                            else decision.frame_label or decision.message
                        ),
                    },
                }
            )
        return {
            "payload": payload,
            "settings": settings,
            "controls_purpose": self._controls_purpose,
            "frame": None if settings.auto_exposure else self._ring.latest_frame,
        }

    @staticmethod
    def _auto_exposure_payload(snapshot: Mapping) -> dict:
        payload = dict(snapshot["payload"])
        settings = snapshot["settings"]
        if not settings.auto_exposure:
            frame = snapshot["frame"]
            observation = measure_exposure(
                frame.image if frame is not None else np.asarray([]),
                zone_box=settings.hitting_zone,
            )
            # held controls: the zone (or the setup's ball) judges, not the policy
            for key in (
                "analysis_eligibility",
                "frame_label",
                "reason",
                "target",
                "reading",
                "metering_state",
                "metering_trigger",
            ):
                payload.pop(key, None)
            payload.update(
                {
                    "status": "manual",
                    "analysis_eligible": observation.acceptable,
                    "message": observation.message,
                    "observation": observation.to_dict(),
                }
            )
        payload["exposure_us"] = settings.exposure_us
        payload["gain"] = settings.gain
        payload["controls_purpose"] = snapshot["controls_purpose"]
        payload["armed_profile"] = dict(settings.armed_profile) if settings.armed_profile else None
        payload["diagnostic_capture"] = settings.diagnostic_capture
        return payload

    def _manual_exposure_observation(self) -> ExposureObservation:
        frame = self._ring.latest_frame
        return measure_exposure(
            frame.image if frame is not None else np.asarray([]),
            zone_box=self.settings.hitting_zone,
        )

    def update_image_controls(
        self, *, exposure_us: int, gain: float, purpose: str = "capture"
    ) -> dict:
        """Apply exposure and gain without stopping the rolling buffer."""
        exposure_us = int(exposure_us)
        gain = float(gain)
        if purpose not in {"capture", "still_photo"}:
            raise ValueError("camera control purpose must be 'capture' or 'still_photo'")
        frame_period_us = round(1_000_000 / self.settings.fps)
        if exposure_us <= 0:
            raise ValueError("camera exposure must be positive")
        if exposure_us >= frame_period_us:
            raise ValueError(
                f"camera exposure must be shorter than the {frame_period_us}us frame period"
            )
        if gain <= 0:
            raise ValueError("camera gain must be positive")
        profile = self.settings.enforced_profile
        if purpose == "capture" and not within_armed_profile(profile, exposure_us, gain):
            raise ValueError(
                f"{exposure_us}us x {gain:g} exceeds the armed profile ceiling "
                f"{profile['exposure_ceiling_us']}us x {profile['gain_ceiling']:g}"
            )
        if not self._running or self._camera is None:
            raise RuntimeError("camera capture is not running")

        with self._camera_control_lock:
            self._camera.set_controls(
                {
                    "ExposureTime": exposure_us,
                    "AnalogueGain": gain,
                }
            )
            self._controls_purpose = purpose
        replace_settings(self, exposure_us=exposure_us, gain=gain)
        logger.info(
            "[CAMERA] Live controls updated: exposure=%dus gain=%.2f",
            exposure_us,
            gain,
        )
        return {"exposure_us": exposure_us, "gain": gain}

    def recent_frames(self, count: int, *, timeout_s: float = 2.0) -> list:
        """The next ``count`` distinct frames the rolling buffer receives."""
        frames: list = []
        seen: set[int] = set()
        deadline = time.monotonic() + timeout_s
        while len(frames) < count and time.monotonic() < deadline:
            frame = self._ring.latest_frame
            if frame is not None and frame.sensor_timestamp_ns not in seen:
                seen.add(frame.sensor_timestamp_ns)
                frames.append(frame)
            else:
                time.sleep(0.002)
        return frames

    def vertical_crop_status(self) -> dict:
        """Describe the live sensor-window adjustment available to the UI."""
        limits = vertical_crop_limits(self.settings.width, self.settings.height)
        adjustable = limits is not None and self._vertical_offset_path.exists()
        offset = 0
        if adjustable:
            try:
                offset = int(self._vertical_offset_path.read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                logger.warning("[CAMERA] Could not read vertical crop parameter", exc_info=True)
                adjustable = False
        payload = {
            "raw_crop_adjustable": adjustable,
            "vertical_offset_px": offset,
        }
        if limits is not None:
            payload.update(
                {
                    "vertical_offset_min_px": limits["min_px"],
                    "vertical_offset_max_px": limits["max_px"],
                    "vertical_offset_step_px": limits["step_px"],
                }
            )
        return payload

    def _driver_offset_readback(self) -> dict:
        try:
            raw_value = self._vertical_offset_path.read_text(encoding="ascii").strip()
        except OSError:
            return {"value_px": None, "scope": "startup", "status": "unavailable"}
        try:
            value = int(raw_value)
        except ValueError:
            return {"value_px": None, "scope": "startup", "status": "malformed"}
        return {"value_px": value, "scope": "startup", "status": "observed"}

    def _capture_mode_startup_snapshot(self) -> dict:
        """Freeze mode evidence that must not be replaced by a later restart."""
        settings = self.settings
        return {
            "settings": {
                "width": settings.width,
                "height": settings.height,
                "fps": settings.fps,
                "pre_ms": settings.pre_ms,
                "post_ms": settings.post_ms,
                "exposure_us": settings.exposure_us,
                "gain": settings.gain,
                "frame_duration_us": round(1_000_000 / settings.fps),
                "stream": settings.stream,
                "rotate_180": settings.rotate_180,
                "mirror_horizontal": settings.mirror_horizontal,
                "roll_correction_deg": settings.roll_correction_deg,
                "scaler_crop": list(settings.scaler_crop) if settings.scaler_crop else None,
                "auto_exposure": settings.auto_exposure,
            },
            "resolved_config": deepcopy(self._resolved_config),
            "camera_properties": camera_properties(self._camera),
            "driver": {
                "strip_y_offset": {
                    **self._driver_offset_readback(),
                    "meaning": "configured_module_parameter_not_effective_sensor_offset",
                }
            },
        }

    def update_vertical_crop(self, offset_px: int) -> dict:
        """Move the hardware sensor window and restart the rolling capture."""
        limits = vertical_crop_limits(self.settings.width, self.settings.height)
        if limits is None:
            raise ValueError(
                f"vertical crop is unavailable for {self.settings.width}x{self.settings.height}"
            )
        offset_px = int(offset_px)
        if not limits["min_px"] <= offset_px <= limits["max_px"]:
            raise ValueError(
                f"vertical crop must be between {limits['min_px']} and {limits['max_px']} pixels"
            )
        if offset_px % limits["step_px"]:
            raise ValueError(f"vertical crop must use {limits['step_px']}-pixel steps")
        if not self._running:
            raise RuntimeError("camera capture is not running")

        with self._reconfigure_lock:
            status = self.vertical_crop_status()
            if not status["raw_crop_adjustable"]:
                raise RuntimeError(
                    "OV9281 vertical crop is unavailable; install the OpenFlight driver "
                    "and make strip_y_offset writable"
                )
            previous = int(status["vertical_offset_px"])
            if offset_px == previous:
                return status

            self.stop()
            try:
                self._vertical_offset_path.write_text(f"{offset_px}\n", encoding="ascii")
            except OSError as exc:
                self._reset_capture_state()
                self.start()
                raise RuntimeError(f"could not update OV9281 vertical crop: {exc}") from exc

            self._reset_capture_state()
            try:
                self.start()
            except Exception:
                logger.exception("[CAMERA] Crop restart failed; restoring %+d px", previous)
                self._vertical_offset_path.write_text(f"{previous}\n", encoding="ascii")
                self._reset_capture_state()
                self.start()
                raise
            logger.info("[CAMERA] Sensor view moved to %+d output pixels", offset_px)
            return self.vertical_crop_status()

    def _reset_capture_state(self) -> None:
        """Prepare one runtime instance to start again after a controlled stop."""
        self._ring = TriggeredFrameBuffer(self.settings.pre_frames, self.settings.post_frames)
        self._ready = queue.Queue()
        self._trigger_epochs = queue.Queue()
        self._trigger_auto_exposure = queue.Queue()
        self._trigger_evidence = queue.Queue()
        self._trigger_clocks = queue.Queue()
        self._reset_metering()
        if self._swing_policy is not None:
            self._swing_policy.reset()

    def status(self) -> dict:
        """Return lightweight state for the operator UI."""
        buffered_frames = self._ring.buffered_frames
        latest = self._ring.latest_frame
        latest_frame_age_s = (
            max(0.0, (time.monotonic_ns() - latest.host_timestamp_ns) / 1_000_000_000)
            if latest is not None
            else None
        )
        return {
            "running": self._running,
            "armed": self._running and buffered_frames >= self.settings.pre_frames,
            "buffered_frames": buffered_frames,
            "required_pre_frames": self.settings.pre_frames,
            "latest_frame_age_s": latest_frame_age_s,
            "auto_exposure": self.auto_exposure_status(),
        }

    def ready_snapshot(self) -> dict:
        """What the ready light needs; never takes the frame lock or the ring's lock."""
        collecting, awaiting, buffered = self._ring.state_nowait()
        last_frame_ns = self._last_frame_ns
        resolved = ((self._startup_capture_mode or {}).get("resolved_config") or {}).get("raw")
        return {
            "running": self._running,
            "latest_frame_age_s": (
                max(0.0, (time.monotonic_ns() - last_frame_ns) / 1e9)
                if last_frame_ns is not None
                else None
            ),
            "requested_size": [self.settings.width, self.settings.height],
            "resolved_size": (resolved or {}).get("size"),
            "auto_exposure": self._auto_exposure_decision.to_dict(),
            "controls_purpose": self._controls_purpose,
            "collecting_tail": collecting,
            "awaiting_handoff": awaiting,
            "saving": self._saving_since is not None,
            "pending_saves": self._ready.qsize(),
            "saved_captures": len(self._captures),
            "clip_started_at": self._clip_started_at,
            "typical_clip_s": self._last_clip_s,
            "buffered_frames": buffered,
            "required_pre_frames": self.settings.pre_frames,
            "fps": self.settings.fps,
        }

    def _reject_trigger(self, trigger_epoch: float, reason: str, detail: str | None) -> bool:
        rejection = {
            "trigger_timestamp": trigger_epoch,
            "reason": reason,
            "detail": detail,
            "pending_saves": self._ready.qsize(),
        }
        logger.warning("[CAMERA] Trigger refused (%s): %s", reason, detail)
        with self._condition:
            self._trigger_rejections.append(rejection)
        if self._on_trigger_rejected is not None:
            try:
                self._on_trigger_rejected(dict(rejection))
            except Exception:  # pylint: disable=broad-exception-caught
                logger.warning("[CAMERA] Trigger rejection observer failed", exc_info=True)
        return False

    def trigger_rejection_for_shot(self, impact_timestamp: float | None) -> dict | None:
        """Consume the refused trigger nearest an OPS shot, if one explains a missing clip."""
        if impact_timestamp is None:
            return None
        tolerance = self.settings.match_tolerance_s
        with self._condition:
            nearby = [
                item
                for item in self._trigger_rejections
                if abs(item["trigger_timestamp"] - impact_timestamp) <= tolerance
            ]
            if not nearby:
                return None
            chosen = min(nearby, key=lambda item: abs(item["trigger_timestamp"] - impact_timestamp))
            self._trigger_rejections.remove(chosen)
            return dict(chosen)

    def notify_gate_event(self, event: GateEvent) -> bool:
        """Freeze on the shared GATE, retaining its original observation."""
        return self.notify_trigger(event.observation.observer_wall_s, gate_event=event)

    def notify_capture_request(self, request: CaptureRequest) -> bool:
        """Retain one routed event without interpreting a radar trigger as sound."""
        return self.notify_trigger(request.observer_wall_s, capture_request=request)

    def notify_trigger(
        self,
        timestamp: float | None = None,
        *,
        gate_event: GateEvent | None = None,
        capture_request: CaptureRequest | None = None,
    ) -> bool:
        """Freeze on the existing sound path or an explicitly routed capture request."""
        if capture_request is not None:
            if not isinstance(capture_request, CaptureRequest):
                raise TypeError("capture notification requires a CaptureRequest")
            if gate_event is not None or capture_request.source not in CAPTURE_SOURCES:
                raise ValueError("capture request must name one rising trigger source")
            if capture_request.kernel_mono_interval_ns is None:
                raise ValueError("routed capture request needs an observed kernel interval")
        # Timed first: gathering evidence under the frame lock delayed the stamp 14-31 ms.
        trigger_host_ns = time.monotonic_ns()
        trigger_boottime_ns = _boottime_ns()
        clock_read_end_ns = time.monotonic_ns()
        if capture_request is not None and capture_request.received_mono_ns > trigger_host_ns:
            raise ValueError("capture request receipt is after the camera callback clock")
        clocks = {
            "trigger_source": capture_request.source
            if capture_request is not None
            else "sound_gate",
            "host_monotonic_ns": trigger_host_ns,
            "boottime_ns": trigger_boottime_ns,
            "boottime_minus_monotonic_bounds_ns": (
                [trigger_boottime_ns - clock_read_end_ns, trigger_boottime_ns - trigger_host_ns]
                if trigger_boottime_ns is not None
                else None
            ),
        }
        event_sensor_interval = None
        interval = None
        if gate_event is not None:
            interval = gate_event.kernel_mono_interval_ns
            clocks["gate_event"] = gate_event.to_dict()
            clocks["gate_to_camera_callback_ns"] = (
                [trigger_host_ns - interval[1], trigger_host_ns - interval[0]]
                if interval is not None
                else None
            )
        elif capture_request is not None:
            interval = capture_request.kernel_mono_interval_ns
            clocks["capture_request"] = capture_request.to_dict()
            clocks["capture_to_camera_callback_ns"] = [
                trigger_host_ns - interval[1],
                trigger_host_ns - interval[0],
            ]
        if interval is not None and trigger_boottime_ns is not None:
            low, high = clocks["boottime_minus_monotonic_bounds_ns"]
            event_sensor_interval = [interval[0] + low, interval[1] + high]
        if gate_event is not None:
            clocks["gate_boottime_interval_ns"] = event_sensor_interval
        if capture_request is not None:
            clocks["capture_event_boottime_interval_ns"] = event_sensor_interval
            if capture_request.source == "sound_gate":
                clocks["gate_boottime_interval_ns"] = event_sensor_interval
        tail_sensor_ns = event_sensor_interval[1] if event_sensor_interval is not None else None
        trigger_epoch = time.time() if timestamp is None else float(timestamp)
        if not self._running:
            return self._reject_trigger(trigger_epoch, "camera_stopped", "capture is not running")
        if self._ready.qsize() >= MAX_PENDING_SAVES:
            return self._reject_trigger(
                trigger_epoch,
                "save_backlog_full",
                f"{self._ready.qsize()} completed clips are still waiting for the disk",
            )
        with self._trigger_order_lock:
            # Frame delivery needs this lock: hold it only for the freeze and a controls snapshot.
            with self._trigger_exposure_lock:
                accepted = (
                    self._ring.trigger(trigger_host_ns, sensor_timestamp_ns=tail_sensor_ns)
                    if tail_sensor_ns is not None
                    else self._ring.trigger(trigger_host_ns)
                )
                exposure = self._auto_exposure_snapshot(history=False) if accepted else None
            if not accepted:
                busy = getattr(self._ring, "busy_reason", lambda: None)()
                return self._reject_trigger(trigger_epoch, "ring_busy", busy)
            self._clip_started_at = trigger_epoch
            evidence = self._gather_trigger_evidence(trigger_epoch)
            auto_exposure = self._auto_exposure_payload(exposure)
            # One trigger at a time: the save loop pairs each capture with its own records.
            self._trigger_epochs.put(trigger_epoch)
            self._trigger_auto_exposure.put(auto_exposure)
            self._trigger_evidence.put(evidence)
            self._trigger_clocks.put(clocks)
            return True

    def _gather_trigger_evidence(self, trigger_epoch: float) -> dict | None:
        """The setup evidence frozen for one accepted trigger, gathered outside the frame lock."""
        if self._trigger_evidence_provider is None:
            return None
        try:
            return deepcopy(self._trigger_evidence_provider(trigger_epoch))
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("[CAMERA] Trigger evidence provider failed", exc_info=True)
            return {
                "schema_version": 1,
                "ready": False,
                "blockers": [{"id": "provider", "reason": f"{type(exc).__name__}: {exc}"}],
            }

    def capture_for_shot(
        self,
        impact_timestamp: float | None,
        *,
        timeout_s: float = 1.0,
    ) -> SavedCameraCapture | None:
        """Consume the saved capture nearest the OPS impact/trigger timestamp.

        A claimed clip is a real shot: its resting ball is metered for the next one.
        """
        capture = self._claim_capture(impact_timestamp, timeout_s)
        if capture is not None:
            self._queue_after_shot_metering(capture)
        return capture

    def detach_control_capture(self, path: Path) -> bool:
        """Remove a retained no-shot control from matching without shot metering."""
        with self._condition:
            for index, capture in enumerate(self._captures):
                if capture.path.resolve() == path.resolve():
                    self._captures.pop(index)
                    self._resting_balls.pop(capture.sequence, None)
                    return True
        return False

    def _claim_capture(
        self, impact_timestamp: float | None, timeout_s: float
    ) -> SavedCameraCapture | None:
        deadline = time.monotonic() + timeout_s
        with self._condition:
            while True:
                if impact_timestamp is None and self._captures:
                    return self._captures.pop(0)

                if impact_timestamp is not None:
                    cutoff = impact_timestamp - self.settings.match_tolerance_s
                    while self._captures and self._captures[0].trigger_timestamp < cutoff:
                        stale = self._captures.pop(0)
                        self._resting_balls.pop(stale.sequence, None)
                        logger.warning(
                            "[CAMERA] Discarding unmatched capture #%d (edge %.3f, shot %.3f)",
                            stale.sequence,
                            stale.trigger_timestamp,
                            impact_timestamp,
                        )
                    index = _nearest_trigger_index(
                        [capture.trigger_timestamp for capture in self._captures],
                        impact_timestamp,
                        self.settings.match_tolerance_s,
                    )
                    if index is not None:
                        return self._captures.pop(index)

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(timeout=remaining)

    def _judged_on_setup_ball(self, auto_exposure: dict, images: np.ndarray) -> dict:
        """A manual clip's analysis eligibility, judged on the setup's ball when there is one."""
        ball = self.settings.setup_ball
        if ball is None or self.settings.auto_exposure:
            return auto_exposure
        observation = auto_exposure.get("observation")
        zone_rule = {
            "analysis_eligible": auto_exposure.get("analysis_eligible"),
            "status": observation.get("status") if isinstance(observation, Mapping) else None,
            "zone_source": (
                observation.get("zone_source") if isinstance(observation, Mapping) else None
            ),
        }
        try:
            judged = capture_analysis_eligibility(
                images, SENSOR_BLACK_LEVEL_DN, dict(ball), zone_box=self.settings.hitting_zone
            )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("[CAMERA] Setup-ball light judgement failed", exc_info=True)
            judged = {
                "rule": "setup_ball",
                "eligible": False,
                "reason": f"setup-ball judgement failed: {type(exc).__name__}: {exc}",
                "setup_ball": dict(ball),
            }
        return {
            **auto_exposure,
            "analysis_eligible": judged["eligible"],
            "analysis_eligibility": {**judged, "zone_rule": zone_rule},
        }

    def _start_gpio_trigger(self) -> None:
        gate_timing.warm_edge_reading_cache()
        self._previous_gate_callback_mono_ns = None
        button_factory = self._button_factory
        if button_factory is None:
            ensure_lgpio_pin_factory()
            from gpiozero import Button  # pylint: disable=import-error,import-outside-toplevel

            button_factory = Button
        self._button = button_factory(
            self.settings.gpio_pin,
            pull_up=False,
            bounce_time=None,
        )
        self._button.when_pressed = self._notify_gpio_trigger

    def _notify_gpio_trigger(self) -> bool:
        event = GateEvent.observe(
            lambda: gate_timing.read_edge_tick(self._button),
            time.time(),
            previous_callback_mono_ns=self._previous_gate_callback_mono_ns,
        )
        self._previous_gate_callback_mono_ns = event.observation.mono_after_ns
        return self.notify_gate_event(event)

    def _wait_for_prebuffer(self) -> None:
        deadline = time.monotonic() + 5.0
        while self._ring.buffered_frames < self.settings.pre_frames and time.monotonic() < deadline:
            time.sleep(0.01)
        if self._ring.buffered_frames < self.settings.pre_frames:
            raise RuntimeError(
                "camera produced only "
                f"{self._ring.buffered_frames}/{self.settings.pre_frames} pre-trigger frames"
            )

    def _refill_locked_exposure_prebuffer(self) -> None:
        """Discard frames taken before the seed and refill the ring at the seeded controls."""
        self._ring = TriggeredFrameBuffer(
            self.settings.pre_frames,
            self.settings.post_frames,
        )
        self._wait_for_prebuffer()

    def configure_swing_exposure(self, limits: sx.SensorLimits | None) -> None:
        """Build the swing exposure policy from the camera's limits; none runs without them."""
        self._sensor_limits = limits
        if limits is None:
            self._swing_policy = None
            logger.warning("[CAMERA] The camera reported no exposure limits for this mode")
            return
        settings = self.settings
        config = sx.load_config()
        arm_id = sx.mode_for_size(settings.width, settings.height, config)
        envelope = sx.build_envelope(
            limits,
            blur_ceiling_us=sx.blur_ceiling_us(config, arm_id),
            fps=settings.fps,
            armed_profile=settings.enforced_profile,
            black_floor_dn=SENSOR_BLACK_LEVEL_DN,
            ball_exposure_bias_stops=config.get("ball_exposure_bias_stops", 0.0),
        )
        self._swing_policy = sx.SwingExposurePolicy(envelope)
        logger.info(
            "[CAMERA] Sensor limits %dx%d: exposure %d-%s us, gain %.2f-%.4f (%s); "
            "swing ladder %s us, blur ceiling %d us",
            settings.width,
            settings.height,
            limits.exposure_min_us,
            limits.exposure_max_us,
            limits.gain_min,
            limits.gain_max,
            limits.gain_source,
            list(envelope.ladder),
            envelope.blur_ceiling_us,
        )
        path = settings.sensor_limits_path
        if path is not None:
            try:
                sx.record_sensor_limits(
                    path,
                    settings.width,
                    settings.height,
                    limits,
                    lens_id=(settings.lens or {}).get("lens_id"),
                )
            except OSError:
                logger.warning("[CAMERA] Could not record the sensor limits", exc_info=True)

    def set_resting_ball_locator(self, locator: Callable[[], Mapping | None] | None) -> None:
        """Set the callable returning the kiosk's latest ball look (``state``, ``center_px``,
        ``diameter_px``, ``observed_at``) or None; the setup's ball spot then stands in."""
        self._ball_locator = locator

    def _seed_light_index(self) -> tuple[float | None, str]:
        settings = self.settings
        if settings.light_index_dn_per_us_gain is not None:
            config = sx.load_config()
            arm_id = sx.mode_for_size(settings.width, settings.height, config)
            if arm_id is not None:
                factor = sx.mode_signal_factor(config, arm_id)
                return float(settings.light_index_dn_per_us_gain) * factor, "setup_light_index"
            logger.info(
                "[CAMERA] %dx%d has no measured signal factor; the setup light index is unused",
                settings.width,
                settings.height,
            )
        if self._remembered_light_index is not None:
            return self._remembered_light_index, "remembered_light_index"
        return None, "none"

    def _seed_swing_exposure(self) -> sx.SwingExposureDecision:
        """The first setting, before any ball is seen; applied before the ring is armed."""
        current = sx.Setting(self.settings.exposure_us, self.settings.gain)
        policy = self._swing_policy
        if policy is None:
            decision = sx.unavailable_decision(
                current,
                "The camera reported no exposure limits; holding the startup controls",
            )
        else:
            index, source = self._seed_light_index()
            decision = policy.seed(index, current, source=source)
            if decision.should_apply:
                self.update_image_controls(
                    exposure_us=decision.target.exposure_us, gain=decision.target.gain
                )
        self._record_swing_decision(decision, checked_at=time.time(), trigger="seed")
        return decision

    def _start_auto_exposure(self, seeded: sx.SwingExposureDecision | None = None) -> None:
        """Seed the controls unless ``seeded`` already was, then search for a lock."""
        self._auto_exposure_stop.clear()
        self._reset_metering()
        if seeded is None:
            decision = self._seed_swing_exposure()
            if decision.should_apply:
                self._refill_locked_exposure_prebuffer()
        self._swing_thread = threading.Thread(
            target=self._auto_exposure_loop, name="camera-swing-exposure", daemon=True
        )
        self._swing_thread.start()

    def _reset_metering(self) -> None:
        with self._condition:
            self._resting_balls.clear()
        with self._auto_exposure_lock:
            self._metering_state = "searching"
            self._last_metering_mono = None
            self._changed_since_lock = False
            self._after_shot = None

    def _auto_exposure_loop(self) -> None:
        """Meter every second until locked; then only after each shot, or after idle minutes."""
        while self._running and not self._auto_exposure_stop.is_set():
            try:
                self._swing_exposure_step(time.monotonic())
            except Exception:  # pylint: disable=broad-exception-caught
                logger.warning("[CAMERA] Swing exposure check failed", exc_info=True)
            if self._auto_exposure_stop.wait(SWING_EXPOSURE_EVERY_S):
                return

    def _swing_exposure_step(self, now: float) -> sx.SwingExposureDecision | None:
        """Run the metering due at ``now`` (monotonic s): a claimed shot's, a search, or idle."""
        with self._auto_exposure_lock:
            shot, self._after_shot = self._after_shot, None
            generation = self._search_generation
        if shot is not None:
            decision, deferred = self._meter_saved_shot(shot)
            if deferred:
                with self._auto_exposure_lock:
                    self._after_shot = self._after_shot or shot
                return None
            if decision is not None:
                self._advance_metering(decision, now, generation)
                return decision
        with self._auto_exposure_lock:
            state, last = self._metering_state, self._last_metering_mono
        if state == "searching":
            decision = self._run_auto_exposure_cycle()
        elif last is not None and now - last < SWING_EXPOSURE_IDLE_RECHECK_S:
            return None
        else:
            decision = self._run_auto_exposure_cycle(trigger="idle_recheck")
        if decision is not None:
            self._advance_metering(decision, now, generation)
        return decision

    @staticmethod
    def _settled(decision: sx.SwingExposureDecision) -> bool:
        """A passing ball whose setting is held, with no change waiting for confirmation."""
        return (
            decision.reading is not None
            and decision.reading.passes
            and not decision.should_apply
            and decision.hysteresis.get("pending_direction") is None
        )

    def _advance_metering(
        self, decision: sx.SwingExposureDecision, now: float, generation: int
    ) -> None:
        """Lock on a settled reading; search again on a lost ball or a second change.

        A decision from before a restarted search (``generation``) changes nothing.
        """
        settled = self._settled(decision)
        why = None
        with self._auto_exposure_lock:
            if generation != self._search_generation:
                return
            if self._metering_state == "searching":
                if settled:
                    self._metering_state, self._changed_since_lock = "locked", False
                    why = f"locked at {decision.setting.text()}"
            elif decision.reading is None or not decision.reading.passes:
                self._metering_state = "searching"
                why = "searching again: no passing ball reading"
            elif self._changed_since_lock and not settled:
                self._metering_state = "searching"
                why = "searching again: a further change after an applied one"
            else:
                self._changed_since_lock = decision.should_apply
            self._last_metering_mono = now
        if why is not None:
            logger.info("[CAMERA] Swing exposure %s", why)

    def restart_ball_search(self, why: str) -> None:
        """Search for the ball again at once, past any cool-down: the box or the light changed."""
        if self._swing_policy is not None:
            self._swing_policy.restart_search(why)
            with self._auto_exposure_lock:
                self._metering_state = "searching"
                self._search_generation += 1
            logger.info("[CAMERA] Ball search restarts: %s", why)

    def _note_look_box(self, look: Mapping) -> None:
        """Restart the search when the box moved; a look older than the last noted is ignored."""
        observed = look.get("observed_at")
        if observed is not None:
            if self._last_look_box_at is not None and float(observed) < self._last_look_box_at:
                return
            self._last_look_box_at = float(observed)
        box = tuple(look["box_px"]) if look.get("box_px") else None
        if box is not None and self._last_look_box is not None and box != self._last_look_box:
            self.restart_ball_search(f"the box moved to {list(box)}")
        if box is not None:
            self._last_look_box = box

    def _keep_resting_ball(self, sequence: int, trigger_epoch: float, capture) -> None:
        """Keep a clip's resting frames and the ball look until a shot claims the clip."""
        try:
            look = self._ball_locator() if self._ball_locator is not None else None
        except Exception:  # pylint: disable=broad-exception-caught
            logger.warning("[CAMERA] Ball look for the clip failed", exc_info=True)
            look = {"state": "unknown", "reason": "the ball look failed"}
        kept = _ShotRestingBall(
            sequence=sequence,
            trigger_timestamp=trigger_epoch,
            frames=tuple(light_judging.resting_frames(capture.frames)),
            look=dict(look) if look is not None else None,
        )
        with self._condition:
            self._resting_balls[sequence] = kept
            while len(self._resting_balls) > MAX_PENDING_SAVES:
                self._resting_balls.pop(next(iter(self._resting_balls)))

    def _queue_after_shot_metering(self, capture: SavedCameraCapture) -> None:
        with self._condition:
            kept = self._resting_balls.pop(capture.sequence, None)
        if kept is None or not capture.valid or not self.settings.auto_exposure:
            return
        with self._auto_exposure_lock:
            self._after_shot = kept

    def _meter_saved_shot(
        self, shot: _ShotRestingBall
    ) -> tuple[sx.SwingExposureDecision | None, bool]:
        """Meter a claimed shot's resting ball at the controls its frames were taken at.

        Returns the decision (None when not metered) and whether a clip being
        collected deferred it.
        """
        policy = self._swing_policy
        if policy is None or not self.settings.auto_exposure or self._metering_held():
            return None, False
        taken_at = {(frame.exposure_us, frame.analogue_gain) for frame in shot.frames}
        requested = (self.settings.exposure_us, self.settings.gain)
        if len(taken_at) != 1:
            logger.info(
                "[CAMERA] Clip #%d's resting frames mix controls: not metered", shot.sequence
            )
            return None, False
        exposure_us, gain = next(iter(taken_at))
        if not controls_match(requested[0], requested[1], exposure_us, gain):
            logger.info(
                "[CAMERA] Clip #%d was taken at %s us x %s; the controls moved since: not metered",
                shot.sequence,
                exposure_us,
                gain,
            )
            return None, False
        if shot.look is not None:
            self._note_look_box(shot.look)
        reading, why = self._resting_ball(shot.frames, shot.look, at=shot.trigger_timestamp)
        return self._decide_and_apply(policy, reading, why, requested, trigger="after_shot")

    def _resting_ball(
        self, frames: tuple[CameraFrame, ...], look: Mapping | None, *, at: float | None = None
    ) -> tuple[sx.BallReading | None, str | None]:
        """The ball in ``frames``; ``at`` (epoch s, default now) is when the look must be fresh."""
        images = [frame.image for frame in frames]
        last = frames[-1]
        common = {
            "black_floor_dn": SENSOR_BLACK_LEVEL_DN,
            "exposure_us": float(last.exposure_us),
            "gain": float(last.analogue_gain),
        }
        if look is not None:
            state = look.get("state")
            if state != "in_box" or not look.get("center_px") or not look.get("diameter_px"):
                return None, str(look.get("reason") or f"the resting ball is {state}")
            observed = look.get("observed_at")
            reference = time.time() if at is None else at
            age = reference - float(observed) if observed is not None else 0.0
            if age > SWING_EXPOSURE_LOOK_MAX_AGE_S:
                return None, f"the last look at the ball is {age:.0f} s old"
            x, y = (float(value) for value in look["center_px"])
            reading = sx.read_ball(
                images,
                x=x,
                y=y,
                diameter_px=float(look["diameter_px"]),
                source="ball_at_address",
                **common,
            )
            return reading, None if reading is not None else "the ball's spot is off the frame"
        ball = self.settings.setup_ball
        if not ball:
            return None, "no ball box or setup ball to find the resting ball by"
        found = light_judging.ball_light(np.asarray(images), SENSOR_BLACK_LEVEL_DN, dict(ball))
        if found is None:
            return None, "no ball at the setup's spot"
        reading = sx.read_ball(
            images,
            x=float(found["x"]),
            y=float(found["y"]),
            diameter_px=float(found["diameter_px"]),
            source=f"setup_ball_{found.get('found_by', 'detector')}",
            **common,
        )
        return reading, None if reading is not None else "the ball's spot is off the frame"

    def _metering_held(self) -> bool:
        """True while a caller holds the controls still (a subclass's still photo)."""
        return False

    def _run_auto_exposure_cycle(
        self, *, trigger: str = "searching"
    ) -> sx.SwingExposureDecision | None:
        """One look at the live resting ball; the frame lock covers only decision and control."""
        policy = self._swing_policy
        if policy is None or not self.settings.auto_exposure or self._metering_held():
            return None  # held controls are never metered or swept
        frames = self._ring.recent(SWING_EXPOSURE_FRAMES)
        if not frames:
            with self._auto_exposure_lock:
                self._auto_exposure_capture_deferred = self._ring.capture_busy
            return None
        requested = (self.settings.exposure_us, self.settings.gain)
        last = frames[-1]
        if not controls_match(requested[0], requested[1], last.exposure_us, last.analogue_gain):
            return None  # these frames predate the controls in force: wait for new ones
        frames = tuple(
            frame
            for frame in frames
            if (frame.exposure_us, frame.analogue_gain) == (last.exposure_us, last.analogue_gain)
        )
        look = self._ball_locator() if self._ball_locator is not None else None
        if look is not None:
            observed, changed = look.get("observed_at"), self._auto_exposure_last_adjustment_epoch
            if (
                observed is not None
                and changed is not None
                and float(observed) < changed + SWING_EXPOSURE_LOOK_SETTLE_S
            ):
                return None  # that look saw the old controls: wait for one at these
            self._note_look_box(look)
        reading, why = self._resting_ball(frames, look)
        decision, _deferred = self._decide_and_apply(policy, reading, why, requested, trigger)
        return decision

    def _decide_and_apply(
        self,
        policy: sx.SwingExposurePolicy,
        reading: sx.BallReading | None,
        why: str | None,
        requested: tuple[int, float],
        trigger: str,
    ) -> tuple[sx.SwingExposureDecision | None, bool]:
        """Decide and apply, never while a clip is collected; (decision, deferred by a clip)."""
        with self._trigger_exposure_lock:
            if self._ring.capture_busy:
                with self._auto_exposure_lock:
                    self._auto_exposure_capture_deferred = True
                return None, True
            if (self.settings.exposure_us, self.settings.gain) != requested:
                return None, False
            current = sx.Setting(self.settings.exposure_us, self.settings.gain)
            decision = policy.decide(reading, current, no_ball_reason=why)
            if decision.should_apply:
                self.update_image_controls(
                    exposure_us=decision.target.exposure_us, gain=decision.target.gain
                )
            self._record_swing_decision(decision, checked_at=time.time(), trigger=trigger)
        if decision.reading is not None and decision.reading.passes:
            self._persist_auto_exposure_controls(decision)
        return decision, False

    def _record_swing_decision(
        self, decision: sx.SwingExposureDecision, *, checked_at: float, trigger: str
    ) -> None:
        """Keep and log one decision with what triggered it: seed, searching, after_shot,
        or idle_recheck."""
        payload = decision.to_dict()
        with self._auto_exposure_lock:
            previous = self._auto_exposure_decision
            self._auto_exposure_decision = decision
            self._metering_trigger = trigger
            self._auto_exposure_capture_deferred = False
            self._auto_exposure_last_check_epoch = checked_at
            if decision.should_apply:
                self._auto_exposure_last_adjustment_epoch = checked_at
            self._swing_decisions.append({"checked_at": checked_at, "trigger": trigger, **payload})
        repeated = (
            not decision.should_apply
            and previous.status == decision.status
            and previous.message == decision.message
        )
        reading = payload["reading"] or {}
        (logger.debug if repeated else logger.info)(
            "[CAMERA] Swing exposure %s (%s): %s | current %s target %s | ball signal %s peak %s "
            "clipped %s%% at %s us x %s | index %s",
            decision.status,
            trigger,
            decision.message,
            payload["current"],
            payload["target"],
            reading.get("signal_dn"),
            reading.get("peak_fraction"),
            reading.get("clipped_pct"),
            reading.get("exposure_us"),
            reading.get("gain"),
            payload["light_index"],
        )

    def _restore_auto_exposure_controls(self) -> None:
        """Use the last ball-judged setting and light as the next startup seed for this mode."""
        path = self._auto_exposure_state_path
        if not self.settings.auto_exposure or path is None or not path.exists():
            return
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            same_mode = (
                saved.get("version") in (1, 2)
                and int(saved["width"]) == self.settings.width
                and int(saved["height"]) == self.settings.height
                and math.isclose(float(saved["fps"]), self.settings.fps, rel_tol=0.001)
            )
            exposure_us = int(saved["exposure_us"])
            gain = float(saved["gain"])
            frame_period_us = round(1_000_000 / self.settings.fps)
            within = within_armed_profile(self.settings.enforced_profile, exposure_us, gain)
            if same_mode and not within:
                logger.info(
                    "[CAMERA] Ignoring saved exposure seed outside the armed profile: %dus gain %.1f",
                    exposure_us,
                    gain,
                )
            if same_mode and within and 0 < exposure_us < frame_period_us and gain > 0:
                replace_settings(self, exposure_us=exposure_us, gain=gain)
                self._last_persisted_controls = (exposure_us, gain)
                index = saved.get("light_index_median")
                if index is not None and math.isfinite(float(index)) and float(index) > 0:
                    self._remembered_light_index = float(index)
                logger.info(
                    "[CAMERA] Restored auto exposure seed: %dus gain %.1f",
                    exposure_us,
                    gain,
                )
        except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
            logger.warning("[CAMERA] Ignoring invalid auto exposure state: %s", path)

    def _persist_auto_exposure_controls(self, decision: sx.SwingExposureDecision) -> None:
        """Atomically remember a ball-judged setting and its light without delaying capture."""
        path = self._auto_exposure_state_path
        controls = (self.settings.exposure_us, self.settings.gain)
        if path is None or controls == self._last_persisted_controls:
            return
        reading = decision.reading
        payload = {
            "version": 2,
            "width": self.settings.width,
            "height": self.settings.height,
            "fps": self.settings.fps,
            "exposure_us": controls[0],
            "gain": controls[1],
            "light_index_median": reading.median_index if reading is not None else None,
            "light_index_peak": reading.peak_index if reading is not None else None,
            "policy": sx.POLICY_NAME,
            "saved_at": time.time(),
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(f"{path.suffix}.tmp")
            temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            temporary.replace(path)
            self._last_persisted_controls = controls
        except OSError:
            logger.warning("[CAMERA] Could not persist auto exposure state", exc_info=True)

    def _on_frame(self, request) -> None:
        try:
            metadata = request.get_metadata()
            startup_settings = (self._startup_capture_mode or {}).get("settings", {})
            stream = startup_settings.get("stream", self.settings.stream)
            width = startup_settings.get("width", self.settings.width)
            height = startup_settings.get("height", self.settings.height)
            rotate_180 = startup_settings.get("rotate_180", self.settings.rotate_180)
            mirror_horizontal = startup_settings.get(
                "mirror_horizontal", self.settings.mirror_horizontal
            )
            if stream == "main-y":
                image = unpack_yuv420_y_plane(
                    request.make_array("main"),
                    width,
                    height,
                    rotate_180,
                    mirror_horizontal,
                )
            else:
                image = unpack_r8_frame(
                    request.make_array("raw"),
                    width,
                    height,
                    rotate_180,
                    mirror_horizontal,
                )
            with self._trigger_exposure_lock:
                self._ring.add_frame(
                    CameraFrame(
                        image=image,
                        sensor_timestamp_ns=int(metadata["SensorTimestamp"]),
                        host_timestamp_ns=time.monotonic_ns(),
                        exposure_us=int(metadata.get("ExposureTime", 0)),
                        analogue_gain=float(metadata.get("AnalogueGain", 0.0)),
                        scaler_crop=_metadata_crop(metadata.get("ScalerCrop")),
                        frame_duration_us=_metadata_int(metadata.get("FrameDuration")),
                        capture_mode=self._startup_capture_mode,
                    )
                )
                capture = self._ring.pop_capture()
            self._last_frame_ns = time.monotonic_ns()
            if capture is not None:
                self._ready.put(capture)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("[CAMERA] Frame callback failed: %s", exc, exc_info=True)

    def _save_loop(self) -> None:
        while self._running:
            capture = self._ready.get()
            if capture is None:
                break
            trigger_epoch = self._trigger_epochs.get()
            auto_exposure = self._trigger_auto_exposure.get()
            trigger_evidence = self._trigger_evidence.get()
            trigger_clocks = self._trigger_clocks.get()
            self._sequence += 1
            sequence = self._sequence
            self._saving_since = time.time()
            if self.settings.auto_exposure:
                try:
                    self._keep_resting_ball(sequence, trigger_epoch, capture)
                except Exception:  # pylint: disable=broad-exception-caught
                    logger.warning(
                        "[CAMERA] Capture #%d saves without after-shot metering",
                        sequence,
                        exc_info=True,
                    )
            try:
                saved = self._save_capture(
                    sequence,
                    trigger_epoch,
                    capture,
                    auto_exposure=auto_exposure,
                    trigger_evidence=trigger_evidence,
                    trigger_clocks=trigger_clocks,
                )
                self._last_clip_s = max(0.0, time.time() - trigger_epoch)
            except Exception as exc:  # pylint: disable=broad-except
                logger.warning("[CAMERA] Capture #%d save failed: %s", sequence, exc, exc_info=True)
                saved = SavedCameraCapture(
                    sequence=sequence,
                    trigger_timestamp=trigger_epoch,
                    completed_timestamp=time.time(),
                    path=self.output_dir,
                    metadata={},
                    error=str(exc),
                )
            self._saving_since = None
            with self._condition:
                self._captures.append(saved)
                self._condition.notify_all()

    def _save_capture(
        self,
        sequence: int,
        trigger_epoch: float,
        capture: TriggeredCapture,
        *,
        auto_exposure: dict | None = None,
        trigger_evidence: dict | None = None,
        trigger_clocks: Mapping | None = None,
    ) -> SavedCameraCapture:
        timestamp = datetime.fromtimestamp(trigger_epoch or time.time()).strftime(
            "%Y%m%d_%H%M%S_%f"
        )[:-3]
        shot_dir = self.output_dir / f"camera_{timestamp}_{sequence:03d}"
        shot_dir.mkdir(parents=True, exist_ok=False)
        started = time.monotonic()

        images = np.stack([frame.image for frame in capture.frames])
        sensor_ns = np.asarray(
            [frame.sensor_timestamp_ns for frame in capture.frames],
            dtype=np.int64,
        )
        host_ns = np.asarray(
            [frame.host_timestamp_ns for frame in capture.frames],
            dtype=np.int64,
        )
        exposure_us = np.asarray([frame.exposure_us for frame in capture.frames], dtype=np.int32)
        gain = np.asarray([frame.analogue_gain for frame in capture.frames], dtype=np.float32)
        capture_mode = _capture_mode_metadata(capture.frames)
        uniform_startup = (
            capture_mode["contexts"][0]["startup"]
            if capture_mode["context_status"] == "uniform"
            else None
        )
        frozen_settings = uniform_startup["settings"] if uniform_startup else None
        frozen_resolved = uniform_startup["resolved_config"] if uniform_startup else None
        clocks = dict(trigger_clocks or {})
        host_trigger_ns = clocks.get("host_monotonic_ns")
        boottime_ns = clocks.get("boottime_ns")
        by_exposure = (
            pre_trigger_count_by_exposure(sensor_ns, boottime_ns)
            if boottime_ns is not None
            else None
        )
        exposure_split = (
            {
                "pre_trigger_count_by_exposure": np.int32(by_exposure),
                "trigger_boottime_ns": np.int64(boottime_ns),
            }
            if by_exposure is not None
            else {}
        )
        if clocks.get("gate_boottime_interval_ns") is not None:
            exposure_split["gate_boottime_interval_ns"] = np.asarray(
                clocks["gate_boottime_interval_ns"], dtype=np.int64
            )
        if "trigger_source" in clocks:
            exposure_split["trigger_source"] = np.str_(clocks["trigger_source"])
        if clocks.get("capture_event_boottime_interval_ns") is not None:
            event_interval = clocks["capture_event_boottime_interval_ns"]
            exposure_split["capture_event_boottime_interval_ns"] = np.asarray(
                event_interval, dtype=np.int64
            )
            exposure_split["pre_trigger_count_by_capture_event"] = np.int32(
                pre_trigger_count_by_exposure(sensor_ns, event_interval[1])
            )
        if capture.tail_after_sensor_ns is not None:
            exposure_split["tail_after_sensor_ns"] = np.int64(capture.tail_after_sensor_ns)

        # These clips are consumed immediately by the live estimators. ZIP
        # compression delayed shot display by roughly a second on the Pi, so
        # favor fast sequential I/O over the modest storage reduction.
        np.savez(
            shot_dir / "frames.npz",
            frames=images,
            sensor_timestamp_ns=sensor_ns,
            host_timestamp_ns=host_ns,
            exposure_us=exposure_us,
            analogue_gain=gain,
            pre_trigger_count=np.int32(capture.pre_trigger_count),
            trigger_host_timestamp_ns=np.int64(capture.trigger_host_timestamp_ns),
            trigger_epoch_timestamp=np.float64(trigger_epoch),
            **exposure_split,
        )

        for label, index in (
            ("first", 0),
            ("trigger", max(0, capture.pre_trigger_count - 1)),
            ("last", len(images) - 1),
        ):
            _save_pgm(shot_dir / f"{label}.pgm", images[index])

        auto_exposure = self._judged_on_setup_ball(
            auto_exposure or self.auto_exposure_status(), images
        )
        trigger_index = max(0, capture.pre_trigger_count - 1)
        summary = timing_summary(capture.frames)
        delivery = delivery_summary(capture.frames, capture.pre_trigger_count)
        summary.update(
            {
                "delivery": delivery,
                "sequence": sequence,
                "trigger_timestamp": trigger_epoch,
                "completed_timestamp": time.time(),
                "capture_path": str(shot_dir),
                "pre_trigger_frames": capture.pre_trigger_count,
                "post_trigger_frames": capture.post_trigger_count,
                "tail_after_sensor_ns": capture.tail_after_sensor_ns,
                "post_tail_frames_by_sensor_timestamp": (
                    int(np.count_nonzero(sensor_ns > capture.tail_after_sensor_ns))
                    if capture.tail_after_sensor_ns is not None
                    else None
                ),
                "pre_trigger_frames_by_exposure": by_exposure,
                "trigger_host_timestamp_ns": capture.trigger_host_timestamp_ns,
                "trigger_clocks": {
                    "host_monotonic_ns": host_trigger_ns,
                    "boottime_ns": boottime_ns,
                    "boottime_minus_monotonic_ns": (
                        boottime_ns - host_trigger_ns
                        if boottime_ns is not None and host_trigger_ns is not None
                        else None
                    ),
                    "exposure_split": EXPOSURE_SPLIT_DEFINITION,
                    **{
                        key: clocks[key]
                        for key in (
                            "trigger_source",
                            "capture_request",
                            "capture_to_camera_callback_ns",
                            "capture_event_boottime_interval_ns",
                            "gate_event",
                            "gate_to_camera_callback_ns",
                            "boottime_minus_monotonic_bounds_ns",
                            "gate_boottime_interval_ns",
                        )
                        if key in clocks
                    },
                },
                "mean_brightness": float(images.mean()),
                "p99_brightness": float(np.percentile(images, 99)),
                "storage_format": "npz_uncompressed",
                "npz_bytes": (shot_dir / "frames.npz").stat().st_size,
                "save_time_ms": (time.monotonic() - started) * 1000.0,
                "resolved": frozen_resolved,
                "settings": frozen_settings or {},
                "settings_scope": "capture_startup" if frozen_settings else "unavailable",
                "auto_exposure": auto_exposure,
                # ``settings`` is the startup snapshot; controls change after it, so each
                # clip records the request in force and what the trigger frame got.
                "controls_at_trigger": {
                    "requested": {
                        "exposure_us": auto_exposure.get("exposure_us"),
                        "gain": auto_exposure.get("gain"),
                        "purpose": auto_exposure.get("controls_purpose") or "capture",
                    },
                    "applied": {
                        "exposure_us": int(exposure_us[trigger_index]),
                        "gain": float(gain[trigger_index]),
                        "frame_index": trigger_index,
                    },
                },
                "capture_mode": capture_mode,
                "tester_setup": trigger_evidence,
                "lens": dict(self.settings.lens) if self.settings.lens else None,
            }
        )
        (shot_dir / "metadata.json").write_text(json.dumps(summary, indent=2) + "\n")
        logger.info(
            "[CAMERA] Capture #%d saved: %d frames, %.1ffps, gaps=%d%s -> %s",
            sequence,
            summary["frame_count"],
            summary["delivered_fps"],
            summary["gap_count"],
            _delivery_note(delivery),
            shot_dir,
        )
        return SavedCameraCapture(
            sequence=sequence,
            trigger_timestamp=trigger_epoch,
            completed_timestamp=summary["completed_timestamp"],
            path=shot_dir,
            metadata=summary,
        )
