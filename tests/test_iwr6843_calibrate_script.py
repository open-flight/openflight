"""scripts/iwr6843/calibrate.py: the calibration session's command line."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from openflight.iwr6843.calibration import ARRAY_DEPTH_M

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "iwr6843" / "calibrate.py"
spec = importlib.util.spec_from_file_location("iwr6843_calibrate", SCRIPT)
calibrate = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = calibrate
spec.loader.exec_module(calibrate)


def _args(*extra: str):
    return calibrate._build_parser().parse_args(  # pylint: disable=protected-access
        ["--tee-m", "1.9", *extra]
    )


def test_tee_and_net_are_tapes_from_the_enclosure_front_as_on_the_kiosk():
    tee, net = calibrate._ranges_from_tape(_args("--net-m", "4.6"))  # pylint: disable=protected-access
    assert tee == pytest.approx(1.9 + ARRAY_DEPTH_M)
    assert net == pytest.approx(4.6 + ARRAY_DEPTH_M)


def test_the_tapes_take_another_fronts_array_depth():
    """The enclosure repo's v1 radar front: the array about 16 mm behind the face."""
    tee, net = calibrate._ranges_from_tape(  # pylint: disable=protected-access
        _args("--net-m", "4.6"), 0.016
    )
    assert tee == pytest.approx(1.9 + 0.016)
    assert net == pytest.approx(4.6 + 0.016)


def test_without_a_net_there_is_no_net_range():
    _, net = calibrate._ranges_from_tape(_args())  # pylint: disable=protected-access
    assert net is None


def test_the_calibration_is_this_boards_unless_one_is_named():
    assert _args().cal is None
    assert _args("--cal", "mine.json").cal == "mine.json"
