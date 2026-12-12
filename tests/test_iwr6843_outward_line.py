"""Tests for the #425 no-ball prototype, openflight.iwr6843.outward_line."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from openflight.iwr6843.dump import parse_dump
from openflight.iwr6843.dump_viewer import bin_width_m, frame_maps
from openflight.iwr6843.outward_line import (
    OutwardLineCfg,
    OutwardVerdict,
    best_outward_line,
    no_ball,
    no_ball_decision,
    ops_ball_fits,
    parse_outward_reply,
)

BIN_M = 6.0 / 128
PERIOD_S = 0.002
TEE = 34
BIN0 = 20
N_FRAMES, N_BINS = 24, 60
FLOOR_DB = 60.0
RECORDINGS = Path(__file__).parent / "radar" / "recordings" / "golfer_2026-09"


def scene(seed: int = 0) -> np.ndarray:
    """A noise floor with a little jitter, frames x bins from BIN0."""
    rng = np.random.default_rng(seed)
    return FLOOR_DB + rng.normal(0.0, 0.5, (N_FRAMES, N_BINS))


def draw(grid, first_frame, start_bin, bins_per_frame, db, last_bin=None):
    for frame in range(first_frame, N_FRAMES):
        b = int(round(start_bin + bins_per_frame * (frame - first_frame)))
        if last_bin is not None and b > last_bin:
            b = last_bin
        col = b - BIN0
        if 0 <= col < N_BINS:
            grid[frame, col] = FLOOR_DB + db


def line(grid, cfg=None):
    return best_outward_line(grid, BIN0, TEE, PERIOD_S, BIN_M, cfg)


def test_a_ball_leaving_the_tee_is_found_at_its_speed():
    grid = scene()
    speed_mps = 45.0
    draw(grid, 10, TEE + 3, speed_mps * PERIOD_S / BIN_M, 8.0)
    found = line(grid)
    assert found.found and not no_ball(found)
    assert found.score_db > 6.0
    assert 10 <= found.first_frame <= 13  # later starts on the same line tie
    assert found.bins_per_frame * BIN_M / PERIOD_S == pytest.approx(speed_mps, abs=3.0)


def test_only_still_returns_is_no_ball():
    grid = scene()
    grid[:, (TEE + 2 - BIN0) : (TEE + 8 - BIN0)] += 25.0  # the golfer, every frame
    assert no_ball(line(grid))


def test_a_follow_through_that_stops_short_of_a_metre_is_no_ball():
    grid = scene()
    # Fast outward, but it stops 0.5 m past the tee and stays there.
    draw(grid, 8, TEE + 1, 1.5, 15.0, last_bin=TEE + int(0.5 / BIN_M))
    assert no_ball(line(grid))


def test_a_mover_slower_than_a_chip_is_no_ball():
    grid = scene()
    draw(grid, 0, TEE + 2, 5.0 * PERIOD_S / BIN_M, 15.0)  # 5 m/s: someone walking
    assert no_ball(line(grid))


def test_a_weak_line_under_the_threshold_is_no_ball_and_the_threshold_is_the_cfg():
    grid = scene()
    draw(grid, 10, TEE + 3, 2.0, 2.0)
    found = line(grid)
    assert found.found and no_ball(found)
    assert not no_ball(found, OutwardLineCfg(threshold_db=1.0))


def test_frames_outside_the_window_are_skipped_not_scored():
    grid = scene()
    draw(grid, 10, TEE + 3, 2.0, 8.0)
    grid[:5, :] = np.nan  # those frames' windows did not reach these bins
    assert not no_ball(line(grid))


@pytest.mark.parametrize(
    ("grid", "period", "width"),
    [
        (np.empty((0, 0)), PERIOD_S, BIN_M),
        (np.zeros((4, 4)), 0.0, BIN_M),
        (np.zeros(4), PERIOD_S, BIN_M),
    ],
)
def test_bad_input_finds_no_line(grid, period, width):
    found = best_outward_line(grid, BIN0, TEE, period, width)
    assert not found.found and no_ball(found)


@pytest.mark.parametrize(
    ("ball", "club", "fits"),
    [
        (50.0, 36.0, True),
        (36.0, 36.0, True),
        (20.0, 30.0, False),  # slower than the club
        (60.0, 30.0, True),  # smash 2.0: the club misread low
        (86.8, 38.0, True),  # the studio's 2.28 driver
        (75.0, 30.0, False),  # smash 2.5
        (8.1, None, True),  # a chip too slow for the radar
        (14.9, 30.0, True),
        (15.0, 30.0, False),
        (None, 30.0, False),
        (0.0, 30.0, False),
        (50.0, None, False),
        (50.0, 0.0, False),
    ],
)
def test_the_ops_fallback_needs_a_ball_that_fits_the_club(ball, club, fits):
    assert ops_ball_fits(ball, club) is fits


def _recorded(name: str):
    meta, cube = parse_dump((RECORDINGS / name).read_bytes())
    maps = frame_maps(meta, cube)
    period_s = float(meta["frame_period_us"]) * 1e-6
    return best_outward_line(
        np.array(maps["mti_db"], dtype=float), int(maps["bin0"]), TEE, period_s, bin_width_m()
    )


def test_a_labelled_real_shot_is_not_no_ball():
    """20260916_184825_002: the label's ball leaves at frame 9 and runs to bin 87."""
    assert not no_ball(_recorded("iwr6843_20260916_184825_011_002.l3dump"))


@pytest.mark.parametrize(
    "name", ["iwr6843_20260919_175322_538_010.l3dump", "iwr6843_20260919_184719_965_001.l3dump"]
)
def test_labelled_swings_without_a_ball_are_no_ball(name):
    assert no_ball(_recorded(name))


_NO_BALL = OutwardVerdict(ready=True, no_ball=True, score_db=0.8, shot_id=5, cost_us=41000)
_BALL = OutwardVerdict(ready=True, no_ball=False, score_db=9.5, shot_id=5, cost_us=41000)
_NOT_READY = OutwardVerdict(ready=False, why="freeze")


@pytest.mark.parametrize(
    ("verdict", "ball", "club", "fits", "practice"),
    [
        (_NO_BALL, 60.0, 20.0, False, True),  # smash 3.0: does not fit
        (_NO_BALL, 50.0, None, False, True),  # one speed only, fast enough to see
        (_NO_BALL, 50.0, 36.0, True, False),  # the OPS ball fits: kept
        (_NO_BALL, 10.0, None, True, False),  # too slow for the radar: kept
        (_BALL, 60.0, 20.0, False, False),  # the board saw a ball leave
        (_NOT_READY, 60.0, 20.0, False, False),  # no verdict yet keeps the shot
    ],
)
def test_a_practice_swing_needs_the_board_and_the_ops_to_agree(verdict, ball, club, fits, practice):
    decision = no_ball_decision(verdict, ball, club)
    assert decision["ops_ball_fits"] is fits
    assert decision["practice_swing"] is practice
    assert decision["verdict"] == verdict.to_dict()


def test_no_verdict_no_decision():
    assert no_ball_decision(None, 60.0, 20.0) is None


def test_a_garbled_number_in_the_boards_reply_reads_as_unknown():
    verdict = parse_outward_reply("outward no_ball=0 score=4.x frame=3 bin=? ready=1 shot=1 us=9\n")
    assert verdict.ready and verdict.no_ball is False
    assert verdict.score_db is None and verdict.start_bin is None
    assert verdict.first_frame == 3 and verdict.shot_id == 1


def test_a_reply_without_the_line_is_none():
    assert parse_outward_reply("Done\nl3dump:/>") is None
