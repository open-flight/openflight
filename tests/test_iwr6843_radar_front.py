"""Where the antenna array sits in the radar front, for the kiosk's tape readings."""

import json
import sys

import pytest

import openflight.server as server_module
from openflight.iwr6843.calibration import (
    ARRAY_ABOVE_EDGE_M,
    ARRAY_DEPTH_M,
    front_edge_to_antenna_m,
    resolve_array_above_edge_m,
    resolve_array_depth_m,
)


def _calibration(tmp_path, **values):
    path = tmp_path / "cal.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    return path


def test_flag_wins_over_calibration_over_default(tmp_path):
    path = _calibration(tmp_path, array_depth_m=0.016, array_above_edge_m=0.05)

    assert resolve_array_depth_m(0.02, path) == (0.02, "flag")
    assert resolve_array_depth_m(None, path) == (0.016, "calibration")
    assert resolve_array_above_edge_m(None, path) == (0.05, "calibration")
    assert resolve_array_depth_m(None, _calibration(tmp_path)) == (ARRAY_DEPTH_M, "default")
    assert resolve_array_above_edge_m(None, tmp_path / "missing.json") == (
        ARRAY_ABOVE_EDGE_M,
        "default",
    )


@pytest.mark.parametrize("value", [-0.001, 27, float("nan"), "deep"])
def test_a_value_that_is_not_a_depth_in_metres_is_refused(tmp_path, value):
    with pytest.raises(ValueError, match="array_depth_m"):
        resolve_array_depth_m(None, _calibration(tmp_path, array_depth_m=value))


def test_the_front_leans_back_with_the_tilt():
    assert front_edge_to_antenna_m(0.0) == ARRAY_DEPTH_M
    assert front_edge_to_antenna_m(10.4) == pytest.approx(0.0353, abs=1e-4)
    assert front_edge_to_antenna_m(45.0, 0.01, 0.1) == pytest.approx(0.11)


def test_the_server_refuses_a_depth_typed_in_millimetres(monkeypatch, capsys):
    monkeypatch.setattr(
        sys, "argv", ["openflight-server", "--iwr6843", "--iwr6843-array-depth-m", "27"]
    )

    with pytest.raises(SystemExit):
        server_module.main()

    assert "array_depth_m must be between 0 and 0.1 m" in capsys.readouterr().err
