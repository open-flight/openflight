"""The self-trigger's near-miss log (#427): firmware/iwr6843/l3_nearmiss.c on
the host, the ``triggerLog nearmiss`` reply the kiosk reads, and the replay's
copy of it."""

from __future__ import annotations

import ctypes
from pathlib import Path

import pytest

from openflight.iwr6843 import firmware_host as fw, firmware_replay as fr
from openflight.iwr6843.dump import parse_dump
from openflight.iwr6843.near_miss import NearMissReport, parse_near_miss_reply
from openflight.iwr6843.self_trigger import FIRMWARE_TRIGGER_DEFAULT_SNR, TEE_BAND_DEFAULT_BINS

FIRMWARE_DIR = Path(__file__).parents[1] / "firmware" / "iwr6843"
SOURCE = (FIRMWARE_DIR / "l3_dump.c").read_text(encoding="utf-8")
FRAME_US = 2000


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_nearmiss"))


def log(lib, **cfg) -> fw.NearMiss:
    config = fw.NearMissCfg()
    lib.l3_nearmiss_cfg_defaults(ctypes.byref(config))
    for name, value in cfg.items():
        setattr(config, name, value)
    state = fw.NearMiss()
    lib.l3_nearmiss_init(ctypes.byref(state), ctypes.byref(config))
    return state


def club_in(why="ok", points=4, speed=31.2) -> fw.FitEstimate:
    estimate = fw.FitEstimate()
    estimate.why = fw.FIT_WHY_NAMES.index(why)
    estimate.points = points
    estimate.speedMps = speed
    return estimate


def impact(why="pending", offset_s=0.0, min_points=4) -> fw.Impact:
    state = fw.Impact()
    state.cfg.minPoints = min_points
    state.why = fw.IMPACT_WHY_NAMES.index(why)
    state.offsetS = offset_s
    return state


def leave(why="idle", *, bins=(), hits=0, speed=0.0, snr=7.7, confirm_snr=4.0) -> fw.Leave:
    """The fallback as a frame leaves it: a candidate holding ``bins`` (it is
    confirming when there are any), or the bare ``why``."""
    state = fw.Leave()
    state.cfg.confirmSnr = confirm_snr
    state.why = fw.LEAVE_WHY_NAMES.index("confirming" if bins else why)
    state.confirming = 1 if bins else 0
    state.confirmHit = hits
    state.speedMps = speed
    state.points = len(bins)
    for index, value in enumerate(bins):
        state.point[index].rangeBin = value
        state.point[index].snr = snr
    return state


def observe(lib, state, estimate=None, hit=None, ball=None, need=2.0, frames=1):
    for _ in range(frames):
        lib.l3_nearmiss_observe(
            ctypes.byref(state),
            ctypes.byref(estimate) if estimate is not None else None,
            ctypes.byref(hit if hit is not None else impact("nodelivery")),
            ctypes.byref(ball) if ball is not None else None,
            need,
        )


def reply(lib, state, frame_us=FRAME_US) -> str:
    """What ``triggerLog nearmiss`` prints for this state."""
    ref = ctypes.byref(state)
    lines = [fw.c_text(lib.l3_nearmiss_format, ref)]
    for index in range(lib.l3_nearmiss_records(ref)):
        lines.append(fw.c_text(lib.l3_nearmiss_format_record, ref, index, frame_us))
        lines.append(fw.c_text(lib.l3_nearmiss_format_range, ref, index))
        lines.append(fw.c_text(lib.l3_nearmiss_format_leave, ref, index))
    return "\n".join(lines) + "\nDone\n"


def report(lib, state, frame_us=FRAME_US) -> NearMissReport:
    return parse_near_miss_reply(reply(lib, state, frame_us))


# --- the module ----------------------------------------------------------------------------


def test_the_defaults_and_the_names_the_host_reads(lib):
    config = fw.NearMissCfg()
    lib.l3_nearmiss_cfg_defaults(ctypes.byref(config))
    assert config.idleFrames == 64
    for names, function in (
        (fw.NEARMISS_RANGE_NAMES, lib.l3_nearmiss_range_name),
        (fw.NEARMISS_LEAVE_NAMES, lib.l3_nearmiss_leave_name),
        (fw.NEARMISS_RULE_NAMES, lib.l3_nearmiss_rule_name),
    ):
        assert tuple(function(i).decode() for i in range(len(names))) == names
        assert function(len(names)) == b"?"


def test_a_null_config_takes_the_defaults(lib):
    state = fw.NearMiss()
    lib.l3_nearmiss_init(ctypes.byref(state), None)
    assert state.cfg.idleFrames == 64


def test_frames_that_offer_nothing_record_nothing(lib):
    state = log(lib)
    observe(lib, state, frames=200)
    observe(lib, state, club_in("ok", points=2), frames=5)  # under the fit's own three
    observe(lib, state, ball=leave("started"), frames=5)  # a start is not a ball yet
    assert report(lib, state) == NearMissReport(count=0, records=())
    assert reply(lib, state).splitlines()[0] == "nearmiss n=0 held=0"


@pytest.mark.parametrize("why", ["missing", "few_points", "wrong_direction", "physics", "dropped"])
def test_a_line_that_is_not_an_approach_offers_nothing_on_its_own(lib, why):
    """Without a club point this frame the old line is no news."""
    state = log(lib)
    observe(lib, state, club_in(why, points=6))
    assert not state.open


# --- a club track without an approach line ----------------------------------------------------


def point(lib, state, range_bin=36.25, snr=5.5, points=2):
    lib.l3_nearmiss_club_point(ctypes.byref(state), range_bin, snr, points)


def test_a_track_of_two_points_is_no_approach(lib):
    """Where most missed swings stop: the club is seen, never for three points."""
    state = log(lib)
    point(lib, state, points=2)
    observe(lib, state, club_in("few_points", points=2), need=2.0)
    (record,) = report(lib, state).records
    assert (record.range_why, record.fit_why, record.club_points) == (
        "no_approach",
        "few_points",
        2,
    )
    assert (record.club_bin, record.club_snr, record.club_need) == (36.25, 5.5, 2.0)
    assert record.club_mps == 0.0 and record.rule == "range"
    assert record.summary() == (
        "0 ms ago (still going on); range no_approach: a club track of 2 points at bin "
        "36.2, snr 5.5 of 2.0, line few_points"
    )


def test_one_point_alone_offers_nothing(lib):
    """Noise acquires a point; it takes a second to be a track."""
    state = log(lib)
    point(lib, state, points=1)
    observe(lib, state, club_in("few_points", points=1))
    assert not state.open


def test_a_track_moving_away_is_no_approach(lib):
    """The backswing and the follow through: a track, never an approach."""
    state = log(lib)
    point(lib, state, points=6)
    observe(lib, state, club_in("wrong_direction", points=6, speed=-20.0))
    (record,) = report(lib, state).records
    assert (record.range_why, record.fit_why, record.club_points) == (
        "no_approach",
        "wrong_direction",
        6,
    )
    assert record.club_mps == 0.0, "the line's speed is not an approach's"


def test_a_club_point_counts_for_its_own_frame_only(lib):
    state = log(lib, idleFrames=4)
    point(lib, state, points=2)
    observe(lib, state)
    observe(lib, state, frames=5)
    assert not state.open and state.count == 1, "the later frames offered nothing"
    point(lib, state, points=2)
    lib.l3_nearmiss_fired(ctypes.byref(state))
    observe(lib, state)
    assert not state.open, "the fire took the point with it"


def test_a_track_without_a_line_does_not_replace_a_closer_frame(lib):
    """The follow through after a near miss: the swing goes on, the record
    and its age stay on the frame that came closest."""
    state = log(lib)
    point(lib, state, range_bin=35.0, snr=9.0, points=4)
    observe(lib, state, club_in("ok", points=4, speed=30.0), impact("pending", 0.005))
    for _ in range(10):
        point(lib, state, range_bin=50.0, snr=3.0, points=5)
        observe(lib, state, club_in("wrong_direction", points=5))
    (record,) = report(lib, state).records
    assert (record.range_why, record.club_bin, record.club_mps) == ("pending", 35.0, 30.0)
    assert record.age_ms == 10 * FRAME_US / 1000.0
    assert state.lastTick == state.ticks, "the swing is still going on"


def test_weak_swings_take_one_slot_between_the_ones_that_came_close(lib):
    """Noise and backswings make tracks without a line; one after another
    they replace each other, not the near misses before them."""
    state = log(lib, idleFrames=4)

    def weak(points):
        point(lib, state, points=points)
        observe(lib, state)
        observe(lib, state, frames=5)

    def close(points):
        observe(lib, state, club_in("ok", points=points), impact("pending", 0.005))
        observe(lib, state, frames=5)

    close(4)
    close(5)
    for points in (2, 3, 4, 5):
        weak(points)
    result = report(lib, state)
    assert result.count == 6
    assert [(r.range_why, r.club_points) for r in result.records] == [
        ("no_approach", 5),
        ("pending", 5),
        ("pending", 4),
    ]
    close(6)
    weak(2)
    assert [(r.range_why, r.club_points) for r in report(lib, state).records] == [
        ("no_approach", 2),
        ("pending", 6),
        ("no_approach", 5),
    ]


def test_a_weak_swing_with_a_ball_candidate_is_not_weak(lib):
    state = log(lib, idleFrames=4)
    for _ in range(2):
        point(lib, state, points=2)
        observe(lib, state, ball=leave(bins=(42.1, 43.7), speed=25.0))
        observe(lib, state, ball=leave("unconfirmed"))
        observe(lib, state, frames=5)
    assert [r.leave_why for r in report(lib, state).records] == ["unconfirmed", "unconfirmed"]
    assert [r.rule for r in report(lib, state).records] == ["leave", "leave"]


@pytest.mark.parametrize("why", ["speed_bounds", "nonfinite", "uncertain"])
def test_a_downrange_track_the_fit_refused_is_no_line(lib, why):
    state = log(lib)
    lib.l3_nearmiss_club_point(ctypes.byref(state), 36.25, 5.5, 3)
    observe(lib, state, club_in(why, points=3, speed=12.0), need=2.0)
    (record,) = report(lib, state).records
    assert (record.range_why, record.fit_why, record.club_points) == ("no_line", why, 3)
    assert (record.club_bin, record.club_snr, record.club_need) == (36.25, 5.5, 2.0)
    assert record.club_mps == 12.0 and record.rule == "range" and record.open


def test_a_usable_line_of_too_few_points_is_few_points(lib):
    """The rule #426 added: three points make a line, not a fire."""
    state = log(lib)
    observe(lib, state, club_in("ok", points=3), impact("nodelivery"))
    (record,) = report(lib, state).records
    assert (record.range_why, record.fit_why, record.club_points) == ("few_points", "ok", 3)
    assert record.offset_ms == 0.0  # no crossing was judged


@pytest.mark.parametrize("why,offset_s", [("pending", 0.0043), ("passed", -0.0061)])
def test_a_line_with_enough_points_keeps_how_far_its_crossing_was(lib, why, offset_s):
    state = log(lib)
    observe(lib, state, club_in("ok", points=5), impact(why, offset_s))
    (record,) = report(lib, state).records
    assert record.range_why == why and record.club_points == 5
    assert record.offset_ms == pytest.approx(offset_s * 1000.0, abs=0.006)


def test_the_closest_the_range_rules_got_is_kept(lib):
    """A further kind later in the swing does not replace a closer one; the
    newest frame of the closest kind does."""
    state = log(lib)
    observe(lib, state, club_in("speed_bounds", points=3, speed=12.0))
    observe(lib, state, club_in("ok", points=3, speed=30.0), impact("nodelivery"))
    observe(lib, state, club_in("ok", points=4, speed=31.0), impact("pending", 0.009))
    observe(lib, state, club_in("ok", points=5, speed=32.0), impact("pending", 0.004))
    observe(lib, state, club_in("speed_bounds", points=6, speed=80.0))
    (record,) = report(lib, state).records
    assert (record.range_why, record.club_points, record.club_mps) == ("pending", 5, 32.0)
    assert record.offset_ms == pytest.approx(4.0, abs=0.006)


def test_passed_and_pending_are_as_close_so_the_newer_is_kept(lib):
    state = log(lib)
    observe(lib, state, club_in("ok", points=4), impact("pending", 0.004))
    observe(lib, state, club_in("ok", points=4), impact("passed", -0.007))
    assert report(lib, state).records[0].range_why == "passed"
    observe(lib, state, club_in("ok", points=4), impact("pending", 0.005))
    assert report(lib, state).records[0].range_why == "pending"


def test_the_fallbacks_candidate_is_kept_while_it_waits(lib):
    state = log(lib)
    observe(lib, state, ball=leave(bins=(42.1, 43.7), speed=25.1, snr=6.3))
    (record,) = report(lib, state).records
    assert (record.leave_why, record.ball_points, record.ball_hits) == ("confirming", 2, 0)
    assert (record.ball_bin, record.ball_snr, record.ball_need) == (43.7, 6.3, 4.0)
    assert record.ball_mps == 25.1 and record.rule == "leave"
    assert record.range_why == "none"


def test_a_dropped_candidate_reads_unconfirmed_with_what_it_was(lib):
    """The rule forgets its points on the frame it drops the candidate."""
    state = log(lib)
    observe(lib, state, ball=leave(bins=(42.1, 43.7), speed=25.1))
    observe(lib, state, ball=leave("unconfirmed"))
    (record,) = report(lib, state).records
    assert (record.leave_why, record.ball_points, record.ball_bin) == ("unconfirmed", 2, 43.7)


def test_an_unconfirmed_frame_with_no_candidate_before_it_offers_nothing(lib):
    state = log(lib)
    observe(lib, state, ball=leave("unconfirmed"))
    assert not state.open


def test_a_candidate_seen_again_once_outlasts_a_later_one_never_seen_again(lib):
    state = log(lib)
    observe(lib, state, ball=leave(bins=(42.0, 44.0, 47.0), hits=1, speed=40.0))
    observe(lib, state, ball=leave("unconfirmed"))
    observe(lib, state, ball=leave(bins=(42.2, 43.5), hits=0, speed=22.0))
    (record,) = report(lib, state).records
    assert (record.leave_why, record.ball_hits, record.ball_bin) == ("unconfirmed", 1, 47.0)


def test_a_record_is_filed_under_the_rule_that_got_further(lib):
    def rule(estimate, hit, ball):
        state = log(lib)
        observe(lib, state, estimate, hit, ball)
        return report(lib, state).records[0].rule

    candidate = leave(bins=(42.1, 43.7), speed=25.0)
    assert rule(club_in("ok", points=3), impact("nodelivery"), None) == "range"
    assert rule(None, None, candidate) == "leave"
    # A line of too few points got no further than a ball's step.
    assert rule(club_in("ok", points=3), impact("nodelivery"), candidate) == "leave"
    # A line with enough points was judged on its crossing: the range rules'.
    assert rule(club_in("ok", points=4), impact("pending", 0.004), candidate) == "range"


def test_a_swing_is_recorded_once_nothing_is_offered_for_idle_frames(lib):
    state = log(lib, idleFrames=10)
    observe(lib, state, club_in("ok", points=3), impact("nodelivery"))
    observe(lib, state, frames=10)
    assert state.open and state.count == 0, "ten idle frames are still the same swing"
    observe(lib, state)
    assert not state.open and state.count == 1
    (record,) = report(lib, state).records
    assert not record.open and record.range_why == "few_points"
    assert record.age_ms == 11 * FRAME_US / 1000.0


def test_frames_within_the_idle_gap_are_one_swing(lib):
    state = log(lib, idleFrames=10)
    observe(lib, state, club_in("ok", points=3), impact("nodelivery"))
    observe(lib, state, frames=9)
    observe(lib, state, ball=leave(bins=(42.1, 43.7), speed=25.0))
    observe(lib, state, frames=30)
    (record,) = report(lib, state).records
    assert (record.range_why, record.leave_why) == ("few_points", "confirming")
    assert state.count == 1


def test_the_last_three_swings_are_held_newest_first(lib):
    state = log(lib, idleFrames=4)
    for points in (3, 4, 5, 6):
        observe(lib, state, club_in("ok", points=points), impact("pending", 0.005))
        observe(lib, state, frames=5)
    result = report(lib, state)
    assert result.count == 4
    assert [r.club_points for r in result.records] == [6, 5, 4]
    assert [r.index for r in result.records] == [0, 1, 2]
    assert not any(r.open for r in result.records)


def test_the_swing_going_on_is_listed_first(lib):
    state = log(lib, idleFrames=4)
    observe(lib, state, club_in("ok", points=3), impact("nodelivery"))
    observe(lib, state, frames=5)
    observe(lib, state, club_in("ok", points=5), impact("pending", 0.004))
    first, second = report(lib, state).records
    assert (first.open, first.club_points) == (True, 5)
    assert (second.open, second.club_points) == (False, 3)


def test_a_fire_drops_the_swing_going_on_and_keeps_the_recorded_ones(lib):
    state = log(lib, idleFrames=4)
    observe(lib, state, club_in("ok", points=3), impact("nodelivery"))
    observe(lib, state, frames=5)
    observe(lib, state, club_in("ok", points=5), impact("pending", 0.004))
    lib.l3_nearmiss_fired(ctypes.byref(state))
    (record,) = report(lib, state).records
    assert record.club_points == 3 and state.count == 1
    # The next swing starts clean.
    observe(lib, state, ball=leave(bins=(42.1, 43.7), speed=25.0))
    assert report(lib, state).records[0].range_why == "none"


def test_the_age_is_armed_time_at_the_frame_period(lib):
    state = log(lib, idleFrames=4)
    observe(lib, state, club_in("ok", points=3), impact("nodelivery"))
    observe(lib, state, frames=2500)
    assert report(lib, state, frame_us=2000).records[0].age_ms == 5000.0
    assert report(lib, state, frame_us=3000).records[0].age_ms == 7500.0
    assert report(lib, state).within(4000.0) == ()
    assert len(report(lib, state).within(5000.0)) == 1


def test_the_lines_the_board_prints(lib):
    state = log(lib)
    lib.l3_nearmiss_club_point(ctypes.byref(state), 39.67, 5.2, 3)
    observe(lib, state, club_in("ok", points=3), impact("nodelivery"), need=2.0)
    observe(lib, state, ball=leave(bins=(42.1, 43.7), speed=25.1))
    observe(lib, state, ball=leave("unconfirmed"), frames=1)
    observe(lib, state, frames=22)
    assert reply(lib, state).splitlines() == [
        "nearmiss n=0 held=1",
        "nearmiss i=0 open=1 agems=44 rule=leave",
        "nearrange i=0 why=few_points fit=ok points=3 bin=39.67 snr=5.20 need=2.00 "
        "mps=31.20 offsetms=0.00",
        "nearleave i=0 why=unconfirmed points=2 hits=0 bin=43.70 snr=7.70 need=4.00 mps=25.10",
        "Done",
    ]


def test_every_line_fits_the_cli_line(lib):
    """triggerLog's line buffer is 192 bytes and CLI_write takes 255."""
    state = log(lib)
    lib.l3_nearmiss_club_point(ctypes.byref(state), 127.99, 123456.78, 3)
    observe(
        lib,
        state,
        club_in("speed_bounds", points=255, speed=-123.45),
        need=10.0,
    )
    observe(lib, state, club_in("ok", points=255, speed=-123.45), impact("pending", -1.23456))
    observe(lib, state, ball=leave(bins=(127.0, 127.5, 127.9, 127.99), hits=2, speed=90.0))
    assert max(len(line) for line in reply(lib, state).splitlines()) < 160


# --- the reply the kiosk reads -------------------------------------------------------------


def test_a_reply_without_the_command_is_none():
    usage = "Error: triggerLog [trace|track|shot|fire|result|outward|perf|timing]\nDone\n"
    assert parse_near_miss_reply(usage) is None
    assert parse_near_miss_reply("") is None


def test_a_record_missing_a_line_is_refused():
    text = "nearmiss n=1 held=1\nnearmiss i=0 open=0 agems=12 rule=range\nDone\n"
    with pytest.raises(ValueError, match="record 0 is incomplete"):
        parse_near_miss_reply(text)


def test_the_summary_line_names_the_rule_and_how_close(lib):
    state = log(lib)
    lib.l3_nearmiss_club_point(ctypes.byref(state), 35.7, 5.8, 3)
    observe(lib, state, club_in("ok", points=4, speed=25.1), impact("pending", 0.0043), need=1.0)
    observe(lib, state, ball=leave(bins=(42.1, 43.7), speed=25.1, snr=6.3))
    observe(lib, state, ball=leave("unconfirmed"))
    (record,) = report(lib, state).records
    assert record.summary() == (
        "0 ms ago (still going on); "
        "range pending: 4 club points at bin 35.7, 25.1 m/s, snr 5.8 of 1.0, crossing +4.3 ms; "
        "leave unconfirmed: 2 ball points, 0 seen again, bin 43.7, 25.1 m/s, snr 6.3 of 4.0"
    )
    assert record.as_dict()["range_why"] == "pending"


# --- the board ------------------------------------------------------------------------------


def test_the_module_is_built_on_the_board_and_the_host():
    makefile = (FIRMWARE_DIR / "makefile").read_text(encoding="utf-8")
    assert " l3_nearmiss.c" in makefile
    assert "l3_nearmiss.c" in fw.HOST_SOURCES
    assert '#include "l3_nearmiss.h"' in SOURCE


def test_the_board_shows_it_every_frame_nothing_fired_on():
    assert "static l3_nearmiss_t      gNearMiss L3_HSRAM_DIAG;" in SOURCE, "DATA_RAM is full"
    assert "l3_nearmiss_init(&gNearMiss, NULL);" in SOURCE, "HS-RAM is not zeroed at load"
    decide = SOURCE[SOURCE.index("static void l3_considerSelfTrigger(uint32_t slot)\n{") :]
    decide = decide[: decide.index("\n}\n")]
    assert (
        "l3_nearmiss_club_point(&gNearMiss, targets[gClubTrack.lastTargetIndex].rangeBin," in decide
    )
    assert "targets[gClubTrack.lastTargetIndex].snr, gClubTrack.count);" in decide, (
        "the track's points, for a track that never made a line"
    )
    observed = decide.index(
        "l3_nearmiss_observe(&gNearMiss, &clubIn, &gRangeImpact, &gLeave, gTrigCfg.snr);"
    )
    assert "if (!ranged && !left) {" in decide[observed - 160 : observed]
    assert decide.index("l3_impact_update_range(&gRangeImpact") < observed
    assert "l3_nearmiss_fired(&gNearMiss);" in decide[decide.index("if (fired) {") :]


def test_trigger_log_nearmiss_prints_three_lines_a_record():
    command = SOURCE[SOURCE.index('strcmp(argv[1], "nearmiss") == 0') :]
    command = command[: command.index("return 0;")]
    for call in (
        "l3_nearmiss_format(&gNearMiss, line, sizeof(line))",
        "l3_nearmiss_format_record(&gNearMiss, index, (uint32_t)gFramePeriodUs,",
        "l3_nearmiss_format_range(&gNearMiss, index, line, sizeof(line))",
        "l3_nearmiss_format_leave(&gNearMiss, index, line, sizeof(line))",
        'CLI_write("Done\\n");',
    ):
        assert call in command
    assert "trace|track|shot|fire|nearmiss|result|" in SOURCE


# --- the replay ------------------------------------------------------------------------------

_KIOSK = dict(
    tee_bin=38,
    snr=FIRMWARE_TRIGGER_DEFAULT_SNR,
    band_bins=TEE_BAND_DEFAULT_BINS,
    stop_at_fire=True,
    post_impact=False,
)


def _kiosk_recordings() -> list[Path]:
    recordings = sorted(fr.RECORDINGS_DIR.glob("*20260824*.l3dump"))
    return [p for p in recordings if parse_dump(p.read_bytes())[0]["n_frames"] == 24]


def test_a_replayed_swing_that_fires_leaves_no_near_miss(lib):
    fired = 0
    for path in _kiosk_recordings():
        result = fr.replay_dump(path.read_bytes(), fr.ReplayConfig(**_KIOSK), lib=lib)
        if result.fired_frame is not None:
            fired += 1
            assert result.near_misses == (), path.name
    assert fired >= 18


def test_the_two_swings_that_no_longer_fire_say_how_close_they_came(lib):
    """The cost #426 named: at 3 ms frames with the band short of the ball,
    two swings fired on the ball's one step and do not fire now. Each leaves a
    near miss: the club's line had four points and its crossing was 4 ms
    ahead when the track ended, and the ball's step was not seen again."""
    seen = {}
    for path in _kiosk_recordings():
        result = fr.replay_dump(path.read_bytes(), fr.ReplayConfig(**_KIOSK), lib=lib)
        if result.fired_frame is None:
            (seen[path.name],) = result.near_misses
    assert sorted(seen) == [
        "iwr6843_20260824_120707_478_005.l3dump",
        "iwr6843_20260824_121024_299_013.l3dump",
    ]
    for name, record in seen.items():
        assert record.rule == "range", name
        assert (record.range_why, record.fit_why, record.club_points) == ("pending", "ok", 4), name
        assert 4.0 < record.offset_ms < 4.5, name
        assert 20.0 < record.club_mps < 26.0, name
        assert record.leave_why in ("unconfirmed", "confirming"), name
        assert (record.ball_points, record.ball_hits) == (2, 0), name
        assert 43.5 < record.ball_bin < 44.0, name
        assert record.frame in (14, 15), name


def test_with_the_step_alone_those_two_fire_and_leave_none(lib):
    step_alone = fr.ReplayConfig(**_KIOSK, overrides={"leave.confirmFrames": 0})
    for path in _kiosk_recordings():
        result = fr.replay_dump(path.read_bytes(), step_alone, lib=lib)
        assert result.fired_frame is not None and result.near_misses == (), path.name


# --- the dump viewer -------------------------------------------------------------------------


def test_the_viewer_carries_the_replays_near_misses():
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    from openflight.iwr6843 import dump_viewer as dv

    raw = (fr.RECORDINGS_DIR / "iwr6843_20260824_120707_478_005.l3dump").read_bytes()
    options = dv.ViewerOptions(tee_bin=38, board_calibration=False)
    firmware = dv.analyze_dump(raw, options)["firmware"]
    assert firmware["ok"] and firmware["fired_frame"] is None
    (miss,) = firmware["near_misses"]
    assert (miss["rule"], miss["range_why"], miss["leave_why"]) == (
        "range",
        "pending",
        "unconfirmed",
    )
    assert miss["frame"] == 14 and miss["club_points"] == 4
    assert miss["summary"].startswith("3 ms ago (still going on); range pending: 4 club points")


def test_the_page_shows_a_near_miss_next_to_the_boards_fire():
    page = (Path(__file__).parents[1] / "scripts" / "iwr6843" / "dump_viewer.html").read_text(
        encoding="utf-8"
    )
    assert "function nearMissText(misses)" in page
    fire = page.index('chip(C.gate, "board fire", boardFireText(D.board_fire, m.version))')
    near = page.index('chip(C.gate, "near miss", nearMissText(F.near_misses))')
    assert 0 < near - fire < 200
