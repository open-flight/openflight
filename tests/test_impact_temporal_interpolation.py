"""Known-answer temporal interpolation without image fitting."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import impact_location as il, impact_placement as ip


def clocked_shot(fraction, *, recorded=False, basis=None):
    return il.PreparedShot(
        frames=np.zeros((2, 1, 1), dtype=np.uint8),
        ball=il.RestingBall(0.0, 0.0, 1.0),
        fps=1000.0,
        camera=il.ImpactCamera(1000.0, (0.0, 0.0)),
        handedness="right",
        flipped=False,
        roi_origin=(0, 0),
        full_size=(1, 1),
        contact=il.ContactEstimate("ok", "test", contact_frame=1, last_rest_frame=0),
        contact_fraction=fraction,
        contact_fraction_source="given",
        club_speed_mps=31.0,
        club_speed_source="test",
        ball_range_mm=1740.0,
        ball_range_source="test",
        exposure_us=200.0,
        contact_time_basis=basis,
        frame_timestamps_ns=(10**18, 10**18 + 3_000_000) if recorded else None,
        frame_exposure_us=(200.0, 600.0) if recorded else None,
    )


@pytest.mark.parametrize(
    "fraction,recorded,basis,contact,motion",
    [
        (0.4, False, None, 0.6, (-0.5, 0.415)),
        (0.95, False, None, 1.15, (-1.05, -0.05)),
        (1.0, False, None, 1.2, (-1.1, -0.1)),
        (0.95, True, None, 3.43, (-3.33, -0.13)),
        (1.0, True, None, 3.6, (-3.5, -0.3)),
        (0.25, True, "exposure_centres", 0.9, (-0.8, 1.992)),
        (0.0, True, "exposure_centres", 0.1, (0.0, 2.656)),
    ],
)
def test_contact_interpolation_recovers_plate_position_and_velocity(
    fraction, recorded, basis, contact, motion
):
    shot = clocked_shot(fraction, recorded=recorded, basis=basis)
    placer = object.__new__(ip._Placer)
    placer.shot = shot
    inputs = SimpleNamespace(fraction=fraction)
    strike = np.array([7.0, -3.0])
    rates = np.array([10.0, -4.0])
    fits = {
        index: SimpleNamespace(toe_mm=offset[0], up_mm=offset[1])
        for index, elapsed in enumerate(motion)
        for offset in [strike - rates * elapsed]
    }
    axes = ip.head_axes(12.0, 28.0, 61.0)
    assert shot.contact_ms() == pytest.approx(contact)
    span = motion[1] - motion[0]
    assert placer.weights(inputs, (0, 1)) == pytest.approx((motion[1] / span, -motion[0] / span))
    assert placer.interpolate(inputs, fits, (0, 1)) == pytest.approx(strike)
    assert placer.in_plane_velocity(inputs, fits, (0, 1), axes) == pytest.approx(
        rates[0] * axes[0] + rates[1] * axes[1]
    )


@pytest.mark.parametrize("frames", [(0, 0), (1, 0)])
def test_contact_interpolation_degenerate_span(frames):
    placer = object.__new__(ip._Placer)
    placer.shot = clocked_shot(0.0, basis="exposure_centres")
    inputs = SimpleNamespace(fraction=0.0)
    fits = {i: SimpleNamespace(toe_mm=2.0, up_mm=3.0) for i in (0, 1)}
    assert placer.weights(inputs, frames) == (0.5, 0.5)
    assert placer.interpolate(inputs, fits, frames) == (2.0, 3.0)
    assert placer.in_plane_velocity(inputs, fits, frames, np.eye(3)) == pytest.approx(np.zeros(3))


@pytest.mark.parametrize(
    "fraction,recorded,basis,gaps,gammas",
    [
        (0.4, False, None, (-0.5, 0.5), (1.0, 0.83)),
        (0.95, False, None, (-1.05, -0.05), (1.0, 1.0)),
        (1.0, False, None, (-1.1, -0.1), (1.0, 1.0)),
        (0.25, True, None, (-0.95, 2.25), (1.0, 0.83)),
        (0.95, True, None, (-3.33, -0.13), (1.0, 1.0)),
        (1.0, True, None, (-3.5, -0.3), (1.0, 1.0)),
        (0.0, True, "exposure_centres", (0.0, 3.2), (1.0, 0.83)),
    ],
)
def test_chord_budget_uses_model_times_and_actual_contact_phase(
    fraction, recorded, basis, gaps, gammas
):
    shot = clocked_shot(fraction, recorded=recorded, basis=basis)
    assert tuple(shot.frame_time_ms(i) - shot.contact_ms() for i in (0, 1)) == pytest.approx(gaps)
    before_s, after_s = (gap / 1000.0 for gap in gaps)
    radius = il.ARC_RADIUS_MM / np.cos(np.deg2rad(il.SWING_PLANE_DEG))
    expected_arc = abs(31.0**2 * 1e6 * gammas[0] * gammas[1] * before_s * after_s / (2 * radius))
    expected_rotation = abs(
        il.MAX_IRON_BLADE_MM * np.deg2rad(il.FACE_CLOSURE_RATE_DEG_S) ** 2 * before_s * after_s / 2
    )
    assert il.bracket_chord_terms_mm(shot, 0, 1) == pytest.approx(
        {"arc_chord_mm": expected_arc, "face_rotation_mm": expected_rotation}
    )


@pytest.mark.parametrize("fraction", [0.4, 0.95, 1.0])
def test_chord_budget_equivalent_uniform_clocks(fraction):
    legacy = clocked_shot(fraction)
    recorded = replace(
        legacy,
        frame_timestamps_ns=(10**18, 10**18 + 1_000_000),
        frame_exposure_us=(200.0, 200.0),
    )
    assert recorded.contact_ms() == pytest.approx(legacy.contact_ms())
    assert il.bracket_chord_terms_mm(legacy, 0, 1) == pytest.approx(
        il.bracket_chord_terms_mm(recorded, 0, 1)
    )
