"""The aim is one turn, applied once to every camera horizontal angle, calibrated or not.

Positions from every sensor stay in the unit's own frame; the session's aim (the setup's
target line) is added once to each horizontal angle where it is reported, for the camera
as for the IWR (owner's decision 16D, 17 Nov 2026).

Until then a calibrated camera's angles were taken to be on the target line already and
the aim was skipped for them, while the IWR received it: with the installed placement
(camera boresight declared as the target, the camera's yaw in the housing unmeasured) the
two sensors' horizontal angles differed by the whole aim, 2.07 deg on a session aimed
like 27 Oct 2026, both labelled target_line.

A placement's ``enclosure_to_target_lfu`` describes how the camera sits in the housing
(``YAW_DEG`` here). It is in the camera's rays before the aim, and is not the aim.
"""

import math
from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import ball_flight, ball_launch_fallback as fallback, club_delivery as club
from openflight.camera.calibrated_projection import build_calibrated_camera_model
from tests.camera_helpers import (
    BROWN,
    calibration_artifact,
    camera_placement,
    centred_calibrated_model,
    mode_profile,
)

AIM_DEG = 3.0
YAW_DEG = 7.0
PIXEL = np.array([11.5, 7.0])


def _model_and_expected():
    yaw = math.radians(YAW_DEG)
    alignment = np.array(
        [[math.cos(yaw), math.sin(yaw), 0], [-math.sin(yaw), math.cos(yaw), 0], [0, 0, 1]]
    )
    mount = np.array([[1.0, 0, 0], [0, 0, 1], [0, -1, 0]])
    optical = np.array([(PIXEL[0] - 10) / 30, (PIXEL[1] - 10) / 30, 1.0])
    world = alignment @ mount @ optical
    expected = math.degrees(math.atan2(world[0], world[1]))
    nominal = math.degrees(math.atan2(optical[0], optical[2]))
    artifact = calibration_artifact(
        mode_profile(width=20, height=20),
        matrix=[[30, 0, 10], [0, 30, 10], [0, 0, 1]],
        coefficients=dict.fromkeys(BROWN, 0.0),
    )
    placement = camera_placement(
        enclosure_to_target_lfu=alignment.tolist(), reference_pose_deg={"pitch": 0.0, "roll": 0.0}
    )
    model = build_calibrated_camera_model(
        artifact, placement, observed_pitch_deg=0.0, observed_roll_deg=0.0
    )
    np.testing.assert_allclose(model.rays(PIXEL), world / np.linalg.norm(world), atol=1e-12)
    return model, expected, nominal


@pytest.mark.parametrize(
    "calibrated, offset_deg", [(True, AIM_DEG), (False, AIM_DEG), (True, None), (True, 0.0)]
)
def test_the_fallback_launch_gets_the_aim_once_calibrated_or_not(
    monkeypatch, calibrated, offset_deg
):
    model, target, nominal = _model_and_expected()
    camera = (
        fallback.CalibratedFallbackCamera.from_model(model, origin_lfu=(0, 0, 0.1))
        if calibrated
        else fallback.PinholeCamera(30, 20, 20, 0, origin_lfu=(0, 0, 0.1))
    )
    geometry = fallback.FallbackGeometry(
        camera,
        (10, 10),
        4,
        1.5,
        0,
        "given",
        0,
        "calibrated",
        0,
        0.021,
        None,
        horizontal_offset_deg=offset_deg,
        horizontal_offset_sd_deg=2.0,
        roll_sd_deg=0,
    )
    points = [fallback.TrackPoint(i, i * 0.0035, *PIXEL, 4, 20) for i in (1, 2, 3)]
    monkeypatch.setattr(fallback, "track_launch_ball", lambda *args, **kwargs: points)
    calls = []

    def known_fit(_track, *, camera, **_kwargs):
        calls.append("stubbed_fit_product_no_optimization")
        ray = camera.rays(PIXEL)
        angle = math.degrees(math.atan2(ray[0], ray[1]))
        assert angle == pytest.approx(target if calibrated else nominal)
        return fallback._Fit(10, angle, 30, 0, 0.1, None, (0.2, 0.3, 0.4))

    monkeypatch.setattr(fallback, "fit_launch", known_fit)
    monkeypatch.setattr(fallback, "_systematics", lambda *args: {})
    monkeypatch.setattr(fallback, "rest_highlight_offset", lambda *args: None)
    monkeypatch.setattr(fallback, "_contact_record", lambda *args: None)
    result = fallback.estimate_camera_ball_launch(
        np.zeros((5, 20, 20), dtype=np.uint8),
        np.arange(5, dtype=np.int64) * 3_500_000 + 1,
        exposure_us=298,
        first_post_index=1,
        geometry=geometry,
        ops_radial_mph=None,
    )
    assert calls == ["stubbed_fit_product_no_optimization"]
    assert result.status == "accepted", result.reason
    assert result.uncertainty["horizontal_deg"]["aim"] == 2.0
    assert result.horizontal_sd_deg == pytest.approx(math.hypot(0.3, 2.0))
    from_camera = target if calibrated else nominal
    # the camera's own angle, plus the aim, once; with no aim set, the camera's own angle
    assert result.horizontal_deg == pytest.approx(from_camera + (offset_deg or 0))
    assert result.horizontal_frame == ("unit_boresight" if offset_deg is None else "target_line")
    assert result.horizontal_boresight_deg == pytest.approx(from_camera)


@pytest.mark.parametrize("calibrated", [True, False])
def test_the_club_path_gets_the_aim_once_calibrated_or_not(monkeypatch, calibrated):
    model, target, nominal = _model_and_expected()
    geometry = club.CameraDeliveryGeometry(
        0.1,
        0.05,
        1.5,
        0.021,
        image_width_px=20,
        image_height_px=20,
        calibrated_model=model if calibrated else None,
        horizontal_offset_deg=AIM_DEG,
    )
    ball = SimpleNamespace(x=10.0, y=10.0, diameter_px=12.0, area_px=120)
    monkeypatch.setattr(club, "detect_reference_ball", lambda *args, **kwargs: ball)
    monkeypatch.setattr(club, "_detect_impact_index", lambda *args, **kwargs: 40)
    monkeypatch.setattr(
        club, "_clubhead_pair_tracks", lambda *args, **kwargs: (np.zeros((12, 2, 2)), 5.0)
    )
    monkeypatch.setattr(club, "accepted_range_evidence", lambda evidence: evidence)
    monkeypatch.setattr(
        club,
        "CameraRangeQuery",
        lambda evidence: SimpleNamespace(relative=lambda t: 1.5, diagnostics={}),
    )
    monkeypatch.setattr(club, "_shaft_at_contact", lambda *args, **kwargs: {})
    calls = []

    def known_pair(*args, **kwargs):
        calls.append("stubbed_reconstruction_no_optimization")
        angle = target if calibrated else nominal
        if calibrated:
            ray = kwargs["geometry"].calibrated_model.rays(PIXEL)
            assert math.degrees(math.atan2(ray[0], ray[1])) == pytest.approx(target)
        return club.ApproachPairEstimate(angle, -5, 1, 1, 12)

    monkeypatch.setattr(club, "_delivery_from_feature_pair", known_pair)
    result = club.estimate_chained_delivery(
        np.full((60, 20, 20), 150, dtype=np.uint8),
        np.arange(60, dtype=np.int64) * 2_000_000,
        trigger_index=40,
        range_evidence=SimpleNamespace(status="accepted"),
        geometry=geometry,
        ops_club_speed_mph=80,
    )
    assert calls
    assert result.club_path_deg is not None, result.status
    assert result.club_path_deg == pytest.approx(
        round((target if calibrated else nominal) + AIM_DEG, 2)
    )
    assert result.club_path_frame == "target_line"
    assert result.horizontal_offset_deg == AIM_DEG


@pytest.mark.parametrize("calibrated", [True, False])
def test_the_ball_s_horizontal_launch_gets_the_aim_once_calibrated_or_not(monkeypatch, calibrated):
    model, target, nominal = _model_and_expected()
    angle = target if calibrated else nominal
    direction = np.array([math.sin(math.radians(angle)), math.cos(math.radians(angle)), 0.1])
    velocity = 30 * direction / np.linalg.norm(direction)
    geometry = ball_flight.CameraBallGeometry(
        0.1,
        0.05,
        1.5,
        0.021,
        calibrated_model=model if calibrated else None,
        horizontal_offset_deg=AIM_DEG,
    )
    candidates = [ball_flight.BallCandidate(i, 10, 1, 1, 1, 0.9, 0.9, 220) for i in range(4)]
    positions = [np.array([0.0, 1.5, 0.021]) + velocity * i * 0.0035 for i in range(4)]
    monkeypatch.setattr(
        ball_flight, "_project", lambda candidate, *args, **kwargs: positions[int(candidate.x)]
    )
    calls = []

    def known_velocity(*args):
        calls.append("stubbed_velocity_no_optimization")
        return velocity, 0.0

    monkeypatch.setattr(ball_flight, "_robust_velocity", known_velocity)
    result = ball_flight._path_estimate(
        path=list(enumerate(candidates)),
        frame_indices=list(range(4)),
        timestamps_ns=np.arange(4, dtype=np.int64) * 3_500_000,
        contact_ns=0,
        range_evidence=None,
        ops_ball_speed_mph=30 * ball_flight.MPH_PER_MS,
        iwr_vertical_deg=None,
        model=(30.0, 0.0, np.zeros(3)),
        geometry=geometry,
        thresholds=(0, 0, 0),
        range_query=SimpleNamespace(relative=lambda t: 1.5),
    )
    assert calls == ["stubbed_velocity_no_optimization"]
    assert result is not None
    assert result[1].horizontal_deg == pytest.approx((target if calibrated else nominal) + AIM_DEG)
    assert result[1].window_mad_deg == pytest.approx(0, abs=1e-10)


def test_headtrack_pinhole_still_receives_aim_when_geometry_also_has_a_model(monkeypatch):
    model, _target, nominal = _model_and_expected()
    geometry = club.CameraDeliveryGeometry(
        0.1,
        0.05,
        1.5,
        0.021,
        image_width_px=20,
        image_height_px=20,
        calibrated_model=model,
        horizontal_offset_deg=AIM_DEG,
    )
    calls = []

    def known_headtrack(inputs):
        calls.append("stubbed_headtrack_no_optimization")
        assert inputs.camera.pitch_deg == 0
        return SimpleNamespace(
            status="ok",
            speed_reference={"status": "explicit_contact_model"},
            club_path_deg=nominal,
            attack_angle_deg=-5.0,
            club_path_flag=None,
            attack_angle_flag=None,
            speed_mph=80,
            last_rest_frame=40,
            contact_ns=80_000_000,
            positions=[],
            club_path_sigma_deg=1.0,
            attack_angle_sigma_deg=1.0,
            notes=(),
            to_dict=lambda: {"notes": []},
        )

    monkeypatch.setattr(club, "estimate_head_track", known_headtrack)
    result = club.estimate_chained_delivery(
        np.full((60, 20, 20), 150, dtype=np.uint8),
        np.arange(60, dtype=np.int64) * 2_000_000,
        trigger_index=40,
        range_evidence=None,
        geometry=geometry,
        ops_club_speed_mph=80,
        reference_ball_selected=True,
        reference_ball=None,
        head_track=club.HeadTrackContext(contact_window_ns=None),
    )
    assert calls == ["stubbed_headtrack_no_optimization"]
    assert result.club_path_deg == pytest.approx(round(nominal + AIM_DEG, 2))
    assert result.club_path_frame == "target_line"


def test_legacy_horizontal_only_api_withholds_calibration_before_nominal_projection(monkeypatch):
    model, _target, _nominal = _model_and_expected()
    geometry = ball_flight.CameraBallGeometry(0.1, 0.05, 1.5, 0.021, calibrated_model=model)

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "unsupported calibrated horizontal-only route reached nominal tracking/fit"
        )

    monkeypatch.setattr(ball_flight, "detect_impact_reference_ball", forbidden)
    monkeypatch.setattr(ball_flight, "detect_impact_frame", forbidden)
    monkeypatch.setattr(ball_flight, "_track_launch_ball", forbidden)
    monkeypatch.setattr(ball_flight, "_fit_horizontal_launch", forbidden)
    result = ball_flight.estimate_horizontal_launch(
        np.zeros((10, 400, 640), dtype=np.uint8),
        np.arange(10, dtype=np.int64) * 3_500_000,
        trigger_ns=10_500_000,
        geometry=geometry,
        ops_ball_speed_mph=80,
        vertical_deg=25,
        vertical_source="radar",
    )
    assert result.status == "withheld_calibrated_horizontal_only_unsupported"
    assert result.horizontal_deg is None


def test_the_club_helper_turns_every_path_by_the_aim_and_leaves_them_without_one():
    delivery = club.ChainedDelivery(
        "accepted",
        club_path_deg=10,
        pre_path_deg=20,
        cross_path_deg=30,
        club_path_frame="unit_boresight",
    )
    aimed = club._in_output_frame(delivery, AIM_DEG)
    assert (aimed.club_path_deg, aimed.pre_path_deg, aimed.cross_path_deg) == (13, 23, 33)
    assert aimed.club_path_frame == "target_line"
    assert club._in_output_frame(delivery, None) is delivery
    # no way to mark a reconstruction as on the target line already
    with pytest.raises(TypeError):
        club._in_output_frame(delivery, None, already_target=True)  # pylint: disable=unexpected-keyword-arg


@pytest.mark.parametrize("calibrated", [True, False])
def test_with_no_aim_set_the_ball_s_horizontal_is_from_the_unit_boresight_calibrated_or_not(
    monkeypatch, calibrated
):
    model = centred_calibrated_model(610, 640, 400)
    geometry = ball_flight.CameraBallGeometry(
        0.1,
        0.05,
        1.5,
        0.021,
        calibrated_model=model if calibrated else None,
        horizontal_offset_deg=None,
    )
    anchor = SimpleNamespace(x=320.0, y=250.0, diameter_px=14.0, area_px=150)
    monkeypatch.setattr(ball_flight, "_select_reference_ball", lambda *args, **kwargs: (anchor, {}))
    monkeypatch.setattr(
        ball_flight, "_checked_camera_model", lambda *args: ((610.0, 0.0, np.zeros(3)), None)
    )
    monkeypatch.setattr(
        ball_flight,
        "camera_contact_time",
        lambda *args, **kwargs: SimpleNamespace(contact_ns=0, impact_frame=0),
    )
    monkeypatch.setattr(ball_flight, "accepted_range_evidence", lambda evidence: evidence)
    monkeypatch.setattr(
        ball_flight, "CameraRangeQuery", lambda evidence: SimpleNamespace(diagnostics={})
    )
    monkeypatch.setattr(ball_flight, "_candidates", lambda *args, **kwargs: [])
    monkeypatch.setattr(ball_flight, "_pixel_paths", lambda *args, **kwargs: [[(0, object())]])
    monkeypatch.setattr(ball_flight, "_clean_launch_path", lambda path, *args: path)
    calls = []

    def known_path(**kwargs):
        calls.append("stubbed_path_no_optimization")
        return 1.0, ball_flight._PathEstimate(10.0, 20.0, 80.0, 0.0, 0.0, 0.0, 0.0, 4, 1, 4)

    monkeypatch.setattr(ball_flight, "_path_estimate", known_path)
    result = ball_flight.estimate_camera_ball_flight(
        np.zeros((10, 400, 640), dtype=np.uint8),
        np.arange(10, dtype=np.int64) * 3_500_000,
        trigger_ns=0,
        range_evidence=SimpleNamespace(status="accepted"),
        geometry=geometry,
        ops_ball_speed_mph=80,
    )
    assert calls == ["stubbed_path_no_optimization"] * 27
    assert result.status == "accepted"
    assert result.horizontal_deg == 10
    # a calibrated camera does not make an angle a target-line angle: an aim does
    assert result.horizontal_frame == "unit_boresight"
