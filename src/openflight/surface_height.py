"""The hitting surface's height above the base, solved on calibrated-camera shots.

Nothing is typed in: each shot's own range (the camera's located tee, its resting ball's
angular size through the camera model, or its IWR launch point) and its resting ball's
pixel give the ball as a point from the lens (``unit_frame.point_at_range``: the pixel's
ray where it meets the range), so the lens height above the surface the ball rests on,
and so the surface's height above the base the unit stands on. The session combines the shots
(median and MAD outlier rejection, then inverse variance) with the setup's own solve
when there is one.

Heights handed to every consumer are above the HITTING SURFACE: the lens and the radar
move down by the solved height (the radar may come out negative, below the surface)
and the ball's centre stays one radius up. The radar's floor bounce comes from the
lower of the base and the surface, in front of the unit (``reflecting_plane_depth_m``,
how far that plane lies below the hitting surface).

Sigma has two parts. The per-shot part (radar range, the LIS3DH reading, the ball's
centroid) averages down over shots; the camera's shared part (where its optical axis
points through its calibrated placement) does not.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np

from openflight import unit_frame
from openflight.camera.ground_patch import SIZE_TOLERANCE
from openflight.constants import BALL_DIAMETER_M

SCHEMA = "openflight.surface_height.v1"
# A solved height is used whenever its 1-sigma is at most this: a 15 mm surface error
# moves the radar's vertical launch ~0.5 deg (0.33 deg per 10 mm, Oct 27 replay) and a
# 1.6 m ball's depression ~0.5 deg, inside both sensors' own noise.
SURFACE_HEIGHT_MAX_SIGMA_M = 0.015
# A looser solve is still used when it puts the surface more than this many sigma from
# the base (the rig's assumption): the rig height is then the worse of the two. This
# replaces the setup's fixed 60 mm gross-error floor.
NOMINAL_REJECTION_SIGMAS = 2.0
# Sanity bounds on the surface above the base: a unit on a 30 cm box, or a mat 30 cm up,
# is the most any legitimate setup does; beyond it the object or the range is wrong.
SURFACE_HEIGHT_BOUNDS_M = (-0.30, 0.30)
# Where the optical axis points without a checkerboard calibration: the principal
# point taken at the image centre (an M12 lens centred to +-0.1 mm is +-33 px of a 3 um
# sensor, ~1 deg at 6 mm) and the camera's mount on the LIS3DH's plane. The setup's
# radar lens-height solve states the same 1 deg (``patch_pair_lens_height``).
UNCALIBRATED_ANGULAR_SIGMA_DEG = 1.0
# Where the optical axis points through a checkerboard-calibrated model placed by its
# placement (camera-vs-LIS3DH mount from the 28 Oct boards, composed with the live
# LIS3DH): +-0.3 deg, deliberately conservative. Evidence (rig-geometry lock, 2 Nov
# 2026): the 28 Oct boards give the mount offset +1.20 / +1.00 deg (640x400 / 1280x800)
# with 0.13 deg pitch scatter in the LIS3DH reading paired with them; Oct 27 shot 1 on the
# 1.0 inch (25.4 mm) mat cross-checks it, the calibrated model putting the resting ball's
# centre 46.0 mm above the ground against 46.7 mm expected (0.7 mm at 1.79 m, ~0.02 deg).
# (The earlier five-ball joint fit, +1.59 deg, is withdrawn: its horizon and height were
# 99 % correlated.)
CALIBRATED_ANGULAR_SIGMA_DEG = 0.3
# The LIS3DH pitch reading's own scatter when the shot's record carries none.
DEFAULT_PITCH_READING_SIGMA_DEG = 0.1
# The resting ball's centroid, per shot.
CENTROID_SIGMA_PX = 0.5
# Outlier rejection: a shot further than this many sigma from the median (sigma = the
# larger of the MAD's and its own per-shot sigma) is not combined.
OUTLIER_SIGMAS = 3.0
MAD_TO_SIGMA = 1.4826
# The ranges that may solve the surface, each carrying its sigma (the height is
# range-insensitive: sigma x depression, ~0.04 at 1.8 m, so 4 mm per 0.1 m, which widens
# the per-shot part):
# - the camera's located tee (C8b, 3 Nov): the setup box's resting ball's angular size
#   through the camera model. It rests on the focal length and the ball's pixel
#   diameter, never on the surface, so it is not circular (a 7 cm size-range error is
#   3 mm of surface); any label but not_measured, with a finite sigma;
# - the shot's own IWR launch point, measured, or estimated (two walks compete) with its
#   sigma.
# Never a typed range or a setup prior (camera_prior: the setup's look at its own lens
# height, which the surface would hand back), nor anything not measured.
RANGE_SOURCE = "iwr_post_impact"
LOCATED_TEE_SOURCE = "camera_resting_ball"
MEASURED_LABEL = "measured"
ESTIMATED_LABEL = "estimated"

PER_SHOT_SOURCE = "per_shot"
SOLVED_PER_SHOT = "solved_per_shot"
SOLVED_SESSION = "solved_session"
RIG_NOMINAL = "rig_nominal"
# a shot with no solve of its own: the ball assumed on the ground the unit stands on
ASSUMED_UNIT_GROUND = "assumed_unit_ground"
REFERENCE = "hitting_surface"


def policy() -> dict[str, Any]:
    """Every constant, for the session record."""
    return {
        "schema": SCHEMA,
        "max_sigma_m": SURFACE_HEIGHT_MAX_SIGMA_M,
        "nominal_rejection_sigmas": NOMINAL_REJECTION_SIGMAS,
        "bounds_m": list(SURFACE_HEIGHT_BOUNDS_M),
        "uncalibrated_angular_sigma_deg": UNCALIBRATED_ANGULAR_SIGMA_DEG,
        "calibrated_angular_sigma_deg": CALIBRATED_ANGULAR_SIGMA_DEG,
        "default_pitch_reading_sigma_deg": DEFAULT_PITCH_READING_SIGMA_DEG,
        "centroid_sigma_px": CENTROID_SIGMA_PX,
        "size_tolerance": SIZE_TOLERANCE,
        "outlier_sigmas": OUTLIER_SIGMAS,
        "range": (
            f"{LOCATED_TEE_SOURCE}_with_sigma_or_{RANGE_SOURCE}_{MEASURED_LABEL}_or_"
            f"{ESTIMATED_LABEL}_with_sigma"
        ),
        "aggregate": "median_mad_outliers_then_inverse_variance_shared_sigma_not_averaged",
        "per_shot": "each_shot_uses_only_its_own_solve_else_assumes_the_unit_s_ground",
        "reflecting_plane": "lower_of_base_and_hitting_surface",
    }


def _finite(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _refused(code: str, reason: str, inputs: Mapping[str, Any], **extra: Any) -> dict:
    return {
        "schema": SCHEMA,
        "status": "refused",
        "reason_code": code,
        "reason": reason,
        "surface_height_m": None,
        "sigma_m": None,
        "random_sigma_m": None,
        "systematic_sigma_m": None,
        "lens_above_surface_m": None,
        "inputs": dict(inputs),
        **extra,
    }


def solve_shot(  # pylint: disable=too-many-arguments,too-many-locals,too-many-return-statements
    *,
    range_m: float | None,
    range_sigma_m: float | None,
    range_source: str | None,
    range_label: str | None,
    ball_px: Sequence[float] | None,
    ball_diameter_px: float | None,
    focal_px: float | None,
    image_size_px: Sequence[int],
    pitch_deg: float | None,
    roll_correction_deg: float,
    rig_lens_height_m: float,
    radar_offset_lfu_m: Sequence[float],
    angular_sigma_deg: float | None = None,
    pitch_reading_sigma_deg: float | None = None,
    size_tolerance: float = SIZE_TOLERANCE,
    camera_model: Any = None,
    ball_diameter_support: str | None = None,
) -> dict:
    """One shot's hitting-surface height above the base, or why it has none.

    ``pitch_deg`` is the camera's pitch from its LIS3DH and the rig's boresight, never
    one composed with a tilt calibrated from ball pairs (those assume the rig's lens
    height, so the surface would come back as the base). ``radar_offset_lfu_m`` is the
    IWR's phase centre from the lens (lateral, forward, up).

    ``camera_model`` (a ``calibrated_projection.CalibratedCameraModel`` built at this
    shot's LIS3DH pitch and roll through its placement) is required for the camera's
    rays: its principal point, distortion, focal length and pose; ``pitch_deg`` is then
    the LIS3DH reading it was built at and ``focal_px``/``roll_correction_deg`` are not
    used. The lens and radar stay where the rig file puts them. Its pitch is the live
    LIS3DH composed through the placement's reference pose and camera-vs-LIS3DH mount,
    measured on checkerboards independently of any ball, so it is not the ball-pair
    circularity above. ``angular_sigma_deg`` defaults to ``CALIBRATED_ANGULAR_SIGMA_DEG``.

    ``ball_diameter_support`` (``resting_ball_range.diameter_support``): a ball whose size has
    no rim support (the lit blob's own, sigma 14 px) solves no surface (C26e); the other
    classes solve, their range sigma already widened by the diameter's.
    """
    from openflight.camera.reference_ball_range import BallPlaneCamera  # noqa: PLC0415

    calibrated = None
    if camera_model is not None:
        calibrated = BallPlaneCamera.calibrated(camera_model)
        focal_px = calibrated.focal_size_px
        image_size_px = (calibrated.image_width_px, calibrated.image_height_px)
    if angular_sigma_deg is None:
        angular_sigma_deg = (
            CALIBRATED_ANGULAR_SIGMA_DEG
            if calibrated is not None
            else UNCALIBRATED_ANGULAR_SIGMA_DEG
        )
    inputs = {
        "range_m": range_m,
        "range_sigma_m": range_sigma_m,
        "range_source": range_source,
        "range_label": range_label,
        "ball_px": list(ball_px) if ball_px is not None else None,
        "ball_diameter_px": ball_diameter_px,
        "ball_diameter_support": ball_diameter_support,
        "focal_px": focal_px,
        "image_size_px": list(image_size_px),
        "principal_point": "calibrated" if calibrated is not None else "image_centre",
        "camera_model_sha256": (
            camera_model.snapshot.get("sha256") if camera_model is not None else None
        ),
        "pitch_deg": pitch_deg,
        "pitch_basis": (
            "lis3dh_through_the_placement" if calibrated is not None else "lis3dh_and_rig_boresight"
        ),
        "roll_correction_deg": roll_correction_deg,
        "rig_lens_height_m": rig_lens_height_m,
        "radar_offset_lfu_m": list(radar_offset_lfu_m),
        "angular_sigma_deg": angular_sigma_deg,
    }
    if not _finite(range_m):
        return _refused("no_iwr_range", "the shot has no IWR launch-point range", inputs)
    if range_source == LOCATED_TEE_SOURCE:
        if range_label in (None, "not_measured"):
            return _refused(
                "range_label_not_measured", "the camera's located tee is not measured", inputs
            )
        if not _finite(range_sigma_m) or float(range_sigma_m) <= 0.0:
            return _refused(
                "located_tee_without_sigma",
                "the camera's located tee carries no uncertainty to widen the solve with",
                inputs,
            )
    elif range_source != RANGE_SOURCE:
        return _refused(
            "range_not_iwr_measured",
            f"the shot's range is from {range_source or 'nowhere'}, neither the camera's "
            "located tee nor its own IWR launch point; a setup prior or typed range would "
            "hand the surface back",
            inputs,
        )
    elif range_label == ESTIMATED_LABEL:
        if not _finite(range_sigma_m) or float(range_sigma_m) <= 0.0:
            return _refused(
                "estimated_range_without_sigma",
                "the IWR launch point is estimated and carries no uncertainty to widen the "
                "solve with",
                inputs,
            )
    elif range_label != MEASURED_LABEL:
        return _refused(
            "range_label_not_measured",
            f"the IWR launch point is {range_label or 'unlabelled'}, not measured or estimated",
            inputs,
        )
    if ball_px is None or not _finite(ball_diameter_px) or float(ball_diameter_px) <= 0.0:
        return _refused("no_resting_ball", "no resting ball in the shot's own frames", inputs)
    if ball_diameter_support == "no_rim":
        # Oct 24 shot 03: 29.7 +- 13.2 mm from a 58 px blob whose rim was never fitted (truth
        # 41 px, ~9 mm): a 21 mm error the in-force rule took; the located tee stays, labelled
        return _refused(
            "resting_ball_size_without_rim_support", "resting ball size has no rim support", inputs
        )
    if not _finite(pitch_deg):
        return _refused("no_camera_pitch", "no stable LIS3DH camera pitch for the shot", inputs)
    if not _finite(focal_px) or float(focal_px) <= 0.0:
        return _refused("no_focal_length", "no focal length for this camera mode", inputs)
    if calibrated is None:
        return _refused(
            "uncalibrated_camera_geometry",
            "the shot has no calibrated camera geometry for a surface-height solve",
            inputs,
        )

    # the ball, from the lens: its pixel's ray where it meets the range's sphere about the
    # radar. No ground enters until the surface is stated below.
    try:
        ray = np.asarray(calibrated.ray_model.rays(np.asarray(ball_px, dtype=float)), dtype=float)
        ball = unit_frame.point_at_range(
            ray, float(range_m), np.asarray(radar_offset_lfu_m, dtype=float)
        )
    except ValueError as error:
        return _refused("range_misses_the_ray", f"the radar range misses the ray: {error}", inputs)
    distance = float(np.linalg.norm(ball))

    # the wrong object: its size must agree with the size its range implies
    expected = float(focal_px) * BALL_DIAMETER_M / distance
    observed = float(ball_diameter_px)
    relative_range = float(range_sigma_m or 0.0) / float(range_m)
    tolerance = math.hypot(size_tolerance, relative_range)
    sizes = {"expected_diameter_px": expected, "observed_diameter_px": observed}
    if not 1.0 / (1.0 + tolerance) <= observed / expected <= 1.0 + tolerance:
        return _refused(
            "ball_size_disagrees_with_range",
            f"the resting ball is {observed:.1f} px across; at {distance:.2f} m it should be "
            f"{expected:.1f} px (+-{tolerance * 100:.0f} %): not the ball the radar ranged",
            inputs,
            ball_distance_m=distance,
            **sizes,
        )

    down = -float(ray[2])
    radius = BALL_DIAMETER_M / 2.0
    lens_above = radius + distance * down
    surface = float(rig_lens_height_m) - lens_above
    reading = (
        float(pitch_reading_sigma_deg)
        if _finite(pitch_reading_sigma_deg)
        else DEFAULT_PITCH_READING_SIGMA_DEG
    )
    random_sigma = math.sqrt(
        (float(range_sigma_m or 0.0) * down) ** 2
        + (distance * math.sin(math.radians(reading))) ** 2
        + (distance * CENTROID_SIGMA_PX / float(focal_px)) ** 2
    )
    systematic_sigma = distance * math.sin(math.radians(float(angular_sigma_deg)))
    solved = {
        "ball_distance_m": distance,
        "ball_from_lens_m": [float(value) for value in ball],
        "ball_frame": {"origin": unit_frame.ORIGIN, "axes": list(unit_frame.AXES)},
        **sizes,
    }
    if lens_above <= 0.0:
        return _refused(
            "lens_below_surface",
            f"the solve puts the lens {-lens_above * 1000:.0f} mm below the surface it sees",
            inputs,
            **solved,
        )
    low, high = SURFACE_HEIGHT_BOUNDS_M
    if not low <= surface <= high:
        return _refused(
            "surface_height_out_of_bounds",
            f"the solve puts the surface {surface * 1000:.0f} mm from the base, outside "
            f"{low * 1000:.0f} to {high * 1000:.0f} mm",
            inputs,
            **solved,
        )
    return {
        "schema": SCHEMA,
        "status": "solved",
        "reason_code": None,
        "reason": None,
        "surface_height_m": surface,
        "sigma_m": math.hypot(random_sigma, systematic_sigma),
        "random_sigma_m": random_sigma,
        "systematic_sigma_m": systematic_sigma,
        "lens_above_surface_m": lens_above,
        "inputs": inputs,
        **solved,
    }


def _label(item: Mapping) -> dict:
    return {
        key: item.get(key)
        for key in (
            "shot_number",
            "source",
            "surface_height_m",
            "sigma_m",
            "random_sigma_m",
            "systematic_sigma_m",
        )
    }


def aggregate(contributions: Sequence[Mapping]) -> dict:
    """The session's surface height from every accepted solve, with each one's part."""
    solved = [item for item in contributions if item.get("status") == "solved"]
    reasons = [
        {
            "shot_number": item.get("shot_number"),
            "reason_code": item.get("reason_code"),
            "reason": item.get("reason"),
        }
        for item in contributions
        if item.get("status") != "solved"
    ]
    base = {
        "schema": SCHEMA,
        "method": "median_mad_outliers_then_inverse_variance",
        "reasons": reasons,
    }
    if not solved:
        return {
            **base,
            "status": "none",
            "surface_height_m": None,
            "sigma_m": None,
            "random_sigma_m": None,
            "systematic_sigma_m": None,
            "n": 0,
            "n_rejected": 0,
            "contributions": [],
        }
    heights = np.array([float(item["surface_height_m"]) for item in solved])
    random = np.array([max(float(item.get("random_sigma_m") or 0.0), 1e-6) for item in solved])
    median = float(np.median(heights))
    spread = MAD_TO_SIGMA * float(np.median(np.abs(heights - median)))
    keep = np.abs(heights - median) <= OUTLIER_SIGMAS * np.maximum(spread, random)
    weights = 1.0 / random[keep] ** 2
    value = float(np.dot(weights, heights[keep]) / weights.sum())
    random_sigma = float(1.0 / math.sqrt(weights.sum()))
    shared = [float(item.get("systematic_sigma_m") or 0.0) for item, k in zip(solved, keep) if k]
    systematic_sigma = float(np.median(shared))
    return {
        **base,
        "status": "solved",
        "surface_height_m": value,
        "sigma_m": math.hypot(random_sigma, systematic_sigma),
        "random_sigma_m": random_sigma,
        "systematic_sigma_m": systematic_sigma,
        "n": int(keep.sum()),
        "n_rejected": int((~keep).sum()),
        "contributions": [
            {**_label(item), "state": "used" if k else "outlier"} for item, k in zip(solved, keep)
        ],
    }


def use_solved(offset_m: float, sigma_m: float) -> tuple[bool, str]:
    """Whether a solved surface height replaces the rig's (the surface on the base)."""
    if sigma_m <= SURFACE_HEIGHT_MAX_SIGMA_M:
        return (
            True,
            f"sigma {sigma_m * 1000:.0f} mm is within {SURFACE_HEIGHT_MAX_SIGMA_M * 1000:.0f} mm",
        )
    if abs(offset_m) > NOMINAL_REJECTION_SIGMAS * sigma_m:
        return True, (
            f"{offset_m * 1000:+.0f} mm is more than {NOMINAL_REJECTION_SIGMAS:g} sigma "
            f"({sigma_m * 1000:.0f} mm) from the base"
        )
    return False, (
        f"solved {offset_m * 1000:+.0f} +- {sigma_m * 1000:.0f} mm: sigma above "
        f"{SURFACE_HEIGHT_MAX_SIGMA_M * 1000:.0f} mm and within {NOMINAL_REJECTION_SIGMAS:g} "
        "sigma of the base, so the rig's heights stand"
    )


def heights_in_force(
    combined: Mapping,
    *,
    rig_lens_height_m: float,
    rig_radar_height_m: float,
    ball_radius_m: float,
    shot_number: int | None = None,
) -> dict:
    """The lens, radar and ball heights above the hitting surface every consumer uses.

    Labelled ``solved_per_shot`` when the only solve used is this shot's own,
    ``solved_session`` for the session's combination, the setup's own source when only
    the setup solved, else ``rig_nominal`` with the reasons nothing was used.
    """
    surface, sigma, source, reason = 0.0, None, RIG_NOMINAL, None
    if combined.get("status") == "solved":
        used, why = use_solved(float(combined["surface_height_m"]), float(combined["sigma_m"]))
        if used:
            surface, sigma, reason = (
                float(combined["surface_height_m"]),
                float(combined["sigma_m"]),
                why,
            )
            parts = [
                item for item in combined.get("contributions") or () if item["state"] == "used"
            ]
            sources = {item.get("source") for item in parts}
            if sources == {PER_SHOT_SOURCE} and {item.get("shot_number") for item in parts} == {
                shot_number
            }:
                source = SOLVED_PER_SHOT
            elif PER_SHOT_SOURCE in sources:
                source = SOLVED_SESSION
            else:
                source = str(next(iter(sources)) or SOLVED_SESSION)
        else:
            reason = why
    else:
        codes = sorted(
            {item.get("reason_code") or "unknown" for item in combined.get("reasons") or ()}
        )
        reason = (
            "no shot solved the surface (" + ", ".join(codes) + ")"
            if codes
            else "no shot has solved the surface yet"
        )
    return {
        "schema": SCHEMA,
        "reference": REFERENCE,
        "source": source,
        "reason": reason,
        "surface_height_above_base_m": surface,
        "surface_height_sigma_m": sigma,
        "lens_height_m": float(rig_lens_height_m) - surface,
        "radar_height_m": float(rig_radar_height_m) - surface,
        "ball_height_m": float(ball_radius_m),
        "ball_height_basis": "one_radius_above_the_hitting_surface",
        "reflecting_plane_depth_m": max(surface, 0.0),
        "n": int(combined.get("n") or 0),
    }


def shot_heights(
    solve: Mapping | None,
    *,
    rig_lens_height_m: float,
    rig_radar_height_m: float,
    ball_radius_m: float,
) -> dict:
    """The lens, radar and ball heights ONE shot's calculations use, from its own solve alone.

    The ball may rest on a mat, a tee or uneven ground, and the next ball somewhere else
    (owner, 17 Nov 2026), so no other shot's solve and no session aggregate enters. A shot
    that solved is always used: its sigma (10 to 15 mm through the calibrated model) is
    smaller than what assuming the unit's ground can be wrong by, so the session rule's
    ``use_solved`` gate does not apply. A shot with no solve assumes the ball rests on the
    ground the unit stands on, labelled ``assumed_unit_ground`` with ``height_assumed``.

    The surface is what the ball rests on (one radius under its centre: a tee's top for a
    teed ball), so ``ball_height_m`` stays one radius. The IWR's floor bounce comes off the
    lower of the unit's ground and that surface (``reflecting_plane_depth_m``).
    """
    solved = bool(solve) and solve.get("status") == "solved"
    if solved:
        surface = float(solve["surface_height_m"])
        sigma = float(solve["sigma_m"]) if _finite(solve.get("sigma_m")) else None
        source = SOLVED_PER_SHOT
        reason = "this shot's own solve"
    else:
        surface, sigma, source = 0.0, None, ASSUMED_UNIT_GROUND
        code = (solve or {}).get("reason_code")
        reason = (
            "this shot has no solve of its own"
            + (f" ({code})" if code else "")
            + ": the ball is assumed to rest on the ground the unit stands on"
        )
    return {
        "schema": SCHEMA,
        "reference": REFERENCE,
        "source": source,
        "reason": reason,
        "height_assumed": not solved,
        "surface_height_above_base_m": surface,
        "surface_height_sigma_m": sigma,
        "lens_height_m": float(rig_lens_height_m) - surface,
        "radar_height_m": float(rig_radar_height_m) - surface,
        "ball_height_m": float(ball_radius_m),
        "ball_height_basis": "one_radius_above_the_hitting_surface",
        "reflecting_plane_depth_m": max(surface, 0.0),
        # the measured ball as a point from the lens (unit_frame); None when assumed
        "ball_from_lens_m": (solve.get("ball_from_lens_m") if solved else None),
        "ball_frame": (solve.get("ball_frame") if solved else None),
        # the label of the range that placed that point
        "ball_point_range_label": (
            (solve.get("inputs") or {}).get("range_label") if solved else None
        ),
        "n": 1 if solved else 0,
    }


__all__ = [
    "ASSUMED_UNIT_GROUND",
    "CALIBRATED_ANGULAR_SIGMA_DEG",
    "ESTIMATED_LABEL",
    "LOCATED_TEE_SOURCE",
    "MEASURED_LABEL",
    "NOMINAL_REJECTION_SIGMAS",
    "PER_SHOT_SOURCE",
    "RANGE_SOURCE",
    "RIG_NOMINAL",
    "SIZE_TOLERANCE",
    "SOLVED_PER_SHOT",
    "SOLVED_SESSION",
    "SURFACE_HEIGHT_BOUNDS_M",
    "SURFACE_HEIGHT_MAX_SIGMA_M",
    "UNCALIBRATED_ANGULAR_SIGMA_DEG",
    "aggregate",
    "heights_in_force",
    "shot_heights",
    "policy",
    "solve_shot",
    "use_solved",
]
