"""The unit's own frame: one origin and one set of axes for every sensor and every point.

Origin: the camera's lens front, the point the rig file measures every sensor from.
Axes: (right, forward, up) in metres; "right" is target-right, "up" is against gravity.
The ground is not in it. A height above a floor is a conversion out of the frame
(``to_floor_frame``, ``to_radar_surface_frame``), for the consumers that still speak one.

Edge cases this file pins (written before the module, decision 12A):
- the rig's axes (right, down, forward, mm) against the frame's (right, forward, up, m);
- a rig that cannot place the IWR at all, one that places its RX row but not its phase
  centre, and one with no OPS or no microphone;
- the unit level, pitched and rolled: which way each sensor moves, and that nothing
  changes length;
- one ray and many; a ray that is not unit length; a range shorter than the sensors'
  separation; a ray that misses the range sphere; a point behind the lens;
- the two legacy frames (floor under the lens; under the IWR above the hitting surface)
  round-trip exactly, and reproduce what the application's own functions give today.
"""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from openflight import unit_frame as uf
from openflight.camera.geometry import intersect_radar_range_sphere
from openflight.rig_geometry import RigGeometry, camera_rdf_offset_to_target_lfu

RIG = RigGeometry.from_json(
    Path(__file__).resolve().parents[1] / "config" / "enclosure_v3_rig_geometry.json"
)


def _unit(vector):
    vector = np.asarray(vector, dtype=float)
    return vector / np.linalg.norm(vector)


# The frame's axes and the rig's.


def test_a_rig_offset_becomes_right_forward_up_in_metres():
    # the rig measures right, down, forward in millimetres
    assert uf.from_rig_mm((10.0, 50.6, -22.3)) == pytest.approx((0.010, -0.0223, -0.0506))


def test_the_rig_conversion_is_the_application_s_own():
    for offset in (RIG.ops_offset_mm, RIG.iwr_offset_mm, RIG.mic_offset_mm, RIG.iwr_origin_mm):
        assert uf.from_rig_mm(offset) == pytest.approx(camera_rdf_offset_to_target_lfu(offset))


def test_the_lens_is_the_origin():
    frame = uf.UnitFrame.from_rig(RIG)

    assert frame.lens_m == pytest.approx((0.0, 0.0, 0.0))


def test_every_sensor_is_placed_from_the_lens_by_the_rig_file():
    frame = uf.UnitFrame.from_rig(RIG)

    # the IWR's ranges start at its phase centre; its RX row is what the tape measured
    assert frame.iwr_m == pytest.approx(camera_rdf_offset_to_target_lfu(RIG.iwr_origin_mm))
    assert frame.iwr_rx_row_m == pytest.approx((0.0, -0.0223, -0.0506))
    assert frame.ops_m == pytest.approx((-0.085, -0.020, -0.047))
    assert frame.mic_m == pytest.approx((-0.080, 0.0, 0.0))
    assert frame.iwr_reference == "iwr_virtual_array_phase_centre"
    assert (frame.pitch_deg, frame.roll_deg) == (0.0, 0.0)


def test_a_rig_that_cannot_place_the_iwr_gives_no_frame():
    with pytest.raises(ValueError, match="iwr_offset_mm"):
        uf.UnitFrame.from_rig(replace(RIG, iwr_offset_mm=None))


def test_without_the_board_s_turn_the_iwr_is_its_rx_row_and_says_so():
    frame = uf.UnitFrame.from_rig(replace(RIG, iwr_board_rotation_deg=None))

    assert frame.iwr_m == pytest.approx(frame.iwr_rx_row_m)
    assert frame.iwr_reference == "iwr_rx_row_centre"


def test_a_rig_without_an_ops_or_a_microphone_leaves_them_unplaced():
    frame = uf.UnitFrame.from_rig(replace(RIG, ops_offset_mm=None, mic_offset_mm=None))

    assert frame.ops_m is None
    assert frame.mic_m is None


def test_the_frame_s_record_is_plain_numbers():
    record = uf.UnitFrame.from_rig(RIG, pitch_deg=0.2, roll_deg=-0.1).to_dict()

    assert record["origin"] == "lens_front"
    assert record["axes"] == ["right", "forward", "up"]
    assert record["iwr_m"] == pytest.approx(
        uf.UnitFrame.from_rig(RIG, pitch_deg=0.2, roll_deg=-0.1).iwr_m.tolist()
    )
    assert record["pitch_deg"] == 0.2
    assert record["roll_deg"] == -0.1
    assert all(isinstance(value, float) for value in record["ops_m"])


# The unit's attitude: its sensors are fixed in the enclosure, and the frame is level.


def test_a_level_unit_s_sensors_are_where_the_rig_file_puts_them():
    assert np.allclose(uf.level_rotation(0.0, 0.0), np.eye(3))


def test_pitched_back_a_sensor_in_front_of_the_lens_rises():
    turned = uf.level_rotation(2.0, 0.0) @ np.array([0.0, 0.1, 0.0])

    assert turned == pytest.approx(
        (0.0, 0.1 * math.cos(math.radians(2.0)), 0.1 * math.sin(math.radians(2.0)))
    )


def test_rolled_right_side_up_a_sensor_to_the_right_of_the_lens_rises():
    turned = uf.level_rotation(0.0, 2.0) @ np.array([0.1, 0.0, 0.0])

    assert turned == pytest.approx(
        (0.1 * math.cos(math.radians(2.0)), 0.0, 0.1 * math.sin(math.radians(2.0)))
    )


def test_the_attitude_turns_and_never_stretches():
    turn = uf.level_rotation(1.7, -0.9)

    assert np.allclose(turn @ turn.T, np.eye(3))
    assert np.linalg.det(turn) == pytest.approx(1.0)


def test_a_tilted_unit_s_radar_moves_with_it():
    level = uf.UnitFrame.from_rig(RIG)
    tilted = uf.UnitFrame.from_rig(RIG, pitch_deg=1.0, roll_deg=0.0)

    # the IWR is behind and below the lens: pitched back, it drops and comes forward
    assert tilted.iwr_m[2] < level.iwr_m[2]
    assert tilted.iwr_m[1] > level.iwr_m[1]
    assert np.linalg.norm(tilted.iwr_m) == pytest.approx(np.linalg.norm(level.iwr_m))
    # by its distance from the lens (49 mm, in the plane the pitch turns) times the angle:
    # under a millimetre
    arm = math.hypot(level.iwr_m[1], level.iwr_m[2])
    moved = np.linalg.norm(tilted.iwr_m - level.iwr_m)
    assert moved == pytest.approx(2.0 * arm * math.sin(math.radians(0.5)))
    assert 0.0007 < moved < 0.0010


@pytest.mark.parametrize("value", [float("nan"), float("inf"), None, "1.0", True])
def test_an_attitude_that_is_not_a_number_is_refused(value):
    with pytest.raises(ValueError, match="pitch"):
        uf.UnitFrame.from_rig(RIG, pitch_deg=value)


# The one "where is it" function: a ray from the lens meets a sensor's range.


def test_a_point_on_a_ray_at_a_radar_s_range():
    frame = uf.UnitFrame.from_rig(RIG)
    ball = np.array([0.03, 1.95, -0.046])
    ray = _unit(ball)

    found = uf.point_at_range(ray, float(np.linalg.norm(ball - frame.iwr_m)), frame.iwr_m)

    assert found == pytest.approx(ball, abs=1e-12)


def test_many_rays_at_once():
    frame = uf.UnitFrame.from_rig(RIG)
    points = np.array([[0.03, 1.95, -0.046], [-0.2, 1.6, 0.3], [0.1, 2.3, 0.02]])
    rays = points / np.linalg.norm(points, axis=1, keepdims=True)

    for point, ray in zip(points, rays):
        found = uf.point_at_range(ray, float(np.linalg.norm(point - frame.iwr_m)), frame.iwr_m)
        assert found == pytest.approx(point, abs=1e-12)
    # one range for a whole track of rays, as the moving-ball consumers ask
    same_range = uf.point_at_range(rays, 2.0, frame.iwr_m)
    assert same_range.shape == (3, 3)
    assert np.linalg.norm(same_range - frame.iwr_m, axis=1) == pytest.approx([2.0, 2.0, 2.0])


def test_it_is_the_application_s_own_intersection():
    frame = uf.UnitFrame.from_rig(RIG)
    rays = np.array([_unit((0.02, 1.0, -0.03)), _unit((-0.1, 1.0, 0.15))])

    mine = uf.point_at_range(rays, 1.87, frame.iwr_m)
    theirs = intersect_radar_range_sphere(
        rays, 1.87, camera_origin_lfu=np.zeros(3), radar_origin_lfu=frame.iwr_m
    )

    assert mine == pytest.approx(theirs, abs=1e-12)


def test_a_ray_from_somewhere_other_than_the_lens():
    frame = uf.UnitFrame.from_rig(RIG)
    start = np.array([0.0, 0.0, 0.01])
    ball = np.array([0.03, 1.95, -0.046])

    found = uf.point_at_range(
        _unit(ball - start),
        float(np.linalg.norm(ball - frame.iwr_m)),
        frame.iwr_m,
        ray_origin_m=start,
    )

    assert found == pytest.approx(ball, abs=1e-12)


def test_a_ray_that_is_not_unit_length_is_refused():
    with pytest.raises(ValueError, match="unit length"):
        uf.point_at_range(np.array([0.0, 2.0, 0.0]), 2.0, np.zeros(3))


def test_a_range_shorter_than_the_sensors_separation_is_refused():
    frame = uf.UnitFrame.from_rig(RIG)

    # the lens itself is 55 mm from the IWR: a 30 mm range puts nothing in front of it
    with pytest.raises(ValueError, match="inside"):
        uf.point_at_range(_unit((0.0, 1.0, 0.0)), 0.03, frame.iwr_m)


@pytest.mark.parametrize("range_m", [0.0, -1.0, float("nan"), float("inf")])
def test_a_range_that_is_not_a_positive_number_is_refused(range_m):
    with pytest.raises(ValueError, match="range"):
        uf.point_at_range(_unit((0.0, 1.0, 0.0)), range_m, np.zeros(3))


def test_a_ray_that_is_not_finite_is_refused():
    with pytest.raises(ValueError, match="finite"):
        uf.point_at_range(np.array([0.0, float("nan"), 0.0]), 2.0, np.zeros(3))


# A point known by its range and its sideways and vertical offsets from the sensor: the
# scalar form five consumers each carry.


def test_forward_from_a_range_and_the_offsets_across_it():
    assert uf.forward_at_range(2.0, right_m=0.03, up_m=-0.021) == pytest.approx(
        math.sqrt(2.0**2 - 0.03**2 - 0.021**2)
    )


def test_it_is_the_rig_s_own_ball_from_the_ops():
    # the rig's formula, with its heights above a floor: only their difference counts
    forward, _lateral, _above = RIG.ops_ball_geometry_m(
        tee_slant_range_m=2.0, ball_height_m=0.0468, radar_height_m=0.0424
    )
    frame = uf.UnitFrame.from_rig(RIG)
    ball_right = frame.iwr_rx_row_m[0] - frame.iwr_m[0]

    mine = uf.forward_at_range(2.0, right_m=ball_right, up_m=0.0468 - 0.0424)

    assert mine - (frame.ops_m[1] - frame.iwr_m[1]) == pytest.approx(forward, abs=1e-12)


def test_offsets_the_range_cannot_reach_are_refused():
    with pytest.raises(ValueError, match="cannot reach"):
        uf.forward_at_range(0.5, right_m=0.4, up_m=0.4)


# The legacy frames, each a shift of the origin and nothing else.


def test_the_floor_frame_is_the_lens_lifted_by_its_height():
    point = np.array([0.03, 1.95, -0.046])

    on_floor = uf.to_floor_frame(point, lens_height_m=0.093)

    assert on_floor == pytest.approx((0.03, 1.95, 0.047))
    assert uf.from_floor_frame(on_floor, lens_height_m=0.093) == pytest.approx(point, abs=1e-15)


def test_the_radar_surface_frame_starts_under_the_iwr_at_the_hitting_surface():
    frame = uf.UnitFrame.from_rig(RIG)
    point = np.array([0.03, 1.95, -0.046])

    moved = uf.to_radar_surface_frame(point, frame, radar_height_m=0.0170)

    assert moved == pytest.approx(
        (0.03 - frame.iwr_m[0], 1.95 - frame.iwr_m[1], -0.046 - frame.iwr_m[2] + 0.0170)
    )
    assert uf.from_radar_surface_frame(moved, frame, radar_height_m=0.0170) == pytest.approx(
        point, abs=1e-15
    )
    # the IWR itself: at the origin, its own height up
    assert uf.to_radar_surface_frame(frame.iwr_m, frame, radar_height_m=0.0170) == pytest.approx(
        (0.0, 0.0, 0.0170)
    )


def test_many_points_shift_together():
    frame = uf.UnitFrame.from_rig(RIG)
    points = np.array([[0.03, 1.95, -0.046], [-0.2, 1.6, 0.3]])

    assert uf.to_floor_frame(points, lens_height_m=0.093).shape == (2, 3)
    assert uf.to_radar_surface_frame(points, frame, radar_height_m=0.02).shape == (2, 3)


def test_the_radar_surface_frame_is_the_calibrated_model_s_shift():
    # camera/geometry_contract.py moves a calibrated model from the floor under the lens
    # to this frame by: shift = -radar; shift[2] += radar_height
    frame = uf.UnitFrame.from_rig(RIG)
    lens_height, surface = 0.093, 0.0254
    lens_floor = np.array([0.0, 0.0, lens_height])
    radar_floor = lens_floor + frame.iwr_m
    radar_height = float(radar_floor[2]) - surface
    shift = -radar_floor.copy()
    shift[2] += radar_height

    assert uf.to_radar_surface_frame(np.zeros(3), frame, radar_height_m=radar_height) == (
        pytest.approx(lens_floor + shift, abs=1e-15)
    )


def test_forward_lateral_up_is_only_a_reordering():
    assert uf.to_flu(np.array([0.03, 1.95, -0.046])) == pytest.approx((1.95, 0.03, -0.046))
    assert uf.from_flu(np.array([1.95, 0.03, -0.046])) == pytest.approx((0.03, 1.95, -0.046))
