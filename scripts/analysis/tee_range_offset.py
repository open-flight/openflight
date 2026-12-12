#!/usr/bin/env python3
"""Where the radar sees a resting ball, against the tee tape (#386).

The kiosk turns the tee tape into the trigger bin as
``round((tape + array depth) / bin)``. This script measures, per session, the
bin the radar actually puts the resting ball in, so the difference (the range
offset the 0.2 m self-trigger offset has been standing in for) can be read
off the data.

The ball's bin, per dump:

1. The ball detector's lock, when the session JSONL logged one.
2. Otherwise the resting ball itself: every channel averaged over the
   pre-impact frames (what stands still survives; the club moves) less the
   same average over the last frames that still cover the tee, when the ball
   has gone. Only the ball, and whatever else moved, is left in that
   difference. Each bin near the tee is put through the firmware's own angle
   estimator with the board's calibration, and the strongest peak within
   ``--max-lateral-m`` of the line to the tee and ``--max-height-m`` of the
   tee's height is the ball. That keeps out the golfer, who stands 6-9 bins
   past the tee well off to the side and high up on Max's 2026-12 shots and
   is the strongest static return there.

A dump that starts at or after impact (the 2026-11-01 studio dumps start
13-29 ms late) has no resting ball, and no peak clears ``--min-ratio``: it is
counted as "no ball", not guessed.

Tape, array depth and board calibration come from, in order: the command
line, the ``session_start`` entry of a ``session_*.jsonl`` beside the dumps,
then the defaults (ARRAY_DEPTH_M, the reference calibration). A labelled dump
(``<dump>.labels.json``) also reports its first labelled ball point, the
launch, which the estimate should sit at or just short of.

Usage::

    uv run python scripts/analysis/tee_range_offset.py ~/sessions/7iron_1_8m_tee
    uv run python scripts/analysis/tee_range_offset.py tests/radar/recordings \\
        --glob 'iwr6843_20260824_*.l3dump' --tape-m 1.524
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from openflight.iwr6843 import firmware_host as fw, firmware_replay as fr
from openflight.iwr6843.azimuth_check import StaticChannels
from openflight.iwr6843.board_calibration import BoardCalibration
from openflight.iwr6843.calibration import ARRAY_DEPTH_M, check_array_depth_m
from openflight.iwr6843.dump import parse_dump
from openflight.iwr6843.labels import load_labels
from openflight.iwr6843.monitor import SELF_TRIGGER_TEE_LEAD_BINS
from openflight.iwr6843.tracking import RANGE_SPAN_M, same_tx_loop_period_s

BIN_M = RANGE_SPAN_M / fr.DEFAULT_FFT_SIZE
REFERENCE_CALIBRATION = (
    Path(__file__).resolve().parents[2] / "config" / ("iwr6843_calibration_reference.json")
)
# Bins searched around the tape bin: the ball has been seen up to ~3 bins
# past it; the golfer from 6 bins past it.
SEARCH_SHORT_BINS = 3
SEARCH_LONG_BINS = 8
# Pre-impact frames dropped at the end of the pre window: the club is
# closest to the ball there and leaves a static residue of its own.
DEFAULT_REST_SKIP = 2
# Frames at the end of the last window covering the tee taken as "ball gone".
DEFAULT_GONE_FRAMES = 4
# Peak power over a low percentile of the searched bins that counts as a ball.
DEFAULT_MIN_RATIO = 4.0
FLOOR_PERCENTILE = 20
DEFAULT_MAX_LATERAL_M = 0.25
DEFAULT_MAX_HEIGHT_M = 0.20


@dataclass(frozen=True)
class Setup:
    """What a session's tape means in bins, and where it came from."""

    tape_m: float | None
    array_depth_m: float
    board: BoardCalibration
    source: str
    lock_bin: float | None = None  # the ball detector's locked bin, when logged

    @property
    def tape_bin(self) -> int | None:
        """The bin the kiosk computes for the ball (before lead and offset)."""
        if self.tape_m is None:
            return None
        return int(round((self.tape_m + self.array_depth_m) / BIN_M))

    @property
    def kiosk_trigger_bin(self) -> int | None:
        """``triggerCfg``'s bin at the kiosk's defaults (0.2 m offset)."""
        if self.tape_bin is None:
            return None
        from openflight.iwr6843.monitor import (  # pylint: disable=import-outside-toplevel
            SELF_TRIGGER_DEFAULT_OFFSET_M,
        )

        return (
            self.tape_bin
            - SELF_TRIGGER_TEE_LEAD_BINS
            + round(SELF_TRIGGER_DEFAULT_OFFSET_M / BIN_M)
        )


@dataclass(frozen=True)
class BallEstimate:
    """The resting ball in one dump, or why there is none."""

    name: str
    bin: float | None  # sub-bin, raw global bin (no range bias)
    ratio: float  # peak power over the span's FLOOR_PERCENTILE
    lateral_m: float | None
    height_m: float | None  # above the floor
    method: str  # "lock", "rest-gone", or "none: <why>"
    labelled_launch_bin: float | None = None


def _static(
    cube: np.ndarray, frames: list[int], first: int, count: int, n_tx: int
) -> StaticChannels:
    """Every channel averaged over ``frames`` and their loops (``azimuth_check.static_channels``
    over a chosen set of frames that share one window)."""
    chirps, n_rx = cube.shape[1], cube.shape[2]
    loops = chirps // n_tx
    stacked = cube[frames, :, :, :count].reshape(len(frames), loops, n_tx, n_rx, count)
    return StaticChannels(
        first,
        n_tx,
        n_rx,
        stacked.mean(axis=(0, 1)),
        same_tx_loop_period_s(n_tx) / n_tx,
    )


def rest_and_gone_frames(
    meta: dict,
    tape_bin: int,
    rest_skip: int = DEFAULT_REST_SKIP,
    gone: int = DEFAULT_GONE_FRAMES,
    short_bins: int = SEARCH_SHORT_BINS,
) -> tuple[list[int], list[int], tuple[int, int], tuple[int, int]] | None:
    """The pre-impact frames (frame 0's window, less the last ``rest_skip``) and
    the last ``gone`` frames of the last window that still covers the search
    span, with both windows; None when the dump has no such pair."""
    n = meta["n_frames"]
    windows = [fr.frame_window(meta, f) for f in range(n)]
    lo, hi = tape_bin - short_bins, tape_bin + SEARCH_LONG_BINS

    def covers(window: tuple[int, int]) -> bool:
        return window[0] <= lo and hi < window[0] + window[1]

    rest_window = windows[0]
    pre = [f for f in range(n) if windows[f] == rest_window]
    # The pre window is the leading run; later frames in the same window are post frames.
    run = [f for i, f in enumerate(pre) if f == i]
    rest = run[: max(0, len(run) - rest_skip)]
    covering = [f for f in range(len(run), n) if covers(windows[f])]
    if not rest or not covers(rest_window) or len(covering) < gone:
        return None
    last_window = windows[covering[-1]]
    tail = [f for f in covering if windows[f] == last_window][-gone:]
    if len(tail) < gone:
        return None
    return rest, tail, rest_window, last_window


def _position(lib, cal, channels: StaticChannels, global_bin: int) -> tuple[float, float] | None:
    """(lateral, height above the radar) of a static bin, golf frame, or None."""
    snap = fw.AngleSnapshot()
    lib.l3_angle_snapshot_init(ctypes.byref(snap), channels.n_tx, channels.n_rx)
    local = global_bin - channels.first_bin
    for tx in range(snap.ntx):
        for rx in range(snap.nrx):
            value = channels.values[tx, rx, local]
            snap.channel[tx * snap.nrx + rx] = fw.Cpx(float(value.real), float(value.imag))
    snap.lag1PhaseRad = 0.0
    snap.radialVelocityMps = 0.0
    snap.chirpPeriodS = channels.chirp_period_s
    obs = fw.AngleObs()
    if not lib.l3_angle_estimate(ctypes.byref(cal), ctypes.byref(snap), ctypes.byref(obs)):
        return None
    if not obs.azimuthValid:
        return None
    golf = fw.Vec3()
    lib.l3_frames_observe(
        ctypes.byref(cal), global_bin * BIN_M, obs.azimuthRad, obs.elevationRad, ctypes.byref(golf)
    )
    return float(golf.y), float(golf.z)


def pick_ball(
    power: np.ndarray,
    bins: np.ndarray,
    positions: dict[int, tuple[float, float] | None],
    *,
    ball_height_above_radar_m: float,
    min_ratio: float = DEFAULT_MIN_RATIO,
    max_lateral_m: float = DEFAULT_MAX_LATERAL_M,
    max_height_m: float = DEFAULT_MAX_HEIGHT_M,
) -> tuple[float | None, float, tuple[float, float] | None, str]:
    """The strongest local peak whose position fits a ball on the tee.

    ``power`` is per bin over ``bins`` (the search span). Returns the sub-bin
    centroid (peak and its neighbours), the peak's ratio to the span's floor,
    its position and the verdict. Pure, so it is tested without dumps.
    """
    # A low percentile, not the median: the golfer can fill half the span
    # (Max's iron shots: legs at 44-47 against a ball at ~40.5).
    floor = float(np.percentile(power, FLOOR_PERCENTILE)) or 1e-12
    order = np.argsort(power)[::-1]
    best_ratio = 0.0
    for index in order:
        ratio = float(power[index]) / floor
        best_ratio = max(best_ratio, ratio)
        if ratio < min_ratio:
            break
        left = power[index - 1] if index > 0 else -np.inf
        right = power[index + 1] if index + 1 < power.size else -np.inf
        if power[index] < left or power[index] < right:
            continue  # not a local peak
        position = positions.get(int(bins[index]))
        if position is None:
            continue
        lateral, height = position
        if abs(lateral) > max_lateral_m or abs(height - ball_height_above_radar_m) > max_height_m:
            continue
        lo, hi = max(0, index - 1), min(power.size, index + 2)
        weights = power[lo:hi]
        centroid = float(np.sum(bins[lo:hi] * weights) / np.sum(weights))
        return centroid, ratio, position, "rest-gone"
    if best_ratio < min_ratio:
        return None, best_ratio, None, f"none: no peak {min_ratio:g}x over the span"
    return None, best_ratio, None, "none: no peak where a ball on the tee would be"


def estimate_ball(path: Path, setup: Setup, lib, args) -> BallEstimate:
    """The resting ball's bin in one dump."""
    labels = load_labels(path)
    launch = float(labels.ball[0].range_bin) if labels is not None and labels.ball else None
    if setup.lock_bin is not None:
        return BallEstimate(path.name, setup.lock_bin, math.inf, None, None, "lock", launch)
    tape_bin = setup.tape_bin
    if tape_bin is None:
        return BallEstimate(path.name, None, 0.0, None, None, "none: no tape", launch)
    meta, cube = parse_dump(path.read_bytes())
    if meta["n_tx"] < 3:
        return BallEstimate(path.name, None, 0.0, None, None, "none: no azimuth (2 TX)", launch)
    short_bins = getattr(args, "search_short_bins", SEARCH_SHORT_BINS)
    split = rest_and_gone_frames(meta, tape_bin, args.rest_skip, args.gone_frames, short_bins)
    if split is None:
        return BallEstimate(path.name, None, 0.0, None, None, "none: no rest/gone frames", launch)
    rest_frames, gone_frames, rest_window, gone_window = split
    rest = _static(cube, rest_frames, *rest_window, meta["n_tx"])
    gone = _static(cube, gone_frames, *gone_window, meta["n_tx"])
    lo = tape_bin - short_bins
    hi = tape_bin + SEARCH_LONG_BINS
    bins = np.arange(lo, hi + 1)
    diff_values = (
        rest.values[:, :, lo - rest.first_bin : hi + 1 - rest.first_bin]
        - gone.values[:, :, lo - gone.first_bin : hi + 1 - gone.first_bin]
    )
    diff = StaticChannels(lo, rest.n_tx, rest.n_rx, diff_values, rest.chirp_period_s)
    power = np.sum(np.abs(diff_values) ** 2, axis=(0, 1))
    cal = fr._radar_cal(  # pylint: disable=protected-access
        lib, fr.ReplayConfig(tee_bin=tape_bin, **setup.board.replay_overrides())
    )
    ball_above_radar = setup.board.tee_ball_height_m - setup.board.radar_height_m
    if getattr(args, "angle_gate", True):
        positions = {int(b): _position(lib, cal, diff, int(b)) for b in bins}
    else:
        # Range only, for a board whose azimuth calibration is in doubt: every
        # bin passes the gate and the strongest difference peak is the ball.
        positions = {int(b): (0.0, ball_above_radar) for b in bins}
    centroid, ratio, position, verdict = pick_ball(
        power,
        bins,
        positions,
        ball_height_above_radar_m=ball_above_radar,
        min_ratio=args.min_ratio,
        max_lateral_m=args.max_lateral_m,
        max_height_m=args.max_height_m,
    )
    return BallEstimate(
        path.name,
        centroid,
        ratio,
        None if position is None else position[0],
        None if position is None else position[1] + setup.board.radar_height_m,
        verdict,
        launch,
    )


def _session_start(folder: Path) -> dict | None:
    for log in sorted(folder.glob("session_*.jsonl")):
        with open(log, encoding="utf-8") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("type") == "session_start":
                    return entry
    return None


def _board_from_dict(raw: dict) -> BoardCalibration:
    fields = {
        key: tuple(value) if isinstance(value, list) else value
        for key, value in raw.items()
        if key in BoardCalibration.__dataclass_fields__
    }
    return BoardCalibration(**fields)


def resolve_setup(folder: Path, args) -> Setup:
    """The command line, then the session log beside the dumps, then the defaults."""
    iwr = ((_session_start(folder) or {}).get("config") or {}).get("iwr6843") or {}
    sources = []
    tape = args.tape_m
    if tape is None and iwr.get("tee_slant_range_m") is not None:
        tape = float(iwr["tee_slant_range_m"])
        sources.append("tape:session")
    elif tape is not None:
        sources.append("tape:flag")
    depth = args.array_depth_m
    if depth is None and iwr.get("array_depth_m") is not None:
        depth = float(iwr["array_depth_m"])
        sources.append("depth:session")
    elif depth is None:
        depth = ARRAY_DEPTH_M
        sources.append("depth:default")
    if args.calibration is not None:
        board = BoardCalibration.from_file(args.calibration)
        sources.append("cal:flag")
    elif iwr.get("board_calibration"):
        board = _board_from_dict(iwr["board_calibration"])
        sources.append("cal:session")
    else:
        board = BoardCalibration.from_file(REFERENCE_CALIBRATION)
        sources.append("cal:reference")
    return Setup(tape, check_array_depth_m(depth), board, " ".join(sources))


@dataclass(frozen=True)
class SessionSummary:
    """One session's ball bins against its tape bin."""

    name: str
    setup: Setup
    estimates: tuple[BallEstimate, ...]

    @property
    def found(self) -> list[BallEstimate]:
        return [e for e in self.estimates if e.bin is not None]

    @property
    def ball_bin(self) -> float | None:
        found = self.found
        return statistics.median(e.bin for e in found) if found else None

    @property
    def spread(self) -> tuple[float, float] | None:
        found = self.found
        return (min(e.bin for e in found), max(e.bin for e in found)) if found else None

    @property
    def offset_m(self) -> float | None:
        """Radar range of the ball less (tape + array depth)."""
        if self.ball_bin is None or self.setup.tape_m is None:
            return None
        return self.ball_bin * BIN_M - (self.setup.tape_m + self.setup.array_depth_m)


def format_table(sessions: list[SessionSummary]) -> str:
    """One row per session; then the conclusion line."""
    lines = [
        "| Session | Tape (m) | Depth (m) | Tape bin | Kiosk trigger bin | Ball bin (median) | "
        "Ball - tape (bins) | Spread | Found | Offset (m) | Range bias in cal (m) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    offsets = []
    for s in sessions:
        ball = s.ball_bin
        tape_bin = s.setup.tape_bin
        spread = s.spread
        offset = s.offset_m
        if offset is not None:
            offsets.extend(
                e.bin * BIN_M - (s.setup.tape_m + s.setup.array_depth_m) for e in s.found
            )
        lines.append(
            "| "
            + " | ".join(
                [
                    s.name,
                    "-" if s.setup.tape_m is None else f"{s.setup.tape_m:.3f}",
                    f"{s.setup.array_depth_m:.3f}",
                    "-" if tape_bin is None else str(tape_bin),
                    "-" if s.setup.kiosk_trigger_bin is None else str(s.setup.kiosk_trigger_bin),
                    "-" if ball is None else f"{ball:.1f}",
                    "-" if ball is None or tape_bin is None else f"{ball - tape_bin:+.1f}",
                    "-" if spread is None else f"{spread[0]:.1f}-{spread[1]:.1f}",
                    f"{len(s.found)}/{len(s.estimates)}",
                    "-" if offset is None else f"{offset:+.3f}",
                    f"{s.setup.board.range_bias_m:.3f}",
                ]
            )
            + " |"
        )
    if offsets:
        med = statistics.median(offsets)
        q = np.percentile(offsets, [10, 90])
        lines.append("")
        lines.append(
            f"Conclusion: over {len(offsets)} balls the radar puts the resting ball "
            f"{med:+.3f} m ({med / BIN_M:+.1f} bins) past tape + array depth "
            f"(10-90%: {q[0]:+.3f} to {q[1]:+.3f} m); per session medians "
            + ", ".join(f"{s.offset_m:+.3f}" for s in sessions if s.offset_m is not None)
            + " m."
        )
    return "\n".join(lines)


def _per_dump(sessions: list[SessionSummary]) -> str:
    lines = ["", "Per dump:"]
    for s in sessions:
        for e in s.estimates:
            parts = [f"  {s.name:28s} {e.name:44s} {e.method:42s} ratio {e.ratio:6.1f}"]
            if e.bin is not None:
                parts.append(f"bin {e.bin:5.1f}")
            if e.lateral_m is not None:
                parts.append(f"lat {e.lateral_m:+.2f} m h {e.height_m:+.2f} m")
            if e.labelled_launch_bin is not None:
                parts.append(f"labelled launch {e.labelled_launch_bin:.1f}")
            lines.append(" ".join(parts))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="+", type=Path, help="session folders or .l3dump files")
    parser.add_argument("--glob", default="*.l3dump", help="dump pattern inside a folder")
    parser.add_argument("--tape-m", type=float, help="tee tape from the enclosure front, m")
    parser.add_argument("--array-depth-m", type=float, help="array depth behind the front, m")
    parser.add_argument("--calibration", type=Path, help="board calibration JSON")
    parser.add_argument("--rest-skip", type=int, default=DEFAULT_REST_SKIP)
    parser.add_argument("--gone-frames", type=int, default=DEFAULT_GONE_FRAMES)
    parser.add_argument("--min-ratio", type=float, default=DEFAULT_MIN_RATIO)
    parser.add_argument("--max-lateral-m", type=float, default=DEFAULT_MAX_LATERAL_M)
    parser.add_argument("--max-height-m", type=float, default=DEFAULT_MAX_HEIGHT_M)
    parser.add_argument(
        "--search-short-bins",
        type=int,
        default=SEARCH_SHORT_BINS,
        help="bins searched short of the tape bin (a post window that starts near the tape)",
    )
    parser.add_argument(
        "--no-angle-gate",
        dest="angle_gate",
        action="store_false",
        help="range only: for a board whose azimuth calibration is in doubt",
    )
    parser.add_argument("--per-dump", action="store_true", help="list every dump's estimate")
    args = parser.parse_args(argv)

    groups: dict[Path, list[Path]] = defaultdict(list)
    for path in args.paths:
        if path.is_dir():
            for dump in sorted(path.rglob(args.glob)):
                groups[dump.parent].append(dump)
        else:
            groups[path.parent].append(path)
    if not groups:
        print("no dumps found", file=sys.stderr)
        return 1
    lib = fr._default_library()  # pylint: disable=protected-access
    sessions = []
    for folder, dumps in sorted(groups.items()):
        setup = resolve_setup(folder, args)
        estimates = tuple(estimate_ball(d, setup, lib, args) for d in dumps)
        sessions.append(SessionSummary(folder.name, setup, estimates))
    print(format_table(sessions))
    if args.per_dump:
        print(_per_dump(sessions))
    return 0


if __name__ == "__main__":
    sys.exit(main())
