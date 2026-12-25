"""Tests for session_logger module."""

import json
import threading
import time
from datetime import datetime

import pytest

from openflight import session_logger as session_logger_module
from openflight.clubs import ClubType
from openflight.kld7.radc import RADC_PAYLOAD_BYTES
from openflight.launch_monitor import Shot
from openflight.ops243 import Direction, SpeedReading
from openflight.session_logger import SessionLogger, init_session_logger, log_session_error


class TestLogError:
    """Tests for session error logging."""

    def test_log_error_writes_entry_and_increments_stats(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_error("capture loop failed", context={"component": "monitor"})

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["type"] == "error"
        assert entry["error"] == "capture loop failed"
        assert entry["context"] == {"component": "monitor"}
        assert logger.stats["errors"] == 1

    def test_log_error_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_error("should not write")
        assert logger.stats["errors"] == 0
        assert logger.session_path is None


class TestLogSessionError:
    """Tests for the module-level session error helper."""

    def test_log_session_error_delegates_to_global_logger(self, tmp_path, monkeypatch):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="mock", trigger_type="manual")
        monkeypatch.setattr(session_logger_module, "_session_logger", logger)

        log_session_error(
            "K-LD7 processing failed",
            component="server",
            context={"stage": "kld7"},
            exc=RuntimeError("boom"),
        )

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["type"] == "error"
        assert entry["error"] == "K-LD7 processing failed"
        assert entry["context"]["component"] == "server"
        assert entry["context"]["stage"] == "kld7"
        assert entry["context"]["exception_type"] == "RuntimeError"
        assert entry["context"]["exception_message"] == "boom"

    def test_log_session_error_noop_without_global_logger(self, monkeypatch):
        monkeypatch.setattr(session_logger_module, "_session_logger", None)
        log_session_error("ignored")  # must not raise


class TestLogTriggerEvent:
    """Tests for the unified trigger event."""

    def test_accepted_diagnostic_writes_correct_entry(self, tmp_path):
        """Accepted trigger diagnostic should write all fields."""
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_trigger_event(
            trigger_type="sound",
            accepted=True,
            reason="accepted",
            response_bytes=32768,
            total_readings=32,
            outbound_readings=8,
            inbound_readings=24,
            peak_outbound_mph=155.3,
            peak_inbound_mph=45.0,
            all_outbound_speeds=[155.3, 140.2, 102.1],
            all_inbound_speeds=[45.0, 30.5],
            ball_speed_mph=155.3,
            club_speed_mph=103.2,
            spin_rpm=2800,
            carry_yards=265,
            latency_ms=12.5,
        )

        # Read back the JSONL file
        lines = logger.session_path.read_text().strip().split("\n")
        entry = json.loads(lines[-1])

        assert entry["type"] == "trigger_event"
        assert entry["trigger_type"] == "sound"
        assert entry["accepted"] is True
        assert entry["reason"] == "accepted"
        assert entry["response_bytes"] == 32768
        assert entry["total_readings"] == 32
        assert entry["outbound_readings"] == 8
        assert entry["inbound_readings"] == 24
        assert entry["peak_outbound_mph"] == 155.3
        assert entry["peak_inbound_mph"] == 45.0
        assert entry["ball_speed_mph"] == 155.3
        assert entry["club_speed_mph"] == 103.2
        assert entry["spin_rpm"] == 2800
        assert entry["carry_yards"] == 265
        assert entry["latency_ms"] == 12.5
        assert len(entry["all_outbound_speeds"]) == 3
        assert len(entry["all_inbound_speeds"]) == 2

    def test_rejected_diagnostic_writes_reason(self, tmp_path):
        """Rejected trigger diagnostic should include reason."""
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_trigger_event(
            trigger_type="sound",
            accepted=False,
            reason="no_outbound_speed",
            response_bytes=32768,
            total_readings=12,
            outbound_readings=0,
            inbound_readings=12,
            peak_outbound_mph=0.0,
            peak_inbound_mph=42.1,
        )

        lines = logger.session_path.read_text().strip().split("\n")
        entry = json.loads(lines[-1])

        assert entry["type"] == "trigger_event"
        assert entry["accepted"] is False
        assert entry["reason"] == "no_outbound_speed"
        assert entry["outbound_readings"] == 0
        assert entry["peak_inbound_mph"] == 42.1
        # Shot fields should be None/null
        assert entry["ball_speed_mph"] is None
        assert entry["club_speed_mph"] is None

    def test_stats_tracking(self, tmp_path):
        """Stats should track accepted/rejected counts."""
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_trigger_event(trigger_type="sound", accepted=True, reason="accepted")
        logger.log_trigger_event(trigger_type="sound", accepted=False, reason="no_response")
        logger.log_trigger_event(trigger_type="sound", accepted=False, reason="no_outbound_speed")

        assert logger.stats["triggers_total"] == 3
        assert logger.stats["triggers_accepted"] == 1
        assert logger.stats["triggers_rejected"] == 2


class TestLogShot:
    """Tests for shot logging."""

    def test_shot_uses_detection_time_shot_number(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        shot = Shot(
            ball_speed_mph=150.0,
            club_speed_mph=100.0,
            timestamp=datetime.now(),
            club=ClubType.DRIVER,
            shot_number=7,
            impact_timestamp=1234.5,
        )
        logger.log_shot(shot)

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["shot_number"] == 7
        assert entry["impact_timestamp"] == 1234.5
        assert logger.stats["shots_detected"] == 1

    def test_shot_logs_spin_diagnostics(self, tmp_path):
        """Shot entries should preserve rejected-spin diagnostics."""
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        shot = Shot(
            ball_speed_mph=120.0,
            club_speed_mph=85.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_7,
            spin_snr=2.96,
            spin_peak_freq_hz=95.21484375,
            spin_seam_cycles=4.8,
            spin_candidates=[
                {
                    "rank": 1,
                    "rpm": 5713,
                    "snr": 2.96,
                    "relative_magnitude": 1.0,
                    "selected": True,
                }
            ],
            spin_phase_method="phase_residual",
            spin_phase_rpm=5713,
            spin_phase_snr=3.2,
            spin_phase_agreement_pct=2.1,
            spin_phase_confirmed=True,
            spin_rejection_reason="SNR too low (2.96, need 3.0)",
            launch_angle_vertical=12.3,
            launch_angle_horizontal=-1.2,
            launch_angle_confidence=0.8,
            launch_angle_vertical_confidence=0.8,
            launch_angle_horizontal_confidence=0.6,
            launch_angle_vertical_source="radar",
            launch_angle_horizontal_source="estimated",
            experimental_attack_angle_deg=-4.9,
            experimental_attack_angle_status="candidate_available",
            experimental_club_path_deg=5.8,
            experimental_club_path_status="rejected_phase_span",
            iwr6843_horizontal_deg=17.9,
            iwr6843_horizontal_confidence=0.8,
            experimental_camera_horizontal_deg=0.6,
            experimental_camera_horizontal_confidence=0.75,
            experimental_camera_horizontal_status="camera_assisted_high",
            experimental_camera_iwr_delta_deg=-17.3,
            impact_timestamp=1234567890.25,
        )
        logger.log_shot(shot)

        lines = logger.session_path.read_text().strip().split("\n")
        entry = json.loads(lines[-1])

        assert set(entry) == set(shot.to_dict()) | {"ts", "type", "shot_number"}
        assert entry["type"] == "shot_detected"
        assert entry["spin_rpm"] is None
        assert entry["spin_snr"] == 2.96
        assert entry["spin_candidate_rpm"] == pytest.approx(5712.890625)
        assert entry["spin_candidates"][0]["rpm"] == 5713
        assert entry["spin_candidates"][0]["selected"] is True
        assert entry["spin_phase_method"] == "phase_residual"
        assert entry["spin_phase_rpm"] == 5713
        assert entry["spin_phase_snr"] == 3.2
        assert entry["spin_phase_agreement_pct"] == 2.1
        assert entry["spin_phase_confirmed"] is True
        assert entry["spin_rejection_reason"] == "SNR too low (2.96, need 3.0)"
        assert entry["launch_angle_vertical_confidence"] == 0.8
        assert entry["launch_angle_horizontal_confidence"] == 0.6
        assert entry["launch_angle_vertical_source"] == "radar"
        assert entry["launch_angle_horizontal_source"] == "estimated"
        assert entry["experimental_attack_angle_deg"] == -4.9
        assert entry["experimental_attack_angle_status"] == "candidate_available"
        assert entry["experimental_club_path_deg"] == 5.8
        assert entry["experimental_club_path_status"] == "rejected_phase_span"
        assert entry["iwr6843_horizontal_deg"] == 17.9
        assert entry["iwr6843_horizontal_confidence"] == 0.8
        assert entry["experimental_camera_horizontal_deg"] == 0.6
        assert entry["experimental_camera_horizontal_confidence"] == 0.75
        assert entry["experimental_camera_horizontal_status"] == "camera_assisted_high"
        assert entry["experimental_camera_iwr_delta_deg"] == -17.3
        assert entry["impact_timestamp"] == 1234567890.25

    def test_shot_logs_experimental_club_status_without_candidate(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime.now(),
            club=ClubType.IRON_9,
            experimental_attack_angle_status="rejected_no_club_track",
            experimental_club_path_status="rejected_no_pre_impact_frames",
        )
        logger.log_shot(shot)

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["experimental_attack_angle_deg"] is None
        assert entry["experimental_attack_angle_status"] == "rejected_no_club_track"
        assert entry["experimental_club_path_deg"] is None
        assert entry["experimental_club_path_status"] == "rejected_no_pre_impact_frames"

    def test_rolling_buffer_capture_logs_trigger_timing(self, tmp_path):
        """Rolling-buffer captures should preserve host trigger timing fields."""
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_rolling_buffer_capture(
            shot_number=1,
            sample_time=100.0,
            trigger_time=100.068,
            i_samples=[2048] * 4,
            q_samples=[2048] * 4,
            first_byte_timestamp=1234567890.25,
            trigger_timestamp=1234567890.182,
            trigger_timestamp_source="ops_clock_sync",
            clock_sync_offset_s=1234567790.114,
            post_trigger_duration_ms=68.0,
        )

        lines = logger.session_path.read_text().strip().split("\n")
        entry = json.loads(lines[-1])

        assert entry["type"] == "rolling_buffer_capture"
        assert entry["first_byte_timestamp"] == 1234567890.25
        assert entry["trigger_timestamp"] == 1234567890.182
        assert entry["trigger_timestamp_source"] == "ops_clock_sync"
        assert entry["trigger_timestamp_from_first_byte"] == 1234567890.182
        assert entry["trigger_timestamp_delta_from_first_byte_ms"] == 0.0
        assert entry["clock_sync_offset_s"] == 1234567790.114
        assert entry["post_trigger_duration_ms"] == 68.0


class TestLogCameraCapture:
    """Tests for passive high-speed camera capture logging."""

    def test_camera_capture_writes_path_and_timing(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_camera_capture(
            shot_number=3,
            shot_timestamp=100.0,
            trigger_timestamp=100.012,
            capture_path="/tmp/camera_003",
            metadata={"frame_count": 48, "delivered_fps": 287.9},
        )

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["type"] == "camera_capture"
        assert entry["shot_number"] == 3
        assert entry["capture_path"] == "/tmp/camera_003"
        assert entry["trigger_delta_ms"] == pytest.approx(12.0)
        assert entry["metadata"]["frame_count"] == 48


class TestLogKld7Buffer:
    """Tests for the K-LD7 ring buffer logging method."""

    def test_kld7_buffer_logs_ball_and_club_angles(self, tmp_path):
        """Both ball_angle and club_angle should round-trip through the JSONL log.

        Regression: server.py used to compute club_angle AFTER calling
        log_kld7_buffer, so club_angle in every horizontal kld7_buffer log
        entry was always None even when shot.club_path_deg was populated
        downstream. This test guards the logger's end of the contract.
        """
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        ball = {
            "horizontal_deg": -3.5,
            "confidence": 0.82,
            "detection_class": "ball",
            "magnitude": 12.4,
            "num_frames": 3,
        }
        club = {
            "horizontal_deg": -2.1,
            "confidence": 0.65,
            "detection_class": "club",
            "magnitude": 8.7,
            "num_frames": 2,
        }
        logger.log_kld7_buffer(
            shot_number=1,
            shot_timestamp=1234567890.0,
            orientation="horizontal",
            buffer_frames=[
                {"timestamp": 1234567889.0, "has_radc": True},
                {"timestamp": 1234567889.05, "has_radc": True},
            ],
            ball_angle=ball,
            club_angle=club,
        )

        lines = logger.session_path.read_text().strip().split("\n")
        entry = json.loads(lines[-1])

        assert entry["type"] == "kld7_buffer"
        assert entry["orientation"] == "horizontal"
        assert entry["frame_count"] == 2
        assert entry["radc_frame_count"] == 2
        assert entry["ball_angle"] == ball
        assert entry["club_angle"] == club, (
            "club_angle must be preserved in the kld7_buffer log entry "
            "so offline analysis can correlate it with the ball angle."
        )

    def test_kld7_buffer_club_angle_optional(self, tmp_path):
        """Missing club_angle is allowed (e.g. shot before club_speed available)."""
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_kld7_buffer(
            shot_number=1,
            shot_timestamp=1.0,
            orientation="vertical",
            buffer_frames=[],
            ball_angle={
                "vertical_deg": 12.5,
                "confidence": 0.9,
                "detection_class": "ball",
                "magnitude": 15.0,
                "num_frames": 2,
            },
        )

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["ball_angle"]["vertical_deg"] == 12.5
        assert entry["club_angle"] is None


class TestLogIWR6843Capture:
    """TI logs retain raw-file linkage and all frozen estimator evidence."""

    def test_iwr6843_capture_round_trips_lcmf_measurement(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")
        measurement = {
            "estimator": "lcmf_v1",
            "launch_angle_deg": 17.4,
            "components_deg": {"channel_two8_deg": 14.1},
        }
        temperature_report = {
            "device_time_ms": 123456,
            "rx0_c": 42,
            "rx1_c": 43,
            "rx2_c": 44,
            "rx3_c": 45,
            "tx0_c": 46,
            "tx1_c": 47,
            "tx2_c": 48,
            "pm_c": 49,
            "dig0_c": 50,
            "dig1_c": 51,
        }

        logger.log_iwr6843_capture(
            shot_number=2,
            shot_timestamp=100.0,
            trigger_timestamp=100.012,
            capture_path="/tmp/iwr6843_002.l3dump",
            capture_bytes=786452,
            dump_duration_s=7.56,
            capture_error=None,
            ball_speed_mph=101.2,
            measurement=measurement,
            temperature_report=temperature_report,
        )

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["type"] == "iwr6843_capture"
        assert entry["shot_number"] == 2
        assert entry["trigger_delta_ms"] == 12.0
        assert entry["capture_bytes"] == 786452
        assert entry["ball_speed_source"] == "ops243"
        assert entry["measurement"] == measurement
        assert entry["temperature_report"] == temperature_report

    def test_iwr6843_capture_logs_club_path(self, tmp_path):
        """Club path evidence must be replayable from the session log alone."""
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_iwr6843_capture(
            shot_number=1,
            shot_timestamp=100.0,
            trigger_timestamp=100.002,
            capture_path="/tmp/x.l3dump",
            capture_bytes=549566,
            dump_duration_s=5.33,
            capture_error=None,
            ball_speed_mph=94.5,
            measurement={"status": "accepted", "track_span_s": 0.0334},
            club_path={"status": "accepted", "path_deg": 2.4, "confidence": 0.8},
        )

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["type"] == "iwr6843_capture"
        assert entry["club_path"]["path_deg"] == 2.4
        assert entry["measurement"]["track_span_s"] == 0.0334
        assert entry["temperature_report"] is None

    def test_iwr6843_capture_club_path_defaults_to_none(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_iwr6843_capture(
            shot_number=1,
            shot_timestamp=100.0,
            trigger_timestamp=None,
            capture_path=None,
            capture_bytes=0,
            dump_duration_s=None,
            capture_error="no capture",
            ball_speed_mph=94.5,
        )

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["club_path"] is None


class TestLogClockSync:
    """Tests for OPS clock-sync logging (H1 timing instrumentation)."""

    def _summary(self):
        return {
            "samples": 3,
            "valid_samples": 3,
            "best_offset_s": 1780000000.5,
            "best_read_latency_ms": 2.1,
            "offset_spread_ms": 0.8,
            "reads": [
                {
                    "radar_clock_s": 137.4,
                    "offset_s": 1780000000.5,
                    "read_latency_ms": 2.1,
                    "raw": '{"Clock":"137.4"}',
                },
            ],
        }

    def test_clock_sync_writes_entry(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        logger.log_clock_sync(device="ops243", port="/dev/ttyACM0", summary=self._summary())

        entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
        assert entry["type"] == "ops_clock_sync"
        assert entry["device"] == "ops243"
        assert entry["port"] == "/dev/ttyACM0"
        assert entry["best_offset_s"] == 1780000000.5
        assert entry["valid_samples"] == 3
        assert entry["reads"][0]["raw"] == '{"Clock":"137.4"}'

    def test_clock_sync_disabled_skips_write(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_clock_sync(device="ops243", port="x", summary=self._summary())
        assert logger.session_path is None


class TestSessionIdentity:
    """session_start must carry a globally unique ID and format version so
    cloud sync can dedupe sessions by content, not filename."""

    def _start_entry(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")
        logger.end_session()
        session_file = next(tmp_path.glob("session_*.jsonl"))
        with session_file.open() as handle:
            first = json.loads(handle.readline())
        return first

    def test_session_start_has_uuid_and_format_version(self, tmp_path):
        import uuid

        import openflight

        entry = self._start_entry(tmp_path)
        assert entry["type"] == "session_start"
        # Valid UUID4, distinct from the timestamp-based session_id
        parsed = uuid.UUID(entry["session_uuid"])
        assert parsed.version == 4
        assert entry["session_uuid"] != entry["session_id"]
        assert entry["format_version"] == 2
        assert entry["app_version"] == openflight.__version__

    def test_session_uuid_is_unique_per_session(self, tmp_path):
        first = self._start_entry(tmp_path / "a")
        second = self._start_entry(tmp_path / "b")
        assert first["session_uuid"] != second["session_uuid"]


def _start(tmp_path, **kwargs):
    logger = SessionLogger(log_dir=tmp_path, enabled=True)
    logger.start_session(mode="rolling-buffer", trigger_type="sound", **kwargs)
    return logger


def _last_entry(logger):
    lines = logger.session_path.read_text().strip().split("\n")
    return json.loads(lines[-1])


class TestLogConnection:
    def test_writes_device_port_baud(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_connection(device="ops243", port="/dev/ttyACM0", baud=115200)
        entry = _last_entry(logger)
        assert entry["type"] == "connection"
        assert entry["device"] == "ops243"
        assert entry["port"] == "/dev/ttyACM0"
        assert entry["baud"] == 115200

    def test_includes_firmware_when_provided(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_connection(device="ops243", port="/dev/ttyACM0", firmware="OPS243-A v2.1.0")
        entry = _last_entry(logger)
        assert entry["firmware"] == "OPS243-A v2.1.0"

    def test_omits_firmware_when_not_provided(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_connection(device="ops243", port="/dev/ttyACM0")
        entry = _last_entry(logger)
        assert "firmware" not in entry

    def test_includes_radc_available_when_provided(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_connection(device="ops243", port="/dev/ttyACM0", radc_available=True)
        entry = _last_entry(logger)
        assert entry["radc_available"] is True

    def test_omits_radc_available_when_none(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_connection(device="ops243", port="/dev/ttyACM0", radc_available=None)
        entry = _last_entry(logger)
        assert "radc_available" not in entry

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_connection(device="ops243", port="/dev/ttyACM0")
        assert logger.session_path is None


class TestLogAcceptedReading:
    def _reading(self, speed=105.0, direction=Direction.OUTBOUND, magnitude=0.85):
        return SpeedReading(speed=speed, direction=direction, magnitude=magnitude)

    def test_writes_reading_entry(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_accepted_reading(self._reading())
        entry = _last_entry(logger)
        assert entry["type"] == "reading_accepted"
        assert entry["speed"] == 105.0
        assert entry["magnitude"] == 0.85

    def test_increments_readings_accepted_stat(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_accepted_reading(self._reading())
        logger.log_accepted_reading(self._reading(speed=50.0))
        assert logger.stats["readings_accepted"] == 2

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_accepted_reading(self._reading())
        assert logger.stats["readings_accepted"] == 0


class TestLogShotOptionalFields:
    def _minimal_shot(self, logger):
        logger.log_shot(
            ball_speed_mph=130.0,
            club_speed_mph=90.0,
            smash_factor=1.44,
            estimated_carry_yards=220.0,
            club="driver",
            peak_magnitude=0.9,
            readings_count=5,
        )

    def test_angle_source_included_when_provided(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_shot(
            ball_speed_mph=130.0,
            club_speed_mph=90.0,
            smash_factor=1.44,
            estimated_carry_yards=220.0,
            club="driver",
            peak_magnitude=0.9,
            readings_count=5,
            angle_source="kld7",
        )
        entry = _last_entry(logger)
        assert entry["angle_source"] == "kld7"

    def test_angle_source_omitted_when_none(self, tmp_path):
        logger = _start(tmp_path)
        self._minimal_shot(logger)
        entry = _last_entry(logger)
        assert "angle_source" not in entry

    def test_club_angle_deg_included_when_provided(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_shot(
            ball_speed_mph=130.0,
            club_speed_mph=90.0,
            smash_factor=1.44,
            estimated_carry_yards=220.0,
            club="driver",
            peak_magnitude=0.9,
            readings_count=5,
            club_angle_deg=-2.5,
        )
        entry = _last_entry(logger)
        assert entry["club_angle_deg"] == -2.5

    def test_club_path_deg_included_when_provided(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_shot(
            ball_speed_mph=130.0,
            club_speed_mph=90.0,
            smash_factor=1.44,
            estimated_carry_yards=220.0,
            club="driver",
            peak_magnitude=0.9,
            readings_count=5,
            club_path_deg=3.1,
        )
        entry = _last_entry(logger)
        assert entry["club_path_deg"] == 3.1

    def test_spin_axis_deg_included_when_provided(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_shot(
            ball_speed_mph=130.0,
            club_speed_mph=90.0,
            smash_factor=1.44,
            estimated_carry_yards=220.0,
            club="driver",
            peak_magnitude=0.9,
            readings_count=5,
            spin_axis_deg=-5.0,
        )
        entry = _last_entry(logger)
        assert entry["spin_axis_deg"] == -5.0

    def test_pipeline_ms_included_when_provided(self, tmp_path):
        logger = _start(tmp_path)
        timing = {"spin": 12.4, "carry": 0.3}
        logger.log_shot(
            ball_speed_mph=130.0,
            club_speed_mph=90.0,
            smash_factor=1.44,
            estimated_carry_yards=220.0,
            club="driver",
            peak_magnitude=0.9,
            readings_count=5,
            pipeline_ms=timing,
        )
        entry = _last_entry(logger)
        assert entry["pipeline_ms"] == timing

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        self._minimal_shot(logger)
        assert logger.stats["shots_detected"] == 0


class TestLogCameraData:
    def test_writes_camera_entry(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_camera_data(
            shot_number=1,
            launch_angle_vertical=12.5,
            launch_angle_horizontal=-1.0,
            confidence=0.9,
            positions_tracked=4,
            launch_detected=True,
        )
        entry = _last_entry(logger)
        assert entry["type"] == "shot_camera"
        assert entry["shot_number"] == 1
        assert entry["launch_angle_vertical"] == 12.5
        assert entry["launch_angle_horizontal"] == -1.0
        assert entry["confidence"] == 0.9
        assert entry["positions_tracked"] == 4
        assert entry["launch_detected"] is True

    def test_accepts_none_angles(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_camera_data(
            shot_number=1,
            launch_angle_vertical=None,
            launch_angle_horizontal=None,
            confidence=None,
            positions_tracked=0,
            launch_detected=False,
        )
        entry = _last_entry(logger)
        assert entry["launch_angle_vertical"] is None
        assert entry["launch_detected"] is False

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_camera_data(
            shot_number=1,
            launch_angle_vertical=12.5,
            launch_angle_horizontal=None,
            confidence=None,
            positions_tracked=0,
            launch_detected=False,
        )
        assert logger.session_path is None


class TestLogConfigChange:
    def test_writes_config_entry_with_default_source(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_config_change({"min_speed": 35, "dc_mask": 15})
        entry = _last_entry(logger)
        assert entry["type"] == "config_change"
        assert entry["config"]["min_speed"] == 35
        assert entry["source"] == "user"

    def test_writes_custom_source(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_config_change({"mode": "rolling-buffer"}, source="setup_script")
        entry = _last_entry(logger)
        assert entry["source"] == "setup_script"

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_config_change({"min_speed": 35})
        assert logger.session_path is None


class TestLogSimSend:
    def test_writes_sim_send_entry(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_sim_send(
            target="gspro",
            shot_number=3,
            provenance={"ball_speed": "measured", "spin": "estimated"},
            values={"ball_speed": 130.0, "carry": 220.0},
        )
        entry = _last_entry(logger)
        assert entry["type"] == "sim_send"
        assert entry["target"] == "gspro"
        assert entry["shot_number"] == 3
        assert entry["provenance"]["spin"] == "estimated"
        assert entry["values"]["carry"] == 220.0

    def test_values_defaults_to_empty_dict_when_none(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_sim_send(
            target="gspro",
            shot_number=1,
            provenance={},
            values=None,
        )
        entry = _last_entry(logger)
        assert entry["values"] == {}

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_sim_send(target="gspro", shot_number=1, provenance={})
        assert logger.session_path is None


class TestLogSimStatus:
    def test_writes_sim_status_entry(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_sim_status(
            target="gspro",
            state="connected",
            host="192.168.1.60",
            port=921,
            message="ready",
            attempt=1,
            next_retry_in_s=0.0,
        )
        entry = _last_entry(logger)
        assert entry["type"] == "sim_status"
        assert entry["target"] == "gspro"
        assert entry["state"] == "connected"
        assert entry["host"] == "192.168.1.60"
        assert entry["port"] == 921
        assert entry["message"] == "ready"
        assert entry["attempt"] == 1
        assert entry["next_retry_in_s"] == 0.0

    def test_writes_retry_state(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_sim_status(
            target="gspro",
            state="retrying",
            attempt=3,
            next_retry_in_s=5.0,
        )
        entry = _last_entry(logger)
        assert entry["state"] == "retrying"
        assert entry["attempt"] == 3
        assert entry["next_retry_in_s"] == 5.0

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_sim_status(target="gspro", state="connected")
        assert logger.session_path is None


class TestLogSimPlayer:
    def test_writes_sim_player_entry(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_sim_player(target="gspro", handed="right", club="7-iron")
        entry = _last_entry(logger)
        assert entry["type"] == "sim_player"
        assert entry["target"] == "gspro"
        assert entry["handed"] == "right"
        assert entry["club"] == "7-iron"

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_sim_player(target="gspro", handed="right", club="driver")
        assert logger.session_path is None


class TestLogIQReading:
    def test_writes_iq_reading_entry(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_iq_reading(
            speed_mph=105.0,
            direction="outbound",
            magnitude=0.85,
            snr=12.3,
            peak_bin=42,
            cfar_validated=True,
            block_count=8,
        )
        entry = _last_entry(logger)
        assert entry["type"] == "iq_reading"
        assert entry["speed_mph"] == 105.0
        assert entry["direction"] == "outbound"
        assert entry["magnitude"] == 0.85
        assert entry["snr"] == 12.3
        assert entry["peak_bin"] == 42
        assert entry["cfar_validated"] is True
        assert entry["block_count"] == 8

    def test_cfar_not_validated(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_iq_reading(
            speed_mph=30.0,
            direction="inbound",
            magnitude=0.2,
            snr=2.1,
            peak_bin=10,
            cfar_validated=False,
            block_count=4,
        )
        entry = _last_entry(logger)
        assert entry["cfar_validated"] is False

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_iq_reading(
            speed_mph=100.0,
            direction="outbound",
            magnitude=0.8,
            snr=10.0,
            peak_bin=40,
            cfar_validated=True,
            block_count=6,
        )
        assert logger.session_path is None


class TestLogIQBlocks:
    def test_writes_iq_blocks_entry(self, tmp_path):
        logger = _start(tmp_path)
        blocks = [
            {"i_samples": [1, 2, 3], "q_samples": [4, 5, 6], "timestamp": 1.0},
            {"i_samples": [7, 8, 9], "q_samples": [10, 11, 12], "timestamp": 2.0},
        ]
        logger.log_iq_blocks(shot_number=1, blocks=blocks)
        entry = _last_entry(logger)
        assert entry["type"] == "iq_blocks"
        assert entry["shot_number"] == 1
        assert entry["block_count"] == 2
        assert len(entry["blocks"]) == 2

    def test_empty_blocks(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_iq_blocks(shot_number=2, blocks=[])
        entry = _last_entry(logger)
        assert entry["block_count"] == 0
        assert entry["blocks"] == []

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_iq_blocks(shot_number=1, blocks=[])
        assert logger.session_path is None


class TestLogTriggerEvent:
    def test_writes_accepted_trigger_event(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_trigger_event(
            trigger_type="sound-gpio",
            accepted=True,
            reason=None,
            peak_speed_mph=145.0,
            readings_count=12,
            latency_ms=8.5,
        )
        entry = _last_entry(logger)
        assert entry["type"] == "trigger_event"
        assert entry["trigger_type"] == "sound-gpio"
        assert entry["accepted"] is True
        assert entry["peak_speed_mph"] == 145.0
        assert entry["readings_count"] == 12
        assert entry["latency_ms"] == 8.5

    def test_writes_rejected_trigger_event(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_trigger_event(
            trigger_type="sound-gpio",
            accepted=False,
            reason="no_outbound_speed",
        )
        entry = _last_entry(logger)
        assert entry["accepted"] is False
        assert entry["reason"] == "no_outbound_speed"

    def test_increments_stats(self, tmp_path):
        logger = _start(tmp_path)
        logger.log_trigger_event(trigger_type="sound-gpio", accepted=True)
        logger.log_trigger_event(trigger_type="sound-gpio", accepted=False)
        logger.log_trigger_event(trigger_type="sound-gpio", accepted=False)
        assert logger.stats["triggers_total"] == 3
        assert logger.stats["triggers_accepted"] == 1
        assert logger.stats["triggers_rejected"] == 2

    def test_skipped_when_disabled(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.log_trigger_event(trigger_type="sound-gpio", accepted=True)
        assert logger.session_path is None


class TestProperties:
    def test_session_id_returns_timestamp_string(self, tmp_path):
        logger = _start(tmp_path)
        sid = logger.session_id
        assert sid is not None
        assert len(sid) == 15  # YYYYMMDD_HHMMSS

    def test_session_id_none_before_start(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        assert logger.session_id is None

    def test_raw_path_points_to_log_file(self, tmp_path):
        logger = _start(tmp_path)
        assert logger.raw_path is not None
        assert logger.raw_path.suffix == ".log"
        assert "radar_raw" in logger.raw_path.name

    def test_raw_path_none_before_start(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        assert logger.raw_path is None


class TestInitSessionLogger:
    def test_returns_session_logger_instance(self, tmp_path):
        logger = init_session_logger(log_dir=tmp_path, location="test", enabled=True)
        assert isinstance(logger, SessionLogger)

    def test_sets_global_logger(self, tmp_path):
        from openflight.session_logger import get_session_logger

        logger = init_session_logger(log_dir=tmp_path, enabled=True)
        assert get_session_logger() is logger

    def test_disabled_logger_creates_instance(self, tmp_path):
        logger = init_session_logger(log_dir=tmp_path, enabled=False)
        assert isinstance(logger, SessionLogger)
        assert not logger.enabled


class _ConcurrencyProbeStream:
    """Fake session file that detects overlapping writes deterministically.

    ``write`` widens its critical section with a short sleep, so if two
    threads are inside it at once (i.e. ``_write_entry`` is not serialized)
    the second one observes ``_active`` already set and records an overlap.
    The sleep releases the GIL, so with multiple writer threads and no lock
    the overlap is reproduced on every run rather than relying on a rare
    interleaving to surface.
    """

    def __init__(self):
        self.lines = []
        self.overlap_detected = False
        self.closed = False
        self._active = False

    def write(self, data):
        if self._active:
            self.overlap_detected = True
        self._active = True
        time.sleep(0.001)
        self.lines.append(data)
        self._active = False

    def flush(self):
        pass

    def close(self):
        self.closed = True


class TestWriteEntryThreadSafety:
    """Concurrency tests for the shared session-file writer.

    ``log_*`` methods are called from several threads at once (the OPS243
    capture thread, the K-LD7 stream thread, and Flask-SocketIO handlers).
    Without serialization, large entries' writes interleave and corrupt the
    JSONL replay corpus, and a write can race ``end_session`` closing the
    file.
    """

    def test_concurrent_writes_do_not_overlap_or_drop_entries(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        probe = _ConcurrencyProbeStream()
        logger._session_file = probe  # swap the real file for the probe

        threads_n = 8
        per_thread = 5

        def worker(idx):
            for seq in range(per_thread):
                logger._write_entry("probe", {"thread": idx, "seq": seq})

        threads = [threading.Thread(target=worker, args=(idx,)) for idx in range(threads_n)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        assert not any(thread.is_alive() for thread in threads)
        assert not probe.overlap_detected, (
            "Concurrent _write_entry calls overlapped inside the stream write; "
            "session JSONL lines can interleave and corrupt the replay corpus."
        )
        # Every entry was written exactly once and each line is intact JSON.
        assert len(probe.lines) == threads_n * per_thread
        for line in probe.lines:
            assert line.endswith("\n")
            json.loads(line)

    def test_end_session_does_not_close_during_an_active_write(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        in_write = threading.Event()
        let_write_finish = threading.Event()
        events = []

        class _BlockingFirstWriteStream:
            """Blocks the first write so a close can try to race it."""

            def __init__(self):
                self._first = True

            def write(self, data):
                if self._first:
                    self._first = False
                    in_write.set()
                    let_write_finish.wait(timeout=5)
                events.append("write")

            def flush(self):
                pass

            def close(self):
                events.append("close")

        logger._session_file = _BlockingFirstWriteStream()

        writer = threading.Thread(target=lambda: logger._write_entry("blocking", {}))
        writer.start()
        assert in_write.wait(timeout=5)  # writer is inside write(), holding the lock

        closer = threading.Thread(target=logger.end_session)
        closer.start()
        time.sleep(0.05)
        # The in-flight write holds the lock, so end_session must not have
        # closed the file yet. Without serialization it closes immediately.
        assert "close" not in events, "end_session closed the file during an active write"

        let_write_finish.set()
        writer.join(timeout=5)
        closer.join(timeout=5)

        # The close must land after the in-flight write completed.
        assert events[0] == "write"
        assert "close" in events
        assert events.index("close") == len(events) - 1


class TestKld7ImportWarning:
    def test_import_session_logger_does_not_emit_deprecation_warning(self):
        import importlib
        import warnings

        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter("always")
            import openflight.session_logger

            importlib.reload(openflight.session_logger)
        dep_warnings = [w for w in recorded if issubclass(w.category, DeprecationWarning)]
        assert not dep_warnings


def test_power_status_writes_structured_session_entry(tmp_path):
    logger = SessionLogger(log_dir=tmp_path, enabled=True)
    logger.start_session(mode="rolling-buffer", trigger_type="sound")

    logger.log_power_status(
        {
            "available": True,
            "state": "on_battery",
            "battery_percent": 42.5,
            "battery_voltage_v": 3.72,
            "external_power": False,
            "updated_at": "2026-08-15T12:00:00+00:00",
            "error": None,
        }
    )

    entry = json.loads(logger.session_path.read_text().strip().split("\n")[-1])
    assert entry["type"] == "power_status"
    assert entry["state"] == "on_battery"
    assert entry["battery_percent"] == 42.5
    assert entry["external_power"] is False


class TestLogRejectedCapture:
    """I/Q of triggers rejected as not a shot, kept for offline analysis."""

    @staticmethod
    def _log(logger, **overrides):
        fields = {
            "trigger_type": "sound",
            "reason": "no_outbound_speed",
            "sample_time": 100.0,
            "trigger_time": 100.068,
            "i_samples": [2048, 2050],
            "q_samples": [2047, 2049],
            "peak_outbound_mph": 12.5,
            "response_bytes": 32768,
        }
        fields.update(overrides)
        logger.log_rejected_capture(**fields)

    @staticmethod
    def _entries(logger, entry_type):
        lines = logger.session_path.read_text().strip().split("\n")
        return [e for e in map(json.loads, lines) if e["type"] == entry_type]

    def test_writes_its_own_entry_type_with_the_samples(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        self._log(logger)

        (entry,) = self._entries(logger, "rejected_capture")
        assert entry["trigger_type"] == "sound"
        assert entry["reason"] == "no_outbound_speed"
        assert entry["i_samples"] == [2048, 2050]
        assert entry["q_samples"] == [2047, 2049]
        assert entry["sample_count"] == 2
        assert entry["trigger_offset_ms"] == pytest.approx(68.0)
        assert entry["peak_outbound_mph"] == 12.5
        assert entry["response_bytes"] == 32768
        assert entry["rejected_index"] == 1
        assert self._entries(logger, "rolling_buffer_capture") == []

    def test_caps_the_entries_per_session_and_counts_the_rest(self, tmp_path, monkeypatch):
        monkeypatch.setattr(SessionLogger, "MAX_REJECTED_CAPTURES", 2)
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        for _ in range(5):
            self._log(logger)
        logger.end_session()

        assert [e["rejected_index"] for e in self._entries(logger, "rejected_capture")] == [1, 2]
        (end,) = self._entries(logger, "session_end")
        assert end["stats"]["rejected_captures_logged"] == 2
        assert end["stats"]["rejected_captures_skipped"] == 3

    def test_the_cap_restarts_with_each_session(self, tmp_path, monkeypatch):
        monkeypatch.setattr(SessionLogger, "MAX_REJECTED_CAPTURES", 1)
        logger = SessionLogger(log_dir=tmp_path, enabled=True)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")
        self._log(logger)
        self._log(logger)
        logger.end_session()
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        self._log(logger)

        assert len(self._entries(logger, "rejected_capture")) == 1

    def test_disabled_logger_writes_nothing(self, tmp_path):
        logger = SessionLogger(log_dir=tmp_path, enabled=False)
        logger.start_session(mode="rolling-buffer", trigger_type="sound")

        self._log(logger)

        assert list(tmp_path.iterdir()) == []
