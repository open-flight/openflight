"""Calibrated reconstruction must share the scalar reference ball's datum."""

import copy

import numpy as np
import pytest

from openflight.camera.ball_flight import BallCandidate, _project
from openflight.camera.calibrated_projection import (
    build_calibrated_camera_model,
    calibrated_camera_model_from_snapshot,
)
from openflight.camera.club_delivery import _pixels_to_world, _velocity_angles
from openflight.camera.geometry_contract import EffectiveCameraGeometryInputs
from openflight.club_arc import HeadPosition, fit_club_arc
from openflight.clubs import ClubType
from tests.camera_helpers import BROWN, calibration_artifact, camera_placement
from tests.test_club_arc import _synthetic_swing


def _scene(surface, radar_horizontal=(0.0, 0.0)):
    model = build_calibrated_camera_model(
        calibration_artifact(
            matrix=[[500.0, 0.0, 320.0], [0.0, 500.0, 200.0], [0.0, 0.0, 1.0]],
            coefficients=dict.fromkeys(BROWN, 0.0),
        ),
        camera_placement(
            enclosure_to_target_lfu=np.eye(3).tolist(),
            camera_origin_lfu=[0.0, 0.0, 0.093],
            radar_origin_lfu=[*radar_horizontal, 0.12],
            reference_pose_deg={"pitch": 0.0, "roll": 0.0},
        ),
        observed_pitch_deg=0.0,
        observed_roll_deg=0.0,
    )
    ball = np.array([radar_horizontal[0], radar_horizontal[1] + 1.5, surface + 0.02135])
    slant = np.linalg.norm(ball - model.radar_origin_lfu)
    geometry = EffectiveCameraGeometryInputs(
        camera_height_m=0.093 - surface,
        radar_height_m=0.12 - surface,
        tee_slant_range_m=slant,
        ball_height_m=0.02135,
        camera_lateral_offset_m=-radar_horizontal[0],
        camera_forward_offset_m=-radar_horizontal[1],
        image_width_px=640,
        image_height_px=400,
        horizontal_pixel_sign=1.0,
        roll_correction_deg=0.0,
        ball_horizontal_output_offset_deg=0.0,
        ball_diameter_m=0.0427,
    ).with_calibrated_model(
        model.snapshot,
        {
            "status": "unverified",
            "reasons": ["synthetic geometry"],
            "mode_profile_sha256": model.snapshot["artifact"]["mode_profile_sha256"],
        },
    )
    return model, geometry, ball


def _pixel(model, point):
    rdf = model.optical_to_world_lfu.T @ (point - model.camera_origin_lfu)
    return np.array([500 * rdf[0] / rdf[2] + 320, 500 * rdf[1] / rdf[2] + 200])


@pytest.mark.parametrize("surface", [0.04, -0.03, 0.0])
@pytest.mark.parametrize("restored", [False, True])
@pytest.mark.parametrize("radar_horizontal", [(0.0, 0.0), (0.025, -0.031)])
def test_calibrated_ball_and_club_reconstruction_share_reference_ball(
    surface,
    restored,
    radar_horizontal,
):
    model, geometry, ball = _scene(surface, radar_horizontal)
    original = copy.deepcopy(geometry.calibrated_model_snapshot)
    if restored:
        geometry = EffectiveCameraGeometryInputs.from_recorded_session(
            {"effective_camera_geometry": geometry.snapshot()}
        )
    pixel = _pixel(model, ball)
    candidate = BallCandidate(pixel[0], pixel[1], 20, 5, 5, 0.8, 0.9, 200)
    ball_geometry = geometry.ball_geometry()
    actual_ball = _project(
        candidate, geometry.tee_slant_range_m, model=(1, 0, np.zeros(3)), geometry=ball_geometry
    )
    delivery = geometry.delivery_geometry()
    actual_head = _pixels_to_world(
        pixel[None], geometry.tee_slant_range_m, ball=None, geometry=delivery
    )[0]
    np.testing.assert_allclose(actual_ball, delivery.ball_position_lfu, atol=1e-12)
    np.testing.assert_allclose(actual_head, delivery.ball_position_lfu[[0, 2, 1]], atol=1e-12)
    assert geometry.calibrated_model_snapshot == original
    derived = geometry.calibrated_model()
    np.testing.assert_allclose(
        derived.radar_origin_lfu - derived.camera_origin_lfu,
        model.radar_origin_lfu - model.camera_origin_lfu,
    )
    np.testing.assert_allclose(derived.optical_to_world_lfu, model.optical_to_world_lfu)
    assert calibrated_camera_model_from_snapshot(derived.snapshot).snapshot == derived.snapshot
    if surface == 0 and radar_horizontal == (0.0, 0.0):
        assert derived.snapshot == original
    else:
        assert derived.origin_basis == "iwr_horizontal_origin_hitting_surface"
        assert derived.snapshot["sha256"] != original["sha256"]


def test_calibrated_datum_translation_preserves_head_velocity_angles():
    model, geometry, ball = _scene(0.04)
    points = np.array([ball + [0.02, -0.04, 0.01], ball + [0.01, -0.02, 0.005]])
    reconstructed = []
    for point in points:
        reconstructed.append(
            _pixels_to_world(
                _pixel(model, point)[None],
                np.linalg.norm(point - model.radar_origin_lfu),
                ball=None,
                geometry=geometry.delivery_geometry(),
            )[0]
        )
    expected_velocity = (points[1] - points[0])[[0, 2, 1]]
    np.testing.assert_allclose(
        _velocity_angles(reconstructed[1] - reconstructed[0]),
        _velocity_angles(expected_velocity),
        atol=1e-10,
    )


@pytest.mark.parametrize("surface", [0.04, -0.03, 0.0])
def test_calibrated_reconstruction_preserves_ball_relative_arc_low_point(surface):
    model, geometry, _ball = _scene(surface, (0.025, -0.031))
    expected_positions, _truth = _synthetic_swing(
        ball=(0.0, 1.5, 0.02135),
        noise_m=0.0,
        n_points=6,
    )
    reconstructed = []
    for position in expected_positions:
        point = np.array(
            [position.lateral_m + 0.025, position.forward_m - 0.031, position.up_m + surface]
        )
        actual = _pixels_to_world(
            _pixel(model, point)[None],
            np.linalg.norm(point - model.radar_origin_lfu),
            ball=None,
            geometry=geometry.delivery_geometry(),
        )[0]
        reconstructed.append(
            HeadPosition(
                t_s=position.t_s,
                lateral_m=actual[0],
                up_m=actual[1],
                forward_m=actual[2],
            )
        )
    ball = geometry.delivery_geometry().ball_position_lfu
    kwargs = dict(
        impact_t_s=0.0,
        club=ClubType.IRON_7,
        position_noise_m=0.0002,
        ball_position=HeadPosition(0.0, ball[0], ball[2], ball[1]),
    )
    expected = fit_club_arc(expected_positions, **kwargs)
    actual = fit_club_arc(reconstructed, **kwargs)
    assert actual.low_point_from_ball_mm is not None
    assert actual.low_point_from_ball_mm == expected.low_point_from_ball_mm


def test_calibrated_accessor_rejects_tampered_original_before_deriving():
    _model, geometry, _ball = _scene(0.04)
    geometry.calibrated_model_snapshot["origins"] = {
        "camera_origin_lfu": [0.0, 0.0, 99.0],
        "radar_origin_lfu": [0.0, 0.0, 99.0],
        "basis": "tampered",
    }
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        geometry.calibrated_model()
