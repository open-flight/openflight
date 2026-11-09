"""Software strike corroboration from owned evidence, never physical timing proof."""

import hashlib
from copy import deepcopy
from dataclasses import asdict
from math import isfinite

import numpy as np

from openflight.iwr6843.range_evidence import extract_moving_ball_range_track
from openflight.iwr6843.runtime import OPS_TRACK_SPEED_TOLERANCE_FRAC
from openflight.iwr6843.shot import (
    REJECT_MIN_INLIERS,
    REJECT_MIN_SPAN_S,
    REJECT_RMS_BINS,
)
from openflight.iwr6843.tracking import MPH_PER_MS


def _finite(value):
    return (
        isinstance(value, (int, float, np.integer, np.floating))
        and not isinstance(value, (bool, np.bool_))
        and isfinite(value)
    )


def _digest(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _plain(value):
    """Retained refused evidence must remain strict JSON, including failed fits."""
    if isinstance(value, np.generic):
        return _plain(value.item())
    if isinstance(value, dict):
        return {str(key): _plain(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(child) for child in value]
    if isinstance(value, float):
        return value if isfinite(value) else None
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return f"unsupported:{type(value).__name__}"


def _identity_valid(identity):
    if not isinstance(identity, dict) or not any(
        _digest(identity.get(key)) for key in ("expected_iwr_sha256", "expected_camera_sha256")
    ):
        return False
    native = all(
        isinstance(identity.get(key), str) and identity[key].strip()
        for key in ("event_id", "arm_id", "host_boot", "capture_id")
    )
    number = identity.get("shot_number")
    replay = (
        isinstance(identity.get("session_uuid"), str)
        and bool(identity["session_uuid"].strip())
        and isinstance(number, int)
        and not isinstance(number, bool)
        and number > 0
        and _digest(identity.get("ops_capture_sha256"))
    )
    return native or replay


def pending(identity):
    """Require a decision for this explicit capture; legacy shots remain separate."""
    return {
        "schema": "openflight.strike_corroboration.v1",
        "policy": "native_sensor_tracks_v1",
        "status": "pending",
        "identity": _plain(identity),
        "reason": "own_capture_evidence_pending",
        "evidence": [],
        "physical_timing_qualified": False,
        "meaning": "software evidence policy, not physical ball identity or impact timing",
    }


def required(shot):
    """Only explicitly enrolled candidates use this admission policy."""
    extras = getattr(shot, "extras", None)
    return (
        bool(getattr(shot, "native_strike_required", False))
        or (isinstance(extras, dict) and "native_sensor_timing" in extras)
        or getattr(shot, "strike_corroboration", None) is not None
    )


def accepted(shot):
    """Preserve legacy routes; enrolled candidates require corroboration."""
    record = getattr(shot, "strike_corroboration", None)
    if not required(shot):
        return True
    return (
        isinstance(record, dict)
        and record.get("schema") == "openflight.strike_corroboration.v1"
        and record.get("policy") == "native_sensor_tracks_v1"
        and record.get("status") == "corroborated"
        and isinstance(record.get("evidence"), list)
        and any(_supported(row, record.get("identity")) for row in record["evidence"])
    )


def _supported(evidence, identity):
    if not isinstance(evidence, dict) or evidence.get("identity") != identity:
        return False
    if evidence.get("status") != "supported":
        return False
    if evidence.get("kind") == "camera_rest_departure_track":
        return _camera_supported(evidence, identity)
    if evidence.get("kind") != "iwr_receding_range_track":
        return False
    if evidence.get("selector_status") != "selected":
        return False
    support = evidence.get("support", {})
    consistency = evidence.get("ops_consistency", {})
    if not isinstance(support, dict) or not isinstance(consistency, dict):
        return False
    fields = ("speed_ms", "slope_bins", "rms_bins", "t_first", "t_last")
    if not all(_finite(support.get(key)) for key in fields):
        return False
    count = support.get("n_inliers")
    digest = evidence.get("capture_sha256")
    return (
        _identity_valid(identity)
        and _digest(digest)
        and digest == identity.get("expected_iwr_sha256")
        and support["speed_ms"] > 0
        and support["slope_bins"] > 0
        and 0 <= support["rms_bins"] < REJECT_RMS_BINS
        and isinstance(count, int)
        and not isinstance(count, bool)
        and count >= REJECT_MIN_INLIERS
        and 0 <= support["t_first"] < support["t_last"]
        and support["t_last"] - support["t_first"] >= REJECT_MIN_SPAN_S
        and support.get("low_confidence") is False
        and support.get("ambiguity") is None
        and consistency.get("selection_used_ops") is False
        and _finite(consistency.get("ops_speed_mph"))
        and consistency["ops_speed_mph"] > 0
        and _finite(consistency.get("relative_speed_error"))
        and 0 <= consistency["relative_speed_error"] <= OPS_TRACK_SPEED_TOLERANCE_FRAC
    )


def decide(identity, evidence):
    """Keep every refusal while admitting only supported own-capture primitives."""
    record = pending(identity)
    rows = _plain(list(evidence)) if isinstance(evidence, (list, tuple)) else []
    corroborated = any(_supported(row, identity) for row in rows)
    record.update(
        status="corroborated" if corroborated else "unconfirmed",
        reason="own_sensor_moving_track" if corroborated else "no_supported_own_strike_evidence",
        evidence=rows,
    )
    return record


def iwr_evidence(raw, identity, ops_speed_mph, club=None):
    """Use the OPS-blind raw selector, then disclose a separate OPS consistency check."""
    record = {
        "kind": "iwr_receding_range_track",
        "status": "unavailable",
        "identity": deepcopy(identity),
        "capture_sha256": None,
        "reason": "raw_iwr_unavailable",
        "physical_timing_qualified": False,
        "physical_association_qualified": False,
    }
    if not isinstance(raw, bytes) or not raw:
        return _plain(record)
    record["capture_sha256"] = hashlib.sha256(raw).hexdigest()
    if not _identity_valid(identity) or not _digest(identity.get("expected_iwr_sha256")):
        record.update(status="refused", reason="own_capture_identity_incomplete")
        return _plain(record)
    if identity.get("expected_iwr_sha256") not in (None, record["capture_sha256"]):
        record.update(status="refused", reason="owned_iwr_digest_mismatch")
        return _plain(record)
    try:
        result = extract_moving_ball_range_track(raw, club=club)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError) as error:
        record["reason"] = f"iwr_raw_track_unavailable:{type(error).__name__}"
        return _plain(record)
    record["selector_status"] = result.status
    record["scope"] = result.scope
    record["selector_diagnostics"] = (
        _plain(result.diagnostics)
        if isinstance(result.diagnostics, dict)
        else {"status": "unavailable", "reason": "selector_diagnostics_not_mapping"}
    )
    if result.capture_sha256 != record["capture_sha256"]:
        record.update(status="refused", reason="iwr_raw_digest_mismatch")
        return _plain(record)
    track = result.track
    if track is None:
        record["reason"] = "iwr_moving_track_not_found"
        return _plain(record)
    record["support"] = _plain(
        {
            key: deepcopy(getattr(track, key))
            for key in (
                "speed_ms",
                "slope_bins",
                "rms_bins",
                "n_inliers",
                "t_first",
                "t_last",
                "low_confidence",
                "ambiguity",
            )
        }
    )
    record["support"]["ambiguity"] = None if track.ambiguity is None else "competing_range_walk"
    record["support"]["coordinates"] = "aggregate fitted range walk; not raw point coordinates"
    error = (
        abs(track.speed_ms * MPH_PER_MS / ops_speed_mph - 1.0)
        if _finite(ops_speed_mph) and ops_speed_mph > 0 and _finite(track.speed_ms)
        else None
    )
    record["ops_consistency"] = {
        "selection_used_ops": False,
        "ops_speed_mph": ops_speed_mph if _finite(ops_speed_mph) else None,
        "relative_speed_error": error,
        "maximum_fraction": OPS_TRACK_SPEED_TOLERANCE_FRAC,
        "meaning": "consistency policy only; no physical event association or timing bound",
    }
    record.update(status="supported", reason="independent_raw_range_support")
    if result.status != "selected" or not _supported(record, identity):
        record.update(status="refused", reason="iwr_track_support_or_ops_consistency_unqualified")
    return _plain(record)


def _camera_supported(record, identity):
    from openflight.camera.ball_launch_fallback import MIN_POINTS_CAMERA_ONLY
    from openflight.camera.swing_tilt import MIN_RESTING_FRAMES

    rest, track = record.get("rest_observation"), record.get("track")
    if not _identity_valid(identity) or not isinstance(rest, dict) or not isinstance(track, list):
        return False
    if (
        not _digest(record.get("capture_sha256"))
        or not _digest(identity.get("expected_camera_sha256"))
        or record["capture_sha256"] != identity["expected_camera_sha256"]
    ):
        return False
    count = rest.get("frames_used")
    if (
        not isinstance(count, int)
        or count < MIN_RESTING_FRAMES
        or len(track) < MIN_POINTS_CAMERA_ONLY
    ):
        return False
    if (
        not all(_finite(rest.get(key)) for key in ("x_px", "y_px", "diameter_px"))
        or rest["diameter_px"] <= 0
    ):
        return False
    if (
        record.get("model_contact_used") is not False
        or record.get("ops_selection_used") is not False
    ):
        return False
    previous_frame, previous_time = -1, float("-inf")
    for point in track:
        if not isinstance(point, dict) or not all(
            _finite(point.get(key))
            for key in ("frame", "t_s", "x", "y", "diameter_px", "contrast_dn")
        ):
            return False
        if (
            point["frame"] <= previous_frame
            or point["t_s"] <= previous_time
            or point["diameter_px"] <= 0
        ):
            return False
        previous_frame, previous_time = point["frame"], point["t_s"]
    return True


def camera_evidence(archive, identity, rest_observation):
    """Reread an owned clip's resting outline and moving blobs, without launch fitting."""
    from openflight.camera import ball_launch_fallback, swing_tilt
    from openflight.camera.fallback_chain import first_post_index

    record = {
        "kind": "camera_rest_departure_track",
        "status": "unavailable",
        "identity": _plain(identity),
        "reason": "own_camera_observation_unavailable",
        "capture_sha256": None,
        "physical_timing_qualified": False,
        "physical_association_qualified": False,
        "model_contact_used": False,
        "ops_selection_used": False,
    }
    if not isinstance(archive, dict) or not isinstance(rest_observation, dict):
        return record
    digest = archive.get("_capture_npz_sha256")
    record["capture_sha256"] = digest
    if (
        not _identity_valid(identity)
        or not _digest(digest)
        or digest != identity.get("expected_camera_sha256")
    ):
        record.update(status="refused", reason="owned_camera_digest_or_identity_mismatch")
        return _plain(record)
    try:
        frames = np.asarray(archive["frames"])
        stamps = np.asarray(archive["sensor_timestamp_ns"])
        if frames.ndim != 3 or frames.dtype != np.uint8 or stamps.shape != (len(frames),):
            raise ValueError("camera_shape_invalid")
        if (
            stamps.dtype.kind not in "iu"
            or np.any(stamps < 0)
            or np.any(np.diff(stamps.astype(np.int64)) <= 0)
        ):
            raise ValueError("camera_clock_invalid")
        exposure = np.broadcast_to(np.asarray(archive["exposure_us"], dtype=float), stamps.shape)
        if not np.all(np.isfinite(exposure)) or np.any(exposure < 0):
            raise ValueError("camera_exposure_invalid")
        first = first_post_index(archive, len(frames))
        if not 0 < first < len(frames):
            raise ValueError("camera_trigger_outside_archive")
        rest = swing_tilt.resting_ball_px(
            frames, trigger_index=first - 1, box_px=rest_observation["box_px"]
        )
        if rest is None or any(
            rest[key] != rest_observation.get(key)
            for key in ("x_px", "y_px", "diameter_px", "frames_used")
        ):
            raise ValueError("same_clip_rest_not_reproduced")
        times = ball_launch_fallback.frame_times_s(stamps, exposure)
        if np.any(np.diff(times) <= 0):
            raise ValueError("camera_exposure_clock_invalid")
        track = ball_launch_fallback.track_launch_ball(
            frames,
            times,
            first_post_index=first,
            rest_px=(rest["x_px"], rest["y_px"]),
            rest_diameter_px=rest["diameter_px"],
        )
        record.update(
            status="supported",
            reason="own_observed_rest_and_departing_pixels",
            rest_observation=_plain(rest),
            track=_plain([asdict(point) for point in track]),
            clock="camera exposure-centre seconds relative to first saved sensor stamp; phase unqualified",
            archive_frame_count=len(frames),
            first_post_index=first,
            digest_provenance="caller-owned frozen NPZ loader digest; no new physical association",
        )
        if not _camera_supported(record, identity):
            record.update(status="refused", reason="camera_observed_track_support_unqualified")
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, RuntimeError) as error:
        record.update(status="unavailable", reason=f"camera_observation_unavailable:{error}")
    return _plain(record)
