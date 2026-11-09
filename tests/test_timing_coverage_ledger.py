"""Opt-in diagnostics keep acquired, recorded-derived and fresh-replay facts separate."""

import json

import numpy as np
import pytest

from scripts.analysis import analyze_tester_session as runner, replay_raw_fusion
from tests.test_full_shot_replay import prepared_signals


def test_selected_temporal_support_is_copied_without_mutating_producer():
    from copy import deepcopy

    from openflight.timing_coverage import _selection

    support = {
        "attack_angle_deg": {
            "model": "quadratic_tangent",
            "reasons": ["sensor cadence gap in contributing support"],
            "reconstruction_windows": [[2, 5], [5, 6]],
            "cadence": {"gaps": [{"after_frame": 3, "frames_missing": 2}]},
        }
    }
    processing = {"club_delivery": {"status": "approach_mixed", "temporal_support": support}}
    original = deepcopy(processing)
    selected = _selection(processing)
    assert selected["temporal_support"] == support
    assert processing == original
    selected["temporal_support"]["attack_angle_deg"]["cadence"]["gaps"][0]["frames_missing"] = 99
    selected["temporal_support"]["attack_angle_deg"]["reasons"].append("consumer annotation")
    assert processing == original
    support["attack_angle_deg"]["reconstruction_windows"][0][0] = 0
    assert selected["temporal_support"]["attack_angle_deg"]["reconstruction_windows"][0] == [2, 5]


def test_requested_ledger_preserves_recorded_provenance_without_borrowing_it_for_fresh(
    tmp_path, monkeypatch
):
    import openflight.timing_coverage as diagnostics

    observed = []
    original = diagnostics.fresh_full_shot_coverage

    def observe(shot, produced, archive):
        observed.append((shot, produced, archive))
        return original(shot, produced, archive)

    monkeypatch.setattr(diagnostics, "fresh_full_shot_coverage", observe)
    root, session = prepared_signals(tmp_path)
    events = [json.loads(line) for line in session.read_text().splitlines()]
    recorded = next(event for event in events if event["type"] == "shot_detected")
    recorded["stage_timing"] = {"schema": "original_host_timing", "marker": 12345678901234567}
    recorded["camera_fusion_processing"] = {
        "club_delivery": {
            "status": "recorded_only",
            "clock": "recorded_other_clock",
            "contact_t_s": 999.0,
        }
    }
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    args = runner._replay_args(session, 1, root)
    args.timing_coverage = True
    report = replay_raw_fusion.replay(args)
    assert len(report["stages"]["full_shot"]["metrics"]) == 37
    assert "timing_coverage" in report
    ledger = report["timing_coverage"]
    assert ledger["recorded"]["stage_timing"] == recorded["stage_timing"]
    assert ledger["recorded"]["camera_selection"]["contact_t_s"] == 999.0
    fresh = ledger["fresh_full_shot"]
    assert fresh["origin"] == "fresh_full_shot_producers"
    assert len(observed) == 1
    actual_shot, actual_produced, actual_archive = observed[0]
    actual_club = actual_produced.get("camera_fusion_processing", {}).get("club_delivery", {})
    assert fresh["camera"]["selection"]["contact_t_s"] == actual_club.get("contact_t_s")
    assert fresh["camera"]["selection"]["status"] == actual_club.get("status")
    assert fresh["iwr"]["launch_status"] == actual_produced.get("iwr6843_launch_status")
    assert fresh["ops_buffer_coverage"] == getattr(actual_shot, "ops_buffer_coverage", None)
    assert ledger["session_sha256"] == report["session_sha256"]
    assert (
        ledger["standalone_replay"]["ops_capture_payload_sha256"]
        == report["stages"]["ops"]["canonical_capture_payload_sha256"]
    )
    assert fresh["camera"]["capture_npz_sha256"] == actual_archive["_capture_npz_sha256"]
    assert "stage_timing" not in fresh
    assert ledger["physical_timing_qualified"] is False
    assert ledger["physical_impact_epoch"] is None


def archive(count=20, pre=10):
    origin = 2**54 + 3
    return {
        "frames": np.zeros((count, 4, 4), np.uint8),
        "sensor_timestamp_ns": origin + np.arange(count, dtype=np.int64) * 2_000_000,
        "host_timestamp_ns": np.arange(count, dtype=np.int64) * 2_000_000 + 10,
        "pre_trigger_count": np.array(pre),
    }


def test_camera_retention_and_inclusive_search_are_distinct_and_preserve_integer_ns():
    from openflight.timing_coverage import camera_coverage

    data = archive()
    record = camera_coverage(data)
    assert record["retained"]["first_timestamp_ns"] == 2**54 + 3
    assert record["retained"]["last_timestamp_ns"] == int(data["sensor_timestamp_ns"][-1])
    assert record["search"]["first_last_rest_frame"] == 1
    assert record["search"]["last_last_rest_frame_inclusive"] == 18
    assert record["search"]["presence_fallback_last_candidate_inclusive"] == 17
    assert record["search"]["selection_guaranteed"] is False


@pytest.mark.parametrize("fault", ["missing_host", "nonmonotonic_both", "invalid_pre_count"])
def test_missing_or_malformed_camera_times_are_not_reconstructed(fault):
    from openflight.timing_coverage import camera_coverage

    data = archive()
    if fault == "missing_host":
        data.pop("host_timestamp_ns")
    elif fault == "nonmonotonic_both":
        data["host_timestamp_ns"][:] = 0
        data["sensor_timestamp_ns"][:] = 0
    else:
        data["pre_trigger_count"] = np.array(999)
    record = camera_coverage(data)
    if fault == "invalid_pre_count":
        assert record["retained"]["status"] == "available"
        assert record["search"]["status"] == "unavailable"
    else:
        assert record["retained"]["status"] == "unavailable"
    assert record["physical_timing_qualified"] is False


def test_legacy_qualified_mapping_is_only_a_recorded_conditional_assumption():
    from openflight.timing_coverage import timing_coverage_report

    events = [
        {"type": "session_start", "session_uuid": "own"},
        {"type": "shot_detected", "shot_number": 1},
        {
            "type": "rolling_buffer_capture",
            "shot_number": 1,
            "trigger_timestamp_source": "ops_clock_sync",
            "clock_sync_offset_s": 1.2,
        },
    ]
    report = {"session_uuid": "own", "shot_number": 1, "stages": {}}
    ledger = timing_coverage_report(events, report)
    mapping = ledger["recorded"]["ops_clock_mapping"]
    assert mapping["status"] == "unavailable"
    assert ledger["recorded"]["ops_trigger"]["trigger_timestamp_source"] == "ops_clock_sync"
    assert mapping["physical_sample_bound_qualified"] is False
    assert "not a recorded bound" in mapping["legacy_policy_caveat"]
    assert ledger["native_journal_join"]["status"] == "unavailable"


def test_mismatched_fresh_identity_is_refused_without_replacing_it_with_recorded_data():
    from openflight.timing_coverage import timing_coverage_report

    events = [
        {"type": "session_start", "session_uuid": "own"},
        {"type": "shot_detected", "shot_number": 1},
    ]
    report = {
        "session_uuid": "own",
        "shot_number": 1,
        "stages": {
            "full_shot": {
                "timing_coverage": {
                    "origin": "fresh_full_shot_producers",
                    "session_uuid": "other",
                    "shot_number": 1,
                }
            }
        },
    }
    ledger = timing_coverage_report(events, report)
    assert ledger["fresh_full_shot"]["status"] == "refused"
    assert ledger["fresh_full_shot"]["reason"] == "identity_mismatch"


def test_opt_in_ledger_does_not_change_metrics_or_default_report_shape(tmp_path):
    root, session = prepared_signals(tmp_path)
    args = runner._replay_args(session, 1, root)
    baseline = replay_raw_fusion.replay(args)
    assert "timing_coverage" not in baseline
    assert "timing_coverage" not in baseline["stages"]["full_shot"]
    args.timing_coverage = True
    report = replay_raw_fusion.replay(args)
    assert report["stages"]["full_shot"]["metrics"] == baseline["stages"]["full_shot"]["metrics"]


@pytest.mark.parametrize("count", [1, 2])
def test_tiny_clips_have_no_fallback_candidate(count):
    from openflight.timing_coverage import camera_coverage

    result = camera_coverage(archive(count, 1))
    assert result["retained"]["status"] == "available"
    assert (
        result["search"]["status"] == "unavailable"
        or result["search"]["presence_fallback_last_candidate_inclusive"] is None
    )


def test_exposure_priority_and_real_raw_count_precondition():
    from openflight.timing_coverage import camera_coverage

    data = archive()
    data["pre_trigger_count_by_exposure"] = np.array(6)
    data["pre_trigger_count_by_capture_event"] = np.array(8)
    assert camera_coverage(data)["search"]["trigger_frame_index"] == 7
    data["pre_trigger_count"] = np.array(999)
    assert camera_coverage(data)["search"]["status"] == "unavailable"


def test_selected_clock_fallback_and_independent_contact():
    from types import SimpleNamespace

    from openflight.timing_coverage import camera_coverage, fresh_full_shot_coverage

    data = archive()
    data["sensor_timestamp_ns"][:] = 0
    assert camera_coverage(data)["timestamp_source"] == "host_timestamp_ns"
    produced = {
        "camera_fusion_processing": {
            "club_delivery": {
                "clock": "sensor_timestamp_ns",
                "contact_t_s": 1.25,
                "head_positions": [{"t_s": 1.1}, {"t_s": float("nan")}],
            }
        }
    }
    result = fresh_full_shot_coverage(SimpleNamespace(shot_number=1), produced, data)
    assert result["camera"]["selection"]["contact_t_s"] == 1.25
    assert result["camera"]["selection_support"]["reason"] == "contact_clock_differs_from_archive"
    assert result["camera"]["selection"]["head_position_times"]["values"] == [1.1]


@pytest.mark.parametrize("helper", ["fresh_full_shot_coverage", "timing_coverage_report"])
def test_diagnostic_failure_cannot_erase_fullshot_metrics(tmp_path, monkeypatch, helper):
    import openflight.timing_coverage as diagnostics

    root, session = prepared_signals(tmp_path)
    args = runner._replay_args(session, 1, root)
    baseline = replay_raw_fusion.replay(args)

    def fail(*args, **kwargs):
        raise ValueError("diagnostic failure")

    monkeypatch.setattr(diagnostics, helper, fail)
    args.timing_coverage = True
    report = replay_raw_fusion.replay(args)
    assert len(report["stages"]["full_shot"]["metrics"]) == 37
    assert report["stages"]["full_shot"]["metrics"] == baseline["stages"]["full_shot"]["metrics"]
    result = (
        report["timing_coverage"]
        if helper == "timing_coverage_report"
        else report["timing_coverage"]["fresh_full_shot"]
    )
    assert result["reason"] == "diagnostic_error"


def test_direct_fresh_iwr_support_survives_absent_camera_context():
    from types import SimpleNamespace

    from openflight.iwr6843.tracking import Geometry
    from openflight.timing_coverage import fresh_full_shot_coverage

    geometry = Geometry(24, 24, 2, 4, 64, 0.003, 16)
    evidence = SimpleNamespace(
        status="accepted",
        geometry=geometry,
        impact_t_s=0.02,
        track=SimpleNamespace(t_first=0.03, t_last=0.04, n_inliers=12),
    )
    shot = SimpleNamespace(shot_number=1, iwr6843_ball_range_evidence=evidence)
    result = fresh_full_shot_coverage(shot, {}, None)
    support = result["iwr"]["range_geometry"]["ball"]
    assert support["fit_support"]["t_first_s"] == 0.03
    assert support["fit_support"]["t_last_s"] == 0.04
    assert support["nominal_capture_duration_s"] == geometry.capture_duration_s
    assert result["camera"]["retained"]["status"] == "unavailable"


@pytest.mark.parametrize("source", ["recorded", "fresh"])
def test_nonfinite_diagnostic_metadata_cannot_prevent_json_report(tmp_path, monkeypatch, source):
    import openflight.timing_coverage as diagnostics

    root, session = prepared_signals(tmp_path)
    if source == "recorded":
        events = [json.loads(line) for line in session.read_text().splitlines()]
        next(row for row in events if row["type"] == "shot_detected")["pipeline_timing"] = {
            "bad": float("nan")
        }
        session.write_text("".join(json.dumps(row) + "\n" for row in events))
    else:
        monkeypatch.setattr(
            diagnostics, "fresh_full_shot_coverage", lambda *args: {"bad": float("nan")}
        )
    args = runner._replay_args(session, 1, root)
    baseline = replay_raw_fusion.replay(args)
    args.timing_coverage = True
    report = replay_raw_fusion.replay(args)
    assert report["stages"]["full_shot"]["metrics"] == baseline["stages"]["full_shot"]["metrics"]
    json.dumps(report, allow_nan=False)
    result = (
        report["timing_coverage"]
        if source == "recorded"
        else report["timing_coverage"]["fresh_full_shot"]
    )
    assert result["status"] == "unavailable" and result["reason"] == "diagnostic_error"
