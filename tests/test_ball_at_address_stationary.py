"""Independent image support must distinguish fixed candidates from a moving chain."""

from copy import deepcopy

import numpy as np
import pytest

from openflight.camera.ball_at_address import BallAtAddress, LookUnavailable

A = [32.0, 30.0, 20.0]
B = [60.0, 30.0, 20.0]
IMAGE = np.zeros((64, 96), np.uint8)
UNSET = object()


def monitor():
    return BallAtAddress(box_px=(0, 0, 96, 64), setup_ball=None, setup_range_m=None)


def look(
    locator,
    candidate=A,
    *,
    at,
    frame_id,
    callback_ns=UNSET,
    sensor_ns=UNSET,
    found=None,
    pixels=IMAGE,
    controls=None,
):
    metadata = dict(controls or {})
    if callback_ns is not UNSET:
        metadata["host_timestamp_ns"] = callback_ns
    if sensor_ns is not UNSET:
        metadata["sensor_timestamp_ns"] = sensor_ns
    return locator.observe(
        pixels,
        at=at,
        frame_id=frame_id,
        frame_metadata=metadata or None,
        locate=lambda *_args, **_kwargs: found or {"in_box": candidate, "outside": None},
    )


def supported(locator):
    for frame_id, at in enumerate((100.0, 100.5, 101.0), 1):
        result = look(locator, at=at, frame_id=frame_id)
    return result


def test_three_distinct_frames_over_one_second_have_exact_nonmetric_support():
    locator = monitor()
    results = [
        look(locator, at=at, frame_id=frame_id, callback_ns=callback)
        for frame_id, at, callback in (
            (1, 100.0, 1_000_000_000),
            (2, 100.5, 1_500_000_000),
            (3, 101.0, 2_000_000_000),
        )
    ]
    assert [row["stationary_support"]["eligible"] for row in results] == [False, False, True]
    proof = results[-1]["stationary_support"]
    assert proof == {
        "state": "stationary_image_candidate",
        "eligible": True,
        "unique_frames": 3,
        "span_s": 1.0,
        "anchor_px": A,
        "reason": None,
        "physical_ball_confirmed": False,
        "qualification": "image_plane_only",
        "time_basis": "host_callback_monotonic_ns",
        "sensor_span_s": None,
        "captured_span_supported": False,
    }
    assert results[-1]["state"] == "in_box" and results[-1]["range_m"] is None


def test_callback_span_overrides_a_slow_analysis_wall_clock():
    locator = monitor()
    for frame_id, at, callback in (
        (1, 100.0, 1_000_000_000),
        (2, 110.0, 1_100_000_000),
        (3, 120.0, 1_200_000_000),
    ):
        result = look(locator, at=at, frame_id=frame_id, callback_ns=callback)
    assert result["stationary_support"]["span_s"] == pytest.approx(0.2)
    assert result["stationary_support"]["eligible"] is False


def test_buffered_frames_cannot_turn_host_delivery_delay_into_capture_span():
    locator = monitor()
    for frame_id, callback, sensor in (
        (1, 1_000_000_000, 10_000_000_000),
        (2, 1_500_000_000, 10_033_000_000),
        (3, 2_000_000_000, 10_066_000_000),
    ):
        result = look(
            locator, at=100 + frame_id, frame_id=frame_id, callback_ns=callback, sensor_ns=sensor
        )
    proof = result["stationary_support"]
    assert proof["eligible"] is True and proof["span_s"] == 1.0
    assert proof["sensor_span_s"] == pytest.approx(0.066)
    assert proof["captured_span_supported"] is False


def test_independent_host_and_sensor_spans_both_support_the_fixed_candidate():
    locator = monitor()
    for frame_id, callback, sensor in (
        (1, 1_000_000_000, 900_000_000_000),
        (2, 1_500_000_000, 900_500_000_000),
        (3, 2_000_000_000, 901_000_000_000),
    ):
        result = look(
            locator, at=100 + frame_id, frame_id=frame_id, callback_ns=callback, sensor_ns=sensor
        )
    proof = result["stationary_support"]
    assert proof["span_s"] == proof["sensor_span_s"] == 1.0
    assert proof["captured_span_supported"] is True
    repeated = look(locator, at=104.0, frame_id=3)
    assert repeated["stationary_support"]["captured_span_supported"] is False


def test_a_long_sensor_span_cannot_replace_a_short_host_span():
    locator = monitor()
    for frame_id, callback, sensor in (
        (1, 1_000_000_000, 10_000_000_000),
        (2, 1_033_000_000, 10_500_000_000),
        (3, 1_066_000_000, 11_000_000_000),
    ):
        result = look(
            locator, at=100 + frame_id, frame_id=frame_id, callback_ns=callback, sensor_ns=sensor
        )
    assert result["stationary_support"]["sensor_span_s"] == 1.0
    assert result["stationary_support"]["eligible"] is False
    assert result["stationary_support"]["captured_span_supported"] is False


@pytest.mark.parametrize("sensor", [None, True, 0, 1_000_000_000])
def test_invalid_or_nonadvancing_sensor_timestamp_resets_support(sensor):
    locator = monitor()
    look(locator, at=100.0, frame_id=1, callback_ns=1_000_000_000, sensor_ns=1_000_000_000)
    result = look(locator, at=101.0, frame_id=2, callback_ns=2_000_000_000, sensor_ns=sensor)
    assert result["stationary_support"]["unique_frames"] == 0
    assert result["stationary_support"]["sensor_span_s"] is None
    assert result["stationary_support"]["captured_span_supported"] is False


def test_sensor_timestamp_becoming_available_starts_a_new_capture_span():
    locator = monitor()
    look(locator, at=100.0, frame_id=1, callback_ns=1_000_000_000)
    look(locator, at=100.5, frame_id=2, callback_ns=1_500_000_000)
    result = look(
        locator, at=101.0, frame_id=3, callback_ns=2_000_000_000, sensor_ns=50_000_000_000
    )
    assert result["stationary_support"]["unique_frames"] == 1
    assert result["stationary_support"]["sensor_span_s"] == 0.0
    assert result["stationary_support"]["captured_span_supported"] is False


def test_observation_clock_fallback_does_not_qualify_capture_span():
    locator = monitor()
    for frame_id, sensor in ((1, 1_000_000_000), (2, 1_500_000_000), (3, 2_000_000_000)):
        result = look(locator, at=100 + frame_id, frame_id=frame_id, sensor_ns=sensor)
    assert result["stationary_support"]["eligible"] is True
    assert result["stationary_support"]["sensor_span_s"] == 1.0
    assert result["stationary_support"]["captured_span_supported"] is False


def test_slow_drift_cannot_chain_same_ball_identity_into_rest():
    locator = monitor()
    results = [
        look(locator, [x, 30.0, 20.0], at=100 + index * 0.5, frame_id=index + 1)
        for index, x in enumerate((32.0, 35.0, 38.0, 41.0, 44.0))
    ]
    assert all(row["state"] == "in_box" for row in results)
    assert results[-1]["identity_support"] == 5
    assert not any(row["stationary_support"]["eligible"] for row in results)
    assert results[-1]["stationary_support"]["anchor_px"] == [44.0, 30.0, 20.0]
    assert results[-1]["stationary_support"]["unique_frames"] == 1


def test_movement_restarts_support_without_changing_existing_identity_policy():
    locator = monitor()
    supported(locator)
    changed = look(locator, B, at=101.5, frame_id=4)
    assert changed["state"] == "acquiring" and changed["range_m"] is None
    assert changed["stationary_support"]["eligible"] is False
    assert changed["stationary_support"]["unique_frames"] == 1
    assert changed["stationary_support"]["anchor_px"] == B


def test_duplicate_frame_neither_advances_nor_refreshes_stationary_claim():
    locator = monitor()
    original = supported(locator)
    repeated = look(locator, at=102.0, frame_id=3)
    assert repeated["observed_at"] == original["observed_at"]
    assert repeated["identity_support"] == original["identity_support"]
    assert repeated["stationary_support"]["unique_frames"] == 3
    assert repeated["stationary_support"]["eligible"] is False
    assert locator.latest()["stationary_support"]["eligible"] is False


@pytest.mark.parametrize("frame_id", [None, 0, True])
def test_missing_or_invalid_frame_identity_cannot_supply_support(frame_id):
    locator = monitor()
    for at in (100.0, 100.5, 101.0):
        result = look(locator, at=at, frame_id=frame_id)
        assert result["stationary_support"]["eligible"] is False
        assert result["stationary_support"]["unique_frames"] == 0


@pytest.mark.parametrize("kind", ["missing", "outside", "ambiguous", "unavailable"])
def test_lost_or_ambiguous_evidence_resets_support(kind):
    locator = monitor()
    supported(locator)
    found = {
        "missing": {"in_box": None, "outside": None},
        "outside": {"in_box": None, "outside": A},
        "ambiguous": {"in_box": A, "outside": None, "ambiguous": True},
    }
    if kind == "unavailable":

        def failed(*_args, **_kwargs):
            raise LookUnavailable("fake worker unavailable")

        with pytest.raises(LookUnavailable):
            locator.observe(IMAGE, at=102.0, frame_id=4, locate=failed)
        result = locator.latest()
    else:
        result = look(locator, at=102.0, frame_id=4, found=found[kind])
    assert result["stationary_support"]["state"] == "not_supported"
    assert result["stationary_support"]["unique_frames"] == 0
    assert look(locator, at=102.5, frame_id=5)["stationary_support"]["unique_frames"] == 1


@pytest.mark.parametrize("timestamp", [float("nan"), float("inf"), 99.0])
def test_nonfinite_or_backward_observation_time_cannot_claim_stationary(timestamp):
    locator = monitor()
    supported(locator)
    result = look(locator, at=timestamp, frame_id=4)
    assert result["stationary_support"]["eligible"] is False


@pytest.mark.parametrize("timestamp", [None, True, 0, 1_000_000_000])
def test_invalid_or_repeated_callback_time_resets_support(timestamp):
    locator = monitor()
    look(locator, at=100.0, frame_id=1, callback_ns=1_000_000_000)
    result = look(locator, at=101.0, frame_id=2, callback_ns=timestamp)
    assert result["stationary_support"]["state"] == "not_supported"
    assert result["stationary_support"]["unique_frames"] == 0


def test_clock_basis_change_cannot_combine_unrelated_elapsed_times():
    locator = monitor()
    look(locator, at=100.0, frame_id=1)
    look(locator, at=100.5, frame_id=2)
    current = look(locator, at=101.0, frame_id=3, callback_ns=9_000_000_000)
    assert current["stationary_support"]["unique_frames"] == 1
    assert current["stationary_support"]["span_s"] == 0.0
    assert current["stationary_support"]["eligible"] is False


def test_configuration_change_discards_every_previous_support_frame():
    locator = monitor()
    supported(locator)
    locator.reconfigure((0, 0, 96, 64), None, None, None)
    assert locator.latest() is None
    current = look(locator, at=102.0, frame_id=4)
    assert current["stationary_support"]["unique_frames"] == 1
    assert current["stationary_support"]["eligible"] is False


@pytest.mark.parametrize("changed", ["shape", "exposure", "gain"])
def test_picture_or_applied_controls_change_restarts_support(changed):
    locator = monitor()
    controls = {"exposure_us": 300, "analogue_gain": 4.0}
    for frame_id, at, callback in ((1, 100.0, 1_000_000_000), (2, 100.5, 1_500_000_000)):
        look(locator, at=at, frame_id=frame_id, callback_ns=callback, controls=controls)
    pixels = IMAGE
    if changed == "shape":
        pixels = np.zeros((48, 96), np.uint8)
    elif changed == "exposure":
        controls["exposure_us"] = 10000
    else:
        controls["analogue_gain"] = 8.0
    current = look(
        locator, at=101.0, frame_id=3, callback_ns=2_000_000_000, controls=controls, pixels=pixels
    )
    assert current["stationary_support"]["unique_frames"] == 1
    assert current["stationary_support"]["eligible"] is False


def test_shot_selection_and_expiry_keep_existing_timestamp_semantics():
    locator = monitor()
    original = supported(locator)
    frozen = deepcopy(original)
    look(locator, B, at=102.0, frame_id=4)
    assert locator.for_shot(101.5) == frozen
    assert locator.for_shot(107.1) is None
