"""Known-answer evidence fixtures and device-free lifecycle checks."""

import base64
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import ops_camera_control as bench  # noqa: E402

from openflight.camera.triggered_buffer import CameraFrame, TriggeredFrameBuffer  # noqa: E402
from openflight.capture_trigger import CaptureRequest  # noqa: E402
from openflight.ops_capture_evidence import OpsCaptureEvidence  # noqa: E402


def rows(folder, name, values):
    (folder / name).write_text("".join(json.dumps(row) + "\n" for row in values))


def write_fixture(rig):
    folder = rig.folder
    raw = "\n".join(
        json.dumps({key: value})
        for key, value in {
            "sample_time": "10.000",
            "trigger_time": "10.026",
            "I": [2048] * 4096,
            "Q": [2049] * 4096,
        }.items()
    ).encode()
    (folder / "ops-response.raw").write_bytes(raw)
    rig.radar.last_hardware_capture_evidence = {
        "raw_capture_base64": base64.b64encode(raw).decode(),
        "raw_sha256": bench.dump_summary(raw, 6)["raw_sha256"],
        "raw_bytes_received": len(raw),
        "capture_id": "capture-1",
        "boot_id": "boot-1",
        "outcome": "capture",
        "error": None,
        "arm_command_error": None,
        "evidence_issues": [],
        "notifications": [],
        "armed_mono_ns": 200,
        "dump_start_mono_ns": 600,
        "software_trigger_command": {
            "started_mono_ns": 300,
            "write_return_mono_ns": 310,
            "flush_return_mono_ns": 320,
            "bytes_written": 3,
            "error": None,
        },
    }
    rows(
        folder, "ops-serial.jsonl", [{"type": "write", "bytes_base64": "UyEN", "written_bytes": 3}]
    )
    rows(
        folder,
        "ops-control.jsonl",
        [{"type": "software_control_capture_request", "outcome": "requested", "arm_id": "arm-1"}],
    )
    rows(
        folder,
        "gpio.jsonl",
        [
            {
                "type": "start",
                "schema": "openflight.ops-sync.v1",
                "event_clock": "monotonic",
                "boot_id": "boot-1",
                "initial_level": 0,
                "line_offset": 27,
                "mono_ns": 100,
            },
            {
                "type": "edge",
                "edge": "rising",
                "timestamp_ns": 400,
                "received_mono_ns": 410,
                "line_offset": 27,
                "line_seqno": 1,
                "global_seqno": 1,
            },
            {
                "type": "edge",
                "edge": "falling",
                "timestamp_ns": 500,
                "received_mono_ns": 510,
                "line_offset": 27,
                "line_seqno": 2,
                "global_seqno": 2,
            },
            {
                "type": "end",
                "mono_ns": 700,
                "edge_count": 2,
                "pending_at_end": False,
                "error": None,
            },
        ],
    )
    request = CaptureRequest(
        event_id="event-1",
        source="ops_requested_capture",
        boot_id="boot-1",
        arm_id="arm-1",
        kernel_mono_interval_ns=(400, 400),
        received_mono_ns=410,
        observer_wall_s=10.0,
    ).to_dict()
    rows(
        folder,
        "routing.jsonl",
        [
            {
                "request": request,
                "status": "dispatched",
                "consumers": {"camera": {"status": "accepted"}},
            }
        ],
    )
    clip = folder / "camera/clip-1"
    clip.mkdir(parents=True)
    (clip / "metadata.json").write_text(
        json.dumps(
            {
                "trigger_clocks": {
                    "capture_request": request,
                    "boottime_ns": 12,
                    "boottime_minus_monotonic_bounds_ns": [-398, -398],
                    "capture_event_boottime_interval_ns": [2, 2],
                },
                "frame_count": 3,
                "pre_trigger_frames": 2,
                "post_trigger_frames": 1,
                "tail_after_sensor_ns": 2,
                "post_tail_frames_by_sensor_timestamp": 1,
                "pre_trigger_frames_by_exposure": 3,
                "gap_count": 0,
            }
        )
    )
    np.savez(
        clip / "frames.npz",
        frames=np.zeros((3, 2, 2), dtype=np.uint8),
        sensor_timestamp_ns=np.array([1, 2, 3]),
        host_timestamp_ns=np.array([4, 5, 6]),
        exposure_us=np.array([300] * 3),
        analogue_gain=np.array([4.0] * 3),
        pre_trigger_count=np.int32(2),
        tail_after_sensor_ns=np.int64(2),
        capture_event_boottime_interval_ns=np.array([2, 2]),
        pre_trigger_count_by_capture_event=np.int32(2),
        pre_trigger_count_by_exposure=np.int32(3),
        trigger_boottime_ns=np.int64(12),
    )


class FakeRig:
    def __init__(self, folder, *, failure=None):
        self.folder, self.failure = folder, failure
        self.boot_id, self.arm_id = "boot-1", "arm-1"
        self.pre_trigger_segments, self.wait_s = 6, 4
        self.errors, self.actions = [], []
        self.closed = False
        self.radar = SimpleNamespace(last_hardware_capture_evidence=None)
        self.ops_capture_origin, self.native_capture = "software_control", True
        self.camera = SimpleNamespace(
            ready_snapshot=self.snapshot,
            settings=SimpleNamespace(
                pre_frames=2, post_frames=1, width=2, height=2, exposure_us=300, gain=4
            ),
        )
        self.capture_thread = SimpleNamespace(join=lambda _: None, is_alive=lambda: False)

    def snapshot(self):
        self.actions.append("snapshot")
        return {
            "running": not self.closed,
            "buffered_frames": 60,
            "required_pre_frames": 60,
            "latest_frame_age_s": 99 if self.failure == "warm" else 0.01,
        }

    def prepare(self):
        self.actions.append("prepare")
        self.folder.mkdir()
        write_fixture(self)
        if self.failure == "prepare":
            raise RuntimeError("camera owner already present")

    def start_wait(self):
        self.actions.append("wait")

    def request_software_control_capture(self):
        self.actions.append("request")
        if self.failure == "partial":
            self.radar.last_hardware_capture_evidence["raw_capture_base64"] = "cGFydGlhbA=="
            self.radar.last_hardware_capture_evidence["outcome"] = "error"
            raise RuntimeError("partial UART read")
        return self.failure != "refused"

    def close(self):
        self.actions.append("close")
        self.closed = True
        if self.failure == "cleanup":
            raise RuntimeError("camera close failed")


@pytest.fixture
def rig(tmp_path):
    value = FakeRig(tmp_path / "ops-camera")
    value.prepare()
    return value


def test_verifies_actual_arrays_and_unique_pulse_identity(rig):
    result = bench.verify(rig.folder, rig)
    assert result["ops_summary"]["sample_count"] == 4096
    assert result["gpio_audit"]["stream_issues"] == []
    assert result["gpio_audit"]["captures"][0]["status"] == "associated_unqualified"
    assert result["camera_evidence"]["status"] == "captured"
    assert result["capture_request"]["event_id"] == "event-1"


def test_actual_driver_evidence_finish_capture_outcome_verifies(rig, monkeypatch):
    import openflight.ops_capture_evidence as evidence_module

    monkeypatch.setattr(evidence_module, "boot_identity", lambda: rig.boot_id)
    evidence = OpsCaptureEvidence(
        {
            "command_started_mono_ns": 200,
            "command_completed_mono_ns": 250,
            "pre_trigger_segments": 6,
            "error": None,
        }
    )
    evidence.software_trigger_command = rig.radar.last_hardware_capture_evidence[
        "software_trigger_command"
    ]
    evidence.dump_chunk((rig.folder / "ops-response.raw").read_bytes())
    evidence.marker(0)
    evidence.marker_observed = 600
    rig.radar.last_hardware_capture_evidence = evidence.finish("capture")
    assert bench.verify(rig.folder, rig)["camera_evidence"]["status"] == "captured"


@pytest.mark.parametrize(
    "fault",
    [
        "raw",
        "partial",
        "pulse",
        "event",
        "boot",
        "source",
        "array",
        "sequence",
        "duplicate_write",
        "setup_pulse",
        "native",
        "evidence_issue",
        "refused_camera",
    ],
)
def test_rejects_mismatched_or_incomplete_evidence(rig, fault):
    folder = rig.folder
    evidence = rig.radar.last_hardware_capture_evidence
    if fault == "raw":
        (folder / "ops-response.raw").write_bytes(b"changed")
    elif fault == "partial":
        raw = b'{"I": [1]}'
        evidence["raw_capture_base64"] = base64.b64encode(raw).decode()
        (folder / "ops-response.raw").write_bytes(raw)
    elif fault in {"pulse", "source", "refused_camera"}:
        routing = bench.read_rows(folder, "routing.jsonl")
        if fault == "pulse":
            routing[0]["request"]["kernel_mono_interval_ns"] = [401, 401]
        elif fault == "source":
            routing[0]["request"]["source"] = "ops_speed_trigger"
        else:
            routing[0]["consumers"]["camera"]["status"] = "rejected"
        rows(folder, "routing.jsonl", routing)
    elif fault in {"event", "boot"}:
        path = folder / "camera/clip-1/metadata.json"
        metadata = json.loads(path.read_text())
        metadata["trigger_clocks"]["capture_request"][
            "event_id" if fault == "event" else "boot_id"
        ] = "wrong"
        path.write_text(json.dumps(metadata))
    elif fault == "array":
        np.savez(
            folder / "camera/clip-1/frames.npz",
            frames=np.zeros((1, 2, 2), dtype=np.uint8),
            sensor_timestamp_ns=np.array([1]),
            host_timestamp_ns=np.array([2]),
        )
    elif fault == "sequence":
        gpio = bench.read_rows(folder, "gpio.jsonl")
        gpio[2]["line_seqno"] = 3
        rows(folder, "gpio.jsonl", gpio)
    elif fault == "duplicate_write":
        serial = bench.read_rows(folder, "ops-serial.jsonl")
        rows(folder, "ops-serial.jsonl", serial * 2)
    elif fault == "setup_pulse":
        evidence["software_trigger_command"]["started_mono_ns"] = 450
    elif fault == "native":
        evidence["notifications"] = [{"raw_line": "native trigger"}]
    else:
        evidence["evidence_issues"] = ["raw_capture_truncated"]
    with pytest.raises((ValueError, KeyError)):
        bench.verify(folder, rig)


def test_lifecycle_waits_before_one_request_and_verifies_after_close(tmp_path):
    rig = FakeRig(tmp_path / "ops-camera")
    result = bench.run_control(tmp_path, rig)
    assert result["status"] == "complete"
    assert rig.actions == [
        "prepare",
        "snapshot",
        "wait",
        "request",
        "snapshot",
        "close",
        "snapshot",
    ]
    assert result["iwr_used"] is result["production_self_trigger"] is False
    assert result["physical_timing_qualified"] is False
    assert (rig.folder / "ops-uart.raw").read_bytes() == (
        rig.folder / "ops-response.raw"
    ).read_bytes()
    assert json.loads((tmp_path / "RESULT.json").read_text()) == result


@pytest.mark.parametrize("failure", ["prepare", "partial", "refused", "cleanup", "warm"])
def test_failures_always_close_and_preserve_result_and_partial_uart(tmp_path, failure):
    rig = FakeRig(tmp_path / "ops-camera", failure=failure)
    ticks = iter(range(100))
    result = bench.run_control(tmp_path, rig, now=lambda: next(ticks), sleep=lambda _: None)
    assert result["status"] == "failed"
    assert rig.actions[-2:] == ["close", "snapshot"]
    assert result["errors"]
    assert (tmp_path / "RESULT.json").exists()
    if failure == "partial":
        assert (rig.folder / "ops-uart.raw").read_bytes() == b"partial"
    if failure in {"prepare", "warm"}:
        assert "request" not in rig.actions
    if failure == "cleanup":
        assert result["errors"][0]["component"] == "cleanup"


def test_alive_camera_saver_after_close_fails_even_with_valid_clip(tmp_path):
    rig = FakeRig(tmp_path / "ops-camera")
    rig.camera._worker = SimpleNamespace(is_alive=lambda: True)
    result = bench.run_control(tmp_path, rig)
    assert result["status"] == "failed"
    assert result["cleanup"]["camera_worker_alive"] is True
    assert result["camera_evidence"]["status"] == "captured"


@pytest.mark.parametrize("fault", ["size", "pre_count", "exposure", "gain", "missing_controls"])
def test_saved_camera_profile_must_match_requested_profile(rig, fault):
    if fault == "size":
        rig.camera.settings.width = 3
    elif fault == "pre_count":
        rig.camera.settings.pre_frames = 3
    else:
        path = rig.folder / "camera/clip-1/frames.npz"
        with np.load(path) as saved:
            arrays = dict(saved)
        if fault == "missing_controls":
            del arrays["exposure_us"]
        else:
            arrays["exposure_us" if fault == "exposure" else "analogue_gain"][:] = 100
        np.savez(path, **arrays)
    with pytest.raises((ValueError, KeyError)):
        bench.verify(rig.folder, rig)


def test_sensor_line_quantization_uses_existing_control_tolerance(rig):
    path = rig.folder / "camera/clip-1/frames.npz"
    with np.load(path) as saved:
        arrays = dict(saved)
    arrays["exposure_us"][:] = 298
    np.savez(path, **arrays)
    assert bench.verify(rig.folder, rig)["camera_evidence"]["status"] == "captured"


@pytest.mark.parametrize("owner,service", [(0, 3), (2, 3), (1, 0), (1, 4)])
def test_ownership_guard_refuses_without_touching_iwr(owner, service):
    calls = []

    def run(argv, **_):
        calls.append(argv)
        return subprocess.CompletedProcess(
            argv,
            owner if argv[0] == "fuser" else service,
            stdout=b"" if argv[0] == "fuser" else b"inactive\n",
            stderr=b"",
        )

    with pytest.raises(RuntimeError):
        bench.require_unowned(run=run)
    assert calls == [["fuser", "/dev/ttyAMA0"], ["systemctl", "is-active", "openflight"]]


def test_default_cli_is_device_free_and_execute_needs_unique_output(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bench, "execute", lambda _: pytest.fail("hardware path entered"))
    assert bench.main([]) == 0
    preflight = json.loads(capsys.readouterr().out)
    assert preflight["devices_opened"] is False
    assert preflight["configuration_checked"] is True
    assert preflight["configuration_check"] == "structural_only"
    for argv in (["--execute"], ["--execute", "--output", str(tmp_path)]):
        with pytest.raises(SystemExit):
            bench.main(argv)


def test_missing_camera_configuration_refuses_device_free_preflight(tmp_path, monkeypatch):
    from openflight.camera import swing_exposure

    monkeypatch.setattr(swing_exposure, "DEFAULT_CONFIG_PATH", tmp_path / "missing.json")
    monkeypatch.setattr(bench, "execute", lambda _: pytest.fail("hardware path entered"))
    with pytest.raises(SystemExit):
        bench.main([])


def test_execute_checks_configuration_before_ownership_or_device_open(tmp_path, monkeypatch):
    from openflight.camera import swing_exposure

    monkeypatch.setattr(swing_exposure, "DEFAULT_CONFIG_PATH", tmp_path / "missing.json")
    monkeypatch.setattr(bench, "require_unowned", lambda: pytest.fail("ownership probe entered"))
    output = tmp_path / "refused"
    assert bench.execute(SimpleNamespace(output=output, wait_s=4)) == 1
    result = json.loads((output / "RESULT.json").read_text())
    assert result["status"] == "refused"
    assert "FileNotFoundError" in result["error"]


def test_request_waits_for_explicit_post_rearm_settle(tmp_path):
    rig = FakeRig(tmp_path / "ops-camera")
    elapsed = [0.0]
    request = rig.request_software_control_capture

    def settled_request():
        assert elapsed[0] >= 0.35
        return request()

    rig.request_software_control_capture = settled_request
    result = bench.run_control(
        tmp_path,
        rig,
        now=lambda: elapsed[0],
        sleep=lambda duration: elapsed.__setitem__(0, elapsed[0] + duration),
    )
    assert result["status"] == "complete"
    assert result["ops_rearm_settle"]["requested_s"] == 0.35
    assert result["ops_rearm_settle"]["completed_mono_s"] >= 0.35


def test_iwr_first_control_warms_camera_before_rf_and_requests_ops_after_iwr_write(tmp_path):
    rig = FakeRig(tmp_path / "ops-camera")

    def start_iwr():
        rig.actions.append("IWR-RF-start")
        return {"rf_start_ns": 123}

    def collect_first(request_ops):
        rig.actions.append("IWR-request-written")
        assert request_ops() is True
        return {"source": "real_manual_clock_request"}

    result = bench.run_control(
        tmp_path, rig, start_iwr=start_iwr, collect_iwr_first=collect_first, sleep=lambda _: None
    )
    assert result["status"] == "complete"
    assert rig.actions.index("snapshot") < rig.actions.index("IWR-RF-start")
    assert rig.actions.index("IWR-RF-start") < rig.actions.index("wait")
    assert rig.actions.index("IWR-request-written") < rig.actions.index("request")
    assert rig.actions.count("request") == 1 and result["iwr_used"] is True


def test_conflicting_collection_callbacks_refuse_before_any_device_open(tmp_path):
    rig = FakeRig(tmp_path / "ops-camera")
    with pytest.raises(ValueError, match="one IWR"):
        bench.run_control(
            tmp_path, rig, collect_iwr=lambda: None, collect_iwr_first=lambda _request: None
        )
    assert rig.actions == []


def test_timeout_without_response_file_reports_capture_outcome(rig):
    evidence = OpsCaptureEvidence(
        {"command_started_mono_ns": 200, "command_completed_mono_ns": 250, "error": None}
    )
    evidence.software_trigger_command = rig.radar.last_hardware_capture_evidence[
        "software_trigger_command"
    ]
    rig.radar.last_hardware_capture_evidence = evidence.finish("timeout")
    rig.native_capture = False
    rig.ops_capture_origin = None
    (rig.folder / "ops-response.raw").unlink()
    with pytest.raises(ValueError, match="timeout"):
        bench.verify(rig.folder, rig)


def late_frame_clip(rig):
    ring = TriggeredFrameBuffer(60, 45)
    for index in range(1, 61):
        ring.add_frame(CameraFrame(np.zeros((2, 2), dtype=np.uint8), index, index + 100, 300, 4.0))
    assert ring.trigger(410, sensor_timestamp_ns=62)
    for index in range(61, 108):
        ring.add_frame(CameraFrame(np.zeros((2, 2), dtype=np.uint8), index, index + 100, 300, 4.0))
    capture = ring.pop_capture()
    assert len(capture.frames) == 107
    assert capture.post_trigger_count == 47
    rig.camera.settings.pre_frames, rig.camera.settings.post_frames = 60, 45
    clip = rig.folder / "camera/clip-1"
    metadata = json.loads((clip / "metadata.json").read_text())
    metadata.update(
        frame_count=107,
        pre_trigger_frames=60,
        post_trigger_frames=47,
        tail_after_sensor_ns=62,
        post_tail_frames_by_sensor_timestamp=45,
        pre_trigger_frames_by_exposure=72,
    )
    metadata["trigger_clocks"].update(
        capture_event_boottime_interval_ns=[62, 62],
        boottime_minus_monotonic_bounds_ns=[-338, -338],
        boottime_ns=72,
    )
    (clip / "metadata.json").write_text(json.dumps(metadata))
    np.savez(
        clip / "frames.npz",
        frames=np.stack([frame.image for frame in capture.frames]),
        sensor_timestamp_ns=np.array([frame.sensor_timestamp_ns for frame in capture.frames]),
        host_timestamp_ns=np.array([frame.host_timestamp_ns for frame in capture.frames]),
        exposure_us=np.array([frame.exposure_us for frame in capture.frames]),
        analogue_gain=np.array([frame.analogue_gain for frame in capture.frames]),
        pre_trigger_count=np.int32(capture.pre_trigger_count),
        tail_after_sensor_ns=np.int64(capture.tail_after_sensor_ns),
        capture_event_boottime_interval_ns=np.array([62, 62]),
        pre_trigger_count_by_capture_event=np.int32(62),
        pre_trigger_count_by_exposure=np.int32(72),
        trigger_boottime_ns=np.int64(72),
    )


def test_real_buffer_retains_inflight_frames_before_exact_sensor_tail(rig):
    late_frame_clip(rig)
    result = bench.verify(rig.folder, rig)
    assert result["camera_evidence"]["saved_profile"]["frame_count"] == 107
    assert result["camera_evidence"]["saved_profile"]["post_tail_frames_by_sensor_timestamp"] == 45


@pytest.mark.parametrize(
    "fault",
    [
        "short_tail",
        "falsified_cut",
        "count_mismatch",
        "tail_metadata",
        "tail_scalar",
        "event_pre_count",
    ],
)
def test_late_frame_clip_still_requires_exact_sensor_tail_and_consistent_evidence(rig, fault):
    late_frame_clip(rig)
    clip = rig.folder / "camera/clip-1"
    metadata = json.loads((clip / "metadata.json").read_text())
    with np.load(clip / "frames.npz") as saved:
        arrays = dict(saved)
    if fault == "short_tail":
        for key, value in arrays.items():
            if np.shape(value) and np.shape(value)[0] == 107:
                arrays[key] = value[:-1]
        metadata.update(
            frame_count=106, post_trigger_frames=46, post_tail_frames_by_sensor_timestamp=44
        )
    elif fault == "falsified_cut":
        metadata["tail_after_sensor_ns"] = 63
        metadata["trigger_clocks"]["capture_event_boottime_interval_ns"] = [63, 63]
        arrays["tail_after_sensor_ns"] = np.int64(63)
        arrays["capture_event_boottime_interval_ns"] = np.array([63, 63])
    elif fault == "count_mismatch":
        metadata["frame_count"] = 108
    elif fault == "tail_metadata":
        metadata["post_tail_frames_by_sensor_timestamp"] = 44
    elif fault == "tail_scalar":
        arrays["tail_after_sensor_ns"] = np.int64(63)
    else:
        arrays["pre_trigger_count_by_capture_event"] = np.int32(60)
    (clip / "metadata.json").write_text(json.dumps(metadata))
    np.savez(clip / "frames.npz", **arrays)
    with pytest.raises(ValueError):
        bench.verify(rig.folder, rig)
