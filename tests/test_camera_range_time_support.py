"""Camera depth must stay inside a genuine IWR record's declared time domain."""

from types import SimpleNamespace

import numpy as np

from openflight.camera import ball_flight, club_delivery
from openflight.iwr6843.club import ClubRangeEvidence
from openflight.iwr6843.lcmf import BallRangeEvidence
from openflight.iwr6843.tracking import BallTrack, Geometry
from tests.test_camera_ball_flight import _synthetic_path
from tests.test_camera_club_timing import _clocks, _geometry, _patch_scene


def _short_club_record():
    return ClubRangeEvidence(
        BallTrack(35.0, -100.0, 40.0, 0.1, 6, 0.001, 0.007, False),
        Geometry(2, 8, 2, 4, 64, 0.004, 1),
        0.0045,
    )


def test_ball_path_does_not_accept_queries_beyond_its_iwr_capture():
    geometry, _anchor, model, candidates, stamps, original, speed = _synthetic_path()
    capture = Geometry(4, 8, 2, 4, 64, 0.0035, 1)
    times = stamps / 1e9
    ranges = [original.track.range_at(float(t), original.geometry.range_res_m) for t in times]
    slope, intercept = np.polyfit(times, np.asarray(ranges) / capture.range_res_m, 1)
    evidence = BallRangeEvidence(
        BallTrack(speed, float(slope), float(intercept), 0.1, 4, 0.0035, 0.0105, False),
        capture,
        0.0,
    )
    result = ball_flight._path_estimate(
        path=list(enumerate(candidates)),
        frame_indices=list(range(len(candidates))),
        timestamps_ns=stamps,
        contact_ns=0.0,
        range_evidence=evidence,
        ops_ball_speed_mph=speed * 2.23694,
        iwr_vertical_deg=20.0,
        model=model,
        geometry=geometry,
        thresholds=(100, 12, 5),
    )
    assert result is None  # fewer than the existing four supported camera points remain


def test_club_pairs_do_not_use_depth_before_or_after_the_iwr_record(monkeypatch):
    _patch_scene(monkeypatch, [])
    sensor, host = _clocks()
    result = club_delivery.estimate_chained_delivery(
        np.full((60, 20, 20), 150, dtype=np.uint8),
        host,
        trigger_index=40,
        range_evidence=_short_club_record(),
        geometry=_geometry(),
        ops_club_speed_mph=80.0,
        sensor_timestamp_ns=sensor,
    )
    assert result.club_path_deg is None and result.attack_angle_deg is None


def test_shaft_bracket_does_not_use_depth_past_the_iwr_record(monkeypatch):
    _patch_scene(monkeypatch, [])
    monkeypatch.setattr(
        club_delivery,
        "_clubhead_anchor",
        lambda *_a: (
            SimpleNamespace(point_px=(1.0, 1.0), shaft_top_px=(2.0, 3.0)),
            None,
        ),
    )
    monkeypatch.setattr(club_delivery, "shaft_inclination_deg", lambda *_a, **_k: 45.0)
    sensor, host = _clocks()
    result = club_delivery.estimate_chained_delivery(
        np.full((60, 20, 20), 150, dtype=np.uint8),
        host,
        trigger_index=40,
        range_evidence=_short_club_record(),
        geometry=_geometry(),
        ops_club_speed_mph=80.0,
        sensor_timestamp_ns=sensor,
    )
    assert result.shaft["status"] == "not_measured"
    assert "range" in result.shaft["reason"]


def test_declared_envelope_is_inclusive_and_distinct_from_fit():
    from openflight.camera.range_query import CameraRangeQuery

    evidence = _short_club_record()
    query = CameraRangeQuery(evidence)
    for time in (0.0, 0.001, 0.007, 0.008):
        assert query(time) == evidence.track.range_at(time, evidence.geometry.range_res_m)
    assert [row["support"] for row in query.diagnostics["queries"]] == [
        "capture_extrapolation",
        "within_fit",
        "within_fit",
        "capture_extrapolation",
    ]
    assert query(np.nextafter(0.008, np.inf)) is None
    assert query(np.nextafter(0.0, -np.inf)) is None
    query(0.001)
    assert len(query.diagnostics["queries"]) == 6


def test_located_tee_is_an_explicit_independent_model():
    from openflight.camera.range_query import CameraRangeQuery

    evidence = ball_flight.located_tee_range_evidence(1.5, 100.0)
    query = CameraRangeQuery(evidence)
    assert query(1.0) == evidence.track.range_at(1.0, evidence.geometry.range_res_m)
    assert query.diagnostics["queries"][0]["support"] == "located_tee_model"


def test_malformed_range_support_queries_and_results_are_refused():
    from dataclasses import replace

    from openflight.camera.range_query import CameraRangeQuery

    evidence = _short_club_record()
    for malformed in (
        SimpleNamespace(track=evidence.track, geometry=evidence.geometry),
        replace(evidence, geometry=SimpleNamespace(range_res_m=0.1)),
        replace(evidence, track=replace(evidence.track, t_first=float("nan"))),
        replace(evidence, track=replace(evidence.track, t_first=0.006, t_last=0.001)),
        replace(evidence, track=replace(evidence.track, intercept_bins=float("inf"))),
    ):
        query = CameraRangeQuery(malformed)
        assert query(0.004) is None
        assert query.diagnostics["queries"][0]["refusal"]
    for malformed in (
        replace(evidence, geometry=replace(evidence.geometry, n_samples=0)),
        replace(evidence, geometry=replace(evidence.geometry, n_frames=2.5)),
        replace(evidence, geometry=replace(evidence.geometry, frame_period_s=-0.004)),
        replace(evidence, geometry=replace(evidence.geometry, frame_time_offsets_s=(0.0,))),
        replace(evidence, geometry=replace(evidence.geometry, frame_time_offsets_s=(0.0, -0.01))),
        replace(evidence, status="rejected_track"),
    ):
        assert CameraRangeQuery(malformed)(0.004) is None
    for anchor in (None, "bad", float("nan"), float("inf")):
        assert CameraRangeQuery(replace(evidence, impact_t_s=anchor)).relative(0.001) is None
    query = CameraRangeQuery(evidence)
    assert query(float("nan")) is None
    assert query(float("inf")) is None
    import json

    json.dumps(query.diagnostics, allow_nan=False)


def test_snapshot_roundtrip_retains_declared_support():
    from openflight.camera.fusion_processing import _range_snapshot, _restore_range
    from openflight.camera.range_query import CameraRangeQuery

    evidence = _short_club_record()
    restored = _restore_range(_range_snapshot(evidence, "club"), "club")
    assert restored == evidence
    assert CameraRangeQuery(restored)(0.004) == CameraRangeQuery(evidence)(0.004)
    assert CameraRangeQuery(restored)(0.009) is None


def test_supported_club_pair_survives_other_pair_refusals(monkeypatch):
    from dataclasses import replace

    _patch_scene(monkeypatch, [])
    sensor, host = _clocks()
    result = club_delivery.estimate_chained_delivery(
        np.full((60, 20, 20), 150, dtype=np.uint8),
        host,
        trigger_index=40,
        range_evidence=replace(
            _short_club_record(),
            impact_t_s=0.02,
            geometry=Geometry(2, 8, 2, 4, 64, 0.0125, 1),
        ),
        geometry=_geometry(),
        ops_club_speed_mph=80.0,
        sensor_timestamp_ns=sensor,
    )
    assert result.attack_angle_deg is not None
    assert any(row.get("refusal") for row in result.range_query_diagnostics["queries"])
    assert any(row.get("support") for row in result.range_query_diagnostics["queries"])


def test_ball_omits_only_unsupported_points_before_fitting():
    from dataclasses import replace

    geometry, _anchor, model, candidates, stamps, original, speed = _synthetic_path()
    bounded = replace(
        original,
        geometry=Geometry(8, 8, 2, 4, 64, 0.0035, 1),
        track=replace(original.track, t_last=0.028),
    )
    kwargs = dict(
        frame_indices=list(range(len(candidates))),
        timestamps_ns=stamps,
        contact_ns=0.0,
        ops_ball_speed_mph=speed * 2.23694,
        iwr_vertical_deg=20.0,
        model=model,
        geometry=geometry,
        thresholds=(100, 12, 5),
    )
    result = ball_flight._path_estimate(
        path=list(enumerate(candidates)), range_evidence=bounded, **kwargs
    )
    expected = ball_flight._path_estimate(
        path=list(enumerate(candidates))[:7], range_evidence=original, **kwargs
    )
    assert result == expected
    assert result[1].n_points == 7
