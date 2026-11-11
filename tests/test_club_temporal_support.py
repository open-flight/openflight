"""Contact-local confidence must disclose the temporal model and consumed cadence."""

import numpy as np
import pytest

from openflight.camera import club_delivery as cd


def _pair(path=1.0):
    return cd.ApproachPairEstimate(
        path, -4.0, 1.0, 0.1, 8, attack_angle_sigma_deg=0.2, attack_model="interval_chord"
    )


def test_small_positional_sigma_does_not_qualify_an_interval_chord():
    pair = _pair()
    result = cd.combine_approach_estimates([pair] * 3, attack_estimate=pair, timing_plausible=True)
    assert result.attack_angle_deg == -4.0
    assert result.attack_angle_sigma_deg == 0.2
    assert result.attack_confidence_tier == "low"
    assert "curvature" in result.temporal_support["attack_angle_deg"]["reasons"][0]


def test_actual_caller_contact_bracket_gap_is_separate_from_clean_fit_cadence():
    from tests.test_camera_club_contact_tangent import _measured, _shot1_club

    case = _shot1_club()
    baseline = cd.estimate_chained_delivery(case["frames"], case["host"], **case["kwargs"])
    rest = baseline.impact_frame
    sensor = case["kwargs"]["sensor_timestamp_ns"].copy()
    record = _measured(sensor[rest] + 1_000_000 + 149_000, rest=rest)
    clean = cd.estimate_chained_delivery(
        case["frames"], case["host"], **case["kwargs"], measured_contact=record
    )
    sensor[rest + 1 :] += 8_000_000
    kwargs = {**case["kwargs"], "sensor_timestamp_ns": sensor}
    gap = cd.estimate_chained_delivery(
        case["frames"], case["host"], **kwargs, measured_contact=record
    )
    assert gap.contact_t_s == clean.contact_t_s
    assert gap.contact_source == clean.contact_source == "ball_departure_extrapolation"
    assert gap.head_positions == clean.head_positions
    assert gap.attack_angle_deg == clean.attack_angle_deg
    assert gap.club_path_deg == clean.club_path_deg
    assert gap.attack_angle_sigma_deg == clean.attack_angle_sigma_deg
    for name, tier in (
        ("attack_angle_deg", "attack_confidence_tier"),
        ("club_path_deg", "path_confidence_tier"),
    ):
        item = gap.temporal_support[name]
        assert item["cadence"]["status"] == "no_anomaly_detected"
        assert item["contact_bracket_cadence"]["status"] == "gap_in_support"
        assert item["contact_bracket_cadence"]["gaps"][0]["after_frame"] == rest
        assert any("contact bracket" in reason for reason in item["reasons"])
        assert getattr(gap, tier) == "low"
        assert (
            clean.temporal_support[name]["contact_bracket_cadence"]["status"]
            == "no_anomaly_detected"
        )

    from openflight import shot_models
    from tests.test_contact_membership_uncertainty import _primary_camera_shot

    for metric, tier, dependent in (
        ("attack_angle", "attack_confidence_tier", "dynamic_loft"),
        ("club_path", "path_confidence_tier", "face_angle"),
    ):
        shot = _primary_camera_shot(include_reason=False)
        stage = shot.camera_fusion_processing["club_delivery"]
        stage[tier] = "low"
        setattr(shot, f"experimental_fused_{metric}_confidence", "low")
        reason = next(
            r for r in gap.temporal_support[f"{metric}_deg"]["reasons"] if "contact bracket" in r
        )
        stage["temporal_support"] = {f"{metric}_deg": {"reasons": [reason]}}
        shot_models._attach_collision_model(shot)
        exported = shot.to_dict()["metrics"]
        assert reason in exported[metric]["note"]
        assert reason in exported[dependent]["note"]
        stage[f"{metric}_deg"] += 1
        shot_models._attach_collision_model(shot)
        assert reason not in (shot.to_dict()["metrics"][metric]["note"] or "")


def test_preferred_self_consistency_requires_existing_corroboration_count():
    pair = _pair()
    result = cd.combine_approach_estimates(
        [pair], attack_estimate=None, preferred_path_estimate=pair, timing_plausible=True
    )
    assert result.club_path_deg == 1.0 and result.path_window_mad_deg == 0.0
    assert result.path_confidence_tier == "medium"
    assert "corroboration" in result.temporal_support["club_path_deg"]["reasons"][0]


def test_archive_sensor_cadence_uses_consecutive_frames_inside_consumed_spans():
    sensor = (np.arange(12, dtype=np.int64) + 1) * 4_000_000
    clean = cd._support_cadence(sensor, [(4, 7)])
    assert clean["status"] == "no_anomaly_detected"
    assert clean["interval_after_frames"] == [4, 5, 6]
    sensor[6:] += 8_000_000
    gap = cd._support_cadence(sensor, [(4, 7)])
    assert gap["status"] == "gap_in_support"
    assert gap["gaps"][0]["after_frame"] == 5
    assert gap["gaps"][0]["frames_missing"] == 2
    assert cd._support_cadence(sensor, [(7, 10)])["status"] == "no_anomaly_detected"
    assert cd._support_cadence(None, [(4, 7)])["status"] == "unknown"


def test_actual_caller_chord_and_tangent_keep_nominal_math(monkeypatch):
    from tests.test_camera_club_contact_tangent import _shot1_club

    case = _shot1_club()
    original = cd._clubhead_pair_tracks
    tangent = cd.estimate_chained_delivery(case["frames"], case["host"], **case["kwargs"])
    attack = tangent.temporal_support["attack_angle_deg"]
    assert attack["model"] == "quadratic_tangent"
    nominal = cd.contact_tangent(
        tangent.head_positions,
        contact_t_s=tangent.contact_t_s,
        last_rest_t_s=case["kwargs"]["sensor_timestamp_ns"][tangent.impact_frame] / 1e9,
    )
    assert tangent.attack_angle_deg == round(nominal.attack_angle_deg, 2)
    assert tangent.attack_angle_sigma_deg == round(nominal.sigma_deg, 2)
    assert tangent.attack_contact_selection is not None

    def only_last_pair(*args, **kwargs):
        if (kwargs["first_idx"], kwargs["second_idx"]) != (
            tangent.impact_frame - 1,
            tangent.impact_frame,
        ):
            return None, None
        return original(*args, **kwargs)

    monkeypatch.setattr(cd, "_clubhead_pair_tracks", only_last_pair)
    chord = cd.estimate_chained_delivery(case["frames"], case["host"], **case["kwargs"])
    assert chord.temporal_support["attack_angle_deg"]["model"] == "interval_chord"
    assert chord.attack_confidence_tier == "low"
    p0, p1 = chord.head_positions
    expected = np.degrees(
        np.arctan2(
            p1.up_m - p0.up_m, np.hypot(p1.lateral_m - p0.lateral_m, p1.forward_m - p0.forward_m)
        )
    )
    assert chord.attack_angle_deg == pytest.approx(expected, abs=0.005)
    midpoint = (p0.t_s + p1.t_s) / 2
    assert chord.attack_angle_read_before_contact_ms == pytest.approx(
        1000 * (chord.contact_t_s - midpoint), abs=0.0005
    )


def test_reconstruction_pairs_touching_selected_fit_points_expand_cadence_support():
    from dataclasses import replace

    pair = replace(_pair(), positions_m=((0.0, 0.0, 1.0), (0.0, 0.0, 2.0)))
    pairs = {(-4, -1): pair, (-1, 0): pair}
    base = cd.combine_approach_estimates(
        list(pairs.values()),
        attack_estimate=replace(pair, attack_model="quadratic_tangent"),
        timing_plausible=True,
    )
    sensor = (np.arange(12, dtype=np.int64) + 1) * 4_000_000
    sensor[3:] += 8_000_000
    result = cd._temporal_support(base, pairs, 6, sensor / 1e9, sensor, [5, 6], "accepted")
    support = result.temporal_support["attack_angle_deg"]
    assert support["fit_frame_indices"] == [5, 6]
    assert support["reconstruction_windows"] == [[2, 5], [5, 6]]
    assert support["cadence"]["gaps"][0]["after_frame"] == 2
    assert result.attack_confidence_tier == "low"


def test_actual_caller_host_stall_does_not_create_sensor_gap_and_host_only_is_unknown():
    from tests.test_camera_club_contact_tangent import _shot1_club

    case = _shot1_club()
    initial = cd.estimate_chained_delivery(case["frames"], case["host"], **case["kwargs"])
    host = case["host"].copy()
    host[initial.impact_frame - 2 :] += 100_000_000
    stalled = cd.estimate_chained_delivery(case["frames"], host, **case["kwargs"])
    assert stalled.temporal_support == initial.temporal_support
    assert stalled.attack_angle_deg == initial.attack_angle_deg
    for item in stalled.temporal_support.values():
        assert item["cadence"]["status"] == "no_anomaly_detected"
        assert item["contact_bracket_cadence"]["status"] == "no_anomaly_detected"
    kwargs = {**case["kwargs"], "sensor_timestamp_ns": None}
    unknown = cd.estimate_chained_delivery(case["frames"], case["host"], **kwargs)
    for item in unknown.temporal_support.values():
        assert item["cadence"]["status"] == "unknown"
        assert item["contact_bracket_cadence"]["status"] == "unknown"
        assert any("contact bracket sensor cadence unknown" in reason for reason in item["reasons"])


@pytest.mark.parametrize("metric", ["attack_angle", "club_path"])
def test_selected_primary_temporal_reason_reaches_actual_export_and_dependents(metric):
    from openflight import shot_models
    from tests.test_contact_membership_uncertainty import _primary_camera_shot

    shot = _primary_camera_shot(include_reason=False)
    stage = shot.camera_fusion_processing["club_delivery"]
    if metric == "club_path":
        shot.experimental_fused_club_path_confidence = "low"
        stage["path_confidence_tier"] = "low"
    reason = f"{metric} sensor cadence gap in contributing support (missing frames inferred)"
    stage["temporal_support"] = {f"{metric}_deg": {"reasons": [reason]}}
    shot_models._attach_collision_model(shot)
    exported = shot.to_dict()["metrics"]
    assert reason in exported[metric]["note"]
    dependent = "dynamic_loft" if metric == "attack_angle" else "face_angle"
    assert exported[dependent]["value"] is not None
    assert reason in exported[dependent]["note"]
    other = "club_path" if metric == "attack_angle" else "attack_angle"
    assert reason not in (exported[other]["note"] or "")
    stage[f"{metric}_deg"] += 1
    shot_models._attach_collision_model(shot)
    assert reason not in (shot.to_dict()["metrics"][metric]["note"] or "")


def test_fallback_support_reason_only_labels_selected_attack_and_radius_dependency():
    from openflight import club_arc, shot_metrics
    from openflight.clubs import ClubType
    from tests.test_club_arc_low_point import BALL, _arc
    from tests.test_contact_membership_uncertainty import _consumer_data

    data = _consumer_data()
    reason = "attack interval chord; positional sigma excludes curvature"
    data["attack_confidence_tier"] = "low"
    data["temporal_support"] = {"attack_angle_deg": {"reasons": [reason]}}
    payload = club_arc.club_delivery_payload(data, club=ClubType.IRON_7, handedness="RH")
    for name in ("attack_angle_deg", "low_point_distance_mm"):
        assert reason in payload["metrics"][name]["reason"]
        assert payload["metrics"][name]["status"] == "experimental"
    exported = shot_metrics.from_record({"club_delivery": payload})
    assert reason in exported["attack_angle"]["note"]
    assert reason in exported["low_point_distance"]["note"]
    positions, contact = _arc(low_from_ball_m=0.03, sole_low_m=0)
    data.update(head_positions=positions, contact_t_s=contact, ball_position=BALL)
    independent = club_arc.club_delivery_payload(data, club=ClubType.IRON_7, handedness="RH")
    assert (
        independent["metrics"]["low_point_distance_mm"]["source"] == club_arc.LOW_POINT_FIT_SOURCE
    )
    assert reason not in (independent["metrics"]["low_point_distance_mm"]["reason"] or "")


def test_scattered_qualified_windows_fall_back_to_all_actual_path_dependencies():
    pairs = {(-4, -2): _pair(-15), (-3, -2): _pair(0), (-2, 0): _pair(15), (-6, -5): _pair(90)}
    base = cd.combine_approach_estimates(
        list(pairs.values()), attack_estimate=None, timing_plausible=True
    )
    assert base.temporal_support["club_path_deg"]["selection"] == "all_window_median"
    sensor = np.arange(12, dtype=np.int64) * 4_000_000
    sensor[2:] += 8_000_000
    result = cd._temporal_support(base, pairs, 7, sensor / 1e9, sensor, [], "accepted")
    support = result.temporal_support["club_path_deg"]
    assert [1, 2] in support["reconstruction_windows"]
    assert support["cadence"]["status"] == "gap_in_support"
    wrong_length = cd._temporal_support(base, pairs, 7, sensor / 1e9, sensor[:-1], [], "accepted")
    assert wrong_length.temporal_support["club_path_deg"]["cadence"]["status"] == "unknown"


def test_preferred_sparse_path_fallback_is_experimental_with_its_own_reason():
    from openflight import club_arc
    from openflight.clubs import ClubType

    pair = _pair()
    result = cd.combine_approach_estimates(
        [pair], preferred_path_estimate=pair, attack_estimate=None, timing_plausible=True
    )
    payload = club_arc.club_delivery_payload(result, club=ClubType.IRON_7, handedness="RH")
    path = payload["metrics"]["club_path_deg"]
    assert path["status"] == "experimental"
    assert "corroboration" in path["reason"]


def test_three_qualified_overlapping_windows_still_qualify_preferred_path():
    pair = _pair()
    result = cd.combine_approach_estimates(
        [pair, _pair(1.1), _pair(0.9)],
        preferred_path_estimate=pair,
        attack_estimate=None,
        timing_plausible=True,
    )
    assert result.club_path_deg == 1.0
    assert result.path_confidence_tier == "high"
    assert result.temporal_support["club_path_deg"]["reasons"] == []


@pytest.mark.parametrize("bad_sensor", ["wrong_length", "float", "nonmonotone"])
def test_actual_caller_rejected_sensor_clock_is_unknown(bad_sensor):
    from tests.test_camera_club_contact_tangent import _shot1_club

    case = _shot1_club()
    sensor = case["kwargs"]["sensor_timestamp_ns"].copy()
    if bad_sensor == "wrong_length":
        sensor = sensor[:-1]
    elif bad_sensor == "float":
        sensor = sensor.astype(float)
    else:
        sensor[2] = sensor[1]
    kwargs = {**case["kwargs"], "sensor_timestamp_ns": sensor}
    result = cd.estimate_chained_delivery(case["frames"], case["host"], **kwargs)
    assert result.clock == "host_timestamp_ns"
    for item in result.temporal_support.values():
        assert item["cadence"]["status"] == "unknown"


def test_actual_caller_reports_synthetic_sensor_gap_in_contributing_support():
    from tests.test_camera_club_contact_tangent import _shot1_club

    case = _shot1_club()
    baseline = cd.estimate_chained_delivery(case["frames"], case["host"], **case["kwargs"])
    sensor = case["kwargs"]["sensor_timestamp_ns"].copy()
    after = baseline.impact_frame - 1
    sensor[after + 1 :] += 8_000_000
    kwargs = {**case["kwargs"], "sensor_timestamp_ns": sensor}
    result = cd.estimate_chained_delivery(case["frames"], case["host"], **kwargs)
    for metric in ("club_path_deg", "attack_angle_deg"):
        item = result.temporal_support[metric]
        assert item["cadence"]["status"] == "gap_in_support"
        assert item["cadence"]["gaps"][0]["after_frame"] == after
        assert any("sensor cadence gap" in reason for reason in item["reasons"])
    assert result.attack_confidence_tier == "low"
    assert result.path_confidence_tier == "low"
