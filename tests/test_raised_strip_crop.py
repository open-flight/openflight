"""Opt-in 640x200 crop controls use the existing restart/provenance contract."""

import pytest

from openflight.camera.capture_runtime import (
    CameraCaptureRuntime,
    CameraCaptureSettings,
    vertical_crop_limits,
)


def test_640_strip_exposes_driver_output_row_limits_without_changing_defaults():
    assert vertical_crop_limits(640, 200) == {
        "min_px": -100,
        "max_px": 100,
        "step_px": 10,
    }
    assert vertical_crop_limits(320, 200) == {"min_px": -70, "max_px": 70, "step_px": 10}
    assert vertical_crop_limits(640, 400) is None
    assert vertical_crop_limits(640, 100) is None
    assert (CameraCaptureSettings().width, CameraCaptureSettings().height) == (640, 400)


@pytest.mark.parametrize("offset", [-100, -70, 100])
def test_raised_strip_restart_freezes_configured_offset_not_verified_sensor_crop(
    tmp_path, monkeypatch, offset
):
    parameter = tmp_path / "strip_y_offset"
    parameter.write_text("0\n", encoding="ascii")
    runtime = CameraCaptureRuntime(
        output_dir=tmp_path,
        settings=CameraCaptureSettings(width=640, height=200),
        vertical_offset_path=parameter,
    )
    runtime._running = True
    calls = []
    monkeypatch.setattr(runtime, "stop", lambda: calls.append("stop"))

    def start():
        calls.append("start")
        runtime._startup_capture_mode = runtime._capture_mode_startup_snapshot()

    monkeypatch.setattr(runtime, "start", start)
    status = runtime.update_vertical_crop(offset)

    assert calls == ["stop", "start"]
    assert status["vertical_offset_px"] == offset
    assert status["raw_crop_adjustable"] is True
    evidence = runtime._startup_capture_mode["driver"]["strip_y_offset"]
    assert evidence["value_px"] == offset
    assert evidence["meaning"] == "configured_module_parameter_not_effective_sensor_offset"
    assert runtime._startup_capture_mode["settings"]["height"] == 200


def test_failed_raised_strip_restart_restores_previous_parameter(tmp_path, monkeypatch):
    parameter = tmp_path / "strip_y_offset"
    parameter.write_text("-20\n", encoding="ascii")
    runtime = CameraCaptureRuntime(
        output_dir=tmp_path,
        settings=CameraCaptureSettings(width=640, height=200),
        vertical_offset_path=parameter,
    )
    runtime._running = True
    observed = []
    monkeypatch.setattr(runtime, "stop", lambda: None)

    def start():
        observed.append(parameter.read_text(encoding="ascii"))
        if len(observed) == 1:
            raise RuntimeError("mode refused")

    monkeypatch.setattr(runtime, "start", start)
    with pytest.raises(RuntimeError, match="mode refused"):
        runtime.update_vertical_crop(-70)
    assert observed == ["-70\n", "-20\n"]
    assert parameter.read_text(encoding="ascii") == "-20\n"


@pytest.mark.parametrize("offset", [-110, -74, 110])
def test_raised_strip_rejects_outside_or_unaligned_requests_before_stopping(
    tmp_path, monkeypatch, offset
):
    parameter = tmp_path / "strip_y_offset"
    parameter.write_text("0\n", encoding="ascii")
    runtime = CameraCaptureRuntime(
        output_dir=tmp_path,
        settings=CameraCaptureSettings(width=640, height=200),
        vertical_offset_path=parameter,
    )
    runtime._running = True
    calls = []
    monkeypatch.setattr(runtime, "stop", lambda: calls.append("stop"))
    with pytest.raises(ValueError, match="vertical crop"):
        runtime.update_vertical_crop(offset)
    assert calls == []
    assert parameter.read_text(encoding="ascii") == "0\n"
