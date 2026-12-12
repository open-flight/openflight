"""The antenna array's depth behind the enclosure front: default, calibration, override.

Tapes are read from the enclosure front; the radar measures range from its
antenna array, which sits ARRAY_DEPTH_M (27 mm) behind it on the
openflight-enclosure#12 radar front. On the enclosure repo's v1 front the board
seats about 11 mm further forward (about 16 mm deep), so a builder needs to say
so: per board in the calibration JSON, or per run on the command line.
"""

from __future__ import annotations

import json
import math

import pytest

from openflight.iwr6843.calibration import (
    ARRAY_DEPTH_M,
    MAX_ARRAY_DEPTH_M,
    Calibration,
    antenna_range_m,
    check_array_depth_m,
    resolve_array_depth_m,
)
from openflight.iwr6843.monitor import (
    DEFAULT_IWR6843_CONFIG,
    self_trigger_bin,
    self_trigger_from_flags,
    tee_global_bin,
)

# The v1 front's depth (a CAD estimate) and a tee tape where it changes the bin:
# 1.55 + 0.027 = 1.577 m -> bin 33.7 -> 34; 1.55 + 0.016 = 1.566 m -> 33.4 -> 33.
V1_DEPTH_M = 0.016
TEE_TAPE_M = 1.55


def _cal_file(tmp_path, **extra) -> str:
    raw = {
        "elem_phase_rad": [0.0] * 8,
        "elem_gain": [1.0] * 8,
        "tilt_deg": 10.0,
        "range_bias_const_m": 0.0,
        **extra,
    }
    path = tmp_path / "iwr6843_calibration.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return str(path)


def test_the_default_depth_is_the_27_mm_of_the_pr12_front_cad():
    assert ARRAY_DEPTH_M == pytest.approx(0.027)
    assert antenna_range_m(1.575) == pytest.approx(1.602)


def test_antenna_range_takes_another_depth():
    assert antenna_range_m(1.575, array_depth_m=V1_DEPTH_M) == pytest.approx(1.591)
    assert antenna_range_m(1.575, array_depth_m=0.0) == pytest.approx(1.575)


@pytest.mark.parametrize("bad", [-0.001, MAX_ARRAY_DEPTH_M + 0.001, math.nan, math.inf])
def test_a_depth_outside_the_enclosure_is_refused(bad):
    """Negative would put the array in front of the face; over 100 mm is a tape in
    centimetres or millimetres typed as metres."""
    with pytest.raises(ValueError, match="array depth"):
        check_array_depth_m(bad)
    with pytest.raises(ValueError, match="array depth"):
        antenna_range_m(1.575, array_depth_m=bad)


@pytest.mark.parametrize("good", [0.0, V1_DEPTH_M, ARRAY_DEPTH_M, MAX_ARRAY_DEPTH_M])
def test_depths_in_range_pass_through(good):
    assert check_array_depth_m(good) == good


def test_the_calibration_carries_this_boards_depth(tmp_path):
    assert Calibration.load(_cal_file(tmp_path)).array_depth_m == ARRAY_DEPTH_M
    assert Calibration.load(_cal_file(tmp_path, array_depth_m=V1_DEPTH_M)).array_depth_m == (
        V1_DEPTH_M
    )


def test_a_bad_depth_in_the_calibration_is_refused(tmp_path):
    with pytest.raises(ValueError, match="array depth"):
        _ = Calibration.load(_cal_file(tmp_path, array_depth_m=16)).array_depth_m


def test_resolve_prefers_the_flag_then_the_calibration_then_the_default(tmp_path):
    with_depth = _cal_file(tmp_path, array_depth_m=V1_DEPTH_M)
    assert resolve_array_depth_m(0.020, with_depth) == (0.020, "flag")
    assert resolve_array_depth_m(None, with_depth) == (V1_DEPTH_M, "calibration")
    assert resolve_array_depth_m(None, _cal_file(tmp_path)) == (ARRAY_DEPTH_M, "default")


def test_resolve_falls_back_when_the_calibration_is_unreadable(tmp_path):
    """The calibration load reports its own error later; the depth does not mask it."""
    assert resolve_array_depth_m(None, str(tmp_path / "missing.json")) == (
        ARRAY_DEPTH_M,
        "default",
    )
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert resolve_array_depth_m(None, str(broken)) == (ARRAY_DEPTH_M, "default")


def test_resolve_checks_the_flag_and_the_file(tmp_path):
    with pytest.raises(ValueError, match="array depth"):
        resolve_array_depth_m(-0.01, _cal_file(tmp_path))
    with pytest.raises(ValueError, match="array depth"):
        resolve_array_depth_m(None, _cal_file(tmp_path, array_depth_m=-1.0))


def test_the_depth_moves_the_tee_bin_on_a_v1_front():
    assert tee_global_bin(antenna_range_m(TEE_TAPE_M), DEFAULT_IWR6843_CONFIG) == 34
    assert (
        tee_global_bin(antenna_range_m(TEE_TAPE_M, array_depth_m=V1_DEPTH_M), DEFAULT_IWR6843_CONFIG)
        == 33
    )


def test_the_self_trigger_bin_follows_the_depth():
    """The tape bin adds the typical 0.03 m: at 1.565 m, 35 (34.60) and 34 (34.37)."""
    default = self_trigger_bin(1.565, DEFAULT_IWR6843_CONFIG)
    v1 = self_trigger_bin(1.565, DEFAULT_IWR6843_CONFIG, array_depth_m=V1_DEPTH_M)
    assert default - v1 == 1


def test_the_self_trigger_flags_pass_the_depth_on():
    config = self_trigger_from_flags(
        enabled=True,
        tee_from_front_m=TEE_TAPE_M,
        config_path=DEFAULT_IWR6843_CONFIG,
        array_depth_m=V1_DEPTH_M,
    )
    assert config.tee_bin == self_trigger_bin(
        TEE_TAPE_M, DEFAULT_IWR6843_CONFIG, array_depth_m=V1_DEPTH_M
    )
