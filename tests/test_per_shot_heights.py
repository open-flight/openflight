"""One shot's heights come from that shot's own solve alone (owner, 17 Nov 2026).

The ball may sit on a mat, a tee or uneven ground, and the next ball somewhere else, so a
shot never takes a height another shot solved. A shot with no solve of its own assumes the
ball rests on the ground the unit stands on, and says so.
"""

from __future__ import annotations

import math

import pytest

from openflight import surface_height as sh

LENS_M = 0.093
RADAR_M = LENS_M - 0.04275
RADIUS = 0.02135


def _solved(height_m, sigma_m=0.011, number=1):
    return {
        "status": "solved",
        "surface_height_m": height_m,
        "sigma_m": sigma_m,
        "random_sigma_m": 0.005,
        "systematic_sigma_m": math.sqrt(max(sigma_m**2 - 0.005**2, 0.0)),
        "shot_number": number,
        "source": sh.PER_SHOT_SOURCE,
    }


def _refused(code="no_resting_ball", number=1):
    return {
        "status": "refused",
        "reason_code": code,
        "reason": f"refused: {code}",
        "surface_height_m": None,
        "sigma_m": None,
        "shot_number": number,
    }


def _heights(solve):
    return sh.shot_heights(
        solve, rig_lens_height_m=LENS_M, rig_radar_height_m=RADAR_M, ball_radius_m=RADIUS
    )


def test_a_shot_s_own_solve_moves_its_lens_and_radar_and_keeps_the_ball_a_radius_up():
    heights = _heights(_solved(0.0254))

    assert heights["source"] == sh.SOLVED_PER_SHOT
    assert heights["height_assumed"] is False
    assert heights["surface_height_above_base_m"] == pytest.approx(0.0254)
    assert heights["lens_height_m"] == pytest.approx(LENS_M - 0.0254)
    assert heights["radar_height_m"] == pytest.approx(RADAR_M - 0.0254)
    assert heights["ball_height_m"] == pytest.approx(RADIUS)
    assert heights["reflecting_plane_depth_m"] == pytest.approx(0.0254)
    assert heights["n"] == 1


@pytest.mark.parametrize("sigma_m", [0.005, 0.0153, 0.030])
def test_a_shot_s_own_solve_is_used_whatever_its_sigma(sigma_m):
    # 27 Oct shot 3 solved +18.4 +- 15.3 mm: under the session rule the rig's 0 mm stood
    # (sigma over 15 mm, within 2 sigma of the base); the ball was on a 25 mm mat
    heights = _heights(_solved(0.0184, sigma_m))

    assert heights["source"] == sh.SOLVED_PER_SHOT
    assert heights["surface_height_above_base_m"] == pytest.approx(0.0184)
    assert heights["surface_height_sigma_m"] == pytest.approx(sigma_m)


@pytest.mark.parametrize("solve", [None, _refused(), _refused("uncalibrated_camera_geometry")])
def test_a_shot_without_a_solve_assumes_the_unit_s_ground_and_says_so(solve):
    heights = _heights(solve)

    assert heights["source"] == sh.ASSUMED_UNIT_GROUND
    assert heights["height_assumed"] is True
    assert heights["surface_height_above_base_m"] == 0.0
    assert heights["surface_height_sigma_m"] is None
    assert heights["lens_height_m"] == pytest.approx(LENS_M)
    assert heights["radar_height_m"] == pytest.approx(RADAR_M)
    assert heights["ball_height_m"] == pytest.approx(RADIUS)
    assert heights["reflecting_plane_depth_m"] == 0.0
    assert heights["n"] == 0
    assert "assumed" in heights["reason"]
    if solve is not None:
        assert solve["reason_code"] in heights["reason"]


def test_a_teed_ball_above_the_radar_puts_the_radar_below_its_surface():
    # ball centre 81 mm above the unit's ground: the surface it "rests on" is the tee top
    heights = _heights(_solved(0.060))

    assert heights["radar_height_m"] == pytest.approx(RADAR_M - 0.060)
    assert heights["radar_height_m"] < 0.0
    # the radar's floor bounce still comes off the ground the unit stands on
    assert heights["reflecting_plane_depth_m"] == pytest.approx(0.060)


def test_a_ball_below_the_unit_s_ground_raises_the_sensors_above_it():
    # a downhill lie: the ball rests 30 mm below the ground the unit stands on
    heights = _heights(_solved(-0.030))

    assert heights["lens_height_m"] == pytest.approx(LENS_M + 0.030)
    assert heights["radar_height_m"] == pytest.approx(RADAR_M + 0.030)
    # the bounce is modelled off the lower plane, the ball's
    assert heights["reflecting_plane_depth_m"] == 0.0


def test_two_shots_never_share_a_height():
    mat = _heights(_solved(0.0254, number=1))
    floor = _heights(_solved(0.0, number=2))
    tee = _heights(_solved(0.045, number=3))

    assert mat["surface_height_above_base_m"] == pytest.approx(0.0254)
    assert floor["surface_height_above_base_m"] == pytest.approx(0.0)
    assert tee["surface_height_above_base_m"] == pytest.approx(0.045)


def test_the_policy_says_each_shot_stands_alone():
    policy = sh.policy()

    assert policy["per_shot"] == "each_shot_uses_only_its_own_solve_else_assumes_the_unit_s_ground"


# The ball as a point from the lens rides with the heights (openflight.unit_frame).


def test_a_solved_shot_s_record_carries_its_ball_point():
    solve = {
        **_solved(0.0254),
        "ball_from_lens_m": [0.031, 1.948, -0.0463],
        "ball_frame": {"origin": "lens_front", "axes": ["right", "forward", "up"]},
    }

    heights = _heights(solve)

    assert heights["ball_from_lens_m"] == [0.031, 1.948, -0.0463]
    assert heights["ball_frame"] == {"origin": "lens_front", "axes": ["right", "forward", "up"]}


def test_a_shot_that_assumes_its_height_has_no_ball_point():
    heights = _heights(_refused())

    assert heights["ball_from_lens_m"] is None
    assert heights["ball_frame"] is None


def test_a_solve_recorded_before_the_ball_point_gives_none():
    heights = _heights(_solved(0.0254))

    assert heights["source"] == sh.SOLVED_PER_SHOT
    assert heights["ball_from_lens_m"] is None
