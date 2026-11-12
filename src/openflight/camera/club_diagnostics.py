"""Optional current-pixel club observations inside the post-shot impact worker."""

from __future__ import annotations

import dataclasses
import hashlib
import itertools
import math

import numpy as np

from ..rig_geometry import geometry_fingerprint
from . import club_acquisition, impact_location
from .club_sequence import ClubAssociationGraph, ClubFrameIdentity, bind_observation

# pylint: disable=no-member


def _band_crossing(profile, start, step, level):
    index = start
    while 0 <= index + step < len(profile):
        other = index + step
        if (profile[index] < level) != (profile[other] < level):
            return index + step * (level - profile[index]) / (profile[other] - profile[index])
        index = other
    return None


def _bilinear_values(array, points):
    x, y = points[:, 0], points[:, 1]
    xi, yi = np.floor(x).astype(int), np.floor(y).astype(int)
    fx, fy = x - xi, y - yi
    return (
        (1 - fx) * (1 - fy) * array[yi, xi]
        + fx * (1 - fy) * array[yi, xi + 1]
        + (1 - fx) * fy * array[yi + 1, xi]
        + fx * fy * array[yi + 1, xi + 1]
    )


def _attachment_witness(
    frame, background, variation, axis, candidate, *, background_frame_indices, view_id
):
    """Signed image support beside a candidate; never a physical attachment decision."""
    direction = np.array(axis["direction_px"], dtype=float)
    direction /= np.linalg.norm(direction)
    normal = np.array([-direction[1], direction[0]])
    endpoint = np.asarray(axis["end_px"], float)
    offsets = np.arange(-8, 9)
    height, width = frame.shape
    rows = []
    for along in candidate["baseline_sample_along_px"]:
        row = {"along_px": float(along), "supported": False, "reason": "cross_section_clipped"}
        points = endpoint + along * direction + offsets[:, None] * normal
        if (
            (points < 0).any()
            or (points[:, 0] >= width - 1).any()
            or (points[:, 1] >= height - 1).any()
        ):
            rows.append(row)
            continue
        raw = _bilinear_values(frame, points)
        delta = raw - _bilinear_values(background, points)
        spread = _bilinear_values(variation, points)
        peak_index = min(range(6, 11), key=lambda index: (-delta[index], abs(offsets[index])))
        peak = float(delta[peak_index])
        threshold = max(20.0, impact_location.MOVING_SIGMA * float(spread[peak_index]))
        foreground = abs(delta) > np.maximum(
            impact_location.MOVING_FLOOR_DN, impact_location.MOVING_SIGMA * spread
        )
        first = last = peak_index
        if foreground[peak_index]:
            while first > 0 and foreground[first - 1]:
                first -= 1
            while last < len(offsets) - 1 and foreground[last + 1]:
                last += 1
            count = last - first + 1
        else:
            count = 0
        censored = bool(count and (first == 0 or last == len(offsets) - 1))
        left = _band_crossing(delta, peak_index, -1, 0.5 * peak) if peak > 0 else None
        right = _band_crossing(delta, peak_index, 1, 0.5 * peak) if peak > 0 else None
        ridge_width = None if left is None or right is None else float(right - left)
        saturated = int((raw >= impact_location.SATURATED_DN).sum())
        if saturated:
            reason = "saturated_context"
        elif peak < threshold:
            reason = "positive_peak_below_threshold"
        elif ridge_width is None:
            reason = "broad_or_censored_positive_region"
        elif ridge_width > 8:
            reason = "broad_positive_region"
        else:
            reason = None
        row.update(
            supported=reason is None,
            reason=reason,
            positive_peak_dn=peak,
            peak_offset_px=int(offsets[peak_index]),
            positive_threshold_dn=threshold,
            positive_half_height_width_px=ridge_width,
            abs_foreground_width_samples=count,
            abs_foreground_censored=censored,
            abs_foreground_width_px=None if censored else count,
            saturated_samples=saturated,
        )
        rows.append(row)
    support = [row["supported"] for row in rows]
    runs = [(value, len(list(group))) for value, group in itertools.groupby(support)]
    return {
        "algorithm": "candidate_signed_shaft_attachment_witness_v1",
        "status": "compatible_image_pattern_not_identity"
        if len(rows) == 12 and all(support)
        else "incomplete_or_ambiguous_image_support",
        "measurement_eligible": False,
        "anatomical_identity": "unresolved",
        "background_frame_indices": list(background_frame_indices),
        "view_id": view_id,
        "support_rows": sum(support),
        "rows": rows,
        "longest_support_run": max((length for value, length in runs if value), default=0),
        "largest_gap_rows": max((length for value, length in runs if not value), default=0),
        "terminal_gap_rows": next(
            (index for index, value in enumerate(reversed(support)) if value), len(support)
        ),
        "sample_offsets_px": offsets.tolist(),
        "scope": "current_image_pattern_only_not_anatomy_or_independent_uncertainty",
    }


def _ferrule_band(frame, axis):
    """Bounded current-image band hypothesis; pixel gates are not anatomical validation."""
    result = {
        "algorithm": "shaft_axis_dark_band_v2",
        "baseline_statistic": "local_upstream_12_sample_upper_quartile",
        "requested_profile_along_px": list(range(-64, 33)),
        "status": "unavailable",
        "centre_px": None,
        "usable_point_px": None,
        "measurement_eligible": False,
        "quality_screen_passed": False,
        "quality_screen": {"contrast_dn": 25, "shaft_support_pixels": 14, "shaft_span_px": 14},
        "coordinate_frame": "prepared_analysis_pixels_x_right_y_down",
    }
    if axis is None:
        return {**result, "reason": "missing_shaft_axis"}
    direction = np.asarray(axis["direction_px"], float)
    if not np.isfinite(direction).all() or np.linalg.norm(direction) <= 0:
        return {**result, "reason": "invalid_shaft_axis"}
    direction = direction / np.linalg.norm(direction)
    result["shaft_angle_deg"] = math.degrees(math.atan2(direction[1], direction[0]))
    if axis["end_px"] is None:
        return {**result, "reason": "missing_axis_endpoint"}
    support = np.asarray(axis["support_pixels_px"], float).reshape(-1, 2)
    result["shaft_support_pixels"] = len(support)
    if not len(support):
        return {**result, "reason": "missing_shaft_support"}
    span = float(np.ptp(support @ direction))
    result["shaft_support_span_px"] = span
    endpoint = np.asarray(axis["end_px"], float)
    distances = np.arange(-64, 33, dtype=float)
    normal = np.array([-direction[1], direction[0]])
    points = (
        endpoint + distances[:, None, None] * direction + np.arange(-1, 2)[None, :, None] * normal
    )
    height, width = frame.shape
    valid = (
        np.isfinite(points).all(axis=(1, 2))
        & (points >= 0).all(axis=(1, 2))
        & (points[..., 0] < width - 1).all(axis=1)
        & (points[..., 1] < height - 1).all(axis=1)
    )
    result["profile_clipped"] = not bool(valid.all())
    if not valid.any():
        return {**result, "reason": "profile_crosses_image_border"}
    points, distances = points[valid], distances[valid]
    x, y = points[..., 0], points[..., 1]
    xi, yi = np.floor(x).astype(int), np.floor(y).astype(int)
    fx, fy = x - xi, y - yi
    profile = (
        (1 - fx) * (1 - fy) * frame[yi, xi]
        + fx * (1 - fy) * frame[yi, xi + 1]
        + (1 - fx) * fy * frame[yi + 1, xi]
        + fx * fy * frame[yi + 1, xi + 1]
    ).mean(axis=1)
    result.update(profile_along_px=distances.tolist(), profile_dn=profile.tolist())
    left = np.r_[np.inf, profile[:-1]]
    right = np.r_[profile[1:], np.inf]
    minima = np.flatnonzero(
        (distances >= -48) & (distances <= 16) & (profile <= left) & (profile <= right)
    )
    groups = np.split(minima, np.flatnonzero(np.diff(minima) > 1) + 1)
    candidates, incomplete = [], []
    structural_drop = False
    for group in groups:
        if not len(group):
            continue
        minimum = int(group[len(group) // 2])
        low = float(profile[minimum])
        upstream = profile[max(0, minimum - 14) : minimum]
        if not len(upstream) or float(upstream.max()) - low < 10:
            continue
        structural_drop = True
        initial_upper = _band_crossing(profile, minimum, -1, 0.5 * (float(upstream.max()) + low))
        boundary = None if initial_upper is None else int(math.ceil(initial_upper))
        if boundary is None or boundary < 12 or minimum + 14 >= len(profile):
            incomplete.append(
                {"minimum_along_px": float(distances[minimum]), "minimum_level_dn": low}
            )
            continue
        baseline = profile[boundary - 12 : boundary]
        shaft = float(np.quantile(baseline, 0.75))
        hosel = float(np.max(profile[minimum + 1 : minimum + 15]))
        if min(shaft, hosel) - low < 10:
            continue
        upper = _band_crossing(profile, minimum, -1, 0.5 * (shaft + low))
        lower = _band_crossing(profile, minimum, 1, 0.5 * (hosel + low))
        if upper is None or lower is None:
            continue
        candidates.append(
            {
                "centre_px": (
                    endpoint + (0.5 * (upper + lower) + distances[0]) * direction
                ).tolist(),
                "upper_crossing_along_px": float(upper + distances[0]),
                "lower_crossing_along_px": float(lower + distances[0]),
                "band_length_px": float(lower - upper),
                "upper_contrast_dn": shaft - low,
                "lower_contrast_dn": hosel - low,
                "baseline_sample_along_px": distances[boundary - 12 : boundary].tolist(),
                "baseline_level_dn": shaft,
                "recovery_sample_count": 14,
                "recovery_level_dn": hosel,
                "minimum_level_dn": low,
            }
        )
    result["raw_minimum_candidates"] = candidates
    result["incomplete_candidates"] = incomplete
    coalesced = []
    for candidate in sorted(candidates, key=lambda item: item["upper_crossing_along_px"]):
        if coalesced and candidate["upper_crossing_along_px"] <= coalesced[-1]["right"]:
            group = coalesced[-1]
            group["right"] = max(group["right"], candidate["lower_crossing_along_px"])
            group["members"].append(candidate)
        else:
            coalesced.append(
                {"right": candidate["lower_crossing_along_px"], "members": [candidate]}
            )
    candidates = [
        min(group["members"], key=lambda item: item["minimum_level_dn"]) for group in coalesced
    ]
    result["raw_candidates"] = candidates
    if incomplete:
        return {**result, "reason": "band_context_clipped"}
    if len(candidates) != 1:
        reason = (
            "ambiguous_dark_bands"
            if candidates
            else (
                "missing_band_crossings_or_contrast"
                if structural_drop
                else "no_supported_dark_band"
            )
        )
        return {**result, "reason": reason}
    result.update(candidates[0], status="conditional_image_candidate", reason=None)
    usable = (
        min(result["upper_contrast_dn"], result["lower_contrast_dn"]) >= 25
        and len(support) >= 14
        and span >= 14
    )
    result.update(
        quality_screen_passed=usable, usable_point_px=result["centre_px"] if usable else None
    )
    return result


def _window(prepared, stamps):
    selection = {"source": "legacy_prepared_window", "first_touch_interval_ns": None}
    if prepared.window:
        departure = getattr(prepared, "contact", None)
        if departure is None or departure.status != "ok":
            return prepared.window, selection
    else:
        departure = impact_location.find_contact(prepared.frames, prepared.ball)
        selection.update(
            source="image_departure_only", metric_preparation_refusal=prepared.contact.reason
        )
    selection["departure"] = dataclasses.asdict(departure)
    if departure.status != "ok" or departure.last_rest_frame is None:
        return (), selection
    last = departure.last_rest_frame
    first = (
        min(prepared.window)
        if prepared.window
        else int(np.searchsorted(stamps, stamps[last] - impact_location.WINDOW_BEFORE_S * 1e9))
    )
    stop = int(
        np.searchsorted(
            stamps, stamps[last + 1] + impact_location.WINDOW_BEFORE_S * 1e9, side="right"
        )
    )
    selection["post_departure_duration_s"] = impact_location.WINDOW_BEFORE_S
    return tuple(range(first, stop)), selection


def analyse_clip(clip):
    """Analyse only the owning preparation's images, ball and current visibility.

    Contact-window scheduling is future-assisted post-shot work. Individual part
    observations use current pixels and past background, never readiness state.
    """
    result = {
        "schema": "openflight.club_postshot_diagnostics.v1",
        "frames": [],
        "analysis_mode": "postshot_contact_window",
        "future_assisted_frame_selection": True,
        "affects_live_readiness": False,
        "physical_pose": None,
        "strike": None,
        "image_vertical_motion_reversal": {
            "status": "unavailable_identity_not_selected",
            "value": None,
            "interpretation": "candidate image points do not establish a continuous object identity or turf contact",
        },
        "clock_domain": "own_capture_sensor_timestamp_ns",
        "cross_sensor_clock_mapping": "not_established",
    }
    prepared = clip.prepared
    if prepared is None:
        return {**result, "status": "withheld_no_prepared_contact_window"}
    stamps = clip.extra.get("capture_frame_timestamps_ns")
    exposures = clip.extra.get("capture_frame_exposure_us")
    count = len(prepared.frames)
    if stamps is None or exposures is None or len(stamps) != count or len(exposures) != count:
        return {**result, "status": "withheld_missing_per_frame_sensor_time_or_exposure"}
    window, selection = _window(prepared, stamps)
    result["window_selection"] = selection
    if not window:
        return {**result, "status": "withheld_no_image_departure_window"}
    frames = prepared.frames
    first = min(window)
    past = min(8, first)
    if past < 3:
        return {**result, "status": "withheld_no_past_background"}
    background = np.median(frames[:past].astype(np.float32), axis=0)
    variation = frames[:past].astype(np.float32).std(axis=0)
    noise = float(np.std(frames[past - 1].astype(float) - frames[past - 2]) / np.sqrt(2))
    ball = prepared.ball
    trackers = {}
    mapping = {
        "coordinate_frame": "prepared_analysis_pixels",
        "pixel_centres": "integer_x_right_y_down",
        "roi_origin_px": prepared.roi_origin,
        "full_analysis_size_px": prepared.full_size,
        "analysis_flipped": prepared.flipped,
        "optics_key": clip.extra.get("optics_template_key"),
        "recorded_frame_size": clip.extra.get(
            "recorded_frame_size", getattr(clip, "frame_size", None)
        ),
        "optics_coordinate_frame": (clip.extra.get("optics_input_decision") or {}).get(
            "coordinate_frame"
        ),
        "raw_inverse_projection_provided": False,
    }
    view_id = geometry_fingerprint(mapping)
    for index in window:
        frame = frames[index]
        veto = None if prepared.masks is None else prepared.masks.ball_vetoes.get(index)
        veto_source = "legacy_current_ball_candidate" if veto is not None else "unavailable"
        departure = selection.get("departure")
        if (
            index not in prepared.window
            and departure is not None
            and index > departure["last_rest_frame"]
        ):
            veto = impact_location.flying_ball(frame, ball, background)
            veto_source = (
                "readonly_diagnostic_current_ball_candidate" if veto is not None else "unavailable"
            )
        identity = ClubFrameIdentity(
            clip.extra["capture_npz_sha256"],
            int(index),
            hashlib.sha256(frame.tobytes()).hexdigest(),
            int(stamps[index]),
            float(exposures[index]),
            "recorded_start",
            view_id,
            clip.extra.get("template_capture_context"),
            clip.extra.get("template_capture_context"),
            clip.extra.get("optics_template_key"),
            clip.extra.get("equipment_id"),
        )
        branches = club_acquisition.current_hypotheses(
            frame,
            background,
            variation,
            ball_diameter_px=ball.diameter_px,
            noise_dn=noise,
            ball_veto=veto,
            ball_observation_ids=[f"own_prepared_ball_veto:{identity.capture_sha256}:{index}"]
            if veto is not None
            else (),
        )
        records = []
        for branch in branches:
            key = branch["ball_identity_branch"]
            if key not in trackers:
                trackers[key] = ClubAssociationGraph(
                    motion_scale_px_s=10000, base_margin_px=12, reacquire_after_ns=15_000_000
                )
            packet = bind_observation(
                frame,
                branch["parts"],
                identity,
                expected_identity=identity,
                background_frame_indices=range(past),
            )
            ferrule_band = _ferrule_band(frame, branch["axis"])
            for candidate in ferrule_band.get("raw_candidates", ()):
                candidate["attachment_witness"] = _attachment_witness(
                    frame,
                    background,
                    variation,
                    branch["axis"],
                    candidate,
                    background_frame_indices=range(past),
                    view_id=view_id,
                )
            records.append(
                {
                    **branch,
                    "identity": dataclasses.asdict(identity),
                    "coordinate_mapping": mapping,
                    "ball_veto_source": veto_source,
                    "association": trackers[key].update(packet),
                    "ferrule_band": ferrule_band,
                    "visibility_input": (
                        "own uncertain current flying-ball proposal; separate identity branches"
                    ),
                }
            )
        result["frames"].append({**records[0], "alternatives": records[1:]})
    return {**result, "status": "current_image_hypotheses_only"}
