"""Opt-in image-plane witness before a normal tester attempt arms the IWR."""

import math
import time
from copy import deepcopy

import numpy as np

from openflight.camera.ball_at_address import (
    LOOK_TIMEOUT_S,
    MAX_LOOK_AGE_S,
    STATIONARY_IMAGE_MIN_FRAMES,
    STATIONARY_IMAGE_MIN_SPAN_S,
    BallAtAddress,
    LookUnavailable,
    LookWorker,
)


class StationaryBallUnavailable(TimeoutError):
    """The bounded optical check withheld arming; evidence remains unqualified."""

    def __init__(self, message):
        super().__init__(message)
        self.stationary_ball_witness = None


def validate_box(box):
    """Require an explicit rectangle within this tester's 640 by 400 stream."""
    if (
        box is None
        or len(box) != 4
        or any(not isinstance(value, int) or isinstance(value, bool) for value in box)
    ):
        raise ValueError("Guarded capture requires four confirmed integer box coordinates")
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= 640 and 0 <= y0 < y1 <= 400) or tuple(box) == (0, 0, 640, 400):
        raise ValueError("Confirm a bounded stationary-ball box; the whole frame is not a box")
    return tuple(box)


def _metadata(frame, now):
    host, sensor = (
        getattr(frame, "host_timestamp_ns", None),
        getattr(frame, "sensor_timestamp_ns", None),
    )
    if any(
        not isinstance(value, int) or isinstance(value, bool) or value <= 0
        for value in (host, sensor)
    ):
        raise StationaryBallUnavailable("Missing positive camera callback/sensor clocks")
    if host > now or now - host > MAX_LOOK_AGE_S * 1e9:
        raise StationaryBallUnavailable("Camera callback is future or stale")
    image = np.asarray(frame.image)
    mode = frame.capture_mode or {}
    settings = mode.get("settings", {})
    if (
        image.dtype != np.uint8
        or image.shape != (400, 640)
        or (settings.get("width"), settings.get("height")) != (640, 400)
    ):
        raise StationaryBallUnavailable("Camera pixels and actual mode must agree at640x400")
    exposure, gain = frame.exposure_us, frame.analogue_gain
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
        for value in (exposure, gain)
    ):
        raise StationaryBallUnavailable("Missing positive camera exposure/gain metadata")
    return image, {
        "host_timestamp_ns": host,
        "sensor_timestamp_ns": sensor,
        "exposure_us": exposure,
        "analogue_gain": gain,
        "width": 640,
        "height": 400,
        "capture_mode": deepcopy(mode),
        "scaler_crop": deepcopy(getattr(frame, "scaler_crop", None)),
    }


def wait_for_stationary_ball(
    camera,
    box,
    *,
    deadline_ns,
    cancelled,
    now_ns=time.monotonic_ns,
    sleep=time.sleep,
    observer=None,
    worker=None,
):
    """Use distinct fresh camera callbacks and process-isolated existing vision."""
    box = validate_box(box)
    witness = {
        "state": "withheld",
        "eligible": False,
        "box_px": list(box),
        "qualification": "image_plane_only",
        "physical_ball_confirmed": False,
        "radar_associated": False,
        "radar_camera_association": "unverified",
        "range_m": None,
        "observation": None,
        "observed_frames": 0,
        "duplicate_polls": 0,
        "max_worker_wait_s": LOOK_TIMEOUT_S,
        "cancellation_qualification": (
            "Checked before/after camera waits and vision; an in-flight lookup is bounded "
            "by the worker limit and remaining capture deadline. Worker close requests "
            "shutdown without proving immediate process exit."
        ),
    }
    observer = observer or BallAtAddress(box_px=box, setup_ball=None, setup_range_m=None)
    failure = None
    last_host = last_sensor = None
    context = None
    try:
        while now_ns() < deadline_ns:
            if cancelled():
                raise InterruptedError("Stationary image check cancelled")
            remaining = (deadline_ns - now_ns()) / 1e9
            if remaining <= 0:
                break
            frames = camera.recent_frames(1, timeout_s=min(0.5, remaining))
            if cancelled():
                raise InterruptedError("Stationary image check cancelled")
            if frames:
                frame = frames[-1]
                image, metadata = _metadata(frame, now_ns())
                host, sensor = metadata["host_timestamp_ns"], metadata["sensor_timestamp_ns"]
                current_context = {
                    key: metadata[key] for key in ("width", "height", "capture_mode", "scaler_crop")
                }
                if context is not None and current_context != context:
                    raise StationaryBallUnavailable(
                        "Camera mode/crop changed after confirming the image box"
                    )
                context = current_context
                witness["source_context"] = deepcopy(context)
                if (last_host is not None and host < last_host) or (
                    last_sensor is not None and sensor < last_sensor
                ):
                    raise StationaryBallUnavailable("Camera callback/sensor clock regressed")
                duplicate = host == last_host or sensor == last_sensor
                last_host, last_sensor = host, sensor
                if duplicate:
                    witness["duplicate_polls"] += 1
                else:
                    remaining = (deadline_ns - now_ns()) / 1e9
                    if remaining <= 0:
                        break
                    if worker is None:
                        worker = LookWorker(timeout_s=min(LOOK_TIMEOUT_S, remaining))
                    worker.timeout_s = min(LOOK_TIMEOUT_S, remaining)
                    try:
                        observation = observer.observe(
                            image,
                            at=host / 1e9,
                            locate=worker.locate,
                            frame_id=host,
                            frame_metadata=metadata,
                        )
                    except LookUnavailable as error:
                        raise StationaryBallUnavailable(
                            "Stationary vision worker unavailable: " + str(error)
                        ) from error
                    witness.update(
                        observation=observation, observed_frames=witness["observed_frames"] + 1
                    )
                    if cancelled():
                        raise InterruptedError("Stationary image check cancelled")
                    _metadata(frame, now_ns())
                    support = observation.get("stationary_support", {})
                    if (
                        now_ns() < deadline_ns
                        and support.get("eligible") is True
                        and support.get("state") == "stationary_image_candidate"
                        and support.get("qualification") == "image_plane_only"
                        and support.get("time_basis") == "host_callback_monotonic_ns"
                        and support.get("captured_span_supported") is True
                        and support.get("unique_frames", 0) >= STATIONARY_IMAGE_MIN_FRAMES
                        and support.get("span_s", 0) >= STATIONARY_IMAGE_MIN_SPAN_S
                    ):
                        witness.update(state="stationary_image_candidate", eligible=True)
                        break
            remaining = (deadline_ns - now_ns()) / 1e9
            if remaining > 0:
                sleep(min(0.5, remaining))
        if not witness["eligible"]:
            raise StationaryBallUnavailable(
                "Stationary image witness unavailable within capture deadline"
            )
    except BaseException as error:
        failure = error
        witness.update(state="withheld", eligible=False, reason=str(error))
        error.stationary_ball_witness = deepcopy(witness)
        raise
    finally:
        if worker is not None:
            try:
                worker.close()
            except Exception as error:
                if failure is not None:
                    failure.stationary_ball_witness["worker_cleanup_error"] = repr(error)
                else:
                    witness.update(
                        state="withheld",
                        eligible=False,
                        reason="Vision worker cleanup failed",
                        worker_cleanup_error=repr(error),
                    )
                    refused = StationaryBallUnavailable(witness["reason"])
                    refused.stationary_ball_witness = witness
                    raise refused from error
    try:
        if cancelled():
            raise InterruptedError("Stationary image check cancelled")
        if now_ns() >= deadline_ns:
            raise StationaryBallUnavailable("Capture deadline expired during vision worker cleanup")
        _metadata(frame, now_ns())
    except BaseException as error:
        witness.update(state="withheld", eligible=False, reason=str(error))
        error.stationary_ball_witness = deepcopy(witness)
        raise
    return witness
