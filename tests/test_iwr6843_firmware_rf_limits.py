"""The firmware's radio-profile check, firmware/iwr6843/l3_rf_limits.c.

``captureCfg rf <off|wide|paused>`` names a profile and ``sensorStart`` refuses
a cfg that does not fit it. The check is a pure C module, compiled here for
the host, so the limits are tested without a board. Nothing here measures
what a board transmits.
"""

from __future__ import annotations

import ctypes
import random
from pathlib import Path

import pytest

from openflight.iwr6843 import firmware_host as fw
from openflight.iwr6843.rf_limits import (
    backoff_code,
    check_config,
    check_lines,
    sdk_cfg,
    with_backoff,
)

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
SHIPPED = sorted(CONFIG_DIR.glob("iwr6843_l3dump_*.cfg"))

WINDOW_US = 33_000
MIN_GAP_US = 2_000


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_host"))


def cfg_lines(
    *,
    backoff=197379,
    slope="100",
    start="60.0",
    frame_ms="2",
    masks=(1, 2, 4),
):
    lines = [f"profileCfg 0 {start} 7 3 38 {backoff} 0 {slope} 1 128 4000 0 0 30"]
    lines += [f"chirpCfg {i} {i} 0 0 0 0 0 {mask}" for i, mask in enumerate(masks)]
    lines.append(f"frameCfg 0 {len(masks) - 1} 12 0 {frame_ms} 1 0")
    return lines


# --- profile names -----------------------------------------------------------


@pytest.mark.parametrize("name", fw.RF_PROFILE_NAMES)
def test_profile_names_round_trip(lib, name):
    out = ctypes.c_uint8(99)

    assert lib.l3_rf_parse(name.encode(), ctypes.byref(out)) == 0
    assert out.value == fw.RF_PROFILE_NAMES.index(name)
    assert lib.l3_rf_name(out.value) == name.encode()


@pytest.mark.parametrize("text", [b"", b"WIDE", b"narrow", b"wide "])
def test_an_unknown_profile_is_refused_and_leaves_the_setting(lib, text):
    out = ctypes.c_uint8(7)

    assert lib.l3_rf_parse(text, ctypes.byref(out)) == -1
    assert out.value == 7


def test_off_checks_nothing(lib):
    """The power-up default: cfgs and hosts older than 1.2.0 keep working."""
    assert check_lines(lib, cfg_lines(backoff=0, slope="120"), "off").fits


# --- the wide profile --------------------------------------------------------


def test_wide_refuses_full_power(lib):
    verdict = check_lines(lib, cfg_lines(backoff=0), "wide")

    assert verdict.error == fw.RF_ERR_BACKOFF_LOW
    assert "3 dB" in verdict.reason


@pytest.mark.parametrize("backoff_db", [3, 6])
def test_wide_accepts_3_and_6_db(lib, backoff_db):
    assert check_lines(lib, cfg_lines(backoff=backoff_code(backoff_db)), "wide").fits


def test_wide_refuses_unequal_back_off(lib):
    # 0x060303: TX3 at 6 dB, the other two at 3.
    verdict = check_lines(lib, cfg_lines(backoff=0x060303), "wide")

    assert verdict.error == fw.RF_ERR_BACKOFF_UNEQUAL


def test_wide_refuses_one_transmitter_left_at_full_power(lib):
    assert check_lines(lib, cfg_lines(backoff=0x030003), "wide").error == fw.RF_ERR_BACKOFF_LOW


def test_the_back_off_of_an_unused_transmitter_does_not_matter(lib):
    # TX2 is never enabled, so its byte may be anything.
    assert check_lines(lib, cfg_lines(backoff=0x030003, masks=(1, 4)), "wide").fits


def test_wide_refuses_a_sweep_past_64_ghz(lib):
    # 106 MHz/us over 38 us ends at 64.03 GHz.
    verdict = check_lines(lib, cfg_lines(slope="106"), "wide")

    assert verdict.error == fw.RF_ERR_BAND_HIGH


def test_wide_refuses_a_sweep_that_starts_below_57_ghz(lib):
    assert check_lines(lib, cfg_lines(start="56.9"), "wide").error == fw.RF_ERR_BAND_LOW


def test_wide_refuses_two_transmitters_in_one_chirp(lib):
    verdict = check_lines(lib, cfg_lines(masks=(1, 3, 4)), "wide")

    assert verdict.error == fw.RF_ERR_TX_PER_CHIRP


def test_wide_refuses_a_chirp_with_no_transmitter(lib):
    assert check_lines(lib, cfg_lines(masks=(1, 0, 4)), "wide").error == fw.RF_ERR_TX_PER_CHIRP


@pytest.mark.parametrize(
    "chirp",
    [
        "chirpCfg 1 1 0 500 0 0 0 2",  # a start-frequency step
        "chirpCfg 1 1 0 0 40 0 0 2",  # a slope step
        "chirpCfg 1 1 0 0 0 2 0 2",  # a longer idle time
        "chirpCfg 1 1 1 0 0 0 0 2",  # another profile
    ],
)
def test_a_chirp_that_departs_from_the_profile_is_refused(lib, chirp):
    """The check reads the profile's sweep, so a chirp may not change it."""
    lines = cfg_lines()
    lines[2] = chirp

    assert check_lines(lib, lines, "wide").error == fw.RF_ERR_CHIRP_VARIES
    assert check_lines(lib, lines, "off").fits


def test_a_frame_chirp_with_no_chirp_cfg_is_refused(lib):
    lines = [line for line in cfg_lines() if not line.startswith("chirpCfg 2")]

    assert check_lines(lib, lines, "wide").error == fw.RF_ERR_TX_PER_CHIRP


def test_wide_asks_for_no_pause(lib):
    verdict = check_lines(lib, cfg_lines(frame_ms="2"), "wide")

    assert verdict.fits and "off_us_per_33ms=0" in verdict.line


@pytest.mark.parametrize("config", SHIPPED, ids=lambda p: p.stem)
def test_every_shipped_cfg_is_refused_as_it_is_on_disk(lib, config):
    """They carry 0 dB of back-off: the host sets it on the way to the board."""
    if "_paused_" in config.name:
        pytest.skip("the paused profile carries its own back-off")
    assert check_config(lib, config, "wide").error == fw.RF_ERR_BACKOFF_LOW


@pytest.mark.parametrize("config", SHIPPED, ids=lambda p: p.stem)
@pytest.mark.parametrize("backoff_db", [3, 6])
def test_every_shipped_cfg_passes_wide_with_the_hosts_back_off(lib, config, backoff_db):
    verdict = check_config(lib, config, "wide", backoff_db=backoff_db)

    assert verdict.fits, verdict.reason
    assert f"backoff_db={backoff_db},{backoff_db},{backoff_db}" in verdict.line


# --- the paused profile ------------------------------------------------------


def test_paused_accepts_4_ms_frames_with_16_66_ms_off(lib):
    verdict = check_lines(lib, cfg_lines(slope="39.4", frame_ms="4"), "paused")

    assert verdict.fits, verdict.reason
    assert "off_us_per_33ms=16660" in verdict.line
    assert "burst_us=1620" in verdict.line and "frame_us=4000" in verdict.line


@pytest.mark.parametrize("frame_ms", ["2", "3"])
def test_paused_refuses_2_and_3_ms_frames(lib, frame_ms):
    verdict = check_lines(lib, cfg_lines(slope="39.4", frame_ms=frame_ms), "paused")

    assert verdict.error == fw.RF_ERR_OFF_TIME


def test_paused_refuses_a_sweep_to_61_6_ghz(lib):
    # 42.2 MHz/us over 38 us ends at 61.60 GHz.
    verdict = check_lines(lib, cfg_lines(slope="42.2", frame_ms="4"), "paused")

    assert verdict.error == fw.RF_ERR_BAND_HIGH


def test_paused_refuses_full_power(lib):
    verdict = check_lines(lib, cfg_lines(backoff=0, slope="39.4", frame_ms="4"), "paused")

    assert verdict.error == fw.RF_ERR_BACKOFF_LOW


def test_the_full_band_sweep_does_not_fit_paused(lib):
    assert check_lines(lib, cfg_lines(frame_ms="4"), "paused").error == fw.RF_ERR_BAND_HIGH


# --- the off-time sum --------------------------------------------------------


def brute_force_off_us(burst_us: int, period_us: int) -> int:
    """Every whole-microsecond window start over one period."""
    worst = WINDOW_US
    for start in range(period_us, 2 * period_us):
        end = start + WINDOW_US
        total = 0
        k = start // period_us
        while k * period_us < end:
            low = max(start, k * period_us + burst_us)
            high = min(end, (k + 1) * period_us)
            if high - low >= MIN_GAP_US:
                total += high - low
            k += 1
        worst = min(worst, total)
    return worst


@pytest.mark.parametrize(
    ("period_us", "expected_us"),
    [
        (2_000, 0),
        (3_000, 0),
        (4_000, 16_660),  # seven pauses of 2.38 ms: 0.16 ms over the 16.5 ms asked
        (8_000, 24_520),
        (9_000, 24_520),
        (10_000, 25_140),
        (10_500, 26_140),
        (11_000, 26_140),
        (12_000, 26_140),
    ],
)
def test_worst_case_off_time_for_a_1_62_ms_burst(lib, period_us, expected_us):
    """The cases worked by hand for the United States rule (2027-01-02)."""
    assert lib.l3_rf_off_time_us(1_620, period_us) == brute_force_off_us(1_620, period_us)
    assert lib.l3_rf_off_time_us(1_620, period_us) == pytest.approx(expected_us, abs=20)


def test_the_off_time_matches_a_scan_of_every_window_position(lib):
    rng = random.Random(6843)
    for _ in range(60):
        period_us = rng.randint(2_100, 14_000)
        burst_us = rng.randint(1, period_us - 1)
        assert lib.l3_rf_off_time_us(burst_us, period_us) == brute_force_off_us(
            burst_us, period_us
        ), (burst_us, period_us)


def test_off_time_edges(lib):
    assert lib.l3_rf_off_time_us(0, 4_000) == WINDOW_US  # never on
    assert lib.l3_rf_off_time_us(4_000, 4_000) == 0  # never off
    assert lib.l3_rf_off_time_us(1_620, 0) == 0
    assert lib.l3_rf_off_time_us(2_001, 4_000) == 0  # a 1.999 ms pause does not count
    assert lib.l3_rf_off_time_us(2_000, 4_000) == 7 * 2_000  # a 2 ms pause does


# --- what the cfg transmits --------------------------------------------------


def describe(lib, lines):
    cfg = sdk_cfg(lines)
    report = fw.RfReport()
    lib.l3_rf_describe(ctypes.byref(cfg), ctypes.byref(report))
    return cfg, report


def test_the_full_band_sweep_in_plain_units(lib):
    _cfg, report = describe(lib, cfg_lines())

    assert report.startKhz == pytest.approx(60_000_000, abs=5)
    # The SDK truncates the slope code, so 100 MHz/us is sent as 99.977.
    assert report.endKhz == pytest.approx(63_799_100, abs=100)
    assert report.sampledKhz == pytest.approx(3_199_300, abs=100)
    assert list(report.backoffDb) == [3, 3, 3]
    assert report.txUsed == 0b111
    assert list(report.chirpTxEnable)[:3] == [1, 2, 4]
    assert (report.framePeriodUs, report.burstUs) == (2_000, 1_620)


def test_the_stats_rf_line(lib):
    verdict = check_lines(lib, cfg_lines(), "wide")

    assert verdict.line == (
        "profile=wide start_mhz=60000 end_mhz=63799 backoff_db=3,3,3 tx_masks=1,2,4 "
        "frame_us=2000 burst_us=1620 off_us_per_33ms=0"
    )


def test_the_line_never_claims_a_verdict(lib):
    line = check_lines(lib, cfg_lines(), "wide").line

    assert "compliant" not in line and "certified" not in line


def test_a_line_that_does_not_fit_is_empty(lib):
    _cfg, report = describe(lib, cfg_lines())
    out = ctypes.create_string_buffer(20)

    assert lib.l3_rf_format(fw.RF_PROFILE_WIDE, ctypes.byref(report), out, len(out)) == 0
    assert out.value == b""


def test_the_range_bin_and_the_wavelength_follow_the_sweep(lib):
    """What Part D1 will feed the trackers: today they assume 6 m / 128 and 4.84 mm."""
    cfg, report = describe(lib, cfg_lines())
    assert lib.l3_rf_bin_width_um(ctypes.byref(cfg), 128) == pytest.approx(46_875, rel=1e-3)
    assert lib.l3_rf_wavelength_nm(ctypes.byref(report)) == pytest.approx(4_840_000, rel=1e-3)

    cfg, report = describe(lib, cfg_lines(slope="39.4", frame_ms="4"))
    assert lib.l3_rf_bin_width_um(ctypes.byref(cfg), 128) == pytest.approx(118_900, rel=2e-3)
    assert lib.l3_rf_wavelength_nm(ctypes.byref(report)) == pytest.approx(4_935_000, rel=1e-3)


# --- the host's back-off -----------------------------------------------------


def test_with_backoff_sets_every_transmitter_and_nothing_else():
    lines = with_backoff(cfg_lines(backoff=0), 3)

    assert lines[0] == "profileCfg 0 60.0 7 3 38 197379 0 100 1 128 4000 0 0 30"
    assert lines[1:] == cfg_lines(backoff=0)[1:]
    assert backoff_code(6) == 394758


def test_with_backoff_refuses_a_short_profile_line():
    with pytest.raises(ValueError, match="TX power"):
        with_backoff(["profileCfg 0 60.0 7"], 3)
