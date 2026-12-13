"""Tests for the ball's angles settled at RESULT, firmware/iwr6843/l3_ball_angles.c.

A ball point's angles need the TDM alias, and the alias needs the ball's
speed to within 9 m/s, which a track's first points do not have. So every
point's channels are kept, and once the launch has a speed each held point is
estimated again with it. Snapshots come from the angle tests' array model;
identity calibration throughout.
"""

from __future__ import annotations

import ctypes
import math

import pytest

from openflight.iwr6843 import firmware_host as fw
from openflight.iwr6843.music import LAM
from tests.test_iwr6843_firmware_angle import DEG, TAU_S, estimate, identity_cal, synth_snapshot

BIN_M = 6.0 / 128
FRAME_US = 2400
V_BALL = 56.0
ALIAS_STEP_MPS = LAM / (2.0 * 3 * TAU_S)  # 17.9 m/s
BOTH = fw.ANGLE_AZIMUTH | fw.ANGLE_ELEVATION
AZ_DEG, EL_DEG = 3.0, -7.0


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_host"))


class Flight:
    """A ball track core, one point per frame, and the store its channels go in."""

    def __init__(self, lib, *, points=6, speed=V_BALL):
        self.lib = lib
        self.cal = identity_cal(lib)
        cfg = fw.TrackCfg()
        lib.l3_track_cfg_defaults(ctypes.byref(cfg))
        self.core = fw.ClubTrack()
        lib.l3_track_init(ctypes.byref(self.core), ctypes.byref(cfg))
        self.kept = fw.BallAngles()
        lib.l3_ball_angles_init(ctypes.byref(self.kept))
        for index in range(points):
            point = fw.TrackPoint()
            point.frame = 10 + index
            point.timestampUs = (10 + index) * FRAME_US
            point.rangeM = 2.0 + speed * index * FRAME_US * 1e-6
            point.rangeBin = point.rangeM / BIN_M
            lib.l3_track_append_point(ctypes.byref(self.core), ctypes.byref(point))

    def point(self, index) -> fw.TrackPoint:
        point = fw.TrackPoint()
        assert self.lib.l3_track_point(ctypes.byref(self.core), index, ctypes.byref(point)) == 1
        return point

    def keep(
        self, index, *, v_first, v_true=V_BALL, az_deg=AZ_DEG, el_deg=EL_DEG, estimate_now=True
    ):
        """The point's channels as the board keeps them: taken from a ball at
        v_true, first estimated with v_first resolving the alias."""
        point = self.point(index)
        snap = synth_snapshot(self.lib, az_deg=az_deg, el_deg=el_deg, v_radial=v_true)
        snap.radialVelocityMps = v_first
        self.lib.l3_ball_angles_keep(
            ctypes.byref(self.kept), point.timestampUs, point.rangeBin, ctypes.byref(snap)
        )
        if estimate_now:
            _, obs = estimate(self.lib, snap, self.cal)
            self.lib.l3_track_set_point_angles(
                ctypes.byref(self.core),
                index,
                obs.azimuthRad,
                obs.elevationRad,
                BOTH,
                obs.confidence,
            )

    def settle(self, *, speed=V_BALL):
        report = fw.BallAnglesReport()
        settled = self.lib.l3_ball_angles_settle(
            ctypes.byref(self.kept),
            ctypes.byref(self.cal),
            speed,
            ctypes.byref(self.core),
            ctypes.byref(report),
        )
        return settled, report


def test_the_host_mirrors_match_the_c_layout(lib):
    assert ctypes.sizeof(fw.BallAngles) == lib.l3_ball_angles_size()
    assert fw.L3_BALL_ANGLES_DEPTH == fw.TRACK_POINTS


def test_the_doppler_speed_is_the_motion_phase_inverted(lib):
    for v in (-20.0, 0.0, 35.0, 80.0):
        phase = lib.l3_angle_motion_phase(v, TAU_S)
        assert lib.l3_angle_doppler_mps(phase, TAU_S) == pytest.approx(v, abs=1e-3)
    assert lib.l3_angle_doppler_mps(1.0, 0.0) == 0.0


def test_a_point_estimated_with_an_immature_speed_is_thrown_off_until_settled(lib):
    """The range rate over two points is off by a whole alias step as often as
    not: the first estimate takes another class and reads degrees away."""
    flight = Flight(lib)
    for index in range(6):
        flight.keep(index, v_first=V_BALL - ALIAS_STEP_MPS if index < 3 else V_BALL)
    for index in range(3):
        before = flight.point(index)
        off = math.hypot(before.azimuthRad / DEG - AZ_DEG, before.elevationRad / DEG - EL_DEG)
        assert off > 5.0, "the wrong alias class is not a small error"
    settled, report = flight.settle()
    assert settled == 6
    assert (report.held, report.settled, report.realiased) == (6, 6, 3)
    assert (report.added, report.missing) == (0, 0)
    for index in range(6):
        after = flight.point(index)
        assert after.azimuthRad / DEG == pytest.approx(AZ_DEG, abs=0.3)
        assert after.elevationRad / DEG == pytest.approx(EL_DEG, abs=0.3)
        assert after.anglesValid == BOTH and after.angleConfidence > 0.8


def test_settling_moves_the_point_to_where_its_new_angles_put_it(lib):
    flight = Flight(lib, points=2)
    flight.keep(0, v_first=V_BALL + ALIAS_STEP_MPS)
    flight.keep(1, v_first=V_BALL)
    wrong = flight.point(0).position
    wrong = (wrong.x, wrong.y, wrong.z)
    flight.settle()
    point = flight.point(0)
    assert math.dist((point.position.x, point.position.y, point.position.z), wrong) > 0.1
    assert point.position.z / point.rangeM == pytest.approx(math.sin(EL_DEG * DEG), abs=0.01)
    assert fw.FILTER_HYP_NAMES[point.filterHypothesis] == "unfiltered"


def test_a_tracks_first_point_gets_its_angles_at_result(lib):
    """It had no range rate when it was appended, so no estimate; its channels
    were kept all the same."""
    flight = Flight(lib, points=4)
    flight.keep(0, v_first=0.0, estimate_now=False)
    for index in range(1, 4):
        flight.keep(index, v_first=V_BALL)
    assert flight.point(0).anglesValid == 0
    settled, report = flight.settle()
    assert settled == 4 and report.added == 1 and report.realiased == 0
    first = flight.point(0)
    assert first.anglesValid == BOTH
    assert first.elevationRad / DEG == pytest.approx(EL_DEG, abs=0.3)


def test_a_point_with_another_doppler_keeps_its_angles(lib):
    """Another mover in the ball's bin shows in its Doppler; dropping such
    points gained no launch angle on the recorded sessions, so none is."""
    flight = Flight(lib)
    for index in range(6):
        flight.keep(index, v_first=V_BALL, v_true=V_BALL + (5.0 if index == 0 else 0.3))
    settled, report = flight.settle()
    assert settled == 6 and report.missing == 0
    assert all(flight.point(index).anglesValid == BOTH for index in range(6))


def test_a_point_without_kept_channels_is_left_as_it_was(lib):
    flight = Flight(lib, points=3)
    flight.keep(1, v_first=V_BALL)
    lib.l3_track_set_point_angles(ctypes.byref(flight.core), 0, 0.2, -0.1, BOTH, 0.5)
    settled, report = flight.settle()
    assert settled == 1 and report.missing == 2
    untouched = flight.point(0)
    assert untouched.azimuthRad == pytest.approx(
        0.2
    ) and untouched.angleConfidence == pytest.approx(0.5)
    assert flight.point(2).anglesValid == 0


def test_channels_are_found_by_timestamp_and_range_bin(lib):
    """Two candidates can share a frame: the timestamp alone is not the point."""
    kept = fw.BallAngles()
    lib.l3_ball_angles_init(ctypes.byref(kept))
    near = synth_snapshot(lib, az_deg=0.0, el_deg=5.0)
    far = synth_snapshot(lib, az_deg=0.0, el_deg=-5.0)
    lib.l3_ball_angles_keep(ctypes.byref(kept), 24_000, 44.25, ctypes.byref(near))
    lib.l3_ball_angles_keep(ctypes.byref(kept), 24_000, 51.5, ctypes.byref(far))
    found = lib.l3_ball_angles_find(ctypes.byref(kept), 24_000, 51.5)
    assert found and found.contents.snapshot.channel[0].im == pytest.approx(far.channel[0].im)
    found = lib.l3_ball_angles_find(ctypes.byref(kept), 24_000, 44.25)
    assert found and found.contents.snapshot.channel[0].im == pytest.approx(near.channel[0].im)
    assert not lib.l3_ball_angles_find(ctypes.byref(kept), 24_000, 47.0)
    assert not lib.l3_ball_angles_find(ctypes.byref(kept), 26_400, 44.25)


def test_a_point_kept_twice_reads_its_latest_channels(lib):
    kept = fw.BallAngles()
    lib.l3_ball_angles_init(ctypes.byref(kept))
    first = synth_snapshot(lib, az_deg=0.0, el_deg=5.0)
    again = synth_snapshot(lib, az_deg=0.0, el_deg=-5.0)
    lib.l3_ball_angles_keep(ctypes.byref(kept), 24_000, 44.25, ctypes.byref(first))
    lib.l3_ball_angles_keep(ctypes.byref(kept), 24_000, 44.25, ctypes.byref(again))
    found = lib.l3_ball_angles_find(ctypes.byref(kept), 24_000, 44.25)
    assert found.contents.snapshot.channel[0].im == pytest.approx(again.channel[0].im)


def test_the_store_holds_as_many_points_as_the_track_and_drops_the_oldest(lib):
    kept = fw.BallAngles()
    lib.l3_ball_angles_init(ctypes.byref(kept))
    snap = synth_snapshot(lib, az_deg=0.0, el_deg=0.0)
    total = fw.L3_BALL_ANGLES_DEPTH + 3
    for index in range(total):
        lib.l3_ball_angles_keep(ctypes.byref(kept), 1000 * index, 40.0 + index, ctypes.byref(snap))
    assert kept.count == fw.L3_BALL_ANGLES_DEPTH
    for index in range(total):
        found = lib.l3_ball_angles_find(ctypes.byref(kept), 1000 * index, 40.0 + index)
        assert bool(found) == (index >= 3), "the newest DEPTH are the ones a track can hold"


# --- l3_ball_track_settle_angles: the launch's speed resolves the alias -------------


def _ball_track(lib, flight: Flight, *, confirmed=True) -> fw.BallTrack:
    cfg = fw.BallTrackCfg()
    lib.l3_ball_track_cfg_defaults(ctypes.byref(cfg))
    track = fw.BallTrack()
    lib.l3_ball_track_init(ctypes.byref(track), ctypes.byref(cfg))
    track.core = flight.core
    track.confirmed = 1 if confirmed else 0
    return track


def _launch(speed=V_BALL, *, valid=True) -> fw.Launch:
    launch = fw.Launch()
    launch.radialSpeedMps = speed
    launch.speedMps = speed
    launch.speedValid = 1 if valid else 0
    return launch


def test_the_ball_track_settles_with_the_launchs_range_only_speed(lib):
    flight = Flight(lib)
    for index in range(6):
        flight.keep(
            index,
            v_first=V_BALL - ALIAS_STEP_MPS if index < 2 else V_BALL,
        )
    track = _ball_track(lib, flight)
    launch = _launch()
    report = fw.BallAnglesReport()
    settled = lib.l3_ball_track_settle_angles(
        ctypes.byref(track),
        ctypes.byref(flight.kept),
        ctypes.byref(flight.cal),
        ctypes.byref(launch),
        ctypes.byref(report),
    )
    assert settled == 6
    assert report.realiased == 2
    point = fw.TrackPoint()
    lib.l3_track_point(ctypes.byref(track.core), 0, ctypes.byref(point))
    assert point.elevationRad / DEG == pytest.approx(EL_DEG, abs=0.3)


@pytest.mark.parametrize("case", ["unconfirmed", "no speed", "zero speed"])
def test_without_a_confirmed_track_and_a_speed_nothing_is_touched(lib, case):
    flight = Flight(lib, points=3)
    for index in range(3):
        flight.keep(index, v_first=V_BALL - ALIAS_STEP_MPS)
    before = flight.point(0).elevationRad
    track = _ball_track(lib, flight, confirmed=case != "unconfirmed")
    launch = _launch(0.0 if case == "zero speed" else V_BALL, valid=case != "no speed")
    report = fw.BallAnglesReport()
    settled = lib.l3_ball_track_settle_angles(
        ctypes.byref(track),
        ctypes.byref(flight.kept),
        ctypes.byref(flight.cal),
        ctypes.byref(launch),
        ctypes.byref(report),
    )
    assert settled == 0 and report.held == 3 and report.settled == 0
    point = fw.TrackPoint()
    lib.l3_track_point(ctypes.byref(track.core), 0, ctypes.byref(point))
    assert point.elevationRad == pytest.approx(before)
    # A NULL report is allowed.
    assert (
        lib.l3_ball_track_settle_angles(
            ctypes.byref(track),
            ctypes.byref(flight.kept),
            ctypes.byref(flight.cal),
            ctypes.byref(launch),
            None,
        )
        == 0
    )


def test_the_report_carries_the_points_median_doppler_not_the_range_rate(lib):
    """The range rate that names the alias is metres per second rougher than
    the Doppler it resolves: a launch speed 4 m/s off still reads the ball's."""
    flight = Flight(lib)
    for index in range(6):
        flight.keep(index, v_first=V_BALL, v_true=V_BALL + 0.2 * index)
    settled, report = flight.settle(speed=V_BALL - 4.0)
    assert settled == 6
    assert report.dopplerMps == pytest.approx(V_BALL + 0.6, abs=0.1), "the upper middle of six"


def test_the_report_formats_as_a_status_line(lib):
    flight = Flight(lib)
    for index in range(6):
        flight.keep(index, v_first=V_BALL - ALIAS_STEP_MPS if index < 2 else V_BALL)
    _, report = flight.settle()
    line = fw.c_text(lib.l3_ball_angles_format, ctypes.byref(report), cap=120)
    assert line.startswith("ballangles held=6 settled=6 realiased=2 added=0 missing=0 doppler=")
    assert float(line.rsplit("=", 1)[1]) == pytest.approx(V_BALL, abs=0.1)
    assert lib.l3_ball_angles_format(ctypes.byref(report), ctypes.create_string_buffer(8), 8) > 8


def test_fewer_than_three_points_have_no_median(lib):
    flight = Flight(lib, points=2)
    flight.keep(0, v_first=V_BALL, v_true=V_BALL)
    flight.keep(1, v_first=V_BALL, v_true=V_BALL + 7.0)
    settled, report = flight.settle()
    assert settled == 2 and report.dopplerMps == 0.0


# --- the ball's speed from the settled points' Doppler (#453) ------------------------


def _radial_cosine(tee, u, r):
    """cos of the angle between the flight line (through tee along u) and the
    line of sight to the line's point at slant range r."""
    tee_u = sum(a * b for a, b in zip(tee, u))
    miss_sq = sum(a * a for a in tee) - tee_u * tee_u
    return math.sqrt(r * r - miss_sq) / r


def _direction(hla_deg, vla_deg):
    h, v = hla_deg * DEG, vla_deg * DEG
    return (math.cos(v) * math.cos(h), math.cos(v) * math.sin(h), math.sin(v))


TEE = (1.9, 0.0, -0.11)


def _report(dopplers) -> fw.BallAnglesReport:
    """A settle report by hand: point i settled with dopplers[i], None not settled."""
    report = fw.BallAnglesReport()
    report.held = len(dopplers)
    for index, value in enumerate(dopplers):
        if value is not None:
            report.settledMask |= 1 << index
            report.pointDopplerMps[index] = value
            report.settled += 1
    return report


def _speed(lib, report, core, tee=None, u=None):
    speed = ctypes.c_float(-1.0)
    used = lib.l3_ball_angles_speed(
        ctypes.byref(report),
        ctypes.byref(core),
        None if tee is None else ctypes.byref(fw.Vec3(*tee)),
        None if u is None else ctypes.byref(fw.Vec3(*u)),
        ctypes.byref(speed),
    )
    return used, speed.value


def test_the_report_names_each_settled_point_and_its_doppler(lib):
    flight = Flight(lib)
    for index in range(6):
        if index != 2:
            flight.keep(index, v_first=V_BALL, v_true=V_BALL + 0.2 * index)
    settled, report = flight.settle()
    assert settled == 5
    assert report.settledMask == 0b111011
    for index in (0, 1, 3, 4, 5):
        assert report.pointDopplerMps[index] == pytest.approx(V_BALL + 0.2 * index, abs=0.1)
    assert report.pointDopplerMps[2] == 0.0


def test_the_radial_cosine_is_the_flight_lines_angle_to_the_line_of_sight(lib):
    u = _direction(0.0, 20.0)
    tee, direction = fw.Vec3(*TEE), fw.Vec3(*u)
    for r in (2.0, 2.5, 4.0):
        got = lib.l3_ball_fit_radial_cosine(ctypes.byref(tee), ctypes.byref(direction), r)
        assert got == pytest.approx(_radial_cosine(TEE, u, r), abs=1e-5)
        assert 0.9 < got < 1.0, "a ball seen from behind flies nearly along the line of sight"
    # Further out the line of sight swings onto the flight line.
    far = lib.l3_ball_fit_radial_cosine(ctypes.byref(tee), ctypes.byref(direction), 50.0)
    assert far == pytest.approx(1.0, abs=1e-3)
    # A range the line never reaches has no cosine.
    assert lib.l3_ball_fit_radial_cosine(ctypes.byref(tee), ctypes.byref(direction), 0.3) == 0.0
    assert lib.l3_ball_fit_radial_cosine(ctypes.byref(tee), ctypes.byref(direction), 0.0) == 0.0


def test_the_speed_along_the_flight_line_undoes_each_points_cosine(lib):
    """A ball at 56 m/s launched 20 degrees up closes range at 52-54 m/s over
    its first 0.7 m: the Doppler reads 2-4 m/s low until each point's is
    divided by the cosine at its own range."""
    flight = Flight(lib)
    u = _direction(0.0, 20.0)
    ranges = [flight.point(index).rangeM for index in range(6)]
    report = _report([V_BALL * _radial_cosine(TEE, u, r) for r in ranges])
    used, radial = _speed(lib, report, flight.core)
    assert used == 6
    assert radial == pytest.approx(V_BALL * _radial_cosine(TEE, u, ranges[3]), abs=1e-3)
    assert V_BALL - radial > 2.5, "the line-of-sight speed is not the ball's"
    used, along = _speed(lib, report, flight.core, TEE, u)
    assert used == 6
    assert along == pytest.approx(V_BALL, abs=0.01)


def test_the_speed_is_the_median_so_one_other_mover_does_not_move_it(lib):
    """A point beside the club can carry the club's Doppler (Swisscanuck's shot B:
    60.4 on the first point, 56.0 on the rest)."""
    flight = Flight(lib)
    report = _report([V_BALL + 4.4, V_BALL, V_BALL + 0.1, V_BALL - 0.1, V_BALL, V_BALL + 0.2])
    used, speed = _speed(lib, report, flight.core)
    assert used == 6
    assert speed == pytest.approx(V_BALL + 0.1), "the upper middle of six"


def test_only_settled_points_count_and_three_are_needed(lib):
    flight = Flight(lib)
    used, speed = _speed(lib, _report([None, 50.0, None, 52.0, 51.0, None]), flight.core)
    assert (used, speed) == (3, pytest.approx(51.0))
    used, speed = _speed(lib, _report([None, 50.0, None, 52.0, None, None]), flight.core)
    assert (used, speed) == (0, -1.0), "under three the speed is left as it was"
    used, speed = _speed(lib, _report([None] * 6), flight.core)
    assert (used, speed) == (0, -1.0)


def test_a_point_seen_too_far_off_the_flight_line_is_left_out(lib):
    """Under L3_BALL_ANGLES_MIN_COSINE the division is a guess, not a correction."""
    flight = Flight(lib)
    steep = _direction(0.0, 80.0)
    ranges = [flight.point(index).rangeM for index in range(6)]
    cosines = [_radial_cosine(TEE, steep, r) for r in ranges]
    kept = [c for c in cosines if c >= fw.L3_BALL_ANGLES_MIN_COSINE]
    assert 3 <= len(kept) < 6, "the test needs both kinds of point"
    report = _report([30.0 * c for c in cosines])
    used, speed = _speed(lib, report, flight.core, TEE, steep)
    assert used == len(kept)
    assert speed == pytest.approx(30.0, abs=0.01)
    # With every point too far off, no speed.
    flat = _report([30.0] * 6)
    used, speed = _speed(lib, flat, flight.core, (0.2, 0.0, -2.9), _direction(0.0, 0.0))
    assert (used, speed) == (0, -1.0)


def _doppler_launch(*, vla_deg=None, hla_deg=None, speed=V_BALL - 3.0) -> fw.Launch:
    launch = _launch(speed)
    launch.launchPosition = fw.Vec3(*TEE)
    if vla_deg is not None:
        launch.vlaRad, launch.vlaValid = vla_deg * DEG, 1
    if hla_deg is not None:
        launch.hlaRad, launch.hlaValid = hla_deg * DEG, 1
    return launch


def _apply(lib, track, report, launch):
    return lib.l3_ball_track_doppler_speed(
        ctypes.byref(track), ctypes.byref(report), ctypes.byref(launch)
    )


def test_the_launch_takes_the_doppler_speed_along_its_fitted_vertical_angle(lib):
    flight = Flight(lib)
    u = _direction(0.0, 20.0)
    ranges = [flight.point(index).rangeM for index in range(6)]
    report = _report([V_BALL * _radial_cosine(TEE, u, r) for r in ranges])
    track = _ball_track(lib, flight)
    launch = _doppler_launch(vla_deg=20.0)
    assert _apply(lib, track, report, launch) == 6
    assert launch.speedMps == pytest.approx(V_BALL, abs=0.01)
    assert launch.dopplerPoints == 6
    assert launch.radialSpeedMps == pytest.approx(V_BALL - 3.0), "the range rate stays beside it"
    assert launch.velocity.x == pytest.approx(V_BALL * u[0], abs=0.01)
    assert launch.velocity.z == pytest.approx(V_BALL * u[2], abs=0.01)


def test_the_horizontal_angle_steers_the_velocity_but_not_the_speed(lib):
    """The azimuths are not calibrated: a horizontal angle 15 degrees off moved the
    corrected speed 4.8 mph on Max's 2026-12-03 session, so the correction takes
    the ball along the target line."""
    flight = Flight(lib)
    u = _direction(0.0, 20.0)
    ranges = [flight.point(index).rangeM for index in range(6)]
    report = _report([V_BALL * _radial_cosine(TEE, u, r) for r in ranges])
    track = _ball_track(lib, flight)
    launch = _doppler_launch(vla_deg=20.0, hla_deg=15.0)
    assert _apply(lib, track, report, launch) == 6
    assert launch.speedMps == pytest.approx(V_BALL, abs=0.01)
    steered = _direction(15.0, 20.0)
    assert launch.velocity.y == pytest.approx(V_BALL * steered[1], abs=0.01)


def test_without_a_vertical_angle_the_launch_takes_the_line_of_sight_speed(lib):
    flight = Flight(lib)
    report = _report([52.0, 52.4, 52.2, 52.6, 52.8, 53.0])
    track = _ball_track(lib, flight)
    launch = _doppler_launch(hla_deg=4.0)
    assert _apply(lib, track, report, launch) == 6
    assert launch.speedMps == pytest.approx(52.6)
    assert launch.dopplerPoints == 6
    assert (launch.velocity.x, launch.velocity.y, launch.velocity.z) == (0.0, 0.0, 0.0)


@pytest.mark.parametrize("case", ["unconfirmed", "no speed", "two settled", "faster than a ball"])
def test_the_range_rate_stays_when_the_doppler_has_no_say(lib, case):
    flight = Flight(lib)
    dopplers = [52.0, 52.4, 52.2, 52.6, 52.8, 53.0]
    if case == "two settled":
        dopplers = [52.0, None, None, None, None, 53.0]
    if case == "faster than a ball":
        dopplers = [150.0] * 6
    track = _ball_track(lib, flight, confirmed=case != "unconfirmed")
    launch = _doppler_launch(vla_deg=20.0)
    launch.speedValid = 0 if case == "no speed" else 1
    launch.velocity = fw.Vec3(1.0, 2.0, 3.0)
    assert _apply(lib, track, _report(dopplers), launch) == 0
    assert launch.speedMps == pytest.approx(V_BALL - 3.0)
    assert launch.dopplerPoints == 0
    assert (launch.velocity.x, launch.velocity.y, launch.velocity.z) == (1.0, 2.0, 3.0)


def test_the_launch_line_says_how_many_points_the_doppler_speed_is_from(lib):
    launch = _doppler_launch(vla_deg=20.0)
    assert " doppler=0 " in fw.c_text(lib.l3_launch_format, ctypes.byref(launch))
    launch.dopplerPoints = 7
    text = fw.c_text(lib.l3_launch_format, ctypes.byref(launch))
    assert " radial=53.00 doppler=7 hla=" in text
