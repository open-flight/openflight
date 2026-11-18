"""Camera-assisted experimental club delivery (attack angle + club path).

The live estimator finds the clubhead's heel-sole corner in each frame of short
intervals before contact. Its preferred path spans the final approach up to the
last frame the ball rested in (never a frame after contact), combining camera
transverse motion with a range against time for depth: the IWR6843 club walk, or
the located tee plus the OPS club speed. When neither is available, camera flow
plus OPS radial speed needs an explicit head position, sensor origin and
reading-time binding. All paths remain experimental pending broader
source-of-truth validation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

import numpy as np

from openflight.acoustic_timing import sound_contact_record
from openflight.camera import ball_pixels, ball_rest
from openflight.camera.club_motion import ReferenceBall, detect_reference_ball
from openflight.camera.geometry import (
    deroll_normalized_offsets,
    forward_distance_from_slant_range,
    intersect_radar_range_sphere,
    resting_ball_camera_model,
    unit_world_rays,
)
from openflight.camera.head_track import (
    FERRULE_GAP_M,
    HOSEL_NEAR_BALL_M,
    MOVING_FLOOR_DN,
    MOVING_SIGMAS,
    ROI_BELOW_M,
    SHAFT_BAND_M,
    SHAFT_MIN_LENGTH_M,
    SOURCE as HEAD_TRACK_SOURCE,
    WALK_FLOOR_DN,
    WALK_SIGMAS,
    HeadTrackCamera,
    HeadTrackContext,
    HeadTrackInputs,
    estimate_head_track,
    observe_shaft_axis,
)
from openflight.camera.range_query import CameraRangeQuery
from openflight.camera.triggered_buffer import sensor_cadence_gaps
from openflight.constants import BALL_DIAMETER_M as GOLF_BALL_DIAMETER_M
from openflight.horizontal_frame import frame_for, to_reported_deg
from openflight.iwr6843.tracking import accepted_range_evidence
from openflight.source_labels import depth_assumed

# pylint: disable=no-member

# --- scene / mask constants -------------------------------------------------
# Scene brightness gate: background 99.5th percentile. The 2026-08-07 session
# measured p99 ~147 (9-iron block, clean traces), ~115 (5-iron, mask started
# locking onto the ball) and ~66 (driver block, unusable).
SCENE_P995_MIN = 105.0
# Over-exposure gates. Midday sun (2026-08-08 session) saturated large
# scene regions; the reference-ball detector then locks onto arbitrary
# bright blobs and impact detection never sees a departure. Dappled
# background saturation is harmless (same day, 250 us: far-field 5%%
# saturated, trace clean), so the hard gate is LOCAL to the hitting zone.
BALL_ZONE_RADIUS_PX = 150
BALL_ZONE_SATURATION_MAX = 0.02
# A real impact must sit near the sound-trigger frame; a far-off "impact"
# means the ball patch never departed (wrong blob detected).
IMPACT_PRE_TRIGGER_MAX = 8
IMPACT_POST_TRIGGER_MAX = 10
# Moving-bright mask (adaptive): pixels saturated NOW but dark in the
# pre-swing background isolate the chrome shaft from static bright clutter.
BRIGHT_NOW_FLOOR = 110.0
BRIGHT_NOW_SCALE = 0.85  # fraction of the background's brightest content
DARK_BG_MARGIN = 25.0
BALL_THRESHOLD_FLOOR = 120.0
BALL_THRESHOLD_SCALE = 0.9

BALL_PATCH_RADIUS_FRAC = 0.4
# The ball's core counts as present while it changes by less than this, or by
# less than half the ball's own contrast when that is smaller (dim light).
BALL_PRESENT_DELTA = 30.0
BALL_PRESENT_CONTRAST_FRACTION = 0.5
BALL_PRESENT_NOISE_SIGMAS = 6.0
# Contrast surround (inner, outer radius) and denoise sigma, in ball diameters.
BALL_SURROUND_RADII_FRAC = (0.65, 0.9)
BALL_DENOISE_SIGMA_FRAC = 0.07

# --- clubhead selection -------------------------------------------------------
# The approach tracker localises the head from the ball side in every frame. Oct 27
# outdoors the sky set the glint threshold to 217 DN: only the chrome shaft passed
# it and the thickest moving blob near it was the blurred shaft, 100-150 px above
# the ball, so attack angle read the line of sight to a shaft point. The head's
# interior matches the background (44 vs 41 DN); its outline (120-165 DN) moves, and
# it turns and occludes the ball between frames, so point features slid onto the
# background. So: the shaft's axis in the moving pixels is walked down to where it
# leaves the club at the heel's sole (head_track.observe_shaft_axis, the head track's
# own rule and constants), in each frame, and the points are that heel and the hosel
# axis just above it, never the shaft's glint.
# Distances are metres at the resting ball's scale (its diameter in pixels).
HEAD_ABOVE_BALL_MAX_M = 0.12  # heel end above the ball centre; the approach is lower
HEAD_RADIUS_M = 0.10  # an iron blade (~75 mm) from its heel, with margin
# Heel to ball centre, across the image, in the approach window (impact-4 .. impact+1):
# Oct 27 measured 0.02-0.17 m; the golfer's legs stood 0.45 m and more from the ball.
HEAD_NEAR_BALL_M = 0.25
# C18a (club-arc REPORT, 3 Nov 2026): before contact the head may be as far from the ball as
# its approach covers (the OPS club speed times the time to contact, plus its own radius),
# never beyond this: past 0.45 m of the ball the walked line is the golfer or background.
HEAD_APPROACH_MAX_M = 0.45
HEAD_HOSEL_POINTS = 3  # heel's sole + points up the hosel; the reconstruction needs 3
SHAFT_SEARCH_ATTEMPTS = 4  # lines tried per lean before the shaft is declared absent
# A moving line wider than this many shaft bands (head_track.SHAFT_BAND_M) either side
# of its axis is a leg or arm edge: 3.6 cm across at the ball's scale, while the lower
# shaft blurred at the <= 300 us exposures the head track is checked at is narrower.
SHAFT_MAX_HALF_WIDTH_BANDS = 1.5
# G2 C1 (4 Nov 2026): the anchor is the heel-sole CORNER. Where the shaft axis meets the sole
# depends on the shaft's lean, so on Oct 27 shot 1 it slid 10 px (18 mm) along the sole
# frame to frame against the hand-marked corner. The corner is read as the hand marks read
# it (research club-path-audit/hand-marks.md): the sole edge is the half-max fall of a
# vertical profile (3-column mean) CORNER_SOLE_TOEWARD_M toe-ward of the heel, the heel edge
# the half-max fall of a horizontal profile (3-row mean) CORNER_HEEL_ABOVE_SOLE_M above the
# sole; the corner is (heel x, sole y). Distances at the resting ball's scale: the hand marks'
# 5 px, 4 px, 8 px in / 10 px out at 640x400 (1.78 mm/px at the tee). The sole is searched
# from CORNER_HEEL_ABOVE_SOLE_M above the axis/sole seed's height (it already sits on the
# sole: its heights agree with the hand marks to rms ~3 mm) so the hosel's brighter glint
# above the heel never sets the plateau; CORNER_PASSES re-centre the profiles on the corner.
CORNER_SOLE_TOEWARD_M = 0.009
CORNER_HEEL_ABOVE_SOLE_M = 0.007
CORNER_INSIDE_M = 0.014
CORNER_OUTSIDE_M = 0.018
CORNER_PASSES = 2
# A corner farther than this from the axis/sole seed is another edge: the seed stands.
CORNER_MAX_SHIFT_M = 0.02

# --- fusion constants ---------------------------------------------------------
# Impact-centered 3D fusion gates. These were frozen without TrackMan truth
# after the 2026-08-08 17-shot replay. They decide whether an experimental
# number is displayed; they do not calibrate or shift either angle.
# G2 C4: the OPS speed ratio tests a MEASURED depth only (an IWR club walk): over the
# located tee + OPS speed the forward speed is the OPS speed by construction and the ratio
# is >= 1 whatever the head did. The velocity MAD over the hosel points (one rigid anchor)
# tested no identity and no longer gates.
CHAINED_SPEED_RATIO_RANGE = (0.7, 1.3)
CHAINED_PATH_RANGE_DEG = (-25.0, 25.0)
CHAINED_AOA_RANGE_DEG = (-20.0, 10.0)
CHAINED_FEATURE_SPEED_RANGE_MPH = (25.0, 140.0)
CHAINED_FEATURE_PATH_RANGE_DEG = (-60.0, 60.0)
CHAINED_FEATURE_AOA_RANGE_DEG = (-45.0, 30.0)
APPROACH_PATH_WINDOW_MAD_MAX_DEG = 5.0
APPROACH_MIN_PATH_WINDOWS = 3
# G2 C2 (4 Nov 2026): the attack angle's tier is its propagated 1-sigma (HEAD_POSITION_SIGMA_M
# through the free-flight fit), never the range its value falls in: the old 'high' range
# (-12..+8) passed an extrapolated -9.8 and failed the measured -13.2 chord on Oct 27 shot 1.
# High within 1 deg (the gap-closure plan's TrackMan-class target is +-0.75), medium within 2.
ATTACK_SIGMA_HIGH_DEG = 1.0
ATTACK_SIGMA_MEDIUM_DEG = 2.0
# G2 follow-up (4 Nov 2026): a PHYSICAL plausibility label beside the sigma tiers. A precise
# track on wrong framing reads a precise impossible value (Oct 24 replay at 1280x800: iron
# attack angles -17 to -19 deg with a 'high' sigma tier). An attack angle or path outside
# these bounds is still reported, flagged "implausible" with the bound, its tier capped at
# low (and what is built on it inherits both). Small positive attack angles are plausible.
PLAUSIBLE_ATTACK_RANGE_DEG = (-12.0, 8.0)
PLAUSIBLE_PATH_RANGE_DEG = (-25.0, 25.0)
# G2 C3 (4 Nov 2026): every window ends at or before the last frame the ball rested in
# (offset 0); the contact lies between it and the next. The old preferred (-2, +1) took
# Oct 27 shot 1's f44, 1.1 ms after contact with the heel on the mat. Its three-frame span
# now ends at the last rest frame.
PREFERRED_PATH_OFFSETS = ((-3, 0), (-4, -1))
APPROACH_PATH_OFFSETS = (*PREFERRED_PATH_OFFSETS, (-1, 0), (-2, 0), (-3, -1))


def _image_scale(shape: tuple[int, ...]) -> float:
    """Scale pixel windows tuned at 640x400 to the active mode's focal length."""
    return ball_pixels.pixel_scale(shape[-1])


SOLE_DATUM_REASON = "the tracked point's offset to the sole is unknown"


@dataclass(frozen=True)
class HeadPosition:
    """One tracked image-feature position from the radar origin, on the camera clock."""

    t_s: float
    lateral_m: float
    up_m: float
    forward_m: float
    point_datum: str = "legacy_unknown"


@dataclass(frozen=True)
class CameraDeliveryGeometry:
    """Measured camera/radar geometry for rear-view club reconstruction."""

    camera_height_m: float
    radar_height_m: float
    tee_range_m: float
    ball_height_m: float
    # Camera optical-center position relative to radar center. Positive is
    # target-right when viewed from behind the sensors looking downrange.
    camera_lateral_offset_m: float = 0.0
    ball_diameter_m: float = GOLF_BALL_DIAMETER_M
    image_width_px: int = 640
    image_height_px: int = 400
    # Saved-frame mirroring changes image handedness. Keep public club path
    # positive in-to-out by restoring physical lateral orientation here.
    horizontal_pixel_sign: float = 1.0
    roll_correction_deg: float = 0.0
    camera_forward_offset_m: float = 0.0
    calibrated_model: Any = None
    # -(target yaw), + when the boresight points right of the target line; added
    # to club path as to horizontal launch. None: no target line set.
    horizontal_offset_deg: float | None = None
    # Resting ball's offset from the radar axis, + target-right; 0 = dead ahead.
    ball_lateral_offset_m: float = 0.0
    # Calibrated camera pitch and focal length. None: the resting ball sets both.
    setup_pitch_deg: float | None = None
    setup_focal_px: float | None = None

    @property
    def ball_forward_m(self) -> float:
        """Forward radar-to-ball distance from radar slant geometry."""
        vertical = math.hypot(self.ball_height_m - self.radar_height_m, self.ball_lateral_offset_m)
        return forward_distance_from_slant_range(self.tee_range_m, vertical)

    @property
    def ball_position_lfu(self) -> np.ndarray:
        """The resting ball in the radar-centred lateral, forward, up frame."""
        return np.array([self.ball_lateral_offset_m, self.ball_forward_m, self.ball_height_m])

    @property
    def camera_ball_forward_m(self) -> float:
        """Forward camera-to-ball distance; positive camera offset is downrange."""
        return self.ball_forward_m - self.camera_forward_offset_m

    @property
    def camera_origin(self) -> np.ndarray:
        """Camera origin in the radar-centered world coordinate system."""
        return np.array(
            [self.camera_lateral_offset_m, self.camera_forward_offset_m, self.camera_height_m]
        )


@dataclass(frozen=True)
class ChainedDelivery:
    """Camera clubhead motion plus IWR depth over the impact interval."""

    status: str
    attack_angle_deg: float | None = None
    club_path_deg: float | None = None
    confidence_tier: str = "withheld"
    speed_mph: float | None = None
    speed_ratio_ops: float | None = None
    velocity_mad_mph: float | None = None
    n_features: int = 0
    pre_path_deg: float | None = None
    pre_attack_angle_deg: float | None = None
    cross_path_deg: float | None = None
    cross_attack_angle_deg: float | None = None
    impact_frame: int | None = None
    impact_vs_trigger_ms: float | None = None
    scene_p995: float | None = None
    head_thickness_px: float | None = None
    path_window_count: int = 0
    path_window_mad_deg: float | None = None
    path_confidence_tier: str = "withheld"
    attack_confidence_tier: str = "withheld"
    # the attack angle's 1-sigma and how long before contact it is read (C2: at the last
    # pre-contact frame, never extrapolated to the contact)
    attack_angle_sigma_deg: float | None = None
    attack_angle_read_before_contact_ms: float | None = None
    # The IWR club track's own status; a rejected track is never camera depth.
    range_evidence_status: str | None = None
    club_path_frame: str = "unit_boresight"
    notes: tuple[str, ...] = ()
    camera_model: dict | None = None
    head_positions: tuple[HeadPosition, ...] = ()
    contact_t_s: float | None = None
    # where the contact instant came from (C13b): the ball's departure fit, or the
    # midpoint of the bracketing frames when there is none (labelled)
    contact_source: str | None = None
    contact_sigma_ms: float | None = None
    clock: str | None = None
    horizontal_offset_deg: float | None = None
    ball_position: dict | None = None
    # the camera head track's record when it ran as the last fallback (head_track.py)
    head_track: dict | None = None
    # the lower shaft's inclination to the horizon at contact (TrackMan's dynamic lie)
    shaft: dict | None = None
    # the frames of the window the path was read on (first, last), None for a median (C3)
    path_window_frames: tuple[int, int] | None = None
    # per metric ("attack_angle_deg", "club_path_deg"): {"plausibility": "implausible",
    # "bound_deg": [lo, hi], "note"} when its value lies outside the physical bound
    plausibility: dict = field(default_factory=dict)
    range_query_diagnostics: dict = field(default_factory=dict)
    attack_contact_selection: dict | None = None
    temporal_support: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ApproachPairEstimate:
    """One short camera/IWR velocity interval around impact."""

    path_deg: float
    attack_angle_deg: float
    speed_ratio_ops: float | None
    velocity_mad_mph: float
    n_features: int
    # Median (lateral, up, forward) per frame; None without IWR depth.
    positions_m: tuple[tuple[float, float, float], ...] | None = None
    # the attack angle's 1-sigma from the position noise (C2); None when not propagated
    attack_angle_sigma_deg: float | None = None
    attack_model: str = "unspecified"


@dataclass(frozen=True)
class CameraOpsReference:
    """OPS origin and tracked head position at a reading on the camera clock.

    Positions use the delivery geometry's lateral, forward, up frame in metres.
    The reading must be associated with this head and the pair's final timestamp.
    """

    ops_origin_lfu: tuple[float, float, float]
    head_position_lfu: tuple[float, float, float]
    timestamp_s: float
    clock: str


def _ratio_within(ratio: float | None, bounds: tuple[float, float]) -> bool:
    """Whether an OPS speed ratio was measured and lies within bounds."""
    return ratio is not None and bounds[0] <= ratio <= bounds[1]


def _qualified_path(estimate: ApproachPairEstimate, speed_ratio_tests_depth: bool) -> bool:
    return (
        not speed_ratio_tests_depth
        or _ratio_within(estimate.speed_ratio_ops, CHAINED_SPEED_RATIO_RANGE)
    ) and CHAINED_PATH_RANGE_DEG[0] <= estimate.path_deg <= CHAINED_PATH_RANGE_DEG[1]


def _window_facts(estimate: ApproachPairEstimate) -> str:
    ratio = (
        f"speed ratio {estimate.speed_ratio_ops:.2f}"
        if estimate.speed_ratio_ops is not None
        else "speed ratio unchecked"
    )
    return (
        f"{ratio}, velocity MAD {estimate.velocity_mad_mph:.1f} mph, "
        f"path {estimate.path_deg:.1f} deg, attack {estimate.attack_angle_deg:.1f} deg"
    )


def _pixels_to_world(
    points_px: np.ndarray,
    radar_range_m: float,
    *,
    ball,
    geometry: CameraDeliveryGeometry,
) -> np.ndarray:
    """Rear-camera pixels + IWR slant range -> lateral/height/forward meters.

    The reference ball supplies focal scale and camera pitch. Each pixel ray is
    intersected with the IWR slant-range sphere, accounting for the camera and
    radar sitting at different heights.
    """
    if geometry.calibrated_model is not None:
        xyz = geometry.calibrated_model.reconstruct(points_px, radar_range_m)
        return xyz[:, (0, 2, 1)]
    radar_origin = np.array([0.0, 0.0, geometry.radar_height_m])
    focal_px, pitch_rad, _radar_from_camera, _check = _camera_model(ball, geometry)
    rays = unit_world_rays(
        points_px,
        focal_px=focal_px,
        pitch_rad=pitch_rad,
        image_width_px=geometry.image_width_px,
        image_height_px=geometry.image_height_px,
        horizontal_pixel_sign=geometry.horizontal_pixel_sign,
        roll_correction_deg=geometry.roll_correction_deg,
    )
    xyz = intersect_radar_range_sphere(
        rays,
        radar_range_m,
        camera_origin_lfu=geometry.camera_origin,
        radar_origin_lfu=radar_origin,
    )
    # Public ordering remains lateral, vertical, forward.
    return xyz[:, (0, 2, 1)]


def _camera_model(ball, geometry: CameraDeliveryGeometry) -> tuple[float, float, np.ndarray, dict]:
    """The unit's calibrated pitch and focal length, else the resting ball's."""
    return resting_ball_camera_model(
        setup_pitch_deg=geometry.setup_pitch_deg,
        setup_focal_px=geometry.setup_focal_px,
        ball_x_px=ball.x,
        ball_y_px=ball.y,
        ball_diameter_px=ball.diameter_px,
        ball_diameter_m=geometry.ball_diameter_m,
        image_width_px=geometry.image_width_px,
        image_height_px=geometry.image_height_px,
        horizontal_pixel_sign=geometry.horizontal_pixel_sign,
        roll_correction_deg=geometry.roll_correction_deg,
        camera_origin_lfu=geometry.camera_origin,
        radar_origin_lfu=np.array([0.0, 0.0, geometry.radar_height_m]),
        ball_position_lfu=geometry.ball_position_lfu,
    )


def _velocity_angles(velocity: np.ndarray) -> tuple[float, float]:
    """Club path (azimuth) and attack angle (elevation) of a 3D velocity.

    Attack angle divides by the TOTAL horizontal speed, not by the forward
    component alone. The two agree only at zero club path; otherwise the
    forward-only form inflates the attack angle by a factor of 1/cos(path).
    Measured on session 20260825_181734 that is +0.052 deg mean and 0.347 deg
    max at the observed paths, rising to 0.60 deg at a 30 deg path -- small,
    but systematic and correlated with path.
    """
    lateral, vertical, forward = (float(value) for value in velocity)
    return (
        math.degrees(math.atan2(lateral, forward)),
        math.degrees(math.atan2(vertical, math.hypot(lateral, forward))),
    )


def _in_output_frame(delivery: ChainedDelivery, offset_deg: float | None) -> ChainedDelivery:
    """Publish the paths with the aim added once; with no aim set they stay as they are.

    A calibrated reconstruction is in the unit's frame like any other and takes the aim
    the same way (owner's decision 16D, 17 Nov 2026). A calibrated camera does not make
    an angle a target-line angle; an aim does."""
    if offset_deg is None:
        return delivery

    def turned(value: float | None) -> float | None:
        if value is None:
            return None
        return round(float(to_reported_deg(value, offset_deg)), 2)

    return replace(
        delivery,
        club_path_deg=turned(delivery.club_path_deg),
        pre_path_deg=turned(delivery.pre_path_deg),
        cross_path_deg=turned(delivery.cross_path_deg),
        club_path_frame=frame_for(offset_deg),
    )


def combine_approach_estimates(
    path_estimates: list[ApproachPairEstimate],
    *,
    attack_estimate: ApproachPairEstimate | None,
    preferred_path_estimate: ApproachPairEstimate | None = None,
    timing_plausible: bool,
    speed_ratio_tests_depth: bool = True,
) -> ChainedDelivery:
    """Combine independent impact windows without coupling path and AoA.

    ``speed_ratio_tests_depth``: False when the depth is assumed from the OPS speed itself
    (the located tee), so the ratio gates nothing (C4)."""
    notes: list[str] = []
    support = {name: {"reasons": []} for name in ("club_path_deg", "attack_angle_deg")}

    path_candidates = [
        estimate
        for estimate in path_estimates
        if _qualified_path(estimate, speed_ratio_tests_depth)
    ]
    path_deg = None
    path_mad = None
    path_confidence = "withheld"
    if preferred_path_estimate is not None:
        support["club_path_deg"]["selection"] = "preferred"
        path_deg = preferred_path_estimate.path_deg
        values = np.asarray([estimate.path_deg for estimate in path_candidates])
        path_mad = float(np.median(np.abs(values - path_deg))) if len(values) else None
        preferred_quality = _qualified_path(preferred_path_estimate, speed_ratio_tests_depth)
        if preferred_quality and timing_plausible:
            path_confidence = "high" if path_mad is not None and path_mad <= 2.0 else "medium"
            if len(path_candidates) < APPROACH_MIN_PATH_WINDOWS:
                path_confidence = "medium"
                support["club_path_deg"]["reasons"].append(
                    f"path corroboration: {len(path_candidates)} qualified window(s), fewer than "
                    f"{APPROACH_MIN_PATH_WINDOWS}; overlapping windows are not independent evidence"
                )
        else:
            path_confidence = "low"
        if not preferred_quality:
            notes.append(
                "path outside plausible bounds (" + _window_facts(preferred_path_estimate) + ")"
            )
    elif len(path_candidates) >= APPROACH_MIN_PATH_WINDOWS:
        values = np.asarray([estimate.path_deg for estimate in path_candidates])
        median = float(np.median(values))
        path_mad = float(np.median(np.abs(values - median)))
        if path_mad <= APPROACH_PATH_WINDOW_MAD_MAX_DEG:
            support["club_path_deg"]["selection"] = "qualified_median"
            path_deg = median
            path_confidence = "high" if timing_plausible and path_mad <= 2.0 else "medium"
    if path_deg is None and path_estimates:
        support["club_path_deg"]["selection"] = "all_window_median"
        values = np.asarray([estimate.path_deg for estimate in path_estimates])
        path_deg = float(np.median(values))
        path_mad = float(np.median(np.abs(values - path_deg)))
        path_confidence = "low"
        notes.append(
            f"path from {len(path_estimates)} window(s) outside plausible bounds "
            f"or scattered (MAD {path_mad:.1f} deg)"
        )

    attack_angle_deg = attack_estimate.attack_angle_deg if attack_estimate else None
    attack_sigma = attack_estimate.attack_angle_sigma_deg if attack_estimate else None
    attack_confidence = "withheld"
    plausible_attack = (
        attack_estimate is not None
        and CHAINED_AOA_RANGE_DEG[0] <= attack_estimate.attack_angle_deg <= CHAINED_AOA_RANGE_DEG[1]
    )
    if attack_estimate is not None:
        # C2: the tier is the propagated sigma; an implausible value or timing caps it low
        attack_confidence = "low"
        if plausible_attack and timing_plausible and attack_sigma is not None:
            if attack_sigma <= ATTACK_SIGMA_HIGH_DEG:
                attack_confidence = "high"
            elif attack_sigma <= ATTACK_SIGMA_MEDIUM_DEG:
                attack_confidence = "medium"
    if attack_estimate is not None and not plausible_attack:
        notes.append(
            "attack angle outside plausible bounds (" + _window_facts(attack_estimate) + ")"
        )

    if attack_estimate is not None:
        support["attack_angle_deg"]["model"] = attack_estimate.attack_model
        if attack_estimate.attack_model == "interval_chord":
            attack_confidence = "low"
            support["attack_angle_deg"]["reasons"].append(
                "attack interval chord at its midpoint; positional sigma excludes curvature "
                "and does not qualify a contact-local tangent"
            )

    common = {
        "attack_angle_deg": (round(attack_angle_deg, 2) if attack_angle_deg is not None else None),
        "club_path_deg": round(path_deg, 2) if path_deg is not None else None,
        "path_window_count": len(path_candidates),
        "path_window_mad_deg": round(path_mad, 2) if path_mad is not None else None,
        "path_confidence_tier": path_confidence,
        "attack_confidence_tier": attack_confidence,
        "attack_angle_sigma_deg": (round(attack_sigma, 2) if attack_sigma is not None else None),
        "speed_mph": None,
        "speed_ratio_ops": (
            round(attack_estimate.speed_ratio_ops, 3)
            if attack_estimate and attack_estimate.speed_ratio_ops is not None
            else None
        ),
        "velocity_mad_mph": (
            round(attack_estimate.velocity_mad_mph, 2) if attack_estimate else None
        ),
        "n_features": attack_estimate.n_features if attack_estimate else 0,
        "notes": tuple(notes),
        "temporal_support": support,
    }
    if path_deg is not None and attack_angle_deg is not None:
        high = path_confidence == "high" and attack_confidence == "high"
        return ChainedDelivery(
            status="approach_high" if high else "approach_mixed",
            confidence_tier="high" if high else "experimental",
            **common,
        )
    if path_deg is not None:
        return ChainedDelivery(
            status="approach_path_only",
            confidence_tier="experimental",
            **common,
        )
    if attack_angle_deg is not None:
        return ChainedDelivery(
            status="approach_aoa_only",
            confidence_tier="experimental",
            **common,
        )
    return ChainedDelivery(status="rejected_no_stable_approach", **common)


def _preferred_path_offsets(
    pair_estimates: dict[tuple[int, int], ApproachPairEstimate],
) -> tuple[int, int] | None:
    """The offsets of the interval nearest the impact that ends before it, if estimated."""
    return next((offsets for offsets in PREFERRED_PATH_OFFSETS if offsets in pair_estimates), None)


def _preferred_path_estimate(
    pair_estimates: dict[tuple[int, int], ApproachPairEstimate],
) -> ApproachPairEstimate | None:
    """Select the interval nearest TrackMan's instantaneous-impact definition."""
    offsets = _preferred_path_offsets(pair_estimates)
    return pair_estimates[offsets] if offsets is not None else None


def _window_before_contact(indexes, timestamps_ns: np.ndarray, contact_s: float) -> bool:
    """Whether every frame of a window was exposed before the contact instant (C3)."""
    return all(float(timestamps_ns[int(index)]) / 1e9 < contact_s for index in indexes)


def _delivery_from_feature_pair(
    feature_pixels: np.ndarray,
    timestamps_s: np.ndarray,
    radar_ranges_m: np.ndarray,
    *,
    ball,
    geometry: CameraDeliveryGeometry,
    ops_club_speed_mph: float,
) -> ApproachPairEstimate | None:
    """Reconstruct one short pre-impact interval from matched image features."""
    pixels = np.asarray(feature_pixels, dtype=float)
    times = np.asarray(timestamps_s, dtype=float)
    ranges = np.asarray(radar_ranges_m, dtype=float)
    if pixels.ndim != 3 or pixels.shape[1:] != (2, 2):
        return None
    if len(pixels) < 3 or times.shape != (2,) or ranges.shape != (2,):
        return None
    elapsed = float(times[1] - times[0])
    if elapsed <= 0.0:
        return None
    positions = np.stack(
        [
            _pixels_to_world(pixels[:, frame], ranges[frame], ball=ball, geometry=geometry)
            for frame in range(2)
        ],
        axis=1,
    )
    velocity = (positions[:, 1] - positions[:, 0]) / elapsed
    speeds_mph = np.linalg.norm(velocity, axis=1) * 2.23694
    angles = np.asarray([_velocity_angles(value) for value in velocity])
    plausible = (
        (speeds_mph > CHAINED_FEATURE_SPEED_RANGE_MPH[0])
        & (speeds_mph < CHAINED_FEATURE_SPEED_RANGE_MPH[1])
        & (angles[:, 0] > CHAINED_FEATURE_PATH_RANGE_DEG[0])
        & (angles[:, 0] < CHAINED_FEATURE_PATH_RANGE_DEG[1])
        & (angles[:, 1] > CHAINED_FEATURE_AOA_RANGE_DEG[0])
        & (angles[:, 1] < CHAINED_FEATURE_AOA_RANGE_DEG[1])
    )
    velocity = velocity[plausible]
    if len(velocity) < 3:
        return None
    center = np.median(velocity, axis=0)
    path_deg, attack_angle_deg = _velocity_angles(center)
    speed_mph = float(np.median(np.linalg.norm(velocity, axis=1)) * 2.23694)
    velocity_mad_mph = float(np.median(np.linalg.norm(velocity - center, axis=1)) * 2.23694)
    head = np.median(positions[plausible], axis=0)
    return ApproachPairEstimate(
        path_deg=path_deg,
        attack_angle_deg=attack_angle_deg,
        speed_ratio_ops=speed_mph / ops_club_speed_mph if ops_club_speed_mph else None,
        velocity_mad_mph=velocity_mad_mph,
        n_features=len(velocity),
        positions_m=tuple(tuple(float(value) for value in frame) for frame in head),
    )


def camera_ops_delivery_from_feature_pair(
    feature_pixels: np.ndarray,
    timestamps_s: np.ndarray,
    *,
    ball,
    geometry: CameraDeliveryGeometry,
    ops_club_speed_mph: float,
    ops_reference: CameraOpsReference | None = None,
    timestamp_source: str | None = None,
) -> ApproachPairEstimate | None:
    """Recover a constant interval velocity from camera flow and OPS radial speed.

    Two perspective equations and LOS dot velocity close the solution. Depth and
    LOS refer to the head at the final frame, at the OPS reading's time. No ball
    position or contact time silently stands in for this reference. This is an
    interval model, not a measurement of instantaneous impact delivery.
    """
    pixels = np.asarray(feature_pixels, dtype=float)
    times = np.asarray(timestamps_s, dtype=float)
    if pixels.ndim != 3 or pixels.shape[1:] != (2, 2) or len(pixels) < 3:
        return None
    if times.shape != (2,) or not math.isfinite(float(np.diff(times)[0])):
        return None
    elapsed = float(times[1] - times[0])
    if elapsed <= 0.0 or not math.isfinite(ops_club_speed_mph) or ops_club_speed_mph <= 0.0:
        return None
    if (
        ops_reference is None
        or timestamp_source is None
        or ops_reference.clock != timestamp_source
        or not math.isfinite(ops_reference.timestamp_s)
        or not math.isclose(ops_reference.timestamp_s, float(times[-1]), rel_tol=0.0, abs_tol=1e-9)
        or not np.all(np.isfinite(pixels))
        or geometry.calibrated_model is not None
    ):
        return None
    try:
        head = np.asarray(ops_reference.head_position_lfu, dtype=float)
        ops = np.asarray(ops_reference.ops_origin_lfu, dtype=float)
    except (TypeError, ValueError):
        return None
    if head.shape != (3,) or ops.shape != (3,) or not np.all(np.isfinite([head, ops])):
        return None
    distance = float(np.linalg.norm(head - ops))
    if distance <= 0.0:
        return None
    los = (head - ops) / distance
    focal_px, pitch_rad, _radar, _check = _camera_model(ball, geometry)
    sine, cosine = math.sin(pitch_rad), math.cos(pitch_rad)
    relative = head - geometry.camera_origin
    head_depth_m = cosine * relative[1] + sine * relative[2]
    if not math.isfinite(head_depth_m) or head_depth_m <= 0.0:
        return None
    sight = np.array([los[0], -sine * los[1] + cosine * los[2], cosine * los[1] + sine * los[2]])

    center_x = geometry.image_width_px / 2.0
    center_y = geometry.image_height_px / 2.0

    def normalized(points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        image_x = geometry.horizontal_pixel_sign * (points[:, 0] - center_x) / focal_px
        image_z = -(points[:, 1] - center_y) / focal_px
        return deroll_normalized_offsets(
            image_x,
            image_z,
            geometry.roll_correction_deg,
        )

    first_x, first_z = normalized(pixels[:, 0])
    last_x, last_z = normalized(pixels[:, 1])
    x_rate = (last_x - first_x) / elapsed
    z_rate = (last_z - first_z) / elapsed
    speed_ms = ops_club_speed_mph / 2.23694
    velocities = []
    for image_x, image_z, dx_dt, dz_dt in zip(
        first_x,
        first_z,
        x_rate,
        z_rate,
        strict=True,
    ):
        # The finite perspective difference uses first-frame u and final-frame Z.
        # Substituting Vx=Z*du/dt+u*Vz in LOS dot V gives a linear solve for Vz.
        denominator = sight[2] + sight[0] * image_x + sight[1] * image_z
        if not math.isfinite(denominator) or abs(denominator) <= 1e-8:
            continue
        camera_forward = (
            speed_ms - head_depth_m * (sight[0] * dx_dt + sight[1] * dz_dt)
        ) / denominator
        if not math.isfinite(camera_forward) or camera_forward <= 0.0:
            continue
        camera_lateral = head_depth_m * dx_dt + image_x * camera_forward
        camera_vertical = head_depth_m * dz_dt + image_z * camera_forward

        world_forward = math.cos(pitch_rad) * camera_forward - math.sin(pitch_rad) * camera_vertical
        world_vertical = (
            math.sin(pitch_rad) * camera_forward + math.cos(pitch_rad) * camera_vertical
        )
        world_lateral = camera_lateral
        path_deg, attack_angle_deg = _velocity_angles(
            np.asarray([world_lateral, world_vertical, world_forward])
        )
        if (
            CHAINED_FEATURE_PATH_RANGE_DEG[0] < path_deg < CHAINED_FEATURE_PATH_RANGE_DEG[1]
            and CHAINED_FEATURE_AOA_RANGE_DEG[0]
            < attack_angle_deg
            < CHAINED_FEATURE_AOA_RANGE_DEG[1]
        ):
            velocities.append([world_lateral, world_vertical, world_forward])

    if len(velocities) < 3:
        return None
    velocity = np.asarray(velocities)
    center = np.median(velocity, axis=0)
    path_deg, attack_angle_deg = _velocity_angles(center)
    velocity_mad_mph = float(np.median(np.linalg.norm(velocity - center, axis=1)) * 2.23694)
    return ApproachPairEstimate(
        path_deg=path_deg,
        attack_angle_deg=attack_angle_deg,
        speed_ratio_ops=None,
        velocity_mad_mph=velocity_mad_mph,
        n_features=len(velocity),
    )


def approach_reach_m(before_contact_s: float | None, speed_mps: float | None) -> float:
    """How far from the ball (m) the head may be in a frame ``before_contact_s`` before the
    contact: ``speed x time + HEAD_RADIUS_M`` within ``HEAD_NEAR_BALL_M`` ..
    ``HEAD_APPROACH_MAX_M``; the old radius after contact or without a speed."""
    if (
        before_contact_s is None
        or speed_mps is None
        or not math.isfinite(float(before_contact_s))
        or before_contact_s <= 0.0
        or not math.isfinite(float(speed_mps))
        or speed_mps <= 0.0
    ):
        return HEAD_NEAR_BALL_M
    reach = float(speed_mps) * float(before_contact_s) + HEAD_RADIUS_M
    return min(HEAD_APPROACH_MAX_M, max(HEAD_NEAR_BALL_M, reach))


def _shaft_ends(
    moving: np.ndarray,
    walk: np.ndarray,
    *,
    px_per_m: float,
    band: float,
    ball_xy: tuple[float, float],
    reach_m: float = HEAD_NEAR_BALL_M,
) -> tuple[list[tuple[np.ndarray, np.ndarray]], list[str]]:
    """Each lean's shaft (heel end, direction) in ``moving``, and the lines refused.

    ``observe_shaft_axis`` returns the longest steep moving line and walks it down to
    the heel. A line is refused by name, its corridor cleared and the search repeated
    when its moving support is wider than ``SHAFT_MAX_HALF_WIDTH_BANDS`` shaft bands
    either side, or its walked end lies beyond ``HEAD_NEAR_BALL_M`` of the ball: a
    golfer's leg or arm edge, or background. A line without a walked end is skipped.
    ``ball_xy`` and the results are in ``moving``'s pixels.
    """
    import cv2  # pylint: disable=import-outside-toplevel

    thickness = cv2.distanceTransform(moving.astype(np.uint8), cv2.DIST_L2, 5)
    yy, xx = np.mgrid[0 : moving.shape[0], 0 : moving.shape[1]]
    near = reach_m * px_per_m
    ends, refused = [], []
    for golfer_on_left in (True, False):
        mask = moving.copy()
        for _attempt in range(SHAFT_SEARCH_ATTEMPTS):
            axis = observe_shaft_axis(
                mask,
                walk,
                min_length_px=SHAFT_MIN_LENGTH_M * px_per_m,
                band_px=band,
                gap_px=max(3.0, FERRULE_GAP_M * px_per_m),
                golfer_on_left=golfer_on_left,
            )
            if axis is None:
                break
            point, direction = np.asarray(axis.point_px), np.asarray(axis.direction_px)
            support = np.asarray(axis.support_pixels_px, dtype=int).reshape(-1, 2)
            width = float(thickness[support[:, 1], support[:, 0]].max()) if len(support) else 0.0
            distance = math.dist(axis.end_px, ball_xy) if axis.end_px is not None else None
            if width > SHAFT_MAX_HALF_WIDTH_BANDS * band:
                refused.append(
                    f"moving line {2 * width:.0f} px wide is not a shaft: golfer or background"
                )
            elif distance is not None and distance > near:
                refused.append(
                    f"moving line ends {distance:.0f} px from the ball (limit {near:.0f}):"
                    " golfer or background"
                )
            elif distance is not None:
                along = (support - np.asarray(axis.end_px)) @ np.asarray(direction, dtype=float)
                top = support[int(np.argmin(along))].astype(float) if len(support) else None
                across_px = (support - point) @ np.array([-direction[1], direction[0]])
                # the line's own position error: its pixels' spread across it over sqrt(n)
                residual = (
                    float(np.sqrt(np.mean(across_px**2)) / math.sqrt(len(support)))
                    if len(support)
                    else None
                )
                ends.append((np.asarray(axis.end_px, dtype=float), direction, top, residual))
                break
            across = (xx - point[0]) * direction[1] - (yy - point[1]) * direction[0]
            mask &= np.abs(across) > max(3.0 * band, 2.0 * width)
    return ends, refused


@dataclass(frozen=True)
class _HeadAnchor:
    """Where the shaft's axis leaves the club at the heel's sole, in one frame."""

    point_px: np.ndarray
    direction_px: np.ndarray  # shaft axis, unit, pointing down toward the head
    step_px: float  # the shaft's band half-width: spacing of the hosel points
    thickness_px: float  # largest inscribed radius of the head's moving pixels
    shaft_top_px: np.ndarray | None = None  # the shaft line's far (upper) end, same frame
    shaft_residual_px: float | None = None  # the line's position error across it, px
    # the shaft axis's end on the sole (the seed), and whether the corner replaced it (C1)
    axis_point_px: np.ndarray | None = None
    corner_status: str = "axis_sole_point"

    def hosel_points(self) -> np.ndarray:
        """The heel's sole and two points up the hosel axis: rigid on the head."""
        steps = np.arange(HEAD_HOSEL_POINTS, dtype=float)[:, None]
        return self.point_px[None, :] - steps * self.step_px * self.direction_px[None, :]


def _half_max_fall(profile: np.ndarray, inside: int, min_contrast_dn: float) -> float | None:
    """Where ``profile`` (inside first, outside last) first falls through halfway between
    its plateau (the strongest of the first ``inside`` samples) and the outside (the median
    of its last three), in samples; None without a fall or with less contrast than
    ``min_contrast_dn``. The plateau's sign sets the polarity: a head darker than the net
    behind it is a negative difference."""
    if len(profile) < 4 or inside < 1:
        return None
    head = profile[: min(inside, len(profile))]
    polarity = 1.0 if head[int(np.argmax(np.abs(head)))] >= 0 else -1.0
    values = np.clip(polarity * profile, 0.0, None)
    peak = int(np.argmax(values[: len(head)]))
    outside = float(np.median(values[-3:]))
    if values[peak] - outside < min_contrast_dn:
        return None
    level = 0.5 * (values[peak] + outside)
    for k in range(peak, len(values) - 1):
        above, below = values[k] - level, values[k + 1] - level
        if above >= 0.0 > below:
            return k + above / (above - below)
    return None


def _heel_sole_corner(
    signed: np.ndarray,
    seed_px: np.ndarray,
    *,
    toe_sign: float,
    px_per_m: float,
    min_contrast_dn: float,
) -> tuple[float, float] | None:
    """The heel-sole corner (x, y) px nearest ``seed_px`` (the shaft axis's end on the sole)
    in ``signed`` (frame minus background), the head's toe toward ``toe_sign`` (+ image
    right), or None when an edge is missing, off the frame, without contrast, or farther
    than ``CORNER_MAX_SHIFT_M`` from the seed. See ``CORNER_SOLE_TOEWARD_M``."""
    height, width = signed.shape
    sx = 1 if toe_sign >= 0 else -1
    toeward, rise = CORNER_SOLE_TOEWARD_M * px_per_m, CORNER_HEEL_ABOVE_SOLE_M * px_per_m
    inside, outside = CORNER_INSIDE_M * px_per_m, CORNER_OUTSIDE_M * px_per_m
    seed_x, seed_y = (float(v) for v in seed_px)
    corner_x, corner = seed_x, None
    for _pass in range(CORNER_PASSES):
        column = int(round(corner_x + sx * toeward))
        rows = np.arange(int(round(seed_y - rise)), int(round(seed_y + inside)) + 1)
        if column < 1 or column > width - 2 or rows[0] < 0 or rows[-1] >= height:
            return None
        fall = _half_max_fall(
            signed[rows][:, column - 1 : column + 2].mean(axis=1),
            int(round(rise)) + 3,
            min_contrast_dn,
        )
        if fall is None:
            return None
        sole_y = float(rows[0] + fall)
        row = int(round(sole_y - rise))
        cols = np.arange(
            int(round(corner_x + sx * inside)), int(round(corner_x - sx * outside)) - sx, -sx
        )
        if row < 1 or row > height - 2 or cols.min() < 0 or cols.max() >= width:
            return None
        fall = _half_max_fall(
            signed[row - 1 : row + 2][:, cols].mean(axis=0),
            int(round(inside)) + 1,
            min_contrast_dn,
        )
        if fall is None:
            return None
        corner_x = float(cols[0] - sx * fall)
        corner = (corner_x, sole_y)
    if corner is None or math.dist(corner, (seed_x, seed_y)) > CORNER_MAX_SHIFT_M * px_per_m:
        return None
    return corner


def _clubhead_anchor(
    frame: np.ndarray, background: np.ndarray, ball, *, reach_m: float = HEAD_NEAR_BALL_M
) -> tuple[_HeadAnchor | None, str | None]:
    """The clubhead's heel in one frame, found from the ball side, or the refusal.

    Selection: the shaft is a steep line in the pixels moving against the background,
    searched within ``HOSEL_NEAR_BALL_M`` of the ball either side and down to
    ``ROI_BELOW_M`` below it; its axis is walked down to where it leaves the club at
    the heel's sole (``observe_shaft_axis``, the head track's rule), and lines too wide
    for a shaft or ending beyond ``HEAD_NEAR_BALL_M`` of the ball are refused
    (``_shaft_ends``). Of each lean direction's shaft, the end nearest the ball is kept.
    It must lie within ``HEAD_ABOVE_BALL_MAX_M`` above the ball centre, and moving head
    pixels must surround it. Thresholds are noise sigmas of this frame's own difference
    near the ball, never the scene's brightest content.
    """
    import cv2  # pylint: disable=import-outside-toplevel

    background = background.astype(np.uint8)
    px_per_m = float(ball.diameter_px) / GOLF_BALL_DIAMETER_M
    height, width = frame.shape
    lane = HOSEL_NEAR_BALL_M * px_per_m
    x0, x1 = max(0, int(ball.x - lane)), min(width, int(ball.x + lane) + 1)
    y1 = min(height, int(ball.y + ROI_BELOW_M * px_per_m) + 1)
    if x1 - x0 < 8 or y1 < 8:
        return None, "no shaft: the ball's lane is outside the frame"
    signed = frame[:y1, x0:x1].astype(np.float32) - background[:y1, x0:x1].astype(np.float32)
    # Median absolute deviation: the club and golfer in this frame do not inflate it.
    noise = 1.4826 * float(np.median(np.abs(signed - np.median(signed))))
    moving_dn = max(MOVING_SIGMAS * noise, MOVING_FLOOR_DN)
    band = max(3.0, SHAFT_BAND_M * px_per_m)
    ends, refused = _shaft_ends(
        np.abs(signed) > moving_dn,
        np.abs(signed) > max(WALK_SIGMAS * noise, WALK_FLOOR_DN),
        px_per_m=px_per_m,
        band=band,
        ball_xy=(ball.x - x0, ball.y),
        reach_m=reach_m,
    )
    if not ends:
        return None, "; ".join(refused or ["no shaft line in the moving pixels"])
    anchor, direction, top, residual = min(
        (
            (end + (x0, 0), axis, None if top is None else top + (x0, 0), residual)
            for end, axis, top, residual in ends
        ),
        key=lambda item: math.dist(item[0], (ball.x, ball.y)),
    )
    above = float(ball.y - anchor[1])
    # a head still on its approach may be higher by as much as it may be farther (C18a)
    above_max = max(HEAD_ABOVE_BALL_MAX_M, reach_m if reach_m > HEAD_NEAR_BALL_M else 0.0)
    if above > above_max * px_per_m:
        return None, (
            f"shaft end {above:.0f} px above the ball, beyond its height band "
            f"({above_max * px_per_m:.0f} px)"
        )

    # The head: moving pixels round the heel, outside the shaft's band above it.
    yy, xx = np.mgrid[0:height, 0:width]
    along = (xx - anchor[0]) * direction[0] + (yy - anchor[1]) * direction[1]
    across = (xx - anchor[0]) * direction[1] - (yy - anchor[1]) * direction[0]
    radius = HEAD_RADIUS_M * px_per_m
    head = ((xx - anchor[0]) ** 2 + (yy - anchor[1]) ** 2 <= radius**2) & ~(
        (np.abs(across) <= band) & (along < -2.0 * band)
    )
    head_moving = (cv2.absdiff(frame, background) > moving_dn) & head
    if not head_moving.any():
        return None, "no moving head pixels at the shaft's end"
    thickness = cv2.distanceTransform(head_moving.astype(np.uint8), cv2.DIST_L2, 5)
    # C1: the heel-sole corner, seeded from the axis/sole point; the toe lies on the side
    # of the head's moving pixels
    axis_point = np.asarray(anchor, dtype=float)
    toe_side = float(np.mean(xx[head_moving])) - axis_point[0]
    corner = (
        _heel_sole_corner(
            frame.astype(np.float32) - background.astype(np.float32),
            axis_point,
            toe_sign=toe_side,
            px_per_m=px_per_m,
            min_contrast_dn=max(WALK_SIGMAS * noise, WALK_FLOOR_DN),
        )
        if toe_side != 0.0
        else None
    )
    return (
        _HeadAnchor(
            point_px=np.asarray(corner if corner is not None else axis_point, dtype=float),
            direction_px=np.asarray(direction, dtype=float),
            step_px=band,
            thickness_px=float(thickness.max()),
            shaft_top_px=top,
            shaft_residual_px=residual,
            axis_point_px=axis_point,
            corner_status="heel_sole_corner" if corner is not None else "axis_sole_point",
        ),
        None,
    )


def _refuse(reasons: list[str] | None, reason: str) -> None:
    if reasons is not None:
        reasons.append(reason)


def _clubhead_pair_tracks(
    frames: np.ndarray,
    background: np.ndarray,
    ball,
    *,
    first_idx: int,
    second_idx: int,
    bright_now: float,
    dark_bg: float,
    reasons: list[str] | None = None,
    reach_m=None,
) -> tuple[np.ndarray | None, float | None]:
    """The clubhead's hosel points in both frames of one approach interval.

    ``reach_m(index)``: how far from the ball the head may be in that frame (C18a).

    The head is localised in each frame on its own (``_clubhead_anchor``): its
    appearance turns and occludes the ball between frames, so it is found, not
    followed. The points are the heel's sole and points up the hosel axis, one rigid
    set on the head, ``[point, first/second, xy]``. A refusal's reason is appended to
    ``reasons``. The glint thresholds ``bright_now``/``dark_bg`` no longer select the
    club: outdoors the sky sets them and only the shaft passed.
    """
    del bright_now, dark_bg
    if first_idx < 0 or second_idx >= len(frames) or first_idx >= second_idx:
        return None, None
    anchors = []
    for label, index in (("seed", first_idx), ("end", second_idx)):
        anchor, refusal = _clubhead_anchor(
            frames[index],
            background,
            ball,
            reach_m=reach_m(index) if reach_m is not None else HEAD_NEAR_BALL_M,
        )
        if anchor is None:
            _refuse(reasons, f"{label} frame {index}: {refusal}")
            return None, (anchors[0].thickness_px if anchors else None)
        anchors.append(anchor)
    tracks = np.stack([anchor.hosel_points() for anchor in anchors], axis=1)
    return tracks, anchors[0].thickness_px


def _head_positions(
    pair_estimates: dict[tuple[int, int], ApproachPairEstimate],
    impact_idx: int,
    camera_s: np.ndarray,
) -> tuple[HeadPosition, ...]:
    """One head position per tracked frame: the median over the intervals that saw it."""
    by_frame: dict[int, list] = {}
    for offsets, estimate in pair_estimates.items():
        for offset, position in zip(offsets, estimate.positions_m or ()):
            by_frame.setdefault(impact_idx + offset, []).append(position)
    positions = []
    for frame in sorted(by_frame):
        lateral, up, forward = np.median(np.asarray(by_frame[frame]), axis=0)
        positions.append(
            HeadPosition(
                t_s=float(camera_s[frame]),
                lateral_m=float(lateral),
                up_m=float(up),
                forward_m=float(forward),
                point_datum="median_constructed_hosel_features",
            )
        )
    return tuple(positions)


def _support_cadence(sensor_timestamp_ns, spans) -> dict:
    """Inspect consecutive archive intervals in consumed spans, never tracked-point strides."""
    intervals = sorted({i for first, last in spans for i in range(first, last)})
    result = {
        "status": "unknown",
        "clock": "sensor_timestamp_ns",
        "interval_after_frames": intervals,
        "gaps": [],
        "heuristic": "interval >1.5 times archive median sensor interval; missing count inferred",
        "physical_timing_qualified": False,
    }
    if sensor_timestamp_ns is None:
        return result
    sensor = np.asarray(sensor_timestamp_ns)
    if (
        sensor.ndim != 1
        or sensor.dtype.kind not in "iu"
        or len(sensor) < 2
        or not intervals
        or not np.all(np.isfinite(sensor))
        or np.any(np.diff(sensor) <= 0)
        or intervals[-1] + 1 >= len(sensor)
    ):
        return result
    gaps = [gap for gap in sensor_cadence_gaps(sensor) if gap["after_frame"] in intervals]
    result.update(status="gap_in_support" if gaps else "no_anomaly_detected", gaps=gaps)
    return result


def _temporal_support(result, pairs, impact_idx, camera_s, sensor, attack_frames, depth_status):
    """Bind each selected metric to its actual fit and reconstruction dependencies."""
    support = {
        name: {**item, "reasons": list(item["reasons"])}
        for name, item in result.temporal_support.items()
    }
    if sensor is not None and np.asarray(sensor).shape != camera_s.shape:
        sensor = None
    qualified = [
        offsets
        for offsets, estimate in pairs.items()
        if _qualified_path(estimate, not depth_assumed(depth_status))
    ]
    preferred = _preferred_path_offsets(pairs)
    if preferred is not None:
        path_pairs = list(dict.fromkeys([preferred, *qualified]))
        path_frames = [impact_idx + offset for offset in preferred]
    else:
        path_pairs = (
            qualified
            if support["club_path_deg"].get("selection") == "qualified_median"
            else list(pairs)
        )
        path_frames = sorted({impact_idx + offset for pair in path_pairs for offset in pair})
    attack_pairs = [
        offsets
        for offsets, estimate in pairs.items()
        if any(
            impact_idx + offset in attack_frames
            for offset, _position in zip(offsets, estimate.positions_m or ())
        )
    ]
    if support["attack_angle_deg"].get("model") == "interval_chord":
        attack_pairs = [(-1, 0)] if (-1, 0) in pairs else []
    changes = {}
    for name, fit_frames, consumed in (
        ("club_path_deg", path_frames, path_pairs),
        ("attack_angle_deg", attack_frames, attack_pairs),
    ):
        if getattr(result, name) is None:
            continue
        item = support[name]
        spans = [(impact_idx + first, impact_idx + last) for first, last in consumed]
        item.update(
            fit_frame_indices=fit_frames,
            fit_timestamps_s=[float(camera_s[i]) for i in fit_frames],
            reconstruction_windows=[list(span) for span in spans],
            reconstruction_window_timestamps_s=[
                [float(camera_s[first]), float(camera_s[last])] for first, last in spans
            ],
            cadence=_support_cadence(sensor, spans),
            contact_bracket_cadence=_support_cadence(sensor, [(impact_idx, impact_idx + 1)]),
        )
        if name == "club_path_deg":
            item.update(
                model="preferred_interval" if preferred else "window_median",
                qualified_corroborating_windows=[
                    [impact_idx + first, impact_idx + last] for first, last in qualified
                ],
                windows_independent=False,
            )
        cadence = item["cadence"]["status"]
        if cadence != "no_anomaly_detected":
            item["reasons"].append(
                f"{name.removesuffix('_deg')} sensor cadence "
                + (
                    "gap in contributing support (missing frames inferred)"
                    if cadence == "gap_in_support"
                    else "unknown; no usable sensor cadence evidence"
                )
            )
            tier = "path_confidence_tier" if name == "club_path_deg" else "attack_confidence_tier"
            if getattr(result, tier) in ("high", "medium"):
                changes[tier] = "low"
        bracket_cadence = item["contact_bracket_cadence"]["status"]
        if bracket_cadence != "no_anomaly_detected":
            # Both routes select reconstruction windows relative to the last-rest frame.
            item["reasons"].append(
                f"{name.removesuffix('_deg')} contact bracket sensor cadence "
                + (
                    "gap (missing frames inferred); rest-relative support selection is uncertain"
                    if bracket_cadence == "gap_in_support"
                    else "unknown; no usable sensor cadence evidence"
                )
            )
            tier = "path_confidence_tier" if name == "club_path_deg" else "attack_confidence_tier"
            if getattr(result, tier) in ("high", "medium"):
                changes[tier] = "low"
    if changes and result.status == "approach_high":
        changes.update(status="approach_mixed", confidence_tier="experimental")
    return replace(result, temporal_support=support, **changes)


def flag_implausible(delivery: ChainedDelivery) -> ChainedDelivery:
    """``delivery`` with an attack angle or path outside its physical bound
    (``PLAUSIBLE_ATTACK_RANGE_DEG`` / ``PLAUSIBLE_PATH_RANGE_DEG``) flagged in
    ``plausibility`` and its tier capped at low; the values are kept."""
    flags, tiers = {}, {}
    for name, tier_name, bound, what in (
        ("attack_angle_deg", "attack_confidence_tier", PLAUSIBLE_ATTACK_RANGE_DEG, "attack angle"),
        ("club_path_deg", "path_confidence_tier", PLAUSIBLE_PATH_RANGE_DEG, "club path"),
    ):
        value = getattr(delivery, name)
        if value is None or bound[0] <= value <= bound[1]:
            continue
        flags[name] = {
            "plausibility": "implausible",
            "bound_deg": [bound[0], bound[1]],
            "note": (
                f"implausible: {what} {value:+.1f} deg outside the physical bound "
                f"{bound[0]:+.0f}..{bound[1]:+.0f} deg (reported, confidence capped at low)"
            ),
        }
        if getattr(delivery, tier_name) in ("high", "medium"):
            tiers[tier_name] = "low"
    if not flags:
        return delivery
    changes = {"plausibility": {**delivery.plausibility, **flags}, **tiers}
    if delivery.status == "approach_high":
        changes.update(status="approach_mixed", confidence_tier="experimental")
    notes = tuple(flag["note"] for flag in flags.values())
    return replace(delivery, notes=(*delivery.notes, *notes), **changes)


def estimate_chained_delivery(*args, **kwargs) -> ChainedDelivery:
    """Estimate final-approach club delivery from camera, IWR, and OPS
    (``_estimate_chained_delivery``), its values' physical plausibility flagged."""
    return flag_implausible(_estimate_chained_delivery(*args, **kwargs))


def _estimate_chained_delivery(
    frames: np.ndarray,
    host_timestamp_ns: np.ndarray,
    *,
    trigger_index: int | None,
    range_evidence,
    geometry: CameraDeliveryGeometry,
    ops_club_speed_mph: float | None,
    reference_ball: ReferenceBall | None = None,
    reference_ball_selected: bool = False,
    sensor_timestamp_ns: np.ndarray | None = None,
    head_track: HeadTrackContext | None = None,
    ops_reference: CameraOpsReference | None = None,
    measured_contact: Mapping | None = None,
) -> ChainedDelivery:
    """Estimate final-approach club delivery from camera, IWR, and OPS.

    Every time comes from one frame clock; the radar is reached only through the contact anchor.
    With a ``head_track`` context, a rejection for no ball or no stable clubhead falls back
    to the camera head track (``head_track.py``), experimental.
    """
    range_evidence_status = (
        getattr(range_evidence, "status", "accepted") if range_evidence is not None else None
    )
    range_evidence = accepted_range_evidence(range_evidence)
    notes: list[str] = []
    if range_evidence is None and ops_reference is None:
        notes.append("camera+OPS needs the OPS origin, associated head position and reading time")
    if ops_club_speed_mph is None:
        # The camera+OPS route needs a radial reading as well as its geometry.
        if range_evidence is None:
            return ChainedDelivery(status="rejected_no_ops_speed")
        notes.append("no OPS club speed: speed ratio unchecked")
    if frames.ndim != 3 or len(frames) < 20:
        return ChainedDelivery(status="rejected_invalid_frames")
    if np.asarray(host_timestamp_ns).shape != (len(frames),):
        return ChainedDelivery(status="rejected_invalid_timing")
    timestamps_ns, timestamp_source = frame_clock(host_timestamp_ns, sensor_timestamp_ns)

    background = np.median(frames[:15], axis=0).astype(np.uint8)
    scene_p995, _ball_threshold, bright_now, dark_bg = _adaptive_thresholds(background)
    if scene_p995 < SCENE_P995_MIN:
        notes.append(f"scene dim: p99.5 {scene_p995:.0f} DN, below {SCENE_P995_MIN:.0f}")
    ball = reference_ball

    def fallback(rejected: ChainedDelivery, resting_ball) -> ChainedDelivery:
        return _head_track_fallback(
            rejected,
            frames=frames,
            timestamps_ns=timestamps_ns,
            timestamp_source=timestamp_source,
            ball=resting_ball,
            geometry=geometry,
            ops_club_speed_mph=ops_club_speed_mph,
            context=head_track,
        )

    if ball is None and reference_ball_selected:
        return fallback(
            ChainedDelivery(status="rejected_no_ball", scene_p995=scene_p995, notes=tuple(notes)),
            None,
        )
    scale = ball_pixels.pixel_scale(frames.shape[2])
    if ball is None:
        try:
            ball = detect_reference_ball(frames, pixel_scale=scale)
        except ValueError:
            return fallback(
                ChainedDelivery(
                    status="rejected_no_ball", scene_p995=scene_p995, notes=tuple(notes)
                ),
                None,
            )
    camera_check = None
    if geometry.calibrated_model is None:
        try:
            camera_check = _camera_model(ball, geometry)[3]
        except ValueError:
            camera_check = None
        if camera_check is not None and camera_check.get("disagrees"):
            notes.append(str(camera_check["warning"]))
    yy, xx = np.mgrid[0 : frames.shape[1], 0 : frames.shape[2]]
    image_scale = _image_scale(frames.shape)
    ball_zone_radius = max(50.0, BALL_ZONE_RADIUS_PX * image_scale)
    ball_zone = (xx - ball.x) ** 2 + (yy - ball.y) ** 2 <= ball_zone_radius**2
    saturated_zone = float(np.mean(background[ball_zone] >= 250))
    camera_quality_clean = saturated_zone <= BALL_ZONE_SATURATION_MAX

    contact = camera_contact_time(
        frames,
        timestamps_ns,
        ball,
        trigger_index=trigger_index,
        timestamp_source=timestamp_source,
    )
    measured = measured_contact_time(
        measured_contact, timestamps_ns, timestamp_source, trigger_index
    )
    if isinstance(measured, CameraContact):
        contact = measured
    elif measured:
        notes.append(f"measured contact not used: {measured}")
    trigger_contact = contact is None
    if trigger_contact:
        if head_track is not None and head_track.trigger_source not in (None, "sound_gate"):
            return ChainedDelivery(
                status="rejected_no_observed_contact",
                scene_p995=scene_p995,
                notes=tuple([*notes, "native capture trigger is not an observation of contact"]),
            )
        if trigger_index is None or not 0 <= trigger_index < len(frames) - 1:
            return ChainedDelivery(
                status="rejected_no_impact", scene_p995=scene_p995, notes=tuple(notes)
            )
        # The trigger fires 0.5-4 ms after contact; its frame stands in, labelled.
        contact = CameraContact(
            impact_frame=int(trigger_index),
            contact_ns=float(timestamps_ns[trigger_index]),
            timestamp_source=timestamp_source,
            contact_vs_trigger_frame_ms=0.0,
        )
        notes.append("contact from the trigger frame: no ball departure was seen")
    impact_idx = contact.impact_frame
    impact_vs_trigger_ms = None
    timing_plausible = trigger_index is None and camera_quality_clean
    if trigger_index is not None:
        impact_vs_trigger_ms = (
            int(timestamps_ns[impact_idx]) - int(timestamps_ns[trigger_index])
        ) / 1e6
        timing_plausible = (
            camera_quality_clean
            and not trigger_contact
            and (
                trigger_index - IMPACT_PRE_TRIGGER_MAX
                <= impact_idx
                <= trigger_index + IMPACT_POST_TRIGGER_MAX
            )
        )

    contact_camera_s = contact.contact_ns / 1e9
    range_query = CameraRangeQuery(range_evidence)
    pair_estimates: dict[tuple[int, int], ApproachPairEstimate] = {}
    head_thicknesses = []
    speed_mps = ops_club_speed_mph / 2.23694 if ops_club_speed_mph else None

    def reach_for(index: int) -> float:
        return approach_reach_m(contact_camera_s - float(timestamps_ns[index]) / 1e9, speed_mps)

    ops_reference_needed = False
    for offsets in APPROACH_PATH_OFFSETS:
        indexes = np.asarray([impact_idx + offset for offset in offsets])
        if indexes.min() < 0 or not _window_before_contact(
            indexes, timestamps_ns, contact_camera_s
        ):
            continue
        refusals: list[str] = []
        feature_tracks, head_thickness = _clubhead_pair_tracks(
            frames,
            background,
            ball,
            first_idx=int(indexes[0]),
            second_idx=int(indexes[1]),
            bright_now=bright_now,
            dark_bg=dark_bg,
            reasons=refusals,
            reach_m=reach_for,
        )
        if head_thickness is not None:
            head_thicknesses.append(head_thickness)
        notes.extend(f"no clubhead in window {offsets}: {reason}" for reason in refusals)
        if feature_tracks is None:
            continue
        if range_evidence is None and ops_reference is None:
            ops_reference_needed = True
        camera_times_s = timestamps_ns[indexes].astype(float) / 1e9
        try:
            if range_evidence is None and (
                geometry.calibrated_model is not None or ops_reference is None
            ):
                estimate = None
            elif range_evidence is None:
                estimate = camera_ops_delivery_from_feature_pair(
                    feature_tracks,
                    camera_times_s,
                    ball=ball,
                    geometry=geometry,
                    ops_club_speed_mph=ops_club_speed_mph,
                    ops_reference=ops_reference,
                    timestamp_source=timestamp_source,
                )
            else:
                relative_s = camera_times_s - contact_camera_s
                radar_ranges_m = np.asarray([range_query.relative(offset) for offset in relative_s])
                if any(value is None for value in radar_ranges_m):
                    continue
                estimate = _delivery_from_feature_pair(
                    feature_tracks,
                    camera_times_s,
                    radar_ranges_m,
                    ball=ball,
                    geometry=geometry,
                    ops_club_speed_mph=ops_club_speed_mph,
                )
        except ValueError:
            estimate = None
        if estimate is not None:
            pair_estimates[offsets] = estimate

    head_thickness = max(head_thicknesses, default=None)
    camera_s = timestamps_ns.astype(float) / 1e9
    common = {
        "impact_frame": impact_idx,
        "impact_vs_trigger_ms": (
            round(impact_vs_trigger_ms, 2) if impact_vs_trigger_ms is not None else None
        ),
        "scene_p995": round(scene_p995, 1),
        "head_thickness_px": (round(head_thickness, 2) if head_thickness is not None else None),
        "range_evidence_status": range_evidence_status,
        "range_query_diagnostics": range_query.diagnostics,
        "notes": tuple(notes),
        "camera_model": camera_check,
        "head_positions": _head_positions(pair_estimates, impact_idx, camera_s),
        "contact_t_s": contact_camera_s,
        "contact_source": "trigger_frame" if trigger_contact else contact.source,
        "contact_sigma_ms": contact.sigma_ms,
        "clock": timestamp_source,
        "horizontal_offset_deg": (
            float(geometry.horizontal_offset_deg)
            if geometry.horizontal_offset_deg is not None
            else None
        ),
        "ball_position": {
            "lateral_m": float(geometry.ball_position_lfu[0]),
            "up_m": float(geometry.ball_position_lfu[2]),
            "forward_m": float(geometry.ball_position_lfu[1]),
        },
    }
    common["shaft"] = _shaft_at_contact(
        frames,
        background,
        ball,
        camera_s,
        impact_idx,
        contact_camera_s,
        range_at=(
            (lambda t: range_query.relative(t - contact_camera_s))
            if range_evidence is not None
            else None
        ),
        geometry=geometry,
    )
    if not pair_estimates:
        if range_evidence is None and geometry.calibrated_model is not None:
            return ChainedDelivery(status="rejected_calibrated_requires_iwr_range", **common)
        if ops_reference_needed:
            return fallback(ChainedDelivery(status="rejected_no_ops_reference", **common), ball)
        return fallback(ChainedDelivery(status="rejected_no_stable_clubhead", **common), ball)
    attack_estimate = pair_estimates.get((-1, 0))
    if attack_estimate is not None:
        attack_estimate = replace(attack_estimate, attack_model="interval_chord")
    attack_frames = [impact_idx - 1, impact_idx] if attack_estimate is not None else []
    if attack_estimate is not None:
        # heights are above the hitting surface: the ball's centre sits its radius over it
        tangent = contact_tangent(
            common["head_positions"],
            contact_t_s=contact_camera_s,
            last_rest_t_s=float(camera_s[impact_idx]),
            contact_sigma_ms=contact.sigma_ms,
            next_frame_t_s=float(camera_s[impact_idx + 1])
            if impact_idx + 1 < len(camera_s)
            else None,
            surface_up_m=float(geometry.ball_position_lfu[2]) - GOLF_BALL_DIAMETER_M / 2.0,
        )
        common["attack_contact_selection"] = {
            **tangent.selection,
            "clock": timestamp_source,
            "contact_source": common["contact_source"],
        }
        if tangent.datum_note is not None:
            notes.append(tangent.datum_note)
        # This tangent describes the tracked point; it does not establish sole contact.
        if tangent.attack_angle_deg is not None:
            notes.append(
                f"attack angle {tangent.attack_angle_deg:.1f} +- {tangent.sigma_deg:.1f} deg "
                f"at the last pre-contact frame, {tangent.read_before_contact_ms:.1f} ms before "
                "contact (no extrapolation); the chord into it read "
                f"{attack_estimate.attack_angle_deg:.1f}"
            )
            attack_estimate = replace(
                attack_estimate,
                attack_angle_deg=tangent.attack_angle_deg,
                attack_angle_sigma_deg=tangent.sigma_deg,
                attack_model="quadratic_tangent",
            )
            selected_times = tangent.selection["nominal_selected_timestamps_s"]
            attack_frames = [i for i, t_s in enumerate(camera_s) if float(t_s) in selected_times]
            common["attack_angle_read_before_contact_ms"] = round(tangent.read_before_contact_ms, 3)
        else:
            attack_estimate = _chord_with_sigma(attack_estimate, impact_idx, camera_s)
            chord_mid_s = 0.5 * (camera_s[impact_idx - 1] + camera_s[impact_idx])
            common["attack_angle_read_before_contact_ms"] = round(
                1e3 * (contact_camera_s - chord_mid_s), 3
            )
    result = combine_approach_estimates(
        list(pair_estimates.values()),
        attack_estimate=attack_estimate,
        preferred_path_estimate=_preferred_path_estimate(pair_estimates),
        timing_plausible=timing_plausible,
        speed_ratio_tests_depth=not depth_assumed(range_evidence_status),
    )
    result = _temporal_support(
        result,
        pair_estimates,
        impact_idx,
        camera_s,
        sensor_timestamp_ns if timestamp_source == "sensor_timestamp_ns" else None,
        attack_frames,
        range_evidence_status,
    )
    selection = common.get("attack_contact_selection")
    if (
        result.attack_angle_deg is not None
        and selection is not None
        and selection["status"] != "conditional_stable"
    ):
        notes.append(selection["reason"])
        result = replace(
            result,
            attack_confidence_tier="low"
            if result.attack_confidence_tier in ("high", "medium")
            else result.attack_confidence_tier,
            confidence_tier="experimental"
            if result.confidence_tier == "high"
            else result.confidence_tier,
            status="approach_mixed" if result.status == "approach_high" else result.status,
        )
    common["notes"] = (*notes, *result.notes)
    preferred = _preferred_path_offsets(pair_estimates)
    if preferred is not None and result.club_path_deg is not None:
        common["path_window_frames"] = (impact_idx + preferred[0], impact_idx + preferred[1])
    if range_evidence is None and (
        result.attack_angle_deg is not None or result.club_path_deg is not None
    ):
        # Camera+OPS closes the geometry, but TrackMan has not validated this
        # fallback yet. Keep every recovered value visible and explicitly low
        # confidence rather than inheriting the primary estimator's tiers.
        return _in_output_frame(
            ChainedDelivery(
                **{
                    **vars(result),
                    **common,
                    "status": "camera_ops_fallback",
                    "confidence_tier": "experimental",
                    "path_confidence_tier": (
                        "low" if result.club_path_deg is not None else "withheld"
                    ),
                    "attack_confidence_tier": (
                        "low" if result.attack_angle_deg is not None else "withheld"
                    ),
                }
            ),
            geometry.horizontal_offset_deg,
        )
    return _in_output_frame(
        ChainedDelivery(**{**vars(result), **common}), geometry.horizontal_offset_deg
    )


def _chord_with_sigma(
    estimate: ApproachPairEstimate, impact_idx: int, camera_s: np.ndarray
) -> ApproachPairEstimate:
    """The (impact - 1, impact) chord with its sigma propagated from its two positions (C2),
    read at its midpoint; the estimate unchanged without positions."""
    if not estimate.positions_m or len(estimate.positions_m) != 2:
        return estimate
    times = np.asarray([camera_s[impact_idx - 1], camera_s[impact_idx]], dtype=float)
    read = slope_with_sigma(
        times,
        np.asarray(estimate.positions_m, dtype=float),
        at_s=float(times.mean()),
        degree=1,
        position_sigma_m=HEAD_POSITION_SIGMA_M,
    )
    if read is None:
        return estimate
    return replace(estimate, attack_angle_sigma_deg=read[1])


# The attack angle is read at the ball-defined contact (C10b, 2 Nov 2026): the chord
# (impact - 1, impact) is centred a frame before it, and a descending head steepens the
# earlier it is read (Oct 27 shot 1: -13.2 deg as a chord, 3.6 ms before contact).
CONTACT_TANGENT_MIN_FRAMES = 3
# Preserve the existing temporal fit support; this is not a physical free-flight gate.
CONTACT_TANGENT_WINDOW_S = 0.015
# Legacy reference constants, not a conversion from current tracked points to the sole.
HEEL_ANCHOR_ABOVE_SOLE_M = 0.035
HEAD_HEIGHT_NOISE_M = 0.005
# Existing per-axis tracked-position noise for propagation, not a sole-accuracy bound.
HEAD_POSITION_SIGMA_M = 0.003


@dataclass(frozen=True)
class ContactTangent:
    """The conditional tangent of supported pre-contact tracked positions."""

    attack_angle_deg: float | None
    free_flight_frames: int
    reason: str | None = None
    # Why the supplied surface cannot select the tracked-point fit support.
    datum_note: str | None = None
    # The angle's 1-sigma, its last supported frame, and the contact reference.
    sigma_deg: float | None = None
    read_t_s: float | None = None
    contact_t_s: float | None = None
    selection: dict | None = None

    @property
    def read_before_contact_ms(self) -> float | None:
        """How long before the contact the angle is read, ms."""
        if self.read_t_s is None or self.contact_t_s is None:
            return None
        return 1e3 * (self.contact_t_s - self.read_t_s)


def slope_with_sigma(
    times_s: np.ndarray, xyz: np.ndarray, *, at_s: float, degree: int, position_sigma_m: float
) -> tuple[float, float] | None:
    """The attack angle (deg) of a per-axis polynomial fit (``degree`` in time) of ``xyz``
    (lateral, up, forward m) differentiated at ``at_s``, and its 1-sigma: independent
    ``position_sigma_m`` noise per axis propagated linearly through the fit and the angle.
    None when the fit is not determined or not finite."""
    times = np.asarray(times_s, dtype=float) - float(at_s)
    if len(times) < degree + 1:
        return None
    design = np.vander(times, degree + 1, increasing=True)  # 1, t, t^2
    weights = np.linalg.pinv(design)[1]  # d/dt at t=0 is the linear coefficient
    velocity = weights @ np.asarray(xyz, dtype=float)
    lateral, up, forward = (float(v) for v in velocity)
    horizontal = math.hypot(lateral, forward)
    if not np.all(np.isfinite(velocity)) or horizontal <= 0.0:
        return None
    gradient = np.array([-up * lateral / horizontal, horizontal, -up * forward / horizontal]) / (
        horizontal**2 + up**2
    )
    sigma = float(position_sigma_m) * float(np.linalg.norm(weights) * np.linalg.norm(gradient))
    return _velocity_angles(velocity)[1], math.degrees(sigma)


def _contact_selection(
    pre, *, contact_t_s, last_rest_t_s, next_frame_t_s, contact_sigma_ms, tangent_used
):
    """Evaluate existing predicates over a declared model interval with a fixed upper frame."""

    def selected(contact):
        return [float(p.t_s) for p in pre if p.t_s >= contact - CONTACT_TANGENT_WINDOW_S - 1e-9]

    nominal = selected(contact_t_s)
    result = {
        "status": "unknown",
        "reason": "contact selection uncertainty is unknown; no usable declared contact sigma",
        "meaning": "membership sensitivity within supplied model contact +/-1 sigma; not a physical timing bound or accuracy qualification",
        "window_s": CONTACT_TANGENT_WINDOW_S,
        "comparison_tolerance_s": 1e-9,
        "nominal_selected_timestamps_s": nominal,
        "nominal_attack_route": "tangent" if tangent_used else "chord",
        "contact_sigma_ms": None,
        "contact_interval_s": None,
        "endpoint_selected_timestamps_s": None,
        "lower_window_membership_changed": None,
        "tangent_chord_support_switch": None,
        "support_switch_meaning": "count crosses existing 3-distinct-time eligibility; alternate fits are not recomputed or claimed finite",
        "physical_timing_qualified": False,
        "frame_bracket": {"status": "unavailable"},
        "positional_sigma_excludes_contact_selection_uncertainty": True,
    }
    sigma = contact_sigma_ms
    if (
        isinstance(sigma, (bool, np.bool_))
        or not isinstance(sigma, (int, float, np.number))
        or not math.isfinite(float(sigma))
        or sigma < 0
    ):
        return result
    if not all(
        value is not None and math.isfinite(float(value)) for value in (contact_t_s, last_rest_t_s)
    ):
        result["reason"] = (
            "contact selection uncertainty is unknown; contact/frame time is unavailable"
        )
        return result
    lo, hi = float(contact_t_s) - float(sigma) / 1000, float(contact_t_s) + float(sigma) / 1000
    lower, upper = selected(lo), selected(hi)
    counts = [len(set(times)) for times in (lower, nominal, upper)]
    changed = lower != upper
    switch = min(counts) < CONTACT_TANGENT_MIN_FRAMES <= max(counts)
    result.update(
        contact_sigma_ms=float(sigma),
        contact_interval_s=[lo, hi],
        endpoint_selected_timestamps_s={"lower_contact": lower, "upper_contact": upper},
        distinct_timestamp_counts={
            "lower_contact": counts[0],
            "nominal": counts[1],
            "upper_contact": counts[2],
        },
        lower_window_membership_changed=changed,
        tangent_chord_support_switch=switch,
        lower_window_breakpoints_s=[float(p.t_s) + CONTACT_TANGENT_WINDOW_S + 1e-9 for p in pre],
        breakpoint_meaning="point remains selected while point_t >= contact_t - window_s - comparison_tolerance_s; endpoint predicate evaluations are authoritative",
    )
    if (
        next_frame_t_s is None
        or not math.isfinite(float(next_frame_t_s))
        or next_frame_t_s <= last_rest_t_s
    ):
        result["reason"] = (
            "contact selection uncertainty is unknown; contact frame bracket is unavailable"
        )
        return result
    outside = lo < last_rest_t_s or hi > next_frame_t_s
    result["frame_bracket"] = {
        "status": "available",
        "last_rest_t_s": float(last_rest_t_s),
        "next_frame_t_s": float(next_frame_t_s),
        "last_rest_boundary_reached": lo <= last_rest_t_s <= hi,
        "next_frame_boundary_reached": lo <= next_frame_t_s <= hi,
        "interval_outside_fixed_bracket": outside,
        "upper_selection_cutoff_shifted": False,
        "meaning": "fixed supplied contact-frame bracket; next frame is not necessarily an observed moving-ball witness",
    }
    affects = outside or (changed and (tangent_used or max(counts) >= CONTACT_TANGENT_MIN_FRAMES))
    result["status"] = "sensitive" if affects else "conditional_stable"
    result["reason"] = (
        "contact selection uncertainty: the supplied model +/-1 sigma interval changes attack support or reaches beyond its fixed frame bracket; positional ranges exclude this selection uncertainty"
        if affects
        else None
    )
    return result


def contact_tangent(
    head_positions,
    *,
    contact_t_s: float,
    last_rest_t_s: float,
    surface_up_m: float | None = None,
    position_sigma_m: float = HEAD_POSITION_SIGMA_M,
    contact_sigma_ms: float | None = None,
    next_frame_t_s: float | None = None,
) -> ContactTangent:
    """Fit the last pre-contact tracked positions and read their tangent within support.

    The unchanged time window and fit do not qualify physical free flight. No current
    tracked-point datum establishes its sole offset, so a supplied surface cannot
    select or truncate this window.
    """
    ordered = sorted(head_positions, key=lambda p: p.t_s)
    pre = [p for p in ordered if p.t_s <= last_rest_t_s + 1e-9]
    end_t, free, datum_note = contact_t_s, pre, None
    if surface_up_m is not None:
        datum_note = SOLE_DATUM_REASON + "; the surface does not select tracked positions"
    window = [p for p in free if p.t_s >= end_t - CONTACT_TANGENT_WINDOW_S - 1e-9]
    count = len({p.t_s for p in window})

    def selection(tangent_used):
        return _contact_selection(
            pre,
            contact_t_s=contact_t_s,
            last_rest_t_s=last_rest_t_s,
            next_frame_t_s=next_frame_t_s,
            contact_sigma_ms=contact_sigma_ms,
            tangent_used=tangent_used,
        )

    if count < CONTACT_TANGENT_MIN_FRAMES:
        reason = (
            f"fewer than {CONTACT_TANGENT_MIN_FRAMES} pre-contact tracked frames in the last "
            f"{CONTACT_TANGENT_WINDOW_S * 1e3:.0f} ms before contact ({count})"
        )
        return ContactTangent(
            None, count, reason, datum_note=datum_note, selection=selection(False)
        )
    times = np.asarray([p.t_s for p in window], dtype=float)
    xyz = np.asarray([[p.lateral_m, p.up_m, p.forward_m] for p in window], dtype=float)
    read_t = float(times.max())
    read = slope_with_sigma(times, xyz, at_s=read_t, degree=2, position_sigma_m=position_sigma_m)
    if read is None:
        return ContactTangent(
            None,
            count,
            "the tracked-position fit is not finite",
            datum_note=datum_note,
            selection=selection(False),
        )
    return ContactTangent(
        read[0],
        count,
        datum_note=datum_note,
        sigma_deg=read[1],
        read_t_s=read_t,
        contact_t_s=float(contact_t_s),
        selection=selection(True),
    )


def attack_angle_at_contact(
    head_positions,
    *,
    contact_t_s: float,
    last_rest_t_s: float,
    surface_up_m: float | None = None,
) -> float | None:
    """``contact_tangent``'s angle alone, read at the last supported pre-contact frame."""
    return contact_tangent(
        head_positions,
        contact_t_s=contact_t_s,
        last_rest_t_s=last_rest_t_s,
        surface_up_m=surface_up_m,
    ).attack_angle_deg


def shaft_inclination_deg(points_px: np.ndarray, range_m: float, *, ball, geometry) -> float:
    """The angle to the horizon of the shaft between two image points (heel end, upper end),
    both read at the head's range (the shaft's own depth change over a short segment is not
    modelled)."""
    world = _pixels_to_world(
        np.asarray(points_px, dtype=float), range_m, ball=ball, geometry=geometry
    )
    lateral, up, forward = (float(v) for v in world[1] - world[0])
    return math.degrees(math.atan2(abs(up), math.hypot(lateral, forward)))


def _shaft_at_contact(
    frames, background, ball, camera_s, impact_idx, contact_s, *, range_at, geometry
) -> dict:
    """The lower shaft's inclination at the ball-defined contact: per bracket frame from the
    shaft line the head anchor walks (heel end, upper end), linear to the contact instant.
    Absolute, as TrackMan reports it; the club category's static lie is research data the
    shipped stage does not read."""
    if range_at is None:
        return {"status": "not_measured", "reason": "no head depth (no range evidence)"}
    frames_used = (impact_idx, impact_idx + 1)
    if frames_used[1] >= len(frames):
        return {"status": "not_measured", "reason": "no frame after the last rest frame"}
    per_frame = {}
    for index in frames_used:
        anchor, refusal = _clubhead_anchor(frames[index], background, ball)
        if anchor is None or anchor.shaft_top_px is None:
            return {
                "status": "not_measured",
                "reason": f"no shaft line at f{index}: {refusal or 'no upper end'}",
            }
        axis_point = anchor.axis_point_px if anchor.axis_point_px is not None else anchor.point_px
        points = np.array([axis_point, anchor.shaft_top_px])
        depth = range_at(float(camera_s[index]))
        if depth is None:
            return {"status": "not_measured", "reason": f"unsupported shaft range at f{index}"}
        per_frame[index] = shaft_inclination_deg(points, depth, ball=ball, geometry=geometry)
    t0, t1 = (float(camera_s[i]) for i in frames_used)
    fraction = min(1.0, max(0.0, (contact_s - t0) / (t1 - t0))) if t1 > t0 else 0.5
    a0, a1 = (per_frame[i] for i in frames_used)
    value = a0 + (a1 - a0) * fraction
    return {
        "status": "measured",
        "inclination_deg": value,
        "frames": list(frames_used),
        "per_frame_deg": {str(i): per_frame[i] for i in frames_used},
        "contact_fraction": fraction,
        "note": "both shaft points read at the head's range",
    }


def _head_track_fallback(
    rejected: ChainedDelivery,
    *,
    frames: np.ndarray,
    timestamps_ns: np.ndarray,
    timestamp_source: str,
    ball,
    geometry: CameraDeliveryGeometry,
    ops_club_speed_mph: float | None,
    context: HeadTrackContext | None,
) -> ChainedDelivery:
    """The camera head track in place of ``rejected``, or ``rejected`` with its reason."""
    if context is None:
        return rejected
    camera, ball_px, range_m = _head_track_camera(ball, geometry, context)
    window = context.contact_window_ns
    timing = None
    if context.sound_timing is not None:
        ball_ruf = None
        if ball_px is not None:
            cx, cy = camera.centre_px
            ray = np.array(
                [
                    camera.horizontal_pixel_sign * (ball_px[0] - cx),
                    -(ball_px[1] - cy),
                    camera.focal_px,
                ]
            )
            ball_ruf = ray * range_m / np.linalg.norm(ray)
        timing = sound_contact_record(
            context.gate_interval_ns,
            ball_camera_ruf_m=ball_ruf,
            inputs=context.sound_timing,
            trigger_source=context.trigger_source,
        )
        window = timing["contact_interval_ns"]
    track = estimate_head_track(
        HeadTrackInputs(
            frames=frames,
            timestamps_ns=timestamps_ns,
            camera=camera,
            ball_px=ball_px,
            ball_range_m=range_m,
            ops_club_speed_mph=ops_club_speed_mph,
            contact_window_ns=(window if timestamp_source == "sensor_timestamp_ns" else None),
            exposure_us=context.exposure_us,
            ball_range_sigma_m=context.ball_range_sigma_m,
            handedness=context.handedness,
            club=context.club,
            ops_speed_time_ns=context.ops_speed_time_ns,
            ops_speed_clock=context.ops_speed_clock,
            ops_speed_referred_to=context.ops_speed_referred_to,
        )
    )
    record = track.to_dict()
    if context.trigger_source is not None:
        record["trigger_source"] = context.trigger_source
    if timing is not None:
        record["contact_timing"] = timing
        record["notes"].append(timing["reason"])
    elif context.legacy_sound_model:
        record["contact_timing"] = {
            "status": "legacy_unqualified",
            "physical_timing_qualified": False,
        }
    if track.status != "ok":
        reason = "; ".join(record["notes"])
        return replace(
            rejected,
            head_track=record,
            notes=(*rejected.notes, f"camera head track: {track.status}: {reason}"),
        )
    if (track.speed_reference or {}).get("status") != "explicit_contact_model":
        return replace(
            rejected,
            status="rejected_no_ops_reference",
            club_path_deg=None,
            attack_angle_deg=None,
            speed_mph=None,
            head_positions=(),
            confidence_tier="withheld",
            path_confidence_tier="withheld",
            attack_confidence_tier="withheld",
            head_track=record,
            notes=(
                *rejected.notes,
                "camera head track: no contact-bound OPS speed reference; conditional model "
                "and observed pixels retained as diagnostics",
            ),
        )
    path = track.club_path_deg if track.club_path_flag is None else None
    attack = track.attack_angle_deg if track.attack_angle_flag is None else None
    flags = tuple(flag for flag in (track.club_path_flag, track.attack_angle_flag) if flag)
    delivery = replace(
        rejected,
        status=HEAD_TRACK_SOURCE,
        club_path_deg=path,
        attack_angle_deg=attack,
        confidence_tier="experimental",
        path_confidence_tier="experimental" if path is not None else "withheld",
        attack_confidence_tier="experimental" if attack is not None else "withheld",
        speed_mph=track.speed_mph,
        impact_frame=track.last_rest_frame,
        contact_t_s=track.contact_ns / 1e9,
        clock=timestamp_source,
        # a flagged angle withholds the positions too: the arc would show it another way
        head_positions=() if flags else _head_track_positions(track, geometry),
        horizontal_offset_deg=(
            float(geometry.horizontal_offset_deg)
            if geometry.horizontal_offset_deg is not None
            else None
        ),
        head_track=record,
        notes=(
            *rejected.notes,
            f"{rejected.status}: camera head track used (experimental): path "
            f"+-{track.club_path_sigma_deg:.1f} deg, attack +-{track.attack_angle_sigma_deg:.1f} deg",
            *flags,
            *track.notes,
        ),
    )
    return _in_output_frame(delivery, geometry.horizontal_offset_deg)


def _head_track_positions(track, geometry: CameraDeliveryGeometry) -> tuple[HeadPosition, ...]:
    """The head track's hosel points moved from the camera's optical centre to the radar-
    centred frame the arc and the resting ball share, on the frame clock."""
    lateral, forward, up = (float(value) for value in geometry.camera_origin)
    return tuple(
        HeadPosition(
            t_s=float(point["t_ns"]) / 1e9,
            lateral_m=lateral + float(point["lateral_m"]),
            up_m=up + float(point["up_m"]),
            forward_m=forward + float(point["forward_m"]),
            point_datum="reconstructed_shaft_axis_endpoint",
        )
        for point in track.positions
    )


def _head_track_camera(ball, geometry: CameraDeliveryGeometry, context: HeadTrackContext):
    """The head track's pinhole, the resting ball's pixel and its range from the camera.

    The chained estimator's camera model: the unit's calibrated pitch and focal length, else
    the resting ball's. Without a found ball the setup's ball position stands in, sized at
    the lens's focal length (the setup's diameter is not this shot's).
    """
    range_m = math.sqrt(
        (geometry.ball_lateral_offset_m - geometry.camera_lateral_offset_m) ** 2
        + geometry.camera_ball_forward_m**2
        + (geometry.ball_height_m - geometry.camera_height_m) ** 2
    )
    if ball is None and context.setup_ball:
        focal = geometry.setup_focal_px or context.lens_focal_px
        if focal:
            diameter = float(focal) * geometry.ball_diameter_m / range_m
            ball = ReferenceBall(
                x=float(context.setup_ball["x"]),
                y=float(context.setup_ball["y"]),
                diameter_px=diameter,
                area_px=int(round(math.pi * diameter * diameter / 4.0)),
            )
    pitch_deg, focal_px = 0.0, float(context.lens_focal_px or geometry.image_width_px)
    if ball is not None:
        try:
            focal_px, pitch_rad, _radar, _check = _camera_model(ball, geometry)
            pitch_deg = math.degrees(pitch_rad)
        except ValueError:
            ball = None
    camera = HeadTrackCamera(
        focal_px=float(focal_px),
        pitch_deg=pitch_deg,
        image_width_px=geometry.image_width_px,
        image_height_px=geometry.image_height_px,
        roll_correction_deg=geometry.roll_correction_deg,
        horizontal_pixel_sign=geometry.horizontal_pixel_sign,
        yaw_sigma_deg=context.yaw_sigma_deg,
    )
    return camera, (None if ball is None else (float(ball.x), float(ball.y))), range_m


def _adaptive_thresholds(background: np.ndarray) -> tuple[float, float, float, float]:
    """(scene_p995, ball_threshold, bright_now, dark_bg) for one capture."""
    scene_p995 = float(np.percentile(background, 99.5))
    top = float(np.percentile(background, 99.95))
    ball_threshold = max(BALL_THRESHOLD_FLOOR, BALL_THRESHOLD_SCALE * top)
    bright_now = max(BRIGHT_NOW_FLOOR, BRIGHT_NOW_SCALE * top)
    dark_bg = bright_now - DARK_BG_MARGIN
    return scene_p995, ball_threshold, bright_now, dark_bg


def _ball_presence(frames: np.ndarray, ball) -> np.ndarray:
    """Per frame, whether the teed ball's core still looks as it did at rest."""
    radius = max(3, int(round(ball.diameter_px * BALL_PATCH_RADIUS_FRAC)))
    yy, xx = np.mgrid[0 : frames.shape[1], 0 : frames.shape[2]]
    distance_sq = (xx - ball.x) ** 2 + (yy - ball.y) ** 2
    disk = distance_sq <= radius * radius
    inner, outer = (fraction * ball.diameter_px for fraction in BALL_SURROUND_RADII_FRAC)
    surround = (distance_sq >= inner * inner) & (distance_sq <= outer * outer)
    background = np.median(frames[:15], axis=0)
    reference = float(background[disk].mean())
    contrast = (
        float(np.mean(np.abs(background[disk] - np.median(background[surround]))))
        if surround.any()
        else math.inf
    )
    if BALL_PRESENT_CONTRAST_FRACTION * contrast >= BALL_PRESENT_DELTA:
        means = np.array([float(frame[disk].mean()) for frame in frames])
        return np.abs(means - reference) < BALL_PRESENT_DELTA
    return _dim_ball_presence(frames, disk, surround, ball.diameter_px)


def _dim_ball_presence(
    frames: np.ndarray, disk: np.ndarray, surround: np.ndarray, diameter_px: float
) -> np.ndarray:
    """Presence of a ball whose contrast is below the fixed threshold.

    Uses the mean absolute change from rest: a dim ball's lit cap and shaded body
    can cancel in a plain mean.
    """
    from scipy import ndimage  # pylint: disable=import-outside-toplevel

    sigma = max(0.5, BALL_DENOISE_SIGMA_FRAC * diameter_px)
    margin = int(math.ceil(3 * sigma))
    rows, cols = np.nonzero(disk | surround)
    top, bottom = max(0, rows.min() - margin), min(frames.shape[1], rows.max() + margin + 1)
    left, right = max(0, cols.min() - margin), min(frames.shape[2], cols.max() + margin + 1)
    smooth = ndimage.gaussian_filter(
        frames[:, top:bottom, left:right].astype(np.float32), sigma=(0, sigma, sigma)
    )
    core = disk[top:bottom, left:right]
    ring = surround[top:bottom, left:right]
    rest = np.median(smooth[:15], axis=0)
    contrast = float(np.mean(np.abs(rest[core] - np.median(rest[ring]))))
    change = np.abs(smooth[:, core] - rest[core]).mean(axis=1)
    baseline = float(np.median(change[:15]))
    noise = 1.4826 * float(np.median(np.abs(change[:15] - baseline)))
    floor = BALL_PRESENT_NOISE_SIGMAS * noise
    if BALL_PRESENT_CONTRAST_FRACTION * contrast <= floor:
        return np.ones(len(frames), dtype=bool)
    threshold = min(BALL_PRESENT_DELTA, BALL_PRESENT_CONTRAST_FRACTION * contrast)
    return (change - baseline) < threshold


def _detect_impact_index(
    frames: np.ndarray,
    ball,
    *,
    trigger_index: int | None = None,
) -> int | None:
    """Last frame the teed ball is at rest before it leaves for good.

    Triggered captures search only the plausible contact window, so a late
    brightness match cannot move impact to the final frame. With the rest witnesses
    (``ball_rest.ball_at_rest``) the departure is the frame after which the ball never returns
    to rest: a head passing over a ball that stays is not its departure (C12). Without
    them, the last frame the core pixels are undisturbed before two disturbed ones.
    """
    if trigger_index is not None:
        witnessed = ball_rest.ball_at_rest(frames, ball)
        if witnessed is not None:
            at_rest, rim = witnessed
            start = max(0, trigger_index - IMPACT_PRE_TRIGGER_MAX)
            end = min(len(frames) - 2, trigger_index + IMPACT_POST_TRIGGER_MAX)
            last = ball_rest.last_rest_before_departure(at_rest, start, end, rim=rim)
            if last is not None:
                return last
    present = _ball_presence(frames, ball)
    indexes = np.nonzero(present)[0]
    if len(indexes) == 0:
        return None

    if trigger_index is not None:
        search_start = max(0, trigger_index - IMPACT_PRE_TRIGGER_MAX)
        search_end = min(len(frames) - 2, trigger_index + IMPACT_POST_TRIGGER_MAX)
        indexes = indexes[(indexes >= search_start) & (indexes <= search_end)]
        if len(indexes) == 0:
            return None

    # Near the trigger the first departure is the teed ball; later ones are club blur
    # or the launched ball. Untriggered replay scans in reverse.
    candidates = indexes if trigger_index is not None else reversed(indexes)
    for idx in candidates:
        after = present[idx + 1 : idx + 3]
        if len(after) == 2 and not after.any():
            return int(idx)
    if trigger_index is not None:
        return None
    return int(indexes[-1])


@dataclass(frozen=True)
class CameraContact:
    """When the camera saw the teed ball leave, found from the ball, not the trigger."""

    impact_frame: int
    contact_ns: float
    timestamp_source: str
    contact_vs_trigger_frame_ms: float | None = None
    source: str = "frame_midpoint"
    sigma_ms: float | None = None


def frame_clock(
    host_timestamp_ns: np.ndarray, sensor_timestamp_ns: np.ndarray | None = None
) -> tuple[np.ndarray, str]:
    """Pick the per-frame clock: sensor timestamps when usable, else host arrival."""
    host = np.asarray(host_timestamp_ns, dtype=np.int64)
    if sensor_timestamp_ns is not None:
        sensor = np.asarray(sensor_timestamp_ns)
        if (
            sensor.shape == host.shape
            and sensor.dtype.kind in "iu"
            and (len(sensor) < 2 or bool(np.all(np.diff(sensor.astype(np.int64)) > 0)))
        ):
            return sensor.astype(np.int64), "sensor_timestamp_ns"
    return host, "host_timestamp_ns"


def measured_contact_time(
    record: Mapping | None,
    timestamps_ns: np.ndarray,
    timestamp_source: str,
    trigger_index: int | None,
) -> "CameraContact | str | None":
    """The ball-defined contact instant (``ball_launch_fallback`` contact record) on this
    stage's clock, or why it is not used (a string), or None without one.

    The record is on the exposure-centre clock; this stage's frame times are exposure
    starts, so the instant moves back by the exposure's half. It must fall inside its own
    frame bracket on this clock."""
    if not isinstance(record, Mapping) or record.get("status") != "measured":
        return None
    if timestamp_source != "sensor_timestamp_ns" or record.get("clock") != "sensor_timestamp_ns":
        return "it is on another clock"
    try:
        rest = int(record["last_rest_frame"])
        instant = float(record["sensor_ns"]) - float(record.get("exposure_centre_offset_ns") or 0)
        sigma = record.get("sigma_ms")
    except (KeyError, TypeError, ValueError):
        return "the record is incomplete"
    stamps = np.asarray(timestamps_ns, dtype=np.int64)
    if not 0 <= rest < len(stamps) - 1 or not math.isfinite(instant):
        return "its frame bracket is outside the clip"
    if not int(stamps[rest]) <= instant <= int(stamps[rest + 1]):
        return f"the instant lies outside its own bracket f{rest}-f{rest + 1}"
    return CameraContact(
        impact_frame=rest,
        contact_ns=instant,
        timestamp_source=timestamp_source,
        contact_vs_trigger_frame_ms=(
            round((instant - int(stamps[trigger_index])) / 1e6, 3)
            if trigger_index is not None and 0 <= trigger_index < len(stamps)
            else None
        ),
        source=str(record.get("source") or "ball_departure_extrapolation"),
        sigma_ms=float(sigma) if isinstance(sigma, (int, float)) else None,
    )


def camera_contact_time(
    frames: np.ndarray,
    timestamps_ns: np.ndarray,
    ball,
    *,
    trigger_index: int | None,
    timestamp_source: str = "host_timestamp_ns",
) -> CameraContact | None:
    """Return the camera's contact time from the ball-departure frame, or None."""
    timestamps = np.asarray(timestamps_ns, dtype=np.int64)
    impact_idx = _detect_impact_index(frames, ball, trigger_index=trigger_index)
    if impact_idx is None or impact_idx + 1 >= len(timestamps):
        return None
    contact_ns = (int(timestamps[impact_idx]) + int(timestamps[impact_idx + 1])) / 2.0
    return CameraContact(
        impact_frame=int(impact_idx),
        contact_ns=contact_ns,
        timestamp_source=timestamp_source,
        contact_vs_trigger_frame_ms=(
            round((contact_ns - int(timestamps[trigger_index])) / 1e6, 3)
            if trigger_index is not None and 0 <= trigger_index < len(timestamps)
            else None
        ),
    )
