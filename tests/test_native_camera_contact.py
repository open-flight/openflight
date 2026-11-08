"""A native capture event is not an observation of ball contact."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import club_delivery as delivery
from tests.test_camera_club_timing import _clocks, _geometry, _patch_scene, _radar


@pytest.mark.parametrize(
    "source", ["ops_speed_trigger", "ops_requested_capture", "iwr_native_trigger"]
)
def test_native_capture_without_observed_contact_does_not_publish_trigger_frame_delivery(
    monkeypatch, source
):
    _patch_scene(monkeypatch, [])
    monkeypatch.setattr(delivery, "_detect_impact_index", lambda *_a, **_k: None)
    sensor, host = _clocks()
    result = delivery.estimate_chained_delivery(
        np.full((60, 20, 20), 150, dtype=np.uint8),
        host,
        trigger_index=50,
        range_evidence=_radar(),
        geometry=_geometry(),
        ops_club_speed_mph=80.0,
        sensor_timestamp_ns=sensor,
        head_track=SimpleNamespace(trigger_source=source),
    )
    assert result.status == "rejected_no_observed_contact"
    assert result.club_path_deg is None and result.attack_angle_deg is None
    assert result.contact_source != "trigger_frame"


def test_legacy_sound_capture_retains_labelled_trigger_contact_policy(monkeypatch):
    _patch_scene(monkeypatch, [])
    monkeypatch.setattr(delivery, "_detect_impact_index", lambda *_a, **_k: None)
    sensor, host = _clocks()
    result = delivery.estimate_chained_delivery(
        np.full((60, 20, 20), 150, dtype=np.uint8),
        host,
        trigger_index=40,
        range_evidence=_radar(),
        geometry=_geometry(),
        ops_club_speed_mph=80.0,
        sensor_timestamp_ns=sensor,
        head_track=SimpleNamespace(trigger_source="sound_gate"),
    )
    assert result.contact_source == "trigger_frame"
    assert result.club_path_deg is not None


@pytest.mark.parametrize("source", ["ops_speed_trigger", "ops_requested_capture"])
def test_native_source_survives_fusion_replay_and_refuses_unobserved_contact(monkeypatch, source):
    from openflight.camera import fusion_processing as fusion
    from openflight.camera.ball_flight import CameraBallEstimate
    from openflight.iwr6843.club import ClubRangeEvidence
    from openflight.iwr6843.tracking import BallTrack, Geometry
    from tests.test_camera_fusion_processing import _context_kwargs

    _patch_scene(monkeypatch, [])
    monkeypatch.setattr(delivery, "_detect_impact_index", lambda *_a, **_k: None)
    monkeypatch.setattr(
        fusion, "estimate_camera_ball_flight", lambda *_a, **_k: CameraBallEstimate("rejected_test")
    )
    kwargs = _context_kwargs()
    kwargs["geometry"] = replace(kwargs["geometry"], image_width_px=20, image_height_px=20)
    kwargs["club_range_evidence"] = ClubRangeEvidence(
        BallTrack(35.0, -100.0, 40.0, 0.1, 8, 0.0, 0.04, False),
        Geometry(4, 8, 2, 4, 64, 0.01, 1),
        0.02,
    )
    sensor, host = _clocks()
    archive = dict(
        frames=np.full((60, 20, 20), 150, dtype=np.uint8),
        host_timestamp_ns=host,
        sensor_timestamp_ns=sensor,
        trigger_host_timestamp_ns=np.asarray(host[50]),
        pre_trigger_count=np.asarray(51),
        trigger_source=np.str_(source),
        _capture_npz_sha256="capture-hash",
    )
    result = fusion.process_camera_fusion(fusion.build_context(**kwargs), archive)
    assert result["club_delivery"]["status"] == "rejected_no_observed_contact"
    assert result["club_delivery"]["club_path_deg"] is None


def test_ball_flight_candidate_window_follows_observed_contact_not_late_save_trigger(monkeypatch):
    from openflight.camera.ball_flight import estimate_camera_ball_flight
    from tests.test_camera_ball_flight import (
        _GEOMETRY_320,
        _departing_ball_clip,
        _evidence,
        _stub_the_sweep,
    )

    seen = []
    _stub_the_sweep(monkeypatch, seen)
    stamps = 1_000_000_000 + np.arange(40, dtype=np.int64) * 3_500_000
    frames = _departing_ball_clip(19)
    windows = []
    results = []
    for trigger in (20, 27):
        seen.clear()
        results.append(
            estimate_camera_ball_flight(
                frames,
                stamps,
                trigger_ns=int(stamps[trigger]),
                trigger_frame_index=trigger,
                range_evidence=_evidence(),
                geometry=_GEOMETRY_320,
                ops_ball_speed_mph=100.0,
                sensor_timestamps_ns=stamps,
            )
        )
        assert seen
        windows.append(seen[0]["frame_indices"])
    assert windows[0] == windows[1] == list(range(20, 35))
    assert results[0] == results[1]


def test_observed_native_contact_preserves_delivery_when_save_event_is_delayed(monkeypatch):
    _patch_scene(monkeypatch, [])
    sensor, host = _clocks()
    results = [
        delivery.estimate_chained_delivery(
            np.full((60, 20, 20), 150, dtype=np.uint8),
            host,
            trigger_index=index,
            range_evidence=_radar(),
            geometry=_geometry(),
            ops_club_speed_mph=80.0,
            sensor_timestamp_ns=sensor,
            head_track=SimpleNamespace(trigger_source="ops_requested_capture"),
        )
        for index in (40, 47)
    ]
    assert results[0].club_path_deg is not None
    assert results[1].club_path_deg == results[0].club_path_deg
    assert results[1].attack_angle_deg == results[0].attack_angle_deg
    assert all(result.contact_source != "trigger_frame" for result in results)
