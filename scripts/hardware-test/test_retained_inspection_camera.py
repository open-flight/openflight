"""Fake-only camera observer tests; importing/running this file opens no device."""

import hashlib
import json
import sys
import threading
import time
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from inspection_camera import InspectionCamera  # noqa: E402
from retained_inspection_camera import RetainedInspectionCompanion  # noqa: E402


class FakeCamera:
    def __init__(self, *, failed=False, stalled=False):
        self.failed = failed
        self.stalled = stalled
        self.stopped = False
        self.started = False
        self.sequence = 0
        self.frame = None
        self.level = 128
        self._ring = self

    def start(self):
        self.started = True
        if self.failed:
            raise RuntimeError("fake start failure")
        self._publish_frame()

    def recent_frames(self, *_args, **_kwargs):
        return []

    @property
    def latest_frame(self):
        delivered = self.frame
        if not self.stalled:
            self._publish_frame()
        return delivered

    def _publish_frame(self):
        self.sequence += 1
        self.frame = SimpleNamespace(
            sensor_timestamp_ns=self.sequence,
            host_timestamp_ns=time.monotonic_ns(),
            image=np.full((4, 6), self.level, dtype=np.uint8),
            capture_mode={"settings": {}},
            exposure_us=300,
            analogue_gain=4,
            scaler_crop=None,
            frame_duration_us=3333,
        )

    def stop(self):
        self.stopped = True


def test_fake_frame_is_delivered_before_observation_with_precise_clock(tmp_path, monkeypatch):
    ticks = iter(range(1_000_000, 2_000_000, 100))
    monkeypatch.setattr(time, "monotonic_ns", lambda: next(ticks))
    camera = InspectionCamera(tmp_path, "session", "attempt", camera_factory=FakeCamera)
    try:
        camera.start()
        assert camera.baseline is not None, list(camera.observations)
        metadata = camera.baseline[0]
        assert metadata["host_callback_monotonic_ns"] < metadata["host_observed_monotonic_ns"]
    finally:
        camera.stop()


def test_dark_preview_withholds_prepare_then_recovers_without_radar_command(rig):
    companion = rig.create()
    companion.start()
    wait_for(lambda: companion.snapshot()["next_ready"])
    rig.cameras[0].level = 7
    companion.last_preview_at = None
    wait_for(lambda: companion.snapshot().get("preview", {}).get("status") == "too_dark")
    assert companion.snapshot()["next_ready"] is False
    with pytest.raises(RuntimeError):
        companion.reserve_next(rig.session_id, "next-five")
    rig.cameras[0].level = 128
    companion.last_preview_at = None
    wait_for(lambda: companion.snapshot()["next_ready"])
    pixels, metadata = companion.preview()
    assert pixels.startswith(b"\x89PNG\r\n\x1a\n")
    assert metadata["status"] == "visible" and metadata["p50"] == 128


def test_saturated_preview_withholds_prepare_and_does_not_mutate_pixels(rig):
    companion = rig.create()
    companion.start()
    wait_for(lambda: companion.snapshot()["next_ready"])
    rig.cameras[0].level = 255
    companion.last_preview_at = None
    wait_for(lambda: companion.snapshot().get("preview", {}).get("status") == "saturated")
    assert companion.snapshot()["next_ready"] is False
    _, metadata = companion.preview()
    assert metadata["p99"] == 255
    assert companion.camera.frames[-1][1].min() == 255


def test_prepare_rechecks_new_baseline_even_when_cached_preview_was_bright(rig):
    companion = rig.create()
    companion.start()
    wait_for(lambda: companion.snapshot()["next_ready"])
    rig.cameras[0].level = 7
    rig.cameras[0]._publish_frame()
    companion.last_preview_at = time.monotonic()
    with pytest.raises(RuntimeError, match="visibility"):
        companion.reserve_next(rig.session_id, "next-five")
    assert companion.reservation is None


@pytest.mark.parametrize("blocked", ["factory", "preview"])
def test_start_discards_old_preview_and_waits_for_new_visibility(rig, monkeypatch, blocked):
    companion = rig.create()
    old_metadata = {"frame_id": "old-camera", "status": "visible"}
    companion.preview_image, companion.preview_metadata = b"old-png", old_metadata
    companion.view["preview"] = old_metadata
    entered, release = threading.Event(), threading.Event()
    original = companion.camera_factory if blocked == "factory" else companion._update_preview

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(2)
        return original(*args, **kwargs)

    monkeypatch.setattr(
        companion, "camera_factory" if blocked == "factory" else "_update_preview", delayed
    )
    companion.start()
    try:
        assert entered.wait(2)
        assert companion.snapshot()["next_ready"] is False
        assert companion.preview() is None
        assert "preview" not in companion.snapshot()
    finally:
        release.set()
    wait_for(lambda: companion.snapshot()["next_ready"])


def test_companion_requests_private_stationary_camera_settings(rig, monkeypatch):
    from openflight.camera import capture_runtime

    requested = {}

    def factory(**kwargs):
        requested.update(kwargs)
        return FakeCamera()

    monkeypatch.setattr(capture_runtime, "CameraCaptureRuntime", factory)
    companion = rig.create()
    companion.camera_factory = None
    ready(companion)
    settings = requested["settings"]
    assert (
        settings.width,
        settings.height,
        settings.fps,
        settings.exposure_us,
        settings.gain,
    ) == (640, 400, 30, 10000, 4)
    assert settings.diagnostic_capture and not settings.auto_exposure
    assert requested["use_gpio_trigger"] is False


def wait_for(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.005)
    raise AssertionError("Fake observer did not reach expected state")


@pytest.fixture
def rig(tmp_path):
    session_id = "a" * 32
    session = tmp_path / session_id
    session.mkdir()
    state = {
        "session_id": session_id,
        "mode": "ball_lock_inspection",
        "diagnostic": True,
        "cooperative_control": True,
        "resources_released": False,
        "phase": "next",
        "phase_token": "next-five",
        "attempt_number": 5,
        "updated_mono_ns": time.monotonic_ns(),
        "attempts": [
            {"attempt_id": f"{number:032x}", "name": f"attempt-{number:03d}"}
            for number in range(1, 5)
        ],
    }
    job = {"action": "internal_sync", "state": "running", "started_at": "fixed-start"}
    cameras, analyses = [], []

    def publish(**fields):
        state.update(fields, updated_mono_ns=time.monotonic_ns())
        temporary = session / "status.tmp"
        temporary.write_text(json.dumps(state), encoding="utf-8")
        for attempt in range(100):
            try:
                temporary.replace(session / "status.json")
                break
            except PermissionError:
                if attempt == 99:
                    raise
                time.sleep(0.001)

    publish()

    def camera_factory():
        camera = FakeCamera()
        cameras.append(camera)
        return camera

    def locate(*_args, **_kwargs):
        assert cameras[-1].stopped
        analyses.append(True)
        return {"status": "unqualified"}

    def owner():
        return {**deepcopy(state), "job": deepcopy(job)}

    companions = []

    def create(**kwargs):
        companion = RetainedInspectionCompanion(
            session,
            tmp_path / f"observer-{len(companions)}",
            session_id,
            owner_status_reader=owner,
            camera_factory=camera_factory,
            locator=locate,
            poll_s=0.01,
            baseline_timeout_s=0.1,
            owner_check_s=0.05,
            lease_dir=tmp_path / "camera-lease",
            **kwargs,
        )
        companions.append(companion)
        return companion

    def result(**fields):
        value = {
            "session_id": session_id,
            "session_path": str(session),
            "name": "attempt-005",
            "attempt_id": "b" * 32,
            "diagnostic": True,
            "captured_shot": False,
            "status": "diagnostic_saved_unqualified",
            "outcome": "host_observed_lock",
            "first_locked_host_observation_monotonic_ns": time.monotonic_ns(),
            "iwr_lifecycle": {"stop_verified": True, "stop_acknowledged": True},
        }
        value.update(fields)
        folder = session / "attempt-005"
        folder.mkdir(exist_ok=True)
        (folder / "RESULT.json").write_text(json.dumps(value), encoding="utf-8")
        return value

    yield SimpleNamespace(
        create=create,
        state=state,
        session=session,
        session_id=session_id,
        publish=publish,
        result=result,
        cameras=cameras,
        analyses=analyses,
        job=job,
    )
    for companion in companions:
        companion.close()


def ready(companion):
    companion.start()
    wait_for(lambda: companion.snapshot()["next_ready"])


def reserve(companion, rig):
    reservation = companion.reserve_next(rig.session_id, rig.state["phase_token"])
    companion.note_next_result("accepted")
    return reservation


def manifest(companion, attempt=5):
    return json.loads(
        (companion.output_dir / f"attempt-{attempt:03d}/camera-evidence/manifest.json").read_text()
    )


def test_close_is_camera_only_and_preserves_all_original_bytes(rig):
    companion = rig.create()
    original = (rig.session / "status.json").read_bytes()
    ready(companion)
    companion.close()
    assert rig.cameras[0].stopped
    assert not rig.analyses
    assert (rig.session / "status.json").read_bytes() == original
    assert sorted(path.name for path in rig.session.iterdir()) == ["status.json"]
    saved = manifest(companion)
    assert saved["attempt_id"] is None
    assert saved["observer_provenance"]["original_result_sha256"] is None
    assert saved["radar_stop_verified"] is False


def test_next_pins_new_baseline_and_does_not_submit_any_original_command(rig):
    companion = rig.create()
    ready(companion)
    initial = companion.camera.baseline[0]["frame_id"]
    reserved = companion.reserve_next(rig.session_id, "next-five")
    assert reserved["baseline_frame_id"] != initial
    assert companion.snapshot()["state"] == "reserved"
    assert not (rig.session / "commands.jsonl").exists()
    with pytest.raises(RuntimeError):
        companion.reserve_next(rig.session_id, "next-five")


def test_missed_phases_bind_exact_saved_result_then_rearm_after_saving(rig):
    companion = rig.create()
    ready(companion)
    reserve(companion, rig)
    original_result = rig.result()
    original_bytes = (rig.session / "attempt-005/RESULT.json").read_bytes()
    rig.publish(
        phase="next",
        phase_token="next-six",
        attempt_number=6,
        attempts=rig.state["attempts"] + [original_result],
    )
    wait_for(lambda: companion.snapshot().get("expected_attempt_number") == 6)
    assert companion.snapshot()["next_ready"] is True
    assert len(rig.cameras) == 2 and rig.cameras[0].stopped and not rig.cameras[1].stopped
    assert rig.analyses
    saved = manifest(companion)
    provenance = saved["observer_provenance"]
    assert saved["attempt_id"] == original_result["attempt_id"]
    assert provenance["original_result_sha256"] == hashlib.sha256(original_bytes).hexdigest()
    assert "inspection_locked" in provenance["unobserved_phases"]
    assert provenance["exact_lock_frame_guaranteed"] is False
    assert saved["lock_observation"] is None
    assert (rig.session / "attempt-005/RESULT.json").read_bytes() == original_bytes
    assert all(
        "host_callback_delivery_relative_to_original_host_lock" in frame
        for frame in saved["frames"]
    )


def test_result_finishes_while_status_still_saving_then_next_rearms_once(rig):
    companion = rig.create()
    ready(companion)
    reserve(companion, rig)
    rig.publish(phase="saving")
    value = rig.result()
    wait_for(lambda: companion.snapshot()["state"] == "saved")
    time.sleep(0.05)
    assert len(companion.snapshot()["results"]) == 1
    rig.publish(
        phase="next", phase_token="six", attempt_number=6, attempts=rig.state["attempts"] + [value]
    )
    wait_for(lambda: companion.snapshot()["state"] == "ready")
    assert len(rig.cameras) == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"session_id": "wrong"},
        {"name": "attempt-006"},
        {"attempt_id": f"{1:032x}"},
        {"session_path": "/wrong"},
        {"attempt_id": "bad"},
        {"diagnostic": False},
    ],
)
def test_result_identity_mismatch_preserves_unbound_partial(rig, fields):
    companion = rig.create()
    ready(companion)
    reserve(companion, rig)
    rig.result(**fields)
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    assert not rig.analyses
    assert manifest(companion)["attempt_id"] is None


@pytest.mark.parametrize(
    "lifecycle",
    [
        {"stop_verified": True, "stop_acknowledged": False},
        {"stop_verified": False, "stop_acknowledged": True},
        {},
    ],
)
def test_unverified_or_unacknowledged_stop_saves_raw_without_analysis(rig, lifecycle):
    companion = rig.create()
    ready(companion)
    reserve(companion, rig)
    rig.result(iwr_lifecycle=lifecycle)
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    assert not rig.analyses
    saved = manifest(companion)
    assert saved["radar_stop_verified"] is False
    assert saved["archive"]["frames"] > 0
    assert all(frame["analysis"]["reason"] == "radar_stop_unverified" for frame in saved["frames"])


def test_original_ui_bypass_cannot_bind_result(rig):
    companion = rig.create()
    ready(companion)
    rig.publish(phase="preparing_attempt")
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    assert "without a companion Next reservation" in companion.snapshot()["reason"]
    assert not rig.analyses
    assert manifest(companion)["attempt_id"] is None


def test_missing_or_replaced_owner_ends_only_camera(rig):
    companion = rig.create()
    ready(companion)
    rig.job["started_at"] = "replacement"
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    assert rig.cameras[0].stopped
    assert "replaced" in companion.snapshot()["reason"]


def test_existing_attempt_slot_refused_before_camera_start(rig):
    (rig.session / "attempt-005").mkdir()
    companion = rig.create()
    companion.start()
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    assert not rig.cameras


def test_failed_camera_blocks_next_but_snapshot_remains_available(rig):
    companion = rig.create()
    companion.camera_factory = lambda: FakeCamera(failed=True)
    companion.start()
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    with pytest.raises(RuntimeError):
        companion.reserve_next(rig.session_id, "next-five")
    assert companion.snapshot()["next_ready"] is False


def test_stalled_camera_has_operational_timeout(rig):
    companion = rig.create()
    companion.camera_factory = lambda: FakeCamera(stalled=True)
    ready(companion)
    with pytest.raises(RuntimeError, match="Operational"):
        companion.reserve_next(rig.session_id, "next-five")
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    assert not rig.analyses


@pytest.mark.parametrize("outcome", ["rejected", "uncertain"])
def test_uncertain_and_rejected_commands_never_auto_retry(rig, outcome):
    companion = rig.create()
    ready(companion)
    companion.reserve_next(rig.session_id, "next-five")
    companion.note_next_result(outcome)
    if outcome == "uncertain":
        rig.result()
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    assert not (rig.session / "commands.jsonl").exists()
    with pytest.raises(RuntimeError):
        companion.reserve_next(rig.session_id, "next-five")


def test_maximum_one_companion_lease(rig):
    first, second = rig.create(), rig.create()
    ready(first)
    with pytest.raises(FileExistsError):
        second.start()
    assert first.snapshot()["state"] == "ready"


def test_snapshot_does_not_wait_for_camera_start(rig):
    entered, release = threading.Event(), threading.Event()
    camera = FakeCamera()

    def factory():
        entered.set()
        assert release.wait(2)
        return camera

    companion = rig.create()
    companion.camera_factory = factory
    companion.start()
    assert entered.wait(2)
    assert companion.snapshot()["state"] == "starting"
    with pytest.raises(RuntimeError):
        companion.reserve_next(rig.session_id, "next-five")
    release.set()
    wait_for(lambda: companion.snapshot()["state"] == "ready")


def test_retry_before_first_prepare_keeps_unsaved_slot_five(rig):
    companion = rig.create()
    ready(companion)
    rig.publish(phase="paused", retry_available=True, phase_token="paused-five")
    reserved = companion.reserve_next(rig.session_id, "paused-five", command="retry")
    assert reserved["attempt_number"] == 5
    assert reserved["command"] == "retry"
    companion.note_next_result("accepted")
    rig.publish(phase="preparing_attempt", attempt_number=5)
    assert companion.snapshot()["next_ready"] is False


def test_retry_after_stopped_saved_attempt_uses_next_unsaved_slot(rig):
    companion = rig.create()
    ready(companion)
    reserve(companion, rig)
    value = rig.result(outcome="operator_stop")
    rig.publish(
        phase="paused",
        phase_token="paused-five",
        retry_available=True,
        attempts=rig.state["attempts"] + [value],
    )
    wait_for(lambda: companion.snapshot().get("expected_attempt_number") == 6)
    reserved = companion.reserve_next(rig.session_id, "paused-five", command="retry")
    assert reserved["attempt_number"] == 6
    companion.note_next_result("accepted")
    rig.publish(phase="preparing_attempt", attempt_number=6)
    assert len(rig.cameras) == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"phase": "next", "retry_available": True},
        {"phase": "paused", "retry_available": False},
    ],
)
def test_retry_cannot_bypass_original_phase_permission(rig, fields):
    companion = rig.create()
    ready(companion)
    rig.publish(**fields)
    with pytest.raises(RuntimeError):
        companion.reserve_next(rig.session_id, "next-five", command="retry")


def test_camera_cleanup_failure_retains_lease_and_withholds_analysis(rig):
    camera = FakeCamera()

    def failed_stop():
        raise RuntimeError("fake cleanup failed")

    camera.stop = failed_stop
    first, second = rig.create(), rig.create()
    first.camera_factory = lambda: camera
    ready(first)
    first.close()
    assert first.snapshot()["state"] == "failed"
    assert first.snapshot()["lease_retained"] is True
    assert not rig.analyses
    with pytest.raises(FileExistsError):
        second.start()


@pytest.mark.parametrize("lock_ns", [None, -1, True, "malformed"])
def test_missing_or_malformed_host_lock_clock_remains_unknown(rig, lock_ns):
    companion = rig.create()
    ready(companion)
    reserve(companion, rig)
    value = rig.result(first_locked_host_observation_monotonic_ns=lock_ns)
    rig.publish(
        phase="next", phase_token="six", attempt_number=6, attempts=rig.state["attempts"] + [value]
    )
    wait_for(lambda: companion.snapshot().get("expected_attempt_number") == 6)
    saved = manifest(companion)
    assert all(
        frame["host_callback_delivery_relative_to_original_host_lock"] == "unknown"
        for frame in saved["frames"]
    )


def test_post_host_lock_callbacks_are_explicitly_late_delivery(rig):
    companion = rig.create()
    ready(companion)
    lock_ns = companion.camera.started_ns
    reserve(companion, rig)
    value = rig.result(first_locked_host_observation_monotonic_ns=lock_ns)
    rig.publish(
        phase="next", phase_token="six", attempt_number=6, attempts=rig.state["attempts"] + [value]
    )
    wait_for(lambda: companion.snapshot().get("expected_attempt_number") == 6)
    saved = manifest(companion)
    assert all(
        frame["host_callback_delivery_relative_to_original_host_lock"] == "at_or_after"
        for frame in saved["frames"]
    )
    assert saved["observer_provenance"]["exact_lock_frame_guaranteed"] is False


def test_operational_session_timeout_preserves_raw_without_commands(rig):
    companion = rig.create(timeout_s=0.05)
    ready(companion)
    reserve(companion, rig)
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    assert "Operational observation timeout" in companion.snapshot()["reason"]
    assert manifest(companion)["archive"]["frames"] > 0
    assert not rig.analyses
    assert not (rig.session / "commands.jsonl").exists()


def test_idle_next_and_paused_do_not_expire_because_of_process_age(rig):
    companion = rig.create(timeout_s=0.05)
    ready(companion)
    companion.started = time.monotonic() - 3600
    time.sleep(0.08)
    assert companion.snapshot()["state"] == "ready"
    rig.publish(phase="paused", retry_available=True, phase_token="paused-five")
    time.sleep(0.08)
    assert companion.snapshot()["state"] == "ready"


def test_cancelled_accepted_next_refuses_with_companion_only_restart(rig):
    companion = rig.create()
    ready(companion)
    reserve(companion, rig)
    rig.publish(phase="paused", retry_available=True, phase_token="cancelled-five")
    wait_for(lambda: companion.snapshot()["state"] == "failed")
    assert "restart only the camera companion" in companion.snapshot()["reason"]
    assert manifest(companion)["attempt_id"] is None
    assert not rig.analyses


def test_first_external_waiting_frame_survives_suffix_rollover(rig):
    companion = rig.create()
    ready(companion)
    reserve(companion, rig)
    rig.publish(phase="place_ball")
    wait_for(lambda: companion.camera.first_waiting is not None)
    waiting = deepcopy(companion.camera.first_waiting)
    first_sequence = companion.camera.sequence
    wait_for(lambda: companion.camera.sequence > first_sequence + 33)
    value = rig.result()
    rig.publish(
        phase="next", phase_token="six", attempt_number=6, attempts=rig.state["attempts"] + [value]
    )
    wait_for(lambda: companion.snapshot().get("expected_attempt_number") == 6)
    saved = manifest(companion)
    assert saved["first_waiting_observation"]["phase"] == "external_status_poll:place_ball"
    assert waiting["frame_id"] in {frame["frame_id"] for frame in saved["frames"]}
    assert len(saved["frames"]) <= 34
    assert saved["lock_observation"] is None
    assert saved["observer_provenance"]["exact_lock_frame_guaranteed"] is False
