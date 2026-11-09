"""Manual snapshots use actual dump framing and retain the same stopped IWR owner."""

import hashlib
import json
from dataclasses import asdict
from types import SimpleNamespace

import numpy as np
import pytest
from manual_sensor_control import manual_attempt
from test_ops_camera_control import FakeRig
from tester_sync_session import SessionFiles

from openflight.iwr6843.dump import HEADER


class Port:
    def __init__(self, *, short=False):
        self.raw = HEADER.pack(b"ILD1", 1, 1, 1, 1, 1, 1, 0, 0, 0, 3000) + bytes(4)
        self.pending, self.writes, self.short = b"", [], short

    @property
    def in_waiting(self):
        return len(self.pending)

    def reset_input_buffer(self):
        assert not self.pending

    def write(self, data):
        self.writes.append(data)
        self.pending = self.raw + b"\nDone\nl3dump:/>"
        return len(data) - int(self.short)

    def read(self, size=1):
        chunk, self.pending = self.pending[:size], self.pending[size:]
        return chunk


class Collector:
    def __init__(self, actions, *, failure=None):
        self.actions, self.failure = actions, failure
        self.port = Port(short=failure == "short_write")
        self.rows, self.notice_rows, self.command_boundary = [], [], None
        self.failed, self.host_boot, self.generation, self.next_shot = False, "boot-1", 0, 1
        self.state = {"rf_start_attempted": False, "stop_verified": False}

    def begin(self):
        self.actions.append("RF-begin")
        self.state["rf_start_attempted"] = True
        self.generation += 1

    def snapshot(self):
        return {
            "capture": {"active": "1"},
            "trigger": {"enabled": "1" if self.failure == "enabled" else "0", "latched": "0"},
        }

    def read_raw_dump(self, radar):
        assert radar.ser.serial is self.port
        self.actions.append("IWR-dump")
        try:
            raw, timing = radar.read_dump_timed(timeout_s=0.1)
            if self.failure == "partial":
                raise SimplePartial(raw[:7])
            self.generation += 1
            return raw, {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "transfer_timing": asdict(timing),
            }
        except BaseException:
            self.failed = True
            raise

    def finish(self):
        if self.failed:
            return
        self.actions.append("RF-stop")
        if self.failure == "stop":
            raise RuntimeError("RF stop unverified")
        self.state["stop_verified"] = True


class SimplePartial(RuntimeError):
    def __init__(self, raw):
        super().__init__("partial dump")
        self.raw = raw


@pytest.mark.parametrize("label_kind", ["quiet", "real_shot", "dry_swing"])
def test_exported_manual_producer_is_reviewed_without_native_detection_grading(
    tmp_path, label_kind
):
    import shutil

    from openflight.camera.trigger_comparison import build_comparison
    from openflight.session_bundle import build_bundle, extract_bundle, validate_bundle

    sessions = tmp_path / "original"
    run = sessions / "tester/paired/run-01"
    folder = run / "native-sync/owner/attempt-001"
    folder.parent.mkdir(parents=True)
    rig = FakeRig(folder / "ops-camera")
    result = manual_attempt(
        Collector(rig.actions),
        SessionFiles(folder.parent, cooperative=True),
        folder,
        rig=rig,
        sleep=lambda _: None,
    )
    (run / "trigger-labels.json").write_text(
        json.dumps(
            [
                {
                    "id": "manual-label",
                    "kind": label_kind,
                    "attempts": ["native-sync/owner/attempt-001"],
                }
            ]
        )
    )
    bundle = build_bundle(sessions, "tester", viewer=None, provenance={})
    archive = sessions / bundle["path"]
    validate_bundle(archive)
    extracted = extract_bundle(archive, tmp_path / "extracted")
    exported = extracted / "tester/paired/run-01"
    shutil.rmtree(sessions)
    report = build_comparison(exported, exported.parent)
    item = report["attempts"][0]
    assert item["acquisition_kind"] == "manual_forced_snapshot"
    assert item["result"] == result
    assert item["ops_retained"] and item["iwr_retained"]
    assert item["camera_clips"][0]["facts"]
    assert item["ops_sample_coverage"] == [result["ops_camera_control"]["ops_summary"]]
    assert item["decision"]["reason"] == "manual_control_not_native_detection"
    assert not item["counterfactual_policy_decisions"]
    assert not item["full_sensor_association"] and not item["published"]
    assert item["observed_armed_ns"] is None
    assert all("software-requested" in row["timestamp_meaning"] for row in item["candidates"])
    assert report["counts"]["captured_attempts"] == 0
    assert report["counts"]["labelled_swings"] == 0
    assert report["counts"]["missed_labelled_real_shots"] == 0
    assert report["counts"]["labelled_false_captures"] == 0
    assert report["counts"]["manual_controls"] == 1


def test_manual_snapshot_uses_real_binary_reader_after_one_software_request(tmp_path):
    folder = tmp_path / "attempt-001"
    rig = FakeRig(folder / "ops-camera")
    collector = Collector(rig.actions)
    files = SessionFiles(tmp_path, cooperative=True)
    result = manual_attempt(collector, files, folder, rig=rig, sleep=lambda _: None)
    assert result["status"] == "manual_control_complete_unqualified"
    assert rig.actions.index("request") < rig.actions.index("IWR-dump") < rig.actions.index("close")
    assert rig.actions[0] == "RF-begin" and rig.actions[-1] == "RF-stop"
    assert collector.port.writes == [b"l3dump\n"]
    assert collector.generation == 2 and collector.next_shot == 1
    assert result["captured_shot"] is result["native_detection_tested"] is False
    assert result["iwr_held_record_used"] is result["iwr_result_clock_used"] is False
    assert result["physical_timing_qualified"] is False
    assert not list(folder.glob("iwr-held*")) and not list(folder.glob("iwr-clock*"))
    assert result["ops_camera_control"]["iwr_used"] is True
    assert files.state["attempts"][0]["control_type"] == "manual_forced_snapshot"
    assert (folder / "iwr-dump.bin").read_bytes() == collector.port.raw
    assert json.loads((folder / "RESULT.json").read_text()) == result


@pytest.mark.parametrize("invalid_clip", [False, True])
def test_consecutive_manual_producers_detach_borrowed_runtime_clips(tmp_path, invalid_clip):
    import shutil

    from openflight.camera.capture_runtime import CameraCaptureRuntime, SavedCameraCapture

    camera = CameraCaptureRuntime(output_dir=tmp_path / "owned/camera", use_gpio_trigger=False)
    settings = camera.settings
    collector = Collector([])
    files = SessionFiles(tmp_path, cooperative=True)

    class BorrowedRig(FakeRig):
        keep_camera = keep_radar = True

        def prepare(self):
            super().prepare()
            self.arm_id = self.folder.parent.name
            for path in self.folder.rglob("*.json*"):
                path.write_text(path.read_text().replace("arm-1", self.arm_id))
            original = self.camera
            self.camera = camera
            camera.ready_snapshot = original.ready_snapshot
            camera.settings = original.settings
            source = self.folder / "camera/clip-1"
            target = camera.output_dir / self.folder.parent.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), target)
            with np.load(target / "frames.npz") as arrays:
                values = dict(arrays)
            values["exposure_us"] = np.array([250, 260, 270])
            np.savez(target / "frames.npz", **values)
            if invalid_clip:
                (target / "frames.npz").write_bytes(b"invalid array")
            camera._captures.append(SavedCameraCapture(1, 1, 2, target, {}))

        def close(self):
            self.actions.append("close")

    for index in (1, 2):
        folder = tmp_path / f"attempt-{index:03d}"
        rig = BorrowedRig(folder / "ops-camera")
        result = manual_attempt(collector, files, folder, rig=rig, sleep=lambda _: None)
        assert result["captured_shot"] is False
        assert not result.get("companion_error")
        assert len(result["ops_camera_control"]["detached_camera_captures"]) == 1
        assert not camera._captures
        assert (folder / "ops-camera/camera" / folder.name / "frames.npz").exists()
    camera.settings = settings
    collector.begin()
    assert collector.next_shot == 1 and collector.generation == 5
    collector.finish()


def test_real_collector_disables_detector_and_advances_generation_without_a_shot(tmp_path):
    from test_joint_shot_clock import wire

    collector, port = wire()
    folder = tmp_path / "attempt-001"
    files = SessionFiles(tmp_path, cooperative=True)
    result = manual_attempt(
        collector, files, folder, rig=FakeRig(folder / "ops-camera"), sleep=lambda _: None
    )
    assert result["status"] == "manual_control_complete_unqualified"
    assert b"triggerCfg 32 1 0\n" in port.writes
    assert not any(row.startswith(b"triggerCfg") and row.endswith(b" 1\n") for row in port.writes)
    assert b"ball status\n" not in port.writes
    assert not any(row.startswith(b"triggerLog result") for row in port.writes)
    assert port.writes.count(b"l3dump\n") == port.writes.count(b"sensorStop\n") == 1
    assert collector.generation == 2 and collector.next_shot == 1
    collector.begin()
    assert collector.generation == 3 and collector.next_shot == 1
    collector.finish()


@pytest.mark.parametrize("failure", ["short_write", "partial", "enabled", "stop", "camera"])
def test_manual_failure_retains_partial_evidence_and_blocks_uncertain_continuation(
    tmp_path, failure
):
    folder = tmp_path / "attempt-001"
    rig = FakeRig(folder / "ops-camera", failure="cleanup" if failure == "camera" else None)
    collector = Collector(rig.actions, failure=failure)
    files = SessionFiles(tmp_path, cooperative=True)
    result = manual_attempt(collector, files, folder, rig=rig, sleep=lambda _: None)
    assert result["status"] == "manual_control_failed" and result["pause_requested"]
    assert result["errors"] and (folder / "RESULT.json").exists()
    if failure in {"short_write", "partial"}:
        assert "RF-stop" not in rig.actions
        assert result["companion_error"]
    if failure == "partial":
        assert (folder / "iwr-dump.partial.bin").read_bytes() == collector.port.raw[:7]
    if failure == "enabled":
        assert collector.port.writes == [] and "request" not in rig.actions


def test_session_wait_accepts_manual_only_at_normal_stopped_next(tmp_path, monkeypatch):
    files = SessionFiles(tmp_path, cooperative=True)
    files.state["mode"] = "capture"
    monkeypatch.setattr(files, "command", lambda: "manual")
    assert files.wait("next") == "manual"


def test_competing_ops_owner_refuses_before_rf_or_camera_construction(tmp_path, monkeypatch):
    import manual_sensor_control as manual

    collector = Collector([])
    files = SessionFiles(tmp_path, cooperative=True)

    def refuse():
        raise RuntimeError("OPS UART already owned")

    monkeypatch.setattr(manual, "require_unowned", refuse)
    monkeypatch.setattr(
        manual, "build_rig", lambda *_a: pytest.fail("camera/OPS construction entered")
    )
    result = manual_attempt(collector, files, tmp_path / "attempt-001")
    assert result["status"] == "manual_control_failed"
    assert collector.actions == [] and collector.port.writes == []
    assert result["iwr_used"] is False
    assert "OPS UART already owned" in result["errors"][0]["error"]


@pytest.mark.parametrize("interruption", ["stop", "end", "signal", "keyboard"])
def test_manual_interruptions_close_owned_sensors_and_preserve_termination(tmp_path, interruption):
    from tester_sync_session import AttemptStopped, SessionEnded

    folder = tmp_path / "attempt-001"
    rig = FakeRig(folder / "ops-camera")
    collector = Collector(rig.actions)
    files = SessionFiles(tmp_path, cooperative=True)
    calls = []

    def cancelled():
        calls.append(True)
        if len(calls) != 2:
            return False
        if interruption == "end":
            files.ending = True
            raise SessionEnded("operator ended session")
        if interruption == "stop":
            raise AttemptStopped("operator stopped attempt")
        if interruption == "signal":
            raise InterruptedError("SIGTERM handler")
        raise KeyboardInterrupt()

    files.cancelled = cancelled
    if interruption == "stop":
        result = manual_attempt(collector, files, folder, rig=rig, sleep=lambda _: None)
        assert result["pause_requested"] and not result["end_requested"]
    else:
        with pytest.raises(KeyboardInterrupt if interruption == "keyboard" else InterruptedError):
            manual_attempt(collector, files, folder, rig=rig, sleep=lambda _: None)
    assert "close" in rig.actions and rig.actions[-1] == "RF-stop"
    assert collector.port.writes == []
    assert (folder / "RESULT.json").exists()


def test_manual_then_normal_prepare_share_one_loaded_owner_and_preserve_planned_slot(
    tmp_path, monkeypatch
):
    from contextlib import contextmanager

    import manual_sensor_control as manual
    import tester_sync_session as session

    collector = SimpleNamespace()
    events, selections = [], iter(["manual", "next", "end"])

    @contextmanager
    def runtime(_package, files, **_options):
        events.append("open-owner")
        try:
            yield collector
        finally:
            files.state["resources_released"] = True

    def wait(_files, expected):
        assert expected == "next"
        selected = next(selections)
        if selected == "end":
            raise session.SessionEnded("done")
        return selected

    def manual_case(owner, files, _folder):
        assert owner is collector and files.state["planned_activity_index"] == 1
        events.append("manual")
        return {"status": "manual_control_complete_unqualified"}

    def normal_case(owner, files, _folder):
        assert owner is collector and files.state["planned_activity_index"] == 1
        events.append("normal")
        return {"status": "partial"}

    monkeypatch.setattr(session, "open_runtime", runtime)
    monkeypatch.setattr(session.SessionFiles, "wait", wait)
    monkeypatch.setattr(manual, "manual_attempt", manual_case)
    monkeypatch.setattr(session, "attempt", normal_case)
    session.run(tmp_path / "package", tmp_path / "session")
    assert events == ["open-owner", "manual", "normal"]
    assert json.loads((tmp_path / "session/status.json").read_text())["planned_activity_index"] == 2
