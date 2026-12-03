"""Phone-assisted IWR6843 mount-orientation calibration."""

import json
import math
from types import SimpleNamespace

import pytest

from openflight import server
from openflight.iwr6843.calibration import Calibration
from openflight.phone_orientation import (
    PhoneOrientationMeasurement,
    PhoneOrientationValidationError,
    load_phone_orientation_calibration,
)


def _payload(*, tilt_deg: float = 12.0, roll_deg: float = 0.0) -> dict:
    tilt_rad = math.radians(tilt_deg)
    roll_rad = math.radians(roll_deg)
    horizontal_gravity = math.cos(tilt_rad)
    return {
        "schema_version": 1,
        "mount_tilt_deg": tilt_deg,
        "roll_deg": roll_deg,
        "gravity_x_g": math.sin(roll_rad) * horizontal_gravity,
        "gravity_y_g": -math.cos(roll_rad) * horizontal_gravity,
        "gravity_z_g": -math.sin(tilt_rad),
        "tilt_stddev_deg": 0.08,
        "roll_stddev_deg": 0.07,
        "sample_count": 120,
        "measured_at": "2026-08-07T15:30:00Z",
        "device_model": "iPhone",
    }


def _runtime(*, tilt_deg: float = 10.4, azimuth_offset_deg: float = 1.5):
    calibration = Calibration.identity()
    calibration.tilt_rad = math.radians(tilt_deg)
    return SimpleNamespace(
        calibration=calibration,
        azimuth_offset_deg=azimuth_offset_deg,
    )


def test_measurement_recomputes_orientation_from_gravity():
    measurement = PhoneOrientationMeasurement.from_payload(_payload(tilt_deg=12.25, roll_deg=-1.5))

    assert measurement.mount_tilt_deg == pytest.approx(12.25)
    assert measurement.roll_deg == pytest.approx(-1.5)
    assert measurement.sample_count == 120


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"sample_count": 10}, "at least 30"),
        ({"tilt_stddev_deg": 0.8}, "stable"),
        (_payload(roll_deg=4.0), "level the radar left-to-right"),
        ({"mount_tilt_deg": 20.0}, "gravity vector"),
    ],
)
def test_measurement_rejects_untrustworthy_samples(change, message):
    payload = _payload()
    payload.update(change)

    with pytest.raises(PhoneOrientationValidationError, match=message):
        PhoneOrientationMeasurement.from_payload(payload)


def test_phone_calibration_requires_an_enabled_ti_radar(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "iwr6843_runtime", None)
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", tmp_path / "orientation.json")

    response = server.app.test_client().post(
        "/api/calibration/iwr6843/orientation",
        json=_payload(),
    )

    assert response.status_code == 409
    assert "not enabled" in response.get_json()["error"]
    assert not (tmp_path / "orientation.json").exists()


def test_phone_calibration_applies_persists_and_logs_tilt(monkeypatch, tmp_path):
    runtime = _runtime()
    original_calibration = runtime.calibration
    config = {"enabled": True, "azimuth_offset_deg": runtime.azimuth_offset_deg}
    changes = []
    session = SimpleNamespace(
        log_config_change=lambda value, source: changes.append((value, source))
    )
    path = tmp_path / "orientation.json"
    monkeypatch.setattr(server, "iwr6843_runtime", runtime)
    monkeypatch.setattr(server, "iwr6843_runtime_config", config)
    monkeypatch.setattr(server, "inclinometer_service", None)
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", path)
    monkeypatch.setattr(server, "get_session_logger", lambda: session)

    response = server.app.test_client().post(
        "/api/calibration/iwr6843/orientation",
        json=_payload(tilt_deg=12.25),
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "applied"
    assert body["configured_iwr_tilt_deg"] == pytest.approx(12.25)
    assert body["azimuth_offset_deg"] == 1.5
    assert body["persistent"] is True
    assert runtime.calibration is not original_calibration
    assert math.degrees(runtime.calibration.tilt_rad) == pytest.approx(12.25)
    assert math.degrees(original_calibration.tilt_rad) == pytest.approx(10.4)
    assert runtime.azimuth_offset_deg == 1.5
    assert config["tilt_deg"] == pytest.approx(12.25)
    assert config["tilt_source"] == "ios_companion"
    assert changes[-1][1] == "ios_companion"

    persisted = load_phone_orientation_calibration(path)
    assert persisted["configured_iwr_tilt_deg"] == pytest.approx(12.25)
    assert persisted["measurement"]["device_model"] == "iPhone"


def test_phone_calibration_subtracts_live_enclosure_pitch(monkeypatch, tmp_path):
    runtime = _runtime()
    snapshot = SimpleNamespace(calibrated_pitch_deg=1.75)
    selection = SimpleNamespace(snapshot=snapshot, status="stable")
    sensor = SimpleNamespace(wait_for_stable=lambda timeout_s: selection)
    monkeypatch.setattr(server, "iwr6843_runtime", runtime)
    monkeypatch.setattr(server, "iwr6843_runtime_config", {"enabled": True})
    monkeypatch.setattr(server, "inclinometer_service", sensor)
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", tmp_path / "orientation.json")
    monkeypatch.setattr(server, "get_session_logger", lambda: None)

    response = server.app.test_client().post(
        "/api/calibration/iwr6843/orientation",
        json=_payload(tilt_deg=12.25),
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["measured_mount_tilt_deg"] == pytest.approx(12.25)
    assert body["enclosure_pitch_deg"] == pytest.approx(1.75)
    assert body["configured_iwr_tilt_deg"] == pytest.approx(10.5)
    assert math.degrees(runtime.calibration.tilt_rad) == pytest.approx(10.5)


def test_phone_calibration_fails_safe_when_enclosure_sensor_is_unstable(monkeypatch, tmp_path):
    runtime = _runtime()
    original_tilt = runtime.calibration.tilt_rad
    selection = SimpleNamespace(snapshot=None, status="moving")
    sensor = SimpleNamespace(wait_for_stable=lambda timeout_s: selection)
    path = tmp_path / "orientation.json"
    monkeypatch.setattr(server, "iwr6843_runtime", runtime)
    monkeypatch.setattr(server, "iwr6843_runtime_config", {"enabled": True})
    monkeypatch.setattr(server, "inclinometer_service", sensor)
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", path)

    response = server.app.test_client().post(
        "/api/calibration/iwr6843/orientation",
        json=_payload(),
    )

    assert response.status_code == 409
    assert "enclosure sensor" in response.get_json()["error"]
    assert runtime.calibration.tilt_rad == original_tilt
    assert not path.exists()


def test_saved_phone_tilt_is_used_on_restart_unless_cli_overrides(monkeypatch, tmp_path):
    path = tmp_path / "orientation.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "configured_iwr_tilt_deg": 11.75,
                "measurement": _payload(tilt_deg=12.25),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", path)

    tilt_deg, source, record = server._resolve_iwr_mount_tilt(10.4, explicit_tilt_deg=None)
    assert (tilt_deg, source) == (pytest.approx(11.75), "ios_companion")
    assert record["configured_iwr_tilt_deg"] == pytest.approx(11.75)
    assert server._resolve_iwr_mount_tilt(10.4, explicit_tilt_deg=8.0) == (
        pytest.approx(8.0),
        "command_line",
        None,
    )


def _restart_iwr6843(monkeypatch, tmp_path, *, tilt_deg=None):
    """Run init_iwr6843 against a fake capture monitor, as a server restart would."""

    class FakeCaptureMonitor:
        def __init__(self, **_kwargs):
            self.port = "/dev/ttyUSB0"

        def start(self, *, armed=True, onboard_track_config=None):
            self.self_trigger = None
            self.onboard_tracking = False
            return None

        def stop(self):
            return None

    calibration = Calibration.identity()
    calibration.tilt_rad = math.radians(10.4)
    monkeypatch.setattr(Calibration, "load", lambda _path: calibration)
    monkeypatch.setattr("openflight.iwr6843.monitor.IWR6843CaptureMonitor", FakeCaptureMonitor)
    monkeypatch.setattr("openflight.iwr6843.monitor.tx_order_from_config", lambda _path: "normal")
    assert server.init_iwr6843(
        port="/dev/ttyUSB0",
        config_path="snapshot.cfg",
        calibration_path="cal.json",
        output_dir=tmp_path,
        trigger_pin=17,
        tee_range_m=1.575,
        net_range_m=4.6,
        tx_order="auto",
        capture_timeout_s=12.0,
        tilt_deg=tilt_deg,
    )


def test_get_reports_saved_phone_calibration_after_restart(monkeypatch, tmp_path):
    path = tmp_path / "orientation.json"
    monkeypatch.setattr(server, "iwr6843_runtime", _runtime())
    monkeypatch.setattr(server, "iwr6843_runtime_config", {"enabled": True})
    monkeypatch.setattr(server, "inclinometer_service", None)
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", path)
    monkeypatch.setattr(server, "get_session_logger", lambda: None)
    client = server.app.test_client()
    assert (
        client.post(
            "/api/calibration/iwr6843/orientation", json=_payload(tilt_deg=12.25)
        ).status_code
        == 200
    )

    _restart_iwr6843(monkeypatch, tmp_path)
    body = client.get("/api/calibration/iwr6843/orientation").get_json()

    assert body["configured_iwr_tilt_deg"] == pytest.approx(12.25)
    assert body["calibration"]["configured_iwr_tilt_deg"] == pytest.approx(12.25)
    assert body["calibration"]["measurement"]["device_model"] == "iPhone"
    assert server.iwr6843_runtime_config["tilt_source"] == "ios_companion"
    assert (
        server.iwr6843_runtime.calibration.meta["phone_orientation_calibration"]
        == body["calibration"]
    )


def test_get_omits_saved_phone_calibration_when_cli_tilt_overrides(monkeypatch, tmp_path):
    path = tmp_path / "orientation.json"
    monkeypatch.setattr(server, "iwr6843_runtime", _runtime())
    monkeypatch.setattr(server, "iwr6843_runtime_config", {"enabled": True})
    monkeypatch.setattr(server, "inclinometer_service", None)
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", path)
    monkeypatch.setattr(server, "get_session_logger", lambda: None)
    client = server.app.test_client()
    assert (
        client.post(
            "/api/calibration/iwr6843/orientation", json=_payload(tilt_deg=12.25)
        ).status_code
        == 200
    )

    _restart_iwr6843(monkeypatch, tmp_path, tilt_deg=8.0)
    body = client.get("/api/calibration/iwr6843/orientation").get_json()

    assert body["configured_iwr_tilt_deg"] == pytest.approx(8.0)
    assert body["calibration"] is None
    assert server.iwr6843_runtime_config["tilt_source"] == "command_line"


def _isolate_iwr_globals(monkeypatch):
    """init_iwr6843 sets server globals: monkeypatch restores them after the test."""
    monkeypatch.setattr(server, "iwr6843_runtime", None)
    monkeypatch.setattr(server, "iwr6843_runtime_config", {"enabled": False})
    monkeypatch.setattr(server, "iwr6843_setup_poller", None)


def _kiosk_tilt_flag(argv):
    """--iwr6843-tilt-deg as the kiosk parses it (#397)."""
    import argparse

    parser = argparse.ArgumentParser()
    server._add_iwr6843_tilt_argument(parser)
    return parser.parse_args(argv).iwr6843_tilt_deg


def test_a_kiosk_started_without_the_tilt_flag_uses_the_saved_phone_tilt(monkeypatch, tmp_path):
    """#397: the flag defaulted to 10, so the phone's saved tilt was never used."""
    path = tmp_path / "orientation.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "configured_iwr_tilt_deg": 11.75,
                "measurement": _payload(tilt_deg=12.25),
            }
        ),
        encoding="utf-8",
    )
    _isolate_iwr_globals(monkeypatch)
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", path)

    _restart_iwr6843(monkeypatch, tmp_path, tilt_deg=_kiosk_tilt_flag([]))

    assert server.iwr6843_runtime_config["tilt_source"] == "ios_companion"
    assert server.iwr6843_runtime_config["tilt_deg"] == pytest.approx(11.75)


def test_a_kiosk_started_without_the_tilt_flag_or_a_phone_uses_the_calibration_file(
    monkeypatch, tmp_path
):
    """#397: with no phone record the calibration file's tilt_deg (10.4 here), not 10."""
    _isolate_iwr_globals(monkeypatch)
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", tmp_path / "none.json")

    _restart_iwr6843(monkeypatch, tmp_path, tilt_deg=_kiosk_tilt_flag([]))

    assert server.iwr6843_runtime_config["tilt_source"] == "calibration_file"
    assert server.iwr6843_runtime_config["tilt_deg"] == pytest.approx(10.4)


def test_the_tilt_flag_still_wins_when_given(monkeypatch, tmp_path):
    _isolate_iwr_globals(monkeypatch)
    monkeypatch.setattr(server, "PHONE_ORIENTATION_CALIBRATION_PATH", tmp_path / "none.json")

    _restart_iwr6843(monkeypatch, tmp_path, tilt_deg=_kiosk_tilt_flag(["--iwr6843-tilt-deg", "8"]))

    assert server.iwr6843_runtime_config["tilt_source"] == "command_line"
    assert server.iwr6843_runtime_config["tilt_deg"] == pytest.approx(8.0)


def test_the_tilt_flag_help_names_the_fallback_order():
    import argparse

    parser = argparse.ArgumentParser()
    server._add_iwr6843_tilt_argument(parser)
    help_text = " ".join(parser.format_help().split())
    assert "phone" in help_text and "calibration file" in help_text
    assert "default: 10" not in help_text
