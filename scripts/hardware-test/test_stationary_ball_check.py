"""No-device stationary-image guard checks with real BallAtAddress tracking."""

from types import SimpleNamespace

import numpy as np
import pytest
import stationary_ball_check as check

from openflight.camera.ball_at_address import LookUnavailable

BOX = (60, 60, 240, 220)


class Clock:
    value = 10_000_000_000

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += round(seconds * 1e9)


class Camera:
    def __init__(self, clock, fault=None):
        self.clock, self.fault = clock, fault
        self.calls = 0

    def recent_frames(self, count, *, timeout_s):
        assert count == 1 and 0 < timeout_s <= 0.5
        self.calls += 1
        if self.fault == "missing":
            return []
        host = self.clock.now() - 1_000_000
        if self.fault == "duplicate":
            host = 9_999_000_000
        if self.fault == "stale":
            host -= 6_000_000_000
        if self.fault == "future":
            host += 2_000_000
        frame = SimpleNamespace(
            image=np.zeros((400, 640), np.uint8),
            host_timestamp_ns=host,
            sensor_timestamp_ns=host + 100_000,
            exposure_us=300,
            analogue_gain=4,
            capture_mode=None
            if self.fault == "mode"
            else {"settings": {"width": 640, "height": 400}},
            scaler_crop=None,
        )
        if self.calls == 1:
            self.initial_host, self.initial_sensor = host, frame.sensor_timestamp_ns
        if self.calls > 1:
            if self.fault == "backward_host":
                frame.host_timestamp_ns = self.initial_host - 1
            if self.fault == "backward_sensor":
                frame.sensor_timestamp_ns = self.initial_sensor - 1
            if self.fault == "mode_change":
                frame.capture_mode["settings"]["rotate_180"] = True
            if self.fault == "crop_change":
                frame.scaler_crop = (1, 1, 638, 398)
            if self.fault == "buffered":
                frame.sensor_timestamp_ns = self.initial_sensor + (self.calls - 1) * 33_333_333
        return [frame]


class Worker:
    def __init__(self, *, moving=False, failed=False):
        self.moving, self.failed, self.calls, self.closed = moving, failed, 0, False

    def locate(self, _image, box, _outline, scale, *, anchor=None):
        assert tuple(box) == BOX and scale is None
        self.calls += 1
        if self.failed:
            raise LookUnavailable("fake worker failed")
        ball = [100 + self.calls * 15 if self.moving else 100, 100, 12]
        return {"in_box": ball, "outside": None, "candidates": [ball]}

    def close(self):
        self.closed = True


def wait(clock, camera, worker, *, cancelled=lambda: False):
    return check.wait_for_stationary_ball(
        camera,
        BOX,
        deadline_ns=clock.now() + 2_000_000_000,
        cancelled=cancelled,
        now_ns=clock.now,
        sleep=clock.sleep,
        worker=worker,
    )


def test_three_distinct_stationary_callbacks_over_one_second_are_optical_only():
    clock, worker = Clock(), Worker()
    witness = wait(clock, Camera(clock), worker)
    assert witness["eligible"] is True
    assert witness["state"] == "stationary_image_candidate"
    assert witness["qualification"] == "image_plane_only"
    assert witness["physical_ball_confirmed"] is False
    assert witness["radar_associated"] is False and witness["range_m"] is None
    support = witness["observation"]["stationary_support"]
    assert support["unique_frames"] >= 3 and support["span_s"] >= 1
    assert support["time_basis"] == "host_callback_monotonic_ns"
    assert support["captured_span_supported"] is True and support["sensor_span_s"] >= 1
    metadata = witness["observation"]["frame_metadata"]
    assert metadata["width"] == 640 and metadata["height"] == 400
    assert worker.closed


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate",
        "stale",
        "future",
        "missing",
        "mode",
        "backward_host",
        "backward_sensor",
        "mode_change",
        "crop_change",
    ],
)
def test_unsupported_source_never_passes(fault):
    clock, worker = Clock(), Worker()
    with pytest.raises(check.StationaryBallUnavailable) as caught:
        wait(clock, Camera(clock, fault), worker)
    assert caught.value.stationary_ball_witness["eligible"] is False
    assert worker.closed


def test_moving_candidates_do_not_become_stationary_by_waiting():
    clock, worker = Clock(), Worker(moving=True)
    with pytest.raises(check.StationaryBallUnavailable) as caught:
        wait(clock, Camera(clock), worker)
    assert caught.value.stationary_ball_witness["eligible"] is False
    assert worker.calls >= 3 and worker.closed


def test_buffered_sensor_burst_cannot_borrow_elapsed_callback_time():
    clock, worker = Clock(), Worker()
    with pytest.raises(check.StationaryBallUnavailable) as caught:
        wait(clock, Camera(clock, "buffered"), worker)
    support = caught.value.stationary_ball_witness["observation"]["stationary_support"]
    assert support["span_s"] >= 1 and support["sensor_span_s"] < 1
    assert support["captured_span_supported"] is False and worker.closed


def test_worker_failure_withholds_witness_and_closes_worker():
    clock, worker = Clock(), Worker(failed=True)
    with pytest.raises(check.StationaryBallUnavailable, match="worker") as caught:
        wait(clock, Camera(clock), worker)
    assert caught.value.stationary_ball_witness["eligible"] is False and worker.closed


def test_cancellation_propagates_with_refusal_evidence():
    clock, worker = Clock(), Worker()

    def cancelled():
        if clock.now() > 10_000_000_000:
            raise InterruptedError("operator stopped")

    with pytest.raises(InterruptedError, match="operator stopped") as caught:
        wait(clock, Camera(clock), worker, cancelled=cancelled)
    assert caught.value.stationary_ball_witness["eligible"] is False and worker.closed


def test_cancellation_during_camera_wait_skips_vision_and_closes_worker():
    clock, worker = Clock(), Worker()
    camera, stopped = Camera(clock), False
    recent_frames = camera.recent_frames

    def camera_wait(*args, **kwargs):
        nonlocal stopped
        frames = recent_frames(*args, **kwargs)
        stopped = True
        return frames

    camera.recent_frames = camera_wait
    with pytest.raises(InterruptedError) as caught:
        wait(clock, camera, worker, cancelled=lambda: stopped)
    assert worker.calls == 0 and worker.closed
    assert caught.value.stationary_ball_witness["eligible"] is False


@pytest.mark.parametrize("failed", [False, True])
def test_worker_cleanup_failure_never_produces_an_eligible_witness(failed):
    clock, worker = Clock(), Worker(failed=failed)

    def close():
        raise RuntimeError("worker cleanup uncertain")

    worker.close = close
    with pytest.raises(check.StationaryBallUnavailable) as caught:
        wait(clock, Camera(clock), worker)
    witness = caught.value.stationary_ball_witness
    assert witness["eligible"] is False
    assert "worker cleanup uncertain" in witness["worker_cleanup_error"]


@pytest.mark.parametrize(
    "box", [None, (0, 0, 640, 400), (-1, 1, 10, 10), (1, 1, 641, 10), (10, 10, 1, 1), (1, 1, 20)]
)
def test_missing_unconfirmed_or_invalid_box_refused(box):
    with pytest.raises(ValueError):
        check.validate_box(box)
