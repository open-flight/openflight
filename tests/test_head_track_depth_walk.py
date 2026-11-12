"""Projected known geometry exercises the production depth reconstruction directly."""

import math

import numpy as np
import pytest

from openflight.camera import head_track as ht
from openflight.clubs import ClubType

CONTACT_NS = 1_000_000_000_000
SPEED = 31.0
CONTACT = np.array([-0.085, -0.020, 2.0])


def geometry(kind, span_ms):
    """Independent analytic positions/tangent; input OPS is its radial projection."""
    times_ns = CONTACT_NS + np.rint(np.linspace(-span_ms, -0.5, 12) * 1e6).astype(np.int64)
    times = (times_ns - CONTACT_NS) / 1e9
    if kind.startswith("linear"):
        path, attack = (3.0, -4.0) if kind == "linear_low" else (35.0, -12.0)
        path, attack = math.radians(path), math.radians(attack)
        velocity = SPEED * np.array(
            [math.sin(path) * math.cos(attack), math.sin(attack), math.cos(path) * math.cos(attack)]
        )
        positions = CONTACT + times[:, None] * velocity
    else:
        heading = math.radians(2.0 if kind == "circle_low" else 25.0)
        plane = math.radians(61.0)
        radius = 1.10
        phase = math.asin(math.sin(math.radians(-4.0)) / math.sin(plane))
        forward = np.array([math.sin(heading), 0.0, math.cos(heading)])
        up = math.cos(plane) * np.array([-math.cos(heading), 0.0, math.sin(heading)]) + math.sin(
            plane
        ) * np.array([0.0, 1.0, 0.0])
        angle = phase + SPEED / radius * times
        positions = CONTACT + radius * (
            (np.sin(angle) - math.sin(phase))[:, None] * forward
            + (math.cos(phase) - np.cos(angle))[:, None] * up
        )
        velocity = SPEED * (math.cos(phase) * forward + math.sin(phase) * up)
    camera = ht.HeadTrackCamera(1000.0, 0.0, 1280, 800)
    pixels = np.column_stack(
        (
            640 + 1000 * positions[:, 0] / positions[:, 2],
            400 - 1000 * positions[:, 1] / positions[:, 2],
        )
    )
    radial = float(velocity @ (CONTACT / np.linalg.norm(CONTACT)))
    inputs = ht.HeadTrackInputs(
        frames=np.zeros((len(times), 1, 1), dtype=np.uint8),
        timestamps_ns=times_ns,
        camera=camera,
        ball_px=(640 + 1000 * CONTACT[0] / CONTACT[2], 400 - 1000 * CONTACT[1] / CONTACT[2]),
        ball_range_m=float(np.linalg.norm(CONTACT)),
        ops_club_speed_mph=radial * ht.MPH_PER_MPS,
        contact_window_ns=(CONTACT_NS, CONTACT_NS),
        club=ClubType.IRON_7,
        ops_speed_time_ns=CONTACT_NS,
        ops_speed_clock="camera_sensor",
        ops_speed_referred_to="contact",
    )
    observation = ht._Observation(
        points={i: tuple(pixel) for i, pixel in enumerate(pixels)},
        pairs=[(i, i + 1) for i in range(len(times) - 1)],
        mid_ns=times_ns,
        inputs=inputs,
    )
    return observation, positions, velocity


def continued_depths(observation, chords, *, speed, contact_forward):
    """One extra production fixed-point update, without reimplementing geometry."""
    forwards = {pair: chord["forward"] for pair, chord in zip(observation.pairs, chords)}
    return observation._depths(CONTACT[2], CONTACT_NS, forwards, contact_forward)


def test_long_span_depth_walk_reaches_a_stable_reconstruction():
    observation, _positions, velocity = geometry("circle_low", 30.0)
    chords, depths = observation._chords(1.0, CONTACT[2], CONTACT_NS, SPEED, 0.0, velocity[2])
    updated = continued_depths(observation, chords, speed=SPEED, contact_forward=velocity[2])
    residual_m = max(abs(updated[index] - depths[index]) for index in depths)
    assert residual_m <= 0.0001, f"fixed-point depth residual {residual_m * 1000:.6f} mm"


def test_depth_walk_nonconvergence_is_named_and_bounded(monkeypatch):
    observation, _positions, velocity = geometry("circle_low", 30.0)
    calls = []

    def cycling_depths(self, *_args):
        calls.append(1)
        return {index: 1.0 + len(calls) % 2 for index in self.points}

    monkeypatch.setattr(ht._Observation, "_depths", cycling_depths)
    monkeypatch.setattr(ht._Observation, "_chord", lambda *_args: {"forward": SPEED})
    with pytest.raises(ht._TrackRejected) as caught:
        observation._chords(1.0, CONTACT[2], CONTACT_NS, SPEED, 0.0, velocity[2])
    assert caught.value.status == "rejected_depth_walk_not_converged"
    assert len(calls) <= 201


def test_faster_than_ops_rejection_remains_specific():
    observation, _positions, velocity = geometry("linear_high", 30.0)
    with pytest.raises(ht._TrackRejected) as caught:
        observation._chords(1.0, CONTACT[2], CONTACT_NS, 1.0, 0.0, velocity[2])
    assert caught.value.status == "rejected_track_faster_than_ops_speed"


def test_no_motion_rejection_remains_specific():
    observation, _positions, velocity = geometry("linear_low", 20.0)
    still = ht._Observation(
        points={index: (640.0, 400.0) for index in observation.points},
        pairs=observation.pairs,
        mid_ns=observation.mid_ns,
        inputs=observation.inputs,
    )
    with pytest.raises(ht._TrackRejected) as caught:
        still._chords(1.0, CONTACT[2], CONTACT_NS, SPEED, 0.0, velocity[2])
    assert caught.value.status == "rejected_no_motion"
