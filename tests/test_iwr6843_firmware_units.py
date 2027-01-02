"""The sweep's units, firmware/iwr6843/l3_units.c.

The self-trigger's settings were tuned on one sweep (6 m over 128 bins, 2 ms
frames). Those that mean a distance, a speed or a duration follow the sweep a
radio profile runs; on the reference sweep every one comes out bit for bit as
it went in, which is what keeps recorded captures replaying unchanged.
"""

from __future__ import annotations

import ctypes
from pathlib import Path

import pytest

from openflight.iwr6843 import firmware_host as fw
from openflight.iwr6843.rf_limits import sdk_cfg
from openflight.iwr6843.sweep import read_sweep

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
SOURCE = (ROOT / "firmware" / "iwr6843" / "l3_units.c").read_text(encoding="utf-8")
PAUSED_CFG = CONFIG_DIR / "iwr6843_l3dump_paused_24f4ms_53bin_iq16_window_hann.cfg"
WIDE = sorted(p for p in CONFIG_DIR.glob("iwr6843_l3dump_*.cfg") if "_paused_" not in p.name)
FFT = 128


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_host"))


def units_for(lib, bin_m=0.0, wavelength_m=0.0, frame_us=0):
    units = fw.Units()
    lib.l3_units_set(ctypes.byref(units), bin_m, wavelength_m, frame_us)
    return units


def paused_units(lib):
    sweep = read_sweep(PAUSED_CFG)
    return units_for(
        lib, sweep.range_span_m / FFT, sweep.wavelength_m, round(sweep.frame_period_s * 1e6)
    )


def cfgs(lib, units):
    """Every module's settings: its defaults, then the sweep's units."""
    out = {}
    for name, struct in (
        ("trig", fw.TrigCfg),
        ("scan", fw.ScanCfg),
        ("track", fw.TrackCfg),
        ("ball", fw.BallTrackCfg),
        ("leave", fw.LeaveCfg),
        ("fit", fw.ImpactFitCfg),
    ):
        cfg = struct()
        defaults = {
            "trig": lib.l3_trig_cfg_defaults,
            "scan": lib.l3_scan_cfg_defaults,
            "track": lib.l3_track_cfg_defaults,
            "ball": lib.l3_ball_track_cfg_defaults,
            "leave": lib.l3_leave_cfg_defaults,
            "fit": lib.l3_impact_fit_cfg_defaults,
        }[name]
        defaults(ctypes.byref(cfg))
        if units is not None:
            getattr(lib, f"l3_units_{name}")(ctypes.byref(units), ctypes.byref(cfg))
        out[name] = cfg
    return out


def test_the_reference_sweep_changes_no_byte_of_any_setting(lib):
    reference = fw.Units()
    lib.l3_units_reference(ctypes.byref(reference))
    assert (reference.binScale, reference.frameScale) == (1.0, 1.0)
    plain = cfgs(lib, None)
    for frame_us in (0, 2000, 3000):
        # What the host sends for the shipped sweep, and what the board reads from it.
        for bin_m in (0.0, 6.0 / 128.0, 0.046843):
            scaled = cfgs(lib, units_for(lib, bin_m, 0.0048432, frame_us))
            for name, cfg in scaled.items():
                assert bytes(cfg) == bytes(plain[name]), (name, frame_us, bin_m)


@pytest.mark.parametrize("path", WIDE, ids=lambda p: p.name)
def test_every_shipped_wide_cfg_is_the_reference_sweep(lib, path):
    """The board derives the step and the wavelength from the cfg's codes; both snap."""
    rf = sdk_cfg(path.read_text(encoding="utf-8").splitlines())
    report = fw.RfReport()
    lib.l3_rf_describe(ctypes.byref(rf), ctypes.byref(report))
    bin_m = lib.l3_rf_bin_width_um(ctypes.byref(rf), FFT) * 1e-6
    wavelength_m = lib.l3_rf_wavelength_nm(ctypes.byref(report)) * 1e-9
    units = units_for(lib, bin_m, wavelength_m, report.framePeriodUs)
    assert units.binWidthM == 6.0 / 128.0
    assert (units.binScale, units.frameScale) == (1.0, 1.0)
    assert units.wavelengthM == ctypes.c_float(fw.UNITS_REF_WAVELENGTH_M).value
    # Bit for bit the loop period the board passed before.
    loop_s = ctypes.c_float(135e-6).value
    assert lib.l3_units_doppler_period(ctypes.byref(units), loop_s) == loop_s


def test_the_paused_sweep_keeps_distances_speeds_and_durations(lib):
    units = paused_units(lib)
    bin_m = units.binWidthM
    assert bin_m == pytest.approx(0.11897, abs=1e-4)
    assert units.framePeriodUs == 4000
    assert units.wavelengthM == pytest.approx(0.004935, abs=2e-6)
    plain = cfgs(lib, None)
    paused = cfgs(lib, units)
    ref_bin = fw.UNITS_REF_BIN_M

    # Distances: the same metres, to the nearest bin where the setting is whole bins.
    assert (paused["trig"].approachBins, paused["trig"].pastBins) == (5, 1)
    assert paused["trig"].approachBins * bin_m == pytest.approx(12 * ref_bin, abs=bin_m / 2)
    assert paused["scan"].clubBins == 6
    assert paused["leave"].clubNearBins * bin_m == pytest.approx(
        plain["leave"].clubNearBins * ref_bin, rel=1e-5
    )
    assert paused["fit"].bandSearchBins * bin_m == pytest.approx(
        plain["fit"].bandSearchBins * ref_bin, rel=1e-5
    )

    # Speeds: the same m/s out of bins per frame.
    def mps(bins_per_frame, width_m, frame_s):
        return bins_per_frame * width_m / frame_s

    for name, field in (("track", "gateBins"), ("leave", "startBins"), ("ball", "originGateBins")):
        assert mps(getattr(paused[name], field), bin_m, 4e-3) == pytest.approx(
            mps(getattr(plain[name], field), ref_bin, 2e-3), rel=1e-5
        ), field
    assert mps(paused["ball"].core.gateBins, bin_m, 4e-3) == pytest.approx(
        mps(plain["ball"].core.gateBins, ref_bin, 2e-3), rel=1e-5
    )
    # The leave stretch: the band's share as a distance, one frame of a 90 m/s ball as a speed.
    assert paused["scan"].leaveBins == 6

    # Durations: the same milliseconds.
    assert paused["leave"].clubHoldFrames * 4 == plain["leave"].clubHoldFrames * 2

    # A tolerance written in metres stays the same number of bins.
    assert paused["track"].maxAngleResidualM / bin_m == pytest.approx(
        plain["track"].maxAngleResidualM / ref_bin, rel=1e-5
    )
    assert paused["ball"].hyps.gateM / bin_m == pytest.approx(
        plain["ball"].hyps.gateM / ref_bin, rel=1e-5
    )
    # The region still passes the trigger's own check.
    paused["trig"].snr = 2.0
    assert lib.l3_trig_cfg_check(ctypes.byref(paused["trig"])) == 0


def test_tolerances_in_bins_and_counts_are_left_alone(lib):
    plain = cfgs(lib, None)
    paused = cfgs(lib, paused_units(lib))
    for name, fields in (
        ("leave", ("newBins", "confirmFrames", "confirmHits", "confirmBins")),
        ("track", ("maxMisses", "standingFrames", "maxSameBinPoints")),
        ("fit", ("fitPoints", "minPoints", "bandBins")),
        ("ball", ("stallFrames", "stallToleranceBins", "launchPoints")),
    ):
        for field in fields:
            assert getattr(paused[name], field) == getattr(plain[name], field), (name, field)


def test_the_doppler_readout_follows_the_wavelength(lib):
    units = paused_units(lib)
    period = lib.l3_units_doppler_period(ctypes.byref(units), 135e-6)
    # v = phase * 4.84 mm / (4 pi T'): T' shorter by 4.84 / 4.935 reads 2 % faster.
    assert 135e-6 / period == pytest.approx(units.wavelengthM / fw.UNITS_REF_WAVELENGTH_M, rel=1e-5)
    assert lib.l3_obs_velocity(0.0, 1.0, period) == pytest.approx(
        lib.l3_obs_velocity(0.0, 1.0, 135e-6) * 0.004935 / 0.00484, rel=1e-3
    )
    empty = fw.Units()
    assert lib.l3_units_doppler_period(ctypes.byref(empty), 135e-6) == pytest.approx(135e-6)


def test_the_same_step_test_is_what_the_board_holds_trackcfg_to(lib):
    assert lib.l3_units_same_step(6.0 / 128.0, 0.046843) == 1  # host and board rounding
    assert lib.l3_units_same_step(0.118972, 0.118903) == 1
    assert lib.l3_units_same_step(6.0 / 128.0, 0.118903) == 0  # the wide step on the paused cfg
    assert lib.l3_units_same_step(0.05, 0.0) == 0


def test_a_frame_longer_than_three_ms_scales_from_two(lib):
    assert units_for(lib, frame_us=3000).frameScale == 1.0
    assert units_for(lib, frame_us=4000).frameScale == 0.5
    assert lib.l3_units_frames(ctypes.byref(units_for(lib, frame_us=4000)), 10) == 5
    assert lib.l3_units_frames(ctypes.byref(units_for(lib, frame_us=12000)), 1) == 1  # never 0


def test_the_club_points_are_a_track_length_in_time(lib):
    paused = paused_units(lib)
    # Four points at 2 ms span 6 ms; three at 4 ms span 8.
    assert lib.l3_units_points(ctypes.byref(paused), 4) == 3
    assert lib.l3_units_points(ctypes.byref(paused), 3) == 3  # never under three
    assert lib.l3_units_points(ctypes.byref(paused), 8) == 5
    for frame_us in (0, 2000, 3000):
        units = units_for(lib, frame_us=frame_us)
        for points in range(0, 9):
            assert lib.l3_units_points(ctypes.byref(units), points) == points


def test_the_module_is_pure_c():
    for banned in ("CLI_write", "MMWave_", "#include <ti/", "Task_"):
        assert banned not in SOURCE
