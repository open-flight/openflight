"""The four shots of the 27 Oct 2026 outdoor session, each solved from itself alone.

Recorded numbers only (``fixtures/oct27_outdoor_test_2_solve_inputs.json``), no images.
The session predates the lens calibration; here the installed 640x400 calibration is put
under each shot's own recorded inputs, as a calibrated session would have had it.

What the session showed (research audit, 16-17 Nov 2026):
- the ball was on a 1 inch mat, not on the ground the unit stood on; the solver finds it;
- under the old session rule the first shot was processed with nothing solved before it
  (28 mm, about 0.9 deg of IWR launch), and shot 3's own solve was refused for its sigma;
- the LIS3DH wandered 0.3 deg with the unit standing still, and that is most of the
  shot-to-shot scatter of the solved height.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from openflight import surface_height as sh
from openflight.camera.calibrated_projection import build_calibrated_camera_model

ROOT = Path(__file__).resolve().parents[1]
CALIBRATION = ROOT / "config" / "camera-calibration" / "6mm"
FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "oct27_outdoor_test_2_solve_inputs.json").read_text(
        encoding="utf-8"
    )
)
SHOTS = FIXTURE["shots"]
OPTICAL = json.loads((CALIBRATION / "640x400.optical.json").read_text(encoding="utf-8"))
PLACEMENT = json.loads((CALIBRATION / "640x400.placement.json").read_text(encoding="utf-8"))
REFERENCE_ROLL = float(PLACEMENT["reference_pose_deg"]["roll"])
RADIUS = 0.02135
MAT_M = 0.0254
# each shot's own solve with its own LIS3DH reading (mm above the ground the unit stood on)
OWN_SURFACE_MM = {"1": 27.9, "2": 30.1, "3": 18.4, "4": 17.9}


def _solve(
    number: str,
    *,
    pitch_deg: float | None = None,
    roll_deg: float | None = None,
    rig_lens_height_m: float | None = None,
):
    shot = SHOTS[number]
    pitch = shot["lis3dh_pitch_deg"] if pitch_deg is None else pitch_deg
    roll = shot["lis3dh_zeroed_roll_deg"] if roll_deg is None else roll_deg
    model = build_calibrated_camera_model(
        OPTICAL, PLACEMENT, observed_pitch_deg=pitch, observed_roll_deg=REFERENCE_ROLL + roll
    )
    return sh.solve_shot(
        range_m=shot["range_m"],
        range_sigma_m=shot["range_sigma_m"],
        range_source=shot["range_source"],
        range_label=shot["range_label"],
        ball_px=shot["ball_px"],
        ball_diameter_px=shot["ball_diameter_px"],
        ball_diameter_support=shot["ball_diameter_support"],
        focal_px=None,
        image_size_px=(640, 400),
        pitch_deg=pitch,
        roll_correction_deg=shot["roll_correction_deg"],
        rig_lens_height_m=(
            shot["rig_lens_height_m"] if rig_lens_height_m is None else rig_lens_height_m
        ),
        radar_offset_lfu_m=shot["radar_offset_lfu_m"],
        camera_model=model,
    )


def _heights(solve, shot):
    lens = shot["rig_lens_height_m"]
    return sh.shot_heights(
        solve,
        rig_lens_height_m=lens,
        rig_radar_height_m=lens + shot["radar_offset_lfu_m"][2],
        ball_radius_m=RADIUS,
    )


@pytest.mark.parametrize("number", sorted(SHOTS))
def test_each_shot_solves_its_own_ball_from_its_own_inputs(number):
    solved = _solve(number)

    assert solved["status"] == "solved"
    assert solved["surface_height_m"] * 1000.0 == pytest.approx(OWN_SURFACE_MM[number], abs=0.5)
    assert solved["inputs"]["principal_point"] == "calibrated"


@pytest.mark.parametrize("number", sorted(SHOTS))
def test_each_shot_is_given_its_own_height_and_no_other(number):
    shot = SHOTS[number]

    heights = _heights(_solve(number), shot)

    assert heights["source"] == sh.SOLVED_PER_SHOT
    assert heights["height_assumed"] is False
    assert heights["surface_height_above_base_m"] * 1000.0 == pytest.approx(
        OWN_SURFACE_MM[number], abs=0.5
    )


def test_the_first_shot_is_no_longer_processed_as_if_on_the_unit_s_ground():
    # the session rule had nothing in force for shot 1: 28 mm, about 0.9 deg of IWR launch
    heights = _heights(_solve("1"), SHOTS["1"])

    assert heights["surface_height_above_base_m"] > 0.020
    assert heights["radar_height_m"] == pytest.approx(
        SHOTS["1"]["rig_lens_height_m"] + SHOTS["1"]["radar_offset_lfu_m"][2] - 0.0279, abs=0.001
    )


def test_shot_3_s_own_solve_is_used_though_its_sigma_is_over_the_session_rule_s_limit():
    solved = _solve("3")

    assert solved["sigma_m"] > sh.SURFACE_HEIGHT_MAX_SIGMA_M
    # the session rule kept the rig's 0 mm here (sigma over the limit, within 2 sigma of 0)
    assert sh.use_solved(solved["surface_height_m"], solved["sigma_m"])[0] is False
    assert _heights(solved, SHOTS["3"])["source"] == sh.SOLVED_PER_SHOT


def test_every_shot_finds_the_mat_within_its_own_stated_sigma():
    # all four balls were on the same 1 inch mat (owner, 17 Nov 2026; the application's
    # note in surface_height.py had said so for shot 1 only)
    for number in sorted(SHOTS):
        solved = _solve(number)
        assert abs(solved["surface_height_m"] - MAT_M) <= solved["sigma_m"], number


def test_the_lis3dh_s_wander_is_most_of_the_scatter_between_the_four_solves():
    # the unit did not move, yet the LIS3DH read -0.05, +0.08, -0.16, -0.22 deg
    own = [_solve(number)["surface_height_m"] for number in sorted(SHOTS)]
    pitch = sum(SHOTS[n]["lis3dh_pitch_deg"] for n in SHOTS) / len(SHOTS)
    roll = sum(SHOTS[n]["lis3dh_zeroed_roll_deg"] for n in SHOTS) / len(SHOTS)
    steady = [
        _solve(number, pitch_deg=pitch, roll_deg=roll)["surface_height_m"]
        for number in sorted(SHOTS)
    ]

    assert max(own) - min(own) > 0.010
    assert max(steady) - min(steady) < 0.006
    assert sum(steady) / len(steady) == pytest.approx(MAT_M, abs=0.003)


# The ball as a point from the lens (right, forward, up), with no ground in it: what the
# unit frame carries from the solve to every consumer (openflight.unit_frame).


@pytest.mark.parametrize("number", sorted(SHOTS))
def test_each_shot_s_ball_is_a_point_from_the_lens(number):
    shot = SHOTS[number]
    solved = _solve(number)

    ball = solved["ball_from_lens_m"]
    radar = shot["radar_offset_lfu_m"]

    # on the IWR's range sphere, at the distance the solve states along its own ray
    assert math.dist(ball, radar) == pytest.approx(shot["range_m"], abs=1e-9)
    assert math.hypot(*ball) == pytest.approx(solved["ball_distance_m"], abs=1e-12)
    # the same fact the height states, without the ground: the ball's centre is below the
    # lens by the lens's height over the ball's support less one radius
    assert ball[2] == pytest.approx(-(solved["lens_above_surface_m"] - RADIUS), abs=1e-12)
    assert 1.5 < ball[1] < 2.5
    assert abs(ball[0]) < 0.3
    assert solved["ball_frame"] == {"origin": "lens_front", "axes": ["right", "forward", "up"]}


def test_the_four_balls_sit_44_to_56_mm_below_the_lens():
    below = {n: -1000.0 * _solve(n)["ball_from_lens_m"][2] for n in sorted(SHOTS)}

    assert below == pytest.approx({"1": 45.7, "2": 43.5, "3": 55.2, "4": 55.7}, abs=0.5)


@pytest.mark.parametrize("number", sorted(SHOTS))
def test_the_ball_s_place_from_the_lens_does_not_depend_on_the_lens_s_height(number):
    # The session recorded the lens 95 mm above the ground; the tape was wrong, it is 93
    # (rig file, 1 Nov 2026). The surface above the ground moves 2 mm with that number.
    # The ball from the lens does not move at all.
    recorded = _solve(number)
    corrected = _solve(number, rig_lens_height_m=0.093)

    assert SHOTS[number]["rig_lens_height_m"] == 0.095
    assert corrected["ball_from_lens_m"] == recorded["ball_from_lens_m"]
    assert recorded["surface_height_m"] - corrected["surface_height_m"] == pytest.approx(0.002)


@pytest.mark.parametrize("number", sorted(SHOTS))
def test_the_shot_s_record_carries_its_ball_point(number):
    solved = _solve(number)

    heights = _heights(solved, SHOTS[number])

    assert heights["ball_from_lens_m"] == solved["ball_from_lens_m"]
    assert heights["ball_frame"] == solved["ball_frame"]


def test_the_four_balls_were_not_where_the_setup_s_ball_was():
    # The session's setup measured its ball 64 mm left of the IWR's axis and every shot used
    # that (session log: lateral_tee_offset_m and tee_side_offset_m -0.0635). Each shot's own
    # ball, right (+) of the IWR's range origin:
    setup_mm = -63.5
    own_mm = {
        n: 1000.0 * (_solve(n)["ball_from_lens_m"][0] - SHOTS[n]["radar_offset_lfu_m"][0])
        for n in sorted(SHOTS)
    }

    assert own_mm == pytest.approx({"1": -83.0, "2": 154.0, "3": 213.0, "4": 150.0}, abs=3.0)
    assert abs(own_mm["1"] - setup_mm) < 25.0
    assert all(own_mm[n] - setup_mm > 200.0 for n in ("2", "3", "4"))
