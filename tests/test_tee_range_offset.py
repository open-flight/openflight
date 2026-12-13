"""scripts/analysis/tee_range_offset.py: the resting ball's bin against the tape."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

from openflight.iwr6843.board_calibration import BoardCalibration

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "analysis" / "tee_range_offset.py"


@pytest.fixture(scope="module")
def tro():
    spec = importlib.util.spec_from_file_location("tee_range_offset", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


BALL_HEIGHT_ABOVE_RADAR = 0.04 - 0.05


def _pick(tro, power, positions, **kwargs):
    bins = np.arange(30, 30 + len(power))
    return tro.pick_ball(
        np.asarray(power, dtype=float),
        bins,
        {30 + i: p for i, p in enumerate(positions)},
        ball_height_above_radar_m=BALL_HEIGHT_ABOVE_RADAR,
        **kwargs,
    )


def test_the_ball_is_the_strongest_peak_on_the_line_to_the_tee(tro):
    power = [1, 1, 1, 10, 40, 10, 1, 1, 1, 1]
    positions = [(0.0, 0.0)] * 10
    centroid, ratio, position, verdict = _pick(tro, power, positions)
    assert verdict == "rest-gone"
    assert centroid == pytest.approx(34.0)
    assert ratio == pytest.approx(40.0)
    assert position == (0.0, 0.0)


def test_the_centroid_leans_toward_the_stronger_neighbour(tro):
    power = [1, 1, 1, 1, 40, 20, 1, 1, 1, 1]
    centroid, *_ = _pick(tro, power, [(0.0, 0.0)] * 10)
    assert 34.0 < centroid < 35.0


def test_the_golfer_off_to_the_side_is_passed_over_for_the_weaker_ball(tro):
    # Max's iron shots: the golfer's legs (lateral -0.7 m) fill the far bins
    # and are far stronger than the ball.
    power = [1, 1, 1, 1, 1, 8, 1, 50, 400, 900, 300, 1]
    positions = [(0.0, 0.0)] * 7 + [(-0.7, 0.0)] * 5
    centroid, _, position, verdict = _pick(tro, power, positions)
    assert verdict == "rest-gone"
    assert centroid == pytest.approx(35.0, abs=0.2)
    assert position == (0.0, 0.0)


def test_a_golfer_filling_half_the_span_does_not_hide_the_ball(tro):
    # Against the median the ball would read 2x; against the floor it is 8x.
    power = [1, 1, 1, 8, 1, 40, 40, 40, 40, 40, 40, 1]
    positions = [(0.0, 0.0)] * 5 + [(-0.7, 1.0)] * 7
    centroid, ratio, _, verdict = _pick(tro, power, positions)
    assert verdict == "rest-gone"
    assert centroid == pytest.approx(33.0, abs=0.2)
    assert ratio == pytest.approx(8.0)


def test_a_return_above_the_tee_is_not_the_ball(tro):
    power = [1, 1, 1, 1, 30, 1, 1, 1, 1, 1]
    positions = [(0.0, 0.0)] * 4 + [(0.0, 0.9)] + [(0.0, 0.0)] * 5
    centroid, _, _, verdict = _pick(tro, power, positions)
    assert centroid is None
    assert verdict == "none: no peak where a ball on the tee would be"


def test_no_peak_over_the_floor_is_no_ball(tro):
    centroid, _, _, verdict = _pick(tro, [1, 2, 1, 2, 3, 2, 1, 2, 1, 2], [(0.0, 0.0)] * 10)
    assert centroid is None
    assert verdict.startswith("none: no peak")


def test_a_bin_without_an_angle_is_skipped(tro):
    power = [1, 1, 1, 1, 30, 1, 1, 10, 1, 1]
    positions = [(0.0, 0.0)] * 4 + [None] + [(0.0, 0.0)] * 5
    centroid, *_ = _pick(tro, power, positions)
    assert centroid == pytest.approx(37.0)


def _meta(windows):
    return {
        "n_frames": len(windows),
        "range_bin_starts": [w[0] for w in windows],
        "range_bin_counts": [w[1] for w in windows],
        "n_samples": 53,
    }


def test_rest_is_the_pre_window_less_its_last_frames_and_gone_the_last_covering_frames(tro):
    windows = [(20, 53)] * 9 + [(35, 53)] * 11 + [(61, 53)] * 4
    rest, gone, rest_window, gone_window = tro.rest_and_gone_frames(_meta(windows), 39)
    assert rest == list(range(7))
    assert gone == [16, 17, 18, 19]
    assert rest_window == (20, 53) and gone_window == (35, 53)


def test_a_post_window_that_misses_the_span_gives_no_pair(tro):
    windows = [(20, 53)] * 9 + [(61, 53)] * 15
    assert tro.rest_and_gone_frames(_meta(windows), 39) is None


def test_a_pre_window_that_misses_the_span_gives_no_pair(tro):
    windows = [(20, 20)] * 9 + [(35, 53)] * 15
    assert tro.rest_and_gone_frames(_meta(windows), 39) is None


def test_a_shorter_search_span_fits_a_post_window_that_starts_near_the_tape(tro):
    # Mathijs's 1.70 m dumps: tape bin 37, the post window starts at 35.
    windows = [(20, 53)] * 9 + [(35, 53)] * 11 + [(61, 53)] * 4
    assert tro.rest_and_gone_frames(_meta(windows), 37) is None
    split = tro.rest_and_gone_frames(_meta(windows), 37, short_bins=1)
    assert split is not None and split[1] == [16, 17, 18, 19]


def test_the_tape_bin_adds_the_array_depth_and_the_kiosk_bin_its_lead_and_offset(tro):
    setup = tro.Setup(1.8, 0.016, BoardCalibration.identity(), "test")
    assert setup.tape_bin == 39  # (1.8 + 0.016) / 0.046875 = 38.7
    assert setup.kiosk_trigger_bin == 41  # - 2 lead + 4 bins of 0.2 m
    assert tro.Setup(None, 0.016, BoardCalibration.identity(), "test").tape_bin is None


def test_the_session_log_supplies_tape_depth_and_calibration(tro, tmp_path):
    board = {
        "pitch_deg": 10.0,
        "yaw_deg": 0.0,
        "roll_deg": 0.0,
        "az_offset_rad": 0.0,
        "el_offset_deg": 0.0,
        "range_bias_m": 0.066,
        "elem_phase_rad": [0.0] * 8,
        "elem_gain": [1.0] * 8,
        "radar_height_m": 0.05,
    }
    entry = {
        "type": "session_start",
        "config": {
            "iwr6843": {
                "tee_slant_range_m": 1.9,
                "array_depth_m": 0.016,
                "board_calibration": board,
            }
        },
    }
    (tmp_path / "session_1.jsonl").write_text('{"type": "x"}\n' + __import__("json").dumps(entry))

    class Args:
        tape_m = None
        array_depth_m = None
        calibration = None

    setup = tro.resolve_setup(tmp_path, Args)
    assert setup.tape_m == 1.9 and setup.array_depth_m == 0.016
    assert setup.board.range_bias_m == 0.066 and setup.board.radar_height_m == 0.05
    assert setup.source == "tape:session depth:session cal:session"

    Args.tape_m = 1.5
    assert tro.resolve_setup(tmp_path, Args).tape_m == 1.5


def test_without_a_session_log_the_defaults_apply(tro, tmp_path):
    class Args:
        tape_m = None
        array_depth_m = None
        calibration = None

    setup = tro.resolve_setup(tmp_path, Args)
    assert setup.tape_m is None
    assert setup.source == "depth:default cal:reference"
