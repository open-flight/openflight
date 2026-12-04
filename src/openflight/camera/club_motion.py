"""Offline OV9281 club-motion measurements around impact.

The tracker intentionally reports image-plane motion only. Converting these
measurements to club path or attack angle requires camera-pose calibration and
an independent downrange velocity measurement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Sequence

import numpy as np
from scipy import ndimage

from openflight.camera import ball_pixels
from openflight.camera.ball_model import fit_lit_ball, propose_ball_center
from openflight.constants import BALL_DIAMETER_MM

# (x_px, y_px, diameter_px) -> boolean mask of seeds a resting ball could be
SeedFilter = Callable[[np.ndarray, np.ndarray, float], np.ndarray]

# pylint: disable=no-member
IMPACT_BALL_PATCH_RADIUS_FRAC = 0.4
IMPACT_BALL_PRESENT_DELTA = 30.0
IMPACT_PRE_TRIGGER_MAX = 8
IMPACT_POST_TRIGGER_MAX = 10


@dataclass(frozen=True)
class ReferenceBall:
    """Stationary ball location and apparent size before the swing."""

    x: float
    y: float
    diameter_px: float
    area_px: int
    # diffuse brightness over misfit; None without a lit-sphere fit
    fit_quality: float | None = None
    # what the rim circle rests on (``_fit_lit_rim``): its mode, rays, kept rim points, their
    # residual RMS and how they spread round the ball; None where no rim was fitted (C26b)
    rim_support: dict | None = None


@dataclass(frozen=True)
class ImagePoint:
    """Tracked image coordinate for one camera frame."""

    frame_index: int
    x: float
    y: float


@dataclass(frozen=True)
class ImagePlaneMotion:
    """Terminal transverse motion measured in the camera image plane."""

    horizontal_px_s: float
    vertical_px_s: float
    horizontal_m_s: float
    vertical_m_s: float
    mm_per_px: float
    interval_ms: float


# A room-lit ball rarely saturates: find it as the disk standing out most from its ring.
DISK_MIN_CONTRAST_DN = 20.0
DISK_MIN_NOISE_MULTIPLE = 6.0
DISK_MIN_MARGIN = 1.25
DISK_ZONE = (0.15, 0.40, 0.85, 0.92)  # x0, y0, x1, y1 as fractions of the frame
DISK_SEARCH_WIDTH_PX = 320  # larger frames are searched binned to this width


def _box_mean(image: np.ndarray, side: float) -> np.ndarray:
    return ndimage.uniform_filter(image, size=max(1, int(round(side))), mode="nearest")


def _disk_contrast(
    image: np.ndarray, radius: float, means: dict[int, np.ndarray] | None = None
) -> np.ndarray:
    """Inscribed square of a disk of this radius against the square ring just outside it."""

    def mean(side):
        if means is None:
            return _box_mean(image, side)
        size = max(1, int(round(side)))
        if size not in means:
            means[size] = _box_mean(image, side)
        return means[size]

    inner = mean(1.4 * radius)
    mid_side, out_side = 2.6 * radius, 4.0 * radius
    mid, out = mean(mid_side), mean(out_side)
    ring = (out * out_side**2 - mid * mid_side**2) / (out_side**2 - mid_side**2)
    return inner - ring


def _bin(image: np.ndarray, factor: int) -> np.ndarray:
    height, width = (image.shape[0] // factor) * factor, (image.shape[1] // factor) * factor
    blocks = image[:height, :width].reshape(height // factor, factor, width // factor, factor)
    return blocks.mean(axis=(1, 3))


@lru_cache(maxsize=64)
def _round_samples(shape: tuple[int, int], row: int, col: int, radius: float):
    """Bounded sampling geometry only; no scene pixels or brightness are cached."""
    yy, xx = np.indices(shape)
    distance = np.hypot(xx - col, yy - row)
    middle = distance <= 0.7 * radius
    sector = ((np.arctan2(yy - row, xx - col) + np.pi) / (2 * np.pi) * 8).astype(int) % 8
    ring = (distance >= 1.6 * radius) & (distance <= 2.3 * radius)
    sectors = []
    for index in range(8):
        mask = ring & (sector == index)
        if np.any(mask):
            mask.flags.writeable = False
            sectors.append(mask)
    middle.flags.writeable = False
    return middle, tuple(sectors)


def _brighter_all_round(
    image: np.ndarray, row: int, col: int, radius: float, margin: float
) -> bool:
    reach = int(math.ceil(2.3 * radius)) + 1
    top, left = max(0, row - reach), max(0, col - reach)
    image = image[top : row + reach + 1, left : col + reach + 1]
    middle, sectors = _round_samples(image.shape, row - top, col - left, radius)
    values = image[middle]
    if not values.size:
        return False
    level = float(values.mean()) - margin
    darker = sum(int(image[mask].mean() <= level) for mask in sectors)
    checked = len(sectors)
    return checked >= 4 and darker >= 0.75 * checked


BALL_CANDIDATES = 6
REFERENCE_SEED_FITS = 8
# Confirming a held ball fits only rivals scoring at least this share of its disk score.
CONFIRM_RIVAL_FRACTION = 0.8
CONFIRM_MAX_SEEDS = 64
CONFIRM_MAX_RIVALS = 3
# A ball's shaded underside can sit within a few DN of the carpet it rests on.
ALL_ROUND_MARGIN_NOISE = 3.0
# Noise of a median of n frames: one frame's * sqrt(pi / 2) / sqrt(n), floored at ~1 DN.
MEDIAN_NOISE_FACTOR = math.sqrt(math.pi / 2.0)
PICTURE_NOISE_FLOOR_DN = 1.0
# ~10 deg of the 2.8 mm lens's 69 deg width
LATERAL_SIGMA_FRACTION = 0.13


def _lit_ball_candidates_near_size(  # pylint: disable=too-many-arguments,too-many-locals,too-many-positional-arguments
    image: np.ndarray,
    coarse: np.ndarray,
    window: tuple[int, int, int, int],
    factor: int,
    expected_radius: float,
    noise: float,
    expected_row: tuple[float, float] | None = None,
) -> list[ReferenceBall]:
    """Return ranked lit spheres near one size and optional ``expected_row`` (row, band)."""
    x0, y0, x1, y1 = window
    if expected_row is not None:
        row, band = expected_row
        y0 = max(y0, int((row - band) / factor))
        y1 = min(y1, int(math.ceil((row + band) / factor)) + 1)
        if y1 <= y0:
            return []
    coarse_r = expected_radius / factor
    floor = max(8.0, 3.0 * noise / factor)
    score = _disk_contrast(coarse, coarse_r)[y0:y1, x0:x1]
    peaks = (score == ndimage.maximum_filter(score, size=max(3, int(coarse_r)))) & (score >= floor)
    rows, cols = np.nonzero(peaks)
    kept: list[tuple[int, int]] = []
    for i in np.argsort(score[rows, cols])[::-1]:
        row, col = int(rows[i]), int(cols[i])
        if not all(math.hypot(col - c, row - r) > coarse_r for r, c in kept):
            continue
        # an edge scores along its whole length; a ball is brighter all round
        margin = ALL_ROUND_MARGIN_NOISE * noise / factor
        if _brighter_all_round(coarse, row + y0, col + x0, coarse_r, margin):
            kept.append((row, col))
        if len(kept) == BALL_CANDIDATES:
            break
    fits = []
    for row, col in kept:
        fit = fit_lit_ball(
            image,
            (col + x0 + 0.5) * factor - 0.5,
            (row + y0 + 0.5) * factor - 0.5,
            expected_radius,
            noise_dn=noise,
            expected_radius=expected_radius,
        )
        if fit is not None and (
            expected_row is None or abs(fit.y - expected_row[0]) <= expected_row[1]
        ):
            fits.append(fit)
    width = image.shape[1]

    def weight(fit) -> float:
        across = (fit.x - width / 2.0) / (LATERAL_SIGMA_FRACTION * width)
        down = (fit.y - expected_row[0]) / (expected_row[1] / 2.0) if expected_row else 0.0
        return fit.quality * math.exp(-0.5 * (across**2 + down**2))

    return [
        ReferenceBall(
            x=fit.x,
            y=fit.y,
            diameter_px=fit.diameter_px,
            area_px=int(round(math.pi * fit.radius_px**2)),
        )
        for fit in sorted(fits, key=weight, reverse=True)
    ]


def _lit_ball_near_size(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    image: np.ndarray,
    coarse: np.ndarray,
    window: tuple[int, int, int, int],
    factor: int,
    expected_radius: float,
    noise: float,
    expected_row: tuple[float, float] | None = None,
) -> ReferenceBall | None:
    candidates = _lit_ball_candidates_near_size(
        image,
        coarse,
        window,
        factor,
        expected_radius,
        noise,
        expected_row,
    )
    return candidates[0] if candidates else None


def reference_ball_seeds(  # pylint: disable=too-many-locals
    frames: np.ndarray,
    *,
    expected_diameters_px: Sequence[float],
    roi: tuple[int, int, int, int] | None = None,
    seed_filter: SeedFilter | None = None,
    max_seeds: int = REFERENCE_SEED_FITS,
    preferred_diameters_px: Sequence[float] | None = None,
) -> tuple[np.ndarray, float, list[tuple[float, float, float, float]]]:
    """Return contrast proposals and current image/noise, without fitting geometry."""
    if frames.dtype != np.uint8 or frames.ndim != 3 or frames.shape[0] < 3:
        raise ValueError("frames must be uint8 with shape (n, height, width) and n >= 3")
    preferred = (
        {float(value) for value in preferred_diameters_px}
        if preferred_diameters_px is not None
        else set()
    )
    diameters = sorted({float(value) for value in expected_diameters_px} | preferred)
    if not diameters or any(not math.isfinite(value) or value <= 0.0 for value in diameters):
        raise ValueError("expected ball diameters must be finite and positive")

    background = np.median(frames[: min(20, frames.shape[0])], axis=0)
    height, width = background.shape
    x0, y0, x1, y1 = roi or (0, 0, width, height)
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise ValueError("ball ROI is outside the image")
    factor = max(1, round(width / DISK_SEARCH_WIDTH_PX))
    image = background.astype(np.float32)
    coarse = _bin(image, factor)
    wx0, wy0, wx1, wy1 = (value // factor for value in (x0, y0, x1, y1))
    frame_noise = float(np.median(np.std(frames[: min(20, len(frames))], axis=0)))
    picture_noise = max(
        PICTURE_NOISE_FLOOR_DN,
        MEDIAN_NOISE_FACTOR * frame_noise / math.sqrt(min(20, len(frames))),
    )
    floor = max(8.0, 3.0 * picture_noise / factor)

    seeds: list[tuple[float, float, float, float, int, int]] = []
    means: dict[int, np.ndarray] = {}
    for diameter in diameters:
        coarse_r = diameter / 2.0 / factor
        score = _disk_contrast(coarse, coarse_r, means)[wy0:wy1, wx0:wx1]
        peaks = (score == ndimage.maximum_filter(score, size=max(3, int(coarse_r)))) & (
            score >= floor
        )
        rows, cols = np.nonzero(peaks)
        if not rows.size:
            continue
        xs = (cols + wx0 + 0.5) * factor - 0.5
        ys = (rows + wy0 + 0.5) * factor - 0.5
        keep = (
            np.asarray(seed_filter(xs, ys, diameter), dtype=bool)
            if seed_filter is not None
            else np.ones(rows.size, dtype=bool)
        )
        for index in np.flatnonzero(keep):
            seeds.append(
                (
                    float(score[rows[index], cols[index]]),
                    float(xs[index]),
                    float(ys[index]),
                    diameter / 2.0,
                    int(rows[index] + wy0),
                    int(cols[index] + wx0),
                )
            )

    margin = ALL_ROUND_MARGIN_NOISE * picture_noise / factor
    cap = max_seeds
    kept: list[tuple[float, float, float, float]] = []
    for score, x, y, radius, row, col in sorted(
        seeds, key=lambda item: (2 * item[3] in preferred, item[0]), reverse=True
    ):
        if any(math.hypot(x - kx, y - ky) <= max(radius, kr) for _ks, kx, ky, kr in kept):
            continue
        if not _brighter_all_round(coarse, row, col, radius / factor, margin):
            continue
        kept.append((score, x, y, radius))
        if len(kept) >= cap:
            break

    return image, picture_noise, kept


def reference_ball_candidates(  # pylint: disable=too-many-locals
    frames: np.ndarray,
    *,
    expected_diameters_px: Sequence[float],
    roi: tuple[int, int, int, int] | None = None,
    seed_filter: SeedFilter | None = None,
    max_fits: int = REFERENCE_SEED_FITS,
    hold_diameter_px: float | None = None,
    confirm_anchor: tuple[float, float, float] | None = None,
    rival_fraction: float = CONFIRM_RIVAL_FRACTION,
    preferred_diameters_px: Sequence[float] | None = None,
) -> list[ReferenceBall]:
    """Enumerate distinct lit-sphere fits over a caller-supplied size range.

    ``seed_filter`` drops impossible places before they use up ``max_fits``. ``confirm_anchor``
    (x, y, diameter px) fits that held ball plus rivals scoring ``rival_fraction`` of its score.
    Preferred diameters add prioritized proposals without constraining the fitted size.
    """
    image, picture_noise, kept = reference_ball_seeds(
        frames,
        expected_diameters_px=expected_diameters_px,
        roi=roi,
        seed_filter=seed_filter,
        max_seeds=CONFIRM_MAX_SEEDS if confirm_anchor is not None else max_fits,
        preferred_diameters_px=preferred_diameters_px,
    )
    held = hold_diameter_px / 2.0 if hold_diameter_px is not None else None
    # (x, y, start radius, held radius, size starts, extra light starts)
    targets: list[tuple[float, float, float, float | None, tuple[float, ...] | None, bool]]
    if confirm_anchor is None:
        targets = [(x, y, held or radius, held, None, True) for _score, x, y, radius in kept]
    else:
        ax, ay, adiameter = (float(value) for value in confirm_anchor)
        aradius = adiameter / 2.0
        near = [
            item for item in kept if math.hypot(item[1] - ax, item[2] - ay) <= max(aradius, item[3])
        ]
        anchor_score = max((item[0] for item in near), default=None)
        others = [item for item in kept if item not in near]
        rivals = (
            [item for item in others if item[0] >= rival_fraction * anchor_score][
                :CONFIRM_MAX_RIVALS
            ]
            if anchor_score is not None
            # the disk pass missed the anchor: fit the strongest seeds
            else others[:max_fits]
        )
        targets = [(ax, ay, aradius, aradius, None, False)] + [
            (x, y, radius, None, (1.0,), True) for _score, x, y, radius in rivals
        ]

    found: list[tuple[float, ReferenceBall]] = []
    for index, (x, y, start_radius, held_radius, starts, extra_lights) in enumerate(targets):
        fit_kwargs = {
            "noise_dn": picture_noise,
            "expected_radius": held_radius,
            **({"size_starts": starts} if starts is not None else {}),
            **({} if extra_lights else {"extra_light_starts": False}),
        }
        fit = fit_lit_ball(image, x, y, start_radius, **fit_kwargs)
        if fit is None and index == 0 and held_radius is None and confirm_anchor is None:
            center = propose_ball_center(image, x, y, start_radius)
            if center is not None:
                fit = fit_lit_ball(
                    image, *center, start_radius, **fit_kwargs, check_other_starts=True
                )
        elif fit is None and index == 0 and held_radius is not None and confirm_anchor is not None:
            fit = fit_lit_ball(
                image,
                x,
                y,
                start_radius,
                **{**fit_kwargs, "extra_light_starts": True, "check_other_starts": True},
            )
            if fit is None and near:
                _score, seed_x, seed_y, seed_radius = near[0]
                center = propose_ball_center(image, seed_x, seed_y, seed_radius)
                if center is not None:
                    fit = fit_lit_ball(
                        image,
                        *center,
                        seed_radius,
                        noise_dn=picture_noise,
                        expected_radius=None,
                        check_other_starts=True,
                    )
        if fit is None:
            continue
        candidate = ReferenceBall(
            x=fit.x,
            y=fit.y,
            diameter_px=fit.diameter_px,
            area_px=int(round(math.pi * fit.radius_px**2)),
            fit_quality=float(fit.quality),
        )
        duplicate = next(
            (
                index
                for index, (_prior_quality, prior) in enumerate(found)
                if math.hypot(candidate.x - prior.x, candidate.y - prior.y)
                <= max(2.0, 0.35 * min(candidate.diameter_px, prior.diameter_px))
            ),
            None,
        )
        if duplicate is None:
            found.append((fit.quality, candidate))
        elif fit.quality > found[duplicate][0]:
            found[duplicate] = (fit.quality, candidate)
    return [candidate for _quality, candidate in found]


def _contrast_ball(
    background: np.ndarray,
    frames: np.ndarray,
    roi: tuple[int, int, int, int] | None,
    expected_radius: float | None = None,
    expected_row: tuple[float, float] | None = None,
) -> ReferenceBall | None:
    """The disk that stands out most from its surroundings, if it clearly does."""
    height, width = background.shape
    if roi is None:
        fx0, fy0, fx1, fy1 = DISK_ZONE
        roi = (int(width * fx0), int(height * fy0), int(width * fx1), int(height * fy1))
    factor = max(1, round(width / DISK_SEARCH_WIDTH_PX))
    image = background.astype(np.float32)
    coarse = _bin(image, factor)
    x0, y0, x1, y1 = (value // factor for value in roi)
    noise = float(np.median(np.std(frames[: min(20, len(frames))], axis=0))) / factor
    floor = max(DISK_MIN_CONTRAST_DN, DISK_MIN_NOISE_MULTIPLE * noise)
    if expected_radius is not None:
        count = min(20, len(frames))
        picture_noise = max(
            PICTURE_NOISE_FLOOR_DN, MEDIAN_NOISE_FACTOR * noise * factor / math.sqrt(count)
        )
        return _lit_ball_near_size(
            image,
            coarse,
            (x0, y0, x1, y1),
            factor,
            expected_radius,
            picture_noise,
            expected_row,
        )

    radii = np.geomspace(2.5, max(3.0, 0.04 * coarse.shape[1]), num=12)
    maps = [_disk_contrast(coarse, float(radius))[y0:y1, x0:x1] for radius in radii]
    peaks = [np.unravel_index(int(np.argmax(score)), score.shape) for score in maps]
    best = max(range(len(radii)), key=lambda i: maps[i][peaks[i]])
    contrast = float(maps[best][peaks[best]])
    if contrast < floor:
        return None
    row, col = peaks[best]
    # the largest scale still scoring near the best sits at the ball's own radius
    radius = max(
        float(r)
        for r, score in zip(radii, maps)
        if r >= radii[best] and score[row, col] >= 0.9 * contrast
    )
    yy, xx = np.indices(maps[0].shape)
    elsewhere = np.hypot(xx - col, yy - row) > 3.0 * radius
    if elsewhere.any():
        rival = max(float(score[elsewhere].max()) for score in maps)
        if rival > 0 and contrast / rival < DISK_MIN_MARGIN:
            return None

    cx, cy, r = _fit_disk(coarse, float(col + x0), float(row + y0), radius)
    return _measure_ball(image, (cx + 0.5) * factor - 0.5, (cy + 0.5) * factor - 0.5, r * factor)


def _disk_score(image: np.ndarray, cx: float, cy: float, r: float) -> float:
    """A disk's mean against the thin ring just outside its rim."""
    reach = int(np.ceil(1.4 * r)) + 2
    top, left = max(0, int(cy) - reach), max(0, int(cx) - reach)
    patch = image[top : int(cy) + reach + 1, left : int(cx) + reach + 1]
    yy, xx = np.indices(patch.shape, dtype=np.float32)
    distance = np.hypot(xx - (cx - left), yy - (cy - top))
    disk = np.clip(r + 0.5 - distance, 0.0, 1.0)
    ring = np.clip(1.4 * r + 0.5 - distance, 0.0, 1.0) - disk
    return float((patch * disk).sum() / disk.sum() - (patch * ring).sum() / ring.sum())


def _fit_disk(image: np.ndarray, x: float, y: float, radius: float) -> tuple[float, float, float]:
    """Fit radius and centre jointly: fitting them in turns can settle on a highlight."""
    step = max(0.5, 0.1 * radius)
    span = max(2.0, 0.6 * radius)
    offsets = np.arange(-span, span + step / 2, step)
    radii = np.geomspace(max(2.0, 0.5 * radius), max(4.0, 4.0 * radius), 30)
    _, x, y, radius = max(
        (_disk_score(image, x + dx, y + dy, r), x + dx, y + dy, float(r))
        for r in radii
        for dx in offsets
        for dy in offsets
    )
    return x, y, radius


BALL_EDGE_FRACTION = 0.25  # of the ball's contrast over the ground around it
RIM_RAY_STEP_DEG = 4.0
RIM_HALF_ARC_DEG = 80.0


def _measure_ball(image: np.ndarray, x: float, y: float, radius: float) -> ReferenceBall | None:
    """The whole ball, from a circle through the lit half of its rim."""
    height, width = image.shape
    reach = int(np.ceil(3.0 * radius)) + 2
    top, left = max(0, int(y) - reach), max(0, int(x) - reach)
    patch = image[top : min(height, int(y) + reach + 1), left : min(width, int(x) + reach + 1)]
    yy, xx = np.indices(patch.shape, dtype=np.float32)
    distance = np.hypot(xx - (x - left), yy - (y - top))
    ground = float(np.median(patch[(distance >= 1.8 * radius) & (distance <= 2.8 * radius)]))
    ball = float(np.percentile(patch[distance <= radius], 90))
    if ball <= ground:
        return None
    mask = ndimage.binary_fill_holes(patch > ground + BALL_EDGE_FRACTION * (ball - ground))
    labels, _count = ndimage.label(mask)
    inside = labels[distance <= radius]
    inside = inside[inside > 0]
    if not inside.size:
        return None
    blob = labels == np.bincount(inside).argmax()
    ys, xs = np.nonzero(blob)
    lit_r = math.sqrt(len(xs) / math.pi)
    if not 0.6 * radius <= lit_r <= 1.75 * radius:
        return None
    bx, by = float(xs.mean()), float(ys.mean())
    weight = patch[ys, xs] - ground
    toward_light = np.array(
        [
            float((weight * xs).sum() / weight.sum()) - bx,
            float((weight * ys).sum() / weight.sum()) - by,
        ]
    )
    fitted = _fit_lit_rim(patch, bx, by, lit_r, toward_light, ball - ground)
    if fitted is not None:
        cx, cy, r, support = fitted
    else:
        cx, cy, r = bx, by, lit_r
        support = {"mode": "lit_blob", "rays": 0, "kept": 0, "rms_px": None, "quadrants": None}
    return ReferenceBall(
        x=cx + left,
        y=cy + top,
        diameter_px=2.0 * r,
        area_px=int(round(math.pi * r * r)),
        rim_support=support,
    )


def _fit_lit_rim(
    patch: np.ndarray,
    x: float,
    y: float,
    radius: float,
    toward_light: np.ndarray,
    contrast: float,
) -> tuple[float, float, float, dict] | None:
    """A circle through the rim's lit side: the outermost strong fall per ray skips logo edges.
    Also what it rests on: the arc it searched (toward the light or all round), its rays, the
    rim points it kept, their residual RMS and their count per quadrant round the fitted centre
    (top, right, bottom, left)."""
    smooth = ndimage.gaussian_filter(patch, 0.7)
    lean = float(np.hypot(*toward_light))
    if lean >= 0.08 * radius:
        facing = math.atan2(float(toward_light[1]), float(toward_light[0]))
        half = math.radians(RIM_HALF_ARC_DEG)
        mode = "toward_light"
    else:
        facing, half = 0.0, math.pi
        mode = "all_round"
    angles = facing + np.arange(-half, half + 1e-9, math.radians(RIM_RAY_STEP_DEG))
    steps = np.arange(0.5 * radius, 2.0 * radius, 0.25)
    xs = x + steps[None, :] * np.cos(angles)[:, None]
    ys = y + steps[None, :] * np.sin(angles)[:, None]
    values = ndimage.map_coordinates(smooth, [ys.ravel(), xs.ravel()], order=1, mode="nearest")
    falls = -np.gradient(values.reshape(xs.shape), 0.25, axis=1)
    points = []
    for ray, fall in enumerate(falls):
        strongest = float(fall.max())
        if strongest < 0.1 * contrast:
            continue
        peaks = [
            i
            for i in range(1, len(fall) - 1)
            if fall[i] >= 0.6 * strongest and fall[i] >= fall[i - 1] and fall[i] >= fall[i + 1]
        ]
        i = max(peaks) if peaks else int(np.argmax(fall))
        left_fall, here, right_fall = fall[i - 1], fall[i], fall[min(i + 1, len(fall) - 1)]
        curvature = left_fall - 2.0 * here + right_fall
        offset = 0.5 * (left_fall - right_fall) / curvature if curvature < 0 else 0.0
        s = steps[i] + 0.25 * offset
        points.append((x + s * math.cos(angles[ray]), y + s * math.sin(angles[ray])))
    if len(points) < 12:
        return None
    pts = np.asarray(points)
    for _round in range(2):
        # algebraic circle fit, then again without the rays it cannot explain
        a = np.column_stack([pts[:, 0], pts[:, 1], np.ones(len(pts))])
        b = -(pts[:, 0] ** 2 + pts[:, 1] ** 2)
        d, e, f = np.linalg.lstsq(a, b, rcond=None)[0]
        cx, cy = -d / 2.0, -e / 2.0
        r = math.sqrt(max(cx * cx + cy * cy - f, 0.0))
        residual = np.abs(np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) - r)
        keep = residual <= max(1.0, 2.5 * float(np.median(residual)))
        if keep.all() or keep.sum() < 12:
            break
        pts = pts[keep]
    if not 0.8 * radius <= r <= 1.8 * radius:
        return None
    kept_residual = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) - r
    bearing = np.degrees(np.arctan2(pts[:, 1] - cy, pts[:, 0] - cx))  # image y down: +90 is below
    quadrants = [
        int(np.sum((bearing >= -135) & (bearing < -45))),  # top
        int(np.sum((bearing >= -45) & (bearing < 45))),  # right
        int(np.sum((bearing >= 45) & (bearing < 135))),  # bottom
        int(np.sum((bearing >= 135) | (bearing < -135))),  # left
    ]
    support = {
        "mode": mode,
        "rays": int(len(angles)),
        "kept": int(len(pts)),
        "rms_px": float(np.sqrt(np.mean(kept_residual**2))),
        "quadrants": quadrants,
    }
    return float(cx), float(cy), float(r), support


def background_median(frames: np.ndarray) -> np.ndarray:
    """The still scene: the per-pixel median of the first 20 frames, as the detectors take it."""
    return np.median(frames[: min(20, frames.shape[0])], axis=0)


def measure_resting_ball(
    frames: np.ndarray,
    ball: ReferenceBall,
    diameter_px: float,
    *,
    background: np.ndarray | None = None,
) -> ReferenceBall | None:
    """The lit sphere where ``ball`` was found, centred and sized on its outline; None when
    no lit ball is there. ``diameter_px`` (the setup's ball) starts the fit's size.
    ``background`` is ``background_median(frames)`` when the caller has it already.

    The same measure as the setup's own ball search (``fit_lit_ball``), so the two sizes
    compare: the scene detector's rim circle keeps only a dusk ball's lit cap.
    """
    stack = frames[: min(20, frames.shape[0])]
    noise = max(
        PICTURE_NOISE_FLOOR_DN,
        MEDIAN_NOISE_FACTOR * float(np.median(np.std(stack, axis=0))) / math.sqrt(len(stack)),
    )
    fit = fit_lit_ball(
        background if background is not None else np.median(stack, axis=0),
        ball.x,
        ball.y,
        diameter_px / 2.0,
        noise_dn=noise,
        size_starts=(1.0,),
    )
    if fit is None:
        return None
    return ReferenceBall(
        x=fit.x,
        y=fit.y,
        diameter_px=fit.diameter_px,
        area_px=int(round(math.pi * fit.radius_px**2)),
        fit_quality=float(fit.quality),
    )


def detect_reference_ball(
    frames: np.ndarray,
    *,
    roi: tuple[int, int, int, int] | None = None,
    brightness_threshold: int = 210,
    expected_diameter_px: float | None = None,
    expected_row_px: tuple[float, float] | None = None,
    pixel_scale: float | None = None,
    background: np.ndarray | None = None,
) -> ReferenceBall:
    """Find the stationary ball in bright- or dark-on-ground lighting.

    ``pixel_scale`` is relative to 640x400 (2 at 1280x800), by default from the frame width.
    ``expected_diameter_px`` (from the measured range) fits the lit sphere of that size, and
    ``expected_row_px`` (row, band) is where it must rest; with the size known, a frame
    with no such ball raises. ``background`` is ``background_median(frames)`` when the
    caller has it already.
    """
    if frames.ndim != 3 or frames.shape[0] < 3:
        raise ValueError("frames must have shape (n, height, width) with n >= 3")

    if background is None:
        background = background_median(frames)
    height, width = background.shape
    x0, y0, x1, y1 = roi or (0, 0, width, height)
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise ValueError("ball ROI is outside the image")
    scale = pixel_scale if pixel_scale is not None else ball_pixels.pixel_scale(width)
    max_area = 600.0 * scale * scale
    smallest, largest = ball_pixels.ball_diameter_bounds_px(scale)

    image_center = np.asarray((width / 2, height / 2))

    def components(  # pylint: disable=too-many-arguments
        mask: np.ndarray,
        *,
        min_area: int,
        aspect_limits: tuple[float, float],
        min_fill: float,
        diameter_from_extent: bool = False,
        contrast: np.ndarray | None = None,
    ) -> list[tuple[float, ReferenceBall]]:
        labels, _count = ndimage.label(mask)
        found: list[tuple[float, ReferenceBall]] = []
        for label, box in enumerate(ndimage.find_objects(labels), start=1):
            if box is None:
                continue
            ys, xs = np.nonzero(labels[box] == label)
            ys, xs = ys + box[0].start, xs + box[1].start
            area = len(xs)
            if not min_area <= area <= max_area:
                continue
            component_width = int(np.ptp(xs)) + 1
            component_height = int(np.ptp(ys)) + 1
            aspect = component_width / component_height
            fill = area / (component_width * component_height)
            if not (aspect_limits[0] <= aspect <= aspect_limits[1] and fill >= min_fill):
                continue
            center = np.asarray((float(xs.mean()), float(ys.mean())))
            diameter = (
                float(max(component_width, component_height))
                if diameter_from_extent
                else math.sqrt(4 * area / math.pi)
            )
            strength = float(np.mean(contrast[ys, xs])) if contrast is not None else 0.0
            score = (
                float(np.linalg.norm(center - image_center))
                + abs(math.log(aspect)) * 4.0
                - strength * 0.05
            )
            found.append(
                (
                    score,
                    ReferenceBall(
                        x=float(center[0]),
                        y=float(center[1]),
                        diameter_px=diameter,
                        area_px=area,
                    ),
                )
            )
        return found

    # Prefer a clean white-ball component in the compact high-speed crop. The
    # dark-first order remains useful for spotlight-washed 640x400 indoor
    # scenes, but at 320x200 it can select dark foliage instead of the ball.
    bright_mask = np.zeros_like(background, dtype=bool)
    bright_mask[y0:y1, x0:x1] = background[y0:y1, x0:x1] >= brightness_threshold
    bright_candidates = components(
        bright_mask,
        min_area=20,
        aspect_limits=(0.55, 1.8),
        min_fill=0.45,
    )
    compact_capture = background.shape[0] <= 200 and background.shape[1] <= 320
    if compact_capture and bright_candidates:
        # Compact outdoor crops contain many saturated, round highlights in
        # the net and foliage. A regulation ball belongs in the central-lower
        # hitting zone and has a stable apparent diameter at tee distance.
        plausible = [
            item
            for item in bright_candidates
            if smallest <= item[1].diameter_px <= largest
            and width * 0.2 <= item[1].x <= width * 0.8
            and height * 0.45 <= item[1].y <= height * 0.9
        ]
        if plausible:
            found = min(plausible, key=lambda item: item[0])[1]
            if expected_diameter_px is None:
                return found
            fit = fit_lit_ball(
                background.astype(np.float32),
                found.x,
                found.y,
                expected_diameter_px / 2.0,
                expected_radius=expected_diameter_px / 2.0,
            )
            if fit is None:
                return found
            return ReferenceBall(
                x=fit.x,
                y=fit.y,
                diameter_px=fit.diameter_px,
                area_px=int(round(math.pi * fit.radius_px**2)),
            )

    lit = _contrast_ball(
        background,
        frames,
        roi,
        expected_diameter_px / 2.0 if expected_diameter_px is not None else None,
        expected_row_px,
    )
    if lit is not None:
        return lit
    if expected_diameter_px is not None:
        # the dark search below knows neither the size nor where the ball rests
        raise ValueError("no ball of the size the distance gives, where it has to rest")

    # A spotlight can wash the white face of the ball into the turf while its
    # lower silhouette remains dark. Local contrast is more stable than an
    # absolute dark threshold across indoor and outdoor exposure settings.
    dark_x0 = x0 if roi is not None else max(x0, int(width * 0.25))
    dark_x1 = x1 if roi is not None else min(x1, int(width * 0.75))
    dark_y0 = y0 if roi is not None else max(y0, int(height * 0.30))
    dark_y1 = y1 if roi is not None else min(y1, int(height * 0.70))
    blur_sigma = max(4.0, min(height, width) * 0.02)
    dark_contrast = ndimage.gaussian_filter(background, sigma=blur_sigma) - background
    dark_roi = dark_contrast[dark_y0:dark_y1, dark_x0:dark_x1]
    dark_threshold = max(20.0, float(np.percentile(dark_roi, 99.0)))
    dark_mask = np.zeros_like(background, dtype=bool)
    dark_mask[dark_y0:dark_y1, dark_x0:dark_x1] = dark_roi >= dark_threshold
    dark_candidates = components(
        dark_mask,
        min_area=8,
        aspect_limits=(0.25, 5.0),
        min_fill=0.25,
        diameter_from_extent=True,
        contrast=dark_contrast,
    )
    if dark_candidates:
        seed = min(dark_candidates, key=lambda item: item[0])[1]
        radius = max(int(round(8 * scale)), int(math.ceil(seed.diameter_px * 1.5)))
        patch_x0 = max(dark_x0, int(round(seed.x)) - radius)
        patch_x1 = min(dark_x1, int(round(seed.x)) + radius + 1)
        patch_y0 = max(dark_y0, int(round(seed.y)) - radius)
        patch_y1 = min(dark_y1, int(round(seed.y)) + radius + 1)
        low_mask = dark_contrast[patch_y0:patch_y1, patch_x0:patch_x1] >= max(
            12.0, dark_threshold * 0.3
        )
        labels, _count = ndimage.label(low_mask)
        mask_ys, mask_xs = np.where(low_mask)
        if len(mask_xs):
            nearest = np.argmin(
                (mask_xs + patch_x0 - seed.x) ** 2 + (mask_ys + patch_y0 - seed.y) ** 2
            )
            selected_label = labels[mask_ys[nearest], mask_xs[nearest]]
            component_ys, component_xs = np.where(labels == selected_label)
            component_xs = component_xs + patch_x0
            component_ys = component_ys + patch_y0
            component_width = int(np.ptp(component_xs)) + 1
            component_height = int(np.ptp(component_ys)) + 1
            area = len(component_xs)
            if 8 <= area <= max_area:
                return ReferenceBall(
                    x=float(component_xs.mean()),
                    y=float(component_ys.mean()),
                    diameter_px=float(max(component_width, component_height)),
                    area_px=area,
                )
        return seed

    if bright_candidates:
        return min(bright_candidates, key=lambda item: item[0])[1]
    raise ValueError("no stable reference ball found")


def detect_impact_reference_ball(  # pylint: disable=too-many-locals
    frames: np.ndarray,
    *,
    trigger_frame_index: int,
    pixel_scale: float | None = None,
    region: tuple[int, int, int, int] | None = None,
) -> ReferenceBall:  # pylint: disable=no-member
    """Find the teed ball by its persistent departure around impact.

    ``pixel_scale`` is relative to 640x400; ``region`` (x0, y0, x1, y1) defaults to a lower band.
    """
    if frames.ndim != 3 or len(frames) < 20:
        raise ValueError("frames must have shape (n, height, width) with n >= 20")
    if not 0 <= trigger_frame_index < len(frames):
        raise ValueError("trigger frame is outside the capture")
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - optional camera dependency
        raise RuntimeError("impact-aware ball detection requires OpenCV") from exc

    pre_start = max(0, trigger_frame_index - 20)
    pre_stop = trigger_frame_index + 1
    if pre_stop - pre_start < 3:
        raise ValueError("impact-aware ball detection lacks pre-trigger frames")
    before = np.median(frames[pre_start:pre_stop], axis=0).astype(np.uint8)
    post_start = min(len(frames) - 6, trigger_frame_index + 6)
    after = np.median(frames[post_start : min(len(frames), post_start + 14)], axis=0).astype(
        np.uint8
    )
    difference = cv2.absdiff(before, after)
    height, width = before.shape
    scale = pixel_scale if pixel_scale is not None else ball_pixels.pixel_scale(width)
    area_scale = scale * scale
    if region is not None:
        x_lo, y_lo, x_hi, y_hi = (float(value) for value in region)
    else:
        x_lo, y_lo, x_hi, y_hi = width * 0.12, height * 0.62, width * 0.88, height * 0.95
    departure_mask = (difference >= 45).astype(np.uint8)
    if region is None:
        departure_mask[: int(height * 0.62)] = 0
    else:
        inside = np.zeros_like(departure_mask)
        rows = slice(max(0, int(y_lo)), min(height, int(math.ceil(y_hi)) + 1))
        columns = slice(max(0, int(x_lo)), min(width, int(math.ceil(x_hi)) + 1))
        inside[rows, columns] = 1
        departure_mask &= inside
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(departure_mask, 8)
    candidates = []
    for label in range(1, count):
        _x0, _y0, component_width, component_height, area = stats[label]
        x, y = centroids[label]
        aspect = component_width / max(component_height, 1)
        if not (
            15 * area_scale <= area <= 650 * area_scale
            and 0.35 <= aspect <= 2.8
            and 7 * scale <= max(component_width, component_height) <= 32 * scale
            and x_lo <= x <= x_hi
            and y_lo <= y <= y_hi
        ):
            continue
        component = labels == label
        strength = float(np.mean(difference[component]))
        brightness = float(np.mean(before[component]))
        score = (
            -strength
            - brightness * 0.2
            - 20.0 * y / height
            + abs(math.log(aspect)) * 10.0
            + abs(max(component_width, component_height) - 16.0 * scale) / scale
        )
        candidates.append((score, float(x), float(y), int(area)))
    if not candidates:
        raise ValueError("no persistent tee-ball departure found")
    _score, seed_x, seed_y, departure_area = min(candidates)

    bright = (before >= 210).astype(np.uint8)
    bright_count, _labels, bright_stats, bright_centroids = cv2.connectedComponentsWithStats(
        bright, 8
    )
    refinements = []
    for label in range(1, bright_count):
        _x0, _y0, component_width, component_height, area = bright_stats[label]
        x, y = bright_centroids[label]
        aspect = component_width / max(component_height, 1)
        distance = math.hypot(x - seed_x, y - seed_y)
        if (
            15 * area_scale <= area <= 600 * area_scale
            and 0.45 <= aspect <= 2.2
            and distance <= 12.0 * scale
        ):
            refinements.append((distance, float(x), float(y), int(area)))
    if refinements:
        _distance, x, y, area = min(refinements)
    else:
        x, y, area = seed_x, seed_y, departure_area
    diameter = math.sqrt(4.0 * area / math.pi)
    smallest, largest = ball_pixels.ball_diameter_bounds_px(scale)
    if not smallest <= diameter <= largest:
        raise ValueError(f"impact-aware ball diameter is implausible: {diameter:.1f}")
    return ReferenceBall(x=x, y=y, diameter_px=diameter, area_px=area)


def detect_impact_frame(
    frames: np.ndarray,
    ball: ReferenceBall,
    *,
    trigger_frame_index: int | None = None,
    pre_trigger_max: int = IMPACT_PRE_TRIGGER_MAX,
    post_trigger_max: int = IMPACT_POST_TRIGGER_MAX,
    patch_radius_fraction: float = IMPACT_BALL_PATCH_RADIUS_FRAC,
    present_delta: float = IMPACT_BALL_PRESENT_DELTA,
) -> int | None:
    """Return the last frame before the teed ball persistently departs."""
    radius = max(3, int(round(ball.diameter_px * patch_radius_fraction)))
    yy, xx = np.mgrid[0 : frames.shape[1], 0 : frames.shape[2]]
    disk = (xx - ball.x) ** 2 + (yy - ball.y) ** 2 <= radius * radius
    reference = float(np.median(frames[:15], axis=0)[disk].mean())
    means = np.array([float(frame[disk].mean()) for frame in frames])
    present = np.abs(means - reference) < present_delta
    indexes = np.nonzero(present)[0]
    if len(indexes) == 0:
        return None
    if trigger_frame_index is not None:
        search_start = max(0, trigger_frame_index - pre_trigger_max)
        search_end = min(len(frames) - 2, trigger_frame_index + post_trigger_max)
        indexes = indexes[(indexes >= search_start) & (indexes <= search_end)]
        if len(indexes) == 0:
            return None
    candidates = indexes if trigger_frame_index is not None else reversed(indexes)
    for index in candidates:
        after = present[index + 1 : index + 3]
        if len(after) == 2 and not after.any():
            return int(index)
    return None if trigger_frame_index is not None else int(indexes[-1])


def image_plane_motion(
    points: Sequence[ImagePoint],
    timestamps_ns: np.ndarray,
    *,
    ball_diameter_px: float,
) -> ImagePlaneMotion:
    """Calculate terminal image-plane motion from the final adjacent points."""
    if len(points) < 2:
        raise ValueError("at least two tracked points are required")
    first, second = points[-2:]
    if second.frame_index != first.frame_index + 1:
        raise ValueError("terminal tracked points must be consecutive")
    if ball_diameter_px <= 0:
        raise ValueError("ball diameter must be positive")

    delta_s = (int(timestamps_ns[second.frame_index]) - int(timestamps_ns[first.frame_index])) / 1e9
    if delta_s <= 0:
        raise ValueError("frame timestamps must increase")
    horizontal_px_s = (second.x - first.x) / delta_s
    # Image y grows downward; physical vertical velocity uses the opposite sign.
    vertical_px_s = -(second.y - first.y) / delta_s
    mm_per_px = BALL_DIAMETER_MM / ball_diameter_px
    return ImagePlaneMotion(
        horizontal_px_s=horizontal_px_s,
        vertical_px_s=vertical_px_s,
        horizontal_m_s=horizontal_px_s * mm_per_px / 1000.0,
        vertical_m_s=vertical_px_s * mm_per_px / 1000.0,
        mm_per_px=mm_per_px,
        interval_ms=delta_s * 1000.0,
    )
