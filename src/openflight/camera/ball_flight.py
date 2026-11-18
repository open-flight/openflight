"""Experimental rear-camera horizontal ball-flight reconstruction.

Camera centroids provide ball bearing. IWR6843 range is the preferred metric
depth source; apparent regulation-ball size provides a lower-confidence camera-
only fallback. OPS ball speed gates target identity. IWR horizontal remains an
independent comparison and fallback.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from openflight.camera import ball_pixels
from openflight.camera.club_delivery import camera_contact_time, frame_clock
from openflight.camera.club_motion import (
    BALL_DIAMETER_MM,
    ReferenceBall,
    background_median,
    detect_impact_frame,
    detect_impact_reference_ball,
    detect_reference_ball,
    measure_resting_ball,
)
from openflight.camera.geometry import (
    forward_distance_from_slant_range,
    intersect_radar_range_sphere,
    resting_ball_camera_model,
    unit_world_rays,
)
from openflight.camera.range_query import CameraRangeQuery
from openflight.horizontal_frame import frame_for, to_boresight_deg, to_reported_deg
from openflight.iwr6843.tracking import BallTrack, accepted_range_evidence

MPH_PER_MS = 2.23694
PARAMETER_SWEEP_SIZE = 27
MAX_IWR_FALLBACK_ABS_DEG = 20.0
# The resting-ball gate: diameter in px at 640x400 (scaled by ball_pixels for
# other modes), centre as fractions of the frame.
REFERENCE_BALL_DIAMETER_PX = ball_pixels.REFERENCE_BALL_DIAMETER_PX
# Per-frame motion limits below were tuned at 640x400, about 300 fps.
REFERENCE_FRAME_INTERVAL_S = 1.0 / 300.0
REFERENCE_BALL_X_FRACTION = (0.1, 0.9)
REFERENCE_BALL_Y_FRACTION = (0.4, 0.95)
# With a setup ball the gate follows it; the fixed fractions apply only without one.
# The box is fixed and the ball may rest anywhere in it: Harjot-outdoor-test-1's resting
# balls lay up to 3.1 of the setup ball's diameters (131 px) from where the setup saw it.
SETUP_BALL_SEARCH_DIAMETERS = 4.0
SETUP_BALL_SIZE_RATIO = (0.6, 1.6)


def reference_ball_gate(
    setup_ball: dict | None, image_width_px: int, image_height_px: int
) -> dict[str, Any]:
    """Where and at what size the resting ball is accepted, and which rule says so."""
    if setup_ball:
        x, y, diameter = (float(setup_ball[key]) for key in ("x", "y", "diameter_px"))
        reach = SETUP_BALL_SEARCH_DIAMETERS * diameter
        return {
            "source": "setup_ball",
            "setup_ball": {"x": x, "y": y, "diameter_px": diameter},
            "region_px": [
                max(0.0, x - reach),
                max(0.0, y - reach),
                min(float(image_width_px), x + reach),
                min(float(image_height_px), y + reach),
            ],
            "diameter_px": [
                diameter * SETUP_BALL_SIZE_RATIO[0],
                diameter * SETUP_BALL_SIZE_RATIO[1],
            ],
        }
    scale = ball_pixels.pixel_scale(image_width_px)
    left, right = (image_width_px * f for f in REFERENCE_BALL_X_FRACTION)
    top, bottom = (image_height_px * f for f in REFERENCE_BALL_Y_FRACTION)
    return {
        "source": "fixed_fractions",
        "setup_ball": None,
        "region_px": [left, top, right, bottom],
        "diameter_px": list(ball_pixels.ball_diameter_bounds_px(scale)),
    }


def gate_admits(gate: dict[str, Any], candidate) -> bool:
    """Whether a resting-ball candidate lies in the gate's region at its size."""
    left, top, right, bottom = gate["region_px"]
    smallest, largest = gate["diameter_px"]
    return (
        smallest <= candidate.diameter_px <= largest
        and left <= candidate.x <= right
        and top <= candidate.y <= bottom
    )


# pylint: disable=no-member


@dataclass(frozen=True)
class BallCandidate:
    """One ball-like connected component in a camera frame."""

    x: float
    y: float
    area: int
    width: int
    height: int
    fill: float
    circularity: float
    mean_intensity: float


@dataclass(frozen=True)
class CameraBallGeometry:
    """Measured geometry shared by the rear camera and IWR6843."""

    camera_height_m: float
    radar_height_m: float
    tee_range_m: float
    ball_height_m: float
    # Camera optical-center position relative to radar center. Positive is
    # target-right when viewed from behind the sensors looking downrange.
    camera_lateral_offset_m: float = 0.0
    # -(target yaw), + when the boresight points right of the target line; added
    # once to every reported horizontal angle. None: no target line set.
    horizontal_offset_deg: float | None = None
    # Convert saved-image horizontal pixels back to physical target direction.
    # Mirrored operator previews use -1; unmirrored captures use +1.
    horizontal_pixel_sign: float = 1.0
    roll_correction_deg: float = 0.0
    ball_diameter_m: float = BALL_DIAMETER_MM / 1000.0
    image_width_px: int = 640
    image_height_px: int = 400
    camera_forward_offset_m: float = 0.0
    calibrated_model: Any = None
    # Resting ball's side offset from the radar axis, + target-right; 0 = dead ahead.
    ball_lateral_offset_m: float = 0.0
    # Calibrated camera pitch and focal length; None: the resting ball sets both.
    setup_pitch_deg: float | None = None
    setup_focal_px: float | None = None

    @property
    def ball_forward_m(self) -> float:
        """Forward radar-to-ball distance derived from tee slant range."""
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
class CameraBallEstimate:
    """Consensus result from the camera/IWR/OPS ball-flight estimator."""

    status: str
    confidence_tier: str = "withheld"
    horizontal_deg: float | None = None
    vertical_deg: float | None = None
    support: int = 0
    support_pct: float = 0.0
    parameter_mad_deg: float | None = None
    window_mad_deg: float | None = None
    speed_mph: float | None = None
    speed_error_mph: float | None = None
    n_points: int = 0
    first_frame: int | None = None
    last_frame: int | None = None
    depth_source: str | None = None
    range_query_diagnostics: dict = field(default_factory=dict)
    reference_ball_diagnostics: dict[str, Any] | None = None
    # The IWR ball track's own status; a rejected track is never camera depth.
    range_evidence_status: str | None = None
    timing_anchor: str | None = None
    contact_frame: int | None = None
    timestamp_source: str | None = None
    median_residual_px: float | None = None
    median_horizontal_residual_px: float | None = None
    median_vertical_residual_px: float | None = None
    calibration_span_deg: float | None = None
    jackknife_mad_deg: float | None = None
    profile_span_deg: float | None = None
    impact_delay_ms: float | None = None
    # unit_boresight or target_line; set with horizontal_deg
    horizontal_frame: str | None = None
    camera_model: dict[str, Any] | None = None


@dataclass(frozen=True)
class HorizontalFusionDecision:
    """Selected horizontal result plus independent sensor provenance."""

    selected_deg: float | None
    source: str | None
    confidence: float | None
    status: str
    iwr_horizontal_deg: float | None
    camera_horizontal_deg: float | None
    camera_iwr_delta_deg: float | None


@dataclass(frozen=True)
class _PathEstimate:
    horizontal_deg: float
    vertical_deg: float
    speed_mph: float
    speed_error_mph: float
    fit_median_m: float
    step_speed_mad_mph: float
    window_mad_deg: float
    n_points: int
    first_frame: int
    last_frame: int


@dataclass(frozen=True)
class _HorizontalFit:
    horizontal_deg: float
    median_residual_px: float
    median_horizontal_residual_px: float
    median_vertical_residual_px: float
    profile_span_deg: float
    impact_delay_ms: float


# The located tee's range against time (C9a): resting range + OPS speed x time since the
# camera's own contact frame, in the radar's slant range like an IWR walk.
LOCATED_TEE_DEPTH = "located_tee_plus_ops_speed"
_LOCATED_TEE_RES_M = 0.01


@dataclass(frozen=True)
class LocatedTeeRangeEvidence:
    """Range evidence shaped like an IWR walk's (``track.range_at``, ``impact_t_s``,
    ``geometry.range_res_m``), built from the camera's located tee and the OPS speed."""

    track: BallTrack
    geometry: Any
    impact_t_s: float = 0.0
    status: str = "accepted_located_tee"


def located_tee_range_evidence(
    range_m: float, ops_ball_speed_mph: float
) -> LocatedTeeRangeEvidence:
    """The ball's radar range against time from contact: the located tee, then the OPS
    ball speed (the OPS's radial speed sits beside the radar's line of sight)."""
    from types import SimpleNamespace  # noqa: PLC0415

    speed = float(ops_ball_speed_mph) / MPH_PER_MS
    track = BallTrack(
        speed_ms=speed,
        slope_bins=speed / _LOCATED_TEE_RES_M,
        intercept_bins=float(range_m) / _LOCATED_TEE_RES_M,
        rms_bins=0.0,
        n_inliers=0,
        t_first=0.0,
        t_last=0.0,
        low_confidence=False,
    )
    return LocatedTeeRangeEvidence(track, SimpleNamespace(range_res_m=_LOCATED_TEE_RES_M))


# The path's appearance gate: a ball in flight looks like the same ball at rest, so the
# gate is the resting ball's own lit cap at the candidates' brightness threshold. A
# saturated round ball (mean 255, shape 0) keeps the original 195 / 0.55: the intensity
# floor keeps its 195/255 share of the rest's mean, the shape allowance its 0.55 over it.
ORIGINAL_MIN_INTENSITY = 195.0
SATURATED_INTENSITY = 255.0
SHAPE_MARGIN = 0.55
MIN_REST_CAP_PIXELS = 4


def appearance_gate(*, rest_intensity: float, rest_shape: float) -> dict[str, float]:
    """The flight path's intensity floor and shape ceiling from the resting ball's lit cap
    (its mean brightness and |log(width/height)| above the same threshold)."""
    return {
        "min_intensity": min(
            ORIGINAL_MIN_INTENSITY,
            ORIGINAL_MIN_INTENSITY / SATURATED_INTENSITY * float(rest_intensity),
        ),
        "max_shape": float(rest_shape) + SHAPE_MARGIN,
    }


def _rest_cap(background: np.ndarray, anchor: ReferenceBall, bright: int) -> tuple[float, float]:
    """(mean, |log(w/h)|) of the resting ball's pixels above ``bright`` in the still scene;
    a ball with no cap above it reads as saturated and round (the original gate)."""
    yy, xx = np.ogrid[: background.shape[0], : background.shape[1]]
    disk = (xx - anchor.x) ** 2 + (yy - anchor.y) ** 2 <= (anchor.diameter_px / 2.0) ** 2
    cap = disk & (background > bright)
    if int(cap.sum()) < MIN_REST_CAP_PIXELS:
        return SATURATED_INTENSITY, 0.0
    rows, cols = np.nonzero(cap)
    width, height = int(np.ptp(cols)) + 1, int(np.ptp(rows)) + 1
    return float(background[cap].mean()), abs(math.log(width / height))


def _camera_model(
    anchor: ReferenceBall,
    geometry: CameraBallGeometry,
) -> tuple[float, float, np.ndarray]:
    """Focal scale and pose: the unit's calibration, else the resting ball."""
    return _checked_camera_model(anchor, geometry)[0]


def _checked_camera_model(
    anchor: ReferenceBall,
    geometry: CameraBallGeometry,
) -> tuple[tuple[float, float, np.ndarray], dict | None]:
    """The model and its provenance: calibrated tilt sets pitch and focal length,
    else the resting ball does, labelled uncalibrated."""
    if geometry.calibrated_model is not None:
        return (1.0, 0.0, np.zeros(3)), None
    ball_position = geometry.ball_position_lfu
    focal_px, pitch_rad, radar_from_camera, record = resting_ball_camera_model(
        setup_pitch_deg=geometry.setup_pitch_deg,
        setup_focal_px=geometry.setup_focal_px,
        ball_x_px=anchor.x,
        ball_y_px=anchor.y,
        ball_diameter_px=anchor.diameter_px,
        ball_diameter_m=geometry.ball_diameter_m,
        image_width_px=geometry.image_width_px,
        image_height_px=geometry.image_height_px,
        horizontal_pixel_sign=geometry.horizontal_pixel_sign,
        roll_correction_deg=geometry.roll_correction_deg,
        camera_origin_lfu=geometry.camera_origin,
        radar_origin_lfu=np.array([0.0, 0.0, geometry.radar_height_m]),
        ball_position_lfu=ball_position,
    )
    return (focal_px, pitch_rad, radar_from_camera), record


def _project(
    candidate: BallCandidate,
    radar_range_m: float,
    *,
    model: tuple[float, float, np.ndarray],
    geometry: CameraBallGeometry,
) -> np.ndarray | None:
    try:
        if geometry.calibrated_model is not None:
            return geometry.calibrated_model.reconstruct(
                np.array([candidate.x, candidate.y]), radar_range_m
            )
        ray = _camera_ray(candidate, model=model, geometry=geometry)
        return intersect_radar_range_sphere(
            ray,
            radar_range_m,
            camera_origin_lfu=geometry.camera_origin,
            radar_origin_lfu=np.array([0.0, 0.0, geometry.radar_height_m]),
        )
    except ValueError:
        return None


def _camera_ray(
    candidate: BallCandidate,
    *,
    model: tuple[float, float, np.ndarray],
    geometry: CameraBallGeometry,
) -> np.ndarray:
    """Return the unit camera ray through a detected ball centroid."""
    if geometry.calibrated_model is not None:
        return geometry.calibrated_model.rays(np.array([candidate.x, candidate.y]))
    focal_px, pitch, _radar_from_camera = model
    return unit_world_rays(
        np.array([candidate.x, candidate.y]),
        focal_px=focal_px,
        pitch_rad=pitch,
        image_width_px=geometry.image_width_px,
        image_height_px=geometry.image_height_px,
        horizontal_pixel_sign=geometry.horizontal_pixel_sign,
        roll_correction_deg=geometry.roll_correction_deg,
    )


def _candidates(
    frame: np.ndarray,
    background: np.ndarray,
    anchor: ReferenceBall,
    *,
    bright_threshold: int,
    difference_threshold: int,
    min_area: int,
    scale: float = 1.0,
) -> list[BallCandidate]:
    try:
        import cv2  # noqa: PLC0415  pylint: disable=import-outside-toplevel
    except ImportError as exc:  # pragma: no cover - optional hardware dependency
        raise RuntimeError("camera ball flight requires OpenCV") from exc

    difference = cv2.subtract(frame, background)
    mask = ((frame > bright_threshold) & (difference > difference_threshold)).astype(np.uint8)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    found: list[BallCandidate] = []
    for label in range(1, count):
        _, _, width, height, area = stats[label]
        x, y = centroids[label]
        aspect = width / max(height, 1)
        fill = area / max(width * height, 1)
        if not (
            min_area * scale * scale <= area <= 400 * scale * scale
            and 0.35 <= aspect <= 2.8
            and fill >= 0.18
            and abs(x - anchor.x) < 160 * scale
            and 10 < y < anchor.y + 15 * scale
        ):
            continue
        left = int(stats[label][cv2.CC_STAT_LEFT])
        top = int(stats[label][cv2.CC_STAT_TOP])
        roi = (labels[top : top + height, left : left + width] == label).astype(np.uint8)
        contours, _ = cv2.findContours(roi, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        perimeter = sum(cv2.arcLength(contour, True) for contour in contours)
        circularity = 4.0 * math.pi * area / perimeter**2 if perimeter > 0.0 else 0.0
        pixels = frame[top : top + height, left : left + width][roi > 0]
        found.append(
            BallCandidate(
                x=float(x),
                y=float(y),
                area=int(area),
                width=int(width),
                height=int(height),
                fill=float(fill),
                circularity=float(circularity),
                mean_intensity=float(np.mean(pixels)),
            )
        )
    return found


def _rough_path_score(path: list[tuple[int, BallCandidate]]) -> float:
    if len(path) < 3:
        return 20.0 * len(path)
    steps = [
        ((second.x - first.x) / (j - i), (second.y - first.y) / (j - i))
        for (i, first), (j, second) in zip(path, path[1:])
    ]
    median_x = statistics.median(step[0] for step in steps)
    median_y = statistics.median(step[1] for step in steps)
    dispersion = statistics.median(
        math.hypot(step_x - median_x, step_y - median_y) for step_x, step_y in steps
    )
    return 20.0 * len(path) - 2.0 * dispersion


def _pixel_paths(
    nodes: list[list[BallCandidate]],
    anchor: ReferenceBall,
    *,
    scale: float = 1.0,
    motion_scale: float = 1.0,
) -> list[list[tuple[int, BallCandidate]]]:
    """Plausible launch paths; ``motion_scale`` is pixel scale x frame interval ratio."""
    all_paths: list[list[tuple[int, BallCandidate]]] = []
    frontier: list[list[tuple[int, BallCandidate]]] = []
    for frame in range(min(5, len(nodes))):
        for candidate in nodes[frame]:
            if math.hypot(candidate.x - anchor.x, candidate.y - anchor.y) <= 70.0 * scale:
                frontier.append([(frame, candidate)])
    all_paths.extend(frontier)
    for _ in range(len(nodes)):
        extended: list[list[tuple[int, BallCandidate]]] = []
        for path in frontier:
            previous_frame, previous = path[-1]
            for frame in range(previous_frame + 1, min(len(nodes), previous_frame + 3)):
                gap = frame - previous_frame
                for candidate in nodes[frame]:
                    delta_x = candidate.x - previous.x
                    delta_y = candidate.y - previous.y
                    step = gap * motion_scale
                    if abs(delta_x) <= 30.0 * step and -38.0 * step <= delta_y <= -0.5 * gap:
                        extended.append([*path, (frame, candidate)])
        if not extended:
            break
        extended.sort(key=_rough_path_score, reverse=True)
        frontier = extended[:150]
        all_paths.extend(frontier)
    viable = [path for path in all_paths if len(path) >= 4]
    viable.sort(key=_rough_path_score, reverse=True)
    return viable[:120]


def _clean_launch_path(
    path: list[tuple[int, BallCandidate]], frame_indices: list[int]
) -> list[tuple[int, BallCandidate]]:
    """Remove isolated trajectory outliers and fill only a single-frame gap."""
    points = [(frame_indices[relative], candidate) for relative, candidate in path]
    for _ in range(2):
        if len(points) < 4:
            break
        slopes = [
            (
                (second.x - first.x) / (second_frame - first_frame),
                (second.y - first.y) / (second_frame - first_frame),
            )
            for index, (first_frame, first) in enumerate(points)
            for second_frame, second in points[index + 1 :]
            if second_frame > first_frame
        ]
        velocity_x = statistics.median(value[0] for value in slopes)
        velocity_y = statistics.median(value[1] for value in slopes)
        intercept_x = statistics.median(
            candidate.x - velocity_x * frame for frame, candidate in points
        )
        intercept_y = statistics.median(
            candidate.y - velocity_y * frame for frame, candidate in points
        )
        residuals = [
            math.hypot(
                candidate.x - (intercept_x + velocity_x * frame),
                candidate.y - (intercept_y + velocity_y * frame),
            )
            for frame, candidate in points
        ]
        kept = [point for point, residual in zip(points, residuals) if residual <= 6.0]
        if len(kept) == len(points) or len(kept) < 4:
            break
        points = kept
    filled = dict(points)
    for (first_frame, first), (second_frame, second) in zip(points, points[1:]):
        if second_frame - first_frame == 2:
            filled[first_frame + 1] = BallCandidate(
                x=(first.x + second.x) / 2.0,
                y=(first.y + second.y) / 2.0,
                area=round((first.area + second.area) / 2.0),
                width=round((first.width + second.width) / 2.0),
                height=round((first.height + second.height) / 2.0),
                fill=(first.fill + second.fill) / 2.0,
                circularity=(first.circularity + second.circularity) / 2.0,
                mean_intensity=(first.mean_intensity + second.mean_intensity) / 2.0,
            )
    relative = {frame: index for index, frame in enumerate(frame_indices)}
    return [(relative[frame], candidate) for frame, candidate in sorted(filled.items())]


def _reference_candidate(candidate: ReferenceBall | None, reason: str | None) -> dict[str, Any]:
    return {
        "status": "available" if candidate is not None and reason is None else "rejected",
        "reason": reason,
        "candidate": vars(candidate).copy() if candidate is not None else None,
    }


# Two detectors on one ball (their centres agree) that measure it at different sizes:
# the one whose size is the ball's expected size, within the band two agreeing detectors
# may differ by, is taken. Harjot-outdoor-test-1 shot 14, at dusk: the impact detector's
# fixed 45 DN departure threshold kept only the lit upper half, 23.2 px, of a ball the
# scene detector measured at 40.6 px and its distance puts at 45.5 px.
EXPECTED_SIZE_RATIO = (0.75, 1.33)


def expected_reference_diameter(
    geometry, setup_ball: dict | None, *, lens_focal_px: float | None = None
) -> tuple[float | None, str | None]:
    """The resting ball's expected diameter in pixels, and what says so.

    Its distance from the lens (the tee range) with the unit's calibrated focal length,
    else the lens's; without either, the size the setup's (or this shot's) look measured.
    """
    focal, source = None, None
    if getattr(geometry, "setup_focal_px", None) is not None:
        focal, source = float(geometry.setup_focal_px), "calibrated_focal_and_tee_range"
    elif lens_focal_px is not None and math.isfinite(float(lens_focal_px)) and lens_focal_px > 0:
        focal, source = float(lens_focal_px), "lens_focal_and_tee_range"
    if focal is not None:
        distance = float(np.linalg.norm(geometry.ball_position_lfu - geometry.camera_origin))
        if distance > 0.0:
            return focal * geometry.ball_diameter_m / distance, source
    if setup_ball and setup_ball.get("diameter_px"):
        return float(setup_ball["diameter_px"]), "setup_ball"
    return None, None


def _resolve_by_size(
    scene: ReferenceBall, impact: ReferenceBall, expected_px: float | None
) -> str | None:
    """Which detector alone measured the ball at its expected size, if exactly one did."""
    if expected_px is None:
        return None
    low, high = EXPECTED_SIZE_RATIO
    sized = [
        name
        for name, candidate in (("scene", scene), ("impact", impact))
        if low <= candidate.diameter_px / expected_px <= high
    ]
    return sized[0] if len(sized) == 1 else None


# pylint: disable-next=too-many-branches
def _measured_here(
    resting_ball: tuple[float, float, float] | None, candidate: ReferenceBall
) -> ReferenceBall | None:
    """The range chain's resting-ball fit, when it sits on ``candidate``: within half a
    diameter of it. Its fit already found a lit ball there, so it is not fitted again."""
    if resting_ball is None:
        return None
    x, y, diameter = (float(value) for value in resting_ball)
    if not (diameter > 0 and math.hypot(x - candidate.x, y - candidate.y) <= 0.5 * diameter):
        return None
    return ReferenceBall(
        x=x, y=y, diameter_px=diameter, area_px=int(round(math.pi * (diameter / 2.0) ** 2))
    )


# Where the reference ball came from (``_select_reference_ball``).
BOX_RESTING_BALL_SOURCE = "resting_ball_in_box"
SCENE_DETECTOR_SOURCE = "scene_detector"


def _select_reference_ball(  # pylint: disable=too-many-locals,too-many-arguments
    frames,
    trigger_frame: int,
    geometry,
    *,
    setup_ball: dict | None = None,
    lens_focal_px: float | None = None,
    resting_ball: tuple[float, float, float] | None = None,
    box_resting_ball: dict | None = None,
):
    """Choose between scene and impact evidence, keeping both; detectors that
    disagree withhold the ball, unless they sit on one ball and only one of them
    measured it at its expected size. ``resting_ball`` (x, y, diameter px): this clip's
    resting ball as the range chain already measured it (the same lit-sphere fit).

    ``box_resting_ball`` (``swing_tilt.resting_ball_px``: the ball the setup box finds in
    the clip's own pre-impact frames, the surface solve's and swing-tilt pair's) is the
    reference ball when there is one; the scene-wide detector looks only when the box
    holds no ball. ``reference_source`` names which."""
    candidates: dict[str, ReferenceBall | None] = {"scene": None, "impact": None}
    reasons: dict[str, str | None] = {"scene": None, "impact": None}
    scale = ball_pixels.pixel_scale(geometry.image_width_px)
    expected_px, expected_source = expected_reference_diameter(
        geometry, setup_ball, lens_focal_px=lens_focal_px
    )
    gate = reference_ball_gate(setup_ball, geometry.image_width_px, geometry.image_height_px)
    if box_resting_ball:
        diameter = float(box_resting_ball["diameter_px"])
        selected = ReferenceBall(
            x=float(box_resting_ball["x_px"]),
            y=float(box_resting_ball["y_px"]),
            diameter_px=diameter,
            area_px=int(round(math.pi * (diameter / 2.0) ** 2)),
        )
        not_run = "not run: the setup box holds the resting ball"
        return selected, {
            "scene": _reference_candidate(None, not_run),
            "impact": _reference_candidate(None, not_run),
            "agreement": None,
            "distance_px": None,
            "size_ratio": None,
            "selected_source": BOX_RESTING_BALL_SOURCE,
            "reference_source": BOX_RESTING_BALL_SOURCE,
            "box_resting_ball": dict(box_resting_ball),
            "selected_candidate": vars(selected).copy(),
            "disagreement": False,
            "expected_diameter": {"diameter_px": expected_px, "source": expected_source},
            "gate": gate,
        }
    region = tuple(int(round(value)) for value in gate["region_px"]) if setup_ball else None
    # the scene detector and the resting-ball fit both read the still scene: take it once
    background = background_median(frames)
    for name, detector, kwargs in (
        (
            "scene",
            detect_reference_ball,
            {"pixel_scale": scale, "roi": region, "background": background},
        ),
        (
            "impact",
            detect_impact_reference_ball,
            {"trigger_frame_index": trigger_frame, "pixel_scale": scale, "region": region},
        ),
    ):
        try:
            candidates[name] = detector(frames, **kwargs)
        except (RuntimeError, ValueError) as error:
            reasons[name] = f"{type(error).__name__}: {error}"
    unlit = False
    if setup_ball and candidates["scene"] is not None:
        # the setup measured its ball as a lit sphere on its outline: so is this one, or
        # it is not the ball (Harjot-outdoor-test-1 shots 5 and 8: a gap in the net)
        measured = _measured_here(resting_ball, candidates["scene"]) or measure_resting_ball(
            frames, candidates["scene"], float(setup_ball["diameter_px"]), background=background
        )
        if measured is None:
            unlit = True
        else:
            candidates["scene"] = measured

    def plausible(candidate: ReferenceBall | None) -> bool:
        if candidate is None:
            return False
        basic = gate_admits(gate, candidate)
        if not basic or geometry.calibrated_model is None:
            return basic
        try:
            point = geometry.calibrated_model.reconstruct(
                np.asarray([candidate.x, candidate.y]), geometry.tee_range_m
            )
        except ValueError:
            return False
        expected = geometry.ball_position_lfu
        return float(np.linalg.norm(point - expected)) <= 0.15

    observations = dict(candidates)
    eligible = dict(candidates)
    if unlit:
        reasons["scene"] = "no lit ball where the scene detector found one"
        eligible["scene"] = None
    for name, candidate in observations.items():
        if candidate is not None and eligible[name] is not None and not plausible(candidate):
            reasons[name] = (
                "candidate is not where or the size the setup ball was"
                if setup_ball
                else "candidate failed size or hitting-zone geometry"
            )
            eligible[name] = None
    scene, impact = eligible["scene"], eligible["impact"]
    agreement = None
    selected = None
    selected_source = None
    if scene is not None and impact is not None:
        distance = math.hypot(scene.x - impact.x, scene.y - impact.y)
        size_ratio = impact.diameter_px / scene.diameter_px
        same_place = distance <= max(8.0, 0.75 * scene.diameter_px)
        agreement = same_place and 0.75 <= size_ratio <= 1.33
        sized = _resolve_by_size(scene, impact, expected_px) if same_place else None
        if agreement:
            selected, selected_source = impact, "detector_agreement"
        elif sized is not None:
            selected = scene if sized == "scene" else impact
            selected_source = f"{sized}_by_expected_size"
        else:
            selected_source = "detector_disagreement"
    elif scene is not None or impact is not None:
        selected = scene or impact
        selected_source = "scene_only" if scene is not None else "impact_only"
    diagnostics = {
        "scene": _reference_candidate(observations["scene"], reasons["scene"]),
        "impact": _reference_candidate(observations["impact"], reasons["impact"]),
        "agreement": agreement,
        "distance_px": distance if scene is not None and impact is not None else None,
        "size_ratio": size_ratio if scene is not None and impact is not None else None,
        "selected_source": selected_source,
        "reference_source": SCENE_DETECTOR_SOURCE,
        "selected_candidate": vars(selected).copy() if selected is not None else None,
        "disagreement": agreement is False,
        "expected_diameter": {"diameter_px": expected_px, "source": expected_source},
        "gate": gate,
    }
    return selected, diagnostics


def _track_launch_ball(
    frames: np.ndarray,
    *,
    trigger_frame: int,
    reference_ball: ReferenceBall,
) -> dict[int, BallCandidate]:
    background = np.median(frames[: min(20, len(frames))], axis=0).astype(np.uint8)
    frame_indices = list(range(trigger_frame, min(len(frames), trigger_frame + 15)))
    nodes = [
        _candidates(
            frames[frame],
            background,
            reference_ball,
            bright_threshold=130,
            difference_threshold=18,
            min_area=10,
        )
        for frame in frame_indices
    ]
    options = []
    for path in _pixel_paths(nodes, reference_ball):
        cleaned = {
            frame_indices[relative]: candidate
            for relative, candidate in _clean_launch_path(path, frame_indices)
        }
        if len(cleaned) < 4:
            continue
        ordered = sorted(cleaned.items())
        if ordered[0][1].y - ordered[-1][1].y < 20.0:
            continue
        options.append((_rough_path_score(path), cleaned))
    return max(options, key=lambda item: item[0])[1] if options else {}


def _project_world_points(
    points: np.ndarray,
    *,
    model: tuple[float, float, np.ndarray],
    geometry: CameraBallGeometry,
) -> np.ndarray:
    focal_px, pitch, _radar_from_camera = model
    vectors = points - geometry.camera_origin
    camera_forward = math.cos(pitch) * vectors[..., 1] + math.sin(pitch) * vectors[..., 2]
    camera_vertical = -math.sin(pitch) * vectors[..., 1] + math.cos(pitch) * vectors[..., 2]
    horizontal = vectors[..., 0] / camera_forward
    vertical = camera_vertical / camera_forward
    roll = math.radians(geometry.roll_correction_deg)
    raw_horizontal = math.cos(roll) * horizontal - math.sin(roll) * vertical
    raw_vertical = math.sin(roll) * horizontal + math.cos(roll) * vertical
    return np.stack(
        (
            geometry.image_width_px / 2.0
            + focal_px * raw_horizontal / geometry.horizontal_pixel_sign,
            geometry.image_height_px / 2.0 - focal_px * raw_vertical,
        ),
        axis=-1,
    )


def _fit_horizontal_launch(  # pylint: disable=too-many-arguments
    track: dict[int, BallCandidate],
    timestamps_ns: np.ndarray,
    *,
    impact_frame: int,
    reference_ball: ReferenceBall,
    geometry: CameraBallGeometry,
    speed_mph: float,
    vertical_deg: float,
) -> _HorizontalFit | None:
    ordered = sorted(track.items())
    if len(ordered) < 4:
        return None
    frames = np.asarray([frame for frame, _candidate in ordered], dtype=int)
    observed = np.asarray([[candidate.x, candidate.y] for _frame, candidate in ordered])
    elapsed = (timestamps_ns[frames].astype(np.int64) - int(timestamps_ns[impact_frame])) / 1e9
    if np.any(elapsed <= 0.0):
        return None

    model = _camera_model(reference_ball, geometry)
    tee = geometry.ball_position_lfu
    projected_tee = _project_world_points(tee[None, :], model=model, geometry=geometry)[0]
    image_alignment = np.array([reference_ball.x, reference_ball.y]) - projected_tee
    speed_ms = speed_mph / MPH_PER_MS
    vertical = math.radians(vertical_deg)
    target_angles = np.linspace(-20.0, 20.0, 801)
    camera_angles = np.radians(to_boresight_deg(target_angles, geometry.horizontal_offset_deg))
    velocities = speed_ms * np.stack(
        (
            math.cos(vertical) * np.sin(camera_angles),
            math.cos(vertical) * np.cos(camera_angles),
            np.full_like(camera_angles, math.sin(vertical)),
        ),
        axis=-1,
    )
    median_interval = float(np.median(np.diff(timestamps_ns.astype(np.int64))) / 1e9)
    max_impact_delay = min(
        0.015,
        max(0.0, float(elapsed[0]) - max(median_interval * 0.5, 0.0005)),
    )
    best: tuple[float, int, float, np.ndarray] | None = None
    profile = np.full(len(target_angles), np.inf)
    for impact_delay in np.linspace(0.0, max_impact_delay, 31):
        times = elapsed - impact_delay
        if np.any(times <= 0.0):
            continue
        positions = tee + velocities[:, None, :] * times[None, :, None]
        positions[..., 2] -= 4.903325 * times[None, :] ** 2
        projected = _project_world_points(positions, model=model, geometry=geometry)
        projected += image_alignment
        residual = projected - observed
        distance = np.sqrt(residual[..., 0] ** 2 + 0.25 * residual[..., 1] ** 2)
        losses = np.median(distance, axis=1)
        profile = np.minimum(profile, losses)
        angle_index = int(np.argmin(losses))
        candidate = (float(losses[angle_index]), angle_index, impact_delay, residual[angle_index])
        if best is None:
            best = candidate
        elif candidate[0] < best[0]:
            best = candidate
    if best is None:
        return None
    loss, angle_index, impact_delay, residual = best
    supported_angles = target_angles[profile <= loss + 0.5]
    profile_span = (
        float(supported_angles[-1] - supported_angles[0]) if len(supported_angles) else 40.0
    )
    return _HorizontalFit(
        horizontal_deg=float(target_angles[angle_index]),
        median_residual_px=float(np.median(np.linalg.norm(residual, axis=1))),
        median_horizontal_residual_px=float(np.median(np.abs(residual[:, 0]))),
        median_vertical_residual_px=float(np.median(np.abs(residual[:, 1]))),
        profile_span_deg=profile_span,
        impact_delay_ms=impact_delay * 1000.0,
    )


def _scaled_reference_ball(ball: ReferenceBall, scale: float) -> ReferenceBall:
    return ReferenceBall(
        x=ball.x,
        y=ball.y,
        diameter_px=ball.diameter_px * scale,
        area_px=max(1, round(ball.area_px * scale * scale)),
    )


# pylint: disable-next=too-many-locals,too-many-arguments,too-many-return-statements,too-many-branches
def estimate_horizontal_launch(
    frames: np.ndarray,
    timestamps_ns: np.ndarray,
    *,
    trigger_ns: int,
    geometry: CameraBallGeometry,
    ops_ball_speed_mph: float | None,
    vertical_deg: float | None,
    vertical_source: str | None,
    reference_ball: ReferenceBall | None = None,
) -> CameraBallEstimate:
    """Estimate horizontal launch using tracked centroids and measured vertical launch."""
    if geometry.calibrated_model is not None:
        return CameraBallEstimate("withheld_calibrated_horizontal_only_unsupported")
    if frames.ndim != 3 or len(frames) < 4 or len(timestamps_ns) != len(frames):
        return CameraBallEstimate("rejected_invalid_camera_frames")
    if vertical_source != "radar":
        return CameraBallEstimate("withheld_vertical_not_radar")
    if vertical_deg is None or not 18.0 <= vertical_deg <= 55.0:
        return CameraBallEstimate("withheld_vertical_out_of_bounds")
    if ops_ball_speed_mph is None or not 35.0 <= ops_ball_speed_mph <= 130.0:
        return CameraBallEstimate("withheld_ball_speed_out_of_bounds")

    timestamps = np.asarray(timestamps_ns, dtype=np.int64)
    if timestamps.shape != (len(frames),):
        return CameraBallEstimate("rejected_invalid_camera_timing")
    trigger_frame = int(np.argmin(np.abs(timestamps - trigger_ns)))
    ball = reference_ball
    if ball is None:
        try:
            ball = detect_impact_reference_ball(frames, trigger_frame_index=trigger_frame)
        except ValueError:
            return CameraBallEstimate("withheld_reference_ball_not_found")
    if not 9.0 <= ball.diameter_px <= 30.0:
        return CameraBallEstimate("withheld_reference_ball_out_of_bounds")
    impact_frame = detect_impact_frame(
        frames,
        ball,
        trigger_frame_index=trigger_frame,
    )
    if impact_frame is None:
        return CameraBallEstimate("withheld_impact_not_found")
    track = _track_launch_ball(
        frames,
        trigger_frame=trigger_frame,
        reference_ball=ball,
    )
    support = len(track)
    if support < 6:
        return CameraBallEstimate("withheld_insufficient_track", support=support, n_points=support)

    def fit(
        *,
        selected_track: dict[int, BallCandidate] | None = None,
        selected_ball: ReferenceBall | None = None,
        speed: float | None = None,
        vertical: float | None = None,
    ) -> _HorizontalFit | None:
        return _fit_horizontal_launch(
            track if selected_track is None else selected_track,
            timestamps,
            impact_frame=impact_frame,
            reference_ball=ball if selected_ball is None else selected_ball,
            geometry=geometry,
            speed_mph=ops_ball_speed_mph if speed is None else speed,
            vertical_deg=vertical_deg if vertical is None else vertical,
        )

    base = fit()
    if base is None:
        return CameraBallEstimate("withheld_fit_failed", support=support, n_points=support)
    sensitivity_fits = [
        fit(selected_ball=_scaled_reference_ball(ball, scale)) for scale in (0.925, 1.075)
    ]
    sensitivity_fits.extend(
        fit(speed=speed, vertical=vertical)
        for speed, vertical in (
            (ops_ball_speed_mph, vertical_deg - 1.5),
            (ops_ball_speed_mph, vertical_deg + 1.5),
            (ops_ball_speed_mph - 2.0, vertical_deg),
            (ops_ball_speed_mph + 2.0, vertical_deg),
        )
    )
    sensitivity_angles = [
        candidate.horizontal_deg for candidate in sensitivity_fits if candidate is not None
    ]
    calibration_span = (
        max([base.horizontal_deg, *sensitivity_angles])
        - min([base.horizontal_deg, *sensitivity_angles])
        if len(sensitivity_angles) == len(sensitivity_fits)
        else math.inf
    )
    jackknife_angles = []
    for omitted in track:
        candidate = fit(
            selected_track={frame: point for frame, point in track.items() if frame != omitted}
        )
        if candidate is not None:
            jackknife_angles.append(candidate.horizontal_deg)
    jackknife_mad = (
        float(np.median(np.abs(np.asarray(jackknife_angles) - np.median(jackknife_angles))))
        if len(jackknife_angles) == support
        else math.inf
    )
    gates = (
        (abs(base.horizontal_deg) <= 15.0, "angle_out_of_bounds"),
        (base.median_horizontal_residual_px <= 1.5, "horizontal_residual"),
        (base.median_vertical_residual_px <= 6.0, "vertical_residual"),
        (calibration_span <= 2.0, "calibration_sensitivity"),
        (jackknife_mad <= 0.5, "jackknife_instability"),
        (base.profile_span_deg <= 3.0, "weak_identifiability"),
    )
    failure = next((reason for passed, reason in gates if not passed), None)
    ordered_frames = sorted(track)
    return CameraBallEstimate(
        status=(
            "accepted_horizontal_only_experimental" if failure is None else f"withheld_{failure}"
        ),
        confidence_tier="experimental" if failure is None else "withheld",
        horizontal_deg=base.horizontal_deg if failure is None else None,
        horizontal_frame=frame_for(geometry.horizontal_offset_deg) if failure is None else None,
        vertical_deg=vertical_deg,
        support=support,
        support_pct=min(100.0, 100.0 * support / 15.0),
        n_points=support,
        first_frame=ordered_frames[0],
        last_frame=ordered_frames[-1],
        depth_source="ops_speed_iwr_vertical",
        median_residual_px=base.median_residual_px,
        median_horizontal_residual_px=base.median_horizontal_residual_px,
        median_vertical_residual_px=base.median_vertical_residual_px,
        calibration_span_deg=calibration_span,
        jackknife_mad_deg=jackknife_mad,
        profile_span_deg=base.profile_span_deg,
        impact_delay_ms=base.impact_delay_ms,
    )


def _robust_velocity(times: np.ndarray, positions: np.ndarray) -> tuple[np.ndarray, float]:
    slopes = []
    for first in range(len(times)):
        for second in range(first + 1, len(times)):
            delta = times[second] - times[first]
            if delta > 0.0:
                slopes.append((positions[second] - positions[first]) / delta)
    velocity = np.median(slopes, axis=0)
    intercept = np.median(positions - times[:, None] * velocity, axis=0)
    residual = np.linalg.norm(positions - (intercept + times[:, None] * velocity), axis=1)
    return velocity, float(np.median(residual))


def _horizontal(velocity: np.ndarray) -> float:
    """Return motion direction relative to the camera optical target line."""
    angle = math.atan2(float(velocity[0]), float(velocity[1]))
    return (math.degrees(angle) + 180.0) % 360.0 - 180.0


def _apply_horizontal_offset(angle_deg: float, offset_deg: float) -> float:
    """Report an angle from the boresight with the one horizontal offset."""
    return float(to_reported_deg(angle_deg, offset_deg))


def _path_estimate(
    *,
    path: list[tuple[int, BallCandidate]],
    frame_indices: list[int],
    timestamps_ns: np.ndarray,
    contact_ns: float,
    range_evidence,
    ops_ball_speed_mph: float,
    iwr_vertical_deg: float | None,
    model: tuple[float, float, np.ndarray],
    geometry: CameraBallGeometry,
    thresholds: tuple[int, int, int],  # retained for replay/debug provenance
    appearance: dict[str, float] | None = None,
    range_query: CameraRangeQuery | None = None,
) -> tuple[float, _PathEstimate] | None:
    del thresholds
    _focal_px, _pitch, _radar_from_camera = model
    times: list[float] = []
    positions: list[np.ndarray] = []
    actual_frames: list[int] = []
    used_candidates: list[BallCandidate] = []
    checked_range = range_query or CameraRangeQuery(range_evidence)
    for relative_frame, candidate in path:
        frame = frame_indices[relative_frame]
        # Radar time is the IWR's impact plus time since the camera saw contact.
        relative_time = (int(timestamps_ns[frame]) - contact_ns) / 1e9
        radar_range = checked_range.relative(relative_time)
        if radar_range is None:
            continue
        position = _project(candidate, radar_range, model=model, geometry=geometry)
        if position is not None:
            times.append(relative_time)
            positions.append(position)
            actual_frames.append(frame)
            used_candidates.append(candidate)
    if len(positions) < 4:
        return None

    times_array = np.asarray(times)
    positions_array = np.stack(positions)
    velocity, fit_median = _robust_velocity(times_array, positions_array)
    # the aim, once, calibrated or not: positions stay in the unit's frame and every
    # horizontal angle is turned where it is reported (owner's decision 16D)
    horizontal = _apply_horizontal_offset(_horizontal(velocity), geometry.horizontal_offset_deg)
    vertical = math.degrees(
        math.atan2(float(velocity[2]), math.hypot(float(velocity[0]), float(velocity[1])))
    )
    speed = float(np.linalg.norm(velocity) * MPH_PER_MS)
    step_velocity = np.diff(positions_array, axis=0) / np.diff(times_array)[:, None]
    step_speeds = np.linalg.norm(step_velocity, axis=1) * MPH_PER_MS
    step_speed_mad = float(np.median(np.abs(step_speeds - np.median(step_speeds))))
    step_angles = np.asarray(
        [
            _apply_horizontal_offset(_horizontal(step), geometry.horizontal_offset_deg)
            for step in step_velocity
        ]
    )
    window_mad = float(np.median(np.abs(step_angles - horizontal)))
    shape = np.asarray(
        [abs(math.log(candidate.width / max(candidate.height, 1))) for candidate in used_candidates]
    )
    shape_median = float(np.median(shape))
    fill_median = float(np.median([candidate.fill for candidate in used_candidates]))
    circularity_median = float(np.median([candidate.circularity for candidate in used_candidates]))
    intensity_median = float(np.median([candidate.mean_intensity for candidate in used_candidates]))
    camera_origin = (
        geometry.calibrated_model.camera_origin_lfu
        if geometry.calibrated_model is not None
        else geometry.camera_origin
    )
    camera_ranges = np.linalg.norm(positions_array - camera_origin, axis=1)
    if geometry.calibrated_model is None:
        expected_diameter = model[0] * geometry.ball_diameter_m / camera_ranges
        measured_diameter = np.asarray(
            [math.sqrt(4.0 * candidate.area / math.pi) for candidate in used_candidates]
        )
        size_ratio = measured_diameter / expected_diameter
        size_ratio_median = float(np.median(size_ratio))
        size_ratio_mad = float(np.median(np.abs(size_ratio - size_ratio_median)))
    else:
        size_ratio_median = 1.0
        size_ratio_mad = 0.0
    gate = appearance or appearance_gate(rest_intensity=SATURATED_INTENSITY, rest_shape=0.0)
    if not (
        -30.0 <= horizontal <= 30.0
        and -5.0 <= vertical <= 55.0
        and 0.5 * ops_ball_speed_mph <= speed <= 1.5 * ops_ball_speed_mph
        and shape_median <= gate["max_shape"]
        and fill_median >= 0.5
        and circularity_median >= 0.5
        and intensity_median >= gate["min_intensity"]
        and 0.45 <= size_ratio_median <= 2.5
        and size_ratio_mad <= 0.75
    ):
        return None

    vertical_prior = abs(vertical - iwr_vertical_deg) if iwr_vertical_deg is not None else 0.0
    score = (
        10.0 * len(positions_array)
        - 400.0 * fit_median
        - 0.45 * abs(speed - ops_ball_speed_mph)
        - 0.35 * step_speed_mad
        - 0.5 * vertical_prior
        - 6.0 * window_mad
        - 8.0 * shape_median
        + 6.0 * fill_median
        + 4.0 * circularity_median
        - 4.0 * size_ratio_mad
        - 2.0 * (actual_frames[0] - frame_indices[0])
    )
    return score, _PathEstimate(
        horizontal_deg=horizontal,
        vertical_deg=vertical,
        speed_mph=speed,
        speed_error_mph=speed - ops_ball_speed_mph,
        fit_median_m=fit_median,
        step_speed_mad_mph=step_speed_mad,
        window_mad_deg=window_mad,
        n_points=len(positions_array),
        first_frame=actual_frames[0],
        last_frame=actual_frames[-1],
    )


def _confidence_tier(support: int, parameter_mad: float, window_mad: float) -> str:
    """Map detector consensus and local trajectory coherence to a confidence tier."""
    stable_consensus = parameter_mad <= 1.0
    if support >= 9 and stable_consensus and window_mad <= 0.5:
        return "high"
    if support >= 2 and stable_consensus and window_mad <= 1.5:
        return "experimental"
    return "withheld"


# pylint: disable-next=too-many-arguments,too-many-return-statements,too-many-branches
def estimate_camera_ball_flight(
    frames: np.ndarray,
    timestamps_ns: np.ndarray,
    *,
    trigger_ns: int,
    range_evidence,
    geometry: CameraBallGeometry,
    ops_ball_speed_mph: float,
    iwr_vertical_deg: float | None = None,
    sensor_timestamps_ns: np.ndarray | None = None,
    trigger_frame_index: int | None = None,
    setup_ball: dict | None = None,
    lens_focal_px: float | None = None,
    resting_ball: tuple[float, float, float] | None = None,
    box_resting_ball: dict | None = None,
    located_tee: dict | None = None,
) -> CameraBallEstimate:
    """Estimate horizontal flight with a frozen detector-consensus sweep.

    ``trigger_frame_index``: last frame exposed by the trigger, else nearest ``trigger_ns``.
    ``lens_focal_px`` (the lens's focal length) sizes the resting ball from its distance.
    ``resting_ball`` (x, y, diameter px): the range chain's fit of this clip's resting ball.
    ``box_resting_ball``: the ball the setup box found in this clip (``_select_reference_ball``).
    ``located_tee`` (``range_m``): the camera's located tee; without an accepted IWR walk
    it and the OPS speed give the ball's range against time (``located_tee_range_evidence``).
    """
    range_evidence_status = (
        getattr(range_evidence, "status", "accepted") if range_evidence is not None else None
    )
    range_evidence = accepted_range_evidence(range_evidence)
    depth_source = (
        LOCATED_TEE_DEPTH if isinstance(range_evidence, LocatedTeeRangeEvidence) else "iwr_range"
    )
    if (
        range_evidence is None
        and isinstance(located_tee, dict)
        and isinstance(located_tee.get("range_m"), (int, float))
        and ops_ball_speed_mph
    ):
        range_evidence = located_tee_range_evidence(located_tee["range_m"], ops_ball_speed_mph)
        depth_source = LOCATED_TEE_DEPTH
    if frames.ndim != 3 or len(frames) < 4 or len(timestamps_ns) != len(frames):
        return CameraBallEstimate("rejected_invalid_camera_frames")
    if geometry.calibrated_model is not None and range_evidence is None:
        return CameraBallEstimate("rejected_calibrated_requires_iwr_range")
    trigger_frame = (
        int(trigger_frame_index)
        if trigger_frame_index is not None and 0 <= trigger_frame_index < len(frames)
        else int(np.argmin(np.abs(timestamps_ns.astype(np.int64) - trigger_ns)))
    )
    anchor, reference_diagnostics = _select_reference_ball(
        frames,
        trigger_frame,
        geometry,
        setup_ball=setup_ball,
        lens_focal_px=lens_focal_px,
        resting_ball=resting_ball,
        box_resting_ball=box_resting_ball,
    )
    if anchor is None:
        return CameraBallEstimate(
            "rejected_reference_ball_not_found",
            reference_ball_diagnostics=reference_diagnostics,
        )
    scale = ball_pixels.pixel_scale(geometry.image_width_px)
    smallest, largest = reference_ball_gate(
        setup_ball, geometry.image_width_px, geometry.image_height_px
    )["diameter_px"]
    if not smallest <= anchor.diameter_px <= largest:
        return CameraBallEstimate(
            "rejected_implausible_reference_ball",
            reference_ball_diagnostics=reference_diagnostics,
        )

    try:
        model, camera_check = _checked_camera_model(anchor, geometry)
    except ValueError:
        return CameraBallEstimate(
            "rejected_implausible_reference_ball",
            reference_ball_diagnostics=reference_diagnostics,
        )
    clock_ns, timestamp_source = frame_clock(timestamps_ns, sensor_timestamps_ns)
    # The sound trigger fires 0.5-4 ms after contact, so the IWR range is timed
    # from the ball's departure frame.
    contact = camera_contact_time(
        frames,
        clock_ns,
        anchor,
        trigger_index=trigger_frame,
        timestamp_source=timestamp_source,
    )
    timing_anchor = "ball_departure" if contact is not None else "no_ball_departure"
    if contact is None:
        range_evidence = None
        if geometry.calibrated_model is not None:
            return CameraBallEstimate(
                "rejected_calibrated_requires_iwr_range",
                reference_ball_diagnostics=reference_diagnostics,
                range_evidence_status=range_evidence_status,
                timing_anchor=timing_anchor,
                timestamp_source=timestamp_source,
            )
    if range_evidence is None:
        return CameraBallEstimate(
            "rejected_no_iwr_range",
            reference_ball_diagnostics=reference_diagnostics,
            range_evidence_status=range_evidence_status,
            timing_anchor=timing_anchor,
            timestamp_source=timestamp_source,
        )
    range_query = CameraRangeQuery(range_evidence)
    contact_ns = contact.contact_ns
    flight_start = contact.impact_frame + 1
    frame_indices = list(range(flight_start, min(len(frames), flight_start + 15)))
    if len(frame_indices) < 4:
        return CameraBallEstimate(
            "rejected_insufficient_post_trigger_frames",
            reference_ball_diagnostics=reference_diagnostics,
        )
    background = np.median(frames[: min(20, len(frames))], axis=0).astype(np.uint8)
    intervals = np.diff(clock_ns) / 1e9
    frame_interval_s = float(np.median(intervals)) if len(intervals) else REFERENCE_FRAME_INTERVAL_S
    motion_scale = scale * max(frame_interval_s, 1e-6) / REFERENCE_FRAME_INTERVAL_S

    def collect() -> list[_PathEstimate]:
        found: list[_PathEstimate] = []
        for bright in (100, 115, 130):
            rest_intensity, rest_shape = _rest_cap(background, anchor, bright)
            appearance = appearance_gate(rest_intensity=rest_intensity, rest_shape=rest_shape)
            for difference in (12, 18, 24):
                for min_area in (5, 10, 20):
                    nodes = [
                        _candidates(
                            frames[frame],
                            background,
                            anchor,
                            bright_threshold=bright,
                            difference_threshold=difference,
                            min_area=min_area,
                            scale=scale,
                        )
                        for frame in frame_indices
                    ]
                    options = [
                        result
                        for raw_path in _pixel_paths(
                            nodes, anchor, scale=scale, motion_scale=motion_scale
                        )
                        if (
                            result := _path_estimate(
                                path=_clean_launch_path(raw_path, frame_indices),
                                frame_indices=frame_indices,
                                timestamps_ns=clock_ns,
                                contact_ns=contact_ns,
                                range_evidence=range_evidence,
                                ops_ball_speed_mph=ops_ball_speed_mph,
                                iwr_vertical_deg=iwr_vertical_deg,
                                model=model,
                                geometry=geometry,
                                thresholds=(bright, difference, min_area),
                                appearance=appearance,
                                range_query=range_query,
                            )
                        )
                        is not None
                    ]
                    if options:
                        found.append(max(options, key=lambda item: item[0])[1])
        return found

    estimates = collect()
    if not estimates:
        return CameraBallEstimate(
            "rejected_no_stable_path",
            depth_source=depth_source,
            range_evidence_status=range_evidence_status,
            timing_anchor=timing_anchor,
            timestamp_source=timestamp_source,
            contact_frame=contact.impact_frame,
            range_query_diagnostics=range_query.diagnostics,
            reference_ball_diagnostics=reference_diagnostics,
        )
    horizontal = np.asarray([estimate.horizontal_deg for estimate in estimates])
    median_horizontal = float(np.median(horizontal))
    parameter_mad = float(np.median(np.abs(horizontal - median_horizontal)))
    window_mad = float(np.median([estimate.window_mad_deg for estimate in estimates]))
    tier = _confidence_tier(len(estimates), parameter_mad, window_mad)
    if tier == "withheld":
        tier = "low"
    representative = min(estimates, key=lambda item: abs(item.horizontal_deg - median_horizontal))
    return CameraBallEstimate(
        status="low_consensus" if tier == "low" else "accepted",
        confidence_tier=tier,
        horizontal_deg=median_horizontal,
        horizontal_frame=frame_for(geometry.horizontal_offset_deg),
        vertical_deg=float(np.median([estimate.vertical_deg for estimate in estimates])),
        support=len(estimates),
        support_pct=100.0 * len(estimates) / PARAMETER_SWEEP_SIZE,
        parameter_mad_deg=parameter_mad,
        window_mad_deg=window_mad,
        speed_mph=float(np.median([estimate.speed_mph for estimate in estimates])),
        speed_error_mph=float(np.median([estimate.speed_error_mph for estimate in estimates])),
        n_points=representative.n_points,
        first_frame=representative.first_frame,
        last_frame=representative.last_frame,
        depth_source=depth_source,
        range_query_diagnostics=range_query.diagnostics,
        reference_ball_diagnostics=reference_diagnostics,
        range_evidence_status=range_evidence_status,
        timing_anchor=timing_anchor,
        contact_frame=contact.impact_frame if contact is not None else None,
        timestamp_source=timestamp_source,
        camera_model=camera_check,
    )


def _angle_delta(first_deg: float, second_deg: float) -> float:
    return (first_deg - second_deg + 180.0) % 360.0 - 180.0


def select_camera_assisted_horizontal(
    estimate: CameraBallEstimate,
    *,
    iwr_horizontal_deg: float | None,
    iwr_confidence: float | None,
) -> HorizontalFusionDecision:
    """Select accepted camera output while keeping IWR as an honest fallback."""
    camera_deg = estimate.horizontal_deg
    delta = (
        _angle_delta(camera_deg, iwr_horizontal_deg)
        if camera_deg is not None and iwr_horizontal_deg is not None
        else None
    )
    if estimate.confidence_tier == "low" and camera_deg is not None:
        # a low-consensus value never outranks a plausible radar horizontal
        if iwr_horizontal_deg is not None and abs(iwr_horizontal_deg) <= MAX_IWR_FALLBACK_ABS_DEG:
            return HorizontalFusionDecision(
                iwr_horizontal_deg,
                "radar",
                iwr_confidence,
                "camera_low_consensus_iwr_preferred",
                iwr_horizontal_deg,
                camera_deg,
                delta,
            )
        return HorizontalFusionDecision(
            camera_deg,
            "camera_low_consensus",
            0.15,
            "camera_low_consensus",
            iwr_horizontal_deg,
            camera_deg,
            delta,
        )
    if estimate.confidence_tier == "high" and camera_deg is not None:
        return HorizontalFusionDecision(
            camera_deg,
            "camera_assisted_experimental",
            0.75,
            "camera_assisted_high",
            iwr_horizontal_deg,
            camera_deg,
            delta,
        )
    if estimate.confidence_tier == "experimental" and camera_deg is not None:
        agreement = delta is not None and abs(delta) <= 3.0
        return HorizontalFusionDecision(
            camera_deg,
            "camera_assisted_experimental",
            0.45 if agreement else 0.30,
            (
                "camera_assisted_experimental_agreement"
                if agreement
                else "camera_experimental_disagreement"
                if iwr_horizontal_deg is not None
                else "camera_experimental_no_iwr"
            ),
            iwr_horizontal_deg,
            camera_deg,
            delta,
        )
    if iwr_horizontal_deg is not None and abs(iwr_horizontal_deg) > MAX_IWR_FALLBACK_ABS_DEG:
        return HorizontalFusionDecision(
            None,
            None,
            None,
            "camera_withheld_iwr_implausible",
            iwr_horizontal_deg,
            camera_deg,
            delta,
        )
    return HorizontalFusionDecision(
        iwr_horizontal_deg,
        "radar" if iwr_horizontal_deg is not None else None,
        iwr_confidence if iwr_horizontal_deg is not None else None,
        "camera_withheld_fallback_iwr",
        iwr_horizontal_deg,
        camera_deg,
        delta,
    )


__all__ = [
    "BallCandidate",
    "CameraBallEstimate",
    "CameraBallGeometry",
    "HorizontalFusionDecision",
    "estimate_camera_ball_flight",
    "estimate_horizontal_launch",
    "select_camera_assisted_horizontal",
]
