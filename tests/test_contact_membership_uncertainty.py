"""Contact-dependent support is conditional on the supplied contact uncertainty."""

import json

import pytest

from openflight import club_arc
from openflight.camera import club_delivery as cd
from openflight.clubs import ClubType
from tests.test_camera_club_contact_tangent import _measured, _shot1_club


def test_actual_club_caller_reports_boundary_sensitive_attack_without_changing_its_value():
    case = _shot1_club()
    initial = cd.estimate_chained_delivery(case["frames"], case["host"], **case["kwargs"])
    stamps = case["kwargs"]["sensor_timestamp_ns"]
    last_rest = float(stamps[initial.impact_frame]) / 1e9
    next_frame = float(stamps[initial.impact_frame + 1]) / 1e9
    boundaries = [
        point.t_s + cd.CONTACT_TANGENT_WINDOW_S
        for point in initial.head_positions
        if last_rest < point.t_s + cd.CONTACT_TANGENT_WINDOW_S < next_frame
    ]
    assert boundaries, "fixture must actually straddle a tangent-membership breakpoint"
    contact = boundaries[0]
    measured = _measured(contact * 1e9 + 149_000.0, sigma_ms=0.066, rest=initial.impact_frame)
    result = cd.estimate_chained_delivery(
        case["frames"], case["host"], **case["kwargs"], measured_contact=measured
    )
    nominal = cd.contact_tangent(
        result.head_positions, contact_t_s=result.contact_t_s, last_rest_t_s=last_rest
    )
    shifted = cd.contact_tangent(
        result.head_positions, contact_t_s=result.contact_t_s + 0.000066, last_rest_t_s=last_rest
    )
    assert nominal.free_flight_frames != shifted.free_flight_frames
    assert result.attack_angle_deg == pytest.approx(round(nominal.attack_angle_deg, 2))
    payload = club_arc.club_delivery_payload(result, club=ClubType.IRON_7, handedness="RH")
    attack = payload["metrics"]["attack_angle_deg"]
    assert attack["value"] == pytest.approx(round(result.attack_angle_deg, 2))
    assert attack["source"] == club_arc.CHAINED_IWR_SOURCE
    assert (
        "contact" in (attack.get("reason") or "").lower()
        and "selection" in (attack.get("reason") or "").lower()
    ), "published contact-specific label omits demonstrated selection uncertainty"
    assert attack["status"] == "experimental"
    assert result.attack_angle_sigma_deg == pytest.approx(round(nominal.sigma_deg, 2))
    assert result.attack_confidence_tier != "high" and result.confidence_tier != "high"
    assert result.status != "approach_high"
    assert result.attack_contact_selection["clock"] == result.clock
    assert result.attack_contact_selection["contact_source"] == result.contact_source


def _consumer_data():
    from tests.test_club_arc_low_point import BALL, _arc

    positions, contact = _arc(low_from_ball_m=0.1, sole_low_m=0, frames=2)
    return {
        "status": "approach_high",
        "attack_angle_deg": -6.0,
        "attack_angle_sigma_deg": 1.0,
        "attack_confidence_tier": "high",
        "range_evidence_status": "accepted",
        "head_positions": positions,
        "contact_t_s": contact,
        "ball_position": BALL,
    }


def test_contact_selection_metadata_caps_only_selected_attack_and_its_radius_fallback():
    data = _consumer_data()
    nominal = club_arc.club_delivery_payload(data, club=ClubType.IRON_7, handedness="RH")
    assert nominal["metrics"]["attack_angle_deg"]["status"] == "measured"
    low = nominal["metrics"]["low_point_distance_mm"]
    assert low["source"] == club_arc.LOW_POINT_ATTACK_SOURCE and low["status"] == "estimated"
    data["attack_contact_selection"] = {
        "status": "unknown",
        "reason": "contact selection uncertainty is unknown; no usable declared contact sigma",
    }
    result = club_arc.club_delivery_payload(data, club=ClubType.IRON_7, handedness="RH")
    for name in ("attack_angle_deg", "low_point_distance_mm"):
        before, after = nominal["metrics"][name], result["metrics"][name]
        assert after["status"] == "experimental"
        for key in ("value", "source", "range"):
            assert after.get(key) == before.get(key)
        assert "contact selection" in after["reason"]
    from openflight import shot_metrics

    published = shot_metrics.from_record({"club_delivery": result})
    assert published["low_point_distance"]["status"] == "experimental"
    assert published["attack_angle"]["status"] == "experimental"


def _positions(times):
    return tuple(
        cd.HeadPosition(
            t_s=t,
            lateral_m=0.0,
            up_m=0.1 - 3 * (t - 1) + 60 * (t - 1) ** 2,
            forward_m=1 + 30 * (t - 1),
        )
        for t in times
    )


def _tangent(
    times=(1.005, 1.009, 1.014, 1.018), *, contact=1.020, sigma=0.066, last=1.018, next_frame=1.022
):
    return cd.contact_tangent(
        _positions(times),
        contact_t_s=contact,
        last_rest_t_s=last,
        contact_sigma_ms=sigma,
        next_frame_t_s=next_frame,
    )


def test_tangent_membership_change_keeps_nominal_angle_and_positional_sigma():
    value = _tangent()
    nominal = cd.contact_tangent(
        _positions((1.005, 1.009, 1.014, 1.018)), contact_t_s=1.020, last_rest_t_s=1.018
    )
    assert (
        value.attack_angle_deg == nominal.attack_angle_deg and value.sigma_deg == nominal.sigma_deg
    )
    assert value.selection["status"] == "sensitive"
    assert value.selection["lower_window_membership_changed"] is True
    assert value.selection["distinct_timestamp_counts"] == {
        "lower_contact": 4,
        "nominal": 4,
        "upper_contact": 3,
    }
    assert "model contact +/-1 sigma" in value.selection["meaning"]


@pytest.mark.parametrize("sigma", [None, float("nan"), float("inf"), -float("inf"), -0.1, True])
def test_missing_or_invalid_declared_contact_sigma_is_unknown_finite_json(sigma):
    value = _tangent(sigma=sigma)
    assert value.attack_angle_deg is not None
    assert value.selection["status"] == "unknown"
    assert value.selection["contact_sigma_ms"] is None
    assert value.selection["contact_interval_s"] is None
    json.dumps(value.selection, allow_nan=False)


@pytest.mark.parametrize("sigma", [0.0, 0.066])
def test_stability_is_conditional_on_the_supplied_interval(sigma):
    value = _tangent((1.007, 1.011, 1.015, 1.018), sigma=sigma)
    assert value.selection["status"] == "conditional_stable"
    assert value.selection["lower_window_membership_changed"] is False
    assert value.selection["contact_sigma_ms"] == sigma
    assert value.selection["positional_sigma_excludes_contact_selection_uncertainty"] is True


def test_inclusive_upper_contact_endpoint_does_not_invent_a_membership_switch():
    contact, sigma = 0.020, 0.001
    upper = contact + sigma / 1000
    point = upper - cd.CONTACT_TANGENT_WINDOW_S - 1e-9
    value = _tangent(
        (point, 0.009, 0.014, 0.018), contact=contact, sigma=sigma, last=0.018, next_frame=0.022
    )
    assert point in value.selection["endpoint_selected_timestamps_s"]["upper_contact"]
    assert value.selection["status"] == "conditional_stable"


def test_interval_can_switch_between_existing_tangent_and_chord_support():
    value = _tangent((1.005, 1.014, 1.018))
    assert value.attack_angle_deg is not None and value.free_flight_frames == 3
    assert value.selection["tangent_chord_support_switch"] is True
    assert value.selection["status"] == "sensitive"


def test_unused_tangent_candidates_changing_below_three_do_not_change_the_chord():
    value = _tangent((1.005, 1.018))
    assert value.attack_angle_deg is None
    assert value.selection["nominal_attack_route"] == "chord"
    assert value.selection["lower_window_membership_changed"] is True
    assert value.selection["tangent_chord_support_switch"] is False
    assert value.selection["status"] == "conditional_stable" and value.selection["reason"] is None


@pytest.mark.parametrize(
    "contact,edge",
    [(1.01805, "last_rest_boundary_reached"), (1.02195, "next_frame_boundary_reached")],
)
def test_contact_bracket_is_checked_separately_without_shifting_upper_support(contact, edge):
    value = _tangent((1.010, 1.013, 1.016, 1.018), contact=contact)
    assert value.selection["lower_window_membership_changed"] is False
    bracket = value.selection["frame_bracket"]
    assert bracket[edge] and bracket["interval_outside_fixed_bracket"]
    assert bracket["upper_selection_cutoff_shifted"] is False
    assert value.selection["status"] == "sensitive"


def test_missing_next_frame_reference_is_unknown_even_if_lower_window_is_stable():
    assert _tangent((1.007, 1.011, 1.015, 1.018), next_frame=None).selection["status"] == "unknown"


def test_attack_selection_does_not_relabel_the_independent_turning_point_low_point():
    from tests.test_club_arc_low_point import BALL, _arc

    positions, contact = _arc(low_from_ball_m=0.03, sole_low_m=0)
    data = {
        **_consumer_data(),
        "head_positions": positions,
        "contact_t_s": contact,
        "ball_position": BALL,
    }
    nominal = club_arc.club_delivery_payload(data, club=ClubType.IRON_7, handedness="RH")
    assert nominal["metrics"]["low_point_distance_mm"]["source"] == club_arc.LOW_POINT_FIT_SOURCE
    data["attack_contact_selection"] = {
        "status": "sensitive",
        "reason": "contact selection uncertainty changes tangent support",
    }
    result = club_arc.club_delivery_payload(data, club=ClubType.IRON_7, handedness="RH")
    assert result["metrics"]["low_point_distance_mm"] == nominal["metrics"]["low_point_distance_mm"]


def test_serialized_delivery_keeps_the_contact_selection_reason():
    data = _consumer_data()
    data["attack_contact_selection"] = {
        "status": "sensitive",
        "reason": "contact selection uncertainty changes tangent support",
    }
    first = club_arc.club_delivery_payload(data, club=ClubType.IRON_7, handedness="RH")
    restored = club_arc.club_delivery_payload(
        json.loads(json.dumps(data)), club=ClubType.IRON_7, handedness="RH"
    )
    assert restored == first


PRIMARY_SELECTION_REASON = (
    "contact selection uncertainty: supplied model interval changes tangent support"
)


def _primary_camera_shot(*, include_reason=True):
    from openflight import shot_models
    from tests.every_metric import full_ball_speed
    from tests.test_attack_angle_chain import _shot

    data = {
        **_consumer_data(),
        "status": "approach_mixed",
        "attack_confidence_tier": "low",
        "club_path_deg": -2.0,
        "path_confidence_tier": "high",
        "club_path_frame": "target_line",
        "clock": "sensor_timestamp_ns",
        "contact_source": "ball_departure_extrapolation",
    }
    if include_reason:
        data["attack_contact_selection"] = {
            "status": "sensitive",
            "reason": PRIMARY_SELECTION_REASON,
        }
    shot = _shot(
        club_path_deg=None,
        handed="RH",
        camera_lens_intrinsics="calibrated",
        experimental_fused_status=data["status"],
        experimental_fused_attack_angle_deg=data["attack_angle_deg"],
        experimental_fused_attack_angle_confidence=data["attack_confidence_tier"],
        experimental_fused_club_path_deg=data["club_path_deg"],
        experimental_fused_club_path_confidence=data["path_confidence_tier"],
        experimental_fused_club_path_frame="target_line",
        camera_fusion_processing={"club_delivery": data},
    )
    shot.ball_speed_full = full_ball_speed()
    shot.club_delivery = club_arc.club_delivery_payload(data, club=ClubType.IRON_7, handedness="RH")
    shot_models._attach_collision_model(shot)
    return shot


def test_full_shaped_primary_camera_attack_exports_its_selection_cause():
    shot = _primary_camera_shot()
    assert shot.input_sources["attack_angle"]["route"] == "camera_fused"
    assert shot.collision_model["inputs"]["attack_angle"]["source"] == "camera_fused_chained"
    assert PRIMARY_SELECTION_REASON in shot.club_delivery["metrics"]["attack_angle_deg"]["reason"]
    metrics = shot.to_dict()["metrics"]
    assert PRIMARY_SELECTION_REASON in metrics["attack_angle"]["note"], (
        "primary camera route drops the fresh producer's selection cause"
    )
    assert PRIMARY_SELECTION_REASON in shot.input_sources["attack_angle"]["note"]
    for name in ("dynamic_loft", "spin_loft"):
        assert metrics[name]["value"] is not None
        assert PRIMARY_SELECTION_REASON in metrics[name]["note"]
    assert PRIMARY_SELECTION_REASON not in (metrics["club_path"]["note"] or "")
    baseline = _primary_camera_shot(include_reason=False).to_dict()["metrics"]
    for name in ("attack_angle", "dynamic_loft", "spin_loft", "club_path"):
        for key in ("value", "status", "source", "range", "frame"):
            assert metrics[name][key] == baseline[name][key]


@pytest.mark.parametrize(
    "case", ["canonical", "arc", "stale_value", "stale_status", "stable", "malformed_stage"]
)
def test_primary_contact_note_is_not_attached_to_another_selected_producer(case):
    from openflight import shot_models

    shot = _primary_camera_shot()
    stage = shot.camera_fusion_processing["club_delivery"]
    if case == "canonical":
        shot.club_angle_deg = -3.0
    elif case == "arc":
        shot.experimental_fused_attack_angle_deg = None
        shot.club_delivery["metrics"]["attack_angle_deg"] = {
            "value": -4.3,
            "status": "calculated",
            "source": club_arc.ARC_FIT_SOURCE,
            "range": [-5, -3],
            "reason": None,
        }
    elif case == "stale_value":
        stage["attack_angle_deg"] -= 1.0
    elif case == "stale_status":
        stage["status"] = "camera_ops_fallback"
    elif case == "malformed_stage":
        shot.camera_fusion_processing["club_delivery"] = ["malformed prior stage"]
    else:
        stage["attack_contact_selection"] = {"status": "conditional_stable", "reason": None}
    shot_models._attach_collision_model(shot)
    metrics = shot.to_dict()["metrics"]
    assert PRIMARY_SELECTION_REASON not in (metrics["attack_angle"]["note"] or "")
    assert PRIMARY_SELECTION_REASON not in (metrics["club_path"]["note"] or "")
    if case == "canonical":
        assert shot.input_sources["attack_angle"]["route"] == "canonical"
    elif case == "arc":
        assert shot.input_sources["attack_angle"]["route"] == "club_arc"
