"""Did anything leave the tee outward at ball speed? (#425, replay prototype)

A line search over a dump's MTI range x time map, where still returns (the
golfer, the tee, the resting club) cancel. Lines start a few bins beyond the
tee, move outward at a ball's speed and must reach ``reach_m`` past the tee
inside the range window: a club's follow-through slows within a metre of the
tee, a ball keeps going. A line's score is its median excess, in dB, over
each bin's median across the capture (that bin's own noise floor), taking the
best of +-1 bin per frame. The median, not the mean: a line through a few
strong points (a follow-through that stops, a walker's trail it crosses) is
elevated at those points only, a ball's all along. And the far half (beyond
half the reach) must be elevated on its own: a follow-through can fill half a
line that only geometrically reaches a metre.

On the labelled home and older-rig swings a 3.0 dB threshold calls none of
the 71 real shots ``no_ball`` and all 5 no-ball swings. On the unlabelled range
and studio sessions it calls 53 of 168 logged OPS shots ``no_ball``: ball
returns too weak to see, or a ball outside the dump. The OPS fallback keeps 52
of the 66 with a speed over 15 m/s, but not 6 studio drivers (83-93 m/s) whose
OPS club speed reads low (smash 1.63-2.28). So the verdict cannot veto a shot
yet. Nothing acts on it: the board and the kiosk are unchanged
(``scripts/analysis/no_ball_replay.py``).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class OutwardLineCfg:
    """The search box and the threshold."""

    min_mps: float = 10.0  # the slowest chip (the ball tracker's minDepartureMps)
    max_mps: float = 90.0
    reach_m: float = 1.0  # beyond any follow-through
    start_min_bins: int = 1  # the line starts this many bins beyond the tee ...
    start_max_bins: int = 8  # ... up to this many
    min_points: int = 4
    step_bins_per_frame: float = 0.2
    threshold_db: float = 3.0


@dataclass(frozen=True)
class OutwardLine:
    """The best line: its score and where it ran."""

    score_db: float
    first_frame: int | None = None
    start_bin: int | None = None
    bins_per_frame: float | None = None
    points: int = 0

    @property
    def found(self) -> bool:
        return self.first_frame is not None


def _local_excess(mti_db: np.ndarray) -> np.ndarray:
    """Each cell's excess over its bin's median, the best of +-1 bin."""
    with np.errstate(all="ignore"):
        floor = np.nanmedian(mti_db, axis=0)
        excess = mti_db - floor[None, :]
    padded = np.pad(excess, ((0, 0), (1, 1)), constant_values=np.nan)
    stacked = np.stack([padded[:, :-2], padded[:, 1:-1], padded[:, 2:]])
    with np.errstate(all="ignore"):
        best = np.nanmax(np.where(np.isnan(stacked), -np.inf, stacked), axis=0)
    return np.where(np.isfinite(best), best, np.nan)


def best_outward_line(
    mti_db: np.ndarray,
    bin0: int,
    tee_bin: int,
    frame_period_s: float,
    bin_width_m: float,
    cfg: OutwardLineCfg | None = None,
) -> OutwardLine:
    """The highest-scoring outward line in ``mti_db`` (frames x bins from ``bin0``;
    NaN where a frame's window does not reach). Score -inf when no line fits."""
    cfg = cfg or OutwardLineCfg()
    grid = np.asarray(mti_db, dtype=float)
    if grid.ndim != 2 or grid.size == 0 or frame_period_s <= 0 or bin_width_m <= 0:
        return OutwardLine(-np.inf)
    n_frames, n_bins = grid.shape
    local = _local_excess(grid)
    to_bins = frame_period_s / bin_width_m
    speeds = np.arange(cfg.min_mps * to_bins, cfg.max_mps * to_bins, cfg.step_bins_per_frame)
    reach = tee_bin + cfg.reach_m / bin_width_m
    far_bin = tee_bin + 0.5 * cfg.reach_m / bin_width_m
    best = OutwardLine(-np.inf)
    for first in range(n_frames):
        frames = np.arange(first, n_frames)
        for start in range(tee_bin + cfg.start_min_bins, tee_bin + cfg.start_max_bins + 1):
            for speed in speeds:
                bins = start + speed * (frames - first)
                cols = np.rint(bins).astype(int) - bin0
                inside = (cols >= 0) & (cols < n_bins)
                if inside.sum() < cfg.min_points or bins[inside].max() < reach:
                    continue
                values = local[frames[inside], cols[inside]]
                far = bins[inside] >= far_bin
                finite = np.isfinite(values)
                if finite.sum() < cfg.min_points or (finite & far).sum() < 2:
                    continue
                score = float(min(np.median(values[finite]), np.median(values[finite & far])))
                if score > best.score_db:
                    best = OutwardLine(score, first, start, float(speed), int(values.size))
    return best


def no_ball(line: OutwardLine, cfg: OutwardLineCfg | None = None) -> bool:
    """True when nothing left the tee at ball speed: no line, or a weak one."""
    cfg = cfg or OutwardLineCfg()
    return not line.found or line.score_db < cfg.threshold_db


def ops_ball_fits(ball_mps: float | None, club_mps: float | None) -> bool:
    """The kiosk's fallback (#425): an OPS ball speed that fits its club speed
    (smash 1.0-1.6) keeps the shot even when the radar saw no ball leave."""
    if not ball_mps or not club_mps or club_mps <= 0:
        return False
    return 1.0 <= ball_mps / club_mps <= 1.6
