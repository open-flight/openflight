"""Each shot's own solved height reaches every consumer of that shot (owner, 17 Nov).

Heights are above the hitting surface: the lens and the radar move down by the solved
surface height (the radar may go below it) and the ball's centre stays one radius up.
The IWR's floor bounce is modelled off the lower of the base and the surface.

The ball may be on a mat, a tee or uneven ground and the next ball somewhere else, so a
shot's heights come from that shot alone and travel on the shot. A shot never takes
another shot's height or the setup's, and never rewrites anything session-wide. (Until
17 Nov a session aggregate was put in force for every later shot; the first shot of the
27 Oct session ran 28 mm and about 0.9 deg of IWR launch wrong.)
"""

from __future__ import annotations

import math
from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pytest
from camera_helpers import centred_calibrated_model

from openflight import server, surface_height as sh
from openflight.camera.capture_runtime import CameraCaptureSettings
from openflight.camera.geometry_contract import EffectiveCameraGeometryInputs
from openflight.iwr6843.calibration import Calibration
from openflight.iwr6843.runtime import IWR6843Runtime
from openflight.launch_monitor import Shot
from openflight.rig_geometry import RigGeometry, camera_rdf_offset_to_target_lfu

RIG = RigGeometry.from_json("config/enclosure_v3_rig_geometry.json")
ENCLOSURE = RIG.enclosure_setup()
LENS = ENCLOSURE.camera_mount_height_m
RADAR = ENCLOSURE.radar_height_m
RADIUS = server.BALL_RADIUS_M
SIZE = (1280, 800)
TILT = 10.0


def _calibration(radar_m=RADAR, ball_m=RADIUS, depth_m=0.0):
    calibration = Calibration.identity()
    calibration.meta["radar_height_m"] = radar_m
    calibration.tee_ball_height_m = ball_m
    calibration.tilt_rad = math.radians(TILT)
    calibration.tee_range_m = 1.6
    calibration.antennas = server._antenna_layout(radar_m, ENCLOSURE.iwr_board_rotation_deg, TILT)
    calibration.reflecting_plane_depth_m = depth_m
    return calibration


# --- the camera geometry contract: a radar below the surface is a valid geometry ----


def test_the_camera_geometry_accepts_a_radar_below_the_hitting_surface():
    camera = {
        "mount_height_m": LENS - 0.068,
        "lateral_offset_m": 0.0,
        "forward_offset_m": 0.031,
        "width": 1280,
        "height": 800,
    }
    geometry = EffectiveCameraGeometryInputs.from_live(
        camera, _calibration(RADAR - 0.068, RADIUS, 0.068)
    )

    assert geometry.radar_height_m == pytest.approx(RADAR - 0.068)
    assert geometry.camera_height_m == pytest.approx(LENS - 0.068)


# --- the kiosk: each shot's own solve, on the shot, for every consumer ------------------


@pytest.fixture(name="kiosk")
def _kiosk(monkeypatch):
    calibration = _calibration()
    iwr = IWR6843Runtime(capture_monitor=None, calibration=calibration, net_range_m=4.6)
    monkeypatch.setattr(server, "iwr6843_runtime", iwr)
    monkeypatch.setattr(server, "iwr6843_runtime_config", {"enabled": True})
    monkeypatch.setattr(
        server,
        "camera_capture_runtime",
        SimpleNamespace(settings=CameraCaptureSettings(width=SIZE[0], height=SIZE[1])),
    )
    monkeypatch.setattr(
        server,
        "camera_capture_config",
        {
            "enabled": True,
            "mount_height_m": LENS,
            "width": SIZE[0],
            "height": SIZE[1],
            "lateral_offset_m": 0.0,
            "forward_offset_m": 0.031,
        },
    )
    monkeypatch.setattr(server, "rig_geometry", RIG)
    monkeypatch.setattr(server, "rig_geometry_config", {"enabled": True})
    monkeypatch.setattr(server, "camera_ball_box_px", (300, 300, 980, 680))
    monkeypatch.setattr(server, "surface_height_contributions", [])
    monkeypatch.setattr(server, "shot_processing_pending", lambda: False)
    monkeypatch.setattr(server, "get_session_logger", lambda: None)
    monkeypatch.setattr(server, "setup_handoff_config", {"tee_range": None, "scene": None})
    server.init_setup_handoff(
        SimpleNamespace(
            iwr6843_ball_height_m=RADIUS,
            camera_vertical_offset_deg=None,
            camera_vertical_offset_source=None,
        ),
        ENCLOSURE,
    )
    # the camera's pitch from its LIS3DH and the rig: level; no roll
    monkeypatch.setattr(server, "_lis3dh_camera_pitch", lambda _inclinometer: 0.0)
    monkeypatch.setattr(server, "_swing_roll_correction_deg", lambda _shot: 0.0)
    return SimpleNamespace(iwr=iwr)


def _focal():
    return server._mode_focal(SIZE[0])[0]


def _shot_seen(
    surface_m, number=1, *, forward_m=1.7, label="measured", diameter_scale=1.0, right_m=0.0
):
    """A shot whose resting ball and IWR launch range put the surface this high, the ball
    ``right_m`` to the right of the lens."""
    focal = _focal()
    lens = np.array([0.0, 0.0, LENS])
    radar = lens + np.asarray(camera_rdf_offset_to_target_lfu(RIG.iwr_origin_mm))
    ball = np.array([right_m, forward_m, surface_m + RADIUS])
    rel = ball - lens
    distance = float(np.linalg.norm(rel))
    shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now(), mode="kiosk")
    shot.shot_number = number
    shot.ball_range_m = float(np.linalg.norm(ball - radar))
    shot.ball_range_uncertainty_m = 0.002
    shot.ball_range_source = "iwr_post_impact"
    shot.ball_range_label = label
    archive = {
        "frames": np.zeros((1, SIZE[1], SIZE[0]), dtype=np.uint8),
        server.SURFACE_RESTING_BALL_KEY: {
            "x_px": SIZE[0] / 2.0 + focal * rel[0] / rel[1],
            "y_px": SIZE[1] / 2.0 - focal * rel[2] / rel[1],
            "diameter_px": diameter_scale * focal * 2 * RADIUS / distance,
        },
    }
    return shot, archive


def _precise(monkeypatch):
    """A calibrated camera pointing: the solve's sigma is inside the bound."""
    model = centred_calibrated_model(_focal(), *SIZE)
    monkeypatch.setattr(server, "_shot_calibrated_camera", lambda *_args: (model, None, None))
    monkeypatch.setattr(server, "_calibrated_lis3dh_pitch", lambda _inclinometer: 0.0)


def test_a_shot_s_own_solve_puts_its_heights_on_the_shot(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.068)

    server._solve_surface_height(shot, archive)

    lens, radar = LENS - 0.068, RADAR - 0.068
    record = shot.scene_heights
    assert record["shot_solve"]["status"] == "solved"
    assert record["shot_solve"]["surface_height_m"] == pytest.approx(0.068, abs=0.001)
    assert record["in_force"]["source"] == sh.SOLVED_PER_SHOT
    assert record["in_force"]["height_assumed"] is False
    # the camera's geometry for this shot (fusion, the range chain, the camera fallback)
    assert server._shot_camera_config(shot)["mount_height_m"] == pytest.approx(lens, abs=0.001)
    # this shot's IWR calibration: radar below the hitting surface, ball one radius up
    calibration = server.shot_iwr_calibration(shot)
    assert calibration.radar_height_m == pytest.approx(radar, abs=0.001)
    assert calibration.radar_height_m < 0.0
    assert calibration.tee_ball_height_m == pytest.approx(RADIUS)
    assert calibration.reflecting_plane_depth_m == pytest.approx(0.068, abs=0.001)
    assert calibration.antennas.phase_centre_height_m(calibration.tilt_rad) == pytest.approx(
        radar, abs=0.001
    )


def test_a_shot_s_solve_rewrites_nothing_session_wide(kiosk, monkeypatch):
    _precise(monkeypatch)
    scene_before = dict(server.setup_handoff_config["scene"])
    shot, archive = _shot_seen(0.068)

    server._solve_surface_height(shot, archive)

    assert shot.scene_heights["in_force"]["source"] == sh.SOLVED_PER_SHOT
    assert server.camera_capture_config["mount_height_m"] == pytest.approx(LENS)
    assert kiosk.iwr.calibration.radar_height_m == pytest.approx(RADAR)
    assert kiosk.iwr.calibration.reflecting_plane_depth_m == 0.0
    assert server.setup_handoff_config["scene"] == scene_before
    assert "solved_camera_height" not in server.rig_geometry_config
    assert server.surface_height_contributions == []


def test_the_fusion_geometry_and_the_scene_calibration_read_the_shot_s_own_heights(
    kiosk, monkeypatch
):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.068)
    server._solve_surface_height(shot, archive)

    geometry = EffectiveCameraGeometryInputs.from_live(
        server._shot_camera_config(shot), server.shot_iwr_calibration(shot)
    )
    assert geometry.camera_height_m == pytest.approx(LENS - 0.068, abs=0.001)
    assert geometry.radar_height_m == pytest.approx(RADAR - 0.068, abs=0.001)
    assert geometry.ball_height_m == pytest.approx(RADIUS)

    # a unit with no IWR runtime takes the same shot's heights
    monkeypatch.setattr(server, "iwr6843_runtime", None)
    scene = server._scene_calibration(shot)
    assert scene.radar_height_m == pytest.approx(RADAR - 0.068, abs=0.001)
    assert scene.tee_ball_height_m == pytest.approx(RADIUS)


def test_the_shot_record_carries_the_heights_impact_location_uses(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.068)
    server._solve_surface_height(shot, archive)

    recorded = shot.to_dict()["scene_heights"]
    assert recorded["in_force"]["lens_height_m"] == pytest.approx(LENS - 0.068, abs=0.001)


def test_a_later_shot_never_takes_an_earlier_shot_s_height(kiosk, monkeypatch):
    _precise(monkeypatch)
    mat, archive = _shot_seen(0.066, 1)
    server._solve_surface_height(mat, archive)
    floor, archive = _shot_seen(0.0, 2, forward_m=1.9)

    server._solve_surface_height(floor, archive)

    record = floor.scene_heights
    assert record["in_force"]["source"] == sh.SOLVED_PER_SHOT
    assert record["in_force"]["surface_height_above_base_m"] == pytest.approx(0.0, abs=0.001)
    assert record["session"]["status"] == "not_combined"
    # this shot's own radar fit takes this shot's own heights
    assert record["iwr_lcmf_used"]["source"] == sh.SOLVED_PER_SHOT
    assert record["iwr_lcmf_used"]["radar_height_m"] == pytest.approx(RADAR, abs=0.001)
    assert server.shot_iwr_calibration(floor).radar_height_m == pytest.approx(RADAR, abs=0.001)
    # and the earlier shot keeps its own
    assert server.shot_iwr_calibration(mat).radar_height_m == pytest.approx(
        RADAR - 0.066, abs=0.001
    )


@pytest.mark.parametrize(
    "order",
    [(0, 1, 2), (2, 1, 0), (1, 2, 0), (1, 0, 2)],
    ids=lambda order: "-".join(map(str, order)),
)
def test_a_floor_a_mat_and_a_tee_in_any_order_each_get_their_own_height(kiosk, monkeypatch, order):
    _precise(monkeypatch)
    surfaces = (0.0, 0.0254, 0.045)
    solved = {}

    for number, index in enumerate(order, 1):
        shot, archive = _shot_seen(surfaces[index], number, forward_m=1.7 + 0.2 * index)
        server._solve_surface_height(shot, archive)
        solved[index] = shot

    for index, surface in enumerate(surfaces):
        heights = solved[index].scene_heights["in_force"]
        assert heights["source"] == sh.SOLVED_PER_SHOT
        assert heights["surface_height_above_base_m"] == pytest.approx(surface, abs=0.001)
        assert server.shot_iwr_calibration(solved[index]).radar_height_m == pytest.approx(
            RADAR - surface, abs=0.001
        )


def test_an_estimated_range_solves_with_its_label_and_sigma(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.068, label="estimated")
    shot.ball_range_uncertainty_m = 0.12

    server._solve_surface_height(shot, archive)

    solve = shot.scene_heights["shot_solve"]
    assert solve["status"] == "solved"
    assert solve["surface_height_m"] == pytest.approx(0.068, abs=0.002)
    assert solve["inputs"]["range_label"] == "estimated"
    assert solve["inputs"]["range_sigma_m"] == 0.12


def test_a_shot_that_cannot_solve_assumes_the_unit_s_ground_and_says_so(kiosk):
    shot, archive = _shot_seen(0.068, label="iwr_partial")

    server._solve_surface_height(shot, archive)

    record = shot.scene_heights
    assert record["shot_solve"]["reason_code"] == "range_label_not_measured"
    assert record["in_force"]["source"] == sh.ASSUMED_UNIT_GROUND
    assert record["in_force"]["height_assumed"] is True
    assert "range_label_not_measured" in record["in_force"]["reason"]
    assert server._shot_camera_config(shot)["mount_height_m"] == pytest.approx(LENS)
    calibration = server.shot_iwr_calibration(shot)
    assert calibration.radar_height_m == pytest.approx(RADAR)
    assert calibration.reflecting_plane_depth_m == 0.0


def test_a_wrong_object_never_moves_the_heights(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.068, diameter_scale=0.5)

    server._solve_surface_height(shot, archive)

    assert shot.scene_heights["shot_solve"]["reason_code"] == "ball_size_disagrees_with_range"
    assert shot.scene_heights["in_force"]["source"] == sh.ASSUMED_UNIT_GROUND
    assert server._shot_camera_config(shot)["mount_height_m"] == pytest.approx(LENS)


def test_an_uncalibrated_camera_cannot_solve_and_assumes_the_unit_s_ground(kiosk, monkeypatch):
    monkeypatch.setattr(server, "camera_calibration_set", None)
    shot, archive = _shot_seen(0.020)

    server._solve_surface_height(shot, archive)

    record = shot.scene_heights
    assert record["shot_solve"]["reason_code"] == "uncalibrated_camera_geometry"
    assert record["in_force"]["source"] == sh.ASSUMED_UNIT_GROUND
    assert record["in_force"]["height_assumed"] is True
    assert server._shot_camera_config(shot)["mount_height_m"] == pytest.approx(LENS)


def test_a_mock_shot_is_never_solved(kiosk):
    shot, archive = _shot_seen(0.068)
    shot.mode = "mock"

    server._solve_surface_height(shot, archive)

    assert shot.scene_heights is None
    assert server.surface_height_contributions == []


def _setup_solved_60_mm():
    server.apply_setup_scene(
        {
            "state": "set",
            "lens_height_m": LENS - 0.060,
            "uncertainty_m": 0.01,
            "source": "radar_solved",
        }
    )


def test_the_setup_s_solve_never_reaches_a_shot_that_solved_its_own(kiosk, monkeypatch):
    _precise(monkeypatch)
    _setup_solved_60_mm()
    assert server.setup_handoff_config["scene"]["lens_height_used_source"] == "radar_solved"
    shot, archive = _shot_seen(0.020, 1)

    server._solve_surface_height(shot, archive)

    record = shot.scene_heights
    assert record["session"]["status"] == "not_combined"
    assert record["in_force"]["source"] == sh.SOLVED_PER_SHOT
    assert record["in_force"]["surface_height_above_base_m"] == pytest.approx(0.020, abs=0.001)
    # the setup's own record is still the setup's
    assert server.setup_handoff_config["scene"]["lens_height_used_source"] == "radar_solved"

    server.apply_setup_scene(None)

    assert server.surface_height_contributions == []
    assert server.setup_handoff_config["scene"]["lens_height_used_source"] == sh.RIG_NOMINAL
    assert kiosk.iwr.calibration.radar_height_m == pytest.approx(RADAR)


def test_a_shot_that_cannot_solve_does_not_take_the_setup_s_surface_either(kiosk, monkeypatch):
    # the setup's ball was on something 60 mm up; this shot's ball may be anywhere
    monkeypatch.setattr(server, "camera_calibration_set", None)
    _setup_solved_60_mm()
    shot, archive = _shot_seen(0.068)

    server._solve_surface_height(shot, archive)

    record = shot.scene_heights
    assert record["shot_solve"]["reason_code"] == "uncalibrated_camera_geometry"
    assert "no camera calibration" in record["shot_solve"]["inputs"]["nominal_reason"]
    assert record["in_force"]["source"] == sh.ASSUMED_UNIT_GROUND
    assert record["in_force"]["surface_height_above_base_m"] == 0.0
    assert server._shot_camera_config(shot)["mount_height_m"] == pytest.approx(LENS)
    assert server.shot_iwr_calibration(shot).radar_height_m == pytest.approx(RADAR)


def test_a_shot_s_ball_is_solved_before_its_own_radar_fit_and_camera_stages(monkeypatch):
    order = []
    monkeypatch.setattr(server, "camera_capture_runtime", None)
    monkeypatch.setattr(server, "kld7_vertical", None)
    monkeypatch.setattr(server, "kld7_horizontal", None)
    monkeypatch.setattr(server, "get_session_logger", lambda: None)
    for name in (
        "_shot_ball_context",
        "_snapshot_inclinometer_for_shot",
        "_record_ball_reference_check",
        "_attach_camera_replay",
    ):
        monkeypatch.setattr(server, name, lambda *_args: None)
    monkeypatch.setattr(server, "_process_iwr6843_angle", lambda *_args: order.append("iwr6843"))
    monkeypatch.setattr(
        server, "_solve_surface_height", lambda *_args: order.append("surface_height")
    )
    monkeypatch.setattr(
        server, "_fuse_camera_measurements", lambda *_args: order.append("camera_fusion")
    )
    shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now(), mode="kiosk")

    server._enrich_shot_from_optional_hardware(shot)

    assert order == ["surface_height", "iwr6843", "camera_fusion"]


# --- the calibrated camera for the clip's mode ----------------------------------------


def test_with_the_mode_s_calibration_loaded_the_kiosk_solves_on_the_calibrated_camera(
    kiosk, monkeypatch
):
    from pathlib import Path  # noqa: PLC0415

    from openflight.camera.calibrated_projection import load_calibration_dir  # noqa: PLC0415

    directory = Path(__file__).resolve().parents[1] / "config" / "camera-calibration" / "6mm"
    loaded = load_calibration_dir(
        directory, rig_params_sha256=RIG.snapshot()["sha256"], iwr_offset_mm=RIG.iwr_offset_mm
    )
    monkeypatch.setattr(server, "camera_calibration_set", loaded)
    monkeypatch.setattr(server, "camera_lens", None)
    shot, archive = _shot_seen(0.038, forward_m=1.8)
    shot.inclinometer = {
        "applied_to": ["camera"],
        "calibrated_pitch_deg": 1.574,
        "x_g": 0.0,
        "y_g": 0.0,
        "z_g": 1.0,
    }

    solve = server._shot_surface_solve(shot, archive)  # pylint: disable=protected-access

    assert solve["inputs"]["principal_point"] == "calibrated"
    assert solve["inputs"]["pitch_basis"] == "lis3dh_through_the_placement"
    assert solve["inputs"]["pitch_deg"] == pytest.approx(1.574)
    assert solve["inputs"]["calibration_pair"]["mode"] == "1280x800"
    assert solve["inputs"]["angular_sigma_deg"] == sh.CALIBRATED_ANGULAR_SIGMA_DEG
    assert solve["inputs"]["nominal_reason"] is None


def test_without_a_calibration_the_kiosk_solve_says_image_centre(kiosk, monkeypatch):
    monkeypatch.setattr(server, "camera_calibration_set", None)
    shot, archive = _shot_seen(0.038)

    solve = server._shot_surface_solve(shot, archive)  # pylint: disable=protected-access

    assert solve["status"] == "refused"
    assert solve["inputs"]["principal_point"] == "image_centre"
    assert solve["inputs"]["calibration_pair"] is None
    assert solve["inputs"]["angular_sigma_deg"] == sh.UNCALIBRATED_ANGULAR_SIGMA_DEG
    assert "no camera calibration" in solve["inputs"]["nominal_reason"]


# --- edge cases: wherever a shot's ball may be, and whatever a shot may lack -------------


@pytest.mark.parametrize(
    "surface_m", [0.060, 0.0254, 0.0, -0.030], ids=["tee", "mat", "floor", "downhill"]
)
def test_the_radar_fit_s_geometry_is_valid_wherever_the_shot_s_ball_rests(
    kiosk, monkeypatch, surface_m
):
    from openflight.iwr6843 import lcmf  # noqa: PLC0415

    _precise(monkeypatch)
    shot, archive = _shot_seen(surface_m)
    server._solve_surface_height(shot, archive)

    geometry = lcmf._model_geometry(  # pylint: disable=protected-access
        server.shot_iwr_calibration(shot), ball_speed_mph=100.0, tx_order="normal", tdm_tau_s=1e-4
    )

    # heights above the plane the floor bounce comes off: the lower of the ground the
    # unit stands on and what the ball rests on
    low = min(0.0, surface_m)
    assert geometry["phase_centre_height_m"] > 0.0
    assert geometry["phase_centre_height_m"] == pytest.approx(RADAR - low, abs=0.002)
    assert geometry["ball_height_m"] == pytest.approx(surface_m + RADIUS - low, abs=0.002)


def _expect_assumed(shot, code):
    record = shot.scene_heights
    assert record["shot_solve"]["status"] == "refused"
    assert record["shot_solve"]["reason_code"] == code
    assert record["in_force"]["source"] == sh.ASSUMED_UNIT_GROUND
    assert record["in_force"]["height_assumed"] is True
    assert code in record["in_force"]["reason"]
    assert server.shot_iwr_calibration(shot).radar_height_m == pytest.approx(RADAR)
    assert server._shot_camera_config(shot)["mount_height_m"] == pytest.approx(LENS)


def test_a_shot_with_no_resting_ball_assumes_the_unit_s_ground(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.0254)
    monkeypatch.setattr(server, "_shot_resting_ball", lambda _archive: None)

    server._solve_surface_height(shot, archive)

    _expect_assumed(shot, "no_resting_ball")


def test_a_shot_with_no_gravity_reading_assumes_the_unit_s_ground(kiosk, monkeypatch):
    _precise(monkeypatch)
    monkeypatch.setattr(server, "_calibrated_lis3dh_pitch", lambda _inclinometer: None)
    shot, archive = _shot_seen(0.0254)

    server._solve_surface_height(shot, archive)

    _expect_assumed(shot, "no_camera_pitch")


def test_a_shot_with_no_range_of_its_own_assumes_the_unit_s_ground(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.0254)
    shot.ball_range_m = shot.ball_range_source = shot.ball_range_label = None

    server._solve_surface_height(shot, archive)

    _expect_assumed(shot, "no_iwr_range")


def test_a_ball_whose_size_has_no_rim_support_assumes_the_unit_s_ground(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.0254)
    archive[server.SURFACE_RESTING_BALL_KEY]["diameter_support"] = "no_rim"

    server._solve_surface_height(shot, archive)

    _expect_assumed(shot, "resting_ball_size_without_rim_support")


def test_the_tee_the_camera_located_before_the_iwr_solves_the_shot_s_own_ball(kiosk, monkeypatch):
    # the live order: the camera locates the tee, the ball is solved, then the IWR fits
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.0254)
    shot.input_sources = {
        "camera_launch_range": {
            "status": "measured_from_size",
            "range_m": shot.ball_range_m,
            "uncertainty_m": 0.05,
            "source": "camera_resting_ball",
            "camera_source": "calibrated_model",
        }
    }
    shot.ball_range_m = shot.ball_range_source = shot.ball_range_label = None
    shot.ball_range_uncertainty_m = None

    server._solve_surface_height(shot, archive)

    solve = shot.scene_heights["shot_solve"]
    assert solve["status"] == "solved"
    assert solve["surface_height_m"] == pytest.approx(0.0254, abs=0.002)
    assert solve["inputs"]["range_source"] == "camera_resting_ball"
    assert solve["inputs"]["range_label"] == "estimated"
    assert solve["inputs"]["range_sigma_m"] == 0.05
    assert shot.scene_heights["in_force"]["source"] == sh.SOLVED_PER_SHOT


def test_a_half_hidden_ball_still_solves_with_a_wider_sigma(kiosk, monkeypatch):
    # a one-sided rim widens the located tee's range, never the answer it centres on
    _precise(monkeypatch)
    clear, archive = _shot_seen(0.0254, 1)
    server._solve_surface_height(clear, archive)
    hidden, archive = _shot_seen(0.0254, 2)
    hidden.ball_range_uncertainty_m = 0.36
    hidden.ball_range_label = "estimated"
    archive[server.SURFACE_RESTING_BALL_KEY]["diameter_support"] = "one_sided"

    server._solve_surface_height(hidden, archive)

    wide, tight = hidden.scene_heights["in_force"], clear.scene_heights["in_force"]
    assert wide["source"] == sh.SOLVED_PER_SHOT
    assert wide["surface_height_above_base_m"] == pytest.approx(0.0254, abs=0.002)
    assert wide["surface_height_sigma_m"] > tight["surface_height_sigma_m"]
