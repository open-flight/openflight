"""Camera-only observer of an already running diagnostic owner; never controls RF."""

import hashlib
import json
import tempfile
import threading
import time
import uuid
from collections import deque
from copy import deepcopy
from pathlib import Path

import cv2
import numpy as np
from inspection_camera import InspectionCamera


class RetainedInspectionCompanion:
    """One bounded camera runtime at a time, with explicit user Next reservations."""

    def __init__(
        self,
        session_dir,
        output_dir,
        session_id,
        *,
        expected_attempt_number=5,
        owner_status_reader,
        camera_factory=None,
        locator=None,
        poll_s=0.05,
        timeout_s=900,
        baseline_timeout_s=2,
        owner_check_s=0.5,
        lease_dir=None,
    ):
        self.session_dir = Path(session_dir).resolve()
        self.output_dir = Path(output_dir).resolve()
        if (
            self.session_dir.name != session_id
            or self.output_dir == self.session_dir
            or self.session_dir in self.output_dir.parents
            or self.output_dir in self.session_dir.parents
        ):
            raise ValueError("Companion output must be separate from the original session")
        if not 1 <= expected_attempt_number <= 100 or not 0.01 <= poll_s <= 1:
            raise ValueError("Invalid attempt number or polling interval")
        if (
            not 0 < baseline_timeout_s <= 10
            or not 0 < timeout_s <= 900
            or not 0.05 <= owner_check_s <= 1
        ):
            raise ValueError("Observation and baseline waits must be bounded")
        self.session_id = session_id
        self.expected = expected_attempt_number
        self.owner_reader = owner_status_reader
        self.camera_factory = camera_factory
        self.locator = locator
        self.poll_s = poll_s
        self.timeout_s = timeout_s
        self.baseline_timeout_s = baseline_timeout_s
        self.owner_check_s = owner_check_s
        self.last_owner_check = None
        self.runtime_id = uuid.uuid4().hex
        self.lease_dir = Path(
            lease_dir or Path(tempfile.gettempdir()) / "openflight-retained-camera-owner"
        )
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.ending = threading.Event()
        self.thread = None
        self.camera = None
        self.reservation = None
        self.baseline_request = None
        self.trace = deque(maxlen=128)
        self.trace_dropped = 0
        self.results = []
        self.last_phase = None
        self.last_updated = None
        self.status_identity = None
        self.owner_identity = None
        self.last_owner = None
        self.session_identity = None
        self.initial_attempt_ids = None
        self.started = None
        self.attempt_started = None
        self.lease_owned = False
        self.cleanup_uncertain = False
        self.saved_current = False
        self.last_frame_progress = None
        self.last_preview_at = None
        self.preview_image = None
        self.preview_metadata = None
        self.view = {
            "schema": "openflight.retained_inspection_camera.v1",
            "session_id": session_id,
            "runtime_id": self.runtime_id,
            "state": "not_started",
            "next_ready": False,
            "expected_attempt_number": self.expected,
            "physical_timing_qualified": False,
            "observation_source": "external_status_poll",
            "output_dir": str(self.output_dir),
            "settings": {"fps": 30, "exposure_us": 10000, "gain": 4, "stationary_inspection": True},
        }

    def _set(self, **fields):
        with self.lock:
            self.view.update(fields)

    def snapshot(self):
        """Read current camera status without waiting for camera or analysis."""
        with self.lock:
            return deepcopy(self.view)

    def preview(self):
        """Return the worker's latest unmodified PNG without touching the camera."""
        with self.lock:
            if self.preview_image is None:
                return None
            return self.preview_image, deepcopy(self.preview_metadata)

    def _update_preview(self, retained=None, *, force=False):
        now = time.monotonic()
        if not force and self.last_preview_at is not None and now - self.last_preview_at < 1:
            return
        if retained is None:
            retained = self.camera.frames[-1] if self.camera.frames else self.camera.baseline
        if retained is None:
            return
        metadata, pixels = retained
        p01, p50, p99 = np.percentile(pixels, [1, 50, 99]).tolist()
        saturated = float(np.mean(pixels >= 250))
        status = "too_dark" if p99 < 24 else "saturated" if saturated > 0.5 else "visible"
        encoded, png = cv2.imencode(".png", pixels)
        if not encoded:
            raise RuntimeError("Camera preview encoding failed")
        view = {
            key: metadata[key]
            for key in ("frame_id", "host_callback_monotonic_ns", "exposure_us", "analogue_gain")
        }
        view.update(
            p01=p01,
            p50=p50,
            p99=p99,
            saturated_fraction=saturated,
            status=status,
            qualification="operational_image_visibility_only",
        )
        with self.lock:
            self.preview_image, self.preview_metadata = png.tobytes(), view
            self.view["preview"] = deepcopy(view)
            if self.view["state"] == "ready":
                self.view.update(
                    next_ready=status == "visible",
                    reason=None
                    if status == "visible"
                    else "Camera image " + status.replace("_", " "),
                )
        self.last_preview_at = now

    def _write_status(self):
        InspectionCamera._write(
            self.output_dir / "status.json",
            (json.dumps(self.snapshot(), indent=2) + "\n").encode(),
        )

    def start(self):
        """Claim a separate observer lease; camera startup happens on its worker."""
        if self.thread is not None:
            raise RuntimeError("Companion already started")
        self.lease_dir.mkdir(parents=True, exist_ok=False)
        self.lease_owned = True
        try:
            self.output_dir.mkdir(parents=True, exist_ok=False)
            (self.lease_dir / "owner.json").write_text(
                json.dumps({"runtime_id": self.runtime_id, "output_dir": str(self.output_dir)}),
                encoding="utf-8",
            )
            self.started = time.monotonic()
            self._set(state="starting", reason="Starting owned camera; do not swing")
            self._write_status()
            self.thread = threading.Thread(target=self._run, name="retained-camera", daemon=True)
            self.thread.start()
        except BaseException:
            self._release_lease()
            raise

    def _read_state(self, *, fresh_owner=False):
        identity = self.session_dir.stat()
        if (
            self.session_identity is not None
            and (identity.st_dev, identity.st_ino) != self.session_identity
        ):
            raise ValueError("Original session directory was replaced")
        raw = self._bounded_read(self.session_dir / "status.json")
        state = json.loads(raw)
        if (
            fresh_owner
            or self.last_owner_check is None
            or time.monotonic() - self.last_owner_check >= self.owner_check_s
        ):
            owner = self.owner_reader()
            self.last_owner_check = time.monotonic()
        else:
            owner = self.last_owner
        job = owner.get("job") or {}
        if (
            owner.get("session_id") != self.session_id
            or job.get("action") != "internal_sync"
            or job.get("state") != "running"
            or not job.get("started_at")
            or owner.get("resources_released") is not False
            or owner.get("mode") != "ball_lock_inspection"
            or owner.get("diagnostic") is not True
        ):
            raise ValueError("Original matching worker unavailable")
        if self.owner_identity is not None and job["started_at"] != self.owner_identity:
            raise ValueError("Original worker was replaced")
        self.owner_identity = job["started_at"]
        self.last_owner = owner
        if (
            state.get("session_id", self.session_dir.name) != self.session_id
            or state.get("mode") != "ball_lock_inspection"
            or state.get("diagnostic") is not True
            or state.get("cooperative_control") is not True
            or state.get("runtime_retained") is False
            or state.get("resources_released") is True
        ):
            raise ValueError("Original diagnostic session identity/ownership changed")
        identity = {
            key: state.get(key)
            for key in ("mode", "diagnostic_binding", "diagnostic_source_fingerprint", "build")
        }
        if self.status_identity is not None and identity != self.status_identity:
            raise ValueError("Original diagnostic provenance changed")
        updated = state.get("updated_mono_ns")
        if not isinstance(updated, int) or isinstance(updated, bool) or updated <= 0:
            raise ValueError("Original host update timestamp unavailable")
        if self.last_updated is not None and updated < self.last_updated:
            raise ValueError("Original session status was replaced or moved backwards")
        original_ids = {row.get("attempt_id") for row in state.get("attempts", [])}
        if self.initial_attempt_ids is not None and not self.initial_attempt_ids <= original_ids:
            raise ValueError("Original attempt history was replaced")
        return state

    @staticmethod
    def _bounded_read(path):
        with path.open("rb") as stream:
            raw = stream.read(8_000_001)
        if len(raw) > 8_000_000:
            raise ValueError("Original JSON exceeds bounded read")
        return raw

    @staticmethod
    def _next_slot(state):
        attempts = state.get("attempts", [])
        ids = set()
        for number, result in enumerate(attempts, 1):
            if (
                result.get("name") != f"attempt-{number:03d}"
                or not result.get("attempt_id")
                or result["attempt_id"] in ids
            ):
                raise ValueError(
                    "Original saved attempt sequence is not a unique contiguous prefix"
                )
            ids.add(result["attempt_id"])
        return len(attempts) + 1

    def _can_prepare(self, state, command):
        if self._next_slot(state) != self.expected:
            return False
        if command == "next":
            return state.get("phase") == "next" and state.get("attempt_number") == self.expected
        return (
            command == "retry"
            and state.get("phase") == "paused"
            and state.get("retry_available") is True
            and state.get("attempt_number") in {self.expected - 1, self.expected}
        )

    def reserve_next(self, session_id, phase_token, *, command="next"):
        """Pin a new baseline before a caller forwards one explicit user Next."""
        if command not in {"next", "retry"}:
            raise ValueError("Only explicit Next or Retry can reserve a camera baseline")
        request = {
            "session_id": session_id,
            "phase_token": phase_token,
            "command": command,
            "requested_monotonic_ns": time.monotonic_ns(),
            "done": threading.Event(),
        }
        with self.lock:
            if (
                session_id != self.session_id
                or self.view.get("state") != "ready"
                or self.view.get("next_ready") is not True
            ):
                raise RuntimeError("Camera baseline is not ready for this session")
            if self.reservation is not None or self.baseline_request is not None:
                raise RuntimeError("Next already reserved")
            self.baseline_request = request
            self.view.update(state="baselining", next_ready=False)
        self.wake.set()
        if not request["done"].wait(self.baseline_timeout_s + 1):
            self._set(state="failed", next_ready=False, reason="Operational baseline wait expired")
            self.ending.set()
            self.wake.set()
            raise RuntimeError("Operational baseline wait expired; Next was not authorized")
        if request.get("error"):
            raise RuntimeError(request["error"])
        return deepcopy(request["reservation"])

    def note_next_result(self, outcome):
        """Record one forwarding outcome; uncertain submissions are never retried."""
        if outcome not in {"accepted", "rejected", "uncertain"}:
            raise ValueError("Unknown forwarding outcome")
        with self.lock:
            if self.reservation is None or self.reservation["forwarding_outcome"] != "pending":
                raise RuntimeError("No pending Next reservation")
            self.reservation["forwarding_outcome"] = outcome
            self.view.update(state="observing", next_ready=False, forwarding_outcome=outcome)
        self.wake.set()

    def _pin_baseline(self, request, state):
        try:
            if (
                not self._can_prepare(state, request["command"])
                or state.get("phase_token") != request["phase_token"]
            ):
                raise ValueError("Original Next token or expected attempt changed")
            previous = self.camera.last_sensor
            deadline = time.monotonic() + self.baseline_timeout_s
            while not self.ending.is_set() and time.monotonic() < deadline:
                self.camera.observe("baseline", time.monotonic_ns())
                if (
                    self.camera.baseline is not None
                    and self.camera.last_sensor != previous
                    and self.camera.baseline[0]["host_callback_monotonic_ns"]
                    >= request["requested_monotonic_ns"]
                ):
                    break
                self.ending.wait(self.poll_s)
            else:
                raise TimeoutError("Operational camera baseline timeout; no new frame")
            self._update_preview(self.camera.baseline, force=True)
            if self.preview_metadata["status"] != "visible":
                raise ValueError("Camera baseline visibility failed; Next was not authorized")
            current = self._read_state(fresh_owner=True)
            if any(
                current.get(key) != state.get(key)
                for key in ("phase", "phase_token", "attempt_number")
            ):
                raise ValueError("Original Next changed while pinning baseline")
            if any(
                self.last_owner.get(key) != current.get(key)
                for key in ("phase", "phase_token", "attempt_number")
            ):
                raise ValueError("Live original Next disagrees with saved status")
            reservation = {
                "reservation_id": uuid.uuid4().hex,
                "session_id": self.session_id,
                "attempt_number": self.expected,
                "phase_token": state["phase_token"],
                "command": request["command"],
                "reserved_monotonic_ns": time.monotonic_ns(),
                "baseline_requested_monotonic_ns": request["requested_monotonic_ns"],
                "baseline_frame_id": self.camera.baseline[0]["frame_id"],
                "forwarding_outcome": "pending",
            }
            with self.lock:
                if self.ending.is_set() or self.view["state"] != "baselining":
                    raise RuntimeError("Companion stopped while preparing Next")
                self.reservation = reservation
                request["reservation"] = deepcopy(reservation)
                self.view.update(state="reserved", next_ready=False)
            self.attempt_started = time.monotonic()
        except Exception as error:
            request["error"] = str(error)
            self._set(state="failed", next_ready=False, reason=str(error))
            self.ending.set()
        finally:
            with self.lock:
                self.baseline_request = None
            request["done"].set()

    def _trace(self, state):
        phase = state.get("phase")
        if phase != self.last_phase:
            if len(self.trace) == self.trace.maxlen:
                self.trace_dropped += 1
            self.trace.append(
                {
                    "phase": phase,
                    "original_updated_monotonic_ns": state["updated_mono_ns"],
                    "observer_monotonic_ns": time.monotonic_ns(),
                    "attempt_number": state.get("attempt_number"),
                }
            )
            self.last_phase = phase
        self.last_updated = state["updated_mono_ns"]

    def _new_camera(self):
        with self.lock:
            self.preview_image, self.preview_metadata = None, None
            self.last_preview_at = None
            self.view.pop("preview", None)
            self.view.update(
                state="starting", next_ready=False, reason="Starting camera; Next unavailable"
            )
        folder = self.output_dir / f"attempt-{self.expected:03d}"
        folder.mkdir(exist_ok=False)
        self.camera = InspectionCamera(
            folder,
            self.session_id,
            None,
            camera_factory=self.camera_factory,
            locator=self.locator,
            stationary_inspection=True,
        )
        self.camera.start()
        if self.camera.baseline is None or self.camera.errors:
            raise RuntimeError("Camera start did not produce valid raw baseline")
        self._set(
            state="ready",
            next_ready=False,
            expected_attempt_number=self.expected,
            reason="Checking image visibility",
        )
        self._update_preview(force=True)
        self.last_frame_progress = time.monotonic()

    def _result(self, state):
        path = self.session_dir / f"attempt-{self.expected:03d}" / "RESULT.json"
        if not path.exists():
            return None
        raw = self._bounded_read(path)
        try:
            result = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            if state.get("phase") == "saving":
                return None
            raise
        attempt_id = result.get("attempt_id")
        if (
            self.reservation is None
            or self.reservation["forwarding_outcome"] not in {"accepted", "uncertain"}
            or result.get("session_id") != self.session_id
            or Path(result.get("session_path", "")).resolve() != self.session_dir
            or result.get("name") != path.parent.name
            or result.get("diagnostic") is not True
            or result.get("captured_shot") is not False
            or not isinstance(attempt_id, str)
            or len(attempt_id) != 32
            or any(character not in "0123456789abcdef" for character in attempt_id)
            or attempt_id in self.initial_attempt_ids
            or any(row.get("attempt_id") == attempt_id for row in self.results)
        ):
            raise ValueError("New result cannot be bound to this reserved attempt")
        if state.get("attempt_number") not in {self.expected, self.expected + 1}:
            raise ValueError("Unexpected original attempt while binding result")
        return result, hashlib.sha256(raw).hexdigest()

    def _save(self, result=None, result_sha=None, reason=None):
        self._set(state="saving", next_ready=False)
        if self.camera.stopped_ns is None:
            self.camera.stop()
        if self.camera.cleanup_failed:
            self.cleanup_uncertain = True
            self._set(camera_cleanup_failed=True, lease_retained=True)
        lifecycle = (result or {}).get("iwr_lifecycle", {})
        stop_verified = (
            lifecycle.get("stop_verified") is True and lifecycle.get("stop_acknowledged") is True
        )
        if result is not None:
            self.camera.attempt_id = result["attempt_id"]
            original_path = self.session_dir / f"attempt-{self.expected:03d}" / "RESULT.json"
            if hashlib.sha256(self._bounded_read(original_path)).hexdigest() != result_sha:
                self.camera.attempt_id = None
                raise ValueError("Original RESULT changed before evidence binding")
        provenance = {
            "role": "external_status_poll",
            "observer_runtime_id": self.runtime_id,
            "reservation": deepcopy(self.reservation),
            "original_result_sha256": result_sha,
            "original_result_path": str(
                self.session_dir / f"attempt-{self.expected:03d}" / "RESULT.json"
            )
            if result
            else None,
            "original_attempt_id": (result or {}).get("attempt_id"),
            "original_host_lock_monotonic_ns": (result or {}).get(
                "first_locked_host_observation_monotonic_ns"
            ),
            "observed_phase_transitions": list(self.trace),
            "phase_transition_records_dropped": self.trace_dropped,
            "unobserved_phases": sorted(
                {
                    "preparing_attempt",
                    "learning_background",
                    "place_ball",
                    "inspection_locked",
                    "saving",
                }
                - {row["phase"] for row in self.trace}
            ),
            "exact_lock_frame_guaranteed": False,
            "physical_timing_qualified": False,
            "partial_reason": reason,
            "timeout_qualification": "operational bounds only; no physical freshness or timing claim",
            "requested_disk_poll_interval_s": self.poll_s,
            "requested_owner_check_interval_s": self.owner_check_s,
        }
        evidence = self.camera.finish(radar_stopped=stop_verified, observer_provenance=provenance)
        record = {
            "attempt_number": self.expected,
            "attempt_id": (result or {}).get("attempt_id"),
            "original_result_sha256": result_sha,
            "stop_verified_and_acknowledged": stop_verified,
            "original_status": (result or {}).get("status"),
            "original_cleanup_error": (result or {}).get("cleanup_error"),
            "original_evidence_status": {
                key: (result or {}).get("evidence", {}).get(key)
                for key in ("structural_valid", "session_bound", "status")
            },
            "camera_evidence": evidence,
            "manifest": f"attempt-{self.expected:03d}/camera-evidence/manifest.json",
            "archive": f"attempt-{self.expected:03d}/camera-evidence/frames.zip",
            "partial_reason": reason,
        }
        InspectionCamera._write(
            self.output_dir / f"attempt-{self.expected:03d}" / "RESULT.json",
            (json.dumps(record, indent=2) + "\n").encode(),
        )
        self.results.append(record)
        self._set(results=deepcopy(self.results), latest_result=deepcopy(record))
        self.camera = None
        if (
            evidence.get("cleanup_failed")
            or evidence.get("details") is None
            or (result is not None and evidence.get("status") != "saved_unqualified")
        ):
            raise RuntimeError("Camera cleanup or evidence save failed; cannot rearm")
        return stop_verified

    def _run(self):
        failure = None
        try:
            state = self._read_state()
            if not (self._can_prepare(state, "next") or self._can_prepare(state, "retry")):
                raise ValueError("Companion must attach at exact expected diagnostic Next")
            self.status_identity = {
                key: state.get(key)
                for key in ("mode", "diagnostic_binding", "diagnostic_source_fingerprint", "build")
            }
            identity = self.session_dir.stat()
            self.session_identity = (identity.st_dev, identity.st_ino)
            self.initial_attempt_ids = {row.get("attempt_id") for row in state.get("attempts", [])}
            if (self.session_dir / f"attempt-{self.expected:03d}").exists():
                raise ValueError("Expected attempt slot already exists")
            self._trace(state)
            self._new_camera()
            while not self.ending.is_set():
                if (
                    self.attempt_started is not None
                    and time.monotonic() - self.attempt_started > self.timeout_s
                ):
                    raise TimeoutError("Operational observation timeout expired")
                state = self._read_state()
                self._trace(state)
                with self.lock:
                    request = self.baseline_request
                if request is not None:
                    self._pin_baseline(request, state)
                    if request.get("error"):
                        raise RuntimeError(request["error"])
                    continue
                phase, number = state.get("phase"), state.get("attempt_number")
                if phase in {"failed", "stopped", "finished", "interrupted", "restore"}:
                    raise ValueError("Original owner ended or failed")
                if self.reservation is None:
                    if not (self._can_prepare(state, "next") or self._can_prepare(state, "retry")):
                        raise ValueError(
                            "Original attempt advanced without a companion Next reservation"
                        )
                elif self.reservation["forwarding_outcome"] == "rejected":
                    raise ValueError(
                        "Original Next command rejected; explicit companion restart required"
                    )
                else:
                    if (
                        self.reservation["command"] == "next"
                        and self.reservation["forwarding_outcome"] == "accepted"
                        and phase == "paused"
                        and state.get("retry_available") is True
                        and self._next_slot(state) == self.expected
                        and not (
                            self.session_dir / f"attempt-{self.expected:03d}" / "RESULT.json"
                        ).exists()
                    ):
                        raise ValueError(
                            "Original owner paused without completing reserved Next; restart only the camera companion in a new output directory"
                        )
                    allowed_numbers = {self.expected, self.expected + 1}
                    if phase == "paused":
                        allowed_numbers.add(self.expected - 1)
                    if number not in allowed_numbers:
                        raise ValueError("Unexpected original attempt number")
                    completed = (
                        self._result(state)
                        if not self.saved_current
                        and self.reservation["forwarding_outcome"] in {"accepted", "uncertain"}
                        else None
                    )
                    if completed is not None:
                        result, result_sha = completed
                        verified = self._save(result, result_sha)
                        if not verified:
                            raise ValueError("Original radar stop not verified and acknowledged")
                        if self.reservation["forwarding_outcome"] == "uncertain":
                            raise ValueError(
                                "Uncertain Next submission resolved to evidence; explicit restart required"
                            )
                        self.saved_current = True
                    if self.saved_current:
                        ready_next = phase == "next" and number == self.expected + 1
                        ready_retry = phase == "paused" and state.get("retry_available") is True
                        if (
                            not (ready_next or ready_retry)
                            or self._next_slot(state) != self.expected + 1
                        ):
                            self._set(state="saved", next_ready=False)
                            self.wake.wait(self.poll_s)
                            self.wake.clear()
                            continue
                        self.expected += 1
                        self.saved_current = False
                        self.reservation = None
                        self.attempt_started = None
                        self.trace.clear()
                        self.trace_dropped = 0
                        self.last_phase = None
                        self._trace(state)
                        if (self.session_dir / f"attempt-{self.expected:03d}").exists():
                            raise ValueError("Next attempt slot already exists")
                        self._new_camera()
                        continue
                if self.camera is not None:
                    previous_sensor = self.camera.last_sensor
                    self.camera.observe(f"external_status_poll:{phase}", time.monotonic_ns())
                    if self.camera.last_sensor != previous_sensor:
                        self.last_frame_progress = time.monotonic()
                    self._update_preview()
                    if (
                        self.camera.errors
                        or time.monotonic() - self.last_frame_progress > self.baseline_timeout_s
                    ):
                        raise RuntimeError(
                            "Operational camera sampling failure or stalled-frame timeout"
                        )
                self._write_status()
                self.wake.wait(self.poll_s)
                self.wake.clear()
        except Exception as error:
            failure = str(error)
        finally:
            try:
                if self.camera is not None:
                    self._save(reason=failure or "Camera companion closed by operator")
            except Exception as error:
                failure = f"{failure or 'Companion closed'}; partial save failed: {error}"
            self._set(state="failed" if failure else "closed", next_ready=False, reason=failure)
            with self.lock:
                request = self.baseline_request
                self.baseline_request = None
            if request is not None:
                request["error"] = failure or "Companion closed"
                request["done"].set()
            try:
                self._write_status()
            finally:
                if not self.cleanup_uncertain:
                    self._release_lease()

    def _release_lease(self):
        if self.lease_owned:
            (self.lease_dir / "owner.json").unlink(missing_ok=True)
            self.lease_dir.rmdir()
            self.lease_owned = False

    def close(self):
        """Request cleanup of this camera only; never touches original worker."""
        self.ending.set()
        self.wake.set()
        if self.thread is not None:
            self.thread.join(timeout=self.baseline_timeout_s + 5)
            if self.thread.is_alive():
                self._set(
                    state="closing", next_ready=False, reason="Owned camera cleanup still running"
                )
