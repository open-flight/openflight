"""Tests for the ball search at RESULT (#389): firmware/iwr6843/l3_ball_line.c,
the ball track's adoption of the line, the replay of it and the board's wiring.

The outward search (l3_outward.c) finds a line leaving the tee; this module
takes the line's point on every frame, judges the points on their Doppler (one
mover's points share it, and it is the line's own range rate) and decides
whether they replace the live tracker's launch.
"""

from __future__ import annotations

import ctypes
import dataclasses
import math
from pathlib import Path

import pytest
from test_iwr6843_firmware_ball_track import IMPACT_US, ORIGIN, ORIGIN_BIN, Ball

from openflight.iwr6843 import firmware_host as fw, firmware_replay as fr
from openflight.iwr6843.dump_viewer import ViewerOptions, replay_config
from openflight.iwr6843.outward_line import parse_outward_reply

BIN_M = 6.0 / 128
SPAN = 17.925925925925924  # the Doppler's alias span at the recordings' loop period
FRAME_US = 2000
WHY = {name: index for index, name in enumerate(fw.BALL_LINE_WHY_NAMES)}
RECORDINGS = Path(__file__).parent / "radar" / "recordings"
_L3_DUMP = Path(__file__).parents[1] / "firmware" / "iwr6843" / "l3_dump.c"


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_host"))


def alias(speed: float) -> float:
    """A speed as the lag-1 Doppler reports it: within half a span of zero."""
    return speed - SPAN * math.floor(speed / SPAN + 0.5)


def new_line(lib, **overrides) -> fw.BallLine:
    cfg = fw.BallLineCfg()
    lib.l3_ball_line_cfg_defaults(ctypes.byref(cfg))
    for name, value in overrides.items():
        setattr(cfg, name, value)
    line = fw.BallLine()
    lib.l3_ball_line_reset(ctypes.byref(line), ctypes.byref(cfg))
    return line


def mover(lib, *, speed=50.0, points=12, first_bin=48.0, dopplers=None, first_frame=10) -> fw.BallLine:
    """A line whose points advance at ``speed`` and report ``dopplers`` (the
    speed's own alias unless given)."""
    line = new_line(lib)
    for index in range(points):
        point = line.points[index]
        point.frame = first_frame + index
        point.timestampUs = point.frame * FRAME_US
        point.rangeBin = first_bin + speed * index * FRAME_US * 1e-6 / BIN_M
        point.peakBin = int(round(point.rangeBin))
        point.dopplerAliasMps = alias(speed) if dopplers is None else dopplers[index]
        point.energy = 5000.0
        point.coherence = 0.9
        point.confidence = 0.9
    line.count = points
    return line


def judge(lib, line) -> bool:
    return bool(lib.l3_ball_line_judge(ctypes.byref(line), BIN_M, SPAN))


def why(line) -> str:
    return fw.BALL_LINE_WHY_NAMES[line.why]


def live_launch(*, radial=0.0, speed=0.0, vla=True) -> fw.Launch:
    launch = fw.Launch()
    launch.speedValid = 1
    launch.vlaValid = 1 if vla else 0
    launch.radialSpeedMps = radial
    launch.speedMps = speed
    return launch


# --- the line's cell and its span ----------------------------------------------------


def outward_line(first_frame=5, start_bin=40, bins_per_frame=2.5, found=1) -> fw.OutwardLineC:
    return fw.OutwardLineC(
        scoreDb=9.0, binsPerFrame=bins_per_frame, found=found, firstFrame=first_frame,
        startBin=start_bin, points=10,
    )


@pytest.mark.parametrize(
    "row,want",
    # 2.5 bins a frame from bin 40: half-way cells round to even, as the search's do.
    [(5, 40), (6, 42), (7, 45), (8, 48), (9, 50)],
)
def test_the_cell_is_the_searchs_own(lib, row, want):
    cell = ctypes.c_uint32()
    assert lib.l3_ball_line_cell(ctypes.byref(outward_line()), row, ctypes.byref(cell))
    assert cell.value == want


def test_no_cell_before_the_line_starts_or_without_a_line(lib):
    cell = ctypes.c_uint32()
    assert not lib.l3_ball_line_cell(ctypes.byref(outward_line()), 4, ctypes.byref(cell))
    assert not lib.l3_ball_line_cell(ctypes.byref(outward_line(found=0)), 6, ctypes.byref(cell))
    # A line that runs off the range axis has no cell there.
    assert not lib.l3_ball_line_cell(ctypes.byref(outward_line()), 200, ctypes.byref(cell))


@pytest.mark.parametrize(
    "cell,window,want",
    [
        (50, (30, 64), (48, 5)),  # two bins either side
        (31, (30, 64), (30, 4)),  # clipped at the window's first bin
        (93, (30, 64), (91, 3)),  # and at its last
        (29, (30, 64), None),  # the cell itself is outside the window
        (94, (30, 64), None),
    ],
)
def test_the_span_is_two_bins_either_side_within_the_window(lib, cell, window, want):
    first = ctypes.c_uint32()
    count = lib.l3_ball_line_span(cell, window[0], window[1], ctypes.byref(first))
    if want is None:
        assert count == 0
    else:
        assert (first.value, count) == want


# --- one frame's point ------------------------------------------------------------------


def observations(energies, phases=None):
    obs = (fw.BinObs * len(energies))()
    for index, energy in enumerate(energies):
        phase = 0.0 if phases is None else phases[index]
        obs[index].energy = energy
        obs[index].peak = energy
        obs[index].r1Re = energy * math.cos(phase)
        obs[index].r1Im = energy * math.sin(phase)
    return obs


def push(lib, line, energies, *, cell=50, first=48, frame=12, phases=None) -> int:
    params = fw.ObsParams(fw.STAT_NAMES["peak"], 2.0, 4.0e-4, fw.SUBBIN_NAMES["parabolic"])
    return lib.l3_ball_line_push(
        ctypes.byref(line), ctypes.byref(params), frame, frame * FRAME_US, cell, first,
        observations(energies, phases), len(energies),
    )


def test_the_point_is_the_return_at_the_cell(lib):
    line = new_line(lib)
    assert push(lib, line, [10.0, 40.0, 900.0, 60.0, 10.0]) == 1
    point = line.points[0]
    assert line.count == 1 and point.peakBin == 50
    assert point.rangeBin == pytest.approx(50.0, abs=0.5)
    assert (point.frame, point.timestampUs) == (12, 12 * FRAME_US)
    assert point.energy == pytest.approx(900.0)


def test_a_return_beside_the_cell_is_still_the_lines(lib):
    line = new_line(lib)
    assert push(lib, line, [10.0, 900.0, 40.0, 20.0, 10.0]) == 1
    assert line.points[0].peakBin == 49


def test_a_return_two_bins_off_is_not_the_lines(lib):
    """The strongest thing in the span is something else: the frame gives no point."""
    line = new_line(lib)
    assert push(lib, line, [900.0, 40.0, 5.0, 4.0, 3.0]) == 0
    assert line.count == 0


def test_the_weaker_return_at_the_cell_beats_a_stronger_one_off_it(lib):
    line = new_line(lib)
    assert push(lib, line, [900.0, 40.0, 5.0, 300.0, 20.0]) == 1
    assert line.points[0].peakBin == 51


def test_the_point_carries_the_bins_doppler(lib):
    line = new_line(lib)
    assert push(lib, line, [10.0, 40.0, 900.0, 60.0, 10.0], phases=[0.0, 0.0, 1.0, 0.0, 0.0]) == 1
    assert line.points[0].dopplerPhaseRad == pytest.approx(1.0, abs=1e-4)
    assert line.points[0].dopplerAliasMps != 0.0


def test_a_full_line_and_an_oversized_span_take_nothing(lib):
    line = new_line(lib)
    line.count = fw.BALL_LINE_POINTS
    assert push(lib, line, [10.0, 40.0, 900.0, 60.0, 10.0]) == 0
    line = new_line(lib)
    assert push(lib, line, [10.0] * 6) == 0
    assert push(lib, line, []) == 0


# --- the judgement ----------------------------------------------------------------------


def test_the_defaults(lib):
    cfg = fw.BallLineCfg()
    lib.l3_ball_line_cfg_defaults(ctypes.byref(cfg))
    assert (cfg.minPoints, cfg.minCoherent) == (6, 4)
    assert cfg.minCoherentShare == pytest.approx(0.6)
    assert cfg.coherentTolMps == pytest.approx(1.0)
    # A quarter of the alias span: the alias named by the range rate is beyond doubt.
    assert cfg.maxOffsetMps == pytest.approx(4.5) and cfg.maxOffsetMps < SPAN / 2
    assert cfg.agreeMps == pytest.approx(4.5)


@pytest.mark.parametrize("speed", [22.0, 50.0, 71.3])
def test_one_mover_is_judged_a_ball_at_its_speed(lib, speed):
    line = mover(lib, speed=speed)
    assert judge(lib, line)
    assert why(line) == "none"
    assert line.coherent == line.count == 12
    assert line.rateMps == pytest.approx(speed, abs=0.05)
    assert line.speedMps == pytest.approx(speed, abs=0.05)
    assert all(line.points[index].coherent for index in range(12))


def test_the_speed_is_the_doppler_in_the_alias_the_range_rate_names(lib):
    """The points advance at 50 m/s and report the Doppler of 52: the range
    rate is rough, the Doppler precise, and 52 is the answer."""
    line = mover(lib, speed=50.0, dopplers=[alias(52.0)] * 12)
    assert judge(lib, line)
    assert line.rateMps == pytest.approx(50.0, abs=0.05)
    assert line.offsetMps == pytest.approx(2.0, abs=0.05)
    assert line.speedMps == pytest.approx(52.0, abs=0.05)


def test_a_negative_offset_is_signed(lib):
    """The wrap is signed: a Doppler under the range rate gives a lower speed."""
    line = mover(lib, speed=50.0, dopplers=[alias(47.0)] * 12)
    assert judge(lib, line)
    assert line.offsetMps == pytest.approx(-3.0, abs=0.05)
    assert line.speedMps == pytest.approx(47.0, abs=0.05)


def test_too_few_points_are_not_judged(lib):
    line = mover(lib, points=5)
    assert not judge(lib, line)
    assert why(line) == "few" and line.speedMps == 0.0


def test_points_that_share_no_doppler_are_not_one_mover(lib):
    dopplers = [-8.0, -5.1, -2.2, 0.9, 3.8, 6.7, -7.3, -4.0, -1.1, 2.0, 5.2, 8.1]
    line = mover(lib, dopplers=dopplers)
    assert not judge(lib, line)
    assert why(line) == "incoherent"


def test_a_doppler_that_is_not_the_lines_range_rate_is_refused(lib):
    """Coherent, but half an alias span from the rate: which alias it is cannot be told."""
    line = mover(lib, speed=50.0, dopplers=[alias(50.0 + 8.0)] * 12)
    assert not judge(lib, line)
    assert why(line) == "offset" and line.coherent == 12


def test_stray_head_points_are_flagged_and_left_out_of_the_rate(lib):
    """The line's first frames catch the club beside the tee: other Dopplers,
    ranges that hang back. The rate is fitted again through the ball's own points."""
    speed = 46.0
    line = mover(lib, speed=speed, points=12)
    for index, (doppler, back) in enumerate([(3.4, 3.0), (-1.2, 4.5), (6.0, 2.0)]):
        line.points[index].dopplerAliasMps = doppler
        line.points[index].rangeBin -= back
    assert judge(lib, line)
    assert [line.points[index].coherent for index in range(12)] == [0, 0, 0] + [1] * 9
    assert line.coherent == 9
    assert line.rateMps == pytest.approx(speed, abs=0.05)
    assert line.speedMps == pytest.approx(speed, abs=0.05)


def test_a_judgement_starts_from_nothing(lib):
    """Judging again after the points changed keeps no flag from before."""
    line = mover(lib)
    assert judge(lib, line)
    line.count = 3
    assert not judge(lib, line)
    assert line.coherent == 0 and not any(line.points[index].coherent for index in range(3))
    assert (line.rateMps, line.offsetMps, line.speedMps) == (0.0, 0.0, 0.0)


@pytest.mark.parametrize("bin_width,span", [(0.0, SPAN), (BIN_M, 0.0)])
def test_a_judgement_needs_the_radars_scales(lib, bin_width, span):
    line = mover(lib)
    assert not lib.l3_ball_line_judge(ctypes.byref(line), bin_width, span)
    assert why(line) == "few"


# --- does it replace the live launch? ------------------------------------------------


def replaces(lib, line, launch) -> bool:
    return bool(
        lib.l3_ball_line_replaces(
            ctypes.byref(line), None if launch is None else ctypes.byref(launch)
        )
    )


def judged(lib, **kwargs) -> fw.BallLine:
    line = mover(lib, **kwargs)
    assert judge(lib, line)
    return line


def test_a_shot_without_a_launch_takes_the_lines(lib):
    line = judged(lib)
    assert replaces(lib, line, fw.Launch()) and why(line) == "adopt"
    line = judged(lib)
    assert replaces(lib, line, None) and why(line) == "adopt"


def test_a_live_launch_without_its_angle_is_replaced(lib):
    """Same speed or not: the line brings the points the angle fit needs."""
    line = judged(lib, speed=50.0)
    assert replaces(lib, line, live_launch(radial=50.0, speed=50.0, vla=False))
    assert why(line) == "adopt"


@pytest.mark.parametrize("radial,speed", [(50.5, 30.0), (31.0, 52.0)])
def test_a_live_launch_with_its_angle_at_the_lines_speed_stays(lib, radial, speed):
    """By its range rate or by its Doppler speed: the live track is the ball."""
    line = judged(lib, speed=50.0)
    assert not replaces(lib, line, live_launch(radial=radial, speed=speed))
    assert why(line) == "live"


def test_a_live_launch_at_another_speed_is_replaced_by_a_full_line(lib):
    line = judged(lib, speed=50.0, points=12)
    assert replaces(lib, line, live_launch(radial=27.0, speed=27.0))
    assert why(line) == "adopt"


def test_a_short_line_does_not_overrule_a_launch_with_its_angle(lib):
    """Five coherent points of eight: enough to give a shot a launch, not
    enough to take one the direction fit accepted (Mathijs 113421, 2026-12-04)."""
    line = mover(lib, speed=46.0, points=8)
    for index, doppler in enumerate([3.4, -1.2, 6.0]):
        line.points[index].dopplerAliasMps = doppler
    assert judge(lib, line) and line.coherent == 5
    assert not replaces(lib, line, live_launch(radial=63.7, speed=63.7))
    assert why(line) == "live"
    # The same line gives a shot that has no launch one.
    assert judge(lib, line)
    assert replaces(lib, line, fw.Launch()) and why(line) == "adopt"


def test_a_line_that_failed_the_judgement_replaces_nothing(lib):
    line = mover(lib, points=5)
    assert not judge(lib, line)
    assert not replaces(lib, line, fw.Launch())
    assert why(line) == "few", "the reason it failed is kept"


def test_the_reply_line(lib):
    line = judged(lib, speed=50.0, dopplers=[alias(51.5)] * 12)
    replaces(lib, line, fw.Launch())
    buf = ctypes.create_string_buffer(128)
    lib.l3_ball_line_format(ctypes.byref(line), buf, 128)
    assert buf.value.decode() == "ball_line why=adopt points=12 coherent=12 speed=51.50 offset=1.50"
    lib.l3_ball_line_format(ctypes.byref(new_line(lib)), buf, 128)
    assert buf.value.decode() == "ball_line why=none points=0 coherent=0 speed=0.00 offset=0.00"
    assert [lib.l3_ball_line_why_name(i).decode() for i in range(len(WHY))] == list(WHY)
    assert lib.l3_ball_line_why_name(99) == b"?"


def test_the_host_parses_the_boards_own_reply(lib):
    line = judged(lib, speed=50.0)
    replaces(lib, line, fw.Launch())
    buf = ctypes.create_string_buffer(128)
    lib.l3_ball_line_format(ctypes.byref(line), buf, 128)
    reply = (
        "triggerLog outward\noutward no_ball=0 score=9.10 frame=10 bin=48 speed=2.13 points=12 "
        f"ready=1 shot=4 us=52000\n{buf.value.decode()} launch=1\nDone\n"
    )
    verdict = parse_outward_reply(reply)
    assert verdict.ready and verdict.no_ball is False
    # The verdict's own fields are not the ball line's of the same name.
    assert verdict.points == 12 and verdict.bins_per_frame == pytest.approx(2.13)
    assert verdict.line_why == "adopt" and verdict.launch_replaced is True
    assert (verdict.line_points, verdict.line_coherent) == (12, 12)
    assert verdict.line_speed_mps == pytest.approx(50.0)
    assert verdict.to_dict()["launch_replaced"] is True


@pytest.mark.parametrize(
    "tail,why_name,replaced",
    [
        ("ball_line why=live points=9 coherent=9 speed=48.20 offset=0.31 launch=0\n", "live", False),
        ("ball_line why=none points=0 coherent=0 speed=0.00 offset=0.00 launch=0\n", "none", False),
        ("", None, False),  # an image before the ball search: no ball_line line
    ],
)
def test_a_reply_that_replaced_nothing(tail, why_name, replaced):
    reply = f"outward no_ball=0 score=4.00 frame=3 bin=40 speed=2.00 points=7 ready=1 shot=2 us=9\n{tail}Done\n"
    verdict = parse_outward_reply(reply)
    assert verdict.ready and verdict.line_why == why_name
    assert verdict.launch_replaced is replaced


def test_a_verdict_that_is_not_ready_carries_no_ball_line():
    verdict = parse_outward_reply("outward ready=0 why=freeze\nDone\n")
    assert not verdict.ready and verdict.line_why is None and verdict.launch_replaced is False


# --- the ball track adopts the line -----------------------------------------------------


def adopted_ball(lib, line):
    ball = Ball(lib)
    ball.arm()
    held = lib.l3_ball_track_adopt_line(ctypes.byref(ball.track), ctypes.byref(line))
    return ball, held


def flight_line(lib, *, speed=50.0, points=12) -> fw.BallLine:
    """A judged, adopted line leaving the armed origin just after impact."""
    first_frame = IMPACT_US // FRAME_US + 1
    line = mover(lib, speed=speed, points=points, first_frame=first_frame, first_bin=ORIGIN_BIN)
    for index in range(points):
        flown = speed * (line.points[index].timestampUs - IMPACT_US) * 1e-6
        line.points[index].rangeBin = ORIGIN_BIN + flown / BIN_M
    assert judge(lib, line) and replaces(lib, line, fw.Launch())
    return line


def test_the_track_holds_the_lines_points_at_the_lines_speed(lib):
    line = flight_line(lib, speed=50.0)
    ball, held = adopted_ball(lib, line)
    track = ball.track
    assert held == track.core.count == 12
    assert track.confirmed and track.done and track.fromLine
    assert ball.why == "tracked"
    point = fw.TrackPoint()
    for index in range(12):
        assert lib.l3_track_point(ctypes.byref(track.core), index, ctypes.byref(point))
        assert point.timestampUs == line.points[index].timestampUs
        assert point.frame == line.points[index].frame
        assert point.rangeBin == pytest.approx(line.points[index].rangeBin)
        assert point.rangeM == pytest.approx(line.points[index].rangeBin * BIN_M, rel=1e-5)
        assert point.radialVelocityMps == pytest.approx(50.0, abs=0.05)


def test_the_arming_is_kept(lib):
    """The tee, the origin and the impact time are the shot's, not the line's."""
    ball, _ = adopted_ball(lib, flight_line(lib))
    assert ball.track.armed
    assert ball.track.impactTimestampUs == IMPACT_US
    assert ball.track.originBin == pytest.approx(ORIGIN_BIN)
    assert ball.track.origin.x == pytest.approx(ORIGIN[0])


def test_the_launch_fits_every_point_of_an_adopted_line(lib):
    """The live launch stops at launchPoints (6); the search found the whole line."""
    ball, _ = adopted_ball(lib, flight_line(lib, speed=50.0, points=12))
    launch = fw.Launch()
    used = lib.l3_ball_track_launch(ctypes.byref(ball.track), ctypes.byref(launch))
    assert used == launch.points == 12 > ball.track.cfg.launchPoints
    assert launch.speedValid
    assert launch.radialSpeedMps == pytest.approx(50.0, abs=0.3)


def test_only_the_coherent_points_are_adopted(lib):
    line = flight_line(lib, points=12)
    line.points[0].coherent = 0
    line.points[5].coherent = 0
    ball, held = adopted_ball(lib, line)
    assert held == 10
    point = fw.TrackPoint()
    stamps = []
    for index in range(held):
        lib.l3_track_point(ctypes.byref(ball.track.core), index, ctypes.byref(point))
        stamps.append(point.timestampUs)
    assert line.points[0].timestampUs not in stamps and line.points[5].timestampUs not in stamps


def test_the_live_tracks_points_are_replaced_not_joined(lib):
    from test_iwr6843_firmware_ball_track import fly

    ball, _ = fly(lib, speed=60.0)
    live_count = ball.track.core.count
    assert live_count > 0 and not ball.track.fromLine
    line = flight_line(lib, speed=50.0, points=9)
    assert lib.l3_ball_track_adopt_line(ctypes.byref(ball.track), ctypes.byref(line)) == 9
    assert ball.track.core.count == 9


@pytest.mark.parametrize("case", ["unarmed", "not adopted", "empty"])
def test_nothing_is_adopted_and_the_track_is_untouched(lib, case):
    line = flight_line(lib)
    ball = Ball(lib)
    if case != "unarmed":
        ball.arm()
    if case == "not adopted":
        line.why = WHY["live"]
    if case == "empty":
        line.count = 0
    assert lib.l3_ball_track_adopt_line(ctypes.byref(ball.track), ctypes.byref(line)) == 0
    assert ball.track.core.count == 0 and not ball.track.fromLine and not ball.track.confirmed


def test_a_rearm_forgets_the_line(lib):
    ball, _ = adopted_ball(lib, flight_line(lib))
    lib.l3_ball_track_reset(ctypes.byref(ball.track))
    assert not ball.track.fromLine and ball.track.core.count == 0


# --- the replay of it on recordings -----------------------------------------------------

# Cormac's 2026-08-09 session (tests/radar/recordings): the settings the
# viewer replays them with, the tee band and the ball tracker's snr on.
NO_LIVE_LAUNCH = ("iwr6843_20260809_110216_790_005.l3dump", {"tee_bin": 43, "dest_bin": 49, "post_from_frame": 14, "snr": 3.0})
LIVE_ON_THE_BALL = ("iwr6843_20260809_114519_526_029.l3dump", {"tee_bin": 42, "dest_bin": 49, "post_from_frame": 9, "snr": 3.0})


def replay(lib, recording, *, ball_search):
    name, defaults = recording
    path = RECORDINGS / name
    if not path.exists():
        pytest.skip(f"{name} is not in this checkout")
    config = replay_config(ViewerOptions.for_recording({**defaults, "band_bins": 6.0, "ball_snr": 2.5}))
    config = dataclasses.replace(config, ball_search=ball_search)
    return fr.replay_dump(path.read_bytes(), config, lib=lib)


def test_the_search_is_off_unless_asked(lib):
    result = replay(lib, NO_LIVE_LAUNCH, ball_search=False)
    assert fr.ReplayConfig(tee_bin=43).ball_search is False
    assert result.ball_line is None
    assert result.launch is None, "the live tracker gives this shot no launch"


def test_a_shot_the_live_tracker_lost_gets_its_launch_from_the_line(lib):
    """Shot 005 of 2026-08-09: no live launch; the line holds 17 points that
    share a Doppler, and the launch is fitted through all of them."""
    result = replay(lib, NO_LIVE_LAUNCH, ball_search=True)
    line = result.ball_line
    assert line is not None and not line.no_ball
    assert line.why == "adopt" and line.adopted
    assert line.coherent >= 12 and line.coherent >= 0.9 * line.points
    assert result.live_launch is None
    launch = result.launch
    assert launch is not None and launch.points == line.coherent
    # Along the line of sight the line reads 45.2 m/s; along the fitted flight
    # line the settled points' Doppler reads 48.3 (#453).
    assert line.speed_mps == pytest.approx(45.2, abs=0.5)
    assert launch.speed_mps == pytest.approx(48.3, abs=0.5)
    assert launch.doppler_points >= 3
    assert launch.angle_why == "ok" and 15.0 < launch.vla_deg < 35.0
    assert result.ball_track.fromLine
    held = [point for point in result.ball_points if point.held]
    assert len(held) == line.coherent
    assert held == sorted(held, key=lambda point: point.timestamp_us)


def test_the_impact_fit_runs_again_with_the_adopted_line_as_its_ball_out(lib):
    """Shot 005: the live tracker gave the impact fit no ball out and it had no
    verdict. Run again on the line's points, the ball's own crossing of the tee
    range gives it one, measured against the same frozen impact time."""
    result = replay(lib, NO_LIVE_LAUNCH, ball_search=True)
    live, fit = result.live_impact_fit, result.impact_fit
    assert live.verdict == "none" and live.impact_us is None
    assert live.tracks["ball_out"].why == "missing"
    ball_out = fit.tracks["ball_out"]
    assert ball_out.why == "ok" and ball_out.points >= 3
    assert fit.verdict != "none" and fit.impact_us is not None
    # The line's own speed along the line of sight, and a time just before the
    # line's first point.
    assert ball_out.speed_mps == pytest.approx(result.ball_line.speed_mps, abs=2.0)
    held = [point for point in result.ball_points if point.held]
    assert 0.0 < held[0].timestamp_us - ball_out.time_us < 20_000.0
    # Against the time the shot froze, not against a time an earlier fit left.
    frozen = result.frozen_impact_timestamp_us
    assert fit.refined_minus_trigger_us == pytest.approx(fit.impact_us - frozen, abs=1.0)
    assert int(result.shot.impactTimestampUs) == fw.round_us(fit.impact_us)


def test_without_the_search_the_impact_fit_is_the_live_one(lib):
    result = replay(lib, NO_LIVE_LAUNCH, ball_search=False)
    assert result.live_impact_fit == result.impact_fit
    assert result.impact_fit.verdict == "none"


def test_a_live_launch_on_the_ball_is_left_as_it_was(lib):
    """Shot 029: the live launch has its angle and moves at the line's speed."""
    before = replay(lib, LIVE_ON_THE_BALL, ball_search=False)
    after = replay(lib, LIVE_ON_THE_BALL, ball_search=True)
    assert after.ball_line.why == "live" and not after.ball_line.adopted
    assert after.ball_line.coherent >= 6
    assert not after.ball_track.fromLine
    assert after.launch == before.launch == after.live_launch
    assert after.ball_points == before.ball_points
    # Nothing adopted: the impact fit is not run again.
    assert after.impact_fit == before.impact_fit == after.live_impact_fit
    assert int(after.shot.impactTimestampUs) == int(before.shot.impactTimestampUs)
    assert abs(after.ball_line.speed_mps - after.launch.radial_speed_mps) <= 4.5 or abs(
        after.ball_line.speed_mps - after.launch.speed_mps
    ) <= 4.5


def test_a_capture_that_never_fired_is_not_searched(lib):
    """No shot, no result, no ring frozen on the board: nothing to search."""
    name = "golfer_2026-09/iwr6843_20260919_185407_805_002.l3dump"
    result = replay(lib, (name, {"tee_bin": 34}), ball_search=True)
    assert result.fired_frame is None and not result.ball_track.armed
    assert result.ball_line is None and result.launch is None


# --- the board's wiring (l3_dump.c, not host-built) ----------------------------------------


def _source(start_marker: str) -> str:
    source = _L3_DUMP.read_text(encoding="utf-8")
    start = source.index(start_marker)
    return source[start : source.index("\n}\n", start)]


def test_the_board_searches_after_the_verdict_and_before_the_answer_is_cached():
    body = _source("static const char *l3_outwardRun(void)\n{")
    search = body.index("l3_outward_search(&gOutward, gFramePeriodUs, &gOutwardLine)")
    run = body.index("l3_ballLineRun();")
    assert search < run < body.index("gOutwardUs = ") < body.index("gOutwardShotId = gShotId;")


def test_the_board_judges_before_it_touches_the_track():
    body = _source("static void l3_ballLineRun(void)\n{")
    judge_at = body.index("l3_ball_line_judge(&gBallLine")
    replaces_at = body.index("l3_ball_line_replaces(&gBallLine, &gLaunch)")
    adopt_at = body.index("l3_ball_track_adopt_line(&gBallTrack, &gBallLine)")
    init_at = body.index("l3_ball_angles_init(&gBallAngles);")
    assert judge_at < replaces_at < adopt_at < init_at
    # Nothing to search on a no-ball verdict or a shot whose tracker never armed.
    assert "if (gOutwardNoBall || !gBallTrack.armed || gCapturePlan.loops == 0U) {" in body
    assert body.index("gOutwardNoBall || !gBallTrack.armed") < judge_at


def test_the_board_rebuilds_the_result_as_result_built_it_under_the_same_shot():
    body = _source("static void l3_ballLineRun(void)\n{")
    order = [
        "l3_ball_track_launch(&gBallTrack, &gLaunch)",
        # RESULT's own solve (settle, direction fit, Doppler speed), shared with it.
        "l3_ballSolve();",
        # The impact fit again, the line now its ball out.
        "l3_impactFitRun();",
        "l3_result_build(&gShot, &gBallTrack, &gLaunch, &gImpactFit, gShotId, gTrigDestBall,",
        "gBallLineAdopted = 1U;",
    ]
    at = [body.index(step) for step in order]
    assert at == sorted(at)
    assert "++gShotId" not in body, "the same shot, not a new one"
    assert body.count("l3_impactFitRun();") == 1
    assert "gShotResultReady" not in body
    assert "gImpactFrozenUs" not in body, "the frozen time is RESULT's, never the search's"


def test_the_board_keeps_each_adopted_points_channels_with_the_lines_speed():
    body = _source("static void l3_ballLineRun(void)\n{")
    assert "if (!point->coherent) {" in body
    assert "point->dopplerPhaseRad, gBallLine.speedMps, &gBallLineSnapshot);" in body
    assert "l3_ball_angles_keep(&gBallAngles, point->timestampUs, point->rangeBin," in body
    assert "l3_verticalResidual(&ringFrame, first - start + k, NULL, &gBallLineObs[k]);" in body


def test_the_boards_rows_are_stamped_in_the_trackers_clocks():
    """A pre frame at its number times the period (the club track's clock, the
    impact time's), a post frame by the measured deltas after the last pre frame."""
    body = _source("static void l3_ballLineRun(void)\n{")
    assert "frameIndex = gPreFramesCaptured - (actualPre - 1U - row);" in body
    assert "frameUs = frameIndex * (uint32_t)gFramePeriodUs;" in body
    assert "postUs += gFrameDeltaUs[slot];" in body
    assert "frameIndex = gPreFramesCaptured + (row - actualPre) + 1U;" in body
    # A point's row back from its frame number is the inverse of the above.
    assert "row = point->frame + actualPre - 1U - gPreFramesCaptured;" in body


def test_the_boards_ball_line_lives_in_hs_ram():
    """DATA_RAM has about 600 bytes left."""
    source = _L3_DUMP.read_text(encoding="utf-8")
    for decl in (
        "static l3_ball_line_t      gBallLine L3_HSRAM_DIAG;",
        "static l3_bin_obs_t        gBallLineObs[2U * L3_BALL_LINE_HALF + 1U] L3_HSRAM_DIAG;",
        "static l3_angle_snapshot_t gBallLineSnapshot L3_HSRAM_DIAG;",
    ):
        assert decl in source
    assert ctypes.sizeof(fw.BallLine) <= 1280
    # HS-RAM is not cleared at boot: the line is reset before anything reads it.
    body = _source("static void l3_ballLineRun(void)\n{")
    assert body.index("l3_ball_line_reset(&gBallLine, &cfg);") < body.index("if (gOutwardNoBall")


def test_the_cli_sends_the_ball_line_after_the_verdict():
    source = _L3_DUMP.read_text(encoding="utf-8")
    verdict = source.index(r'CLI_write("%s ready=1 shot=%u us=%u\n"')
    ball_line = source.index(r'CLI_write("%s launch=%u\n", line, (unsigned)gBallLineAdopted);')
    assert verdict < ball_line
    assert "l3_ball_line.c" in (_L3_DUMP.parent / "makefile").read_text(encoding="utf-8")
