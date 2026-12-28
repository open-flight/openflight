"""The debug panel's data as the server sends it: the per-shot diagnostics on
``debug_shot`` and the per-radar settings on ``trigger_status``."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from iwr6843_fakes import FakeIWRRuntime

from openflight import server as server_module
from openflight.clubs import ClubType
from openflight.iwr6843.outward_line import OutwardVerdict
from openflight.launch_monitor import Shot
from openflight.ops243 import OPS243Radar
from openflight.rolling_buffer import RollingBufferMonitor
from openflight.rolling_buffer.multitaper import clipped_iq_fraction, repair_clipped_iq
from openflight.rolling_buffer.types import (
    ImpactEstimate,
    IQCapture,
    ProcessedCapture,
    SpeedTimeline,
)


def _rows(diagnostics: dict) -> dict:
    return {row["key"]: row for row in diagnostics["rows"]}


class TestDebugShotEvent:
    @pytest.fixture(autouse=True)
    def _isolate(self, monkeypatch):
        server_module._reset_shot_sequence()
        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "kld7_vertical", None)
        monkeypatch.setattr(server_module, "kld7_horizontal", None)
        monkeypatch.setattr(server_module, "camera_capture_runtime", None)
        monkeypatch.setattr(server_module, "ball_speed_correction_enabled", False)
        monkeypatch.setattr(server_module, "calculated_spin_enabled", False)
        monkeypatch.setattr(server_module, "debug_log_file", None)
        monkeypatch.setattr(server_module, "sim_connectors", [])
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        self.emitted = []
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload=None, **_kwargs: self.emitted.append((event, payload)),
        )

    def _debug_shots(self) -> list[dict]:
        return [payload for event, payload in self.emitted if event == "debug_shot"]

    @staticmethod
    def _shot(**fields) -> Shot:
        return Shot(
            ball_speed_mph=96.0,
            club_speed_mph=91.5,
            timestamp=datetime(2026, 12, 25, 11, 0, 0),
            impact_timestamp=100.0,
            club=ClubType.IRON_7,
            mode="rolling-buffer",
            **fields,
        )

    def test_debug_shot_carries_the_diagnostics(self, monkeypatch):
        monkeypatch.setattr(server_module, "debug_mode", True)
        shot = self._shot(
            ops_capture_debug={
                "impact_offset_from_trigger_ms": 41.3,
                "impact_source": "ops_transition",
                "impact_reason": "club_to_ball_transition",
                "clipped_fraction": 0.02,
            },
            iwr6843_capture_debug={
                "fire_record": {"valid": True, "source": "leave", "cause": "none"},
                "no_ball": {
                    "verdict": {"ready": True, "no_ball": True, "score_db": 1.4, "line_why": "few"},
                    "ops_ball_fits": True,
                    "practice_swing": False,
                },
                "measurement": {"status": "rejected_track_quality", "launch_angle_deg": None},
            },
        )

        server_module._finalize_shot_detected(shot, emit_event="shot")

        (entry,) = self._debug_shots()
        json.dumps(entry, allow_nan=False)
        assert entry["radar"]["ball_speed_mph"] == 96.0
        rows = _rows(entry["diagnostics"])
        assert rows["trigger_timing"]["summary"] == "early"
        assert rows["fire_rule"]["summary"] == "leave"
        assert rows["ball_seen"]["summary"] == "no ball seen"
        assert rows["launch_angle"]["summary"] == "estimated"
        assert rows["launch_angle"]["detail"] == "Pi estimator rejected_track_quality"
        assert rows["ops_clipping"]["summary"] == "2.0%"
        assert rows["smash"]["summary"] == "1.05"

    def test_a_shot_with_nothing_kept_still_gets_every_row(self, monkeypatch):
        monkeypatch.setattr(server_module, "debug_mode", True)

        server_module._finalize_shot_detected(self._shot(), emit_event="shot")

        (entry,) = self._debug_shots()
        rows = _rows(entry["diagnostics"])
        assert len(rows) == 7
        for key in ("trigger_timing", "fire_rule", "ball_seen", "board_verdict", "ops_clipping"):
            assert rows[key]["state"] == "unknown"
            assert rows[key]["summary"] is None

    def test_a_shot_with_a_saved_dump_announces_its_picture_and_builds_it_after(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(server_module, "debug_mode", True)
        dump = tmp_path / "shot.l3dump"
        tasks = []
        monkeypatch.setattr(
            server_module.socketio,
            "start_background_task",
            lambda target, *args: tasks.append((target, args)),
        )
        shot = self._shot(iwr6843_capture_debug={"dump_path": str(dump)})

        server_module._finalize_shot_detected(shot, emit_event="shot")

        (entry,) = self._debug_shots()
        assert entry["shot_view"] == {"state": "pending"}
        # Built on its own task, after the shot and its debug_shot are out.
        assert tasks == [(server_module._emit_debug_shot_view, (entry["timestamp"], str(dump)))]
        assert not [event for event, _ in self.emitted if event == "debug_shot_view"]

    def test_a_shot_without_a_dump_says_there_is_no_picture(self, monkeypatch):
        monkeypatch.setattr(server_module, "debug_mode", True)
        monkeypatch.setattr(
            server_module.socketio,
            "start_background_task",
            lambda *_args: pytest.fail("no picture to build"),
        )

        server_module._finalize_shot_detected(
            self._shot(iwr6843_capture_debug={"dump_path": None}), emit_event="shot"
        )
        server_module._finalize_shot_detected(self._shot(), emit_event="shot")

        assert [entry["shot_view"] for entry in self._debug_shots()] == [{"state": "none"}] * 2

    def test_a_mock_shot_draws_the_recording_it_was_given(self, monkeypatch, tmp_path):
        mock_shot = self._shot(iwr6843_capture_debug={"dump_path": "ignored"})
        mock_shot.mode = "mock"
        monkeypatch.setattr(server_module, "mock_iwr6843_dump", None)
        assert server_module._debug_shot_dump_path(mock_shot) is None

        recording = tmp_path / "recorded.l3dump"
        monkeypatch.setattr(server_module, "mock_iwr6843_dump", recording)
        assert server_module._debug_shot_dump_path(mock_shot) == str(recording)
        # A real shot never draws the mock recording.
        assert server_module._debug_shot_dump_path(self._shot()) is None

    def test_the_picture_is_sent_with_its_shots_timestamp(self, monkeypatch, tmp_path):
        from openflight.iwr6843 import shot_view

        dump = tmp_path / "shot.l3dump"
        dump.write_bytes(b"dump bytes")
        seen = {}

        def build(raw, **kwargs):
            seen["raw"], seen["kwargs"] = raw, kwargs
            return {"n_frames": 24}

        monkeypatch.setattr(shot_view, "build_shot_view", build)
        monkeypatch.setattr(server_module, "mock_mode", False)
        monkeypatch.setattr(
            server_module, "iwr6843_runtime_config", {"self_trigger": "triggerCfg 42 1 1"}
        )

        server_module._emit_debug_shot_view("2026-12-25T11:02:03", str(dump))

        assert self.emitted == [
            (
                "debug_shot_view",
                {"timestamp": "2026-12-25T11:02:03", "state": "ready", "view": {"n_frames": 24}},
            )
        ]
        assert seen["raw"] == b"dump bytes"
        assert seen["kwargs"] == {"iwr_config": {"self_trigger": "triggerCfg 42 1 1"}}

    def test_a_mock_picture_names_its_recording(self, monkeypatch, tmp_path):
        from openflight.iwr6843 import dump_viewer, shot_view
        from openflight.iwr6843.dump_viewer import ViewerOptions

        dump = tmp_path / "recorded.l3dump"
        dump.write_bytes(b"dump bytes")
        seen = {}

        def build(_raw, **kwargs):
            seen.update(kwargs)
            return {"n_frames": 24}

        def context(path):
            # What the dump viewer works out for a recording: its session log,
            # its own fire record and its folder's manifest.
            seen["context_for"] = path.name
            return {"session_file": None, "defaults": {"tee_bin": 41, "snr": 3.0}}

        monkeypatch.setattr(shot_view, "build_shot_view", build)
        monkeypatch.setattr(dump_viewer, "session_context", context)
        monkeypatch.setattr(server_module, "mock_mode", True)

        server_module._emit_debug_shot_view("2026-12-25T11:02:03", str(dump))

        ((_event, payload),) = self.emitted
        # The UI labels it: the picture is a recording, not the simulated shot.
        assert payload["recording"] == "recorded.l3dump"
        assert payload["state"] == "ready"
        # Replayed with the recording's own settings, as the dump viewer opens
        # it, never with this kiosk's.
        assert set(seen) == {"options", "context_for"}
        assert seen["context_for"] == "recorded.l3dump"
        assert isinstance(seen["options"], ViewerOptions)
        assert (seen["options"].tee_bin, seen["options"].snr) == (41, 3.0)

    def test_a_picture_that_cannot_be_built_is_sent_as_an_error(self, monkeypatch, tmp_path):
        monkeypatch.setattr(server_module, "mock_mode", False)

        server_module._emit_debug_shot_view("2026-12-25T11:02:03", str(tmp_path / "gone.l3dump"))
        bad = tmp_path / "bad.l3dump"
        bad.write_bytes(b"not a dump")
        server_module._emit_debug_shot_view("2026-12-25T11:02:09", str(bad))

        missing, broken = (payload for _event, payload in self.emitted)
        assert missing["state"] == broken["state"] == "error"
        assert missing["error"].startswith("FileNotFoundError")
        assert "view" not in missing and "view" not in broken
        assert broken["timestamp"] == "2026-12-25T11:02:09"

    def test_no_debug_shot_outside_debug_mode(self, monkeypatch):
        monkeypatch.setattr(server_module, "debug_mode", False)

        server_module._finalize_shot_detected(self._shot(), emit_event="shot")

        assert self._debug_shots() == []

    def test_the_debug_inputs_stay_off_the_shot_event(self, monkeypatch):
        monkeypatch.setattr(server_module, "debug_mode", True)
        shot = self._shot(ops_capture_debug={"impact_source": "ops_transition"})

        server_module._finalize_shot_detected(shot, emit_event="shot")

        (shot_event,) = [payload for event, payload in self.emitted if event == "shot"]
        assert "ops_capture_debug" not in shot_event["shot"]
        assert "iwr6843_capture_debug" not in shot_event["shot"]
        assert "ops_capture_debug" not in shot.to_dict()


class TestIwrCaptureDebug:
    def test_the_iwr_capture_is_kept_for_the_debug_panel(self, monkeypatch):
        verdict = OutwardVerdict(ready=True, no_ball=True, score_db=1.2, line_why="none")
        capture = SimpleNamespace(
            trigger_timestamp=100.01,
            path=None,
            raw=None,
            dump_duration_s=0.05,
            error=None,
            valid=False,
            onboard_only=True,
            sequence=1,
            fire_record={"valid": True, "source": "leave", "cause": "none"},
            outward=verdict,
        )
        measurement = SimpleNamespace(
            accepted=False, status="rejected_by_ball_tracker", angle_deg=None
        )
        runtime = FakeIWRRuntime(
            process_shot=lambda **_kwargs: SimpleNamespace(
                capture=capture, measurement=measurement, club_path=None, onboard=None
            )
        )
        monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(server_module.socketio, "emit", lambda *_args, **_kwargs: None)
        shot = Shot(
            ball_speed_mph=100.0,
            club_speed_mph=80.0,
            timestamp=datetime(2026, 12, 25, 11, 0, 0),
            impact_timestamp=100.0,
            club=ClubType.IRON_9,
        )

        server_module._process_iwr6843_angle(shot)

        kept = shot.iwr6843_capture_debug
        assert kept["fire_record"] == {"valid": True, "source": "leave", "cause": "none"}
        assert kept["no_ball"]["verdict"]["no_ball"] is True
        assert kept["no_ball"]["verdict"]["line_why"] == "none"
        assert kept["measurement"] == {
            "status": "rejected_by_ball_tracker",
            "launch_angle_deg": None,
        }
        rows = _rows(
            server_module.build_shot_diagnostics(server_module.shot_to_dict(shot), iwr=kept)
        )
        assert rows["fire_rule"]["state"] == "warn"
        assert rows["ball_seen"]["state"] == "bad"


class TestOpsCaptureDebug:
    @staticmethod
    def _capture(i_samples=None) -> IQCapture:
        return IQCapture(
            sample_time=100.0,
            trigger_time=100.068,
            i_samples=i_samples or [2048] * 16,
            q_samples=[2048] * 16,
            trigger_timestamp=1_800_000_000.0,
        )

    def test_create_shot_keeps_the_impact_offset_and_the_clipped_share(self):
        # Four of the 16 samples sit on the ADC rail.
        capture = self._capture(i_samples=[4095] * 4 + [2048] * 12)
        processed = ProcessedCapture(
            timeline=SpeedTimeline(readings=[], sample_rate_hz=937.5, capture=capture),
            ball_speed_mph=100.0,
            ball_timestamp_ms=110.0,
            club_speed_mph=75.0,
            capture=capture,
            impact=ImpactEstimate(
                timestamp_ms=108.0, source="ops_transition", reason="club_to_ball_transition"
            ),
        )
        monitor = RollingBufferMonitor(port=None, trigger_type="sound")

        shot = monitor._create_shot(processed)

        assert shot.ops_capture_debug == {
            "impact_offset_from_trigger_ms": pytest.approx(40.0),
            "impact_source": "ops_transition",
            "impact_reason": "club_to_ball_transition",
            "clipped_fraction": pytest.approx(0.25),
        }

    def test_create_shot_without_an_impact_estimate(self):
        capture = self._capture()
        processed = ProcessedCapture(
            timeline=SpeedTimeline(readings=[], sample_rate_hz=937.5, capture=capture),
            ball_speed_mph=100.0,
            ball_timestamp_ms=68.0,
            capture=capture,
        )
        monitor = RollingBufferMonitor(port=None, trigger_type="sound")

        shot = monitor._create_shot(processed)

        assert shot.ops_capture_debug == {
            "impact_offset_from_trigger_ms": None,
            "impact_source": None,
            "impact_reason": None,
            "clipped_fraction": 0.0,
        }

    def test_clipped_fraction_matches_the_repair(self):
        i_samples = [0, 5, 2048, 2048, 4090, 2048, 2048, 2048]
        q_samples = [2048, 2048, 2048, 4095, 2048, 2048, 2048, 2048]

        assert (
            clipped_iq_fraction(i_samples, q_samples) == repair_clipped_iq(i_samples, q_samples)[1]
        )
        assert clipped_iq_fraction(i_samples, q_samples) == pytest.approx(0.5)
        assert clipped_iq_fraction([], []) is None
        assert clipped_iq_fraction([1, 2], [1]) is None


class TestOpsRadarRemembersWhatItSent:
    @staticmethod
    def _radar(monkeypatch):
        sent = []
        radar = OPS243Radar(port=None)
        monkeypatch.setattr(radar, "_send_command", sent.append)
        return radar, sent

    def test_nothing_is_known_before_the_kiosk_sends_it(self):
        radar = OPS243Radar(port=None)

        assert radar.transmit_power_level is None
        assert radar.min_magnitude_filter is None

    def test_transmit_power_level(self, monkeypatch):
        radar, sent = self._radar(monkeypatch)

        radar.set_transmit_power(3)

        assert sent == ["P3"]
        assert radar.transmit_power_level == 3
        with pytest.raises(ValueError):
            radar.set_transmit_power(8)
        assert radar.transmit_power_level == 3

    def test_min_magnitude_filter_only_when_it_was_sent(self, monkeypatch):
        radar, sent = self._radar(monkeypatch)

        radar.set_magnitude_filter(min_mag=0)
        assert sent == []
        assert radar.min_magnitude_filter is None

        radar.set_magnitude_filter(min_mag=150)
        assert sent == ["M>150"]
        assert radar.min_magnitude_filter == 150


class TestTriggerStatusRadars:
    @pytest.fixture(autouse=True)
    def _isolate(self, monkeypatch):
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)

    def test_mock_mode_knows_no_radar_settings(self, monkeypatch):
        monkeypatch.setattr(server_module, "monitor", server_module.MockLaunchMonitor())
        monkeypatch.setattr(server_module, "mock_mode", True)
        monkeypatch.setattr(server_module, "iwr6843_runtime_config", {"enabled": False})

        status = server_module._get_trigger_status()

        json.dumps(status, allow_nan=False)
        assert status["mode"] == "mock"
        assert status["radars"]["ops243"] == {
            "connected": False,
            "port": None,
            "transmit_power": None,
            "min_magnitude": None,
            "pre_trigger_segments": None,
            "pre_trigger_ms": None,
            "sample_rate_ksps": None,
            "trigger_source": None,
        }
        assert status["radars"]["iwr6843"]["enabled"] is False
        assert status["radars"]["iwr6843"]["self_trigger"] is None

    def test_self_triggered_rolling_buffer_reports_both_radars(self, monkeypatch):
        monitor = RollingBufferMonitor(
            port="/dev/ttyAMA0", trigger_type="sound", pre_trigger_segments=16, source="iwr6843"
        )
        monkeypatch.setattr(monitor.radar, "_send_command", lambda _command: None)
        monitor.radar.set_transmit_power(3)
        monkeypatch.setattr(server_module, "monitor", monitor)
        monkeypatch.setattr(server_module, "mock_mode", False)
        monkeypatch.setattr(
            server_module,
            "iwr6843_runtime_config",
            {
                "enabled": True,
                "firmware": {"version": "1.0.6", "git": "abc1234", "variant": "l3", "built": "x"},
                "self_trigger": "triggerCfg 41 2.0 1",
                "tee_slant_range_m": 2.0,
                "ball_snr": None,
            },
        )

        status = server_module._get_trigger_status()

        json.dumps(status, allow_nan=False)
        assert status["radar_connected"] is True
        assert status["radars"]["ops243"] == {
            "connected": True,
            "port": "/dev/ttyAMA0",
            "transmit_power": 3,
            "min_magnitude": None,
            "pre_trigger_segments": 16,
            "pre_trigger_ms": pytest.approx(68.3, abs=0.05),
            "sample_rate_ksps": 30,
            "trigger_source": "iwr6843",
        }
        assert status["radars"]["iwr6843"]["self_trigger"] is True
        assert status["radars"]["iwr6843"]["self_trigger_bin"] == 41
        assert status["radars"]["iwr6843"]["self_trigger_snr"] == 2.0
        assert status["radars"]["iwr6843"]["tee_m"] == 2.0
        assert status["radars"]["iwr6843"]["firmware"] == "1.0.6"

    def test_a_radar_config_change_resends_the_trigger_status(self, monkeypatch):
        monitor = RollingBufferMonitor(port="/dev/ttyAMA0", trigger_type="sound")
        monkeypatch.setattr(monitor.radar, "_send_command", lambda _command: None)
        emitted = []
        monkeypatch.setattr(server_module, "monitor", monitor)
        monkeypatch.setattr(server_module, "mock_mode", False)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "iwr6843_runtime_config", {"enabled": False})
        monkeypatch.setattr(
            server_module,
            "radar_config",
            {"min_speed": 10, "max_speed": 220, "min_magnitude": 0, "transmit_power": 3},
        )
        monkeypatch.setattr(
            server_module.socketio,
            "emit",
            lambda event, payload=None, **_kwargs: emitted.append((event, payload)),
        )

        server_module.handle_set_radar_config({"transmit_power": 5, "min_magnitude": 200})

        events = dict(emitted)
        assert events["radar_config"]["transmit_power"] == 5
        assert events["trigger_status"]["radars"]["ops243"]["transmit_power"] == 5
        assert events["trigger_status"]["radars"]["ops243"]["min_magnitude"] == 200

    def test_start_monitor_takes_the_power_level_the_radar_was_given(self, monkeypatch):
        class ConnectedMonitor(server_module.MockLaunchMonitor):
            def connect(self):
                self.radar = SimpleNamespace(transmit_power_level=3)
                return super().connect()

        monkeypatch.setattr(server_module, "monitor", None)
        monkeypatch.setattr(server_module, "mock_mode", False)
        monkeypatch.setattr(server_module, "mock_swing_speed_mode", False)
        monkeypatch.setattr(server_module, "debug_mode", False)
        monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
        monkeypatch.setattr(
            server_module,
            "radar_config",
            {"min_speed": 10, "max_speed": 220, "min_magnitude": 0, "transmit_power": 0},
        )
        monkeypatch.setattr(server_module, "MockLaunchMonitor", ConnectedMonitor)

        server_module.start_monitor(mock=True, trigger_type="sound")
        try:
            assert server_module.radar_config["transmit_power"] == 3
        finally:
            server_module.stop_monitor()
