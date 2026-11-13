"""Opt-in, conditional planar translation comparison; never a published strike."""

from __future__ import annotations

import time

import numpy as np

from . import impact_location as il


def _least_squares(rows, contact, *, pre_only=False):
    design, observed = [], []
    for row in rows:
        elapsed = row["time_ms"] - contact
        if pre_only and elapsed >= 0:
            continue
        basis = [1.0, elapsed] if pre_only else [1.0, min(elapsed, 0), max(elapsed, 0)]
        covariance = np.asarray(row["conditional_covariance_mm2"], dtype=float)
        if (
            covariance.shape != (2, 2)
            or not np.isfinite(covariance).all()
            or not np.allclose(covariance, covariance.T)
        ):
            raise ValueError("invalid_covariance")
        try:
            root = np.linalg.cholesky(covariance)
        except np.linalg.LinAlgError as error:
            raise ValueError("invalid_covariance") from error
        design.append(np.linalg.solve(root, np.kron([basis], np.eye(2))))
        observed.append(np.linalg.solve(root, row["position_mm"]))
    matrix, values = np.vstack(design), np.concatenate(observed)
    fitted, _residual, rank, singular = np.linalg.lstsq(matrix, values, rcond=None)
    if rank != matrix.shape[1]:
        raise ValueError("rank_deficient")
    if not np.isfinite(fitted).all():
        raise ValueError("nonfinite_regression")
    return fitted.reshape(-1, 2), int(rank), float(singular[0] / singular[-1])


def _regress(rows, contact):
    elapsed = np.array([row["time_ms"] - contact for row in rows])
    if np.count_nonzero(elapsed < 0) < 3:
        raise ValueError("insufficient_model_pre")
    if np.count_nonzero(elapsed > 0) < 2:
        raise ValueError("insufficient_model_post")
    parameters, rank, condition = _least_squares(rows, contact)
    pre, _rank, _condition = _least_squares(rows, contact, pre_only=True)
    predicted = (
        parameters[0]
        + np.minimum(elapsed, 0)[:, None] * parameters[1]
        + np.maximum(elapsed, 0)[:, None] * parameters[2]
    )
    residual = np.array([row["position_mm"] for row in rows]) - predicted
    return {
        "contact_position_mm": parameters[0].tolist(),
        "pre_slope_mm_per_ms": parameters[1].tolist(),
        "post_slope_mm_per_ms": parameters[2].tolist(),
        "pre_only_contact_position_mm": pre[0].tolist(),
        "joined_minus_pre_only_mm": (parameters[0] - pre[0]).tolist(),
        "rank": rank,
        "condition": condition,
        "residual_degrees_of_freedom": 2 * len(rows) - rank,
        "residual_mm": residual.tolist(),
    }


def _schedule(shot, fraction):
    stamps, exposures = shot.frame_timestamps_ns, shot.frame_exposure_us
    if stamps is None or exposures is None or len(stamps) == 0 or len(exposures) == 0:
        raise ValueError("missing_recorded_clock_or_exposure")
    if (
        len(stamps) != len(shot.frames)
        or len(exposures) != len(shot.frames)
        or any(
            not isinstance(v, (int, np.integer)) or isinstance(v, (bool, np.bool_)) or v <= 0
            for v in stamps
        )
        or any(
            not isinstance(v, (int, float, np.integer, np.floating))
            or isinstance(v, (bool, np.bool_))
            for v in exposures
        )
    ):
        raise ValueError("invalid_recorded_clock_or_exposure")
    stamps_array = np.array([int(stamp) - int(stamps[0]) for stamp in stamps], dtype=float)
    exposure_array = np.asarray(exposures, float)
    if (
        not np.isfinite(stamps_array).all()
        or not np.isfinite(exposure_array).all()
        or np.any(np.diff(stamps_array) <= 0)
        or np.any(exposure_array <= 0)
        or shot.frame_clock_error
    ):
        raise ValueError("invalid_recorded_clock_or_exposure")
    centres = np.array([shot.frame_time_ms(i) for i in range(len(stamps))])
    if not np.isfinite(centres).all() or np.any(np.diff(centres) <= 0):
        raise ValueError("invalid_model_exposure_centres")
    contact = shot.contact_ms(fraction)
    sigma = il.contact_fraction_sigma(shot)
    span = shot.contact_ms(1.0) - shot.contact_ms(0.0)
    if not np.isfinite([contact, sigma, span]).all() or sigma < 0 or span <= 0:
        raise ValueError("invalid_model_contact_interval")
    bounds = (contact - sigma * span, contact + sigma * span)
    last = shot.contact.last_rest_frame
    first = (
        min(shot.window)
        if shot.window
        else int(np.searchsorted(stamps_array, stamps_array[last] - il.WINDOW_BEFORE_S * 1e9))
    )
    stop = int(
        np.searchsorted(
            stamps_array, stamps_array[last + 1] + il.WINDOW_BEFORE_S * 1e9, side="right"
        )
    )
    candidates = []
    for index in range(first, stop):
        midpoint = shot.frame_time_ms(index)
        exposure = shot.frame_exposure_ms(index)
        phase = (
            "pre"
            if midpoint + exposure / 2 < bounds[0]
            else "post"
            if midpoint - exposure / 2 > bounds[1]
            else "overlap"
        )
        candidates.append(
            {
                "frame": index,
                "sensor_timestamp_ns": int(stamps[index]),
                "time_ms": midpoint,
                "exposure_ms": exposure,
                "model_phase": phase,
            }
        )
    chosen = {last, last + 1}
    for phase, count in (("pre", 3), ("post", 2)):
        eligible = sorted(
            (row for row in candidates if row["model_phase"] == phase),
            key=lambda row: (abs(row["time_ms"] - contact), row["frame"]),
        )
        chosen.update(row["frame"] for row in eligible[:count])
    return [row for row in candidates if row["frame"] in chosen], contact, bounds


def _supported_fit(fit, minimum):
    if "carried_from_frame" in fit.edges.get("toe", {}):
        raise ValueError("carried_toe")
    for part in ("toe", "sole"):
        if fit.edges.get(part, {}).get("accepted", 0) < minimum[part]:
            raise ValueError(f"unsupported_{part}")
    position = np.array([fit.toe_mm, fit.up_mm], dtype=float)
    covariance = np.asarray(fit.covariance_mm2, dtype=float)
    if not np.isfinite(position).all() or not np.isfinite(fit.normal_mm):
        raise ValueError("invalid_position")
    if (
        covariance.shape != (2, 2)
        or not np.isfinite(covariance).all()
        or not np.allclose(covariance, covariance.T)
    ):
        raise ValueError("invalid_covariance")
    try:
        np.linalg.cholesky(covariance)
    except np.linalg.LinAlgError as error:
        raise ValueError("invalid_covariance") from error
    return position.tolist(), covariance.tolist()


def compare(placer, inputs, solution, axes, minimum_edges):
    """Consume at most five extra fits immediately, retaining conditional evidence."""
    started = time.perf_counter()
    result = {
        "status": "withheld",
        "model": "shared_intercept_linear_pre_linear_post",
        "physical_phase_qualified": False,
        "published_result_changed": False,
        "phase_basis": "MODEL exposure intervals versus selected contact +/-1 model sigma",
        "contact_uncertainty_scope": (
            "selected sigma may be fit-statistical or prior; shared/systematic uncertainty "
            "is not bounded by this interval"
        ),
        "support_policy": "3 model-pre / 2 model-post; redundancy policy, not minimum rank theorem",
        "clock_semantics": "SensorTimestamp optical phase and physical first touch unqualified",
        "conditional_on": [
            "fixed orientation",
            "generic planar geometry",
            "prior normal motion including 0.83 post factor",
        ],
        "covariance_scope": (
            "conditional edge scatter; shared background/ball/optics/geometry/motion errors "
            "correlated, not independent accuracy"
        ),
        "model_limits": (
            "pre-turf kink, acceleration, face closure, occlusion and shape mismatch can bias "
            "a small-residual fit; five poses provide little redundancy"
        ),
        "slope_sign": (
            "strike-coordinate slopes; physical face-centre in-plane velocity has opposite sign"
        ),
        "validation": (
            "linear/linear; earlier quadratic/linear synthetic RMS does not validate this model"
        ),
        "frames": [],
        "scheduled_frames": [],
        "extra_fit_count": 0,
    }
    try:
        scheduled, contact, bounds = _schedule(placer.shot, inputs.fraction)
        result.update(
            scheduled_frames=[row["frame"] for row in scheduled],
            model_contact_ms=contact,
            model_contact_interval_ms=list(bounds),
            frame_clock_source=placer.shot.frame_clock_source,
            contact_time_basis=placer.shot.contact_time_basis,
            contact_fraction_source=placer.shot.contact_fraction_source,
        )
        velocity = solution.in_plane_velocity + solution.normal_speed * axes[2]
        accepted = []
        for evidence in scheduled:
            index = evidence["frame"]
            result["frames"].append(evidence)
            record = placer.frame(index)
            evidence["masked"] = record.masked
            if evidence["model_phase"] == "overlap":
                evidence["reason"] = "model_exposure_overlaps_contact_interval"
                continue
            fit = solution.fits.get(index)
            if fit is None:
                elapsed = evidence["time_ms"] - contact
                factor = 1.0 if elapsed <= 0 else il.POST_IMPACT_SPEED_FRACTION
                normal = solution.normal_speed * factor * elapsed
                start = tuple(
                    solution.strike[axis] - float(velocity @ axes[axis]) * factor * elapsed
                    for axis in (0, 1)
                )
                result["extra_fit_count"] += 1
                try:
                    fit = placer.fit_frame(
                        inputs, record, start, normal, velocity * factor, coarse=True
                    )
                except Exception as error:  # pylint: disable=broad-exception-caught
                    evidence["reason"] = f"extra_fit_failed_{type(error).__name__}"
                    continue
            evidence["support"] = {
                part: int(fit.edges.get(part, {}).get("accepted", 0)) for part in ("toe", "sole")
            }
            try:
                position, covariance = _supported_fit(fit, minimum_edges)
            except ValueError as error:
                evidence["reason"] = str(error)
                continue
            evidence.update(
                position_mm=position,
                conditional_covariance_mm2=covariance,
                normal_mm=float(fit.normal_mm),
                reason="supported_conditional_translation",
            )
            accepted.append(evidence)
        fitted = _regress(accepted, contact)
        result.update(
            status="conditional_model_comparison",
            regression=fitted,
            candidate_minus_baseline_mm=(
                np.array(fitted["contact_position_mm"]) - solution.strike
            ).tolist(),
        )
        sensitivity = {
            "fixed_fits_only": True,
            "scope": "selected model contact interval only (fit-statistical or prior); fixed fits",
            "physical_phase_sensitivity": "unavailable_without_contact_clock_refit",
        }
        for name, at in (
            ("contact_low", bounds[0]),
            ("contact_high", bounds[1]),
        ):
            try:
                sensitivity[name] = _regress(accepted, at)["contact_position_mm"]
            except ValueError as error:
                sensitivity[name] = {"reason": str(error)}
        result["sensitivity"] = sensitivity
    except (ValueError, TypeError, IndexError, np.linalg.LinAlgError) as error:
        result["reason"] = (
            str(error)
            if isinstance(error, ValueError)
            else f"comparison_failed_{type(error).__name__}"
        )
    result["elapsed_ms"] = (time.perf_counter() - started) * 1000.0
    return result
