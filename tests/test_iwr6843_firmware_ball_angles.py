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
