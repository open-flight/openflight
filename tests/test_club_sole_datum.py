"""Tracked image features cannot silently stand for a physical sole datum."""

import json
from dataclasses import asdict, is_dataclass
from types import SimpleNamespace

import numpy as np
import pytest

from openflight import club_arc, shot_metrics
from openflight.camera import club_delivery as cd
from openflight.camera.club_delivery import HeadPosition, contact_tangent
from openflight.clubs import ClubType
from tests.every_metric import fusion_shot
from tests.test_camera_club_delivery import _project_impact_tracks
from tests.test_club_arc import _synthetic_swing


def test_unknown_tracked_point_datum_does_not_end_free_flight_at_35mm():
    times = [-0.014, -0.0105, -0.007, -0.0035, 0.0]
    heights = [0.040, 0.030, 0.020, 0.020, 0.021]
    positions = [HeadPosition(t, 0.0, up, 1.3 + 30.0 * t) for t, up in zip(times, heights)]
    relative = contact_tangent(positions, contact_t_s=0.0, last_rest_t_s=0.0)
    with_surface = contact_tangent(positions, contact_t_s=0.0, last_rest_t_s=0.0, surface_up_m=0.0)
    assert relative.attack_angle_deg is not None
    assert with_surface.attack_angle_deg == pytest.approx(relative.attack_angle_deg)
    assert with_surface.free_flight_frames == relative.free_flight_frames
    assert "sole" in with_surface.datum_note


def turning_feature_positions():
    times = np.array([-0.0145, -0.0110, -0.0075, -0.0040, -0.0005])
    return [
        {
            "t_s": float(t),
            "lateral_m": 0.0,
            "up_m": float(0.025 + 40.0 * (t - 0.002) ** 2),
            "forward_m": float(1.26 + 30.0 * t),
        }
        for t in times
    ]


def test_unknown_point_datum_withholds_absolute_sole_height_and_fat_verdict():
    low = club_arc.low_point_estimate(
        turning_feature_positions(),
        contact_t_s=0.0,
        ball={"forward_m": 1.26, "lateral_m": 0.0, "up_m": 0.0213},
        attack_angle_deg=-4.0,
        attack_sigma_deg=1.0,
    )
    height = low["low_point_height_mm"]
    assert height["value"] is None and height["status"] == "not_measured"
    assert height.get("verdict") is None and height.get("upper_bound_mm") is None
    assert "sole" in height["reason"]


def test_successful_arc_cannot_republish_unknown_point_height_as_sole_height():
    generated, _truth = _synthetic_swing(n_points=24, noise_m=0.0002, plane_deg=52.0)
    positions = [asdict(p) if is_dataclass(p) else dict(p) for p in generated]
    payload = club_arc.club_delivery_payload(
        {
            "status": "approach_high",
            "head_positions": positions,
            "contact_t_s": 0.0,
            "horizontal_offset_deg": 0.0,
            "club_path_deg": -2.0,
            "attack_angle_deg": -4.0,
            "path_confidence_tier": "high",
            "attack_confidence_tier": "high",
        },
        club=ClubType.IRON_7,
        handedness="RH",
    )
    assert payload["arc"]["status"] != "not_measured"
    entry = payload["metrics"]["low_point_height_mm"]
    assert entry["value"] is None and entry["status"] == "not_measured"
    published = shot_metrics.from_record({"club_delivery": payload})["low_point_height"]
    assert published["value"] is None and "sole" in published["reason"]


@pytest.mark.parametrize("corner_status", ["heel_sole_corner", "axis_sole_point"])
@pytest.mark.parametrize("lean_deg", [0.0, 35.0])
@pytest.mark.parametrize("step_px", [3.0, 12.0])
def test_real_hosel_triplet_median_never_grants_a_35mm_sole_conversion(
    corner_status, lean_deg, step_px
):
    pixels, pair_times, pair_ranges, ball, geometry = _project_impact_tracks(
        path_deg=0.0, aoa_deg=0.0, n_features=3
    )
    elapsed = float(pair_times[1] - pair_times[0])
    times = pair_times[0] + np.arange(5) * elapsed
    ranges = pair_ranges[0] + np.arange(5) * (pair_ranges[1] - pair_ranges[0])
    direction = np.array([np.sin(np.deg2rad(lean_deg)), np.cos(np.deg2rad(lean_deg))])
    anchors = []
    worlds = []
    for index, distance in enumerate(ranges):
        pixel = pixels[0, 0] + index * (pixels[0, 1] - pixels[0, 0])
        pixel = pixel.copy()
        # Known-answer image seed on the ground plane; this does not qualify a real corner.
        for _ in range(3):
            first = cd._pixels_to_world(pixel[None, :], distance, ball=ball, geometry=geometry)[0]
            shifted = cd._pixels_to_world(
                (pixel + [0, 1])[None, :], distance, ball=ball, geometry=geometry
            )[0]
            pixel[1] -= first[1] / (shifted[1] - first[1])
        anchor = cd._HeadAnchor(pixel, direction, step_px, 5.0, corner_status=corner_status)
        world = cd._pixels_to_world(anchor.hosel_points(), distance, ball=ball, geometry=geometry)
        assert abs(world[0, 1]) < 1e-8
        assert not np.isclose(np.median(world[:, 1]), 0.035)
        anchors.append(anchor)
        worlds.append(world)
    pairs = {}
    for index in range(4):
        estimate = cd._delivery_from_feature_pair(
            np.stack([anchors[index].hosel_points(), anchors[index + 1].hosel_points()], axis=1),
            times[index : index + 2],
            ranges[index : index + 2],
            ball=ball,
            geometry=geometry,
            ops_club_speed_mph=80.0,
        )
        assert estimate is not None and estimate.n_features == 3
        assert np.allclose(
            estimate.positions_m,
            [np.median(worlds[index], axis=0), np.median(worlds[index + 1], axis=0)],
        )
        pairs[(index - 4, index - 3)] = estimate
    positions = cd._head_positions(pairs, 4, times)
    assert all(p.point_datum == "median_constructed_hosel_features" for p in positions)
    restored = [
        HeadPosition(**item) for item in json.loads(json.dumps([asdict(p) for p in positions]))
    ]
    assert restored == list(positions)
    contact = float(times[-1] + elapsed / 2)
    relative = cd.contact_tangent(positions, contact_t_s=contact, last_rest_t_s=float(times[-1]))
    surface = cd.contact_tangent(
        positions, contact_t_s=contact, last_rest_t_s=float(times[-1]), surface_up_m=0.0
    )
    assert relative.attack_angle_deg is not None
    assert surface.attack_angle_deg == pytest.approx(relative.attack_angle_deg)
    assert "sole" in surface.datum_note


@pytest.mark.parametrize("status", ["approach_high", "camera_head_track"])
@pytest.mark.parametrize(
    "datums",
    [
        (None,),
        ("legacy_unknown",),
        ("median_constructed_hosel_features",),
        ("reconstructed_shaft_axis_endpoint",),
        ("physical_sole",),
        ("legacy_unknown", "median_constructed_hosel_features"),
    ],
)
def test_fallback_and_serialized_unknown_or_mixed_tags_cannot_publish_sole_height(status, datums):
    positions = turning_feature_positions()
    for index, point in enumerate(positions):
        datum = datums[index % len(datums)]
        if datum is not None:
            point["point_datum"] = datum
    data = {
        "status": status,
        "head_positions": positions,
        "contact_t_s": 0.0,
        "ball_position": {"forward_m": 1.26, "lateral_m": 0.0, "up_m": 0.0213},
        "attack_angle_deg": -4.0,
        "attack_angle_sigma_deg": 1.0,
        "attack_confidence_tier": "high",
        "horizontal_offset_deg": 0.0,
    }
    payload = club_arc.club_delivery_payload(
        json.loads(json.dumps(data)), club=ClubType.IRON_7, handedness="RH"
    )
    height = payload["metrics"]["low_point_height_mm"]
    assert height["value"] is None and height["range"] is None
    assert height.get("verdict") is None and height.get("upper_bound_mm") is None
    assert "sole" in height["reason"]
    assert payload["metrics"]["low_point_distance_mm"]["value"] is not None
    assert payload["position_reference"]["sole_offset_known"] is False
    published = shot_metrics.from_record({"club_delivery": payload})["low_point_height"]
    assert published["value"] is None and published["range"] is None
    assert "sole" in published["reason"]


def test_head_track_endpoint_tag_and_legacy_default_do_not_claim_a_sole_offset():
    _pixels, _times, _ranges, _ball, geometry = _project_impact_tracks(path_deg=0.0, aoa_deg=0.0)
    track = SimpleNamespace(
        positions=[{"t_ns": 12_000_000, "lateral_m": 0.1, "up_m": 0.02, "forward_m": 1.0}]
    )
    point = cd._head_track_positions(track, geometry)[0]
    assert point.point_datum == "reconstructed_shaft_axis_endpoint"
    assert HeadPosition(**json.loads(json.dumps(asdict(point)))) == point
    assert HeadPosition(0.0, 0.0, 0.02, 1.0).point_datum == "legacy_unknown"


def test_relative_arc_debug_height_explicitly_names_its_reference():
    points, _truth = _synthetic_swing(n_points=24, noise_m=0.0002, plane_deg=52.0)
    arc = club_arc.fit_club_arc(points, impact_t_s=0.0, club=ClubType.IRON_7)
    saved = json.loads(json.dumps(arc.to_dict()))
    assert saved["low_point_height_mm"] is not None
    assert "fitted impact point" in saved["height_reference"]["low_point_height_mm"]
    assert "ball centre" in saved["height_reference"]["low_point_from_ball_mm.height_mm"]
    assert saved["height_reference"]["sole_offset_known"] is False


@pytest.mark.parametrize(
    "data", [None, {"status": "rejected_no_stable_clubhead", "head_positions": []}]
)
def test_absent_trajectory_keeps_its_original_refusal(data):
    entry = club_arc.club_delivery_payload(data, club=ClubType.IRON_7, handedness="RH")["metrics"][
        "low_point_height_mm"
    ]
    assert entry["value"] is None
    assert "offset to the sole" not in entry["reason"]


def test_sole_refusal_does_not_veto_independent_normal_ball_metrics():
    shot = fusion_shot()
    before = shot.to_dict()["metrics"]
    shot.club_delivery = club_arc.club_delivery_payload(
        {
            "status": "approach_high",
            "head_positions": turning_feature_positions(),
            "contact_t_s": 0.0,
            "ball_position": {"forward_m": 1.26, "lateral_m": 0.0, "up_m": 0.0213},
        },
        club=ClubType.IRON_7,
        handedness="RH",
    )
    after = shot.to_dict()["metrics"]
    for name in (
        "ball_speed",
        "ball_speed_full",
        "launch_vertical",
        "launch_horizontal",
        "ball_range",
        "club_speed",
        "smash_factor",
    ):
        assert after[name] == before[name]
