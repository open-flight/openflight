"""Tests for server module."""

import argparse
import dataclasses
import json
import math
import sys
import threading
import typing
from collections import deque
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from openflight import (
    server as server_module,
)
from openflight.camera.replay import ReplayNotFoundError, ReplayPreparationError
from openflight.clubs import ClubType
from openflight.iwr6843 import Calibration
from openflight.kld7.types import KLD7Angle
from openflight.launch_monitor import Shot, summarize_shots
from openflight.ops243 import UART_BAUD_COMMANDS
from openflight.power import PowerState
from openflight.server import (
    MockLaunchMonitor,
    MockSwingSpeedMonitor,
    estimate_launch_angle,
    on_shot_detected,
    radar_launch_is_plausible,
    shot_to_dict,
    swing_speed_to_dict,
    swing_speed_to_shot_dict,
)
from openflight.shot_stream import HEARTBEAT_FRAME, SSE_MIMETYPE, ShotStreamBroker
from openflight.speed_correction import evaluate_experimental_total_speed
from openflight.swing_speed import SwingSpeedEvent


def _wait_for_shot_finalization_idle(timeout_s: float = 2.0) -> None:
    """Wait until the asynchronous ordered finalizer has published every shot."""
    with server_module._shot_finalization_condition:
        idle = server_module._shot_finalization_condition.wait_for(
            lambda: (
                not server_module._shot_finalization_order
                and not server_module._shot_finalization_running
            ),
            timeout=timeout_s,
        )
    assert idle, "shot finalization coordinator did not become idle"


class TestCameraCaptureSettings:
    """Tests for live-safe Camera tab controls."""

    def test_exposure_quality_endpoint_uses_camera_runtime(self, monkeypatch):
        expected = {
            "sample_available": True,
            "status": "good",
            "recommendation": "hold",
        }
        auto_exposure = {
            "enabled": True,
            "status": "ready",
            "analysis_eligible": True,
        }
        runtime = SimpleNamespace(
            exposure_quality=lambda: dict(expected),
            auto_exposure_status=lambda: auto_exposure,
        )
        monkeypatch.setattr(server_module, "camera_capture_runtime", runtime)

        response = server_module.app.test_client().get("/api/camera/exposure-quality")

        assert response.status_code == 200
        assert response.get_json() == {**expected, "auto_exposure": auto_exposure}

    def test_update_applies_alignment_without_manual_exposure(self, monkeypatch):
        emitted = []

        class FakeRuntime:
            settings = SimpleNamespace(fps=600.0)

            @staticmethod
            def status():
                return {
                    "running": True,
                    "armed": True,
                    "buffered_frames": 90,
                    "required_pre_frames": 90,
                }

            @staticmethod
            def vertical_crop_status():
                return {
                    "raw_crop_adjustable": True,
                    "vertical_offset_px": -10,
                    "vertical_offset_min_px": -70,
                    "vertical_offset_max_px": 70,
                    "vertical_offset_step_px": 10,
                }

        config = {
            "enabled": True,
            "exposure_us": 500,
            "gain": 2.0,
            "width": 320,
            "height": 200,
        }
        monkeypatch.setattr(server_module, "camera_capture_runtime", FakeRuntime())
        monkeypatch.setattr(server_module, "camera_capture_config", config)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )

        server_module.handle_set_camera_capture_settings(
            {
                "alignment_x_pct": 47,
                "alignment_y_pct": 58,
            }
        )

        assert config["alignment_x_pct"] == 47.0
        assert config["alignment_y_pct"] == 58.0
        assert emitted[-1][0] == "camera_capture_settings"
        assert emitted[-1][1]["max_exposure_us"] == 1666
        assert emitted[-1][1]["raw_crop_adjustable"] is True
        assert emitted[-1][1]["vertical_offset_px"] == -10

    def test_update_rejects_manual_exposure_override(self, monkeypatch):
        emitted = []
        runtime = SimpleNamespace(
            settings=SimpleNamespace(fps=488.0),
            status=lambda: {"running": True, "armed": True},
        )
        monkeypatch.setattr(server_module, "camera_capture_runtime", runtime)
        monkeypatch.setattr(
            server_module,
            "camera_capture_config",
            {"exposure_us": 500, "gain": 12.0},
        )
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )

        server_module.handle_set_camera_capture_settings({"exposure_us": 650})

        assert emitted == [
            (
                "camera_capture_settings_error",
                {"error": "Camera exposure and gain are managed automatically"},
            )
        ]

    def test_update_moves_real_sensor_crop(self, monkeypatch):
        emitted = []
        moved = []

        class FakeRuntime:
            settings = SimpleNamespace(fps=450.0)

            @staticmethod
            def status():
                return {"running": True, "armed": True}

            @staticmethod
            def update_image_controls(**_kwargs):
                return {"exposure_us": 500, "gain": 15.0}

            @staticmethod
            def update_vertical_crop(offset_px):
                moved.append(offset_px)
                return {"vertical_offset_px": offset_px}

            @staticmethod
            def vertical_crop_status():
                return {
                    "raw_crop_adjustable": True,
                    "vertical_offset_px": -20,
                    "vertical_offset_min_px": -70,
                    "vertical_offset_max_px": 70,
                    "vertical_offset_step_px": 10,
                }

        monkeypatch.setattr(server_module, "camera_capture_runtime", FakeRuntime())
        monkeypatch.setattr(
            server_module,
            "camera_capture_config",
            {"exposure_us": 500, "gain": 15.0},
        )
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )

        server_module.handle_set_camera_capture_settings({"vertical_offset_px": -20})

        assert moved == [-20]
        assert emitted[-1][1]["vertical_offset_px"] == -20

    def test_update_rejects_out_of_range_alignment(self, monkeypatch):
        emitted = []
        runtime = SimpleNamespace(
            settings=SimpleNamespace(fps=300.0),
            status=lambda: {"running": True, "armed": True},
            update_image_controls=lambda **_kwargs: pytest.fail("controls should not update"),
        )
        monkeypatch.setattr(server_module, "camera_capture_runtime", runtime)
        monkeypatch.setattr(
            server_module,
            "camera_capture_config",
            {"exposure_us": 500, "gain": 2.0},
        )
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )

        server_module.handle_set_camera_capture_settings({"alignment_x_pct": 101})

        assert emitted == [
            (
                "camera_capture_settings_error",
                {"error": "horizontal alignment must be between 0 and 100 percent"},
            )
        ]


class TestCameraReplayAPI:
    """Camera replay is prepared only through the explicit HTTP action."""

    def test_prepare_replay_returns_cached_video_url(self, monkeypatch, tmp_path):
        video = tmp_path / "replay.mp4"
        video.write_bytes(b"mp4")
        calls = []

        class FakeManager:
            @staticmethod
            def prepare(replay_id):
                calls.append(replay_id)
                return SimpleNamespace(
                    video_path=video,
                    payload={
                        "id": replay_id,
                        "frame_count": 99,
                        "trigger_frame": 73,
                        "playback_fps": 60,
                        "duration_seconds": 1.65,
                        "display_mirror_horizontal": True,
                    },
                )

        monkeypatch.setattr(server_module, "camera_replay_manager", FakeManager())

        response = server_module.app.test_client().post("/api/camera/replays/replay-123/prepare")

        assert response.status_code == 200
        assert calls == ["replay-123"]
        assert response.get_json()["video_url"] == ("/api/camera/replays/replay-123/video")
        assert response.get_json()["trigger_frame"] == 73
        assert response.get_json()["display_mirror_horizontal"] is True

    def test_prepare_replay_is_not_available_via_get(self):
        response = server_module.app.test_client().get("/api/camera/replays/replay-123/prepare")

        assert response.status_code == 405

    @pytest.mark.parametrize(
        ("error", "status"),
        [
            (ReplayNotFoundError("missing"), 404),
            (ReplayPreparationError("broken capture"), 503),
        ],
    )
    def test_prepare_replay_reports_safe_errors(self, monkeypatch, error, status):
        manager = SimpleNamespace(prepare=lambda _replay_id: (_ for _ in ()).throw(error))
        monkeypatch.setattr(server_module, "camera_replay_manager", manager)

        response = server_module.app.test_client().post("/api/camera/replays/replay-123/prepare")

        assert response.status_code == status
        assert response.get_json() == {"error": str(error)}

    def test_prepare_replay_catches_unexpected_errors_and_logs_them(self, monkeypatch):
        logged = []
        manager = SimpleNamespace(
            prepare=lambda _replay_id: (_ for _ in ()).throw(RuntimeError("private path"))
        )
        monkeypatch.setattr(server_module, "camera_replay_manager", manager)
        monkeypatch.setattr(
            server_module,
            "log_session_error",
            lambda message, **kwargs: logged.append((message, kwargs)),
        )

        response = server_module.app.test_client().post("/api/camera/replays/replay-123/prepare")

        assert response.status_code == 500
        assert response.get_json() == {"error": "Camera replay could not be prepared"}
        assert logged[0][0] == "Camera replay preparation failed"
        assert logged[0][1]["context"] == {"replay_id": "replay-123"}

    def test_video_endpoint_supports_range_requests(self, monkeypatch, tmp_path):
        video = tmp_path / "replay.mp4"
        video.write_bytes(b"0123456789")
        manager = SimpleNamespace(video_path=lambda _replay_id: video)
        monkeypatch.setattr(server_module, "camera_replay_manager", manager)

        response = server_module.app.test_client().get(
            "/api/camera/replays/replay-123/video",
            headers={"Range": "bytes=2-5"},
        )

        assert response.status_code == 206
        assert response.data == b"2345"
        assert response.mimetype == "video/mp4"

    def test_video_endpoint_reports_storage_error(self, monkeypatch):
        manager = SimpleNamespace(
            video_path=lambda _replay_id: (_ for _ in ()).throw(
                ReplayPreparationError("Camera replay storage is unavailable")
            )
        )
        monkeypatch.setattr(server_module, "camera_replay_manager", manager)

        response = server_module.app.test_client().get("/api/camera/replays/replay-123/video")

        assert response.status_code == 503
        assert response.get_json() == {"error": "Camera replay storage is unavailable"}

    def test_matching_capture_registers_replay_without_preparing_it(self, monkeypatch, tmp_path):
        calls = []
        descriptor = {
            "id": "replay-123",
            "frame_count": 99,
            "trigger_frame": 73,
            "playback_fps": 60,
            "duration_seconds": 1.65,
            "display_mirror_horizontal": True,
        }

        class FakeManager:
            @staticmethod
            def register(path, metadata):
                calls.append((path, metadata))
                return descriptor

            @staticmethod
            def prepare(_replay_id):
                pytest.fail("matching a shot must not build the MP4")

        monkeypatch.setattr(server_module, "camera_replay_manager", FakeManager())
        shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now())
        capture = SimpleNamespace(
            valid=True,
            path=tmp_path,
            metadata={"frame_count": 99, "pre_trigger_frames": 74},
        )

        server_module._attach_camera_replay(shot, capture)

        assert calls == [(tmp_path, capture.metadata)]
        assert shot.camera_replay == descriptor
        assert shot_to_dict(shot)["camera_replay"] == descriptor

    def test_deleting_shot_revokes_replay_access_without_deleting_capture(self, monkeypatch):
        replay_ids = []
        manager = SimpleNamespace(unregister=lambda replay_id: replay_ids.append(replay_id))
        shot = Shot(
            ball_speed_mph=100.0,
            timestamp=datetime.now(),
            camera_replay={"id": "replay-123"},
        )
        monkeypatch.setattr(server_module, "camera_replay_manager", manager)
        monkeypatch.setattr(server_module, "monitor", SimpleNamespace(_shots=[shot]))

        assert server_module._delete_session_row(shot.timestamp.isoformat()) is True
        assert replay_ids == ["replay-123"]


class TestShutdownCleanup:
    """Tests for UI/server shutdown hardware cleanup."""

    def test_shutdown_cleanup_continues_if_kld7_stop_fails(self, monkeypatch):
        """One hardware cleanup failure must not skip OPS rolling-buffer cleanup."""
        calls = []

        class FailingKLD7:
            def stop(self):
                calls.append("kld7_vertical.stop")
                raise RuntimeError("stale kld7 stream")

        class GoodKLD7:
            def stop(self):
                calls.append("kld7_horizontal.stop")

        monkeypatch.setattr(server_module, "kld7_vertical", FailingKLD7())
        monkeypatch.setattr(server_module, "kld7_horizontal", GoodKLD7())
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        monkeypatch.setattr(server_module, "shutdown_cleanup_started", False)
        monkeypatch.setattr(server_module, "stop_monitor", lambda: calls.append("stop_monitor"))

        server_module._cleanup_hardware_for_shutdown()

        assert calls == [
            "kld7_vertical.stop",
            "kld7_horizontal.stop",
            "stop_monitor",
        ]

    def test_shutdown_cleanup_is_idempotent(self, monkeypatch):
        """Duplicate shutdown requests must not stop hardware twice."""
        calls = []

        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        monkeypatch.setattr(server_module, "shutdown_cleanup_started", False)
        monkeypatch.setattr(server_module, "stop_monitor", lambda: calls.append("monitor"))

        first_request_owned_cleanup = server_module._cleanup_hardware_for_shutdown()
        duplicate_request_owned_cleanup = server_module._cleanup_hardware_for_shutdown()

        assert calls == ["monitor"]
        assert first_request_owned_cleanup is True
        assert duplicate_request_owned_cleanup is False

    def test_shutdown_stops_iwr6843_before_ops_monitor(self, monkeypatch):
        calls = []
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(
            server_module,
            "iwr6843_runtime",
            SimpleNamespace(stop=lambda: calls.append("iwr6843")),
        )
        monkeypatch.setattr(server_module, "shutdown_cleanup_started", False)
        monkeypatch.setattr(server_module, "stop_monitor", lambda: calls.append("ops243"))

        server_module._cleanup_hardware_for_shutdown()

        assert calls == ["iwr6843", "ops243"]

    def test_shutdown_step_logs_elapsed_time(self, caplog):
        """Hardware logs should identify which cleanup step is slow in the field."""
        with caplog.at_level("INFO", logger="openflight.server"):
            server_module._run_shutdown_step("OPS monitor stop", lambda: None)

        assert "Shutdown step OPS monitor stop completed in" in caplog.text

    def test_duplicate_shutdown_thread_cannot_exit_during_owner_cleanup(self, monkeypatch):
        """Only the thread that owns hardware cleanup may terminate the process."""
        exit_codes = []
        monkeypatch.setattr(server_module, "_cleanup_hardware_for_shutdown", lambda: False)
        monkeypatch.setattr(server_module.os, "_exit", exit_codes.append)

        server_module._shutdown_process_after_delay(delay_s=0)

        assert exit_codes == []


def test_shot_processing_status_is_forwarded_to_ui(monkeypatch):
    """The monitor lifecycle should be exposed as a dedicated UI event."""
    emitted = []
    monkeypatch.setattr(
        server_module.socketio,
        "emit",
        lambda event, payload: emitted.append((event, payload)),
    )

    server_module.on_shot_processing("capturing")

    assert emitted == [("shot_processing", {"state": "capturing"})]


def test_power_status_is_forwarded_to_ui_and_session_log(monkeypatch):
    emitted = []
    logged = []
    status = server_module.PowerStatus(
        available=True,
        provider="geekworm",
        state=PowerState.ON_BATTERY,
        battery_percent=42.0,
        battery_voltage_v=3.72,
        external_power=False,
        updated_at="2026-08-15T12:00:00+00:00",
    )
    monkeypatch.setattr(
        server_module.socketio,
        "emit",
        lambda event, payload: emitted.append((event, payload)),
    )
    monkeypatch.setattr(
        server_module,
        "get_session_logger",
        lambda: SimpleNamespace(log_power_status=logged.append),
    )

    server_module._on_power_status(status)
    server_module._log_power_status(status)

    assert emitted == [("power_status", status.to_dict())]
    assert logged == [status.to_dict()]


class TestIWR6843ShotIntegration:
    """TI angle processing must enrich, never suppress, an OPS shot."""

    def test_init_iwr6843_has_no_host_freeze_delay(self, monkeypatch, tmp_path):
        """Production capture must always request the firmware-frozen boundary ring immediately."""
        captured = {}
        calibration = Calibration.identity()
        camera = SimpleNamespace(notify_gate_event=lambda _event: True)
        monkeypatch.setattr(server_module, "camera_capture_runtime", camera)

        class FakeCaptureMonitor:
            def __init__(self, **kwargs):
                captured.update(kwargs)
                self.port = "/dev/ttyUSB0"

            def start(self, *, armed=True):
                captured["armed"] = armed
                return None

            def stop(self):
                return None

        monkeypatch.setattr(Calibration, "load", lambda _path: calibration)
        monkeypatch.setattr(
            "openflight.iwr6843.monitor.IWR6843CaptureMonitor",
            FakeCaptureMonitor,
        )
        monkeypatch.setattr(
            "openflight.iwr6843.monitor.tx_order_from_config",
            lambda _path: "normal",
        )
        config_path = tmp_path / "snapshot.cfg"
        calibration_path = tmp_path / "cal.json"
        config_path.write_text("profileCfg 0\n", encoding="utf-8")
        calibration_path.write_text("{}", encoding="utf-8")

        assert server_module.init_iwr6843(
            port="/dev/ttyUSB0",
            config_path=str(config_path),
            calibration_path=str(calibration_path),
            output_dir=tmp_path,
            trigger_pin=17,
            tee_range_m=1.575,
            net_range_m=4.6,
            tx_order="auto",
            capture_timeout_s=12.0,
            tilt_deg=10.0,
            radar_height_m=0.051,
        )

        assert "freeze_delay_s" not in captured
        assert captured["gate_event_observers"] == [camera.notify_gate_event]
        assert captured["armed"] is False
        assert server_module.iwr6843_runtime.tdm_sign_policy == "positive"
        assert server_module.iwr6843_runtime_config["tdm_sign_policy"] == "positive"
        snapshot = server_module.iwr6843_runtime.replay_config_snapshot()
        assert snapshot["calibration"]["source_sha256"]
        assert snapshot["radar_config"]["source_text"].encode() == config_path.read_bytes()
        server_module.iwr6843_runtime = None

    def test_session_start_says_whether_raw_dumps_are_saved(self, monkeypatch, tmp_path):
        captured = {}

        class FakeCaptureMonitor:
            def __init__(self, **kwargs):
                captured.update(kwargs)
                self.port = "/dev/ttyUSB0"

            def start(self, *, armed=True):
                return None

        monkeypatch.setattr(Calibration, "load", lambda _path: Calibration.identity())
        monkeypatch.setattr("openflight.iwr6843.monitor.IWR6843CaptureMonitor", FakeCaptureMonitor)
        monkeypatch.setattr("openflight.iwr6843.monitor.tx_order_from_config", lambda _p: "normal")
        monkeypatch.setattr(server_module, "iwr6843_runtime_config", {"enabled": False})
        config_path = tmp_path / "snapshot.cfg"
        calibration_path = tmp_path / "cal.json"
        config_path.write_text("profileCfg 0\n", encoding="utf-8")
        calibration_path.write_text("{}", encoding="utf-8")

        assert server_module.init_iwr6843(
            port="/dev/ttyUSB0",
            config_path=str(config_path),
            calibration_path=str(calibration_path),
            output_dir=tmp_path,
            trigger_pin=17,
            tee_range_m=None,
            net_range_m=4.6,
            tx_order="auto",
            capture_timeout_s=12.0,
            tilt_deg=10.0,
            radar_height_m=0.051,
            save_dumps=True,
        )

        assert captured["save_dumps"] is True
        assert server_module._session_start_config()["iwr6843"]["raw_dump_saved"] is True
        server_module.iwr6843_runtime = None

    def test_init_iwr6843_wires_horizontal_calibration_into_runtime(self, monkeypatch, tmp_path):
        """Horizontal calibration must reach IWR6843Runtime, not just be parsed.

        A flag that parses but never reaches the runtime silently reports every
        club path relative to boresight instead of the target line.
        """
        calibration = Calibration.identity()

        class FakeCaptureMonitor:
            def __init__(self, **kwargs):
                self.port = "/dev/ttyUSB0"

            def start(self, *, armed=True):
                return None

            def stop(self):
                return None

        monkeypatch.setattr(Calibration, "load", lambda _path: calibration)
        monkeypatch.setattr(
            "openflight.iwr6843.monitor.IWR6843CaptureMonitor",
            FakeCaptureMonitor,
        )
        monkeypatch.setattr(
            "openflight.iwr6843.monitor.tx_order_from_config",
            lambda _path: "normal",
        )
        config_path = tmp_path / "snapshot.cfg"
        calibration_path = tmp_path / "cal.json"
        config_path.write_text("profileCfg 0\n", encoding="utf-8")
        calibration_path.write_text("{}", encoding="utf-8")

        assert server_module.init_iwr6843(
            port="/dev/ttyUSB0",
            config_path=str(config_path),
            calibration_path=str(calibration_path),
            output_dir=tmp_path,
            trigger_pin=17,
            tee_range_m=1.575,
            net_range_m=4.6,
            tx_order="auto",
            capture_timeout_s=12.0,
            tilt_deg=10.0,
            radar_height_m=0.051,
            azimuth_offset_deg=1.5,
            horizontal_phase_reference_rad=-0.5,
        )

        assert server_module.iwr6843_runtime.azimuth_offset_deg == 1.5
        assert server_module.iwr6843_runtime.horizontal_phase_reference_rad == -0.5
        assert server_module.iwr6843_runtime_config["azimuth_offset_deg"] == 1.5
        assert server_module.iwr6843_runtime_config["horizontal_phase_reference_rad"] == -0.5
        server_module.iwr6843_runtime = None

    def test_init_iwr6843_takes_the_tee_lateral_offset_from_the_rig(self, monkeypatch, tmp_path):
        """The LCMF inversion's lateral offset is the rig's."""
        calibration = Calibration.identity()

        class FakeCaptureMonitor:
            def __init__(self, **kwargs):
                self.port = "/dev/ttyUSB0"

            def start(self, *, armed=True):
                return None

            def stop(self):
                return None

        monkeypatch.setattr(Calibration, "load", lambda _path: calibration)
        monkeypatch.setattr("openflight.iwr6843.monitor.IWR6843CaptureMonitor", FakeCaptureMonitor)
        monkeypatch.setattr(
            "openflight.iwr6843.monitor.tx_order_from_config", lambda _path: "normal"
        )
        config_path = tmp_path / "snapshot.cfg"
        calibration_path = tmp_path / "cal.json"
        config_path.write_text("profileCfg 0\n", encoding="utf-8")
        calibration_path.write_text("{}", encoding="utf-8")

        assert server_module.init_iwr6843(
            port="/dev/ttyUSB0",
            config_path=str(config_path),
            calibration_path=str(calibration_path),
            output_dir=tmp_path,
            trigger_pin=17,
            tee_range_m=1.3,
            net_range_m=4.6,
            tx_order="auto",
            capture_timeout_s=12.0,
            tilt_deg=10.0,
            radar_height_m=0.051,
            lateral_tee_offset_m=0.0,
        )

        assert server_module.iwr6843_runtime.calibration.lateral_tee_offset_m == 0.0
        assert server_module.iwr6843_runtime_config["lateral_tee_offset_m"] == 0.0
        effective = server_module.iwr6843_runtime.calibration_provenance["effective"]
        assert effective["lateral_tee_offset_m"] == 0.0
        server_module.iwr6843_runtime = None

    def test_accepted_lcmf_angle_is_applied_to_existing_shot_contract(self, monkeypatch):
        from openflight.gate_timing import GateEvent

        emitted = []
        measurement = SimpleNamespace(
            accepted=True,
            angle_deg=17.42,
            n_snapshots=20,
            n_frames=6,
            component_std_deg=1.1,
            to_dict=lambda: {"estimator": "lcmf_v1", "launch_angle_deg": 17.42},
        )
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=Path("/tmp/test.l3dump"),
            raw=b"raw",
            dump_duration_s=7.5,
            error=None,
            valid=True,
            sequence=1,
            gate_event=GateEvent.observe(None, 100.01),
        )
        frozen_inputs = {}

        def replay_config_snapshot(**inputs):
            frozen_inputs.update(inputs)
            return {
                "schema_version": 1,
                "net_range_m": 3.0,
                "sha256": "runtime-hash",
            }

        runtime = SimpleNamespace(
            replay_config_snapshot=replay_config_snapshot,
            process_shot=lambda **kwargs: SimpleNamespace(
                capture=capture,
                measurement=measurement,
            ),
        )
        logged = []
        session = SimpleNamespace(
            stats={"shots_detected": 2},
            log_iwr6843_capture=lambda **kwargs: logged.append(kwargs),
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: session)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )

        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )
        elapsed = server_module._process_iwr6843_angle(shot)

        assert elapsed is not None
        assert shot.launch_angle_vertical == pytest.approx(17.42)
        assert shot.launch_angle_vertical_source == "radar"
        assert shot.angle_source == "radar"
        assert shot.launch_angle_horizontal is None
        assert logged[0]["shot_number"] == 3
        assert logged[0]["ball_speed_mph"] == 100.0
        assert logged[0]["measurement"]["estimator"] == "lcmf_v1"
        assert logged[0]["gate_event"] == capture.gate_event.to_dict()
        assert logged[0]["runtime_config"]["net_range_m"] == 3.0
        assert logged[0]["runtime_config_sha256"] == "runtime-hash"
        assert frozen_inputs == {
            "ball_speed_mph": 100.0,
            "club": "9-iron",
            "club_speed_mph": 80.0,
            "effective_tilt_deg": None,
        }
        assert emitted == [
            (
                "trigger_diagnostic_update",
                {
                    "timestamp": shot.timestamp.isoformat(),
                    "iwr6843": {
                        "state": "accepted",
                        "reason": "accepted",
                        "angle_deg": 17.42,
                    },
                },
            )
        ]

    def test_a_partial_iwr_dump_is_logged_as_the_partial_capture(self, monkeypatch):
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=None,
            raw=None,
            dump_duration_s=11.3,
            error="IWR6843 dump ended early (900 of 1000 bytes)",
            valid=False,
            sequence=4,
            gate_event=None,
            partial_capture={
                "path": "/data/iwr6843/x.partial.l3dump",
                "bytes": 900,
                "expected_bytes": 1000,
                "complete": False,
            },
        )
        runtime = SimpleNamespace(
            process_shot=lambda **kwargs: SimpleNamespace(capture=capture, measurement=None),
        )
        logged = []
        session = SimpleNamespace(
            stats={"shots_detected": 2},
            log_iwr6843_capture=lambda **kwargs: logged.append(kwargs),
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: session)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *_args, **_kwargs: None)
        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        assert logged[0]["capture_path"] is None and logged[0]["capture_bytes"] == 0
        assert logged[0]["partial_capture"] == capture.partial_capture

    def test_iwr6843_horizontal_confidence_derived_from_coherence(self, monkeypatch):
        measurement = SimpleNamespace(
            accepted=True,
            angle_deg=18.5,
            horizontal_deg=2.25,
            horizontal_confidence=0.63,
            horizontal_status="hlcmf_v1_accepted",
            n_snapshots=18,
            n_frames=5,
            component_std_deg=1.4,
            to_dict=lambda: {
                "estimator": "lcmf_v1",
                "launch_angle_deg": 18.5,
                "horizontal_deg": 2.25,
                "horizontal_confidence": 0.63,
            },
        )
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=Path("/tmp/test.l3dump"),
            raw=b"raw",
            dump_duration_s=4.5,
            error=None,
            valid=True,
            sequence=1,
        )
        runtime = SimpleNamespace(
            process_shot=lambda **kwargs: SimpleNamespace(
                capture=capture,
                measurement=measurement,
            )
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)

        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        assert shot.launch_angle_vertical == pytest.approx(18.5)
        assert shot.launch_angle_vertical_source == "radar"
        assert shot.launch_angle_horizontal == pytest.approx(2.25)
        assert shot.launch_angle_horizontal_source == "radar"
        # Confidence is now derived from HLCMF-v0 coherence (0.63 here), not
        # a hardcoded 0.95 -- see openflight.server.horizontal_confidence_from.
        assert shot.launch_angle_horizontal_confidence == pytest.approx(0.63)

    def test_unresolved_tee_range_is_reported_as_withheld_without_publishing_angle(
        self, monkeypatch
    ):
        emitted = []
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=Path("/tmp/test.l3dump"),
            raw=b"raw",
            dump_duration_s=4.5,
            error=None,
            valid=True,
            sequence=1,
        )
        runtime = SimpleNamespace(
            process_shot=lambda **kwargs: SimpleNamespace(
                capture=capture,
                measurement=None,
                club_path=None,
                withheld_reason="tee_range_unresolved",
            )
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )
        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        assert shot.launch_angle_vertical is None
        assert emitted[-1][1]["iwr6843"] == {
            "state": "withheld",
            "reason": "tee_range_unresolved",
        }

    def test_debug_mode_exposes_rejected_club_candidates_without_promoting_them(self, monkeypatch):
        measurement = SimpleNamespace(
            accepted=False,
            status="rejected_track_quality",
            to_dict=lambda: {"status": "rejected_track_quality"},
        )
        club_path = SimpleNamespace(
            accepted=False,
            status="rejected_phase_span",
            path_deg=None,
            candidate_path_deg=5.8,
            candidate_path_status="candidate_available",
            candidate_attack_angle_deg=-4.9,
            attack_angle_status="candidate_available",
            to_dict=lambda: {
                "status": "rejected_phase_span",
                "candidate_path_deg": 5.8,
                "candidate_attack_angle_deg": -4.9,
            },
        )
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=Path("/tmp/test.l3dump"),
            raw=b"raw",
            dump_duration_s=4.5,
            error=None,
            valid=True,
            sequence=1,
        )
        runtime = SimpleNamespace(
            process_shot=lambda **kwargs: SimpleNamespace(
                capture=capture,
                measurement=measurement,
                club_path=club_path,
            )
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module, "debug_mode", True)
        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        assert shot.club_path_deg is None
        assert shot.club_angle_deg is None
        assert shot.experimental_club_path_deg == pytest.approx(5.8)
        assert shot.experimental_club_path_status == "rejected_phase_span"
        assert shot.experimental_attack_angle_deg == pytest.approx(-4.9)
        assert shot.experimental_attack_angle_status == "candidate_available"

    def test_non_debug_mode_emits_experimental_club_candidates(self, monkeypatch):
        measurement = SimpleNamespace(
            accepted=False,
            status="rejected_track_quality",
            to_dict=lambda: {"status": "rejected_track_quality"},
        )
        club_path = SimpleNamespace(
            accepted=False,
            status="rejected_phase_span",
            path_deg=None,
            candidate_path_deg=5.8,
            candidate_path_status="candidate_noisy_fit",
            candidate_attack_angle_deg=-4.9,
            attack_angle_status="candidate_available",
            to_dict=lambda: {},
        )
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=None,
            raw=b"raw",
            dump_duration_s=4.5,
            error=None,
            valid=True,
            sequence=1,
        )
        runtime = SimpleNamespace(
            process_shot=lambda **kwargs: SimpleNamespace(
                capture=capture,
                measurement=measurement,
                club_path=club_path,
            )
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        assert shot.club_path_deg is None
        assert shot.club_angle_deg is None
        assert shot.experimental_club_path_deg == pytest.approx(5.8)
        assert shot.experimental_club_path_status == "candidate_noisy_fit"
        assert shot.experimental_attack_angle_deg == pytest.approx(-4.9)
        assert shot.experimental_attack_angle_status == "candidate_available"

    def test_accepted_iwr_club_path_remains_experimental(self, monkeypatch):
        measurement = SimpleNamespace(
            accepted=False,
            status="rejected_track_quality",
            to_dict=lambda: {"status": "rejected_track_quality"},
        )
        club_path = SimpleNamespace(
            accepted=True,
            status="accepted",
            path_deg=0.0,
            confidence=0.82,
            n_frames=5,
            candidate_path_deg=2.6,
            candidate_path_status="candidate_available",
            candidate_attack_angle_deg=-4.1,
            attack_angle_status="candidate_available",
            to_dict=lambda: {"status": "accepted", "path_deg": 0.0},
        )
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=None,
            raw=b"raw",
            dump_duration_s=4.5,
            error=None,
            valid=True,
            sequence=1,
        )
        runtime = SimpleNamespace(
            horizontal_phase_reference_rad=-0.5,
            process_shot=lambda **kwargs: SimpleNamespace(
                capture=capture,
                measurement=measurement,
                club_path=club_path,
            ),
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        assert shot.club_path_deg is None
        assert shot.club_angle_deg is None
        assert shot.experimental_club_path_deg == pytest.approx(0.0)
        assert shot.experimental_club_path_status == "accepted"
        assert shot.experimental_attack_angle_deg == pytest.approx(-4.1)
        assert shot.experimental_attack_angle_status == "candidate_available"

    def test_debug_mode_exposes_club_rejection_without_candidate(self, monkeypatch):
        measurement = SimpleNamespace(
            accepted=False,
            status="rejected_track_quality",
            to_dict=lambda: {"status": "rejected_track_quality"},
        )
        club_path = SimpleNamespace(
            accepted=False,
            status="rejected_no_club_track",
            path_deg=None,
            candidate_path_deg=None,
            candidate_path_status=None,
            candidate_attack_angle_deg=None,
            attack_angle_status=None,
            to_dict=lambda: {"status": "rejected_no_club_track"},
        )
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=None,
            raw=b"raw",
            dump_duration_s=4.5,
            error=None,
            valid=True,
            sequence=1,
        )
        runtime = SimpleNamespace(
            process_shot=lambda **kwargs: SimpleNamespace(
                capture=capture,
                measurement=measurement,
                club_path=club_path,
            )
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module, "debug_mode", True)
        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        assert shot.experimental_club_path_deg is None
        assert shot.experimental_club_path_status == "rejected_no_club_track"
        assert shot.experimental_attack_angle_deg is None
        assert shot.experimental_attack_angle_status == "rejected_no_club_track"

    def test_horizontal_fallback_does_not_invent_measurement_for_lcmf_angle(self, monkeypatch):
        monkeypatch.setattr(server_module, "iwr6843_runtime", SimpleNamespace())
        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_9,
            launch_angle_vertical=17.42,
            launch_angle_vertical_source="radar",
            angle_source="radar",
        )

        server_module._note_unmeasured_launch_angles(shot)

        assert shot.launch_angle_vertical == pytest.approx(17.42)
        assert shot.launch_angle_vertical_source == "radar"
        assert shot.launch_angle_confidence is None
        assert shot.launch_angle_vertical_confidence is None
        assert shot.launch_angle_horizontal is None
        assert shot.launch_angle_horizontal_source is None
        assert shot.launch_angle_horizontal_confidence is None

    @pytest.mark.parametrize("bad", [math.nan, math.inf], ids=["nan", "inf"])
    @pytest.mark.parametrize("fusion", [False, True], ids=["ops_only", "fusion"])
    def test_a_non_finite_launch_angle_is_handled_exactly_like_a_missing_one(
        self, monkeypatch, fusion, bad
    ):
        """No install fills anything in (owner decision 1): a NaN is a missing angle."""
        monkeypatch.setattr(server_module, "iwr6843_runtime", SimpleNamespace() if fusion else None)
        monkeypatch.setattr(server_module, "camera_capture_runtime", None)

        def ensured(vertical, horizontal):
            shot = Shot(
                ball_speed_mph=100.0,
                club_speed_mph=80.0,
                timestamp=datetime(2026, 10, 11, 9, 0, 0),
                club=ClubType.IRON_9,
                launch_angle_vertical=vertical,
                launch_angle_horizontal=horizontal,
            )
            server_module._note_unmeasured_launch_angles(shot)
            return shot

        with_bad, with_none = ensured(bad, bad), ensured(None, None)
        for name in (
            "launch_angle_vertical_source",
            "launch_angle_horizontal_source",
            "launch_angle_confidence",
            "launch_angle_horizontal_confidence",
            "angle_source",
        ):
            assert getattr(with_bad, name) == getattr(with_none, name) is None, name
        assert with_none.launch_angle_vertical is None
        assert with_none.launch_angle_horizontal is None

    def test_missing_ti_capture_preserves_ops_shot(self, monkeypatch):
        emitted = []
        runtime = SimpleNamespace(
            process_shot=lambda **kwargs: SimpleNamespace(capture=None, measurement=None)
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )
        shot = Shot(
            ball_speed_mph=100.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        assert shot.ball_speed_mph == 100.0
        assert shot.launch_angle_vertical is None
        assert emitted == [
            (
                "trigger_diagnostic_update",
                {
                    "timestamp": shot.timestamp.isoformat(),
                    "iwr6843": {
                        "state": "error",
                        "reason": "no capture matched the OPS impact timestamp",
                    },
                },
            )
        ]

    def test_rejected_ti_measurement_updates_existing_trigger_row(self, monkeypatch):
        emitted = []
        measurement = SimpleNamespace(
            accepted=False,
            status="rejected_track_quality",
            to_dict=lambda: {"status": "rejected_track_quality"},
        )
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=Path("/tmp/test.l3dump"),
            raw=b"raw",
            dump_duration_s=4.5,
            error=None,
            valid=True,
            sequence=1,
        )
        runtime = SimpleNamespace(
            process_shot=lambda **kwargs: SimpleNamespace(
                capture=capture,
                measurement=measurement,
                club_path=None,
            )
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )
        shot = Shot(
            ball_speed_mph=100.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        assert emitted == [
            (
                "trigger_diagnostic_update",
                {
                    "timestamp": shot.timestamp.isoformat(),
                    "iwr6843": {
                        "state": "rejected",
                        "reason": "rejected_track_quality",
                    },
                },
            )
        ]


class TestSessionErrorLogging:
    """Session JSONL should record shot-pipeline failures, not only Python logs."""

    def test_on_shot_detected_logs_kld7_processing_error(self, monkeypatch):
        logged_errors = []

        class FailingTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                raise RuntimeError("snapshot failed")

            def get_angle_for_shot(self, **kwargs):
                return None

            def get_club_angle(self, **kwargs):
                return None

            def reset(self):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", FailingTracker())
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module,
            "log_session_error",
            lambda error, **kwargs: logged_errors.append((error, kwargs)),
        )
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=150.0,
            club_speed_mph=100.0,
            timestamp=datetime.now(),
            club=ClubType.DRIVER,
        )
        on_shot_detected(shot)
        _wait_for_shot_finalization_idle()

        assert logged_errors
        assert logged_errors[0][0] == "Angle/spin-axis post-processing failed"
        assert logged_errors[0][1]["component"] == "server"
        assert logged_errors[0][1]["context"]["stage"] == "angle_postprocessing"
        assert logged_errors[0][1]["exc"].__class__.__name__ == "RuntimeError"

    def test_set_radar_config_logs_failure_to_session(self, monkeypatch):
        logged_errors = []
        emitted = []

        class FailingRadar:
            def set_min_speed_filter(self, _value):
                raise ValueError("invalid speed")

        class StubMonitor:
            radar = FailingRadar()

        monkeypatch.setattr(server_module, "monitor", StubMonitor())
        monkeypatch.setattr(server_module, "mock_mode", False)
        monkeypatch.setattr(server_module, "radar_config", {"min_speed": 10})
        monkeypatch.setattr(
            server_module,
            "log_session_error",
            lambda error, **kwargs: logged_errors.append((error, kwargs)),
        )
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)

        server_module.handle_set_radar_config({"min_speed": 99})

        assert logged_errors
        assert logged_errors[0][0] == "Radar config update failed"
        assert logged_errors[0][1]["context"]["stage"] == "set_radar_config"
        assert emitted[-1][0] == "radar_config_error"

    def test_set_radar_config_logs_not_connected_to_session(self, monkeypatch):
        logged_errors = []

        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "mock_mode", True)
        monkeypatch.setattr(
            server_module,
            "log_session_error",
            lambda error, **kwargs: logged_errors.append((error, kwargs)),
        )
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        server_module.handle_set_radar_config({"min_speed": 99})

        assert logged_errors
        assert "not connected" in logged_errors[0][0]


class TestKLD7Initialization:
    """Tests for K-LD7 startup wiring."""

    def test_start_monitor_applies_cli_debug_mode(self, monkeypatch):
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)

        server_module.start_monitor(mock=True, trigger_type="sound", debug=True)

        assert server_module.debug_mode is True
        server_module.stop_monitor()

    def test_init_kld7_uses_stable_runtime_defaults(self, monkeypatch):
        import openflight.kld7 as kld7_package

        created = []

        class FakeKLD7Tracker:
            def __init__(self, **kwargs):
                self.port = kwargs["port"]
                self.kwargs = kwargs
                self.started = False
                created.append(self)

            def connect(self):
                return True

            def start(self):
                self.started = True

        monkeypatch.setattr(kld7_package, "KLD7Tracker", FakeKLD7Tracker)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)

        ok = server_module.init_kld7(
            port="/dev/test-kld7",
            orientation="horizontal",
            angle_offset_deg=1.5,
            base_freq=2,
        )

        assert ok is True
        assert created[0].started is True
        assert server_module.kld7_horizontal is created[0]
        assert created[0].kwargs == {
            "port": "/dev/test-kld7",
            "orientation": "horizontal",
            "angle_offset_deg": 1.5,
            "base_freq": 2,
            "buffer_seconds": 6.0,
            "vertical_estimator": "naive",
            "mount_tilt_deg": 18.0,
            "ball_distance_ft": 5.5,
            "vertical_flight_window_net_distance_ft": 10.0,
        }


class TestStaticRoutes:
    """Tests for frontend static routes."""

    def test_display_route_serves_react_app(self):
        """Direct refresh of /display should return the React app."""
        client = server_module.app.test_client()

        response = client.get("/display")

        assert response.status_code == 200
        assert b'<div id="root"></div>' in response.data

    def test_display_route_accepts_trailing_slash(self):
        """TV browsers may preserve a trailing slash on /display/."""
        client = server_module.app.test_client()

        response = client.get("/display/")

        assert response.status_code == 200
        assert b'<div id="root"></div>' in response.data

    def test_display_route_falls_back_when_dist_missing(self, monkeypatch, tmp_path):
        """Clean checkouts without ui/dist should still serve the React shell."""
        monkeypatch.setattr(server_module, "FRONTEND_DIST_DIR", tmp_path / "missing-dist")
        monkeypatch.setattr(server_module.app, "static_folder", str(tmp_path / "missing-dist"))

        client = server_module.app.test_client()
        response = client.get("/display")

        assert response.status_code == 200
        assert b'<div id="root"></div>' in response.data


class TestShotStreamRoute:
    """Tests for the Server-Sent Events shot endpoint used by the iOS app."""

    @staticmethod
    def _shot_data(ball_speed=151.4):
        return {
            "timestamp": "2026-07-29T19:42:10",
            "club": "driver",
            "ball_speed_mph": ball_speed,
            "club_speed_mph": None,
            "smash_factor": None,
            "estimated_carry_yards": 264,
            "launch_angle_vertical": None,
            "launch_angle_horizontal": None,
            "spin_rpm": None,
            "club_path_deg": None,
            "spin_axis_deg": None,
        }

    def test_stream_replays_session_shots_as_sse(self, monkeypatch):
        """A phone that connects mid-session gets the session's shots immediately."""
        broker = ShotStreamBroker(heartbeat_interval_s=0.01)
        monitor = MockLaunchMonitor()
        monitor._shots.append(
            Shot(
                ball_speed_mph=151.4,
                timestamp=datetime(2026, 7, 29, 19, 42, 10),
                club=ClubType.DRIVER,
                shot_number=1,
            )
        )
        monkeypatch.setattr(server_module, "monitor", monitor)
        monkeypatch.setattr(server_module, "phone_shot_cache", server_module.PhoneShotCache())
        monkeypatch.setattr(server_module, "shot_stream", broker)

        response = server_module.app.test_client().get("/api/shots/stream")
        try:
            assert response.status_code == 200
            assert response.mimetype == SSE_MIMETYPE
            assert response.headers["Cache-Control"] == "no-cache"

            frames = response.response
            assert next(frames).decode("utf-8") == HEARTBEAT_FRAME

            frame = next(frames).decode("utf-8")
            while not frame.startswith("event: shot\n"):  # state events come first
                frame = next(frames).decode("utf-8")
            event = json.loads(frame.split("data: ", 1)[1])
            assert frame.startswith(f"event: shot\nid: {event['event_id']}\ndata: ")
            assert event["schema_version"] == 2
            assert event["ball_speed_mph"] == 151.4
        finally:
            response.close()

        assert broker.subscriber_count == 0

    def test_stream_refuses_clients_beyond_the_limit(self, monkeypatch):
        """The threaded dev server must not be swamped by stream connections."""
        broker = ShotStreamBroker(heartbeat_interval_s=0.01, max_subscribers=1)
        monkeypatch.setattr(server_module, "shot_stream", broker)
        client = server_module.app.test_client()

        first = client.get("/api/shots/stream")
        try:
            second = client.get("/api/shots/stream")
            assert second.status_code == 503
        finally:
            first.close()


class TestShotToDict:
    """Tests for shot_to_dict conversion."""

    def test_basic_conversion(self):
        """Convert a basic shot to dict."""
        shot = Shot(
            ball_speed_mph=150.5,
            club_speed_mph=103.2,
            timestamp=datetime(2024, 1, 15, 10, 30, 0),
            club=ClubType.DRIVER,
        )

        raw = shot.to_dict()
        result = shot_to_dict(shot)

        assert set(result) == set(raw) - {"mode", "readings", "readings_count"} | {
            "metrics_not_measured"
        }
        assert result["ball_speed_mph"] == 150.5
        assert result["club_speed_mph"] == 103.2
        assert result["club"] == "driver"
        assert result["profile_name"] == ""
        assert result["timestamp"] == "2024-01-15T10:30:00"
        # the upstream schema keeps the table-carry keys, null on every install (decision 1)
        assert result["estimated_carry_yards"] is None
        assert result["carry_range"] is None

    def test_null_club_speed(self):
        """Shot without club speed should have null in dict."""
        shot = Shot(
            ball_speed_mph=150.0,
            timestamp=datetime.now(),
        )

        result = shot_to_dict(shot)

        assert result["club_speed_mph"] is None
        assert result["smash_factor"] is None

    def test_rounding(self):
        """Values should be rounded appropriately."""
        shot = Shot(
            ball_speed_mph=150.456,
            club_speed_mph=103.789,
            timestamp=datetime.now(),
        )

        result = shot_to_dict(shot)

        assert result["ball_speed_mph"] == 150.5  # 1 decimal
        assert result["club_speed_mph"] == 103.8  # 1 decimal
        assert result["smash_factor"] == 1.45  # 2 decimals

    def test_angle_source_field(self):
        """shot_to_dict should include angle_source."""
        shot = Shot(
            ball_speed_mph=150.0,
            timestamp=datetime.now(),
            launch_angle_vertical=12.5,
            launch_angle_confidence=0.8,
            launch_angle_vertical_confidence=0.8,
            launch_angle_vertical_source="radar",
            angle_source="radar",
        )
        result = shot_to_dict(shot)
        assert result["angle_source"] == "radar"
        assert result["launch_angle_vertical_confidence"] == 0.8
        assert result["launch_angle_vertical_source"] == "radar"
        assert result["launch_angle_horizontal_confidence"] is None
        assert result["launch_angle_horizontal_source"] is None

    def test_camera_assisted_horizontal_provenance_is_included(self):
        shot = Shot(
            ball_speed_mph=110.0,
            timestamp=datetime.now(),
            launch_angle_horizontal=0.6,
            launch_angle_horizontal_confidence=0.75,
            launch_angle_horizontal_source="camera_assisted_experimental",
            iwr6843_horizontal_deg=17.9,
            iwr6843_horizontal_confidence=0.8,
            experimental_camera_horizontal_deg=0.6,
            experimental_camera_horizontal_confidence=0.75,
            experimental_camera_horizontal_status="camera_assisted_high",
            experimental_camera_iwr_delta_deg=-17.3,
        )

        result = shot_to_dict(shot)

        assert result["launch_angle_horizontal"] == 0.6
        assert result["launch_angle_horizontal_source"] == "camera_assisted_experimental"
        assert result["iwr6843_horizontal_deg"] == 17.9
        assert result["experimental_camera_horizontal_deg"] == 0.6
        assert result["experimental_camera_horizontal_status"] == "camera_assisted_high"
        assert result["experimental_camera_iwr_delta_deg"] == -17.3
        assert "iwr6843_ball_range_evidence" not in result

    def test_live_fusion_keeps_radar_without_comparable_uncertainties(self, monkeypatch, tmp_path):
        import numpy as np

        from openflight.camera import ball_flight

        estimate_call = {}

        def fake_estimate(*_args, **kwargs):
            estimate_call.update(kwargs)
            return ball_flight.CameraBallEstimate(
                status="accepted",
                confidence_tier="high",
                horizontal_deg=0.6,
                support=20,
            )

        np.savez(
            tmp_path / "frames.npz",
            frames=np.zeros((8, 400, 640), dtype=np.uint8),
            host_timestamp_ns=np.arange(8, dtype=np.int64),
            trigger_host_timestamp_ns=np.int64(3),
        )
        monkeypatch.setattr(
            ball_flight,
            "estimate_camera_ball_flight",
            fake_estimate,
        )
        monkeypatch.setattr(
            server_module,
            "iwr6843_runtime",
            SimpleNamespace(
                calibration=SimpleNamespace(
                    tee_range_m=1.524,
                    radar_height_m=0.15875,
                    tee_ball_height_m=0.04,
                )
            ),
        )
        monkeypatch.setattr(
            server_module,
            "camera_capture_config",
            {
                "mount_height_m": 0.20955,
                "lateral_offset_m": 0.0762,
                "horizontal_offset_deg": -0.45,
                "roll_correction_deg": 2.8,
                "mirror_horizontal": True,
                "width": 640,
                "height": 400,
            },
        )
        shot = Shot(
            ball_speed_mph=110.0,
            timestamp=datetime.now(),
            launch_angle_horizontal=17.9,
            launch_angle_horizontal_confidence=0.8,
            launch_angle_horizontal_source="radar",
            iwr6843_horizontal_deg=17.9,
            iwr6843_horizontal_confidence=0.8,
            iwr6843_ball_range_evidence=object(),
        )
        capture = SimpleNamespace(valid=True, path=tmp_path)

        server_module._fuse_camera_ball_flight(shot, capture)

        assert shot.launch_angle_horizontal == 17.9
        assert shot.launch_angle_horizontal_source == "radar"
        assert shot.experimental_camera_horizontal_deg == 0.6
        assert shot.experimental_camera_horizontal_status == "camera_assisted_high"
        assert shot.iwr6843_horizontal_deg == 17.9
        assert estimate_call["geometry"].horizontal_offset_deg == -0.45
        assert estimate_call["geometry"].camera_lateral_offset_m == 0.0762
        assert estimate_call["geometry"].roll_correction_deg == 2.8
        assert estimate_call["geometry"].horizontal_pixel_sign == -1.0
        assert "ball_tracker" not in estimate_call
        assert estimate_call["geometry"].ball_lateral_offset_m == 0.0

    def _fuse_with_camera_estimate(self, monkeypatch, tmp_path, estimate, shot):
        from openflight.camera import ball_flight

        np.savez(
            tmp_path / "frames.npz",
            frames=np.zeros((8, 400, 640), dtype=np.uint8),
            host_timestamp_ns=np.arange(8, dtype=np.int64),
            trigger_host_timestamp_ns=np.int64(3),
        )
        monkeypatch.setattr(
            ball_flight, "estimate_camera_ball_flight", lambda *_args, **_kwargs: estimate
        )
        monkeypatch.setattr(
            server_module,
            "iwr6843_runtime",
            SimpleNamespace(
                calibration=SimpleNamespace(
                    tee_range_m=1.524, radar_height_m=0.15875, tee_ball_height_m=0.04
                )
            ),
        )
        monkeypatch.setattr(
            server_module,
            "camera_capture_config",
            {"mount_height_m": 0.20955, "width": 640, "height": 400},
        )
        server_module._fuse_camera_ball_flight(shot, SimpleNamespace(valid=True, path=tmp_path))

    def test_live_fusion_without_camera_preserves_radar_horizontal(self):
        shot = Shot(
            ball_speed_mph=110.0,
            timestamp=datetime.now(),
            launch_angle_horizontal=-2.0,
            launch_angle_horizontal_confidence=0.7,
            launch_angle_horizontal_source="radar",
            iwr6843_horizontal_deg=-2.0,
            iwr6843_horizontal_confidence=0.7,
        )

        server_module._fuse_camera_ball_flight(shot, None)

        assert shot.launch_angle_horizontal == -2.0
        assert shot.launch_angle_horizontal_confidence == 0.7
        assert shot.launch_angle_horizontal_source == "radar"
        assert shot.experimental_camera_horizontal_status == (
            "camera_withheld_fallback_iwr:rejected_no_camera_capture"
        )

    def test_live_camera_fusion_loads_capture_archive_once(self, monkeypatch, tmp_path):
        """Horizontal and club delivery should share one NPZ decode per shot."""
        np.savez(
            tmp_path / "frames.npz",
            frames=np.zeros((8, 4, 4), dtype=np.uint8),
            host_timestamp_ns=np.arange(8, dtype=np.int64),
            trigger_host_timestamp_ns=np.int64(3),
            pre_trigger_count=np.int32(4),
        )
        capture = SimpleNamespace(valid=True, path=tmp_path)
        real_load = np.load
        loads = []

        def counted_load(*args, **kwargs):
            loads.append(args[0])
            return real_load(*args, **kwargs)

        monkeypatch.setattr(np, "load", counted_load)
        fused_archives = []
        monkeypatch.setattr(
            server_module,
            "_fuse_camera_ball_flight",
            lambda _shot, _capture, archive: fused_archives.append(archive),
        )
        monkeypatch.setattr(
            server_module,
            "_fuse_camera_club_delivery",
            lambda _shot, _capture, archive: fused_archives.append(archive),
        )
        shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now())

        server_module._fuse_camera_measurements(shot, capture)

        assert len(loads) == 1
        assert len(fused_archives) == 2
        assert fused_archives[0] is fused_archives[1]
        assert fused_archives[0]["frames"].shape == (8, 4, 4)

    def test_camera_fusion_uses_registered_session_after_logger_switch(self, monkeypatch, tmp_path):
        """Deferred enrichment must not bind an old shot to a newer session."""
        from openflight.camera import fusion_processing
        from openflight.camera.geometry_contract import EffectiveCameraGeometryInputs

        np.savez(
            tmp_path / "frames.npz",
            frames=np.zeros((8, 4, 4), dtype=np.uint8),
            host_timestamp_ns=np.arange(8, dtype=np.int64),
            trigger_host_timestamp_ns=np.int64(3),
            pre_trigger_count=np.int32(4),
        )
        capture = SimpleNamespace(valid=True, path=tmp_path, metadata={})
        shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now(), shot_number=4)
        shot.camera_fusion_session_uuid = "session-old"
        monkeypatch.setattr(
            server_module, "camera_capture_runtime", SimpleNamespace(camera_analysis_eligible=True)
        )
        monkeypatch.setattr(
            server_module, "iwr6843_runtime", SimpleNamespace(calibration=SimpleNamespace())
        )
        monkeypatch.setattr(server_module, "camera_capture_config", {})
        monkeypatch.setattr(
            server_module,
            "get_session_logger",
            lambda: SimpleNamespace(active_session_uuid="session-new"),
        )
        monkeypatch.setattr(
            EffectiveCameraGeometryInputs,
            "from_live",
            lambda *_a, **_k: SimpleNamespace(),
        )
        seen = {}

        def fake_build_context(**kwargs):
            seen.update(kwargs)
            return {"sha256": "context"}

        monkeypatch.setattr(fusion_processing, "build_context", fake_build_context)
        monkeypatch.setattr(
            fusion_processing,
            "process_camera_fusion",
            lambda *_a: {
                "horizontal_decision": {
                    "camera_horizontal_deg": None,
                    "confidence": None,
                    "source": "iwr_fallback",
                    "status": "withheld",
                    "camera_iwr_delta_deg": None,
                    "selected_deg": None,
                },
                "ball_estimate": {"confidence_tier": "withheld", "status": "rejected"},
                "club_delivery": {
                    "attack_angle_deg": None,
                    "club_path_deg": None,
                    "status": "rejected",
                    "attack_confidence_tier": "withheld",
                    "path_confidence_tier": "withheld",
                },
                "errors": {},
            },
        )

        server_module._fuse_camera_measurements(shot, capture)

        assert seen["session_uuid"] == "session-old"
        assert shot.camera_fusion_context == {"sha256": "context"}

    def test_camera_fusion_freezes_the_lens_focal_length_for_the_capture_width(
        self, monkeypatch, tmp_path
    ):
        """The ball stage sizes the resting ball from its distance with the lens's focal."""
        from openflight.camera import fusion_processing
        from openflight.camera.geometry_contract import EffectiveCameraGeometryInputs

        np.savez(
            tmp_path / "frames.npz",
            frames=np.zeros((8, 4, 1280), dtype=np.uint8),
            host_timestamp_ns=np.arange(8, dtype=np.int64),
            trigger_host_timestamp_ns=np.int64(3),
            pre_trigger_count=np.int32(4),
        )
        capture = SimpleNamespace(valid=True, path=tmp_path, metadata={})
        shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now(), shot_number=4)
        shot.camera_fusion_session_uuid = "session-a"
        monkeypatch.setattr(
            server_module, "camera_capture_runtime", SimpleNamespace(camera_analysis_eligible=True)
        )
        monkeypatch.setattr(
            server_module, "iwr6843_runtime", SimpleNamespace(calibration=SimpleNamespace())
        )
        monkeypatch.setattr(server_module, "camera_capture_config", {})
        monkeypatch.setattr(
            server_module,
            "rig_geometry_config",
            {"lens": {"focal_px_by_arm": {"arm5": 2000.0001, "arm6": 1000.0001}}},
        )
        monkeypatch.setattr(
            EffectiveCameraGeometryInputs, "from_live", lambda *_a, **_k: SimpleNamespace()
        )
        seen = {}

        def fake_build_context(**kwargs):
            seen.update(kwargs)
            raise ValueError("stop after freezing the context")

        monkeypatch.setattr(fusion_processing, "build_context", fake_build_context)

        server_module._fuse_camera_measurements(shot, capture)

        assert seen["lens_focal_px"] == pytest.approx(2000.0001)

    def test_live_camera_fusion_matches_shared_core_replay(self, monkeypatch, tmp_path):
        from openflight.camera.fusion_processing import process_camera_fusion

        np.savez(
            tmp_path / "frames.npz",
            frames=np.zeros((20, 6, 8), dtype=np.uint8),
            host_timestamp_ns=np.arange(20, dtype=np.int64),
            trigger_host_timestamp_ns=np.int64(10),
            pre_trigger_count=np.int32(10),
        )
        capture = SimpleNamespace(valid=True, path=tmp_path, metadata={})
        calibration = SimpleNamespace(
            tee_range_m=1.5, radar_height_m=0.051, tee_ball_height_m=0.021
        )
        monkeypatch.setattr(
            server_module,
            "camera_capture_runtime",
            SimpleNamespace(camera_analysis_eligible=True),
        )
        monkeypatch.setattr(
            server_module, "iwr6843_runtime", SimpleNamespace(calibration=calibration)
        )
        monkeypatch.setattr(
            server_module,
            "camera_capture_config",
            {
                "mount_height_m": 0.095,
                "width": 8,
                "height": 6,
                "forward_offset_m": 0.03,
            },
        )
        shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now(), shot_number=4)
        shot.camera_fusion_session_uuid = "session-a"

        server_module._fuse_camera_measurements(shot, capture)
        archive = server_module._load_camera_capture_archive(capture)
        replay = process_camera_fusion(shot.camera_fusion_context, archive)

        assert shot.camera_fusion_processing == replay
        assert shot.experimental_fused_status == replay["club_delivery"]["status"]
        assert shot.experimental_camera_horizontal_status.startswith(
            replay["horizontal_decision"]["status"]
        )

    def test_live_camera_fusion_carries_the_club_stage_notes(self, monkeypatch, tmp_path):
        """The club stage's labels reach the shot beside its values."""

        np.savez(
            tmp_path / "frames.npz",
            frames=np.zeros((24, 6, 8), dtype=np.uint8),
            host_timestamp_ns=np.arange(24, dtype=np.int64),
            trigger_host_timestamp_ns=np.int64(10),
            pre_trigger_count=np.int32(10),
        )
        capture = SimpleNamespace(valid=True, path=tmp_path, metadata={})
        calibration = SimpleNamespace(
            tee_range_m=1.5, radar_height_m=0.051, tee_ball_height_m=0.021
        )
        monkeypatch.setattr(
            server_module, "camera_capture_runtime", SimpleNamespace(camera_analysis_eligible=True)
        )
        monkeypatch.setattr(
            server_module, "iwr6843_runtime", SimpleNamespace(calibration=calibration)
        )
        monkeypatch.setattr(
            server_module,
            "camera_capture_config",
            {"mount_height_m": 0.095, "width": 8, "height": 6, "forward_offset_m": 0.03},
        )
        shot = Shot(
            ball_speed_mph=100.0, club_speed_mph=80.0, timestamp=datetime.now(), shot_number=4
        )
        shot.camera_fusion_session_uuid = "session-a"

        server_module._fuse_camera_measurements(shot, capture)

        notes = shot.camera_fusion_processing["club_delivery"]["notes"]
        assert any(note.startswith("scene dim") for note in notes)
        assert [f"club: {note}" for note in notes] == [
            note for note in shot.camera_notes if note.startswith("club: ")
        ]

    def test_a_swing_without_a_tee_range_names_it_on_the_camera(self, monkeypatch, tmp_path):
        """The tee contract stands; the shot says what it lacked."""
        from openflight.camera.geometry_contract import NO_TEE_RANGE

        np.savez(
            tmp_path / "frames.npz",
            frames=np.zeros((20, 6, 8), dtype=np.uint8),
            host_timestamp_ns=np.arange(20, dtype=np.int64),
            trigger_host_timestamp_ns=np.int64(10),
            pre_trigger_count=np.int32(10),
        )
        monkeypatch.setattr(
            server_module, "camera_capture_runtime", SimpleNamespace(camera_analysis_eligible=True)
        )
        monkeypatch.setattr(
            server_module,
            "iwr6843_runtime",
            SimpleNamespace(
                calibration=SimpleNamespace(
                    tee_range_m=None, radar_height_m=0.051, tee_ball_height_m=0.021
                )
            ),
        )
        monkeypatch.setattr(
            server_module,
            "camera_capture_config",
            {"mount_height_m": 0.095, "width": 8, "height": 6},
        )
        shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now(), shot_number=4)
        shot.camera_fusion_session_uuid = "session-a"

        server_module._fuse_camera_measurements(
            shot, SimpleNamespace(valid=True, path=tmp_path, metadata={})
        )

        assert shot.camera_fusion_context["available"] is False
        assert NO_TEE_RANGE in shot.camera_notes

    def test_live_camera_fusion_labels_dark_frames_and_preserves_iwr(self, monkeypatch):
        """Ineligible lighting is a note; the camera stages still run."""
        runtime = SimpleNamespace(camera_analysis_eligible=False)
        monkeypatch.setattr(server_module, "camera_capture_runtime", runtime)
        decoded = []
        monkeypatch.setattr(
            server_module,
            "_load_camera_capture_archive",
            lambda _capture: decoded.append(True),
        )
        shot = Shot(
            ball_speed_mph=110.0,
            timestamp=datetime.now(),
            launch_angle_horizontal=-1.8,
            launch_angle_horizontal_confidence=0.8,
            launch_angle_horizontal_source="radar",
            iwr6843_horizontal_deg=-1.8,
            iwr6843_horizontal_confidence=0.8,
        )

        server_module._fuse_camera_measurements(shot, SimpleNamespace(valid=True))

        assert decoded == [True]
        assert shot.launch_angle_horizontal == -1.8
        assert shot.launch_angle_horizontal_source == "radar"
        assert shot.camera_notes == ["lighting: capture-time lighting was not analysis eligible"]
        assert shot.experimental_fused_status != "rejected_lighting_quality"
        assert shot_to_dict(shot)["camera_notes"] == shot.camera_notes

    def test_requested_calibrated_fusion_rejects_missing_mode_evidence_without_stopping_baseline(
        self, monkeypatch
    ):
        from openflight.camera.calibrated_projection import CalibrationPair, CalibrationSet

        # a pair for the clip's own 8x6 frames, whose capture lacks the mode evidence
        pair = CalibrationPair(mode=(8, 6), optical={"candidate": {}}, placement={})
        monkeypatch.setattr(server_module, "camera_calibration_set", CalibrationSet(pairs=(pair,)))
        monkeypatch.setattr(server_module, "camera_lens", None)
        monkeypatch.setattr(
            server_module, "camera_capture_runtime", SimpleNamespace(camera_analysis_eligible=True)
        )
        monkeypatch.setattr(
            server_module,
            "iwr6843_runtime",
            SimpleNamespace(
                calibration=SimpleNamespace(
                    tee_range_m=1.5, radar_height_m=0.051, tee_ball_height_m=0.021
                )
            ),
        )
        monkeypatch.setattr(
            server_module,
            "camera_capture_config",
            {"mount_height_m": 0.095, "width": 8, "height": 6},
        )
        monkeypatch.setattr(
            server_module,
            "_load_camera_capture_archive",
            lambda _capture: {
                "frames": np.zeros((4, 6, 8), np.uint8),
                "host_timestamp_ns": np.arange(4, dtype=np.int64),
                "trigger_host_timestamp_ns": np.int64(2),
                "pre_trigger_count": np.int32(2),
                "_capture_npz_sha256": "hash",
            },
        )
        baseline = []
        monkeypatch.setattr(
            server_module,
            "_fuse_camera_ball_flight",
            lambda *_args: baseline.append("ball"),
        )
        monkeypatch.setattr(
            server_module,
            "_fuse_camera_club_delivery",
            lambda *_args: baseline.append("club"),
        )
        shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now(), shot_number=1)
        shot.camera_fusion_session_uuid = "session"
        server_module._fuse_camera_measurements(shot, SimpleNamespace(valid=True, metadata={}))
        assert shot.calibrated_camera_status == "rejected"
        assert "capture_mode evidence" in shot.calibrated_camera_reason
        assert baseline == ["ball", "club"]

    def test_camera_fusion_uses_capture_time_exposure_state(self, monkeypatch):
        runtime = SimpleNamespace(camera_analysis_eligible=True)
        monkeypatch.setattr(server_module, "camera_capture_runtime", runtime)
        monkeypatch.setattr(server_module, "_load_camera_capture_archive", lambda _capture: None)
        shot = Shot(ball_speed_mph=110.0, timestamp=datetime.now())
        capture = SimpleNamespace(
            valid=True,
            metadata={
                "auto_exposure": {
                    "analysis_eligible": False,
                    "analysis_eligibility": {
                        "rule": "setup_ball",
                        "reason": "too bright for the ball: 83% of it is clipped",
                    },
                }
            },
        )

        server_module._fuse_camera_measurements(shot, capture)

        # the clip's own judgement, not the runtime's current one, labels the shot
        assert "lighting: too bright for the ball: 83% of it is clipped" in shot.camera_notes
        assert shot.experimental_fused_status != "rejected_lighting_quality"

    @pytest.mark.parametrize(
        ("auto_exposure", "applied_exposure_us", "status"),
        [
            (
                {
                    "analysis_eligible": True,
                    "exposure_us": 8000,
                    "gain": 2.0,
                    "controls_purpose": "still_photo",
                },
                8000,
                "rejected_still_photo_controls_active",
            ),
            (
                {
                    "analysis_eligible": True,
                    "exposure_us": 300,
                    "gain": 8.0,
                    "controls_purpose": "capture",
                },
                1250,
                "rejected_applied_controls_mismatch",
            ),
        ],
    )
    def test_optical_provenance_failures_label_the_camera_metrics(
        self, monkeypatch, auto_exposure, applied_exposure_us, status
    ):
        """The optical-quality verdict is recorded and noted, not a refusal."""
        monkeypatch.setattr(
            server_module, "camera_capture_runtime", SimpleNamespace(camera_analysis_eligible=True)
        )
        archive = {
            "exposure_us": np.full(4, applied_exposure_us, dtype=np.int32),
            "analogue_gain": np.full(4, auto_exposure["gain"], dtype=np.float32),
        }
        shot = Shot(ball_speed_mph=110.0, timestamp=datetime.now())
        capture = SimpleNamespace(valid=True, metadata={"auto_exposure": auto_exposure})

        server_module._fuse_camera_measurements(shot, capture, archive)
        result = shot_to_dict(shot)

        assert shot.experimental_fused_status != status
        assert f"optical quality: {status.removeprefix('rejected_')}" in shot.camera_notes
        assert result["camera_optical_quality"]["status"] == "withheld"
        assert result["camera_optical_quality"]["applied"]["exposure_us"] == applied_exposure_us

    def test_angle_source_none_by_default(self):
        shot = Shot(
            ball_speed_mph=150.0,
            timestamp=datetime.now(),
        )
        result = shot_to_dict(shot)
        assert result["angle_source"] is None
        assert result["launch_angle_vertical_source"] is None
        assert result["launch_angle_horizontal_source"] is None

    def test_camera_club_delivery_confidence_is_serialized(self):
        shot = Shot(
            ball_speed_mph=105.0,
            timestamp=datetime.now(),
            experimental_fused_attack_angle_deg=-4.2,
            experimental_fused_attack_angle_confidence="medium",
            experimental_fused_club_path_deg=3.1,
            experimental_fused_club_path_confidence="high",
            experimental_fused_status="approach_mixed",
        )

        result = shot_to_dict(shot)

        assert result["experimental_fused_attack_angle_confidence"] == "medium"
        assert result["experimental_fused_club_path_confidence"] == "high"

    def test_spin_diagnostics_included(self):
        """Rejected spin diagnostics should be present in UI payloads."""
        shot = Shot(
            ball_speed_mph=120.0,
            timestamp=datetime.now(),
            spin_snr=2.96,
            spin_peak_freq_hz=95.21484375,
            spin_candidates=[{"rank": 1, "rpm": 5713, "selected": True}],
            spin_phase_method="phase_residual",
            spin_phase_rpm=5713,
            spin_phase_snr=3.2,
            spin_phase_agreement_pct=2.1,
            spin_phase_confirmed=True,
            spin_rejection_reason="SNR too low (2.96, need 3.0)",
        )

        result = shot_to_dict(shot)

        assert result["spin_rpm"] is None
        assert result["spin_snr"] == 2.96
        assert result["spin_candidate_rpm"] == 5713
        assert result["spin_candidates"][0]["rpm"] == 5713
        assert result["spin_phase_method"] == "phase_residual"
        assert result["spin_phase_rpm"] == 5713
        assert result["spin_phase_snr"] == 3.2
        assert result["spin_phase_agreement_pct"] == 2.1
        assert result["spin_phase_confirmed"] is True
        assert result["spin_rejection_reason"] == "SNR too low (2.96, need 3.0)"

    @staticmethod
    def _float_fields():
        hints = typing.get_type_hints(Shot)
        return [f.name for f in dataclasses.fields(Shot) if "float" in str(hints[f.name])]

    def test_float_field_list_is_not_empty(self):
        assert "launch_angle_vertical" in self._float_fields()
        assert len(self._float_fields()) > 30

    @pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf], ids=["nan", "inf", "-inf"])
    def test_no_non_finite_float_field_raises_or_leaks_into_the_payload(self, bad):
        """A shot is never dropped; a non-finite metric goes out as null."""
        for name in self._float_fields():
            shot = Shot(ball_speed_mph=120.0, timestamp=datetime(2026, 10, 11, 9, 0, 0))
            setattr(shot, name, bad)
            result = shot_to_dict(shot)
            json.dumps(result, allow_nan=False)
            if name not in result:  # a field the UI schema doesn't carry
                continue
            assert result[name] is None, name
            assert {"id": name, "reason": f"non_finite_value:{bad!r}"} in result[
                "metrics_not_measured"
            ], name

    def test_a_non_finite_launch_leaves_carry_on_its_no_launch_path(self):
        """A non-finite value is a missing value: carry is the no-launch carry."""
        when = datetime(2026, 10, 11, 9, 0, 0)
        result = shot_to_dict(
            Shot(ball_speed_mph=120.0, timestamp=when, launch_angle_vertical=math.nan)
        )
        no_launch = shot_to_dict(Shot(ball_speed_mph=120.0, timestamp=when))
        assert result["metrics_not_measured"] == [
            {"id": "launch_angle_vertical", "reason": "non_finite_value:nan"}
        ]
        assert result["estimated_carry_yards"] == no_launch["estimated_carry_yards"]
        assert result["carry_range"] == no_launch["carry_range"]

    def test_a_derived_non_finite_metric_is_nulled_and_named(self):
        """Smash factor derives from an infinite ball speed; it is named (no table carry)."""
        result = shot_to_dict(
            Shot(
                ball_speed_mph=math.inf,
                club_speed_mph=100.0,
                timestamp=datetime(2026, 10, 11, 9, 0, 0),
            )
        )
        assert result["smash_factor"] is None
        assert result["estimated_carry_yards"] is None
        assert result["carry_range"] is None
        assert result["metrics_not_measured"] == [
            {"id": "ball_speed_mph", "reason": "non_finite_value:inf"},
            {"id": "smash_factor", "reason": "non_finite_value:inf"},
        ]
        json.dumps(result, allow_nan=False)

    def test_a_nulled_smash_factor_keeps_no_radial_ratio_label(self):
        """The radial-ratio label goes out only beside a smash value it describes."""
        result = shot_to_dict(
            Shot(
                ball_speed_mph=math.inf,
                club_speed_mph=100.0,
                timestamp=datetime(2026, 10, 12, 9, 0, 0),
                smash_factor_status="radial_ratio",
            )
        )
        assert result["smash_factor"] is None
        assert result["smash_factor_status"] is None

    def test_a_radial_ratio_label_reaches_the_payload(self):
        result = shot_to_dict(
            Shot(
                ball_speed_mph=150.0,
                club_speed_mph=103.789,
                timestamp=datetime(2026, 10, 12, 9, 0, 0),
                smash_factor_status="radial_ratio",
            )
        )
        assert result["smash_factor"] == 1.45
        assert result["smash_factor_status"] == "radial_ratio"

    @pytest.mark.parametrize("bad", [math.nan, math.inf], ids=["nan", "inf"])
    def test_a_nulled_metric_keeps_no_measuring_source_label(self, bad):
        """A value nulled for being non-finite reads like a missing one: its source is None."""
        when = datetime(2026, 10, 11, 9, 0, 0)
        result = shot_to_dict(
            Shot(
                ball_speed_mph=120.0,
                timestamp=when,
                launch_angle_vertical=bad,
                launch_angle_vertical_source="radar",
                angle_source="radar",
                launch_angle_horizontal=bad,
                launch_angle_horizontal_source="camera",
                spin_rpm=bad,
                spin_source="calculated",
                experimental_face_angle_deg=bad,
                experimental_face_angle_path_source="camera",
                experimental_face_angle_launch_source="camera",
            )
        )
        missing = shot_to_dict(Shot(ball_speed_mph=120.0, timestamp=when))
        for label in (
            "launch_angle_vertical_source",
            "angle_source",
            "launch_angle_horizontal_source",
            "spin_source",
            "experimental_face_angle_path_source",
            "experimental_face_angle_launch_source",
        ):
            assert result[label] is None, label
            assert result[label] == missing[label], label

    def test_a_finite_metric_keeps_its_source_when_another_is_nulled(self):
        result = shot_to_dict(
            Shot(
                ball_speed_mph=120.0,
                timestamp=datetime(2026, 10, 11, 9, 0, 0),
                launch_angle_vertical=14.0,
                launch_angle_vertical_source="radar",
                angle_source="radar",
                launch_angle_horizontal=math.nan,
                launch_angle_horizontal_source="radar",
            )
        )
        assert result["launch_angle_vertical_source"] == result["angle_source"] == "radar"
        assert result["launch_angle_horizontal_source"] is None

    def test_nested_non_finite_values_are_nulled_and_named_by_path(self):
        shot = Shot(
            ball_speed_mph=120.0,
            timestamp=datetime(2026, 10, 11, 9, 0, 0),
            inclinometer={"pitch_deg": math.nan, "roll_deg": 1.5},
        )
        result = shot_to_dict(shot)
        assert result["inclinometer"] == {"pitch_deg": None, "roll_deg": 1.5}
        assert result["metrics_not_measured"] == [
            {"id": "inclinometer.pitch_deg", "reason": "non_finite_value:nan"}
        ]

    def test_a_finite_shot_names_nothing_not_measured(self):
        result = shot_to_dict(Shot(ball_speed_mph=120.0, timestamp=datetime.now()))
        assert result["metrics_not_measured"] is None
        json.dumps(result, allow_nan=False)


class TestSessionStateClub:
    """Connect snapshots must include the active club so a UI reload can restore it."""

    @staticmethod
    def _connect_session_state(monkeypatch, monitor):
        emitted = []
        monkeypatch.setattr(server_module, "monitor", monitor)
        monkeypatch.setattr(server_module, "mock_mode", True)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "power_monitor", None)
        monkeypatch.setattr(server_module, "_emit_sim_snapshot", lambda: None)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio, "emit", lambda *args, **kwargs: emitted.append(args)
        )
        server_module.handle_connect()
        return next(data for name, data in emitted if name == "session_state")

    def test_connect_session_state_includes_current_club(self, monkeypatch):
        """Reload/dismiss keeps the server club, not a reset to driver."""
        monitor = MockLaunchMonitor()
        monitor.set_club(ClubType.IRON_7)

        payload = self._connect_session_state(monkeypatch, monitor)

        assert payload["club"] == "7-iron"

    def test_connect_session_state_defaults_to_driver(self, monkeypatch):
        """A fresh monitor with no set_club still reports driver."""
        payload = self._connect_session_state(monkeypatch, MockLaunchMonitor())

        assert payload["club"] == "driver"


class TestSwingSpeedMode:
    """Tests for swing speed training server helpers."""

    def test_swing_speed_to_dict(self):
        """Swing speed event payloads should be rounded and UI-friendly."""
        event = SwingSpeedEvent(
            peak_speed_mph=101.44,
            timestamp=datetime(2024, 1, 15, 10, 30, 0),
            duration_ms=347.8,
            reading_count=9,
            trigger_speed_mph=32.25,
            peak_magnitude=42,
        )

        result = swing_speed_to_dict(event)

        assert result == {
            "peak_speed_mph": 101.4,
            "timestamp": "2024-01-15T10:30:00",
            "duration_ms": 348,
            "reading_count": 9,
            "trigger_speed_mph": 32.2,
            "peak_magnitude": 42,
            "training_implement": "driver",
            "training_implement_label": "Driver",
            "profile_id": "",
            "profile_name": "",
            "unit": "mph",
            "mode": "swing-speed",
        }

    def test_swing_speed_to_shot_dict_supports_existing_ui(self):
        """Swing speed events should also map to the normal shot event shape."""
        event = SwingSpeedEvent(
            peak_speed_mph=101.44,
            timestamp=datetime(2024, 1, 15, 10, 30, 0),
            duration_ms=347.8,
            reading_count=9,
            trigger_speed_mph=32.25,
            peak_magnitude=42,
        )

        result = swing_speed_to_shot_dict(event)

        assert result["ball_speed_mph"] == 101.4
        assert result["club_speed_mph"] == 101.4
        assert result["club"] == "Driver"
        assert result["estimated_carry_yards"] == 0
        assert result["carry_range"] == [0, 0]
        assert result["mode"] == "swing-speed"
        assert result["swing_speed_reading_count"] == 9
        assert result["swing_speed_trigger_mph"] == 32.2
        assert result["training_implement"] == "driver"
        assert result["training_implement_label"] == "Driver"
        assert result["profile_name"] == ""

    def test_start_monitor_uses_swing_speed_monitor(self, monkeypatch):
        """Swing speed mode should start a club-only monitor and callback."""
        started = {}
        session = {}

        class FakeSwingSpeedMonitor:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.radar = SimpleNamespace(baud=57600)

            def connect(self):
                started["connected"] = True

            def get_radar_info(self):
                return {"Version": "test"}

            def start(self, event_callback=None, live_callback=None):
                started["event_callback"] = event_callback
                started["live_callback"] = live_callback

            def stop(self):
                started["stopped"] = True

            def disconnect(self):
                started["disconnected"] = True

        class FakeSessionLogger:
            def start_session(self, **kwargs):
                session.update(kwargs)

            def end_session(self):
                pass

            def log_connection(self, **kwargs):
                session["connection"] = kwargs

            def log_clock_sync(self, **kwargs):
                session["clock_sync"] = kwargs

        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: FakeSessionLogger())
        monkeypatch.setattr(
            "openflight.swing_speed.SwingSpeedMonitor",
            FakeSwingSpeedMonitor,
        )

        server_module.start_monitor(
            port="/dev/ops",
            swing_speed_mode=True,
            swing_speed_kwargs={
                "trigger_threshold_mph": 35.0,
                "max_speed_mph": 125.0,
                "min_readings": 4,
                "single_reading_peak_mph": 65.0,
                "num_reports": 8,
                "rejected_cooldown_ms": 50.0,
            },
        )

        assert server_module.monitor.kwargs == {
            "port": "/dev/ops",
            "trigger_threshold_mph": 35.0,
            "max_speed_mph": 125.0,
            "min_readings": 4,
            "single_reading_peak_mph": 65.0,
            "num_reports": 8,
            "rejected_cooldown_ms": 50.0,
        }
        assert started["connected"] is True
        assert started["event_callback"] is server_module.on_swing_speed_detected
        assert started["live_callback"] is server_module.on_live_reading
        assert session["mode"] == "swing-speed"
        assert session["trigger_type"] is None

        server_module.stop_monitor()

    def test_start_monitor_uses_mock_swing_speed_monitor(self, monkeypatch):
        """Mock swing speed mode should exercise the swing speed UI without hardware."""
        session = {}

        class FakeSessionLogger:
            def start_session(self, **kwargs):
                session.update(kwargs)

            def end_session(self):
                pass

        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: FakeSessionLogger())

        server_module.start_monitor(
            mock=True,
            swing_speed_mode=True,
            swing_speed_kwargs={
                "trigger_threshold_mph": 70.0,
                "max_speed_mph": 125.0,
                "min_readings": 5,
            },
        )

        assert isinstance(server_module.monitor, MockSwingSpeedMonitor)
        assert server_module.mock_mode is True
        assert server_module.mock_swing_speed_mode is True
        assert server_module.monitor.trigger_threshold_mph == 70.0
        assert server_module.monitor.max_speed_mph == 125.0
        assert server_module.monitor.min_readings == 5
        assert session["mode"] == "swing-speed"
        assert session["trigger_type"] is None

        server_module.stop_monitor()

    def test_mock_swing_speed_simulates_bounded_event(self):
        """Mock swing speed reps should respect configured lower and upper gates."""
        emitted = []
        monitor = MockSwingSpeedMonitor(
            trigger_threshold_mph=75.0,
            max_speed_mph=110.0,
            min_readings=5,
        )

        monitor.start(event_callback=emitted.append)
        event = monitor.simulate_shot()

        assert emitted == [event]
        assert 75.0 <= event.peak_speed_mph <= 110.0
        assert event.reading_count >= 5
        assert monitor.get_session_stats()["shot_count"] == 1

    def test_mock_swing_speed_stamps_training_implement(self):
        """Mock reps should use the selected training implement metadata."""
        monitor = MockSwingSpeedMonitor()

        assert (
            server_module.TRAINING_IMPLEMENT_LABELS["rypstick-3w-cw"]
            == "Rypstick 3 Weights + Counterweight"
        )

        monitor.set_training_implement("rypstick-3w-cw", "Rypstick 3 Weights + Counterweight")
        event = monitor.simulate_shot(peak_speed=95.0)
        shot = swing_speed_to_shot_dict(event)

        assert event.training_implement == "rypstick-3w-cw"
        assert event.training_implement_label == "Rypstick 3 Weights + Counterweight"
        assert shot["club"] == "Rypstick 3 Weights + Counterweight"

    def test_delete_session_row_removes_mock_swing_speed_event(self, monkeypatch):
        """Deleting a swing-speed UI row should remove the matching event."""
        monitor = MockSwingSpeedMonitor(
            trigger_threshold_mph=75.0,
            max_speed_mph=110.0,
            min_readings=5,
        )
        first = monitor.simulate_shot(peak_speed=95.0)
        second = monitor.simulate_shot(peak_speed=101.0)

        monkeypatch.setattr(server_module, "monitor", monitor)

        assert server_module._delete_session_row(first.timestamp.isoformat()) is True
        remaining = server_module._session_shots()

        assert len(remaining) == 1
        assert remaining[0]["timestamp"] == second.timestamp.isoformat()
        assert remaining[0]["club"] == "Driver"

    def test_set_radar_config_updates_swing_speed_gates(self, monkeypatch):
        """UI tuning should update live swing-speed lower and upper gates."""
        calls = []
        emitted = []

        class StubRadar:
            def set_min_speed_filter(self, value):
                calls.append(("min", value))

            def set_max_speed_filter(self, value):
                calls.append(("max", value))

        class StubSwingSpeedMonitor:
            radar = StubRadar()
            trigger_threshold_mph = 70.0
            max_speed_mph = 125.0

        monkeypatch.setattr(server_module, "monitor", StubSwingSpeedMonitor())
        monkeypatch.setattr(server_module, "mock_mode", False)
        monkeypatch.setattr(server_module, "radar_config", {"min_speed": 70, "max_speed": 125})
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )
        monkeypatch.setattr(
            server_module,
            "log_session_error",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr(
            "openflight.swing_speed.SwingSpeedMonitor",
            StubSwingSpeedMonitor,
        )

        server_module.handle_set_radar_config({"min_speed": 55, "max_speed": 115})

        assert calls == [("min", 55), ("max", 115)]
        assert server_module.monitor.trigger_threshold_mph == 55.0
        assert server_module.monitor.max_speed_mph == 115.0
        assert emitted[-1] == ("radar_config", {"min_speed": 55, "max_speed": 115})

    def test_set_radar_config_forwards_zero_max_speed_to_clear_the_filter(self, monkeypatch):
        """max_speed 0 must still reach the radar on the default launch path.

        AN-010-AD (p10) defines "R<0 resets to no limit", so 0 is how the UI
        clears a previously-set ceiling -- the default DebugPanel slider allows
        it (min=0). Skipping the command leaves the old ceiling active on the
        radar while radar_config reports 0, silently dropping fast shots.
        """
        calls = []

        class StubRadar:
            def set_min_speed_filter(self, value):
                calls.append(("min", value))

            def set_max_speed_filter(self, value):
                calls.append(("max", value))

        class StubMonitor:
            radar = StubRadar()

        monkeypatch.setattr(server_module, "monitor", StubMonitor())
        monkeypatch.setattr(server_module, "mock_mode", False)
        monkeypatch.setattr(server_module, "mock_swing_speed_mode", False)
        monkeypatch.setattr(server_module, "radar_config", {"min_speed": 10, "max_speed": 150})
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *_a, **_kw: None)
        monkeypatch.setattr(server_module, "log_session_error", lambda *_a, **_kw: None)

        server_module.handle_set_radar_config({"max_speed": 0})

        assert ("max", 0) in calls, (
            "R<0 is the documented reset-to-no-limit; suppressing it leaves the "
            f"previous ceiling active on the radar. Calls: {calls}"
        )
        assert server_module.radar_config["max_speed"] == 0


class TestProfileStamping:
    """Shot and swing-speed payloads carry profile id plus a name snapshot."""

    def test_shot_to_dict_emits_profile_fields(self):
        shot = Shot(
            ball_speed_mph=140.0,
            club_speed_mph=100.0,
            club=ClubType.DRIVER,
            timestamp=datetime(2026, 8, 27, 10, 0, 0),
        )
        shot.profile_id = "abc123"
        shot.profile_name = "Home Range"

        payload = shot_to_dict(shot)

        assert payload["profile_id"] == "abc123"
        assert payload["profile_name"] == "Home Range"
        assert "player_name" not in payload

    def test_unstamped_shot_has_empty_profile_fields(self):
        shot = Shot(
            ball_speed_mph=140.0,
            club_speed_mph=100.0,
            club=ClubType.DRIVER,
            timestamp=datetime(2026, 8, 27, 10, 0, 0),
        )

        assert shot.profile_id == ""
        assert shot.profile_name == ""

    def test_swing_speed_dicts_emit_profile_fields(self):
        event = SwingSpeedEvent(
            peak_speed_mph=101.4,
            timestamp=datetime(2026, 8, 27, 10, 0, 0),
            duration_ms=347.8,
            reading_count=9,
            trigger_speed_mph=32.2,
        )
        event.profile_id = "abc123"
        event.profile_name = "Home Range"

        event_payload = swing_speed_to_dict(event)
        shot_payload = swing_speed_to_shot_dict(event)

        assert event_payload["profile_id"] == "abc123"
        assert event_payload["profile_name"] == "Home Range"
        assert shot_payload["profile_id"] == "abc123"
        assert shot_payload["profile_name"] == "Home Range"
        assert "player_name" not in event_payload
        assert "player_name" not in shot_payload


class TestEstimateLaunchAngle:
    """Tests for launch angle estimation from club type and ball speed."""

    def test_driver_average_speed(self):
        """Driver at average speed should return baseline launch angle."""
        angle, confidence = estimate_launch_angle(ClubType.DRIVER, 143)
        assert angle == 11.0
        assert confidence == 0.2

    def test_driver_fast_lowers_launch(self):
        """Faster than average ball speed should produce lower launch."""
        angle, _ = estimate_launch_angle(ClubType.DRIVER, 160)
        assert angle < 11.0

    def test_driver_slow_raises_launch(self):
        """Slower than average ball speed should produce higher launch."""
        angle, _ = estimate_launch_angle(ClubType.DRIVER, 120)
        assert angle > 11.0

    def test_wedge_high_launch(self):
        """Wedges should have high baseline launch angle."""
        angle, _ = estimate_launch_angle(ClubType.LW, 70)
        assert angle >= 30.0

    def test_floor_at_5_degrees(self):
        """Launch angle should never go below 5 degrees."""
        angle, _ = estimate_launch_angle(ClubType.DRIVER, 300)
        assert angle >= 5.0

    def test_unknown_club(self):
        """Unknown club should still return a reasonable estimate."""
        angle, confidence = estimate_launch_angle(ClubType.UNKNOWN, 120)
        assert 5.0 <= angle <= 40.0
        assert confidence == 0.2

    def test_low_smash_lowers_launch(self):
        """Low smash factor (thin hit) should lower launch angle, clamped."""
        baseline, _ = estimate_launch_angle(ClubType.DRIVER, 143)
        angle, _ = estimate_launch_angle(ClubType.DRIVER, 143, club_speed_mph=110)
        # smash = 143/110 = 1.30, well below optimal 1.48
        # Adjustment clamped to -3.0 degrees, so angle ≈ 11.0 - 3.0 = 8.0
        assert angle < baseline
        assert 7.0 <= angle <= 9.0

    def test_optimal_smash_no_change(self):
        """Optimal smash factor should not shift launch angle."""
        angle, _ = estimate_launch_angle(ClubType.DRIVER, 143, club_speed_mph=96.6)
        # smash = 143/96.6 ≈ 1.48 (optimal for driver)
        assert angle == 11.0

    def test_smash_raises_confidence(self):
        """Providing club speed should raise confidence from 0.2 to 0.35."""
        _, conf = estimate_launch_angle(ClubType.DRIVER, 143, club_speed_mph=96.6)
        assert conf == 0.35

    def test_high_smash_raises_launch(self):
        """High smash factor should slightly raise launch angle."""
        baseline, _ = estimate_launch_angle(ClubType.DRIVER, 143)
        # smash = 143/90 ≈ 1.59, above optimal 1.48
        angle, _ = estimate_launch_angle(ClubType.DRIVER, 143, club_speed_mph=90)
        assert angle > baseline
        assert angle <= baseline + 2.0  # capped at +2.0 degrees

    def test_iron_smash_adjustment(self):
        """Iron smash factor adjustment should lower angle for thin hit."""
        baseline, _ = estimate_launch_angle(ClubType.IRON_7, 100)
        # Low smash for 7-iron: smash = 100/80 = 1.25, below optimal ~1.34
        angle, _ = estimate_launch_angle(ClubType.IRON_7, 100, club_speed_mph=80)
        assert angle < baseline
        assert angle >= baseline - 3.0  # clamped

    def test_no_club_speed_unchanged(self):
        """Without club speed, behavior should be identical to current."""
        angle, conf = estimate_launch_angle(ClubType.DRIVER, 143)
        assert angle == 11.0
        assert conf == 0.2

    def test_zero_club_speed_ignored(self):
        """Zero club speed should be treated as no club speed."""
        angle, conf = estimate_launch_angle(ClubType.DRIVER, 143, club_speed_mph=0)
        assert angle == 11.0
        assert conf == 0.2

    def test_high_spin_raises_launch(self):
        """High spin should nudge launch angle up."""
        baseline, _ = estimate_launch_angle(ClubType.DRIVER, 143)
        angle, _ = estimate_launch_angle(ClubType.DRIVER, 143, spin_rpm=4000)
        # 4000 rpm is above optimal ~2500 for driver at 143 mph
        assert angle > baseline

    def test_low_spin_lowers_launch(self):
        """Low spin should nudge launch angle down."""
        baseline, _ = estimate_launch_angle(ClubType.DRIVER, 143)
        angle, _ = estimate_launch_angle(ClubType.DRIVER, 143, spin_rpm=1000)
        assert angle < baseline

    def test_spin_with_smash_raises_confidence(self):
        """Providing both club speed and spin should raise confidence to 0.5."""
        _, conf = estimate_launch_angle(ClubType.DRIVER, 143, club_speed_mph=96.6, spin_rpm=2500)
        assert conf == 0.5

    def test_spin_alone_confidence(self):
        """Spin without club speed should raise confidence to 0.35."""
        _, conf = estimate_launch_angle(ClubType.DRIVER, 143, spin_rpm=2500)
        assert conf == 0.35


class TestMockLaunchMonitor:
    """Tests for MockLaunchMonitor."""

    def test_initial_state(self):
        """New mock monitor should have empty state."""
        monitor = MockLaunchMonitor()

        assert monitor._shots == []
        assert monitor._current_club == ClubType.DRIVER
        assert not monitor._running

    def test_connect_disconnect(self):
        """Connect and disconnect should work."""
        monitor = MockLaunchMonitor()

        assert monitor.connect() is True
        monitor.disconnect()
        assert not monitor._running

    def test_simulate_shot(self):
        """Simulating a shot should create a shot record."""
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()

        shot = monitor.simulate_shot(ball_speed=150.0)

        assert len(monitor._shots) == 1
        assert 140.0 <= shot.ball_speed_mph <= 160.0  # ±10 variance
        assert shot.club == ClubType.DRIVER
        assert shot.mode == "mock"
        assert shot.spin_rpm is not None and shot.spin_rpm >= 1000
        assert shot.launch_angle_vertical is not None and shot.launch_angle_vertical >= 5.0
        assert shot.launch_angle_horizontal is not None
        assert shot.launch_angle_confidence is not None

    def test_simulate_shot_with_callback(self):
        """Callback should be called when shot is simulated."""
        monitor = MockLaunchMonitor()
        received_shots = []

        def callback(shot):
            received_shots.append(shot)

        monitor.connect()
        monitor.start(shot_callback=callback)
        monitor.simulate_shot()

        assert len(received_shots) == 1

    def test_set_club(self):
        """Set club should affect future shots."""
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()

        monitor.set_club(ClubType.IRON_7)
        shot = monitor.simulate_shot()

        assert shot.club == ClubType.IRON_7

    def test_get_shots(self):
        """Get shots should return copy of shots list."""
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        monitor.simulate_shot()
        monitor.simulate_shot()

        shots = monitor.get_shots()

        assert len(shots) == 2
        # Verify it's a copy
        shots.append(None)
        assert len(monitor._shots) == 2

    def test_session_stats_empty(self):
        """Empty session should return zero stats."""
        monitor = MockLaunchMonitor()

        stats = monitor.get_session_stats()

        assert stats["shot_count"] == 0
        assert stats["avg_ball_speed"] == 0

    def test_session_stats_with_shots(self):
        """Session stats should reflect shots taken."""
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        monitor.simulate_shot(ball_speed=140.0)
        monitor.simulate_shot(ball_speed=150.0)
        monitor.simulate_shot(ball_speed=160.0)

        stats = monitor.get_session_stats()

        assert stats["shot_count"] == 3
        # Averages will vary due to ±10 variance, but should be in range
        assert 140 <= stats["avg_ball_speed"] <= 160
        assert stats["avg_club_speed"] is not None
        assert stats["avg_smash_factor"] is not None

    def test_clear_session(self):
        """Clear session should reset all shots."""
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        monitor.simulate_shot()
        monitor.simulate_shot()

        monitor.clear_session()

        assert monitor._shots == []
        assert monitor.get_session_stats()["shot_count"] == 0


class TestProfileSocketHandlers:
    """Every mutation answers with the authoritative snapshot."""

    @pytest.fixture(name="store")
    def fixture_store(self, tmp_path, monkeypatch):
        from openflight.profiles import ProfileStore

        store = ProfileStore(tmp_path / "profiles.json")
        monkeypatch.setattr(server_module, "profile_store", store)
        return store

    @pytest.fixture(name="emitted")
    def fixture_emitted(self, monkeypatch):
        captured = []
        monkeypatch.setattr(
            server_module.socketio, "emit", lambda *args, **kwargs: captured.append(args)
        )
        return captured

    @staticmethod
    def _last_snapshot(emitted):
        return next(payload for name, payload in reversed(emitted) if name == "profiles")

    def test_get_profiles_emits_snapshot(self, store, emitted):
        server_module.handle_get_profiles()

        snapshot = self._last_snapshot(emitted)
        assert snapshot["active_profile_id"] == store.get_active().id
        assert len(snapshot["profiles"]) == 1

    def test_add_profile_adds_and_broadcasts(self, store, emitted):
        server_module.handle_add_profile({"name": "Home Range"})

        snapshot = self._last_snapshot(emitted)
        assert [entry["name"] for entry in snapshot["profiles"]][-1] == "Home Range"
        assert snapshot["active_profile_id"] == store.list()[-1].id

    def test_add_profile_with_blank_name_broadcasts_unchanged_snapshot(self, store, emitted):
        server_module.handle_add_profile({"name": "   "})

        assert len(self._last_snapshot(emitted)["profiles"]) == 1

    def test_set_active_profile_switches(self, store, emitted):
        first = store.list()[0]
        store.add("Second")

        server_module.handle_set_active_profile({"profile_id": first.id})

        assert self._last_snapshot(emitted)["active_profile_id"] == first.id

    def test_set_active_profile_with_unknown_id_broadcasts_unchanged_snapshot(self, store, emitted):
        before = store.get_active().id

        server_module.handle_set_active_profile({"profile_id": "ghost"})

        assert self._last_snapshot(emitted)["active_profile_id"] == before

    def test_rename_profile_broadcasts_new_name(self, store, emitted):
        added = store.add("Rnage")

        server_module.handle_rename_profile({"profile_id": added.id, "name": "Range"})

        assert self._last_snapshot(emitted)["profiles"][-1]["name"] == "Range"

    def test_remove_profile_deletes_inactive(self, store, emitted):
        doomed = store.add("Doomed")
        store.add("Keeper")

        server_module.handle_remove_profile({"profile_id": doomed.id})

        names = [entry["name"] for entry in self._last_snapshot(emitted)["profiles"]]
        assert "Doomed" not in names

    def test_remove_profile_refuses_the_active_one(self, store, emitted):
        active = store.add("Active")

        server_module.handle_remove_profile({"profile_id": active.id})

        snapshot = self._last_snapshot(emitted)
        assert snapshot["active_profile_id"] == active.id
        assert len(snapshot["profiles"]) == 2

    def test_remove_profile_refuses_when_profile_has_shots(self, store, emitted, monkeypatch):
        doomed = store.add("Doomed")
        store.add("Keeper")
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        shot = monitor.simulate_shot()
        shot.profile_id = doomed.id
        monkeypatch.setattr(server_module, "monitor", monitor)

        server_module.handle_remove_profile({"profile_id": doomed.id})

        names = [entry["name"] for entry in self._last_snapshot(emitted)["profiles"]]
        assert "Doomed" in names
        assert [row.profile_id for row in monitor.get_shots()] == [doomed.id]

    def test_remove_profile_succeeds_after_session_rows_are_cleared(
        self, store, emitted, monkeypatch
    ):
        doomed = store.add("Doomed")
        store.add("Keeper")
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        shot = monitor.simulate_shot()
        shot.profile_id = doomed.id
        monkeypatch.setattr(server_module, "monitor", monitor)

        server_module.handle_clear_session({"profile_id": doomed.id})
        server_module.handle_remove_profile({"profile_id": doomed.id})

        names = [entry["name"] for entry in self._last_snapshot(emitted)["profiles"]]
        assert "Doomed" not in names
        assert monitor.get_shots() == []

    def test_remove_profile_refuses_when_profile_has_swing_speed_events(
        self, store, emitted, monkeypatch
    ):
        doomed = store.add("Doomed")
        store.add("Keeper")
        monitor = MockSwingSpeedMonitor()
        monitor.connect()
        monitor.start()
        event = SwingSpeedEvent(
            peak_speed_mph=100.0,
            timestamp=datetime(2026, 8, 27, 10, 0, 0),
            duration_ms=300.0,
            reading_count=8,
            trigger_speed_mph=32.0,
        )
        event.profile_id = doomed.id
        monitor._events[:] = [event]  # pylint: disable=protected-access
        monkeypatch.setattr(server_module, "monitor", monitor)

        server_module.handle_remove_profile({"profile_id": doomed.id})

        names = [entry["name"] for entry in self._last_snapshot(emitted)["profiles"]]
        assert "Doomed" in names
        assert [row.profile_id for row in monitor.get_events()] == [doomed.id]

    def test_handlers_tolerate_non_dict_payloads(self, store, emitted):
        server_module.handle_set_active_profile(None)
        server_module.handle_add_profile("not a dict")
        server_module.handle_rename_profile(None)
        server_module.handle_remove_profile(None)

        assert len(self._last_snapshot(emitted)["profiles"]) == 1

    def test_switching_active_profile_via_handler_is_seen_by_later_events(
        self, store, emitted, monkeypatch
    ):
        """A mutation handler must change what later events are stamped with.

        Regression guard for a gap a reviewer found: earlier coverage only
        called ``store.add()`` directly (which sets the new profile active as
        a side effect of the mutator) and never actually went through
        ``handle_set_active_profile``. This drives the real handler, then a
        real event callback, so it would catch either side caching a stale
        selection.
        """
        first = store.list()[0]
        second = store.add("Second")
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        monkeypatch.setattr(server_module, "monitor", monitor)

        server_module.handle_set_active_profile({"profile_id": first.id})
        shot = monitor.simulate_shot(ball_speed=140.0)
        on_shot_detected(shot)

        assert shot.profile_id == first.id
        assert shot.profile_id != second.id


class TestShotProfileStamping:
    """Shots take their attribution from the active profile."""

    def test_shot_is_stamped_with_active_profile(self, tmp_path, monkeypatch):
        from openflight.profiles import ProfileStore

        store = ProfileStore(tmp_path / "profiles.json")
        active = store.add("Home Range")
        monkeypatch.setattr(server_module, "profile_store", store)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        monkeypatch.setattr(server_module, "monitor", monitor)
        shot = monitor.simulate_shot(ball_speed=140.0)

        on_shot_detected(shot)

        assert shot.profile_id == active.id
        assert shot.profile_name == "Home Range"

    def test_swing_speed_event_is_stamped_with_active_profile(self, tmp_path, monkeypatch):
        from openflight.profiles import ProfileStore

        store = ProfileStore(tmp_path / "profiles.json")
        active = store.add("David")
        monkeypatch.setattr(server_module, "profile_store", store)
        emitted = []
        monkeypatch.setattr(
            server_module.socketio, "emit", lambda *args, **kwargs: emitted.append(args)
        )

        event = SwingSpeedEvent(
            peak_speed_mph=101.44,
            timestamp=datetime(2026, 8, 27, 10, 30, 0),
            duration_ms=347.8,
            reading_count=9,
            trigger_speed_mph=32.25,
        )
        server_module.on_swing_speed_detected(event)

        shot_payload = next(payload for name, payload in emitted if name == "shot")
        assert shot_payload["shot"]["profile_id"] == active.id
        assert shot_payload["shot"]["profile_name"] == "David"


class TestHandleClearSession:
    """Clear session removes only the active profile's rows, matched by id."""

    @pytest.fixture(name="store")
    def fixture_store(self, tmp_path, monkeypatch):
        from openflight.profiles import ProfileStore

        store = ProfileStore(tmp_path / "profiles.json")
        monkeypatch.setattr(server_module, "profile_store", store)
        return store

    def test_removes_only_that_profiles_shots(self, store, monkeypatch):
        james = store.add("James")
        alex = store.add("Alex")
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        james_shot = monitor.simulate_shot(ball_speed=140.0)
        james_shot.profile_id = james.id
        james_shot.profile_name = "James"
        alex_shot = monitor.simulate_shot(ball_speed=150.0)
        alex_shot.profile_id = alex.id
        alex_shot.profile_name = "Alex"

        emitted = []
        monkeypatch.setattr(server_module, "monitor", monitor)
        monkeypatch.setattr(
            server_module.socketio, "emit", lambda *args, **kwargs: emitted.append(args)
        )

        server_module.handle_clear_session({"profile_id": james.id})

        assert [shot.profile_name for shot in monitor.get_shots()] == ["Alex"]
        _event, payload = next(args for args in emitted if args[0] == "session_cleared")
        assert payload["profile_id"] == james.id
        assert [entry["profile_name"] for entry in payload["shots"]] == ["Alex"]

    def test_uses_active_profile_when_payload_omits_id(self, store, monkeypatch):
        alex = store.add("Alex")
        james = store.add("James")
        store.set_active(alex.id)
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        first = monitor.simulate_shot()
        first.profile_id = alex.id
        second = monitor.simulate_shot()
        second.profile_id = james.id

        monkeypatch.setattr(server_module, "monitor", monitor)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        server_module.handle_clear_session()

        assert [shot.profile_id for shot in monitor.get_shots()] == [james.id]

    def test_profiles_with_names_differing_only_in_case_do_not_collide(self, store, monkeypatch):
        """The old name-keyed code folded case and cleared both. Ids must not."""
        lower = store.add("james")
        upper = store.add("James")
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        lower_shot = monitor.simulate_shot()
        lower_shot.profile_id = lower.id
        lower_shot.profile_name = "james"
        upper_shot = monitor.simulate_shot()
        upper_shot.profile_id = upper.id
        upper_shot.profile_name = "James"

        monkeypatch.setattr(server_module, "monitor", monitor)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        server_module.handle_clear_session({"profile_id": lower.id})

        assert [shot.profile_name for shot in monitor.get_shots()] == ["James"]

    def test_unstamped_shots_belong_to_no_profile(self, store, monkeypatch):
        active = store.get_active()
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        monitor.simulate_shot()

        monkeypatch.setattr(server_module, "monitor", monitor)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        server_module.handle_clear_session({"profile_id": active.id})

        assert len(monitor.get_shots()) == 1

    def test_emits_cleared_payload_without_monitor(self, store, monkeypatch):
        """UI still gets an ack so the confirm dialog can close."""
        active = store.get_active()
        emitted = []
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(
            server_module.socketio, "emit", lambda *args, **kwargs: emitted.append(args)
        )

        server_module.handle_clear_session({"profile_id": active.id})

        _event, payload = next(args for args in emitted if args[0] == "session_cleared")
        assert payload["profile_id"] == active.id

    def test_clears_only_that_profiles_swing_speed_events(self, store, monkeypatch):
        james = store.add("James")
        alex = store.add("Alex")
        monitor = MockSwingSpeedMonitor()
        monitor.connect()
        monitor.start()
        first = SwingSpeedEvent(
            peak_speed_mph=100.0,
            timestamp=datetime(2026, 8, 27, 10, 0, 0),
            duration_ms=300.0,
            reading_count=8,
            trigger_speed_mph=32.0,
        )
        first.profile_id = james.id
        second = SwingSpeedEvent(
            peak_speed_mph=105.0,
            timestamp=datetime(2026, 8, 27, 10, 1, 0),
            duration_ms=310.0,
            reading_count=8,
            trigger_speed_mph=32.0,
        )
        second.profile_id = alex.id
        monitor._events[:] = [first, second]  # pylint: disable=protected-access

        monkeypatch.setattr(server_module, "monitor", monitor)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        server_module.handle_clear_session({"profile_id": james.id})

        assert [
            event.profile_id
            for event in monitor._events  # pylint: disable=protected-access
        ] == [alex.id]


class TestSessionStatePayload:
    """session_state no longer carries a selection, so it cannot race."""

    def test_payload_has_no_selection_field(self, monkeypatch):
        monitor = MockLaunchMonitor()
        monitor.connect()
        monitor.start()
        monkeypatch.setattr(server_module, "monitor", monitor)

        payload = server_module._session_state_payload()  # pylint: disable=protected-access

        assert "player_name" not in payload
        assert "profile_id" not in payload
        assert "active_profile_id" not in payload


class TestRadarLaunchGuard:
    """Tests for club-and-speed sanity checks on radar launch angles."""

    SESSION_LOG_PATH = (
        Path(__file__).parent.parent / "session_logs" / "session_20260402_121507_range.jsonl"
    )

    def test_rejects_implausible_7iron_launch(self):
        """An obviously impossible 7-iron launch angle should be rejected."""
        plausible, details = radar_launch_is_plausible(
            radar_angle_deg=79.4,
            club=ClubType.IRON_7,
            ball_speed_mph=100.0,
        )

        assert plausible is False
        assert details["expected_launch_deg"] == pytest.approx(20.5)
        assert details["delta_deg"] > details["allowed_delta_deg"]

    def test_accepts_plausible_driver_launch(self):
        """A realistic driver launch angle should pass the sanity guard."""
        plausible, details = radar_launch_is_plausible(
            radar_angle_deg=17.8,
            club=ClubType.DRIVER,
            ball_speed_mph=97.9,
            club_speed_mph=66.0,
        )

        assert plausible is True
        assert details["delta_deg"] < details["allowed_delta_deg"]

    def test_accepts_low_iron_launch(self):
        """Thin/low iron shots are real and should not be replaced by estimates."""
        plausible, details = radar_launch_is_plausible(
            radar_angle_deg=6.9,
            club=ClubType.IRON_9,
            ball_speed_mph=54.8,
        )

        assert plausible is True
        assert details["delta_deg"] > details["allowed_delta_deg"]

    def test_flags_known_outliers_in_real_session_log(self):
        """Historic backyard session log should surface the same three driver outliers."""
        if not self.SESSION_LOG_PATH.exists():
            pytest.skip(f"Session log not found: {self.SESSION_LOG_PATH}")

        implausible_shots = []
        total_shots = 0

        with self.SESSION_LOG_PATH.open() as f:
            for line in f:
                entry = json.loads(line)
                if entry.get("type") != "shot_detected":
                    continue

                total_shots += 1
                plausible, _ = radar_launch_is_plausible(
                    radar_angle_deg=entry["launch_angle_vertical"],
                    club=ClubType(entry["club"]),
                    ball_speed_mph=entry["ball_speed_mph"],
                    club_speed_mph=entry.get("club_speed_mph"),
                    spin_rpm=entry.get("spin_rpm"),
                )
                if not plausible:
                    implausible_shots.append(entry["shot_number"])

        assert total_shots == 11
        assert implausible_shots == [3, 9, 11]


class TestKLD7BufferUnderfillWarning:
    """The buffer-underfill warning surfaces stream-rate problems in
    production logs without requiring a replay.
    """

    def test_full_buffer_does_not_warn(self, caplog):
        import logging

        from openflight.server import _warn_if_kld7_buffer_underfilled

        with caplog.at_level(logging.WARNING, logger="openflight.server"):
            # Expected ~204; full buffer should not warn.
            _warn_if_kld7_buffer_underfilled("vertical", 200)
        warns = [r for r in caplog.records if "underfilled" in r.message]
        assert not warns

    def test_underfilled_buffer_warns(self, caplog):
        import logging

        from openflight.server import _warn_if_kld7_buffer_underfilled

        with caplog.at_level(logging.WARNING, logger="openflight.server"):
            _warn_if_kld7_buffer_underfilled("vertical", 50)  # ~25%
        warns = [r for r in caplog.records if "underfilled" in r.message]
        assert warns, "Expected underfill WARNING but got none"
        assert "vertical" in warns[0].message
        assert "50/204" in warns[0].message or "50/" in warns[0].message

    def test_empty_buffer_does_not_warn(self, caplog):
        # frame_count=0 means snapshot wasn't taken or stream hadn't
        # started; not the underfill case we care about.
        import logging

        from openflight.server import _warn_if_kld7_buffer_underfilled

        with caplog.at_level(logging.WARNING, logger="openflight.server"):
            _warn_if_kld7_buffer_underfilled("horizontal", 0)
        warns = [r for r in caplog.records if "underfilled" in r.message]
        assert not warns


class TestKLD7PostShotCaptureDelay:
    """Live K-LD7 extraction should include post-impact frames."""

    def test_waits_until_post_shot_capture_time(self, monkeypatch):
        sleeps = []
        monkeypatch.setattr(server_module.time, "time", lambda: 1000.0)
        monkeypatch.setattr(server_module.time, "sleep", lambda delay: sleeps.append(delay))

        server_module._maybe_wait_for_kld7_post_shot_frames(1000.0)

        assert sleeps == [pytest.approx(0.18)]

    def test_does_not_wait_when_processing_is_already_past_capture_time(self, monkeypatch):
        sleeps = []
        monkeypatch.setattr(server_module.time, "time", lambda: 1000.2)
        monkeypatch.setattr(server_module.time, "sleep", lambda delay: sleeps.append(delay))

        server_module._maybe_wait_for_kld7_post_shot_frames(1000.0)

        assert sleeps == []


class OnShotDetectedHelpers:
    """Fixtures and helpers for live shot processing tests (shared by other test files)."""

    @pytest.fixture(autouse=True)
    def _reset_ordered_pipeline(self, monkeypatch):
        server_module._reset_shot_sequence()
        monkeypatch.setattr(server_module, "_deferred_shot_enrichment", deque())
        yield
        _wait_for_shot_finalization_idle()

    class RecordingSessionLog:
        def __init__(self):
            self.stats = {"shots_detected": 0}
            self.shots = []
            self.shot_updates = []
            self.rolling_buffer_captures = []
            self.iwr6843_captures = []
            self.camera_captures = []
            self.all_shots_logged = threading.Event()

        def log_shot(self, shot, pipeline_ms=None):
            self.stats["shots_detected"] += 1
            shot_data = shot.to_dict()
            if shot_data["shot_number"] is None:
                shot_data["shot_number"] = self.stats["shots_detected"]
            if pipeline_ms is not None:
                shot_data["pipeline_ms"] = pipeline_ms
            self.shots.append(shot_data)
            if len(self.shots) == 4:
                self.all_shots_logged.set()

        def log_shot_update(self, shot, pipeline_ms=None, *, update, expected_session_uuid=None):
            del expected_session_uuid
            shot_data = shot.to_dict()
            shot_data["pipeline_ms"] = pipeline_ms
            shot_data["update"] = update
            self.shot_updates.append(shot_data)
            return True

        def log_iwr6843_capture(self, **capture_data):
            self.iwr6843_captures.append(capture_data)

        def log_rolling_buffer_capture(self, **capture_data):
            self.rolling_buffer_captures.append(capture_data)

        def log_camera_capture(self, **capture_data):
            self.camera_captures.append(capture_data)

    @staticmethod
    def _shot(second: int = 0) -> Shot:
        return Shot(
            ball_speed_mph=150.0 + second,
            club_speed_mph=100.0,
            timestamp=datetime(2026, 8, 26, 12, 0, second),
            impact_timestamp=100.0 + second,
            club=ClubType.DRIVER,
        )

    @staticmethod
    def _enrichment_queue():
        return server_module.queue.Queue(maxsize=server_module._SHOT_ENRICHMENT_QUEUE_CAPACITY)

    def _record_finalization(self, monkeypatch):
        emitted = []
        session_log = self.RecordingSessionLog()
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "camera_capture_runtime", None)
        monkeypatch.setattr(server_module, "ball_speed_correction_enabled", False)
        monkeypatch.setattr(server_module, "ballistics_enabled", False)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "sim_connectors", [])
        monkeypatch.setattr(server_module, "get_session_logger", lambda: session_log)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )
        return emitted, session_log

    @staticmethod
    def _final_update_payloads(emitted):
        return [
            payload
            for event, payload in emitted
            # "enrichment" marks a status notice (skipped/pending), not a result
            if event == "shot_update" and "enrichment" not in payload
        ]

    @classmethod
    def _assert_finalized_once(cls, emitted, session_log):
        updates = cls._final_update_payloads(emitted)
        assert len(updates) == 1
        assert updates[0]["shot"]["launch_angle_vertical_source"] is None
        assert updates[0]["shot"]["carry_spin_adjusted"] is None
        assert len(session_log.shots) == 1
        assert session_log.shots[0]["launch_angle_vertical_source"] is None
        assert session_log.shots[0]["carry_spin_adjusted"] is None

    @staticmethod
    def _assert_finalization_coordinator_empty():
        with server_module._shot_finalization_lock:
            assert not server_module._shot_finalization_order
            assert not server_module._shot_finalization_registered
            assert not server_module._shot_finalization_ready
            assert server_module._shot_finalization_running is False

    @staticmethod
    def _wait_for_finalization_coordinator_idle(timeout_s: float = 2.0):
        _wait_for_shot_finalization_idle(timeout_s)

    def _late_iwr_session(self, monkeypatch, enrich):
        """One fusion shot whose IWR result returns after the first-result timer."""
        emitted, session_log = self._record_finalization(monkeypatch)
        background_threads = []
        simulator_shots = []
        first_result_published = threading.Event()
        monitor_shots = []

        class Monitor:
            @staticmethod
            def get_session_stats():
                return summarize_shots(monitor_shots, mode="rolling-buffer")

        def record_emit(event, payload):
            emitted.append((event, payload))
            if event == "shot_update":
                first_result_published.set()

        def start_background_task(target, *args, **kwargs):
            thread = threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True)
            background_threads.append(thread)
            thread.start()
            return thread

        monkeypatch.setattr(server_module, "monitor", Monitor())
        monkeypatch.setattr(server_module, "shot_enrichment_queue", self._enrichment_queue())
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", object())
        monkeypatch.setattr(server_module, "_SHOT_ENRICHMENT_DEADLINE_S", 0.05)
        monkeypatch.setattr(server_module.socketio, "emit", record_emit)
        monkeypatch.setattr(server_module.socketio, "start_background_task", start_background_task)
        monkeypatch.setattr(server_module, "_enrich_shot_from_optional_hardware", enrich)
        monkeypatch.setattr(
            server_module,
            "_forward_shot_to_simulators",
            lambda shot: simulator_shots.append(shot.to_dict()),
        )

        shot = self._shot()
        monitor_shots.append(shot)
        return SimpleNamespace(
            shot=shot,
            emitted=emitted,
            session_log=session_log,
            simulator_shots=simulator_shots,
            first_result_published=first_result_published,
            background_threads=background_threads,
        )

    @staticmethod
    def _assert_strict_finite_or_null_stats(payload):
        json.dumps(payload, allow_nan=False)
        for key, value in payload["stats"].items():
            assert value is None or not isinstance(value, float) or math.isfinite(value), key

    def _spin_axis_shot(self, *, horizontal_confidence):
        """A shot with launch, club path and attack resolved, isolating the spin-axis gate."""
        return Shot(
            ball_speed_mph=150.0,
            club_speed_mph=100.0,
            timestamp=datetime.now(),
            impact_timestamp=1234.5,
            club=ClubType.DRIVER,
            launch_angle_horizontal=3.2,
            launch_angle_horizontal_source="radar",
            launch_angle_horizontal_confidence=horizontal_confidence,
            launch_angle_vertical=14.0,
            launch_angle_vertical_source="radar",
            inclinometer={"applied_to": ["camera", "iwr6843"]},
            club_path_deg=-1.5,
            club_angle_deg=2.0,
        )

    def _run_with_no_radar_hardware(self, monkeypatch, shot):
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)
        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()


class TestOnShotDetected(OnShotDetectedHelpers):
    def test_enrichment_queue_has_hard_capacity(self):
        assert server_module._SHOT_ENRICHMENT_QUEUE_CAPACITY > 0
        assert (
            server_module.shot_enrichment_queue.maxsize
            == server_module._SHOT_ENRICHMENT_QUEUE_CAPACITY
        )

    def test_emits_ops_metrics_before_iwr6843_dump_finishes(self, monkeypatch):
        """The seven-second TI UART dump must not hold the first UI update."""
        dump_started = threading.Event()
        release_dump = threading.Event()
        emitted = []
        background_threads = []

        class BlockingRuntime:
            @staticmethod
            def process_shot(**_kwargs):
                dump_started.set()
                assert release_dump.wait(5.0)
                return SimpleNamespace(capture=None, measurement=None, club_path=None)

        def start_background_task(target, *args, **kwargs):
            thread = threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True)
            background_threads.append(thread)
            thread.start()
            return thread

        monkeypatch.setattr(server_module, "iwr6843_runtime", BlockingRuntime())
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "camera_capture_runtime", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "start_background_task", start_background_task)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )

        shot = self._shot()
        callback = threading.Thread(target=on_shot_detected, args=(shot,), daemon=True)
        callback.start()
        assert dump_started.wait(2.0)
        try:
            callback.join(timeout=1.0)
            assert not callback.is_alive()
            assert emitted[0][0] == "shot"
            assert emitted[0][1]["shot"]["ball_speed_mph"] == 150.0
            assert emitted[0][1]["pending"] == {"iwr6843": True}
            assert all(event != "shot_update" for event, _payload in emitted)
        finally:
            release_dump.set()
            callback.join(timeout=2.0)
            for thread in background_threads:
                thread.join(timeout=2.0)

        self._wait_for_finalization_coordinator_idle()

        assert [event for event, _payload in emitted].count("shot") == 1
        updates = [payload for event, payload in emitted if event == "shot_update"]
        assert len(updates) == 1
        assert updates[0]["shot"]["timestamp"] == shot.timestamp.isoformat()

    def test_camera_prefetch_overlaps_iwr_and_reuses_one_archive(self, monkeypatch):
        """Camera association and one archive load overlap the long TI transfer."""
        camera_loaded = threading.Event()
        load_calls = []
        fused_archives = []
        archive = {"frames": np.zeros((1, 2, 2), dtype=np.uint8)}
        capture = SimpleNamespace(
            trigger_timestamp=100.0,
            path=Path("camera-001"),
            metadata={},
            error=None,
            valid=True,
            sequence=1,
        )

        class CameraRuntime:
            camera_analysis_eligible = True

            @staticmethod
            def capture_for_shot(impact_timestamp, timeout_s):
                assert impact_timestamp == 100.0
                assert timeout_s == 2.0
                return capture

        def load_camera(selected):
            load_calls.append(selected)
            camera_loaded.set()
            return archive

        def process_iwr(_shot):
            assert camera_loaded.wait(1.0), "camera work did not overlap IWR processing"
            return 7500.0

        monkeypatch.setattr(server_module, "camera_capture_runtime", CameraRuntime())
        monkeypatch.setattr(server_module, "_load_camera_capture_archive", load_camera)
        monkeypatch.setattr(server_module, "_process_iwr6843_angle", process_iwr)
        monkeypatch.setattr(server_module, "_snapshot_inclinometer_for_shot", lambda _shot: None)
        monkeypatch.setattr(server_module, "_attach_camera_replay", lambda *_args: None)
        monkeypatch.setattr(
            server_module,
            "_fuse_camera_measurements",
            lambda _shot, selected, prefetched: fused_archives.append((selected, prefetched)),
        )
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)

        result = server_module._enrich_shot_from_optional_hardware(self._shot())

        assert load_calls == [capture]
        assert fused_archives == [(capture, archive)]
        assert result.iwr6843_ms == 7500.0
        assert result.camera_archive_load_ms is not None
        assert result.camera_analysis_ms is not None
        assert result.enrichment_ms is not None
        assert result.clock_domain == "host_monotonic"

    def test_camera_prefetch_failure_does_not_discard_iwr_result(self, monkeypatch):
        """A camera association failure remains isolated from radar enrichment."""
        fused = []

        class FailingCameraRuntime:
            @staticmethod
            def capture_for_shot(_impact_timestamp, timeout_s):
                assert timeout_s == 2.0
                raise OSError("camera save failed")

        def process_iwr(shot):
            shot.launch_angle_vertical = 18.5
            shot.launch_angle_vertical_source = "radar"
            return 25.0

        monkeypatch.setattr(server_module, "camera_capture_runtime", FailingCameraRuntime())
        monkeypatch.setattr(server_module, "_process_iwr6843_angle", process_iwr)
        monkeypatch.setattr(server_module, "_snapshot_inclinometer_for_shot", lambda _shot: None)
        monkeypatch.setattr(server_module, "_attach_camera_replay", lambda *_args: None)
        monkeypatch.setattr(
            server_module,
            "_fuse_camera_measurements",
            lambda _shot, capture, archive: fused.append((capture, archive)),
        )
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module, "log_session_error", lambda *_args, **_kwargs: None)
        shot = self._shot()

        result = server_module._enrich_shot_from_optional_hardware(shot)

        assert shot.launch_angle_vertical == 18.5
        assert shot.launch_angle_vertical_source == "radar"
        assert result.iwr6843_ms == 25.0
        assert result.camera_capture_ms is None
        assert fused == [(None, None)]
        assert not any(
            thread.name.startswith("camera-prefetch") and thread.is_alive()
            for thread in threading.enumerate()
        )

    def test_prefetch_completion_order_does_not_change_fused_output(self, monkeypatch):
        """Concurrency changes latency, not the deterministic fusion inputs."""
        camera_delay_s = [0.0]
        archive = {"selected": 4.0}
        capture = SimpleNamespace(
            trigger_timestamp=100.0,
            path=Path("camera-001"),
            metadata={},
            error=None,
            valid=True,
            sequence=1,
        )

        class CameraRuntime:
            @staticmethod
            def capture_for_shot(_impact_timestamp, timeout_s):
                assert timeout_s == 2.0
                if camera_delay_s[0]:
                    threading.Event().wait(camera_delay_s[0])
                return capture

        def process_iwr(shot):
            shot.launch_angle_vertical = 16.0
            shot.launch_angle_vertical_source = "radar"
            return 10.0

        def fuse(shot, _capture, prefetched):
            shot.launch_angle_horizontal = prefetched["selected"]
            shot.launch_angle_horizontal_source = "camera_assisted_experimental"

        monkeypatch.setattr(server_module, "camera_capture_runtime", CameraRuntime())
        monkeypatch.setattr(server_module, "_load_camera_capture_archive", lambda _capture: archive)
        monkeypatch.setattr(server_module, "_process_iwr6843_angle", process_iwr)
        monkeypatch.setattr(server_module, "_snapshot_inclinometer_for_shot", lambda _shot: None)
        monkeypatch.setattr(server_module, "_attach_camera_replay", lambda *_args: None)
        monkeypatch.setattr(server_module, "_fuse_camera_measurements", fuse)
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)

        fast_camera_shot = self._shot()
        server_module._enrich_shot_from_optional_hardware(fast_camera_shot)
        camera_delay_s[0] = 0.03
        slow_camera_shot = self._shot()
        server_module._enrich_shot_from_optional_hardware(slow_camera_shot)

        assert slow_camera_shot.to_dict() == fast_camera_shot.to_dict()

    def test_deferred_shots_are_fifo_on_one_worker(self, monkeypatch):
        processed = []
        worker_targets = []
        worker_token = object()
        enrichment_queue = self._enrichment_queue()
        monkeypatch.setattr(server_module, "shot_enrichment_queue", enrichment_queue)
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(
            server_module,
            "_finish_shot_detected",
            lambda shot, **_kwargs: processed.append(shot.timestamp),
        )

        def capture_worker(target, *_args, **_kwargs):
            worker_targets.append(target)
            return worker_token

        monkeypatch.setattr(server_module.socketio, "start_background_task", capture_worker)
        shots = [self._shot(1), self._shot(2)]

        for shot in shots:
            server_module._defer_shot_enrichment(
                shot,
                emit_event="shot_update",
                initial_ui_ms=10.0,
            )

        assert worker_targets == [server_module._drain_shot_enrichment_queue]
        assert server_module.shot_enrichment_task is worker_token

        worker_targets[0]()

        assert processed == [shot.timestamp for shot in shots]
        assert enrichment_queue.empty()
        assert server_module.shot_enrichment_task is None

    def test_successful_worker_finalizes_and_persists_once(self, monkeypatch):
        emitted, session_log = self._record_finalization(monkeypatch)
        worker_targets = []
        enrichment_calls = []
        enrichment_queue = self._enrichment_queue()
        monkeypatch.setattr(server_module, "shot_enrichment_queue", enrichment_queue)
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", object())
        monkeypatch.setattr(
            server_module.socketio,
            "start_background_task",
            lambda target, *_args, **_kwargs: worker_targets.append(target) or object(),
        )
        monkeypatch.setattr(
            server_module,
            "_enrich_shot_from_optional_hardware",
            lambda shot: (
                enrichment_calls.append(shot.timestamp)
                or server_module._ShotEnrichmentResult(camera_analysis_ms=123.45)
            ),
        )

        shot = self._shot()
        on_shot_detected(shot)
        worker_targets[0]()
        self._wait_for_finalization_coordinator_idle()

        assert enrichment_calls == [shot.timestamp]
        self._assert_finalized_once(emitted, session_log)
        assert session_log.shots[0]["pipeline_ms"]["camera_analysis"] == 123.5

    def test_a_fusion_unit_labels_smash_a_radial_ratio_from_first_emit_to_session_log(
        self, monkeypatch
    ):
        """Both speeds are OPS radial readings, so smash says so on every emit."""
        emitted, session_log = self._record_finalization(monkeypatch)
        worker_targets = []
        monkeypatch.setattr(server_module, "shot_enrichment_queue", self._enrichment_queue())
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", object())
        monkeypatch.setattr(
            server_module.socketio,
            "start_background_task",
            lambda target, *_args, **_kwargs: worker_targets.append(target) or object(),
        )
        monkeypatch.setattr(
            server_module,
            "_enrich_shot_from_optional_hardware",
            lambda _shot: server_module._ShotEnrichmentResult(),
        )

        on_shot_detected(self._shot())
        worker_targets[0]()
        self._wait_for_finalization_coordinator_idle()

        payloads = [payload["shot"] for _event, payload in emitted if "shot" in payload]
        assert [event for event, _payload in emitted][0] == "shot"
        assert payloads and session_log.shots
        for shot_data in payloads + session_log.shots:
            assert shot_data["smash_factor"] == pytest.approx(1.5)
            assert shot_data["smash_factor_status"] == "radial_ratio"

    def test_an_ops_only_unit_labels_smash_a_radial_ratio_too(self, monkeypatch):
        """No per-install split (owner decision 1): the OPS-only smash is radial as well."""
        emitted, session_log = self._record_finalization(monkeypatch)
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)

        on_shot_detected(self._shot())
        self._wait_for_finalization_coordinator_idle()

        payloads = [payload["shot"] for _event, payload in emitted if "shot" in payload]
        assert payloads and session_log.shots
        for shot_data in payloads + session_log.shots:
            assert shot_data["smash_factor"] == pytest.approx(1.5)
            assert shot_data["smash_factor_status"] == "radial_ratio"

    def test_camera_only_enrichment_uses_provisional_then_final_events(self, monkeypatch):
        emitted = []
        worker_targets = []
        enrichment_queue = self._enrichment_queue()
        monkeypatch.setattr(server_module, "shot_enrichment_queue", enrichment_queue)
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        monkeypatch.setattr(server_module, "camera_capture_runtime", object())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload: emitted.append((event, payload)),
        )

        def capture_worker(target, *_args, **_kwargs):
            worker_targets.append(target)
            return object()

        monkeypatch.setattr(server_module.socketio, "start_background_task", capture_worker)
        monkeypatch.setattr(
            server_module,
            "_enrich_shot_from_optional_hardware",
            lambda _shot: server_module._ShotEnrichmentResult(),
        )

        on_shot_detected(self._shot())
        worker_targets[0]()
        self._wait_for_finalization_coordinator_idle()

        assert [event for event, _payload in emitted] == ["shot", "shot_update"]
        assert emitted[0][1]["pending"] == {"camera": True}

    def test_worker_start_failure_keeps_ops_result_usable(self, monkeypatch):
        emitted, session_log = self._record_finalization(monkeypatch)
        enrichment_queue = self._enrichment_queue()
        monkeypatch.setattr(server_module, "shot_enrichment_queue", enrichment_queue)
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        monkeypatch.setattr(server_module, "camera_capture_runtime", object())
        monkeypatch.setattr(
            server_module.socketio,
            "start_background_task",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("no worker")),
        )

        on_shot_detected(self._shot())
        self._wait_for_finalization_coordinator_idle()

        assert [event for event, _payload in emitted] == [
            "shot",
            "shot_update",
            "shot_update",
        ]
        assert emitted[1][1]["pending"] == {}
        assert emitted[1][1]["enrichment"] == {
            "status": "skipped",
            "reason": "worker_unavailable",
            "hardware": ["camera"],
        }
        self._assert_finalized_once(emitted, session_log)
        assert enrichment_queue.empty()

    def test_worker_enrichment_failure_keeps_ops_result_usable(self, monkeypatch):
        emitted, session_log = self._record_finalization(monkeypatch)
        worker_targets = []
        enrichment_calls = []
        enrichment_queue = self._enrichment_queue()
        monkeypatch.setattr(server_module, "shot_enrichment_queue", enrichment_queue)
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", object())
        monkeypatch.setattr(
            server_module.socketio,
            "start_background_task",
            lambda target, *_args, **_kwargs: worker_targets.append(target) or object(),
        )
        monkeypatch.setattr(
            server_module,
            "_enrich_shot_from_optional_hardware",
            lambda shot: (
                enrichment_calls.append(shot.timestamp)
                or (_ for _ in ()).throw(RuntimeError("hardware failed"))
            ),
        )

        shot = self._shot()
        on_shot_detected(shot)
        worker_targets[0]()
        self._wait_for_finalization_coordinator_idle()

        assert enrichment_calls == [shot.timestamp]
        assert [event for event, _payload in emitted] == ["shot", "shot_update"]
        self._assert_finalized_once(emitted, session_log)

    def test_ordered_finalizer_failure_does_not_strand_later_shot(self, monkeypatch):
        attempts = []
        logged_errors = []
        shots = [self._shot(0), self._shot(1)]
        for shot_number, shot in enumerate(shots, start=1):
            shot.shot_number = shot_number
            server_module._register_shot_for_finalization(shot)

        def finalize(shot, **_kwargs):
            attempts.append(shot.shot_number)
            if shot.shot_number == 1:
                raise RuntimeError("final publish failed")

        monkeypatch.setattr(server_module, "_finalize_shot_detected", finalize)
        monkeypatch.setattr(
            server_module,
            "log_session_error",
            lambda *args, **kwargs: logged_errors.append((args, kwargs)),
        )

        server_module._queue_shot_finalization(
            shots[1],
            emit_event="shot_update",
            initial_ui_ms=10.0,
        )
        assert attempts == []

        server_module._queue_shot_finalization(
            shots[0],
            emit_event="shot_update",
            initial_ui_ms=10.0,
        )
        self._wait_for_finalization_coordinator_idle()

        assert attempts == [1, 2]
        assert len(logged_errors) == 1
        self._assert_finalization_coordinator_empty()

    def test_queue_overflow_preserves_shot_order_and_hardware_identity(self, monkeypatch):
        emitted, session_log = self._record_finalization(monkeypatch)
        dump_started = threading.Event()
        release_dump = threading.Event()
        all_initial_shots_emitted = threading.Event()
        background_threads = []
        simulator_shots = []
        enrichment_queue = self._enrichment_queue()
        monkeypatch.setattr(server_module, "shot_enrichment_queue", enrichment_queue)
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "_shot_sequence_number", 0, raising=False)

        class BlockingIWRRuntime:
            @staticmethod
            def process_shot(**kwargs):
                if kwargs["impact_timestamp"] == 100.0:
                    dump_started.set()
                    assert release_dump.wait(5.0)
                return SimpleNamespace(capture=None, measurement=None, club_path=None)

        class CameraRuntime:
            camera_analysis_eligible = False

            @staticmethod
            def capture_for_shot(impact_timestamp, timeout_s):
                del timeout_s
                return SimpleNamespace(
                    trigger_timestamp=impact_timestamp,
                    path=None,
                    metadata={},
                    error="test capture",
                    valid=False,
                    sequence=int(impact_timestamp),
                )

        def start_background_task(target, *args, **kwargs):
            thread = threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True)
            background_threads.append(thread)
            thread.start()
            return thread

        monkeypatch.setattr(server_module, "iwr6843_runtime", BlockingIWRRuntime())
        monkeypatch.setattr(server_module, "camera_capture_runtime", CameraRuntime())
        monkeypatch.setattr(server_module.socketio, "start_background_task", start_background_task)

        def record_emit(event, payload):
            emitted.append((event, payload))
            if event == "shot" and sum(name == "shot" for name, _payload in emitted) == 4:
                all_initial_shots_emitted.set()

        monkeypatch.setattr(server_module.socketio, "emit", record_emit)
        monkeypatch.setattr(
            server_module,
            "_forward_shot_to_simulators",
            lambda shot: simulator_shots.append((shot.shot_number, shot.impact_timestamp)),
        )

        shots = [self._shot(second) for second in range(4)]
        for shot_number, shot in enumerate(shots, start=1):
            shot.shot_number = shot_number
            session_log.log_rolling_buffer_capture(
                shot_number=shot_number,
                shot_timestamp=shot.impact_timestamp,
            )
        on_shot_detected(shots[0])
        assert dump_started.wait(2.0)

        on_shot_detected(shots[1])
        on_shot_detected(shots[2])
        assert enrichment_queue.full()

        overflow_callback = threading.Thread(
            target=on_shot_detected,
            args=(shots[3],),
            daemon=True,
        )
        overflow_callback.start()
        assert all_initial_shots_emitted.wait(2.0)
        try:
            overflow_callback.join(timeout=1.0)
            assert not overflow_callback.is_alive(), (
                "OPS callback must not wait for optional hardware"
            )
            assert not session_log.shots
        finally:
            release_dump.set()

        assert session_log.all_shots_logged.wait(5.0)
        overflow_callback.join(timeout=2.0)
        for thread in background_threads:
            thread.join(timeout=2.0)
        assert not overflow_callback.is_alive()
        assert all(not thread.is_alive() for thread in background_threads)

        # shot 4 overflows the queue: it is deferred, not skipped
        expected = [(index, shot.impact_timestamp) for index, shot in enumerate(shots, start=1)]
        initial_shots = [payload["shot"] for event, payload in emitted if event == "shot"]
        status_notices = [
            payload
            for event, payload in emitted
            if event == "shot_update" and "enrichment" in payload
        ]
        final_shots = [payload["shot"] for payload in self._final_update_payloads(emitted)]
        assert [(row["shot_number"], row["impact_timestamp"]) for row in initial_shots] == expected
        assert len(status_notices) == 1
        assert status_notices[0]["shot"]["shot_number"] == 4
        assert status_notices[0]["pending"] == {"iwr6843": True, "camera": True}
        assert status_notices[0]["enrichment"] == {
            "status": "pending",
            "reason": "queue_full",
            "hardware": ["iwr6843", "camera"],
        }
        assert [
            (row["shot_number"], row["impact_timestamp"]) for row in session_log.shots
        ] == expected
        assert [
            (row["shot_number"], row["shot_timestamp"])
            for row in session_log.rolling_buffer_captures
        ] == expected
        assert [
            (row["shot_number"], row["shot_timestamp"]) for row in session_log.iwr6843_captures
        ] == expected
        assert [
            (row["shot_number"], row["shot_timestamp"]) for row in session_log.camera_captures
        ] == expected
        first_seen = list(dict.fromkeys(row["shot_number"] for row in final_shots))
        assert first_seen == [1, 2, 3, 4]
        assert [row["shot_number"] for row in final_shots].count(4) in (1, 2)
        assert len(session_log.shot_updates) <= 1
        assert simulator_shots == expected
        self._assert_finalization_coordinator_empty()
        assert not server_module._shot_awaiting_late_enrichment
        assert not server_module._deferred_shot_enrichment

    def test_deferred_enrichment_keeps_impact_order_behind_the_backlog(self, monkeypatch):
        processed = []
        worker_targets = []
        monkeypatch.setattr(server_module, "shot_enrichment_queue", self._enrichment_queue())
        monkeypatch.setattr(server_module, "_deferred_shot_enrichment", deque())
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(
            server_module,
            "_finish_shot_detected",
            lambda shot, **_kwargs: processed.append(shot.impact_timestamp),
        )
        monkeypatch.setattr(
            server_module.socketio,
            "start_background_task",
            lambda target, *_args, **_kwargs: worker_targets.append(target) or object(),
        )
        shots = [self._shot(second) for second in range(5)]

        def defer(shot):
            return server_module._defer_shot_enrichment(
                shot, emit_event="shot_update", initial_ui_ms=None
            )

        assert [defer(shot) for shot in shots[:3]] == [True, True, False]
        # an older shot is still deferred, so the newer one waits behind it
        server_module.shot_enrichment_queue.get_nowait()
        server_module.shot_enrichment_queue.task_done()
        processed.append(shots[0].impact_timestamp)
        assert defer(shots[3]) is False
        assert defer(shots[4]) is False

        worker_targets[0]()

        assert processed == [shot.impact_timestamp for shot in shots]
        assert not server_module._deferred_shot_enrichment
        assert server_module.shot_enrichment_task is None

    def test_deferred_backlog_bound_abandons_enrichment_loudly(self, monkeypatch):
        emitted, session_log = self._record_finalization(monkeypatch)
        logged_errors = []
        lifecycle = []
        session_log.active_session_uuid = "session-one"
        session_log.log_shot_pinned = lambda _uuid, shot, pipeline_ms=None: session_log.log_shot(
            shot, pipeline_ms
        )
        session_log.log_shot_enrichment = lambda _uuid, row: lifecycle.append(row) or True
        monkeypatch.setattr(server_module, "shot_enrichment_queue", self._enrichment_queue())
        monkeypatch.setattr(server_module, "_deferred_shot_enrichment", deque())
        monkeypatch.setattr(server_module, "_DEFERRED_ENRICHMENT_CAPACITY", 1)
        monkeypatch.setattr(server_module, "_SHOT_ENRICHMENT_DEADLINE_S", 0.05)
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", object())
        monkeypatch.setattr(
            server_module.socketio, "start_background_task", lambda *_a, **_k: object()
        )
        monkeypatch.setattr(
            server_module,
            "log_session_error",
            lambda message, **kwargs: logged_errors.append((message, kwargs)),
        )

        for second in range(4):  # 2 queued, 1 deferred, 1 over the hard bound
            on_shot_detected(self._shot(second))
        self._wait_for_finalization_coordinator_idle()

        assert [message for message, _kwargs in logged_errors] == ["Shot enrichment abandoned"]
        assert logged_errors[0][1]["context"]["shot_number"] == 4
        assert logged_errors[0][1]["context"]["reason"] == "enrichment_backlog_full"
        notices = [p for e, p in emitted if e == "shot_update" and "enrichment" in p]
        assert [(p["shot"]["shot_number"], p["enrichment"]["status"]) for p in notices] == [
            (3, "pending"),
            (4, "skipped"),
        ]
        assert notices[1]["enrichment"]["reason"] == "enrichment_backlog_full"
        abandoned = [row for row in lifecycle if row["state"] == "enrichment_abandoned"]
        assert [(row["shot_number"], row["reason"]) for row in abandoned] == [
            (4, "enrichment_backlog_full")
        ]
        assert [row["shot_number"] for row in session_log.shots] == [1, 2, 3, 4]
        server_module._reset_shot_sequence()

    def test_capacity_eviction_never_finalizes_on_ops_callback(self, monkeypatch):
        enrichment_queue = self._enrichment_queue()
        finalization_started = threading.Event()
        finalization_finished = threading.Event()
        release_finalization = threading.Event()
        worker_token = object()

        monkeypatch.setattr(server_module, "shot_enrichment_queue", enrichment_queue)
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", object())
        monkeypatch.setattr(server_module, "camera_capture_runtime", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module, "_SHOT_ENRICHMENT_DEADLINE_S", 30.0)
        monkeypatch.setattr(
            server_module.socketio,
            "start_background_task",
            lambda *_args, **_kwargs: worker_token,
        )

        def block_finalization(*_args, **_kwargs):
            finalization_started.set()
            try:
                assert release_finalization.wait(5.0)
            finally:
                finalization_finished.set()

        monkeypatch.setattr(server_module, "_finalize_shot_detected", block_finalization)

        for second in range(server_module._SHOT_FINALIZATION_CAPACITY):
            on_shot_detected(self._shot(second))

        fifth_callback = threading.Thread(
            target=on_shot_detected,
            args=(self._shot(server_module._SHOT_FINALIZATION_CAPACITY),),
            daemon=True,
        )
        fifth_callback.start()
        assert finalization_started.wait(2.0)
        try:
            fifth_callback.join(timeout=1.0)
            assert not fifth_callback.is_alive(), (
                "capacity eviction must not run finalization on the OPS callback"
            )
        finally:
            release_finalization.set()
            fifth_callback.join(timeout=2.0)
            assert finalization_finished.wait(2.0)
            server_module._reset_shot_sequence()

    def test_stuck_head_deadline_bounds_coordinator_and_finalizes_ops_in_order(self, monkeypatch):
        emitted, session_log = self._record_finalization(monkeypatch)
        dump_started = threading.Event()
        release_dump = threading.Event()
        first_shot_logged = threading.Event()
        all_shots_logged = threading.Event()
        background_threads = []
        simulator_shots = []
        coordinator_sizes = []
        enrichment_queue = self._enrichment_queue()
        shot_count = 20
        shots = [self._shot(second) for second in range(shot_count)]

        monkeypatch.setattr(server_module, "shot_enrichment_queue", enrichment_queue)
        monkeypatch.setattr(server_module, "shot_enrichment_task", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", object())
        monkeypatch.setattr(server_module, "_SHOT_ENRICHMENT_DEADLINE_S", 0.05, raising=False)
        monkeypatch.setattr(server_module, "_SHOT_FINALIZATION_CAPACITY", 4, raising=False)

        original_log_shot = session_log.log_shot

        def log_shot(shot, pipeline_ms=None):
            original_log_shot(shot, pipeline_ms)
            if len(session_log.shots) == 1:
                first_shot_logged.set()
            if len(session_log.shots) == shot_count:
                all_shots_logged.set()

        session_log.log_shot = log_shot

        def block_first_enrichment(shot):
            if shot.shot_number == 1:
                dump_started.set()
                assert release_dump.wait(5.0)
            shot.launch_angle_vertical = 42.0
            shot.launch_angle_vertical_source = "iwr6843"
            return server_module._ShotEnrichmentResult()

        def start_background_task(target, *args, **kwargs):
            thread = threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True)
            background_threads.append(thread)
            thread.start()
            return thread

        monkeypatch.setattr(
            server_module,
            "_enrich_shot_from_optional_hardware",
            block_first_enrichment,
        )
        monkeypatch.setattr(server_module.socketio, "start_background_task", start_background_task)
        monkeypatch.setattr(
            server_module,
            "_forward_shot_to_simulators",
            lambda shot: simulator_shots.append(shot.shot_number),
        )

        on_shot_detected(shots[0])
        assert dump_started.wait(2.0)
        assert first_shot_logged.wait(2.0)
        assert not release_dump.is_set(), "deadline must not wait for hardware to return"

        def submit_remaining_shots():
            for shot in shots[1:]:
                on_shot_detected(shot)
                with server_module._shot_finalization_condition:
                    bounded = server_module._shot_finalization_condition.wait_for(
                        lambda: len(server_module._shot_finalization_order) <= 4,
                        timeout=1.0,
                    )
                    assert bounded
                    coordinator_sizes.append(
                        (
                            len(server_module._shot_finalization_order),
                            len(server_module._shot_finalization_registered),
                            len(server_module._shot_finalization_ready),
                        )
                    )

        callbacks = threading.Thread(target=submit_remaining_shots, daemon=True)
        callbacks.start()
        try:
            callbacks.join(timeout=5.0)
            assert not callbacks.is_alive(), "OPS callbacks must not wait for stuck hardware"
            assert max(size[0] for size in coordinator_sizes) <= 4
            assert max(size[1] for size in coordinator_sizes) <= 4
            assert max(size[2] for size in coordinator_sizes) <= 4
            assert all_shots_logged.wait(2.0)
            assert not release_dump.is_set(), "overflow must not wait for hardware to return"
        finally:
            release_dump.set()

        callbacks.join(timeout=2.0)
        for thread in background_threads:
            thread.join(timeout=2.0)

        # late results update the same shot: shots 1-11 gain their launch angle,
        # the rest were abandoned at the backlog bound
        final_payloads = self._final_update_payloads(emitted)
        first_results = final_payloads[:shot_count]
        late_updates = final_payloads[shot_count:]
        assert [p["shot"]["shot_number"] for p in first_results] == list(range(1, shot_count + 1))
        assert [row["shot_number"] for row in session_log.shots] == list(range(1, shot_count + 1))
        assert all(p["shot"]["launch_angle_vertical_source"] is None for p in first_results)
        assert all(p["shot"]["carry_spin_adjusted"] is None for p in first_results)
        enriched = server_module._SHOT_AWAITING_LATE_CAPACITY  # active + queued + deferred
        enriched_numbers = list(range(1, enriched + 1))
        assert [p["shot"]["shot_number"] for p in late_updates] == enriched_numbers
        assert all(p["shot"]["launch_angle_vertical"] == 42.0 for p in late_updates)
        assert [shot.launch_angle_vertical_source for shot in shots[:enriched]] == [
            "iwr6843"
        ] * enriched
        assert all(shot.launch_angle_vertical_source is None for shot in shots[enriched:])
        assert [row["shot_number"] for row in session_log.shot_updates] == enriched_numbers
        assert session_log.stats["shots_detected"] == shot_count
        assert simulator_shots == list(range(1, shot_count + 1))
        self._assert_finalization_coordinator_empty()
        assert not server_module._shot_awaiting_late_enrichment

    def test_late_iwr_result_updates_same_shot_once_without_resending_sims(self, monkeypatch):
        release_dump = threading.Event()

        def late_iwr(shot):
            assert release_dump.wait(5.0)
            shot.launch_angle_vertical = 14.0
            shot.launch_angle_vertical_confidence = 0.9
            shot.launch_angle_vertical_source = "radar"
            return server_module._ShotEnrichmentResult(iwr6843_ms=21000.0)

        run = self._late_iwr_session(monkeypatch, late_iwr)
        on_shot_detected(run.shot)
        assert run.first_result_published.wait(2.0), "the timer must publish OPS-only first"
        release_dump.set()
        for thread in run.background_threads:
            thread.join(timeout=2.0)

        assert [event for event, _payload in run.emitted] == ["shot", "shot_update", "shot_update"]
        initial, first_result, late = (payload for _event, payload in run.emitted)
        assert first_result["shot"]["launch_angle_vertical"] is None
        assert late["shot"]["launch_angle_vertical"] == 14.0
        assert late["shot"]["launch_angle_vertical_source"] == "radar"
        for key in ("shot_number", "timestamp"):
            assert late["shot"][key] == first_result["shot"][key] == initial["shot"][key]
        assert late["stats"]["shot_count"] == 1, "the update must not add a shot to the stats"
        assert run.shot.launch_angle_vertical == 14.0, "the retained shot carries the update"

        assert len(run.session_log.shots) == 1
        assert run.session_log.stats["shots_detected"] == 1
        assert len(run.session_log.shot_updates) == 1
        update = run.session_log.shot_updates[0]
        assert update["shot_number"] == 1
        assert update["launch_angle_vertical"] == 14.0
        assert update["pipeline_ms"]["iwr6843"] == 21000.0
        assert update["update"]["first_result_reason"] == "enrichment_deadline"
        assert update["update"]["simulators"] == "not_resent"
        assert update["update"]["late_by_ms"] >= 0.0

        assert len(run.simulator_shots) == 1, "simulators can't take an update"
        assert run.simulator_shots[0]["launch_angle_vertical"] is None
        self._assert_finalization_coordinator_empty()
        assert not server_module._shot_awaiting_late_enrichment

    def test_phones_get_a_late_result_as_an_update_to_the_same_shot(self, monkeypatch):
        """An OPS-only first result is provisional on phones; the late IWR result
        finishes the same shot (same event_id)."""
        from openflight.ble.protocol import stable_shot_event_id

        phone_shots = []

        class Phone:
            def publish_shot(self, shot_data, *, final, enrichment=None):
                phone_shots.append((dict(shot_data), final, enrichment))

        release_dump = threading.Event()

        def late_iwr(shot):
            assert release_dump.wait(5.0)
            shot.launch_angle_vertical = 14.0
            shot.launch_angle_vertical_confidence = 0.9
            shot.launch_angle_vertical_source = "radar"
            return server_module._ShotEnrichmentResult(iwr6843_ms=21000.0)

        run = self._late_iwr_session(monkeypatch, late_iwr)
        monkeypatch.setattr(server_module, "ble_publisher", Phone())
        on_shot_detected(run.shot)
        assert run.first_result_published.wait(2.0), "the timer must publish OPS-only first"
        release_dump.set()
        for thread in run.background_threads:
            thread.join(timeout=2.0)

        assert [(final, enrichment) for _data, final, enrichment in phone_shots] == [
            (False, {"status": "pending"}),  # the initial OPS shot
            (False, {"status": "pending"}),  # OPS-only first result: the IWR is still working
            (True, {"status": "complete"}),  # the late IWR result finishes the same shot
        ]
        assert len({stable_shot_event_id(data) for data, _final, _enr in phone_shots}) == 1
        assert phone_shots[1][0]["launch_angle_vertical"] is None
        assert phone_shots[2][0]["launch_angle_vertical"] == 14.0
        self._assert_finalization_coordinator_empty()

    def test_a_shot_with_non_finite_metrics_is_still_emitted_and_logged(self, monkeypatch):
        """Nothing is dropped. NaN launch and inf spin go out as null."""
        emitted, session_log = self._record_finalization(monkeypatch)
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        shot = self._shot()
        shot.launch_angle_vertical = math.nan
        shot.launch_angle_vertical_source = "radar"
        shot.spin_rpm = math.inf
        on_shot_detected(shot)
        _wait_for_shot_finalization_idle()

        assert [event for event, _payload in emitted] == ["shot"]
        payload = emitted[0][1]
        json.dumps(payload, allow_nan=False)
        assert payload["shot"]["ball_speed_mph"] == 150.0
        # a NaN launch is a missing one: not measured, nothing filled in (decision 1)
        assert payload["shot"]["launch_angle_vertical"] is None
        assert payload["shot"]["launch_angle_vertical_source"] is None
        assert payload["shot"]["spin_rpm"] is None
        assert payload["shot"]["metrics_not_measured"] == [
            {"id": "launch_angle_vertical", "reason": "non_finite_value:nan"},
            {"id": "spin_rpm", "reason": "non_finite_value:inf"},
        ]
        assert len(session_log.shots) == 1

    def test_a_nan_shot_in_the_history_never_poisons_later_stats(self, monkeypatch):
        """One NaN shot in the session, then every later emit is strict JSON."""
        emitted, _session_log = self._record_finalization(monkeypatch)
        history = []
        monkeypatch.setattr(
            server_module,
            "monitor",
            SimpleNamespace(
                get_session_stats=lambda: summarize_shots(history, mode="rolling-buffer"),
                get_shots=lambda: list(history),
            ),
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        broken = self._shot(0)
        broken.ball_speed_mph = math.nan
        broken.club_speed_mph = math.nan
        broken.spin_rpm = math.nan
        history.append(broken)
        on_shot_detected(broken)
        _wait_for_shot_finalization_idle()
        later = self._shot(1)
        history.append(later)
        on_shot_detected(later)
        _wait_for_shot_finalization_idle()
        server_module._emit_initial_ops_shot(later)

        assert len(emitted) >= 3
        for _event, payload in emitted:
            self._assert_strict_finite_or_null_stats(payload)
        assert emitted[-1][1]["stats"]["avg_ball_speed"] == later.ball_speed_mph
        session_state = server_module._session_state_payload()
        self._assert_strict_finite_or_null_stats(session_state)

    def test_non_finite_stats_from_any_monitor_are_nulled_before_emit(self, monkeypatch):
        """Stats are nulled before emitting, whatever made them."""
        emitted, _session_log = self._record_finalization(monkeypatch)
        monkeypatch.setattr(
            server_module,
            "monitor",
            SimpleNamespace(
                get_session_stats=lambda: {
                    "shot_count": 1,
                    "avg_ball_speed": math.nan,
                    "nested": {"x": math.inf},
                },
                get_shots=lambda: [],
            ),
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", object())
        assert server_module._emit_initial_ops_shot(self._shot()) is True
        stats = emitted[0][1]["stats"]
        self._assert_strict_finite_or_null_stats(emitted[0][1])
        assert stats == {"shot_count": 1, "avg_ball_speed": None, "nested": {"x": None}}
        assert server_module._session_state_payload()["stats"]["avg_ball_speed"] is None

    @pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf], ids=["nan", "inf", "-inf"])
    def test_a_non_finite_club_speed_gives_the_same_carry_as_a_missing_one(self, monkeypatch, bad):
        """No table carry on any install: a NaN club speed changes nothing (decision 1)."""
        self._record_finalization(monkeypatch)
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        broken = self._shot()
        broken.club_speed_mph = bad
        on_shot_detected(broken)
        _wait_for_shot_finalization_idle()
        missing = self._shot()
        missing.club_speed_mph = None
        on_shot_detected(missing)
        _wait_for_shot_finalization_idle()

        assert broken.carry_spin_adjusted is None and missing.carry_spin_adjusted is None
        assert broken.carry_status == missing.carry_status == "not_measured"

    def test_initial_ops_emit_of_a_non_finite_shot_still_happens(self, monkeypatch):
        emitted, _session_log = self._record_finalization(monkeypatch)
        monkeypatch.setattr(server_module, "iwr6843_runtime", object())
        shot = self._shot()
        shot.launch_angle_vertical = math.nan
        assert server_module._emit_initial_ops_shot(shot) is True
        assert [event for event, _payload in emitted] == ["shot"]
        json.dumps(emitted[0][1], allow_nan=False)

    def test_late_enrichment_failure_is_logged_and_ops_shot_stays(self, monkeypatch):
        release_dump = threading.Event()
        logged_errors = []

        def failing_iwr(_shot):
            assert release_dump.wait(5.0)
            raise RuntimeError("IWR dump failed")

        run = self._late_iwr_session(monkeypatch, failing_iwr)
        monkeypatch.setattr(
            server_module,
            "log_session_error",
            lambda message, **kwargs: logged_errors.append((message, kwargs)),
        )
        on_shot_detected(run.shot)
        assert run.first_result_published.wait(2.0)
        release_dump.set()
        for thread in run.background_threads:
            thread.join(timeout=2.0)

        assert [message for message, _kwargs in logged_errors] == [
            "Deferred shot enrichment failed"
        ]
        assert len(run.session_log.shots) == 1
        assert run.session_log.stats["shots_detected"] == 1
        updates = [payload["shot"] for event, payload in run.emitted if event == "shot_update"]
        assert all(row["ball_speed_mph"] == 150.0 for row in updates), "the OPS shot stays"
        assert all(row["shot_number"] == 1 for row in updates)
        assert [row["update"]["first_result_reason"] for row in run.session_log.shot_updates] == [
            "enrichment_deadline"
        ]
        assert run.session_log.shot_updates[0]["ball_speed_mph"] == 150.0
        assert len(run.simulator_shots) == 1
        assert not server_module._shot_awaiting_late_enrichment

    def test_kld7_uses_shot_impact_timestamp(self, monkeypatch):
        """K-LD7 selection should be anchored to the OPS243 impact timestamp."""
        calls = []

        class StubTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return []

            def get_angle_for_shot(
                self, shot_timestamp=None, ball_speed_mph=None, impact_timestamp=None, **kwargs
            ):
                calls.append(("ball", shot_timestamp))
                return KLD7Angle(vertical_deg=12.0, confidence=0.8, num_frames=2)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                calls.append(("club", shot_timestamp))
                return None

            def reset(self):
                calls.append(("reset", None))

        emitted = []
        monkeypatch.setattr(server_module, "kld7_vertical", StubTracker())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio, "emit", lambda *args, **kwargs: emitted.append((args, kwargs))
        )

        shot = Shot(
            ball_speed_mph=150.0,
            club_speed_mph=100.0,
            timestamp=datetime.now(),
            impact_timestamp=1234.5,
            club=ClubType.DRIVER,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert ("ball", 1234.5) in calls
        assert ("club", 1234.5) in calls
        assert emitted

    def test_implausible_kld7_angle_is_not_measured(self, monkeypatch):
        """A radar angle that conflicts with club+speed is refused; nothing stands in."""

        class StubTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return []

            def get_angle_for_shot(
                self, shot_timestamp=None, ball_speed_mph=None, impact_timestamp=None, **kwargs
            ):
                return KLD7Angle(vertical_deg=79.4, confidence=0.58, num_frames=1)

            def reset(self):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", StubTracker())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=100.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.angle_source is None
        assert shot.launch_angle_vertical is None
        assert shot.launch_angle_horizontal is None

    def test_low_valid_vertical_kld7_angle_beats_high_estimate(self, monkeypatch):
        """A low measured iron launch should not be replaced by a high fallback estimate."""

        class StubTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return []

            def get_angle_for_shot(
                self, shot_timestamp=None, ball_speed_mph=None, impact_timestamp=None, **kwargs
            ):
                return KLD7Angle(vertical_deg=10.7, confidence=0.89, num_frames=6)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", StubTracker())
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=52.94928729492188,
            club_speed_mph=40.32291878613282,
            timestamp=datetime.now(),
            club=ClubType.IRON_9,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.launch_angle_vertical == pytest.approx(10.7)
        assert shot.launch_angle_vertical_source == "radar"
        assert shot.launch_angle_confidence == pytest.approx(0.89)
        assert shot.angle_source == "radar"

    def test_lane_disagreement_vertical_radar_shown_as_marginal_confidence(self, monkeypatch):
        """Weak vertical radar candidates should not override the launch model."""

        class StubTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return []

            def get_angle_for_shot(
                self, shot_timestamp=None, ball_speed_mph=None, impact_timestamp=None, **kwargs
            ):
                return KLD7Angle(vertical_deg=10.7, confidence=0.72, num_frames=6)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", StubTracker())
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=52.94928729492188,
            club_speed_mph=40.32291878613282,
            timestamp=datetime.now(),
            club=ClubType.IRON_9,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        # Lane disagreement no longer silently replaces the measurement:
        # shown as radar with single-dot (marginal) confidence
        assert shot.launch_angle_vertical_source == "radar"
        assert shot.launch_angle_vertical == pytest.approx(10.7)
        assert shot.launch_angle_vertical_confidence < 0.4

    def test_low_confidence_vertical_kld7_angle_soft_accepts_when_estimator_aligned(
        self, monkeypatch
    ):
        """A marginal vertical radar candidate can win when it agrees with the shot model."""

        class StubTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return [{"timestamp": 1234.5, "has_radc": True}]

            def get_angle_for_shot(
                self,
                shot_timestamp=None,
                ball_speed_mph=None,
                impact_timestamp=None,
                **kwargs,
            ):
                return KLD7Angle(
                    vertical_deg=19.9,
                    confidence=0.69,
                    num_frames=10,
                    radc_selection={
                        "estimator": "geometry",
                        "selection_path": "geometry_primary",
                        "selected_frame_indices": [39, 40],
                        "selected_t_ms": [21.1, 56.3],
                        "selected_bin_errors": [19, 2],
                        "geom_fit_rmse_deg": 0.64,
                    },
                )

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        logged_buffers = []

        class StubSessionLogger:
            @property
            def stats(self):
                return {"shots_detected": 0}

            def log_kld7_buffer(self, **kwargs):
                logged_buffers.append(kwargs)

            def log_shot(self, **kwargs):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", StubTracker())
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: StubSessionLogger())
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=107.8,
            club_speed_mph=76.2,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.launch_angle_vertical == pytest.approx(19.9)
        assert shot.launch_angle_vertical_source == "radar"
        assert shot.launch_angle_confidence == pytest.approx(0.69)
        assert shot.angle_source == "radar"
        assert logged_buffers[0]["ball_angle"]["selection_reason"] == "soft_accept"
        assert logged_buffers[0]["ball_angle"]["radc_selection"] == {
            "estimator": "geometry",
            "selection_path": "geometry_primary",
            "selected_frame_indices": [39, 40],
            "selected_t_ms": [21.1, 56.3],
            "selected_bin_errors": [19, 2],
            "geom_fit_rmse_deg": 0.64,
        }

    def test_near_threshold_vertical_kld7_angle_displays_as_low_confidence_radar(self, monkeypatch):
        """A plausible near-threshold radar candidate should show instead of estimate."""

        class StubTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return [{"timestamp": 1234.5, "has_radc": True}]

            def get_angle_for_shot(
                self,
                shot_timestamp=None,
                ball_speed_mph=None,
                impact_timestamp=None,
                **kwargs,
            ):
                return KLD7Angle(
                    vertical_deg=19.9,
                    confidence=0.67,
                    num_frames=1,
                    radc_selection={
                        "estimator": "geometry_single_frame",
                        "selection_path": "geometry_single_frame",
                        "selected_frame_indices": [40],
                        "selected_t_ms": [79.4],
                        "selected_bin_errors": [5],
                    },
                )

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        logged_buffers = []
        logged_shots = []

        class StubSessionLogger:
            @property
            def stats(self):
                return {"shots_detected": 0}

            def log_kld7_buffer(self, **kwargs):
                logged_buffers.append(kwargs)

            def log_shot(self, **kwargs):
                logged_shots.append(kwargs)

        monkeypatch.setattr(server_module, "kld7_vertical", StubTracker())
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: StubSessionLogger())
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=100.9,
            club_speed_mph=67.7,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.launch_angle_vertical == pytest.approx(19.9)
        assert shot.launch_angle_vertical_source == "radar"
        assert shot.launch_angle_confidence == pytest.approx(0.67)
        assert shot.angle_source == "radar"
        assert logged_shots[0]["shot"].launch_angle_vertical == pytest.approx(19.9)
        assert logged_shots[0]["shot"].launch_angle_vertical_source == "radar"
        assert logged_shots[0]["shot"].angle_source == "radar"
        assert logged_buffers[0]["ball_angle"]["selection_reason"] == "low_confidence_accept"
        assert logged_buffers[0]["ball_angle"]["acceptance_path"] == "low_confidence"
        assert logged_buffers[0]["ball_angle"]["radc_selection"] == {
            "estimator": "geometry_single_frame",
            "selection_path": "geometry_single_frame",
            "selected_frame_indices": [40],
            "selected_t_ms": [79.4],
            "selected_bin_errors": [5],
        }

    def test_low_confidence_vertical_kld7_angle_rejects_estimator_outlier(self, monkeypatch):
        """Soft acceptance should not admit high-angle lane picks from the same session."""

        class StubTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return [{"timestamp": 1234.5, "has_radc": True}]

            def get_angle_for_shot(self, shot_timestamp=None, ball_speed_mph=None, **kwargs):
                return KLD7Angle(vertical_deg=27.8, confidence=0.75, num_frames=32)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        logged_buffers = []

        class StubSessionLogger:
            @property
            def stats(self):
                return {"shots_detected": 0}

            def log_kld7_buffer(self, **kwargs):
                logged_buffers.append(kwargs)

            def log_shot(self, **kwargs):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", StubTracker())
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: StubSessionLogger())
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=117.2,
            club_speed_mph=87.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
        )
        expected_launch, _ = estimate_launch_angle(
            shot.club,
            shot.ball_speed_mph,
            club_speed_mph=shot.club_speed_mph,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        # Marginal accept: shown as radar with single-dot confidence
        # instead of silently replaced by the club estimate
        assert shot.launch_angle_vertical_source == "radar"
        assert shot.launch_angle_vertical != pytest.approx(expected_launch)
        assert shot.launch_angle_vertical_confidence < 0.4
        assert (
            logged_buffers[0]["ball_angle"]["selection_reason"]
            == "marginal_accept:estimator_delta_too_large"
        )

    def test_a_refused_vertical_keeps_the_radar_horizontal(self, monkeypatch):
        """Vertical fallback should not erase a horizontal radar measurement."""

        class StubHorizontalTracker:
            orientation = "horizontal"

            def snapshot_buffer(self):
                return []

            def get_angle_for_shot(
                self, shot_timestamp=None, ball_speed_mph=None, impact_timestamp=None, **kwargs
            ):
                return KLD7Angle(horizontal_deg=1.5, confidence=0.68, num_frames=3)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", StubHorizontalTracker())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=100.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.launch_angle_vertical is None
        assert shot.launch_angle_vertical_source is None
        assert shot.launch_angle_horizontal == pytest.approx(1.5)
        assert shot.launch_angle_horizontal_source == "radar"

    def test_low_confidence_horizontal_radar_is_not_measured(self, monkeypatch):
        """Very low-confidence horizontal K-LD7 angles should not overwrite neutral fallback."""

        class StubHorizontalTracker:
            orientation = "horizontal"

            def snapshot_buffer(self):
                return []

            def get_angle_for_shot(
                self, shot_timestamp=None, ball_speed_mph=None, impact_timestamp=None, **kwargs
            ):
                return KLD7Angle(horizontal_deg=-8.1, confidence=0.31, num_frames=19)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", StubHorizontalTracker())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=95.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_9,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.launch_angle_horizontal is None
        assert shot.launch_angle_horizontal_source is None

    def test_low_confidence_horizontal_radar_soft_accepts_near_target_line(self, monkeypatch):
        """Marginal horizontal candidates can win when they stay near centerline."""

        class StubHorizontalTracker:
            orientation = "horizontal"

            def snapshot_buffer(self):
                return [{"timestamp": 1234.5, "has_radc": True}]

            def get_angle_for_shot(self, shot_timestamp=None, ball_speed_mph=None, **kwargs):
                return KLD7Angle(horizontal_deg=-2.2, confidence=0.34, num_frames=8)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        logged_buffers = []

        class StubSessionLogger:
            @property
            def stats(self):
                return {"shots_detected": 0}

            def log_kld7_buffer(self, **kwargs):
                logged_buffers.append(kwargs)

            def log_shot(self, **kwargs):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", StubHorizontalTracker())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: StubSessionLogger())
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=95.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_9,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.launch_angle_horizontal == pytest.approx(-2.2)
        assert shot.launch_angle_horizontal_source == "radar"
        assert shot.launch_angle_horizontal_confidence == pytest.approx(0.34)
        assert logged_buffers[0]["ball_angle"]["selection_reason"] == "soft_accept"

    def test_low_confidence_horizontal_radar_rejects_wide_soft_lane(self, monkeypatch):
        """Soft horizontal acceptance should not admit wider marginal candidates."""

        class StubHorizontalTracker:
            orientation = "horizontal"

            def snapshot_buffer(self):
                return [{"timestamp": 1234.5, "has_radc": True}]

            def get_angle_for_shot(self, shot_timestamp=None, ball_speed_mph=None, **kwargs):
                return KLD7Angle(horizontal_deg=-8.1, confidence=0.34, num_frames=8)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        logged_buffers = []

        class StubSessionLogger:
            @property
            def stats(self):
                return {"shots_detected": 0}

            def log_kld7_buffer(self, **kwargs):
                logged_buffers.append(kwargs)

            def log_shot(self, **kwargs):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", StubHorizontalTracker())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: StubSessionLogger())
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=95.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_9,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.launch_angle_horizontal is None
        assert shot.launch_angle_horizontal_source is None
        assert logged_buffers[0]["ball_angle"]["selection_reason"] == "outside_soft_lane"

    def test_weak_near_limit_horizontal_radar_is_not_measured(self, monkeypatch):
        """Near-wall horizontal readings need stronger evidence than centerline readings."""

        class StubHorizontalTracker:
            orientation = "horizontal"

            def snapshot_buffer(self):
                return [{"timestamp": 1234.5, "has_radc": True}]

            def get_angle_for_shot(self, shot_timestamp=None, ball_speed_mph=None, **kwargs):
                return KLD7Angle(horizontal_deg=13.9, confidence=0.66, num_frames=2)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        logged_buffers = []

        class StubSessionLogger:
            @property
            def stats(self):
                return {"shots_detected": 0}

            def log_kld7_buffer(self, **kwargs):
                logged_buffers.append(kwargs)

            def log_shot(self, **kwargs):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", StubHorizontalTracker())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: StubSessionLogger())
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=108.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.launch_angle_horizontal is None
        assert shot.launch_angle_horizontal_source is None
        assert logged_buffers[0]["ball_angle"]["selection_reason"] == "weak_near_limit"

    def test_vertical_radar_gets_no_filled_in_horizontal(self, monkeypatch):
        """A good vertical radar angle stands alone: no 0 deg horizontal (decision 1)."""

        class StubVerticalTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return []

            def get_angle_for_shot(
                self, shot_timestamp=None, ball_speed_mph=None, impact_timestamp=None, **kwargs
            ):
                return KLD7Angle(vertical_deg=18.7, confidence=0.8, num_frames=2)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                return None

            def reset(self):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", StubVerticalTracker())
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=82.5,
            club_speed_mph=57.0,
            timestamp=datetime.now(),
            club=ClubType.DRIVER,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.angle_source == "radar"
        assert shot.launch_angle_vertical == pytest.approx(18.7)
        assert shot.launch_angle_horizontal is None
        assert shot.launch_angle_vertical_source == "radar"
        assert shot.launch_angle_horizontal_source is None

    def test_mock_shot_missing_angles_gets_no_filled_in_values(self, monkeypatch):
        """A malformed/manual mock shot's missing angles stay missing (decision 1)."""
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=100.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
            mode="mock",
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.angle_source is None
        assert shot.launch_angle_vertical is None
        assert shot.launch_angle_horizontal is None

    def test_ble_publish_survives_websocket_failure(self, monkeypatch):
        """A broken web client must not suppress the independent BLE transport."""
        published = []
        publisher = SimpleNamespace(
            publish_shot=lambda shot_data, **_kwargs: published.append(shot_data)
        )

        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "sim_connectors", [])
        monkeypatch.setattr(server_module, "ble_publisher", publisher)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("socket closed")),
        )

        shot = Shot(
            ball_speed_mph=100.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
            mode="mock",
        )

        on_shot_detected(shot)
        _wait_for_shot_finalization_idle()

        assert len(published) == 1
        assert published[0]["ball_speed_mph"] == 100.0

    def test_shot_stream_publish_survives_websocket_failure(self, monkeypatch):
        """A broken web client must not suppress the independent network transport."""
        broker = ShotStreamBroker()
        subscriber = broker.subscribe()

        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "sim_connectors", [])
        monkeypatch.setattr(server_module, "ble_publisher", None)
        monkeypatch.setattr(server_module, "shot_stream", broker)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("socket closed")),
        )

        on_shot_detected(
            Shot(
                ball_speed_mph=100.0,
                timestamp=datetime.now(),
                club=ClubType.IRON_7,
                mode="mock",
            )
        )
        _wait_for_shot_finalization_idle()

        streamed = json.loads(subscriber.get_nowait())
        assert streamed["schema_version"] == 2
        assert streamed["ball_speed_mph"] == 100.0

    def test_shot_stream_failure_does_not_break_shot_processing(self, monkeypatch):
        """A raising broker must not escape into the shot pipeline."""
        forwarded = []

        class BrokenBroker:
            def publish(self, _shot_data):
                raise RuntimeError("stream is wedged")

        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "ble_publisher", None)
        monkeypatch.setattr(server_module, "shot_stream", BrokenBroker())
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *_a, **_k: None)
        monkeypatch.setattr(
            server_module,
            "_forward_shot_to_simulators",
            lambda shot: forwarded.append(shot),
        )

        on_shot_detected(
            Shot(
                ball_speed_mph=100.0,
                timestamp=datetime.now(),
                club=ClubType.IRON_7,
                mode="mock",
            )
        )
        _wait_for_shot_finalization_idle()

        assert len(forwarded) == 1

    def test_implausible_club_aoa_is_rejected(self, monkeypatch):
        """A +31° club AoA is physically impossible and should be discarded."""

        class StubTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return []

            def get_angle_for_shot(
                self, shot_timestamp=None, ball_speed_mph=None, impact_timestamp=None, **kwargs
            ):
                return KLD7Angle(vertical_deg=15.0, confidence=0.7, num_frames=2)

            def get_club_angle(self, club_speed_mph=None, shot_timestamp=None):
                # Radar reports -31° vertical → server negates to +31° AoA
                return KLD7Angle(vertical_deg=-31.0, confidence=0.7, num_frames=2)

            def reset(self):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", StubTracker())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=115.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.club_angle_deg is None, (
            f"AoA of +31° should be rejected, got {shot.club_angle_deg}"
        )

    def test_plausible_kld7_angle_remains_radar_source(self, monkeypatch):
        """Plausible radar angles should continue to override the estimate."""

        class StubTracker:
            orientation = "vertical"

            def snapshot_buffer(self):
                return []

            def get_angle_for_shot(
                self, shot_timestamp=None, ball_speed_mph=None, impact_timestamp=None, **kwargs
            ):
                return KLD7Angle(vertical_deg=18.7, confidence=0.8, num_frames=2)

            def reset(self):
                return None

        monkeypatch.setattr(server_module, "kld7_vertical", StubTracker())
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *args, **kwargs: None)

        shot = Shot(
            ball_speed_mph=82.5,
            club_speed_mph=57.0,
            timestamp=datetime.now(),
            club=ClubType.DRIVER,
        )

        on_shot_detected(shot)
        self._wait_for_finalization_coordinator_idle()

        assert shot.angle_source == "radar"
        assert shot.launch_angle_vertical == pytest.approx(18.7)
        assert shot.launch_angle_horizontal is None


class TestBallisticsConfiguration:
    """The physics model is preferred unless an operator explicitly opts out."""

    @pytest.mark.parametrize(
        ("arguments", "expected"),
        [
            ([], True),
            (["--ballistics"], True),
            (["--no-ballistics"], False),
        ],
    )
    def test_cli_ballistics_preference(self, arguments, expected):
        parser = argparse.ArgumentParser()
        server_module._add_ballistics_arguments(parser)

        assert parser.parse_args(arguments).ballistics is expected

    def test_runtime_default_enables_ballistics(self):
        assert server_module.ballistics_enabled is True


class TestBatteryConfiguration:
    """Battery monitoring is explicitly enabled with a supported provider."""

    def test_cli_accepts_geekworm_provider(self):
        parser = argparse.ArgumentParser()
        server_module._add_battery_arguments(parser)

        assert parser.parse_args(["--battery", "geekworm"]).battery == "geekworm"

    def test_cli_is_disabled_by_default(self):
        parser = argparse.ArgumentParser()
        server_module._add_battery_arguments(parser)

        assert parser.parse_args([]).battery is None

    def test_cli_rejects_unknown_provider(self):
        parser = argparse.ArgumentParser()
        server_module._add_battery_arguments(parser)

        with pytest.raises(SystemExit):
            parser.parse_args(["--battery", "unknown"])


class TestIwrTeeRangeConfiguration:
    """Range-dependent IWR output must never inherit a guessed placement."""

    @staticmethod
    def _run_main_until_iwr_init(monkeypatch, tmp_path, extra_argv):
        class StopAfterIwrInit(Exception):
            pass

        received = {}

        def fake_init_iwr6843(**kwargs):
            received.update(kwargs)
            raise StopAfterIwrInit

        monkeypatch.setattr(server_module, "init_iwr6843", fake_init_iwr6843)
        monkeypatch.setattr(server_module, "init_session_logger", lambda **kwargs: None)
        monkeypatch.setattr(server_module, "ball_speed_correction_enabled", None)
        monkeypatch.setattr(server_module, "profile_store", None)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "openflight-server",
                "--iwr6843",
                "--rig-geometry",
                "config/enclosure_v3_rig_geometry.json",
                "--no-logging",
                "--profiles-path",
                str(tmp_path / "profiles.json"),
                *extra_argv,
            ],
        )

        with pytest.raises(StopAfterIwrInit):
            server_module.main()

        return received

    def test_production_launch_without_a_setup_stays_unresolved(self, monkeypatch, tmp_path):
        received = self._run_main_until_iwr_init(monkeypatch, tmp_path, [])

        # no fixed tee and no prior: the setup record's ball range, when set, is the prior
        assert received["tee_range_m"] is None
        assert received.get("range_prior") is None
        assert received["net_range_m"] == server_module.DEFAULT_NET_RANGE_M
        assert "azimuth_offset_deg" not in received
        assert server_module.ball_speed_correction_enabled is True

    def test_the_kiosk_saves_every_raw_dump_by_default(self, monkeypatch, tmp_path):
        # offline timing of a shot needs its raw .l3dump; no --debug or cloud opt-in
        monkeypatch.setattr(server_module, "_cloud_raw_uploads_enabled", lambda: False)

        received = self._run_main_until_iwr_init(monkeypatch, tmp_path, [])

        assert received["save_dumps"] is True

    def test_raw_dumps_can_be_switched_off(self, monkeypatch, tmp_path):
        monkeypatch.setattr(server_module, "_cloud_raw_uploads_enabled", lambda: False)

        received = self._run_main_until_iwr_init(monkeypatch, tmp_path, ["--no-iwr6843-save-dumps"])

        assert received["save_dumps"] is False

    @pytest.mark.parametrize(
        ("profile", "message"),
        [
            ({"qualified": False}, "not qualified"),
            ({"exposure_ceiling_us": 400}, "exceed the qualified armed profile ceiling"),
        ],
    )
    def test_armed_profile_is_checked_before_capture_starts(
        self, monkeypatch, tmp_path, capsys, profile, message
    ):
        path = tmp_path / "armed.json"
        path.write_text(
            json.dumps(
                {
                    "schema": "openflight.camera.armed_exposure_profile.v1",
                    "qualified": True,
                    "exposure_ceiling_us": 2000,
                    "gain_ceiling": 12.0,
                    **profile,
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "openflight-server",
                "--camera-capture",
                "--rig-geometry",
                "config/enclosure_v3_rig_geometry.json",
                "--camera-capture-exposure-us",
                "1250",
                "--camera-armed-profile",
                str(path),
            ],
        )

        with pytest.raises(SystemExit) as exc_info:
            server_module.main()

        assert exc_info.value.code == 2
        assert message in capsys.readouterr().err

    def test_init_iwr6843_records_unresolved_tee_range(self, monkeypatch, tmp_path):
        class FakeCaptureMonitor:
            def __init__(self, **kwargs):
                self.port = "/dev/ttyUSB0"

            def start(self, *, armed=True):
                return None

            def stop(self):
                return None

        monkeypatch.setattr(Calibration, "load", lambda _path: Calibration.identity())
        monkeypatch.setattr(
            "openflight.iwr6843.monitor.IWR6843CaptureMonitor",
            FakeCaptureMonitor,
        )
        monkeypatch.setattr(
            "openflight.iwr6843.monitor.tx_order_from_config",
            lambda _path: "normal",
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        config_path = tmp_path / "snapshot.cfg"
        calibration_path = tmp_path / "cal.json"
        config_path.write_text("profileCfg 0\n", encoding="utf-8")
        calibration_path.write_text("{}", encoding="utf-8")

        assert server_module.init_iwr6843(
            port="/dev/ttyUSB0",
            config_path=str(config_path),
            calibration_path=str(calibration_path),
            output_dir=tmp_path,
            trigger_pin=17,
            tee_range_m=None,
            net_range_m=4.6,
            tx_order="auto",
            capture_timeout_s=12.0,
            tilt_deg=10.0,
            radar_height_m=0.051,
        )

        runtime = server_module.iwr6843_runtime
        assert runtime.calibration.tee_range_m is None
        assert server_module.iwr6843_runtime_config["tee_range_status"] == "per_shot_without_prior"
        assert server_module.iwr6843_runtime_config["tee_slant_range_m"] is None
        snapshot = runtime.replay_config_snapshot()
        assert snapshot["tee_range_status"] == "unresolved"
        assert snapshot["calibration"]["effective"]["tee_slant_range_m"] is None


def test_kld7_device_symlinks_supply_stable_defaults(tmp_path):
    (tmp_path / "kld7_vertical").touch()
    (tmp_path / "kld7_horizontal").touch()
    args = argparse.Namespace(
        kld7=True,
        kld7_port=None,
        kld7_horizontal=False,
        kld7_horizontal_port=None,
    )

    server_module._apply_kld7_device_defaults(args, tmp_path)

    assert args.kld7_port == str(tmp_path / "kld7_vertical")
    assert args.kld7_horizontal is True
    assert args.kld7_horizontal_port == str(tmp_path / "kld7_horizontal")


class TestNoFormulaSpin:
    """No formula spin stands in for the OPS reading (owner decision, 25 Oct 2026)."""

    def _shot(self, la=18.0, la_source="radar", ball_speed=115.0, spin=6800.0):
        return Shot(
            ball_speed_mph=ball_speed,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
            launch_angle_vertical=la,
            launch_angle_vertical_source=la_source,
            spin_rpm=spin,
            spin_confidence=0.3,
            spin_rejection_reason="SNR too low",
        )

    def test_a_weak_ops_spin_stays_the_ops_reading_labelled_experimental(self):
        shot = self._shot()
        server_module._resolve_spin(shot)
        assert shot.spin_rpm == 6800.0
        assert shot.spin_source is None
        spin = shot.input_sources["spin"]
        assert spin["route"] == "ops_below_floor" and spin["label"] == "experimental"
        assert [entry["route"] for entry in spin["tried"]] == ["ops", "collision"]

    def test_the_formula_rewrite_and_its_switch_are_gone(self):
        assert not hasattr(server_module, "_apply_calculated_spin")
        assert not hasattr(server_module, "calculated_spin_enabled")
        assert not hasattr(server_module, "calculated_spin_rpm")

    def test_the_old_flag_still_parses_and_changes_nothing(self):
        parser = server_module.build_parser()
        assert parser.parse_args(["--calculated-spin"]).calculated_spin is True
        assert "--calculated-spin" not in parser.format_help()


class TestVerticalGateBypass:
    """--kld7-vertical-raw: show the radar angle for every candidate."""

    def _shot(self):
        return SimpleNamespace(
            club=ClubType.IRON_7, ball_speed_mph=110.0, club_speed_mph=86.0, spin_rpm=None
        )

    def test_default_marginal_accepts_out_of_lane_reading(self):
        # 0.6 deg for a 7-iron is outside the soft lane. It clears the hard
        # physics guard, so it is shown as a low-confidence (marginal) radar
        # reading rather than silently replaced by the club estimate.
        angle = KLD7Angle(vertical_deg=0.6, confidence=0.65, num_frames=1)
        accepted, details = server_module._select_vertical_radar_launch(angle, self._shot())
        assert accepted is True
        assert details["selection_reason"] == "marginal_accept:outside_soft_lane"
        assert details["acceptance_path"] == "marginal"

    def test_bypass_accepts_anything_with_a_candidate(self, monkeypatch):
        monkeypatch.setattr(server_module, "_VERTICAL_RADAR_GATE_BYPASS", True)
        angle = KLD7Angle(vertical_deg=0.6, confidence=0.65, num_frames=1)
        accepted, details = server_module._select_vertical_radar_launch(angle, self._shot())
        assert accepted is True
        assert details["selection_reason"] == "gate_bypassed"
        assert details["acceptance_path"] == "bypass"

    def test_bypass_still_needs_a_candidate(self, monkeypatch):
        monkeypatch.setattr(server_module, "_VERTICAL_RADAR_GATE_BYPASS", True)
        assert server_module._select_vertical_radar_launch(None, self._shot())[0] is False
        no_angle = KLD7Angle(vertical_deg=None, confidence=0.9, num_frames=2)
        assert server_module._select_vertical_radar_launch(no_angle, self._shot())[0] is False


class TestClubPathOwnershipGuard:
    """Two producers can write shot.club_path_deg (IWR6843 and the deprecated
    horizontal K-LD7). _process_iwr6843_angle runs first in on_shot_detected,
    so if both hardware paths were allowed to start, the deprecated radar
    would silently overwrite the IWR6843 value with no error and no log.
    The CLI must make that combination impossible to start, matching the
    existing --iwr6843/--kld7 (vertical) guard."""

    def test_iwr6843_and_kld7_horizontal_cannot_both_own_club_path(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["openflight-server", "--iwr6843", "--kld7-horizontal"])

        with pytest.raises(SystemExit) as exc_info:
            server_module.main()

        # code=2 pins this to argparse's parser.error(), not the unrelated
        # SystemExit(1) that main() raises further down when IWR6843
        # hardware init fails in a test environment -- that failure would
        # otherwise make this test pass whether or not the guard exists.
        # The message pins it to *this* guard, not one of the other
        # parser.error() calls in the same validation block.
        assert exc_info.value.code == 2
        assert "cannot both own club path" in capsys.readouterr().err

    def test_iwr6843_and_kld7_vertical_cannot_both_own_launch_angle(self, monkeypatch, capsys):
        """Existing guard this one is modeled on -- pinned so a refactor of
        the argparse validation block can't quietly drop either check."""
        monkeypatch.setattr(
            sys,
            "argv",
            ["openflight-server", "--iwr6843", "--kld7", "--kld7-mount-tilt", "0"],
        )

        with pytest.raises(SystemExit) as exc_info:
            server_module.main()

        assert exc_info.value.code == 2
        assert "cannot both own launch angle" in capsys.readouterr().err


class TestOpsBaudValidation:
    """The radar can only move to a rate it has an ``In`` API command for, so an
    unsupported --ops-baud is refused by the hardware and leaves the link at
    whatever answered. That presents as an unresponsive app -- a 40KB dump takes
    ~21s at 19,200 against ~1.8s at 230,400 -- rather than as a bad flag, and 0
    or a negative value reaches pyserial directly. Its sibling geometry flags
    already validate via parser.error; this one did not."""

    @pytest.mark.parametrize("bad", ["0", "-1", "250000", "9601"])
    def test_unsupported_ops_baud_is_refused_at_the_cli(self, monkeypatch, capsys, bad):
        monkeypatch.setattr(sys, "argv", ["openflight-server", "--ops-baud", bad])

        with pytest.raises(SystemExit) as exc_info:
            server_module.main()

        # code=2 pins this to parser.error() rather than a later SystemExit(1)
        # from hardware init failing in a test environment, which would make
        # this pass whether or not the guard exists.
        assert exc_info.value.code == 2
        err = capsys.readouterr().err
        assert "--ops-baud must be one of" in err
        # The message must name the valid rates; "invalid value" alone leaves
        # the operator guessing which of five the radar accepts.
        assert "230400" in err and "9600" in err

    @pytest.mark.parametrize("good", [9600, 19200, 57600, 115200, 230400])
    def test_every_api_supported_baud_is_accepted(self, good):
        """The guard must admit exactly the rates the radar has a command for --
        a stricter check would reject a legitimate fallback to 115200, which the
        flag's own help text tells operators to use."""
        assert good in UART_BAUD_COMMANDS


class TestNativeHardwareTriggerPlumbing:
    @staticmethod
    def _stub_main_runtime(monkeypatch, captured):
        monkeypatch.setattr(
            server_module, "start_monitor", lambda **kwargs: captured.update(kwargs)
        )
        monkeypatch.setattr(server_module, "load_sim_config", lambda: [])
        monkeypatch.setattr(server_module, "build_connectors", lambda *args, **kwargs: [])
        monkeypatch.setattr(server_module, "init_session_logger", lambda **kwargs: None)
        monkeypatch.setattr(server_module, "_cleanup_hardware_for_shutdown", lambda: None)
        monkeypatch.setattr(server_module.socketio, "run", lambda *args, **kwargs: None)

    def test_cli_forwards_hardware_trigger_settings(self, monkeypatch):
        captured = {}
        self._stub_main_runtime(monkeypatch, captured)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "openflight-server",
                "--mock",
                "--no-logging",
                "--trigger",
                "hardware",
                "--trigger-speed",
                "31",
                "--trigger-magnitude",
                "52",
                "--pre-trigger-segments",
                "20",
            ],
        )

        server_module.main()

        assert captured["trigger_type"] == "hardware"
        assert captured["sample_rate_ksps"] == 30
        assert captured["trigger_kwargs"] == {
            "trigger_threshold_mph": 31.0,
            "trigger_magnitude": 52,
            "pre_trigger_segments": 20,
        }

    def test_cli_preserves_sound_trigger_defaults(self, monkeypatch):
        captured = {}
        self._stub_main_runtime(monkeypatch, captured)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "openflight-server",
                "--mock",
                "--no-logging",
                "--trigger",
                "sound",
                "--sound-pre-trigger",
                "18",
            ],
        )

        server_module.main()

        assert captured["trigger_type"] == "sound"
        assert captured["trigger_kwargs"] == {"pre_trigger_segments": 18}

    @pytest.mark.parametrize("auxiliary", ["--iwr6843", "--camera-capture"])
    def test_cli_rejects_hardware_mode_with_unsynchronized_aux_capture(
        self, monkeypatch, capsys, auxiliary
    ):
        monkeypatch.setattr(
            sys,
            "argv",
            ["openflight-server", "--trigger", "hardware", auxiliary],
        )

        with pytest.raises(SystemExit) as exc_info:
            server_module.main()

        assert exc_info.value.code == 2
        error = capsys.readouterr().err
        assert "OPS-only" in error
        assert "no qualified low-latency trigger edge" in error

    def test_start_monitor_records_hardware_trigger_provenance(self, monkeypatch):
        captured = {}
        session = {}

        class FakeMonitor:
            def __init__(self, **kwargs):
                captured.update(kwargs)
                self.radar = SimpleNamespace(
                    _internal_trigger_firmware_version="1.3.2",
                    baud=230400,
                )
                self.trigger = SimpleNamespace(
                    trigger_threshold_mph=kwargs["trigger_threshold_mph"],
                    trigger_magnitude=kwargs["trigger_magnitude"],
                    pre_trigger_segments=kwargs["pre_trigger_segments"],
                )

            def connect(self):
                captured["connected"] = True

            def get_radar_info(self):
                raise AssertionError("armed hardware mode must not query radar info")

            def start(self, **kwargs):
                captured["started"] = kwargs

            def stop(self):
                pass

            def disconnect(self):
                pass

        class FakeLogger:
            def start_session(self, **kwargs):
                session.update(kwargs)

            def log_connection(self, **kwargs):
                pass

            def end_session(self):
                pass

        monkeypatch.setattr("openflight.rolling_buffer.RollingBufferMonitor", FakeMonitor)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: FakeLogger())

        server_module.start_monitor(
            port="/dev/ops",
            trigger_type="hardware",
            sample_rate_ksps=30,
            trigger_kwargs={
                "trigger_threshold_mph": 25.0,
                "trigger_magnitude": 40,
                "pre_trigger_segments": 6,
            },
        )

        assert captured["connected"] is True
        assert captured["trigger_type"] == "hardware"
        assert session["trigger_type"] == "hardware"
        assert session["config"]["ops_internal_trigger"] == {
            "mode": "hardware",
            "sensor": "OPS243-A",
            "firmware_version": "1.3.2",
            "trigger_threshold_mph": 25.0,
            "trigger_magnitude": 40,
            "pre_trigger_segments": 6,
            "sample_rate_ksps": 30,
            "aux_trigger_fanout": "unavailable_no_qualified_trigger_edge",
        }

    def test_start_monitor_rejects_non_30_ksps_hardware_mode(self, monkeypatch):
        monkeypatch.setattr(server_module, "monitor", None)
        with pytest.raises(ValueError, match="30 ksps"):
            server_module.start_monitor(trigger_type="hardware", sample_rate_ksps=25)


def test_live_speed_candidate_matches_shared_replay_without_changing_canonical(monkeypatch):
    monkeypatch.setattr(server_module, "ball_speed_correction_enabled", True)
    monkeypatch.setattr(server_module, "ball_speed_correction_distance_ft", 5.0)
    monkeypatch.setattr(server_module, "ball_speed_correction_ball_above_radar_ft", -1 / 3)
    shot = Shot(
        ball_speed_mph=108.0,
        timestamp=datetime.now(),
        launch_angle_vertical=19.0,
        launch_angle_vertical_source="radar",
    )
    expected = evaluate_experimental_total_speed(
        108.0,
        19.0,
        "radar",
        5.0,
        -1 / 3,
        geometry_source="iwr_or_kld7_proxy",
    )

    server_module._attach_ball_speed_contract(shot)

    assert shot.ball_speed_mph == 108.0
    assert shot.ball_speed_contract == "radial"
    assert shot.ball_speed_raw_mph == 108.0
    assert shot.experimental_ball_speed_total == expected
    assert shot.experimental_ball_speed_total["status"] == "withheld"
    assert "OPS-relative" in shot.experimental_ball_speed_total["reason"]


def test_ops_speed_geometry_comes_from_the_rig_ops_offsets(monkeypatch):
    """With a rig, the cosine candidate uses the OPS's own position."""
    from openflight.rig_geometry import RigGeometry

    rig = RigGeometry.from_json("config/enclosure_v3_rig_geometry.json")
    monkeypatch.setattr(server_module, "rig_geometry", rig)
    radar_height = rig.enclosure_setup().radar_height_m
    calibration = SimpleNamespace(
        tee_range_m=1.30, tee_ball_height_m=0.02135, radar_height_m=radar_height
    )

    distance_ft, above_ft, lateral_ft, source = server_module._ops_speed_correction_geometry(
        calibration
    )

    assert source == "ops_rig_offsets"
    assert lateral_ft == pytest.approx(0.085 * 3.28084)
    # the OPS is 46 mm up whichever point the IWR's ranges start from
    assert above_ft == pytest.approx((0.02135 - 0.046) * 3.28084)
    ball_forward = math.sqrt(1.30**2 - (0.02135 - radar_height) ** 2 - 0.001858**2)
    assert distance_ft == pytest.approx((ball_forward - 0.003684) * 3.28084, abs=1e-4)


def test_ops_speed_geometry_takes_the_calibration_s_side_offset(monkeypatch):
    """The shot's IWR calibration carries its ball's side offset (its own ball point, else
    the setup's); the OPS sees the ball there, not straight ahead (audit A5)."""
    from openflight.rig_geometry import RigGeometry

    rig = RigGeometry.from_json("config/enclosure_v3_rig_geometry.json")
    monkeypatch.setattr(server_module, "rig_geometry", rig)
    radar_height = rig.enclosure_setup().radar_height_m
    calibration = SimpleNamespace(
        tee_range_m=2.0,
        tee_ball_height_m=0.02135,
        radar_height_m=radar_height,
        lateral_tee_offset_m=0.154,
    )

    _distance_ft, _above_ft, lateral_ft, source = server_module._ops_speed_correction_geometry(
        calibration
    )

    assert source == "ops_rig_offsets"
    assert lateral_ft == pytest.approx((0.154 + 0.085 - 0.001858) * 3.28084, abs=1e-4)


def test_ops_speed_geometry_without_a_rig_keeps_the_iwr_proxy(monkeypatch):
    monkeypatch.setattr(server_module, "rig_geometry", None)
    calibration = SimpleNamespace(tee_range_m=1.30, tee_ball_height_m=0.02135, radar_height_m=0.051)

    distance_ft, above_ft, lateral_ft, source = server_module._ops_speed_correction_geometry(
        calibration
    )

    assert source == "iwr_or_kld7_proxy"
    assert distance_ft == pytest.approx(1.30 * 3.28084)
    assert above_ft == pytest.approx((0.02135 - 0.051) * 3.28084)
    assert lateral_ft == 0.0


def test_live_speed_candidate_uses_the_configured_ops_geometry(monkeypatch):
    monkeypatch.setattr(server_module, "ball_speed_correction_enabled", True)
    monkeypatch.setattr(server_module, "ball_speed_correction_distance_ft", 4.2)
    monkeypatch.setattr(server_module, "ball_speed_correction_ball_above_radar_ft", -0.09)
    monkeypatch.setattr(server_module, "ball_speed_correction_lateral_ft", 0.2789)
    monkeypatch.setattr(server_module, "ball_speed_correction_geometry_source", "ops_rig_offsets")
    shot = Shot(
        ball_speed_mph=108.0,
        timestamp=datetime.now(),
        launch_angle_vertical=19.0,
        launch_angle_vertical_source="radar",
    )

    server_module._attach_ball_speed_contract(shot)

    assert shot.ball_speed_mph == 108.0
    assert shot.experimental_ball_speed_total["status"] == "available"
    assert shot.experimental_ball_speed_total["inputs"]["ops_ball_lateral_ft"] == 0.2789


def test_live_speed_candidate_withholds_estimated_fallback(monkeypatch):
    monkeypatch.setattr(server_module, "ball_speed_correction_enabled", True)
    shot = Shot(
        ball_speed_mph=108.0,
        timestamp=datetime.now(),
        launch_angle_vertical=19.0,
        launch_angle_vertical_source="estimated",
    )
    server_module._attach_ball_speed_contract(shot)
    assert shot.ball_speed_mph == 108.0
    assert shot.experimental_ball_speed_total["status"] == "withheld"
    assert "measured" in shot.experimental_ball_speed_total["reason"]


class TestCameraShotAnalysisRefused:
    """Upstream's --camera-shot-analysis never runs live on a fusion unit: it takes
    ball distance from pixel size, but the IWR gives distance."""

    @pytest.mark.parametrize(
        "extra",
        [[], ["--iwr6843"], ["--camera-capture"], ["--iwr6843", "--camera-capture"]],
        ids=["flag_alone", "iwr", "camera", "iwr_and_camera"],
    )
    def test_cli_refuses_camera_shot_analysis_and_says_why(self, monkeypatch, capsys, extra):
        monkeypatch.setattr(sys, "argv", ["openflight-server", "--camera-shot-analysis", *extra])
        monkeypatch.setattr(
            server_module,
            "init_camera_capture",
            lambda *a, **k: pytest.fail("camera must not start"),
        )
        monkeypatch.setattr(
            server_module, "start_monitor", lambda **k: pytest.fail("monitor must not start")
        )

        with pytest.raises(SystemExit) as exc_info:
            server_module.main()

        assert exc_info.value.code == 2
        error = capsys.readouterr().err
        assert "--camera-shot-analysis is refused on fusion units" in error
        assert "pixel size" in error
        assert "the IWR gives distance" in error

    def test_the_estimator_stays_in_the_code_unwired(self):
        import inspect

        from openflight.camera import ball_flight

        assert callable(ball_flight.estimate_horizontal_launch)
        source = inspect.getsource(server_module)
        assert "estimate_horizontal_launch" not in source
        assert "shot_analysis_enabled" not in source


class TestIwrAzimuthCalibration:
    """Without a horizontal phase reference the IWR's azimuth is uncalibrated."""

    @staticmethod
    def _run(
        monkeypatch,
        *,
        phase_reference,
        horizontal_deg=2.25,
        club_accepted=True,
        horizontal_status="hlcmf_v1_accepted",
    ):
        measurement = SimpleNamespace(
            accepted=True,
            angle_deg=18.5,
            horizontal_deg=horizontal_deg,
            horizontal_confidence=0.93,
            horizontal_status=horizontal_status,
            n_snapshots=18,
            n_frames=5,
            component_std_deg=1.4,
            to_dict=lambda: {},
        )
        club_path = SimpleNamespace(
            accepted=club_accepted,
            status="accepted" if club_accepted else "rejected_phase_span",
            path_deg=1.5 if club_accepted else None,
            confidence=0.8,
            n_frames=5,
            candidate_path_deg=1.5,
            candidate_path_status="candidate_available",
            candidate_attack_angle_deg=-4.0,
            attack_angle_status="candidate_available",
            to_dict=lambda: {},
        )
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=None,
            raw=b"raw",
            dump_duration_s=4.5,
            error=None,
            valid=True,
            sequence=1,
        )
        runtime = SimpleNamespace(
            horizontal_phase_reference_rad=phase_reference,
            process_shot=lambda **kwargs: SimpleNamespace(
                capture=capture, measurement=measurement, club_path=club_path
            ),
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )
        server_module._process_iwr6843_angle(shot)
        return shot

    def test_a_low_coherence_radar_horizontal_is_shown_labelled_not_fused(self, monkeypatch):
        """Shown under its own source, never handed to the camera as IWR's."""
        shot = self._run(
            monkeypatch, phase_reference=-0.5, horizontal_status="hlcmf_v1_low_coherence"
        )

        assert shot.launch_angle_horizontal == pytest.approx(2.25)
        assert shot.launch_angle_horizontal_source == "radar_low_coherence"
        assert shot.iwr6843_horizontal_deg is None
        # the radar's failed its own gate; a camera value that passed replaces it
        server_module._apply_camera_horizontal_decision(shot, 4.0, 0.3, "camera_only_experimental")
        assert shot.launch_angle_horizontal == pytest.approx(4.0)
        assert shot.launch_angle_horizontal_source == "camera_only_experimental"

    @pytest.mark.parametrize("status", ["hlcmf_v3_wide_model_unqualified", None, "future_unknown"])
    def test_an_unqualified_model_diagnostic_is_experimental_and_not_fused(
        self, monkeypatch, status
    ):
        shot = self._run(
            monkeypatch,
            phase_reference=-0.5,
            horizontal_deg=35,
            horizontal_status=status,
        )
        assert shot.launch_angle_horizontal == 35
        assert shot.launch_angle_horizontal_source == "radar_model_unqualified"
        assert shot.iwr6843_horizontal_deg is None
        assert shot.to_dict()["metrics"]["launch_horizontal"]["status"] == "experimental"

    def test_uncalibrated_radar_horizontal_and_path_are_marked(self, monkeypatch):
        shot = self._run(monkeypatch, phase_reference=None)

        assert shot.launch_angle_horizontal == pytest.approx(2.25)
        assert shot.launch_angle_horizontal_source == "radar"
        assert shot.launch_angle_horizontal_status == "azimuth_uncalibrated"
        assert shot.experimental_club_path_deg == pytest.approx(1.5)
        assert shot.experimental_club_path_status == "azimuth_uncalibrated"
        assert shot.to_dict()["launch_angle_horizontal_status"] == "azimuth_uncalibrated"

    def test_a_phase_reference_clears_the_marks(self, monkeypatch):
        shot = self._run(monkeypatch, phase_reference=-0.5)

        assert shot.launch_angle_horizontal_status is None
        assert shot.experimental_club_path_status == "accepted"

    def test_a_rejected_path_keeps_its_own_status(self, monkeypatch):
        shot = self._run(monkeypatch, phase_reference=None, club_accepted=False)

        assert shot.experimental_club_path_status == "rejected_phase_span"

    def test_a_low_consensus_camera_horizontal_ranks_below_the_radar(self, monkeypatch):
        """Shown, labelled, and never displacing a radar horizontal."""
        monkeypatch.setattr(
            server_module, "iwr6843_runtime", SimpleNamespace(horizontal_phase_reference_rad=None)
        )
        shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now())
        server_module._apply_camera_horizontal_decision(shot, 6.0, 0.15, "camera_low_consensus")
        assert shot.launch_angle_horizontal == 6.0
        assert shot.launch_angle_horizontal_source == "camera_low_consensus"

        server_module._apply_camera_horizontal_decision(shot, 1.0, 0.6, "radar")
        assert shot.launch_angle_horizontal == 1.0
        server_module._apply_camera_horizontal_decision(shot, 6.0, 0.15, "camera_low_consensus")
        assert shot.launch_angle_horizontal == 1.0

    def test_camera_fallback_to_the_radar_horizontal_keeps_its_mark(self, monkeypatch):
        monkeypatch.setattr(
            server_module, "iwr6843_runtime", SimpleNamespace(horizontal_phase_reference_rad=None)
        )
        shot = Shot(ball_speed_mph=100.0, timestamp=datetime.now())

        server_module._apply_camera_horizontal_decision(shot, 2.25, 0.9, "radar")

        assert shot.launch_angle_horizontal_status == "azimuth_uncalibrated"


class TestShotCarryLogText:
    """The shot line names the carry the UI shows; no table estimate stands beside it."""

    def test_the_shown_ballistic_carry_is_named(self):
        shot = Shot(ball_speed_mph=75.8, club_speed_mph=50.6, timestamp=datetime.now())
        shot.launch_angle_vertical = 27.8
        shot.launch_angle_confidence = 0.5
        shot.carry_spin_adjusted = 88.0
        shot.carry_status = "calculated"

        text = server_module._carry_log_text(shot, "ballistic")

        assert text == "carry shown=88 yds (ballistic)"

    def test_without_a_simulated_carry_no_carry_is_shown(self):
        shot = Shot(ball_speed_mph=75.8, club_speed_mph=50.6, timestamp=datetime.now())

        text = server_module._carry_log_text(shot, None)

        assert text == "carry not measured"


class TestBallisticCarryPrecedence:
    """Finalization is the single writer of carry_spin_adjusted.

    The simulator owns carry whenever the shot's own inputs let it run; otherwise there
    is no carry (owner decision 1, 25 Oct 2026). Anything already on the shot is
    replaced either way.
    """

    @pytest.fixture(autouse=True)
    def _isolate_finalization(self, monkeypatch):
        server_module._reset_shot_sequence()
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "iwr6843_runtime", None)
        monkeypatch.setattr(server_module, "camera_capture_runtime", None)
        monkeypatch.setattr(server_module, "ball_speed_correction_enabled", False)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "sim_connectors", [])
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *_args, **_kwargs: None)
        yield
        _wait_for_shot_finalization_idle()

    @staticmethod
    def _shot(*, launch_angle: float | None, prefilled_carry: float | None) -> Shot:
        # Field report, 2026-09-23: a 7-iron where the kiosk showed the 119 yd
        # spin-table number while the simulator and a commercial launch
        # monitor both landed near 143 yd.
        return Shot(
            ball_speed_mph=104.2,
            club_speed_mph=83.7,
            timestamp=datetime(2026, 9, 23, 12, 0, 0),
            impact_timestamp=100.0,
            club=ClubType.IRON_7,
            spin_rpm=5164.0,
            spin_confidence=0.9,
            launch_angle_vertical=launch_angle,
            launch_angle_vertical_source="radar" if launch_angle is not None else None,
            launch_angle_confidence=0.9 if launch_angle is not None else None,
            launch_angle_horizontal=1.0 if launch_angle is not None else None,
            launch_angle_horizontal_source="radar" if launch_angle is not None else None,
            spin_axis_deg=2.0 if launch_angle is not None else None,
            spin_axis_source="calculated (D-plane tilt)",
            inclinometer={"applied_to": ["iwr6843"]},
            carry_spin_adjusted=prefilled_carry,
            mode="rolling-buffer",
        )

    def test_no_carry_replaces_a_prefilled_one_when_ballistics_disabled(self, monkeypatch):
        monkeypatch.setattr(server_module, "ballistics_enabled", False)
        shot = self._shot(launch_angle=19.1, prefilled_carry=999.0)

        server_module._finalize_shot_detected(shot, emit_event="shot")

        assert shot.carry_spin_adjusted is None
        assert shot.carry_status == "not_measured"

    def test_no_carry_replaces_a_prefilled_one_without_a_launch_angle(self, monkeypatch):
        monkeypatch.setattr(server_module, "ballistics_enabled", True)
        shot = self._shot(launch_angle=None, prefilled_carry=999.0)

        server_module._finalize_shot_detected(shot, emit_event="shot")

        assert shot.carry_spin_adjusted is None
        assert shot.carry_status == "not_measured"

    def test_the_simulator_replaces_a_prefilled_carry(self, monkeypatch):
        monkeypatch.setattr(server_module, "ballistics_enabled", True)
        shot = self._shot(launch_angle=19.1, prefilled_carry=999.0)

        server_module._finalize_shot_detected(shot, emit_event="shot")

        assert shot.carry_spin_adjusted is not None
        assert 135.0 < shot.carry_spin_adjusted < 200

    def test_simulator_carry_reaches_sim_connectors_under_its_label(self, monkeypatch):
        from openflight.sim import resolver

        monkeypatch.setattr(server_module, "ballistics_enabled", True)
        forwarded = []
        monkeypatch.setattr(server_module, "_forward_shot_to_simulators", forwarded.append)
        shot = self._shot(launch_angle=19.1, prefilled_carry=None)

        server_module._finalize_shot_detected(shot, emit_event="shot")

        assert forwarded == [shot]
        # flown on the OPS radial ball speed (no full speed here): an estimated carry,
        # sent only behind the switch, under its label
        assert shot.carry_status == "estimated"
        withheld = server_module.resolve_shot(forwarded[0], server_module.SimPlayerState())
        assert withheld.carry_yards is None
        monkeypatch.setattr(resolver, "SIMULATORS_ACCEPT_ESTIMATED", True)
        resolved = server_module.resolve_shot(forwarded[0], server_module.SimPlayerState())
        assert resolved.carry_yards == pytest.approx(shot.carry_spin_adjusted)
        assert resolved.provenance["carry"] == "estimated"
        assert resolved.carry_yards > 135.0


class TestHardwareTriggerPlumbing:
    def test_server_cli_accepts_trigger_speed_alias(self, monkeypatch):
        """The Pi's --trigger-speed spelling reaches hardware trigger setup."""
        captured = {}
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "openflight-server",
                "--mock",
                "--no-logging",
                "--trigger",
                "hardware",
                "--trigger-speed",
                "10",
            ],
        )
        monkeypatch.setattr(
            server_module,
            "start_monitor",
            lambda **kwargs: captured.update(kwargs),
        )
        monkeypatch.setattr(server_module, "load_sim_config", lambda: [])
        monkeypatch.setattr(server_module, "build_connectors", lambda *args, **kwargs: [])
        monkeypatch.setattr(server_module, "init_session_logger", lambda **kwargs: None)
        monkeypatch.setattr(server_module, "_cleanup_hardware_for_shutdown", lambda: None)
        monkeypatch.setattr(server_module.socketio, "run", lambda *args, **kwargs: None)

        server_module.main()

        assert captured["trigger_type"] == "hardware"
        assert captured["trigger_kwargs"]["trigger_threshold_mph"] == 10.0

    def test_server_cli_forwards_hardware_flags_and_preserves_sound_alias(self, monkeypatch):
        """Argparse selects the new kwargs only for hardware mode."""
        captured = {}
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "openflight-server",
                "--mock",
                "--no-logging",
                "--trigger",
                "hardware",
                "--trigger-threshold",
                "31",
                "--trigger-magnitude",
                "52",
                "--pre-trigger-segments",
                "20",
            ],
        )
        monkeypatch.setattr(
            server_module,
            "start_monitor",
            lambda **kwargs: captured.update(kwargs),
        )
        monkeypatch.setattr(server_module, "load_sim_config", lambda: [])
        monkeypatch.setattr(server_module, "build_connectors", lambda *args, **kwargs: [])
        monkeypatch.setattr(server_module, "init_session_logger", lambda **kwargs: None)
        monkeypatch.setattr(server_module, "_cleanup_hardware_for_shutdown", lambda: None)
        monkeypatch.setattr(server_module.socketio, "run", lambda *args, **kwargs: None)

        server_module.main()

        assert captured["trigger_type"] == "hardware"
        assert captured["sample_rate_ksps"] == 30
        assert captured["trigger_kwargs"] == {
            "trigger_threshold_mph": 31.0,
            "trigger_magnitude": 52,
            "pre_trigger_segments": 20,
        }

        captured.clear()
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "openflight-server",
                "--mock",
                "--no-logging",
                "--trigger",
                "sound",
                "--sound-pre-trigger",
                "18",
            ],
        )
        server_module.main()

        assert captured["trigger_type"] == "sound"
        assert captured["trigger_kwargs"] == {"pre_trigger_segments": 18}

    @pytest.mark.parametrize("trigger", ["speed"])
    def test_server_cli_does_not_reuse_sound_pre_trigger_for_other_triggers(
        self, monkeypatch, trigger
    ):
        """Non-sound strategies keep their constructor pre-trigger defaults."""
        captured = {}
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "openflight-server",
                "--mock",
                "--no-logging",
                "--trigger",
                trigger,
                "--sound-pre-trigger",
                "16",
            ],
        )
        monkeypatch.setattr(
            server_module,
            "start_monitor",
            lambda **kwargs: captured.update(kwargs),
        )
        monkeypatch.setattr(server_module, "load_sim_config", lambda: [])
        monkeypatch.setattr(server_module, "build_connectors", lambda *args, **kwargs: [])
        monkeypatch.setattr(server_module, "init_session_logger", lambda **kwargs: None)
        monkeypatch.setattr(server_module, "_cleanup_hardware_for_shutdown", lambda: None)
        monkeypatch.setattr(server_module.socketio, "run", lambda *args, **kwargs: None)

        server_module.main()

        assert captured["trigger_type"] == trigger
        assert captured["trigger_kwargs"] == {}

    def test_start_monitor_forwards_hardware_trigger_kwargs(self, monkeypatch):
        """The server passes threshold, magnitude, split, and sample rate through."""
        captured = {}

        class FakeMonitor:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def connect(self):
                captured["connected"] = True

            def start(self, **kwargs):
                captured["started"] = kwargs

            def stop(self):
                captured["stopped"] = True

            def disconnect(self):
                captured["disconnected"] = True

        monkeypatch.setattr("openflight.rolling_buffer.RollingBufferMonitor", FakeMonitor)
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)

        server_module.start_monitor(
            port="/dev/ops",
            trigger_type="hardware",
            sample_rate_ksps=30,
            trigger_kwargs={
                "trigger_threshold_mph": 25.0,
                "trigger_magnitude": 40,
                "pre_trigger_segments": 6,
            },
        )

        assert captured["port"] == "/dev/ops"
        assert captured["trigger_type"] == "hardware"
        assert captured["sample_rate_ksps"] == 30
        assert captured["trigger_threshold_mph"] == 25.0
        assert captured["trigger_magnitude"] == 40
        assert captured["pre_trigger_segments"] == 6
        assert captured["connected"] is True

        server_module.stop_monitor()

    def test_start_monitor_rejects_non_30_ksps_hardware_mode(self, monkeypatch):
        """Hardware mode must not start with an untested sample rate."""
        monkeypatch.setattr(server_module, "monitor", None)

        with pytest.raises(ValueError, match="30 ksps"):
            server_module.start_monitor(
                trigger_type="hardware",
                sample_rate_ksps=25,
            )
