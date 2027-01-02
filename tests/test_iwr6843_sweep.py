"""What a cfg's chirps put on the air, and the range scale that follows."""

from pathlib import Path

import pytest

from openflight.iwr6843.monitor import self_trigger_bin, tee_global_bin
from openflight.iwr6843.sweep import (
    PAUSED,
    WIDE,
    countable_off_time_s,
    fit_problems,
    range_span_m,
    read_sweep,
)
from openflight.iwr6843.tracking import RANGE_SPAN_M
from openflight.iwr6843.trigger_aim import tape_bin

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
WIDE_CFG = CONFIG_DIR / "iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg"
PAUSED_CFG = CONFIG_DIR / "iwr6843_l3dump_paused_24f4ms_53bin_iq16_window_hann.cfg"
SHIPPED = sorted(CONFIG_DIR.glob("iwr6843_l3dump_*.cfg"))
FULL_BAND = [path for path in SHIPPED if "_paused_" not in path.name]


def _cfg(tmp_path, profile, frame="frameCfg 0 2 12 0 2 1 0"):
    path = tmp_path / "radar.cfg"
    path.write_text(
        "\n".join(
            (
                profile,
                "chirpCfg 0 0 0 0 0 0 0 1",
                "chirpCfg 1 1 0 0 0 0 0 2",
                "chirpCfg 2 2 0 0 0 0 0 4",
                frame,
                "phaseCaptureCfg 6 53 9 10 53 7 10 53 36 8 1",
            )
        ),
        encoding="utf-8",
    )
    return path


class TestTheShippedFullBandProfiles:
    """Every profile before `paused` sweeps 60.0-63.8 GHz at full power."""

    @pytest.mark.parametrize("config", FULL_BAND, ids=lambda p: p.stem)
    def test_sweep_and_power(self, config):
        sweep = read_sweep(config)

        assert sweep.start_ghz == pytest.approx(60.0)
        assert sweep.end_ghz == pytest.approx(63.8)
        assert sweep.tx_backoff_db == (0, 0, 0)
        assert sweep.burst_s == pytest.approx(1.62e-3)

    @pytest.mark.parametrize("config", FULL_BAND, ids=lambda p: p.stem)
    def test_the_range_scale_is_the_6_m_the_host_always_used(self, config):
        # Exactly, not approximately: the board gets this number in trackCfg.
        assert range_span_m(config) == RANGE_SPAN_M

    @pytest.mark.parametrize("config", FULL_BAND, ids=lambda p: p.stem)
    def test_none_pauses_long_enough_to_count(self, config):
        """Gaps of 0.38 and 1.38 ms are under the 2 ms that counts."""
        assert read_sweep(config).off_time_s() == 0.0
        assert fit_problems(read_sweep(config), PAUSED)

    def test_the_centre_wavelength_is_the_firmware_constant(self):
        assert read_sweep(WIDE_CFG).wavelength_m == pytest.approx(0.00484, abs=5e-6)


class TestThePausedProfile:
    """60.0-61.5 GHz with a pause after every burst: the Americas fitting."""

    def test_it_stays_under_61_56_ghz(self):
        sweep = read_sweep(PAUSED_CFG)

        assert sweep.start_ghz == pytest.approx(60.0)
        assert 61.4 < sweep.end_ghz < 61.56

    def test_it_is_off_for_16_5_ms_of_any_33_ms(self):
        sweep = read_sweep(PAUSED_CFG)

        assert sweep.gap_s == pytest.approx(2.38e-3)
        # Seven whole gaps is the worst 33 ms: the window can cut the gap at
        # each end to just under 2 ms.
        assert sweep.off_time_s() == pytest.approx(7 * 2.38e-3, abs=1e-5)
        assert sweep.off_time_s() >= 16.5e-3

    def test_every_transmitter_is_backed_off_3_db(self):
        assert read_sweep(PAUSED_CFG).tx_backoff_db == (3, 3, 3)

    def test_it_fits_the_paused_limits(self):
        assert fit_problems(read_sweep(PAUSED_CFG), PAUSED) == []

    def test_a_range_bin_is_about_12_cm(self):
        assert range_span_m(PAUSED_CFG) / 128 == pytest.approx(0.119, abs=0.001)

    def test_the_loop_period_is_unchanged(self):
        from openflight.iwr6843.monitor import read_capture_config

        assert read_capture_config(PAUSED_CFG).loop_period_s == pytest.approx(135e-6)

    def test_the_wavelength_is_2_percent_longer_than_the_firmware_constant(self):
        """Known limit: the firmware solves angles with 4.84 mm."""
        assert read_sweep(PAUSED_CFG).wavelength_m == pytest.approx(0.004935, abs=5e-6)


class TestFitProblems:
    def test_a_sweep_past_the_band_edge(self, tmp_path):
        config = _cfg(
            tmp_path,
            "profileCfg 0 60.0 7 3 38 197379 0 42 1 128 4000 0 0 30",
            "frameCfg 0 2 12 0 4 1 0",
        )

        (problem,) = fit_problems(read_sweep(config), PAUSED)
        assert "61.60 GHz" in problem and "61.56" in problem

    def test_too_little_back_off(self, tmp_path):
        config = _cfg(
            tmp_path,
            "profileCfg 0 60.0 7 3 38 0 0 39.4 1 128 4000 0 0 30",
            "frameCfg 0 2 12 0 4 1 0",
        )

        (problem,) = fit_problems(read_sweep(config), PAUSED)
        assert "back-off" in problem

    def test_one_transmitter_left_at_full_power(self, tmp_path):
        # 0x030003: TX1 not backed off.
        config = _cfg(tmp_path, "profileCfg 0 60.0 7 3 38 196611 0 100 1 128 4000 0 0 30")

        assert read_sweep(config).tx_backoff_db == (3, 0, 3)
        assert any("back-off" in problem for problem in fit_problems(read_sweep(config), WIDE))

    def test_the_wide_limits_ask_for_no_pause(self, tmp_path):
        config = _cfg(tmp_path, "profileCfg 0 60.0 7 3 38 197379 0 100 1 128 4000 0 0 30")

        assert fit_problems(read_sweep(config), WIDE) == []

    def test_a_cfg_without_a_profile_is_refused(self, tmp_path):
        path = tmp_path / "empty.cfg"
        path.write_text("sensorStart\n", encoding="utf-8")

        with pytest.raises(ValueError, match="profileCfg"):
            read_sweep(path)


class TestCountableOffTime:
    def test_a_gap_under_2_ms_counts_for_nothing(self):
        assert countable_off_time_s(burst_s=1.62e-3, period_s=3e-3) == 0.0

    def test_a_gap_of_exactly_2_ms_counts(self):
        assert countable_off_time_s(burst_s=2e-3, period_s=4e-3) >= 7 * 2e-3 - 1e-5

    def test_no_burst_is_off_the_whole_window(self):
        assert countable_off_time_s(burst_s=0.0, period_s=4e-3) == pytest.approx(33e-3)

    def test_a_burst_as_long_as_the_period_is_never_off(self):
        assert countable_off_time_s(burst_s=4e-3, period_s=4e-3) == 0.0


class TestTheRangeScaleReachesTheBoard:
    """The tee and trigger bins follow the cfg's own bin width."""

    def test_the_tee_bin_of_a_paused_profile(self):
        # 1.70 m at 11.9 cm a bin, where the wide profiles say bin 36.
        assert tee_global_bin(1.70, PAUSED_CFG) == 14
        assert tee_global_bin(1.70, WIDE_CFG) == 36

    def test_the_tape_bin_takes_the_span(self):
        assert tape_bin(1.602, 0.066, None) == 36
        assert tape_bin(1.602, 0.066, None, span_m=range_span_m(PAUSED_CFG)) == 14

    def test_the_self_trigger_bin_of_a_paused_profile(self):
        assert self_trigger_bin(1.575, PAUSED_CFG) == 14
        # A 0.24 m offset is two 11.9 cm bins, not five 4.7 cm ones.
        assert self_trigger_bin(1.575, PAUSED_CFG, offset_m=0.24) == 16

    def test_the_wide_self_trigger_bin_is_unchanged(self):
        # 1.575 m tape + 0.027 m depth + 0.03 m correction, at 4.69 cm a bin.
        assert self_trigger_bin(1.575, WIDE_CFG) == 35

    def test_the_board_is_told_the_bin_width(self):
        from openflight.iwr6843 import firmware_checks

        wide = firmware_checks.track_config_command(WIDE_CFG).split()
        paused = firmware_checks.track_config_command(PAUSED_CFG).split()

        assert float(wide[2]) == 6.0 / 128
        assert float(paused[2]) == pytest.approx(0.11897, abs=1e-5)
        assert wide[1] == paused[1]  # the same 135 us loop


class TestDescribe:
    def test_the_log_line_says_what_is_sent_and_that_it_is_not_measured(self):
        line = read_sweep(PAUSED_CFG).describe()

        assert "60.00-61.50 GHz" in line
        assert "TX back-off 3 dB" in line
        assert "16.66 ms off per 33 ms" in line
        assert "11.9 cm" in line
        assert "not measured" in line
        assert "compliant" not in line and "certified" not in line
