"""Tests for the optional touchscreen sleep endpoint and double-tap wake service."""

import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from openflight import server

WAKE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "touchscreen" / "screen_wake.py"
REAL_SCREEN_WAKE_ACTIVE = server.screen_wake_active


@pytest.fixture(autouse=True)
def wake_service_running(monkeypatch):
    """Most tests here are about the backlight, so the wake service runs unless a test says not."""
    monkeypatch.setattr(server, "screen_wake_active", lambda: True)


def _load_screen_wake():
    spec = importlib.util.spec_from_file_location("screen_wake", WAKE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _backlight(root: Path, name: str, level: str = "15", max_level: str = "31") -> Path:
    device = root / name
    device.mkdir(parents=True)
    (device / "brightness").write_text(f"{level}\n")
    (device / "max_brightness").write_text(f"{max_level}\n")
    return device / "brightness"


def test_sleep_finds_the_touch_display_2_backlight_without_configuration(tmp_path, monkeypatch):
    backlight = _backlight(tmp_path, "panel_backlight@0")
    monkeypatch.delenv("OPENFLIGHT_BACKLIGHT_PATH", raising=False)
    monkeypatch.setattr(server, "BACKLIGHT_ROOT", tmp_path)

    response = server.app.test_client().post("/api/screen/sleep")

    assert response.status_code == 200
    assert backlight.read_text() == "0\n"


def test_sleep_reports_no_backlight_when_none_exists(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENFLIGHT_BACKLIGHT_PATH", raising=False)
    monkeypatch.setattr(server, "BACKLIGHT_ROOT", tmp_path)

    response = server.app.test_client().post("/api/screen/sleep")

    assert response.status_code == 404
    assert response.json["error"] == "Display backlight not found"


@pytest.mark.parametrize("find_backlight", ["server", "wake"])
def test_backlight_detection_prefers_the_panel_and_honours_the_override(
    find_backlight, tmp_path, monkeypatch
):
    finder = (
        server.find_backlight if find_backlight == "server" else _load_screen_wake().find_backlight
    )
    monkeypatch.delenv("OPENFLIGHT_BACKLIGHT_PATH", raising=False)
    assert finder(tmp_path) is None

    other = _backlight(tmp_path, "10-0045")
    assert finder(tmp_path) == other

    panel = _backlight(tmp_path, "panel_backlight@0")
    assert finder(tmp_path) == panel

    monkeypatch.setenv("OPENFLIGHT_BACKLIGHT_PATH", str(other))
    assert finder(tmp_path) == other


def test_wake_restores_the_last_brightness_within_the_display_range():
    screen_wake = _load_screen_wake()

    assert screen_wake.wake_level(last_brightness=22, max_brightness=31) == 22
    assert screen_wake.wake_level(last_brightness=0, max_brightness=31) == 15
    assert screen_wake.wake_level(last_brightness=0, max_brightness=10) == 10
    assert screen_wake.wake_level(last_brightness=400, max_brightness=255) == 255


def test_sleep_switches_off_backlight(tmp_path, monkeypatch):
    backlight = tmp_path / "brightness"
    backlight.write_text("15\n")

    monkeypatch.setenv("OPENFLIGHT_BACKLIGHT_PATH", str(backlight))

    response = server.app.test_client().post("/api/screen/sleep")

    assert response.status_code == 200
    assert response.json["status"] == "sleeping"
    assert backlight.read_text() == "0\n"


def test_sleep_reports_missing_backlight(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "OPENFLIGHT_BACKLIGHT_PATH",
        str(tmp_path / "missing_brightness"),
    )

    response = server.app.test_client().post("/api/screen/sleep")

    assert response.status_code == 404
    assert response.json["error"] == "Display backlight not found"


def test_sleep_handles_permission_error(tmp_path, monkeypatch):
    backlight = tmp_path / "brightness"
    backlight.write_text("15\n")
    monkeypatch.setenv("OPENFLIGHT_BACKLIGHT_PATH", str(backlight))

    with patch.object(Path, "write_text", side_effect=PermissionError("Denied")):
        response = server.app.test_client().post("/api/screen/sleep")

    assert response.status_code == 500
    assert response.json["error"] == "Unable to control backlight"


def test_sleep_is_refused_when_the_wake_service_is_not_running(tmp_path, monkeypatch):
    backlight = _backlight(tmp_path, "panel_backlight@0")
    monkeypatch.delenv("OPENFLIGHT_BACKLIGHT_PATH", raising=False)
    monkeypatch.setattr(server, "BACKLIGHT_ROOT", tmp_path)
    monkeypatch.setattr(server, "screen_wake_active", lambda: False)

    response = server.app.test_client().post("/api/screen/sleep")

    assert response.status_code == 409
    assert response.json["error"] == "Screen wake service is not running"
    assert backlight.read_text() == "15\n"


@pytest.mark.parametrize(
    ("has_backlight", "wake_active", "available", "reason"),
    [
        (True, True, True, None),
        (True, False, False, "wake_service_not_running"),
        (False, True, False, "backlight_not_found"),
    ],
)
def test_screen_status_reports_whether_sleep_is_safe(
    has_backlight, wake_active, available, reason, tmp_path, monkeypatch
):
    if has_backlight:
        _backlight(tmp_path, "panel_backlight@0")
    monkeypatch.delenv("OPENFLIGHT_BACKLIGHT_PATH", raising=False)
    monkeypatch.setattr(server, "BACKLIGHT_ROOT", tmp_path)
    monkeypatch.setattr(server, "screen_wake_active", lambda: wake_active)

    response = server.app.test_client().get("/api/screen/status")

    assert response.status_code == 200
    assert response.json == {"sleep_available": available, "reason": reason}


def _completed(returncode):
    return subprocess.CompletedProcess(args=[], returncode=returncode)


@pytest.fixture
def real_wake_check(monkeypatch):
    """Undo the autouse stub so the systemd check itself runs."""
    monkeypatch.setattr(server, "screen_wake_active", REAL_SCREEN_WAKE_ACTIVE)
    monkeypatch.delenv("OPENFLIGHT_SCREEN_WAKE_SERVICE", raising=False)


@pytest.mark.usefixtures("real_wake_check")
def test_wake_service_is_active_only_when_systemd_says_so(monkeypatch):
    calls = []

    def fake_run(args, **_kwargs):
        calls.append(args)
        return _completed(0)

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    assert server.screen_wake_active() is True
    assert calls == [["systemctl", "is-active", "--quiet", "openflight-screen-wake.service"]]

    monkeypatch.setattr(server.subprocess, "run", lambda args, **_kwargs: _completed(3))
    assert server.screen_wake_active() is False


@pytest.mark.usefixtures("real_wake_check")
def test_wake_service_check_honours_the_unit_name_override(monkeypatch):
    monkeypatch.setenv("OPENFLIGHT_SCREEN_WAKE_SERVICE", "my-wake.service")
    calls = []

    def fake_run(args, **_kwargs):
        calls.append(args)
        return _completed(0)

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    assert server.screen_wake_active() is True
    assert calls[0][-1] == "my-wake.service"


@pytest.mark.usefixtures("real_wake_check")
@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("systemctl"), subprocess.TimeoutExpired("systemctl", 2)],
    ids=["no-systemctl", "timeout"],
)
def test_wake_service_counts_as_inactive_without_systemd(error, monkeypatch):
    def fake_run(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    assert server.screen_wake_active() is False
