"""Offline camera evidence, bounded retention and stopped-processing contracts."""

import hashlib
import json
import time
import zipfile
from dataclasses import replace
from types import SimpleNamespace

import inspection_camera
import numpy as np
import pytest
from inspection_camera import InspectionCamera

from openflight.camera.triggered_buffer import CameraFrame


def frame(sensor=1, *, host=None, value=7):
    return CameraFrame(
        image=np.full((4, 6), value, dtype=np.uint8),
        sensor_timestamp_ns=sensor,
        host_timestamp_ns=time.monotonic_ns() if host is None else host,
        exposure_us=301,
        analogue_gain=4.1,
        scaler_crop=(0, 0, 640, 400),
        frame_duration_us=3333,
        capture_mode={"settings": {"rotate_180": True}, "resolved_config": {"raw": "R8"}},
    )


class Camera:
    """Only this test runtime is owned; observation may never wait for frames."""

    def __init__(self, *, fail_start=False, fail_stop=False, empty=False):
        self._ring = SimpleNamespace(latest_frame=None)
        self.fail_start, self.fail_stop, self.empty = fail_start, fail_stop, empty
        self.stopped = False
        self.waits = 0

    def start(self):
        if self.fail_start:
            raise RuntimeError("camera missing")
        if not self.empty:
            self._ring.latest_frame = frame()

    def recent_frames(self, count, *, timeout_s):
        assert count == 1 and timeout_s <= 0.5
        self.waits += 1
        return [self._ring.latest_frame] if self._ring.latest_frame else []

    def stop(self):
        self.stopped = True
        if self.fail_stop:
            raise RuntimeError("camera still owned")


def make(tmp_path, camera=None, locator=None):
    camera = camera or Camera()
    calls = []

    def locate(image, box, outline, scale, *, anchor):
        assert camera.stopped
        assert box == [0, 0, 6, 4] and outline is scale is anchor is None
        calls.append(int(image[0, 0]))
        return {"in_box": [2, 2, 1], "outside": None}

    evidence = InspectionCamera(
        tmp_path, "session", "attempt", camera_factory=lambda: camera, locator=locator or locate
    )
    evidence.start()
    return evidence, camera, calls


def finish(evidence):
    evidence.stop()
    compact = evidence.finish()
    manifest = json.loads((evidence.folder / "manifest.json").read_text())
    return compact, manifest


def test_baseline_waiting_and_suffix_are_bounded_and_pixel_bound(tmp_path):
    evidence, camera, calls = make(tmp_path)
    original = camera._ring.latest_frame
    original.image[:] = 99
    original.capture_mode["settings"]["rotate_180"] = False
    camera._ring.latest_frame = frame(2, value=8)
    evidence.observe("place_ball", time.monotonic_ns())
    for index in range(3, 73):
        camera._ring.latest_frame = frame(index, value=index)
        evidence.observe("locked" if index == 72 else "place_ball", time.monotonic_ns())
    assert calls == [] and camera.waits == 1
    assert len(evidence.frames) == 32 and len(evidence.observations) == 64
    compact, manifest = finish(evidence)
    assert compact["status"] == "saved_unqualified" and compact["frames_saved"] == 34
    assert calls == [7, 8, 72]
    assert manifest["frames"][0]["capture_mode"]["settings"]["rotate_180"] is True
    assert manifest["counts"]["retention_dropped"] == 39
    assert manifest["first_waiting_observation"]["frame_id"] == "frame-0002"
    assert manifest["clock_domains"]["synchronized"] is False
    assert all(
        row["analysis"]["status"] in {"analyzed", "not_analyzed"} for row in manifest["frames"]
    )
    archive_path = evidence.folder / "frames.zip"
    assert hashlib.sha256(archive_path.read_bytes()).hexdigest() == manifest["archive"]["sha256"]
    with zipfile.ZipFile(archive_path) as archive:
        assert len(archive.namelist()) == 34
        for row in manifest["frames"]:
            raw = archive.read(row["raw_path"])
            assert hashlib.sha256(raw).hexdigest() == row["raw_sha256"]
            assert raw == (evidence.folder / row["raw_path"]).read_bytes()


@pytest.mark.parametrize(
    "kind", ["before_start", "after_observation", "nonmonotonic_sensor", "duplicate", "missing"]
)
def test_invalid_or_repeated_samples_do_not_relabel_raw_pixels(tmp_path, kind):
    evidence, camera, _ = make(tmp_path)
    endpoint = time.monotonic_ns()
    if kind == "before_start":
        camera._ring.latest_frame = frame(2, host=evidence.started_ns - 1)
    elif kind == "after_observation":
        camera._ring.latest_frame = frame(2, host=endpoint + 1)
    elif kind == "nonmonotonic_sensor":
        camera._ring.latest_frame = frame(0 + 1, host=endpoint)
        evidence.last_sensor = 2
    elif kind == "missing":
        camera._ring.latest_frame = None
    evidence.observe("locked", endpoint)
    assert evidence.lock_frame["status"] == kind
    assert len(evidence.frames) == 0
    compact, manifest = finish(evidence)
    assert compact["frames_saved"] == 1
    assert manifest["lock_observation"]["status"] == kind
    assert manifest["lock_observation"]["frame_id"] == (
        "frame-0001" if kind == "duplicate" else None
    )


def test_missing_waiting_boundary_stays_missing_and_lock_does_not_wait(tmp_path):
    evidence, camera, _ = make(tmp_path)
    camera._ring.latest_frame = None
    evidence.observe("place_ball", time.monotonic_ns())
    camera._ring.latest_frame = frame(2)
    evidence.observe("place_ball", time.monotonic_ns())
    evidence.observe("locked", time.monotonic_ns())
    assert camera.waits == 1 and evidence.first_waiting["status"] == "missing"
    _, manifest = finish(evidence)
    assert manifest["first_waiting_observation"]["frame_id"] is None


@pytest.mark.parametrize("failure", ["start", "empty", "stop", "pixels", "analysis", "write"])
def test_camera_failures_are_explicit_and_cleanup_is_always_attempted(
    tmp_path, monkeypatch, failure
):
    camera = Camera(
        fail_start=failure == "start", fail_stop=failure == "stop", empty=failure == "empty"
    )
    calls = []

    def broken(*_args, **_kwargs):
        calls.append(1)
        raise RuntimeError("worker unavailable")

    evidence, _, _ = make(tmp_path, camera, broken if failure == "analysis" else None)
    if failure == "pixels":
        camera._ring.latest_frame = replace(frame(2), image=None)
        evidence.observe("locked", time.monotonic_ns())
    if failure == "analysis":
        camera._ring.latest_frame = frame(2)
        evidence.observe("place_ball", time.monotonic_ns())
        camera._ring.latest_frame = frame(3)
        evidence.observe("locked", time.monotonic_ns())
    if failure == "write":
        monkeypatch.setattr(
            evidence, "_write", lambda *_args: (_ for _ in ()).throw(OSError("disk full"))
        )
    evidence.stop()
    compact = evidence.finish()
    assert camera.stopped
    assert compact["status"] == (
        "unavailable" if failure in {"start", "empty", "write"} else "incomplete"
    )
    assert compact["reason"]
    assert compact["cleanup_failed"] == (failure == "stop")
    if failure == "analysis":
        assert calls == [1]
        manifest = json.loads((evidence.folder / "manifest.json").read_text())
        assert manifest["frames"][0]["analysis"]["reason"] == "processing_failed"
        assert manifest["frames"][1]["analysis"]["status"] == "not_analyzed"


def test_no_analysis_if_radar_stop_is_uncertain(tmp_path):
    evidence, _, calls = make(tmp_path)
    evidence.stop()
    compact = evidence.finish(radar_stopped=False)
    assert calls == [] and compact["frames_saved"] == 1
    manifest = json.loads((evidence.folder / "manifest.json").read_text())
    assert manifest["frames"][0]["analysis"]["reason"] == "radar_stop_unverified"


def test_real_runtime_request_uses_private_nontriggering_settings(tmp_path, monkeypatch):
    from openflight.camera import capture_runtime

    camera = Camera()
    requested = {}

    def factory(**kwargs):
        requested.update(kwargs)
        kwargs["output_dir"].mkdir(parents=True)
        return camera

    monkeypatch.setattr(capture_runtime, "CameraCaptureRuntime", factory)
    evidence = InspectionCamera(tmp_path, "s", "a", locator=lambda *_args, **_kwargs: {})
    evidence.start()
    compact, _ = finish(evidence)
    settings = requested["settings"]
    assert (settings.width, settings.height, settings.fps, settings.exposure_us, settings.gain) == (
        640,
        400,
        300,
        300,
        4,
    )
    assert (
        settings.diagnostic_capture
        and not settings.auto_exposure
        and not requested["use_gpio_trigger"]
    )
    assert compact["frames_saved"] == 1


@pytest.mark.parametrize("failure", ["worker_close", "unexpected_analysis"])
def test_analysis_failure_never_loses_raw_artifacts(tmp_path, monkeypatch, failure):
    from openflight.camera import ball_at_address

    evidence, _, _ = make(tmp_path)
    if failure == "worker_close":

        class Worker:
            def locate(self, *_args, **_kwargs):
                return {"in_box": None, "outside": None}

            def close(self):
                raise RuntimeError("close failed")

        monkeypatch.setattr(ball_at_address, "LookWorker", Worker)
        evidence.locator = None
    else:

        def broken(_retained):
            raise RuntimeError("unexpected analysis failure")

        monkeypatch.setattr(evidence, "_analyze", broken)
    compact, manifest = finish(evidence)
    assert compact["frames_saved"] == 1 and compact["status"] == "incomplete"
    assert manifest["frames"][0]["raw_status"] == "saved"
    assert (evidence.folder / "frames.zip").is_file()


@pytest.mark.parametrize("failure", [None, "start", "stop", "analysis", "radar_stop", "export"])
def test_real_inspection_lifecycle_preserves_stop_export_and_lock(tmp_path, monkeypatch, failure):
    import ball_lock_inspection
    import tester_sync_session as session
    from test_joint_shot_clock import wire

    collector, port = wire(3)
    port.ball_state = "waiting"
    monkeypatch.setattr(inspection_camera.time, "monotonic_ns", collector.now)
    collector.diagnostic_binding = {"source_fingerprint": collector.context.build}
    monkeypatch.setattr(ball_lock_inspection, "eligible_binding", lambda _value: True)
    events = []

    class OwnedCamera(Camera):
        def start(self):
            events.append("camera_start")
            super().start()

        def stop(self):
            events.append("camera_stop")
            super().stop()

    camera = OwnedCamera(fail_start=failure == "start", fail_stop=failure == "stop")
    real_begin, real_finish, real_snapshot = collector.begin, collector.finish, collector.snapshot

    def begin():
        events.append("radar_begin")
        real_begin()

    def snapshot():
        state = real_snapshot()
        port.ball_state = "locked"
        if camera._ring.latest_frame is not None:
            camera._ring.latest_frame = frame(camera._ring.latest_frame.sensor_timestamp_ns + 1)
        return state

    def radar_finish():
        events.append("radar_stop")
        if failure == "radar_stop":
            raise RuntimeError("RF stop uncertain")
        real_finish()

    monkeypatch.setattr(collector, "begin", begin)
    monkeypatch.setattr(collector, "finish", radar_finish)
    monkeypatch.setattr(collector, "snapshot", snapshot)

    def locate(*_args, **_kwargs):
        events.append("analysis")
        assert camera.stopped and collector.state["stop_verified"]
        if failure == "analysis":
            raise RuntimeError("worker failed")
        return {"in_box": None, "outside": None}

    helpers = []

    def helper(*args):
        evidence = InspectionCamera(*args, camera_factory=lambda: camera, locator=locate)
        helpers.append(evidence)
        return evidence

    monkeypatch.setattr(inspection_camera, "InspectionCamera", helper)

    def export(*_args, **_kwargs):
        events.append("radar_export")
        assert camera.stopped and collector.state["stop_verified"]
        if failure == "export":
            raise OSError("export failed")
        return {"retained": True}

    monkeypatch.setattr(ball_lock_inspection, "capture_stopped_evidence", export)
    files = session.SessionFiles(tmp_path / "session")
    folder = files.folder / "attempt-001"
    if failure in {"radar_stop", "export"}:
        with pytest.raises((RuntimeError, OSError)):
            session.inspect_ball_lock(collector, files, folder)
        result = json.loads((folder / "RESULT.json").read_text())
    else:
        result = session.inspect_ball_lock(collector, files, folder)
    assert events[:2] == ["camera_start", "radar_begin"]
    assert events.index("radar_stop") < events.index("camera_stop")
    assert result["outcome"] == "host_observed_lock"
    if failure != "radar_stop":
        assert events.index("camera_stop") < events.index("radar_export")
        if failure != "export":
            assert result["evidence"] == {"retained": True}
    else:
        assert "radar_export" not in events and "analysis" not in events
    if failure == "stop":
        assert result["companion_error"] and result["camera_evidence"]["cleanup_failed"]
    if failure is None:
        manifest = json.loads((folder / "camera-evidence/manifest.json").read_text())
        assert manifest["first_waiting_observation"]["phase"] == "place_ball"
        assert manifest["first_waiting_observation"]["frame_id"]
        assert manifest["lock_observation"]["phase"] == "locked"
        assert sum(row["analysis"]["status"] == "analyzed" for row in manifest["frames"]) <= 3
    assert (folder / "iwr-exchanges.json").is_file()
