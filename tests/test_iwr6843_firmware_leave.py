"""Tests for the IWR6843 ball-leave fallback, firmware/iwr6843/l3_leave.c.

When the club rules miss (the club unseen before launch), the ball leaving
still fires the self-trigger. Before impact the band hides the ball, so the
first return to stand beyond the band's far edge, starting close to it and
stepping outward at ball speed on the next frame, is the ball: on every
labelled swing the ball goes first and the club follows 1-10 frames later.
Impact is dated by running that line back to the ball's rest bin.

The step alone fired on returns that were not the ball (#426), so it starts
a candidate, and the rule fires once the candidate is seen again going on:
see "seen again" below. The step's own tests run with that turned off
(``step_rule``).

The returns it watches are its own (l3_leave_targets): the trigger's floor is
learned where the club swings through, and the leaving ball stands at only
0.4-1.2 times it, so the rule reads the bins beyond the band against their
own median instead.
"""

from __future__ import annotations

import ctypes

import pytest

from openflight.iwr6843 import firmware_host as fw
from openflight.iwr6843.self_trigger import CLUB_MIN_POINTS_RANGE, check_leave_confirm

WHY = {name: index for index, name in enumerate(fw.LEAVE_WHY_NAMES)}
BIN_M = 6.0 / 128
FRAME_US = 3000
EDGE = 46.0  # the band's far edge
ORIGIN = 43.0  # the ball's rest bin, the band's centre


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_host"))


def leave(lib, **overrides) -> fw.Leave:
    cfg = fw.LeaveCfg()
    lib.l3_leave_cfg_defaults(ctypes.byref(cfg))
    cfg.binWidthM = BIN_M
    for name, value in overrides.items():
        setattr(cfg, name, value)
    out = fw.Leave()
    lib.l3_leave_init(ctypes.byref(out), ctypes.byref(cfg))
    return out


def step_rule(lib, **overrides) -> fw.Leave:
    """The rule firing on the step itself, as before #426 (confirmFrames 0)."""
    return leave(lib, confirmFrames=0, **overrides)


def frame(lib, state, frame_index: int, *bins: float, club: bool = True) -> int:
    """One frame's targets at the given global bins, stamped frame_index * FRAME_US;
    ``club``: the club track is approaching on this frame."""
    targets = (fw.TargetObs * max(1, len(bins)))()
    for i, value in enumerate(bins):
        targets[i].rangeBin = value
        targets[i].peakBin = int(value)
        targets[i].timestampUs = frame_index * FRAME_US
    return lib.l3_leave_update(
        ctypes.byref(state), targets, len(bins), EDGE, ORIGIN, 1 if club else 0
    )


def bins_per_frame(mps: float) -> float:
    return mps * FRAME_US * 1e-6 / BIN_M


def test_defaults(lib):
    cfg = leave(lib).cfg
    assert cfg.startBins == pytest.approx(4.0)
    # A return jittering beyond a band short of the ball walked out at 20.3 m/s.
    assert cfg.minSpeedMps == pytest.approx(22.0)
    assert cfg.maxSpeedMps == pytest.approx(90.0)
    assert cfg.snr == pytest.approx(6.0)
    assert cfg.clubHoldFrames == 10


# --- the returns the rule watches ---------------------------------------------


def window(values: dict[int, float], first: int = 30, count: int = 40, noise: float = 1.0):
    """Whole-window observations, global bins first..first+count, the peak
    statistic ``noise`` everywhere but ``values`` (global bin -> peak)."""
    obs = (fw.BinObs * count)()
    for i in range(count):
        value = values.get(first + i, noise)
        obs[i].energy = obs[i].peak = obs[i].loop0 = value
    return obs


def peak_params(snr: float = 1.0) -> fw.ObsParams:
    params = fw.ObsParams()
    params.stat, params.snr, params.loopPeriodS, params.subBin = fw.STAT_PEAK, snr, 1e-4, 0
    return params


def leave_targets(lib, state, obs, *, first: int = 30, edge: float = EDGE, params=None):
    out = (fw.TargetObs * fw.OBS_MAX_TARGETS)()
    n = lib.l3_leave_targets(
        ctypes.byref(state),
        ctypes.byref(params or peak_params()),
        obs,
        first,
        len(obs),
        7,
        21_000,
        edge,
        out,
        fw.OBS_MAX_TARGETS,
        None,
    )
    return [out[i] for i in range(n)]


def test_a_return_beyond_the_edge_well_over_the_stretch_median_is_a_target(lib):
    state = leave(lib)
    found = leave_targets(lib, state, window({50: 10.0}))
    assert [t.peakBin for t in found] == [50]
    assert found[0].timestampUs == 21_000 and found[0].frame == 7


def test_the_floor_is_the_stretch_beyond_the_edge_not_the_whole_window(lib):
    """The club and the ball's ridge short of the edge, however strong, do not
    raise it: the ball at 7x the far noise stands out."""
    state = leave(lib)
    found = leave_targets(lib, state, window({36: 500.0, 44: 300.0, 45: 300.0, 50: 7.0}))
    assert [t.peakBin for t in found] == [50]


def test_a_return_under_snr_times_the_median_is_not_a_target(lib):
    state = leave(lib)
    assert leave_targets(lib, state, window({50: 5.5})) == []


def test_nothing_on_or_short_of_the_edge_is_a_target(lib):
    state = leave(lib)
    assert leave_targets(lib, state, window({40: 50.0, 46: 50.0})) == []


def test_the_trigger_snr_does_not_set_the_threshold(lib):
    """params carries the statistic; the rule's own snr sets the threshold."""
    state = leave(lib)
    found = leave_targets(lib, state, window({50: 7.0}), params=peak_params(snr=12.0))
    assert [t.peakBin for t in found] == [50]


def test_too_few_bins_beyond_the_edge_give_no_targets(lib):
    """Five bins cannot make a median: a window ending just past the band."""
    state = leave(lib)
    assert leave_targets(lib, state, window({49: 50.0}, first=20, count=32), first=20) == []


def test_a_step_at_a_balls_speed_fires_on_its_frame_dated_back_to_the_rest_bin(lib):
    state = step_rule(lib)
    assert frame(lib, state, 10, 47.0) == 0
    assert state.why == WHY["started"]
    assert frame(lib, state, 11, 49.8) == 1
    assert state.why == WHY["fired"] and state.fired == 1
    # 2.8 bins a frame: the line reaches 43.0 (4 bins short of 47.0) 4/2.8 frames before frame 10.
    assert state.impactTimestampUs == pytest.approx(30_000 - 4.0 / 2.8 * FRAME_US, abs=1)
    assert state.speedMps == pytest.approx(2.8 * BIN_M / (FRAME_US * 1e-6), rel=1e-4)


def test_the_nearest_return_beyond_the_edge_starts_it_and_any_return_at_ball_speed_fires(lib):
    """The club, still short of the band, and far clutter do not matter."""
    state = step_rule(lib)
    frame(lib, state, 10, 38.0, 47.0, 70.0)
    assert state.startBin == pytest.approx(47.0)
    assert frame(lib, state, 11, 39.0, 70.0, 50.0) == 1


def test_a_first_return_far_beyond_the_edge_does_not_start(lib):
    state = step_rule(lib)
    assert frame(lib, state, 10, EDGE + 4.5) == 0
    assert state.why == WHY["far"]
    assert frame(lib, state, 11, EDGE + 4.5 + 2.8) == 0
    assert state.fired == 0


@pytest.mark.parametrize("mps", [0.0, 5.0, 18.0])
def test_a_standing_or_slow_return_does_not_fire(lib, mps):
    """A standing return beyond the ball, a walker, the club's slow follow-through."""
    state = step_rule(lib)
    frame(lib, state, 10, 47.0)
    assert frame(lib, state, 11, 47.0 + bins_per_frame(mps)) == 0
    assert state.fired == 0 and state.why == WHY["slow"]


def test_a_return_moving_inward_does_not_fire(lib):
    state = step_rule(lib)
    frame(lib, state, 10, 48.0)
    assert frame(lib, state, 11, 46.5) == 0
    assert state.fired == 0


def test_a_step_faster_than_any_ball_does_not_fire(lib):
    state = step_rule(lib)
    frame(lib, state, 10, 47.0)
    assert frame(lib, state, 11, 47.0 + bins_per_frame(95.0)) == 0
    assert state.fired == 0


def test_a_slow_step_restarts_from_the_newest_return(lib):
    state = step_rule(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 47.2)  # slow: restarts at 47.2
    assert state.startBin == pytest.approx(47.2)
    assert frame(lib, state, 12, 50.0) == 1


def test_a_frame_with_nothing_beyond_the_edge_forgets_the_start(lib):
    state = step_rule(lib)
    frame(lib, state, 10, 47.0)
    assert frame(lib, state, 11, 40.0) == 0
    assert state.why == WHY["idle"] and state.started == 0
    assert frame(lib, state, 12, 52.6) == 0, "far from the edge: not a new start"


def test_nothing_on_the_band_edge_or_short_of_it_counts(lib):
    state = step_rule(lib)
    frame(lib, state, 10, EDGE)
    assert state.why == WHY["idle"]


def test_fires_once_until_rearmed_and_rearm_keeps_counters_and_config(lib):
    state = step_rule(lib, startBins=3.0)
    frame(lib, state, 10, 47.0)
    assert frame(lib, state, 11, 49.8) == 1
    assert frame(lib, state, 12, 52.6) == 0, "fired: later frames are ignored"
    lib.l3_leave_rearm(ctypes.byref(state))
    assert state.fired == 0 and state.started == 0 and state.impactTimestampUs == 0
    assert state.counters[WHY["fired"]] == 1
    assert state.cfg.startBins == pytest.approx(3.0)


def test_why_names_and_format(lib):
    assert fw.LEAVE_WHY_NAMES == (
        "none",
        "noclub",
        "idle",
        "far",
        "stood",
        "started",
        "slow",
        "fired",
        "confirming",
        "unconfirmed",
    )
    for index, name in enumerate(fw.LEAVE_WHY_NAMES):
        assert lib.l3_leave_why_name(index).decode() == name
    assert lib.l3_leave_why_name(99).decode() == "?"
    state = step_rule(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    text = fw.c_text(lib.l3_leave_format, ctypes.byref(state), cap=240)
    assert text == (
        "leave fired=1 why=fired start=47.00 speed=43.75 t=25714 fired_n=1 points=2 "
        "unconfirmed_n=0 confirmFrames=0 confirmHits=0 confirmBins=1.50 confirmSnr=4.00"
    )


# --- only after a swing ------------------------------------------------------
#
# A ball leaves right after the club's approach: on the rescued swings 5-8
# frames after the club was last seen. Without that, noise peaks over a quiet
# stretch's median, or clutter beyond a band that is not on the ball, can step
# outward at a ball's speed (the 2026-08-24 captures at tee 38 fired on frame 1).


def test_nothing_fires_without_a_club_approach(lib):
    state = step_rule(lib)
    assert frame(lib, state, 10, 47.0, club=False) == 0
    assert state.why == WHY["noclub"] and state.started == 0
    assert frame(lib, state, 11, 49.8, club=False) == 0


def test_a_club_approach_holds_the_rule_armed_for_clubHoldFrames(lib):
    state = step_rule(lib)
    frame(lib, state, 1, club=True)  # the club, approaching; nothing beyond the edge
    frame(lib, state, 9, 47.0, club=False)  # 8 frames on: still held
    assert state.why == WHY["started"]
    assert frame(lib, state, 10, 49.8, club=False) == 1


def test_the_hold_runs_out(lib):
    state = step_rule(lib)
    frame(lib, state, 1, club=True)
    for index in range(2, 12):
        frame(lib, state, index, club=False)
    assert state.why == WHY["noclub"]
    frame(lib, state, 12, 47.0, club=False)
    assert frame(lib, state, 13, 49.8, club=False) == 0


def test_rearm_forgets_the_club(lib):
    state = step_rule(lib)
    frame(lib, state, 1, club=True)
    lib.l3_leave_rearm(ctypes.byref(state))
    frame(lib, state, 2, 47.0, club=False)
    assert state.why == WHY["noclub"]


# --- the club near the ball ----------------------------------------------------
#
# Approaching is not enough: the band starts centred on the configured tee
# until its noise map finds the ball's ridge, and a ridge left beyond its edge
# jitters outward while the club is still on its downswing (the 2026-08-24
# captures at tee 38 fired at frame 3, launch at 8). The ball leaves only once
# the club has reached it: on the rescued swings the club was last seen 4-7.4
# bins short of the band's near edge.

LO = 40.0  # the band's near edge


def club_near(lib, active: bool, count: int, newest_bin: float) -> int:
    state = leave(lib)
    return lib.l3_leave_club_near(
        ctypes.byref(state.cfg), 1 if active else 0, count, newest_bin, LO
    )


def test_the_default_near_distance(lib):
    assert leave(lib).cfg.clubNearBins == pytest.approx(10.0)


@pytest.mark.parametrize(
    ("active", "count", "newest", "near"),
    [
        (True, 2, LO - 10.0, 1),  # at the limit
        (True, 5, LO - 4.0, 1),
        (True, 5, LO - 10.5, 0),  # still on its downswing
        (True, 1, LO - 2.0, 0),  # an acquisition, not an approach
        (False, 5, LO - 2.0, 0),  # no track
        (True, 5, LO + 1.0, 1),  # at or past the edge counts
    ],
)
def test_the_club_is_near_the_ball_when_an_approach_is_within_clubNearBins(
    lib, active, count, newest, near
):
    assert club_near(lib, active, count, newest) == near


# --- a start is something new ----------------------------------------------------
#
# With the tee set short of the ball (2026-08-24 at tee 38: band 36-41, ball at
# 43-45) the ball's standing ridge lies beyond the band's edge and jitters a
# bin or so a frame: it fired 2-5 frames before impact. A start from nothing
# must be a return with nothing within newBins of it on the frame before.


def test_the_default_new_distance(lib):
    assert leave(lib).cfg.newBins == pytest.approx(1.0)


def test_a_return_that_stood_near_itself_on_the_last_frame_does_not_start(lib):
    """The frame before is remembered even while the rule is not armed."""
    state = step_rule(lib)
    frame(lib, state, 8, 47.0, club=False)
    assert state.why == WHY["noclub"]
    frame(lib, state, 9, 47.3)
    assert state.why == WHY["stood"] and state.started == 0
    frame(lib, state, 10, 48.1)  # jittered 0.8 bins: still stood
    assert state.why == WHY["stood"]


def test_a_return_clear_of_everything_on_the_last_frame_starts(lib):
    state = step_rule(lib)
    frame(lib, state, 8, 47.0, club=False)
    frame(lib, state, 9, 48.2)
    assert state.why == WHY["started"]


def test_a_ball_leaving_the_ridge_is_new_and_fires(lib):
    state = step_rule(lib)
    frame(lib, state, 9, 44.0)  # the ridge, inside the band
    frame(lib, state, 10, 46.8)  # just beyond the edge, nothing near it before
    assert state.why == WHY["started"]
    assert frame(lib, state, 11, 49.6) == 1


# --- the ball's two points, for the tracker ------------------------------------


def test_a_fire_keeps_its_two_targets_for_the_ball_tracker(lib):
    """l3_ball_track_seed starts the flight from them (the tracker cannot start
    on the ball 4-6 bins out after this late fire)."""
    state = step_rule(lib)
    frame(lib, state, 10, 38.0, 47.0)
    assert frame(lib, state, 11, 39.0, 49.8) == 1
    assert state.points == 2
    first, second = state.point[0], state.point[1]
    assert (first.rangeBin, first.timestampUs) == (pytest.approx(47.0), 30_000)
    assert (second.rangeBin, second.timestampUs) == (pytest.approx(49.8), 33_000)
    assert lib.l3_leave_seed_points(ctypes.byref(state)) == 2


def test_a_restart_keeps_the_newest_start_target(lib):
    state = step_rule(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 47.2)
    assert state.points == 1
    assert state.point[0].rangeBin == pytest.approx(47.2)
    assert state.point[0].timestampUs == 33_000
    assert lib.l3_leave_seed_points(ctypes.byref(state)) == 0, "a start is not a ball yet"


# --- seen again (#426) ---------------------------------------------------------
#
# The step alone fired 43 wrong or rejected triggers on firmware 1.0.5 and 1.0.6
# (23-69 ms early, and in the backswing): a ridge beside the band and a noise peak make
# a step at a ball's speed. A ball keeps going. So the step starts a candidate
# and the rule fires when confirmHits of the next confirmFrames frames hold a
# return that carries it on.


def test_the_confirmation_defaults(lib):
    cfg = leave(lib).cfg
    assert (cfg.confirmFrames, cfg.confirmHits) == (3, 2)
    assert cfg.confirmBins == pytest.approx(1.5)
    # The ball two to four frames out stood at 3.7-7.3 times the median.
    assert cfg.confirmSnr == pytest.approx(4.0)


def test_a_ball_seen_on_the_two_frames_after_its_step_fires_on_the_second(lib):
    state = leave(lib)
    assert frame(lib, state, 10, 47.0) == 0
    assert frame(lib, state, 11, 49.8) == 0
    assert state.why == WHY["confirming"] and state.confirming == 1
    assert frame(lib, state, 12, 52.6) == 0
    assert state.why == WHY["confirming"]
    assert frame(lib, state, 13, 55.4) == 1
    assert state.why == WHY["fired"] and state.fired == 1 and state.confirming == 0
    assert state.speedMps == pytest.approx(2.8 * BIN_M / (FRAME_US * 1e-6), rel=1e-4)
    # The line through the flight points reaches 43.0 6.8/2.8 frames before frame 11.
    assert state.impactTimestampUs == pytest.approx(33_000 - 6.8 / 2.8 * FRAME_US, abs=1)


def test_the_four_points_it_was_confirmed_on_are_kept_for_the_ball_tracker(lib):
    state = leave(lib)
    for index, value in enumerate((47.0, 49.8, 52.6, 55.4), start=10):
        frame(lib, state, index, 38.0, value)
    assert lib.l3_leave_seed_points(ctypes.byref(state)) == 4
    assert [state.point[i].rangeBin for i in range(4)] == pytest.approx([47.0, 49.8, 52.6, 55.4])
    assert [state.point[i].timestampUs for i in range(4)] == [30_000, 33_000, 36_000, 39_000]


def test_a_step_that_is_not_seen_again_is_dropped(lib):
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    assert frame(lib, state, 12) == 0
    assert state.why == WHY["confirming"], "one frame without it is allowed"
    assert frame(lib, state, 13) == 0
    assert state.why == WHY["unconfirmed"]
    assert state.fired == 0 and state.confirming == 0 and state.started == 0
    assert state.counters[WHY["unconfirmed"]] == 1
    assert lib.l3_leave_seed_points(ctypes.byref(state)) == 0


def test_one_frame_without_the_ball_does_not_drop_it(lib):
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    frame(lib, state, 12)
    assert frame(lib, state, 13, 55.4) == 0
    assert frame(lib, state, 14, 58.2) == 1


def test_a_return_that_stays_where_the_step_was_does_not_carry_it_on(lib):
    """The ridge again, a bin on: the 2026-12-25 early fires."""
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    frame(lib, state, 12, 49.9)
    assert frame(lib, state, 13, 50.3) == 0
    assert state.why == WHY["unconfirmed"]


def test_a_slow_line_is_not_kept_by_a_return_creeping_out(lib):
    """At 2 ms frames a 22 m/s line moves under a bin a frame: within
    confirmBins of it is not enough, the return must go on by at least half
    of what the line says."""
    state = leave(lib)
    step = bins_per_frame(23.0)  # ~1.5 bins
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 47.0 + step)
    frame(lib, state, 12, 47.0 + step + 0.4 * step)
    assert frame(lib, state, 13, 47.0 + step + 0.8 * step) == 0
    assert state.why == WHY["unconfirmed"]


def test_the_first_return_after_the_step_may_be_ahead_of_the_line(lib):
    """The start is the ball at rest for part of its frame, or its ridge past
    the band's edge: start to step read 1.9 bins a frame on a ball that then
    flew 3.4 (20260809_114048). Its line is then the flight points'."""
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 48.9)
    assert frame(lib, state, 12, 52.3) == 0
    assert state.why == WHY["confirming"] and state.confirmHit == 1
    assert state.speedMps == pytest.approx(3.4 * BIN_M / (FRAME_US * 1e-6), rel=1e-4)
    assert frame(lib, state, 13, 55.7) == 1
    assert state.impactTimestampUs == pytest.approx(33_000 - 5.9 / 3.4 * FRAME_US, abs=1)


def test_a_return_behind_the_line_does_not_carry_it_on(lib):
    """A ball does not slow by more than confirmBins in a frame."""
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 50.5)  # 3.5 bins a frame: the line is at 54.0 on frame 12
    frame(lib, state, 12, 52.3)  # went on by 1.8, over half of 3.5, but 1.7 behind
    assert state.confirmHit == 0
    assert frame(lib, state, 13) == 0
    assert state.why == WHY["unconfirmed"]


def test_once_the_line_is_the_flights_a_return_ahead_of_it_does_not_count(lib):
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    frame(lib, state, 12, 52.6)  # joins: the line is 2.8 bins a frame from 49.8
    assert frame(lib, state, 13, 57.2) == 0, "1.8 ahead of 55.4"
    assert state.why == WHY["confirming"] and state.confirmHit == 1
    assert frame(lib, state, 14, 58.2) == 1


def test_a_return_faster_than_any_ball_from_the_newest_point_does_not_count(lib):
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    frame(lib, state, 12, 49.8 + bins_per_frame(95.0))
    assert state.confirmHit == 0


def test_the_return_nearest_the_line_joins(lib):
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    frame(lib, state, 12, 51.5, 52.5, 54.9)
    assert state.point[2].rangeBin == pytest.approx(52.5)


def test_a_candidate_is_seen_through_after_the_club_hold_runs_out(lib):
    state = leave(lib, clubHoldFrames=3)
    frame(lib, state, 1, club=True)
    frame(lib, state, 10, 47.0, club=False)
    frame(lib, state, 11, 49.8, club=False)
    assert state.clubHold == 1
    assert frame(lib, state, 12, 52.6, club=False) == 0
    assert state.clubHold == 0 and state.why == WHY["confirming"]
    assert frame(lib, state, 13, 55.4, club=False) == 1


def test_where_the_candidate_is_expected_is_reported_while_it_waits(lib):
    """The board aims the stretch it reads at it (l3_scan_leave_follow)."""
    state = leave(lib)
    expected = ctypes.c_float(-1.0)
    frame(lib, state, 10, 47.0)
    assert lib.l3_leave_expected(ctypes.byref(state), 33_000, ctypes.byref(expected)) == 0
    assert expected.value == pytest.approx(-1.0), "untouched"
    frame(lib, state, 11, 48.9)
    assert lib.l3_leave_expected(ctypes.byref(state), 36_000, ctypes.byref(expected)) == 1
    assert expected.value == pytest.approx(47.0 + 2 * 1.9, abs=1e-3)
    frame(lib, state, 12, 52.3)  # the line now runs from the step
    assert lib.l3_leave_expected(ctypes.byref(state), 39_000, ctypes.byref(expected)) == 1
    assert expected.value == pytest.approx(48.9 + 2 * 3.4, abs=1e-3)
    frame(lib, state, 13, 55.7)
    assert state.fired == 1
    assert lib.l3_leave_expected(ctypes.byref(state), 42_000, ctypes.byref(expected)) == 0


def test_a_waiting_candidate_reads_weaker_returns(lib):
    """Beside a line a return at confirmSnr is the ball; from nothing it takes snr."""
    state = leave(lib)
    weak = window({52: 4.5})
    assert leave_targets(lib, state, weak) == []
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    assert [t.peakBin for t in leave_targets(lib, state, weak)] == [52]
    assert leave_targets(lib, state, window({52: 3.5})) == []


def test_a_waiting_candidate_starts_the_flight_when_a_club_rule_fires_first(lib):
    """The club rule's fire ends the frames it would have been seen again on:
    its start and step are offered as the ball (three labelled swings lost
    their ball without)."""
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    assert state.fired == 0
    assert lib.l3_leave_seed_points(ctypes.byref(state)) == 2


def test_rearm_forgets_a_waiting_candidate(lib):
    state = leave(lib)
    frame(lib, state, 10, 47.0)
    frame(lib, state, 11, 49.8)
    lib.l3_leave_rearm(ctypes.byref(state))
    assert state.confirming == 0 and state.points == 0
    assert lib.l3_leave_seed_points(ctypes.byref(state)) == 0


def test_the_confirmation_is_held_to_what_the_state_can_keep(lib):
    cfg = leave(lib, confirmFrames=20, confirmHits=5).cfg
    assert (cfg.confirmFrames, cfg.confirmHits) == (fw.LEAVE_MAX_CONFIRM_FRAMES, 2)
    assert leave(lib, confirmFrames=1, confirmHits=2).cfg.confirmHits == 1
    assert step_rule(lib).cfg.confirmHits == 0


# --- set on a running board ("trackCfg leave", #491) ----------------------------
#
# If the confirmation loses real shots on a rig, the board goes back to the
# step alone without another image. The values left out take the defaults, so
# a line that names only the frames cannot leave an older, smaller hit count
# behind.


def confirm(lib, *values: float, cfg: fw.LeaveCfg | None = None) -> tuple[int, fw.LeaveCfg]:
    if cfg is None:
        cfg = fw.LeaveCfg()
        lib.l3_leave_cfg_defaults(ctypes.byref(cfg))
    array = (ctypes.c_float * max(1, len(values)))(*values)
    return lib.l3_leave_cfg_confirm(ctypes.byref(cfg), len(values), array), cfg


def confirmation(cfg: fw.LeaveCfg) -> tuple[int, int, float, float]:
    return (
        cfg.confirmFrames,
        cfg.confirmHits,
        round(cfg.confirmBins, 3),
        round(cfg.confirmSnr, 3),
    )


def test_the_confirmation_can_be_set_whole(lib):
    status, cfg = confirm(lib, 5, 1, 2.5, 3)

    assert status == 0
    assert confirmation(cfg) == (5, 1, 2.5, 3.0)


def test_zero_frames_is_the_step_alone(lib):
    status, cfg = confirm(lib, 0)

    assert status == 0
    assert confirmation(cfg) == (0, 0, 1.5, 4.0)
    state = fw.Leave()
    lib.l3_leave_init(ctypes.byref(state), ctypes.byref(cfg))
    frame(lib, state, 10, 47.0)
    assert frame(lib, state, 11, 49.8) == 1


def test_values_left_out_take_the_defaults(lib):
    _, cfg = confirm(lib, 0)

    status, cfg = confirm(lib, 3, cfg=cfg)

    assert status == 0
    assert confirmation(cfg) == (3, 2, 1.5, 4.0)


def test_no_values_are_the_defaults(lib):
    _, cfg = confirm(lib, 6, 1, 3.0, 9)

    status, cfg = confirm(lib, cfg=cfg)

    assert status == 0
    assert confirmation(cfg) == (3, 2, 1.5, 4.0)


def test_one_frame_holds_the_default_hits_to_one(lib):
    status, cfg = confirm(lib, 1)

    assert status == 0
    assert confirmation(cfg) == (1, 1, 1.5, 4.0)


def test_setting_the_confirmation_keeps_the_rest(lib):
    cfg = fw.LeaveCfg()
    lib.l3_leave_cfg_defaults(ctypes.byref(cfg))
    cfg.binWidthM = 0.05
    cfg.startBins = 3.0

    status, cfg = confirm(lib, 4, cfg=cfg)

    assert status == 0
    assert cfg.binWidthM == pytest.approx(0.05)
    assert cfg.startBins == pytest.approx(3.0)


@pytest.mark.parametrize(
    "values",
    [
        (9,),  # more frames than the state looks at
        (-1,),
        (2.5,),  # frames are counted
        (float("nan"),),
        (3, 3),  # more hits than the state holds points for
        (1, 2),  # more hits than frames
        (3, 1.5),
        (3, 2, 0.1),  # beside the line: 0.25 to 8 bins
        (3, 2, 9),
        (3, 2, 1.5, 0.5),  # over the median: 1 to 100
        (3, 2, 1.5, 101),
        (3, 2, 1.5, float("nan")),
        (3, 2, 1.5, 4, 1),  # a fifth value
    ],
)
def test_a_value_out_of_bounds_is_refused_and_nothing_changes(lib, values):
    _, cfg = confirm(lib, 5, 1, 2.5, 3)

    status, cfg = confirm(lib, *values, cfg=cfg)

    assert status == -1
    assert confirmation(cfg) == (5, 1, 2.5, 3.0)


def test_the_status_line_names_the_confirmation_in_force(lib):
    _, cfg = confirm(lib, 5, 1, 2.5, 3)
    state = fw.Leave()
    lib.l3_leave_init(ctypes.byref(state), ctypes.byref(cfg))

    text = fw.c_text(lib.l3_leave_format, ctypes.byref(state), cap=240)

    assert text.endswith(" confirmFrames=5 confirmHits=1 confirmBins=2.50 confirmSnr=3.00")


@pytest.mark.parametrize(
    "values",
    [
        (0,),
        (8,),
        (9,),
        (-1,),
        (2.5,),
        (3, 0),
        (3, 2),
        (3, 3),
        (1, 2),
        (3, 2, 0.25),
        (3, 2, 8),
        (3, 2, 0.24),
        (3, 2, 8.1),
        (3, 2, 1.5, 1),
        (3, 2, 1.5, 100),
        (3, 2, 1.5, 0.9),
        (3, 2, 1.5, 100.5),
        (3, 2, 1.5, 4, 1),
    ],
)
def test_the_kiosk_refuses_what_the_board_refuses(lib, values):
    """--iwr6843-leave-confirm is checked before it is sent (check_leave_confirm):
    the two agree on every bound."""
    status, _ = confirm(lib, *values)
    try:
        check_leave_confirm(values)
        accepted = True
    except ValueError:
        accepted = False

    assert accepted == (status == 0)


def test_the_kiosks_club_point_limits_are_the_boards(lib):
    assert CLUB_MIN_POINTS_RANGE == (3, fw.FIT_MAX_POINTS)  # L3_IMPACT_MAX_POINTS


# --- the floor, for after impact -------------------------------------------------


def test_the_median_beyond_the_band_is_reported_as_the_floor(lib):
    """After impact the ball tracker scores only 16 bins beside the ball, whose
    median is no noise floor (the ball, the club, the ridge); this one, of the
    stretch the ball flies into, is: frozen, it kept 26/34 launches (a 16-bin
    median kept 14)."""
    state = leave(lib)
    floor = ctypes.c_float(-1.0)
    out = (fw.TargetObs * fw.OBS_MAX_TARGETS)()
    obs = window({50: 10.0}, noise=2.0)
    lib.l3_leave_targets(
        ctypes.byref(state),
        ctypes.byref(peak_params()),
        obs,
        30,
        len(obs),
        7,
        21_000,
        EDGE,
        out,
        fw.OBS_MAX_TARGETS,
        ctypes.byref(floor),
    )
    assert floor.value == pytest.approx(2.0)


def test_too_few_bins_leave_the_floor_untouched(lib):
    state = leave(lib)
    floor = ctypes.c_float(-1.0)
    out = (fw.TargetObs * fw.OBS_MAX_TARGETS)()
    obs = window({}, first=20, count=32)
    lib.l3_leave_targets(
        ctypes.byref(state),
        ctypes.byref(peak_params()),
        obs,
        20,
        len(obs),
        7,
        21_000,
        EDGE,
        out,
        fw.OBS_MAX_TARGETS,
        ctypes.byref(floor),
    )
    assert floor.value == pytest.approx(-1.0)
