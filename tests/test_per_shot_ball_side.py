"""Each shot's ball is placed sideways from that shot alone (owner, 17 Nov 2026).

The ball's side offset (right + or left - of the IWR's axis) was measured once, at setup,
and used for every shot: the IWR fit's ``lateral_tee_offset_m``, the camera geometry's
``ball_lateral_offset_m`` and the full ball speed's ``tee_side_offset_m``. On the 27 Oct
2026 session the setup's value was -64 mm and the four shots' own balls sat at -83, +154,
+213 and +150 mm: three of four were placed 210 to 280 mm (6 to 7 deg) wrong.

Now the shot's own ball point (``unit_frame``, ``ball_from_lens_m``) gives it. A shot that
placed no ball point keeps the setup's value, as before.

Edge cases pinned here (written before the code, decision 12A):
- a ball right, left and dead ahead of the IWR; the offset is from the IWR's range origin,
  not from the lens;
- the same ball on the ground and on a mat; near and far;
- two shots with different balls, in either order; the session's values never rewritten;
- a shot with no solve; a record from before the ball point; a setup that measured none;
- the setup says one side and the shot's own ball is on the other;
- the label of the range that placed the ball (measured, estimated, experimental).

The full ball speed's half is in ``test_per_shot_ball_side_full_speed`` (Part E).
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_iwr_model_age import _fit
from test_surface_height_wiring import RIG, TILT, _kiosk, _precise, _shot_seen

from openflight import server, unit_frame
from openflight.camera import geometry_contract
from openflight.camera.geometry_contract import EffectiveCameraGeometryInputs

kiosk = _kiosk
IWR_RIGHT_M = float(unit_frame.UnitFrame.from_rig(RIG).iwr_m[0])
SETUP_SIDE_M = -0.0635


def _solved(right_m, *, surface_m=0.0254, number=1, monkeypatch, **seen):
    _precise(monkeypatch)
    shot, archive = _shot_seen(surface_m, number, right_m=right_m, **seen)
    server._solve_surface_height(shot, archive)
    assert shot.scene_heights["in_force"]["height_assumed"] is False
    return shot


def _setup_side(monkeypatch, side_m=SETUP_SIDE_M):
    """A setup that measured the ball's side offset and put it in force for the session."""
    kiosk_iwr = server.iwr6843_runtime
    kiosk_iwr.calibration = replace(kiosk_iwr.calibration, lateral_tee_offset_m=side_m)
    monkeypatch.setitem(server.camera_capture_config, "tee_side_offset_m", side_m)
    scene = dict(server.setup_handoff_config.get("scene") or {})
    scene["tee_side_offset_m"] = side_m
    monkeypatch.setitem(server.setup_handoff_config, "scene", scene)


# The offset itself.


@pytest.mark.parametrize("right_m", [0.154, -0.083, 0.0])
def test_a_shot_s_side_offset_is_its_own_ball_from_the_iwr(kiosk, monkeypatch, right_m):
    shot = _solved(right_m, monkeypatch=monkeypatch)

    # from the IWR's range origin, which is 1.9 mm left of the lens on this rig
    assert server._shot_ball_side_offset_m(shot) == pytest.approx(right_m - IWR_RIGHT_M, abs=5e-4)


@pytest.mark.parametrize("surface_m", [0.0, 0.0254, 0.068])
def test_the_side_offset_does_not_depend_on_what_the_ball_rests_on(kiosk, monkeypatch, surface_m):
    shot = _solved(0.154, surface_m=surface_m, monkeypatch=monkeypatch)

    assert server._shot_ball_side_offset_m(shot) == pytest.approx(0.154 - IWR_RIGHT_M, abs=5e-4)


@pytest.mark.parametrize("forward_m", [1.5, 2.3])
def test_the_side_offset_is_right_near_and_far(kiosk, monkeypatch, forward_m):
    shot = _solved(0.154, forward_m=forward_m, monkeypatch=monkeypatch)

    assert server._shot_ball_side_offset_m(shot) == pytest.approx(0.154 - IWR_RIGHT_M, abs=5e-4)


def test_a_shot_with_no_solve_has_no_side_offset_of_its_own(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, _archive = _shot_seen(0.0254, right_m=0.154)

    server._solve_surface_height(shot, None)

    assert shot.scene_heights["in_force"]["height_assumed"] is True
    assert server._shot_ball_side_offset_m(shot) is None


def test_a_record_from_before_the_ball_point_has_no_side_offset_of_its_own(kiosk, monkeypatch):
    shot = _solved(0.154, monkeypatch=monkeypatch)
    del shot.scene_heights["in_force"]["ball_from_lens_m"]

    assert server._shot_ball_side_offset_m(shot) is None


# Every consumer of the shot takes it.


def test_the_shot_s_iwr_fit_is_given_its_own_ball_s_side(kiosk, monkeypatch):
    _setup_side(monkeypatch)
    shot = _solved(0.154, monkeypatch=monkeypatch)

    calibration = server.shot_iwr_calibration(shot)

    assert calibration.lateral_tee_offset_m == pytest.approx(0.154 - IWR_RIGHT_M, abs=5e-4)
    # the session's calibration keeps the setup's value
    assert kiosk.iwr.calibration.lateral_tee_offset_m == SETUP_SIDE_M


def test_the_shot_s_camera_geometry_is_given_its_own_ball_s_side(kiosk, monkeypatch):
    _setup_side(monkeypatch)
    shot = _solved(0.154, monkeypatch=monkeypatch)

    config = server._shot_camera_config(shot)
    geometry = EffectiveCameraGeometryInputs.from_live(config, server.shot_iwr_calibration(shot))

    assert config["tee_side_offset_m"] == pytest.approx(0.154 - IWR_RIGHT_M, abs=5e-4)
    assert geometry.ball_lateral_offset_m == pytest.approx(0.154 - IWR_RIGHT_M, abs=5e-4)
    assert geometry.ball_lateral_offset_source == geometry_contract.TEE_LATERAL_SHOT
    assert geometry.snapshot()["assumptions"]["tee_lateral_position"] == "shot_ball_point"
    # the session's camera config keeps the setup's value
    assert server.camera_capture_config["tee_side_offset_m"] == SETUP_SIDE_M


def test_two_shots_each_take_their_own_ball_in_either_order(kiosk, monkeypatch):
    _setup_side(monkeypatch)
    for order in ((0.154, -0.083), (-0.083, 0.154)):
        shots = [
            _solved(right_m, number=number, monkeypatch=monkeypatch)
            for number, right_m in enumerate(order, start=1)
        ]
        for shot, right_m in zip(shots, order):
            assert server.shot_iwr_calibration(shot).lateral_tee_offset_m == pytest.approx(
                right_m - IWR_RIGHT_M, abs=5e-4
            )
            assert server._shot_camera_config(shot)["tee_side_offset_m"] == pytest.approx(
                right_m - IWR_RIGHT_M, abs=5e-4
            )
    assert kiosk.iwr.calibration.lateral_tee_offset_m == SETUP_SIDE_M


# A shot that placed no ball point keeps the setup's value.


def test_a_shot_with_no_solve_keeps_the_setup_s_side(kiosk, monkeypatch):
    _setup_side(monkeypatch)
    _precise(monkeypatch)
    shot, _archive = _shot_seen(0.0254, right_m=0.154)
    server._solve_surface_height(shot, None)

    config = server._shot_camera_config(shot)
    geometry = EffectiveCameraGeometryInputs.from_live(config, server.shot_iwr_calibration(shot))

    assert server.shot_iwr_calibration(shot).lateral_tee_offset_m == SETUP_SIDE_M
    assert config["tee_side_offset_m"] == SETUP_SIDE_M
    assert geometry.ball_lateral_offset_source == geometry_contract.TEE_LATERAL_MEASURED


def test_with_no_setup_side_and_no_ball_point_nothing_is_assumed(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, _archive = _shot_seen(0.0254, right_m=0.154)
    server._solve_surface_height(shot, None)

    assert "tee_side_offset_m" not in server._shot_camera_config(shot)


# The label of the range that placed the ball rides on the shot's record.


@pytest.mark.parametrize("range_label", ["measured", "estimated"])
def test_the_shot_s_record_says_which_range_placed_its_ball(kiosk, monkeypatch, range_label):
    shot = _solved(0.154, label=range_label, monkeypatch=monkeypatch)

    assert shot.scene_heights["in_force"]["ball_point_range_label"] == range_label


# What the IWR fit was given is on the shot's record, so a replay or a reader can check it.


def test_the_record_says_the_iwr_fit_was_given_the_shot_s_own_side_offset(kiosk, monkeypatch):
    _setup_side(monkeypatch)
    shot = _solved(0.154, monkeypatch=monkeypatch)
    seen = {}

    _fit(kiosk, monkeypatch, shot, seen)

    geometry = shot.scene_heights["iwr_fit"]["geometry"]
    assert geometry["lateral_tee_offset_m"] == pytest.approx(0.154 - IWR_RIGHT_M, abs=5e-4)
    assert geometry["lateral_tee_offset_source"] == "shot_ball_point"
    # and it is what the fit was handed
    assert seen["calibration"].lateral_tee_offset_m == geometry["lateral_tee_offset_m"]


def test_the_record_says_when_the_iwr_fit_was_given_the_session_s_side_offset(kiosk, monkeypatch):
    _setup_side(monkeypatch)
    _precise(monkeypatch)
    shot, _archive = _shot_seen(0.0254, right_m=0.154)
    server._solve_surface_height(shot, None)

    _fit(kiosk, monkeypatch, shot)

    geometry = shot.scene_heights["iwr_fit"]["geometry"]
    assert geometry["lateral_tee_offset_m"] == SETUP_SIDE_M
    assert geometry["lateral_tee_offset_source"] == "session"


def test_the_record_says_which_tilt_the_iwr_fit_was_given(kiosk, monkeypatch):
    shot = _solved(0.154, monkeypatch=monkeypatch)
    shot.inclinometer = {"applied_to": ["camera", "iwr6843"], "effective_iwr_tilt_deg": 9.84}

    _fit(kiosk, monkeypatch, shot)

    geometry = shot.scene_heights["iwr_fit"]["geometry"]
    assert geometry["tilt_deg"] == 9.84
    assert geometry["tilt_source"] == "lis3dh"


def test_the_record_says_when_the_iwr_fit_ran_on_the_rig_file_s_tilt(kiosk, monkeypatch):
    # no LIS3DH reading applied to the IWR: the fit runs on the rig file's design tilt
    shot = _solved(0.154, monkeypatch=monkeypatch)
    shot.inclinometer = {"applied_to": [], "status": "moved"}

    _fit(kiosk, monkeypatch, shot)

    geometry = shot.scene_heights["iwr_fit"]["geometry"]
    assert geometry["tilt_deg"] == pytest.approx(TILT)
    assert geometry["tilt_source"] == "rig_file"


# The OPS speed correction sees the ball where this shot put it (fusion input audit, A5).


def test_the_ops_speed_correction_sees_the_shot_s_own_ball_sideways(kiosk, monkeypatch):
    _setup_side(monkeypatch)
    shot = _solved(0.154, monkeypatch=monkeypatch)
    frame = unit_frame.UnitFrame.from_rig(RIG)

    _forward_ft, _above_ft, lateral_ft, source = server._shot_speed_correction_geometry(shot)

    # the ball from the OPS, sideways: both are points from the lens
    assert source == "ops_rig_offsets"
    assert lateral_ft / 3.28084 == pytest.approx(0.154 - float(frame.ops_m[0]), abs=1e-3)


def test_the_ops_speed_correction_keeps_the_setup_s_side_for_a_shot_with_no_ball_point(
    kiosk, monkeypatch
):
    _setup_side(monkeypatch)
    _precise(monkeypatch)
    shot, _archive = _shot_seen(0.0254, right_m=0.154)
    server._solve_surface_height(shot, None)
    frame = unit_frame.UnitFrame.from_rig(RIG)

    _forward_ft, _above_ft, lateral_ft, _source = server._shot_speed_correction_geometry(shot)

    assert lateral_ft / 3.28084 == pytest.approx(
        SETUP_SIDE_M + IWR_RIGHT_M - float(frame.ops_m[0]), abs=1e-3
    )
