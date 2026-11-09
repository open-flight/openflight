"""Read-only coverage facts; no clock mapping, physical epoch or metric selection."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict
from math import isfinite

import numpy as np

from openflight.camera.club_delivery import (
    IMPACT_POST_TRIGGER_MAX,
    IMPACT_PRE_TRIGGER_MAX,
    frame_clock,
)
from openflight.camera.triggered_buffer import exposure_trigger_index


def _unavailable(reason):
    return {"status": "unavailable", "reason": reason}


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def camera_coverage(archive):
    """Retained clock coordinates and detector candidate bounds, never optical phase."""
    result = {
        "origin": "saved_camera_archive",
        "physical_timing_qualified": False,
        "optical_exposure_phase_qualified": False,
        "retained": _unavailable("camera_archive_unavailable"),
        "search": _unavailable("camera_archive_unavailable"),
    }
    if archive is None:
        return result
    try:
        frames = np.asarray(archive["frames"])
        host = np.asarray(archive["host_timestamp_ns"])
        if frames.ndim != 3 or not len(frames) or host.shape != (len(frames),):
            raise ValueError("frame_clock_shape_invalid")
        stamps, source = frame_clock(host, archive.get("sensor_timestamp_ns"))
        if np.asarray(archive[source]).dtype.kind not in "iu":
            raise ValueError("selected_frame_clock_not_integer")
        if np.any(stamps < 0) or (len(stamps) > 1 and np.any(np.diff(stamps) <= 0)):
            raise ValueError("selected_frame_clock_not_increasing")
        result["timestamp_source"] = source
        result["retained"] = {
            "status": "available",
            "frame_count": len(frames),
            "first_timestamp_ns": int(stamps[0]),
            "last_timestamp_ns": int(stamps[-1]),
            "timestamps_ns": [int(stamp) for stamp in stamps],
            "meaning": "saved frame timestamp coordinates; exposure phase unqualified",
        }
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        result["retained"] = _unavailable(str(error))
        result["search"] = _unavailable("usable_frame_clock_unavailable")
        return result
    try:
        raw = np.asarray(archive["pre_trigger_count"])
        if raw.shape != () or raw.dtype.kind not in "iu" or not 1 <= int(raw) <= len(frames):
            raise ValueError("pre_trigger_count_invalid")
        by_exposure = exposure_trigger_index(archive, len(frames))
        trigger = int(raw) - 1 if by_exposure is None else by_exposure
        end = min(len(frames) - 2, trigger + IMPACT_POST_TRIGGER_MAX)
        if end < max(0, trigger - IMPACT_PRE_TRIGGER_MAX):
            raise ValueError("club_last_rest_candidate_window_empty")
        result["search"] = {
            "status": "available",
            "scope": "process_camera_fusion club last-rest candidate window",
            "contact_override_caveat": "measured_contact can bypass this detector window",
            "trigger_frame_index": trigger,
            "trigger_index_source": "pre_trigger_count"
            if by_exposure is None
            else "exposure_trigger_index",
            "first_last_rest_frame": max(0, trigger - IMPACT_PRE_TRIGGER_MAX),
            "last_last_rest_frame_inclusive": end,
            "presence_fallback_last_candidate_inclusive": (
                min(end, len(frames) - 3)
                if min(end, len(frames) - 3) >= max(0, trigger - IMPACT_PRE_TRIGGER_MAX)
                else None
            ),
            "presence_fallback_requires_following_frames": 2,
            "selection_guaranteed": False,
        }
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        result["search"] = _unavailable(str(error))
    return result


def _selection(processing):
    club = _mapping(_mapping(processing).get("club_delivery"))
    result = {
        key: deepcopy(club.get(key))
        for key in (
            "status",
            "clock",
            "impact_frame",
            "contact_t_s",
            "contact_source",
            "contact_sigma_ms",
            "path_window_frames",
            "range_query_diagnostics",
            "attack_contact_selection",
            "temporal_support",
            "attack_angle_read_before_contact_ms",
        )
    }
    result["head_position_times"] = {
        "origin": "camera_fusion_processing.club_delivery.head_positions[].t_s",
        "clock": club.get("clock"),
        "unit": "seconds; copied producer coordinates, no epoch reconstructed",
        "values": [
            row["t_s"]
            for row in club.get("head_positions", [])
            if isinstance(row, Mapping)
            and isinstance(row.get("t_s"), (int, float))
            and not isinstance(row["t_s"], bool)
            and isfinite(row["t_s"])
        ],
    }
    return result


def _range_support(evidence):
    if evidence is None:
        return _unavailable("fresh_range_evidence_unavailable")
    return {
        "origin": "fresh_shot_range_evidence",
        "status": evidence.status,
        "geometry": asdict(evidence.geometry),
        "nominal_capture_duration_s": evidence.geometry.capture_duration_s,
        "fit_support": {
            "t_first_s": evidence.track.t_first,
            "t_last_s": evidence.track.t_last,
            "n_inliers": evidence.track.n_inliers,
            "origin": "fresh_shot_range_evidence.track",
            "clock": "producer IWR capture-relative seconds",
        },
        "impact_t_s": evidence.impact_t_s,
        "meaning": "producer nominal frame domain and fitted anchor; not measured ADC aperture or physical impact epoch",
    }


def _pilot_camera_support(camera):
    selected = camera["selection"]
    retained = camera["retained"]
    if retained["status"] != "available" or selected.get("clock") != camera.get("timestamp_source"):
        return _unavailable("own_contact_and_frame_clock_unavailable_or_different")
    stamps = retained["timestamps_ns"]
    frame, contact = selected.get("impact_frame"), selected.get("contact_t_s")
    if (
        type(frame) is not int
        or not 0 <= frame < len(stamps) - 1
        or type(contact) not in (int, float)
        or not isfinite(contact)
    ):
        return _unavailable("own_selected_contact_or_bracketing_frames_unavailable")
    low, high = max(0, frame - 5), min(len(stamps) - 1, frame + 5)
    intervals = np.diff(np.asarray(stamps[low : high + 1], dtype=np.int64))
    median = float(np.median(intervals))
    width = stamps[frame + 1] - stamps[frame]
    heads = selected["head_position_times"]["values"]
    pre = [value for value in heads if value < contact]
    flight = camera["flight_support"]
    return {
        "status": "same_declared_frame_clock",
        "clock": selected["clock"],
        "selected_last_rest_frame": frame,
        "retained_frame_count": len(stamps),
        "bracket_frames": [frame, frame + 1],
        "bracket_interval_ns": width,
        "local_interval_median_ns": median,
        "local_median_frames": [low, high],
        "bracket_to_local_median_ratio": width / median,
        "contact_from_clip_start_ms": (contact - stamps[0] / 1e9) * 1000,
        "clip_end_after_contact_ms": (stamps[-1] / 1e9 - contact) * 1000,
        "contact_in_fixed_bracket": stamps[frame] / 1e9 <= contact <= stamps[frame + 1] / 1e9,
        "search_membership": camera.get("selection_support"),
        "search_frame_window": camera.get("search"),
        "precontact_head_positions": len(pre),
        "head_history_before_model_contact_ms": (contact - min(pre)) * 1000 if pre else None,
        "departure_support": {
            key: flight.get(key)
            for key in (
                "status",
                "n_points",
                "first_frame",
                "last_frame",
                "timestamp_source",
                "timing_anchor",
            )
        },
        "frame_cadence": _mapping(selected.get("temporal_support")),
        "model_contact_only": True,
        "physical_timing_qualified": False,
    }


def _contact_comparison(fresh, camera_stage):
    own = _mapping(_mapping(fresh).get("camera"))
    other = _mapping(_mapping(camera_stage).get("recorded_context"))
    first, second = _mapping(own.get("selection")), _selection(_mapping(other.get("replay")))
    if not own.get("capture_npz_sha256") or own["capture_npz_sha256"] != other.get(
        "capture_npz_sha256"
    ):
        return _unavailable("two_own_contact_models_on_same_verified_clip_unavailable")
    values = [first.get("contact_t_s"), second.get("contact_t_s")]
    if (
        not first.get("clock")
        or first["clock"] != second.get("clock")
        or any(type(value) not in (int, float) or not isfinite(value) for value in values)
    ):
        return _unavailable("two_own_finite_contact_models_on_same_declared_clock_unavailable")
    return {
        "status": "reported",
        "clock": first["clock"],
        "full_shot_contact_t_s": values[0],
        "standalone_camera_contact_t_s": values[1],
        "full_minus_standalone_ms": (values[0] - values[1]) * 1000,
        "origins": [
            "fresh_full_shot.camera.selection",
            "standalone_camera_current_producer_recorded_context",
        ],
        "winner": None,
        "physical_timing_qualified": False,
    }


def fresh_full_shot_coverage(shot, produced, archive):
    """Only actual objects from this full-shot producer invocation enter this subset."""
    selection = _selection(produced.get("camera_fusion_processing"))
    camera = camera_coverage(archive)
    camera["selection"] = selection
    ball = _mapping(_mapping(produced.get("camera_fusion_processing")).get("ball_estimate"))
    camera["flight_support"] = {
        "origin": "fresh_camera_fusion_processing.ball_estimate",
        **{
            key: deepcopy(ball.get(key))
            for key in (
                "status",
                "n_points",
                "first_frame",
                "last_frame",
                "timestamp_source",
                "timing_anchor",
                "contact_frame",
                "range_evidence_status",
                "range_query_diagnostics",
            )
        },
        "meaning": "producer-selected flight frames only; no physical exposure phase inferred",
    }
    camera["capture_npz_sha256"] = _mapping(archive).get("_capture_npz_sha256")
    source = camera.get("timestamp_source")
    if source is None or selection["clock"] is None:
        camera["selection_support"] = _unavailable("contact_or_archive_clock_unavailable")
    elif selection["clock"] != source:
        camera["selection_support"] = _unavailable("contact_clock_differs_from_archive")
    else:
        search = camera["search"]
        frame = selection["impact_frame"]
        comparable = (
            search["status"] == "available"
            and isinstance(frame, int)
            and not isinstance(frame, bool)
        )
        camera["selection_support"] = {
            "status": "same_declared_frame_clock" if comparable else "unavailable",
            "selected_last_rest_in_search": (
                search["first_last_rest_frame"] <= frame <= search["last_last_rest_frame_inclusive"]
                if comparable
                else None
            ),
            "physical_timing_qualified": False,
            "meaning": "window membership only; measured_contact may bypass detector",
        }
    camera["pilot_support"] = _pilot_camera_support(camera)
    return {
        "origin": "fresh_full_shot_producers",
        "status": "available",
        "session_uuid": getattr(shot, "camera_fusion_session_uuid", None),
        "shot_number": shot.shot_number,
        "physical_timing_qualified": False,
        "ops_buffer_coverage": deepcopy(getattr(shot, "ops_buffer_coverage", None)),
        "ops_support_meaning": "spectral sample-relative support, not physical contact",
        "camera": camera,
        "iwr": {
            "launch_status": produced.get("iwr6843_launch_status"),
            "range_geometry": {
                kind: _range_support(getattr(shot, "iwr6843_" + kind + "_range_evidence", None))
                for kind in ("ball", "club")
            },
            "meaning": "fresh producer geometry; nominal capture domain is not measured ADC aperture",
        },
    }


def _one(events, kind, number):
    rows = [row for row in events if row.get("type") == kind and row.get("shot_number") == number]
    return rows[0] if len(rows) == 1 else {}


def timing_coverage_report(events, report, camera_archive=None, *, native_run_root=None):
    """Join already selected own-shot evidence without filling missing clock witnesses."""
    number = report.get("shot_number")
    starts = [row for row in events if row.get("type") == "session_start"]
    if len(starts) != 1 or starts[0].get("session_uuid") != report.get("session_uuid"):
        return {
            "status": "refused",
            "reason": "identity_mismatch",
            "physical_timing_qualified": False,
        }
    shot = _one(events, "shot_detected", number)
    ops = _one(events, "rolling_buffer_capture", number)
    iwr = _one(events, "iwr6843_capture", number)
    stages = _mapping(report.get("stages"))
    full = _mapping(stages.get("full_shot"))
    fresh = deepcopy(full.get("timing_coverage"))
    if not isinstance(fresh, dict):
        fresh = _unavailable("fresh_full_shot_subset_unavailable")
    elif fresh.get("status") != "unavailable" and (
        fresh.get("session_uuid") != report.get("session_uuid")
        or fresh.get("shot_number") != number
    ):
        fresh = {"status": "refused", "reason": "identity_mismatch"}
    native = _unavailable("native_snapshot_root_unavailable")
    if native_run_root is not None:
        from openflight.native_timing_coverage import selected_native_coverage  # noqa: PLC0415

        native = selected_native_coverage(events, report, native_run_root)
        if native.get("status") == "reported" and "timing_chain" in native:
            camera = _mapping(_mapping(fresh).get("camera"))
            own_camera = _mapping(_mapping(native.get("components")).get("camera"))
            fresh_hash, own_hash = (
                camera.get("capture_npz_sha256"),
                own_camera.get("archive_sha256"),
            )
            if fresh_hash and own_hash:
                native["timing_chain"]["camera_support"] = (
                    {
                        "status": "reported",
                        "capture_npz_sha256": own_hash,
                        "pilot_support": deepcopy(camera.get("pilot_support")),
                        "selection": deepcopy(camera.get("selection")),
                        "strike_corroboration": deepcopy(full.get("strike_corroboration")),
                        "physical_timing_qualified": False,
                    }
                    if fresh_hash == own_hash
                    else {
                        "status": "refused",
                        "reason": "fresh_camera_digest_differs_from_native_attempt",
                    }
                )
    return {
        "schema": "openflight.timing_coverage.v1",
        "status": "reported",
        "session_uuid": report.get("session_uuid"),
        "shot_number": number,
        "session_sha256": report.get("session_sha256"),
        "physical_timing_qualified": False,
        "physical_impact_epoch": None,
        "cross_sensor_offset_ns": None,
        "recorded": {
            "origin": "original_session_events",
            "selected_event_counts": {
                kind: sum(
                    row.get("type") == kind and row.get("shot_number") == number for row in events
                )
                for kind in ("shot_detected", "rolling_buffer_capture", "iwr6843_capture")
            },
            "event_selection_policy": "fields unavailable unless exactly one own-shot event; no nearest-event join",
            "stage_timing": deepcopy(shot.get("stage_timing")),
            "ops_stage_timing": deepcopy(ops.get("stage_timing")),
            "pipeline_ms": deepcopy(shot.get("pipeline_ms")),
            "pipeline_timing": deepcopy(shot.get("pipeline_timing")),
            "field_origins": {
                "stage_timing": "shot_detected.stage_timing",
                "ops_stage_timing": "rolling_buffer_capture.stage_timing",
                "pipeline_ms": "shot_detected.pipeline_ms",
                "pipeline_timing": "shot_detected.pipeline_timing",
            },
            "timing_meaning": "recorded duration/provenance contracts; no absolute anchors inferred",
            "camera_selection": _selection(shot.get("camera_fusion_processing")),
            "ops_device_coverage": {
                "origin": "rolling_buffer_capture",
                "sample_time": deepcopy(ops.get("sample_time")),
                "trigger_time": deepcopy(ops.get("trigger_time")),
                "sample_count": len(ops["i_samples"])
                if isinstance(ops.get("i_samples"), list)
                else None,
                "configured_sample_rate_hz": _mapping(report.get("replay_inputs")).get(
                    "ops_sample_rate_hz"
                ),
                "configured_rate_origin": "replay_inputs.ops_sample_rate_hz",
                "input_sources": deepcopy(_mapping(report.get("replay_inputs")).get("sources")),
                "meaning": "device/sample coordinates; no physical contact mapping",
            },
            "ops_trigger": {
                key: deepcopy(ops.get(key))
                for key in (
                    "trigger_type",
                    "trigger_timestamp",
                    "trigger_timestamp_source",
                    "first_byte_timestamp",
                    "clock_sync_offset_s",
                    "post_trigger_duration_ms",
                    "capture_id",
                )
            },
            "ops_clock_mapping": {
                "status": "unavailable",
                "physical_sample_bound_qualified": False,
                "reason": "raw capture event records no sample-to-host mapping witness",
                "legacy_policy_caveat": "Separate pi_trace_summary qualified_shared_edge policy uses a conditional +/-128-sample assumption; it is not a recorded bound for this shot",
            },
            "iwr": {
                key: deepcopy(iwr.get(key))
                for key in (
                    "dump_transfer_timing",
                    "dump_duration_s",
                    "gate_to_request_ns",
                    "gate_to_request_uncertainty_ns",
                    "runtime_config_sha256",
                )
            },
            "native_association": {
                "declared": deepcopy(shot.get("native_sensor_timing")),
                "journals_verified": False,
                "physical_timing_qualified": False,
            },
        },
        "standalone_replay": {
            "origin": "standalone_recorded_context_replay",
            "ops_capture_payload_sha256": _mapping(stages.get("ops")).get(
                "canonical_capture_payload_sha256"
            ),
            "iwr_status": _mapping(stages.get("iwr6843")).get("status"),
            "camera": camera_coverage(camera_archive),
        },
        "fresh_full_shot": fresh,
        "contact_model_comparison": _contact_comparison(fresh, _mapping(stages.get("camera"))),
        "native_journal_join": native,
        "limitations": [
            "software counter mappings are conditional; physical sensor phases remain unqualified",
            "replay performance is workstation processing, not acquired-host latency",
            "identity/digests have only the existing loaders' verification scope",
        ],
    }
