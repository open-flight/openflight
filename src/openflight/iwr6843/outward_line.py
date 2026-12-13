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


# Below this OPS ball speed the radar's verdict says nothing: the search's
# slowest line is 10 m/s, and recorded chips at 7-13 m/s went unseen (#425).
OPS_SLOW_BALL_MPS = 15.0
# Ball over club. Above about 1.55 the OPS misread the club low, but a ball
# faster than the club still means a ball: a practice swing has only the club.
# The studio's drivers reached 2.28 (2026-11-01).
OPS_SMASH_RANGE = (1.0, 2.4)


def ops_ball_fits(ball_mps: float | None, club_mps: float | None) -> bool:
    """The kiosk's fallback (#425): keep the shot even when the radar saw no
    ball leave, if the OPS ball is too slow for the radar to see, or is faster
    than its club (smash in OPS_SMASH_RANGE)."""
    if not ball_mps or ball_mps <= 0:
        return False
    if ball_mps < OPS_SLOW_BALL_MPS:
        return True
    if not club_mps or club_mps <= 0:
        return False
    low, high = OPS_SMASH_RANGE
    return low <= ball_mps / club_mps <= high


def no_ball_decision(verdict, ball_mps: float | None, club_mps: float | None) -> dict | None:
    """What the kiosk makes of the board's verdict for an OPS shot (#425).

    ``verdict`` is the board's ``OutwardVerdict`` (None: the board gave none).
    A practice swing needs both: the board saw nothing leave the tee, and the
    OPS ball does not fit (ops_ball_fits). Anything else, a verdict not ready
    included, keeps the shot. Returns the session log's ``no_ball`` entry, or
    None without a verdict.
    """
    if verdict is None:
        return None
    fits = ops_ball_fits(ball_mps, club_mps)
    return {
        "verdict": verdict.to_dict(),
        "ops_ball_fits": fits,
        "practice_swing": bool(verdict.ready and verdict.no_ball and not fits),
    }


def firmware_verdict(lib, meta: dict, cube: np.ndarray, tee_bin: int, cfg=None):
    """The board's ``triggerLog outward`` on a dump, through the compiled
    ``l3_outward.c``: each frame's window from the tee outward, scored as
    ``l3_verticalResidual`` scores it, then the line search. Returns
    ``(no_ball, line)`` with ``line`` the C ``l3_outward_line_t``. ``cfg`` is an
    ``OutwardCfg``; None takes the firmware's defaults. Range-snapshot dumps
    only: the board's ring is one."""
    import ctypes  # pylint: disable=import-outside-toplevel

    from openflight.iwr6843 import (  # pylint: disable=import-outside-toplevel
        firmware_host as fw,
        firmware_replay as fr,
    )
    from openflight.iwr6843.dump import (  # pylint: disable=import-outside-toplevel
        is_range_snapshot,
        range_data,
    )

    if not is_range_snapshot(meta):
        raise ValueError("the board's ring holds range snapshots; this dump is raw ADC")
    if cfg is None:
        cfg = fw.OutwardCfg()
        lib.l3_outward_cfg_defaults(ctypes.byref(cfg))
    state = fw.Outward()
    lib.l3_outward_reset(ctypes.byref(state), ctypes.byref(cfg), tee_bin)
    ranged = range_data(meta, cube)
    n_tx = int(meta["n_tx"])
    for frame in range(ranged.shape[0]):
        start, count = fr.frame_window(meta, frame)
        first = ctypes.c_uint32()
        span = lib.l3_outward_span(ctypes.byref(state), start, count, ctypes.byref(first))
        energy = np.zeros(max(span, 1), dtype=np.float32)
        if span:
            table = fr.bin_observation_table(ranged, frame, first.value - start, span, n_tx)
            energy[:span] = table["energy"]
        pushed = lib.l3_outward_push(
            ctypes.byref(state),
            start,
            count,
            first.value,
            energy.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            span,
        )
        if pushed < 0:
            raise ValueError(f"more than {fw.OUTWARD_MAX_FRAMES} frames")
    line = fw.OutwardLineC()
    period_us = int(meta.get("frame_period_us") or 0)
    no = bool(lib.l3_outward_search(ctypes.byref(state), period_us, ctypes.byref(line)))
    return no, line


@dataclass(frozen=True)
class OutwardVerdict:  # pylint: disable=too-many-instance-attributes
    """The board's ``triggerLog outward`` answer (#425)."""

    ready: bool
    why: str | None = None  # why not ready: result, freeze, iq8, frames
    no_ball: bool | None = None
    score_db: float | None = None  # None: no line fitted
    first_frame: int | None = None
    start_bin: int | None = None
    bins_per_frame: float | None = None
    points: int | None = None
    shot_id: int | None = None
    cost_us: int | None = None
    # The ball search at RESULT (#389), the reply's ``ball_line`` line; None
    # from an image without it. line_why: none (no line to judge), few,
    # incoherent, offset, live (the live launch stays) or adopt.
    line_why: str | None = None
    line_points: int | None = None
    line_coherent: int | None = None  # points sharing the line's Doppler
    line_speed_mps: float | None = None  # along the line of sight
    # The board built its result again from the line: read it again.
    launch_replaced: bool = False

    def to_dict(self) -> dict:
        """For the session log."""
        return dict(self.__dict__)


def _reply_number(fields: dict, key: str, kind):
    """A number field of the board's reply; None when absent, ``none`` or garbled."""
    value = fields.get(key)
    if value is None or value == "none":
        return None
    try:
        return kind(value)
    except ValueError:
        return None


def _reply_fields(reply: str, name: str) -> dict | None:
    """The ``key=value`` fields of the reply's first ``<name> ...`` line."""
    for raw in reply.splitlines():
        line = raw.strip()
        if line.startswith(name + " "):
            return dict(part.split("=", 1) for part in line.split()[1:] if "=" in part)
    return None


def parse_outward_reply(reply: str) -> OutwardVerdict | None:
    """The ``outward ...`` line of a ``triggerLog outward`` reply, with the
    ball search's ``ball_line ...`` line when the image sends one (#389), or
    None when the reply has no verdict (an image without the command)."""
    fields = _reply_fields(reply, "outward")
    if fields is None:
        return None
    if fields.get("ready") != "1":
        return OutwardVerdict(ready=False, why=fields.get("why"))
    ball_line = _reply_fields(reply, "ball_line") or {}
    return OutwardVerdict(
        ready=True,
        no_ball=fields.get("no_ball") == "1",
        score_db=_reply_number(fields, "score", float),
        first_frame=_reply_number(fields, "frame", int),
        start_bin=_reply_number(fields, "bin", int),
        bins_per_frame=_reply_number(fields, "speed", float),
        points=_reply_number(fields, "points", int),
        shot_id=_reply_number(fields, "shot", int),
        cost_us=_reply_number(fields, "us", int),
        line_why=ball_line.get("why"),
        line_points=_reply_number(ball_line, "points", int),
        line_coherent=_reply_number(ball_line, "coherent", int),
        line_speed_mps=_reply_number(ball_line, "speed", float),
        launch_replaced=ball_line.get("launch") == "1",
    )
