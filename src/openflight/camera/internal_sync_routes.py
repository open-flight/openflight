"""Tester-only capture experiment using the tester's existing single job owner."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from flask import jsonify, request, send_file

from openflight.camera import iwr_capture_plan, sync_resume, trigger_policy
from openflight.camera.clock_package_identity import PACKAGE_IDENTITIES

SESSION = re.compile(r"[a-f0-9]{32}")
COMMANDS = {"switches": "switches_set", "reset": "reset_pressed", "next": "next", "paused": "retry"}
MODES = ("capture", "ball_lock_inspection", "preload")
ARTIFACTS = (
    "RESULT.json",
    "iwr-exchanges.json",
    "ball-evidence/reply.bin",
    "ball-evidence/exchange.json",
    "ball-evidence/decoded.json",
    "ball-evidence/coverage.json",
    "camera-evidence/manifest.json",
    "camera-evidence/frames.zip",
)


def host_boot_identity():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def reserve_native_capture(folder, command, token):
    """Share one capture choice across the tester and kiosk HTTP processes."""
    if command not in {"next", "manual"} or not isinstance(token, str) or not token:
        raise ValueError("A capture action requires a phase identity")
    folder = Path(folder)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    reservation = folder / f"capture-action-{digest}.json"
    try:
        with reservation.open("x", encoding="utf-8") as stream:
            json.dump({"command": command, "phase_token": token}, stream)
    except FileExistsError as error:
        raise RuntimeError(
            "This phase already selected a capture action; refresh status"
        ) from error
    journal = folder / "commands.jsonl"
    if journal.exists() and any(
        json.loads(line).get("phase_token") == token
        and json.loads(line).get("command") in {"next", "manual"}
        for line in journal.read_text(encoding="utf-8").splitlines()
    ):
        raise RuntimeError("This phase already selected a capture action; refresh status")


def validate_stationary_ball_box(box):
    """Accept only a declared subrectangle in the fixed inspection image plane."""
    if box is None:
        return None
    if (
        not isinstance(box, (list, tuple))
        or len(box) != 4
        or any(type(value) is not int for value in box)
    ):
        raise ValueError("Stationary ball box requires four plain integer image coordinates")
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= 640 and 0 <= y0 < y1 <= 400) or tuple(box) == (0, 0, 640, 400):
        raise ValueError("Stationary ball box must be a proper subrectangle of the 640x400 image")
    return tuple(box)


class InternalSyncController:
    """Prepare one isolated session; operators confirm physical steps in the page."""

    def __init__(
        self,
        *,
        root,
        package,
        inspection_package=None,
        jobs,
        source,
        release,
        job_action="internal_sync",
        capture_plan=iwr_capture_plan.DEFAULT,
        stationary_ball_box=None,
        trigger_policy_name="independent",
    ):
        if trigger_policy_name not in trigger_policy.CAPTURE_SESSION_POLICIES:
            raise ValueError("Unknown standalone capture trigger policy")
        self.trigger_policy_name = trigger_policy_name
        self.stationary_ball_box = validate_stationary_ball_box(stationary_ball_box)
        iwr_capture_plan.phase_line(capture_plan)  # an unknown plan never starts a session
        self.capture_plan = capture_plan
        self.root = Path(root).expanduser().resolve()
        self.package = Path(package).expanduser().resolve() if package else None
        self.inspection_package = (
            Path(inspection_package).expanduser().resolve() if inspection_package else None
        )
        self.jobs, self.source, self.release = jobs, Path(source), release
        self.job_action = job_action
        self.lock = threading.Lock()
        latest = self.root / "latest-session.txt"
        self.session = latest.read_text().strip() if latest.exists() else None
        if self.session and SESSION.fullmatch(self.session) is None:
            raise ValueError("Invalid retained session identity")

    def status(self):
        """Read retained state; missing configuration never starts hardware."""
        state = {
            "configured": self.package is not None,
            "configured_trigger_policy": trigger_policy.snapshot(self.trigger_policy_name),
            "inspection_configured": self.inspection_package is not None,
            "mode": "capture",
            "session_id": self.session,
            "phase": "idle",
            "physical_timing_qualified": False,
            "message": "Start an internal-trigger capture session.",
            "resume_available": False,
            "resume_reason": "No retained zero-attempt session.",
        }
        if self.session:
            path = self.root / self.session / "status.json"
            if path.exists():
                state.update(json.loads(path.read_text(encoding="utf-8")))
            restored = path.parent / "owner-restoration.json"
            if restored.exists() and json.loads(restored.read_text()).get(
                "phase_token"
            ) == state.get("phase_token"):
                state["normal_boot_restore_needed"] = False
                state["normal_boot_restoration"] = "owner_confirmed_not_independently_queried"
            job = self.jobs.status()
            state["job"] = job
            if self.job_action != "internal_sync" or state["phase"] != "paused":
                state["retry_available"] = False
            if job.get("action") == self.job_action and job.get("state") == "error":
                state.update(
                    phase="failed",
                    retry_available=False,
                    message=job.get("message", "Session failed"),
                )
            if (
                self.job_action == "internal_sync"
                and state["phase"] not in {"stopped", "failed", "finished"}
                and not (job.get("action") == self.job_action and job.get("state") == "running")
            ):
                state.update(
                    phase="failed",
                    retry_available=False,
                    orphaned_reason="No matching running session worker; retained state cannot authorize acquisition.",
                    message="Session worker unavailable; do not swing or retry.",
                )
            try:
                self.resume_proof()
                state.update(
                    resume_available=True,
                    resume_reason="Saved zero-attempt evidence qualifies; explicit Resume must verify the same idle runtime.",
                )
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
                state["resume_reason"] = str(error)
            try:
                state["mode"] = self.session_mode(state)
            except (OSError, ValueError, TypeError, KeyError) as error:
                state.update(
                    mode="ball_lock_inspection",
                    mode_error=str(error),
                    phase="failed",
                    retry_available=False,
                    resume_available=False,
                    message="Retained session mode is invalid; do not swing or retry.",
                )
            if state["mode"] == "ball_lock_inspection":
                state.update(diagnostic=True, captured_shot=False, resume_available=False)
                state.pop("planned_activity_index", None)
            for attempt in state.get("attempts", []):
                name = attempt.get("name", "")
                attempt["artifacts"] = []
                if not isinstance(name, str) or re.fullmatch(r"attempt-\d{3}", name) is None:
                    continue
                folder = path.parent / name
                for artifact in ARTIFACTS:
                    candidate = (folder / artifact).resolve()
                    if candidate.is_relative_to(path.parent.resolve()) and candidate.is_file():
                        attempt["artifacts"].append(artifact)
        state["configured"] = self.package is not None
        state["inspection_configured"] = self.inspection_package is not None
        if self.stationary_ball_box is not None:
            state["configured_stationary_ball_guard"] = {
                "box_px": list(self.stationary_ball_box),
                "applicable_to": "capture",
                "qualification": "image_plane_only",
                "radar_association": "unverified",
                "box_confirmation": "operator_declared",
            }
        reason = self.start_reason(state)
        state.update(
            start_available=reason is None, start_reason=reason or "Ready for a fresh session."
        )
        return state

    def session_mode(self, state=None):
        """Session selection survives worker status rewrites and server configuration changes."""
        if self.session is None:
            return "capture"
        folder = self.root / self.session
        metadata = folder / "session.json"
        if state is None:
            state = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        if metadata.exists():
            mode = json.loads(metadata.read_text(encoding="utf-8"))["mode"]
        else:
            mode = (
                "ball_lock_inspection" if state.get("diagnostic") else state.get("mode", "capture")
            )
        if mode not in MODES:
            raise ValueError("Unknown retained session mode")
        if mode == "capture" and state.get("diagnostic"):
            raise ValueError("Retained capture mode conflicts with diagnostic worker state")
        return mode

    def start_reason(self, state):
        """A fresh owner requires terminal state, released resources and restored boot."""
        if self.jobs.status().get("state") == "running":
            return "Stop the active tester action first"
        if state.get("mode_error"):
            return "Retained session mode is invalid"
        if self.session:
            if state.get("phase") not in {"stopped", "failed", "finished"}:
                return "End the retained session first"
            if state.get("normal_boot_restore_needed") is not False:
                return "Restore normal IWR boot and confirm before starting again"
            if state.get("resources_released") is not True:
                return "Retained session resources have not been confirmed released"
        return None

    def resume_proof(self):
        """Only server-selected retained files can authorize a device check."""
        if self.session_mode() == "ball_lock_inspection":
            raise ValueError("Inspection requires a fresh runtime; Resume is unavailable")
        if self.jobs.status().get("state") == "running":
            raise RuntimeError("A tester action is still running")
        if self.session is None or self.package is None:
            raise ValueError("No configured retained session")
        return sync_resume.inspect_prior(
            self.root / self.session,
            manifest_sha256=hashlib.sha256(
                (self.package / "MANIFEST.json").read_bytes()
            ).hexdigest(),
            capture_plan=self.capture_plan,
        )

    def resume(self, token):
        """Create a new child; the worker checks identity without RAM load or RF."""
        with self.lock:
            if not self.session:
                raise RuntimeError("No retained session")
            state = json.loads((self.root / self.session / "status.json").read_text())
            if not token or token != state.get("phase_token"):
                raise RuntimeError("Session changed; refresh before resuming")
            proof = self.resume_proof()
            self.release()
            session = uuid.uuid4().hex
            folder = self.root / session
            folder.mkdir(parents=True, exist_ok=False)
            (folder / "resume.json").write_text(
                json.dumps(proof, indent=2) + "\n", encoding="utf-8"
            )
            (folder / "status.json").write_text(
                json.dumps(
                    {
                        "phase": "resuming",
                        "phase_token": uuid.uuid4().hex,
                        "attempts": [],
                        "normal_boot_restore_needed": True,
                        "resources_released": False,
                        "physical_timing_qualified": False,
                        "message": "Verifying the prior idle runtime; do not RESET or swing.",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            self.launch(session, folder, resume=True)
            return self.status()

    def launch(
        self,
        session,
        folder,
        *,
        resume=False,
        mode="capture",
        load_from_rom=False,
        previous_session=None,
        attach_loaded_ram=False,
        resume_no_shot=False,
    ):
        """Publish one new owner before starting its fixed worker command."""
        package = self.inspection_package if mode == "ball_lock_inspection" else self.package
        command = [
            sys.executable,
            "-B",
            str(self.source / "scripts/hardware-test/tester_sync_session.py"),
            "--clock-package",
            str(package),
            "--output",
            str(folder),
            "--execute",
            "--iwr-capture-plan",
            self.capture_plan,
        ]
        if mode != "ball_lock_inspection":
            identity = PACKAGE_IDENTITIES.get(
                hashlib.sha256((package / "MANIFEST.json").read_bytes()).hexdigest()
            )
            if identity is not None and identity.normal_slot_clocks:
                command.append("--normal-slot-clocks")
        if resume:
            command.append("--resume-zero-attempt")
        if load_from_rom:
            command.append("--load-from-rom")
        if attach_loaded_ram:
            command.append("--attach-loaded-ram")
        if resume_no_shot:
            command.append("--resume-no-shot")
        if mode == "preload":
            command.append("--preload-only")
        if mode == "ball_lock_inspection":
            command.append("--inspect-ball-lock")
        else:
            command.extend(["--trigger-policy", self.trigger_policy_name])
            if self.stationary_ball_box is not None:
                command.extend(
                    ["--stationary-ball-box", *(str(value) for value in self.stationary_ball_box)]
                )
        (folder / "session.json").write_text(
            json.dumps(
                {
                    "mode": mode,
                    **(
                        {
                            "recovery_kind": "verified_no_shot_handoff"
                            if resume_no_shot
                            else "verified_fresh_ram_attachment"
                            if attach_loaded_ram
                            else "fresh_ram_from_verified_rom",
                            "previous_session_id": previous_session,
                        }
                        if load_from_rom or attach_loaded_ram or resume_no_shot
                        else {}
                    ),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        self.session = session
        latest = self.root / "latest-session.tmp"
        latest.write_text(session + "\n", encoding="utf-8")
        latest.replace(self.root / "latest-session.txt")
        self.jobs.start(self.job_action, [command], folder / "session.log")

    def start(
        self, mode="capture", *, load_from_rom=False, attach_loaded_ram=False, resume_no_shot=False
    ):
        """Launch the reviewed script through the same owner as all tester actions."""
        with self.lock:
            if type(load_from_rom) is not bool:
                raise ValueError("load_from_rom must be an explicit boolean")
            if type(attach_loaded_ram) is not bool or (load_from_rom and attach_loaded_ram):
                raise ValueError("attach_loaded_ram requires an exclusive explicit boolean")
            if type(resume_no_shot) is not bool or (
                resume_no_shot and (load_from_rom or attach_loaded_ram)
            ):
                raise ValueError("resume_no_shot requires an exclusive explicit boolean")
            previous_session = self.session
            if (
                mode not in MODES
                or (mode == "preload" and self.job_action != "enclosure_preload")
                or (mode == "ball_lock_inspection" and self.job_action != "internal_sync")
            ):
                raise ValueError("Unknown session mode")
            package = self.inspection_package if mode == "ball_lock_inspection" else self.package
            option = "diagnostic" if mode == "ball_lock_inspection" else "clock"
            if package is None or not (package / "MANIFEST.json").is_file():
                raise ValueError(
                    f"Start tester with --internal-sync-{option}-package pointing to the reviewed {option} package"
                )
            attachment_proof = None
            if load_from_rom or attach_loaded_ram or resume_no_shot:
                if mode != "capture" or self.job_action != "internal_sync":
                    raise ValueError("ROM recovery is a fresh normal capture session only")
                identity = PACKAGE_IDENTITIES.get(
                    hashlib.sha256((package / "MANIFEST.json").read_bytes()).hexdigest()
                )
                if identity is None or not identity.normal_slot_clocks:
                    raise ValueError("ROM recovery requires the reviewed normal slot-clock package")
                state = self.status()
                if self.jobs.status().get("state") == "running" or (
                    self.session and state.get("phase") not in {"failed", "stopped", "finished"}
                ):
                    raise RuntimeError(
                        "ROM recovery requires a terminal prior session and no active job"
                    )
                worker_thread = getattr(self.jobs, "_thread", None)
                worker_process = getattr(self.jobs, "_process", None)
                if (worker_thread is not None and worker_thread.is_alive()) or (
                    worker_process is not None and worker_process.poll() is None
                ):
                    raise RuntimeError(
                        "Previous tester worker is still alive; ROM recovery refused"
                    )
                workers = subprocess.run(
                    ["pgrep", "-af", "[t]ester_sync_session.py"],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                if workers.returncode != 1 or workers.stdout or workers.stderr:
                    raise RuntimeError("Existing or uncertain session worker; ROM recovery refused")
                if attach_loaded_ram:
                    from openflight.camera.fresh_ram_attachment import inspect_parent

                    if not self.session:
                        raise ValueError("Fresh RAM attachment requires the latest failed parent")
                    attachment_proof = inspect_parent(
                        self.root / self.session, package, host_boot=host_boot_identity()
                    )
                if resume_no_shot:
                    from openflight.camera.no_shot_handoff import inspect_no_shot

                    if self.capture_plan != iwr_capture_plan.DEFAULT:
                        raise ValueError(
                            "No-shot handoff requires the retained default capture plan"
                        )
                    if not self.session:
                        raise ValueError("No-shot handoff requires the latest stopped parent")
                    attachment_proof = inspect_no_shot(
                        self.root / self.session, package, host_boot=host_boot_identity()
                    )
                reason = None
            else:
                reason = self.start_reason(self.status())
            if reason:
                raise RuntimeError(reason)
            if mode == "ball_lock_inspection":
                try:
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            str(self.source / "scripts/hardware-test/tester_sync_session.py"),
                            "--clock-package",
                            str(package),
                            "--inspect-ball-lock",
                            "--iwr-capture-plan",
                            self.capture_plan,
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError) as error:
                    raise ValueError(f"Diagnostic package preflight failed: {error}") from error
                if result.returncode != 0:
                    raise ValueError(
                        f"Diagnostic package preflight failed: {result.stderr[-2000:]}"
                    )
                reason = self.start_reason(self.status())
                if reason:
                    raise RuntimeError(reason)
            self.release()
            session = uuid.uuid4().hex
            folder = self.root / session
            folder.mkdir(parents=True, exist_ok=False)
            (folder / "status.json").write_text(
                json.dumps(
                    {
                        "phase": "starting",
                        "mode": mode,
                        **(
                            {"diagnostic": True, "captured_shot": False}
                            if mode == "ball_lock_inspection"
                            else {}
                        ),
                        "attempts": [],
                        "physical_timing_qualified": False,
                        "message": "Preparing ball-lock inspection; do not swing."
                        if mode == "ball_lock_inspection"
                        else "Checking firmware package and sensor ownership.",
                    }
                )
                + "\n"
            )
            if resume_no_shot:
                (folder / "no-shot-proof.json").write_text(
                    json.dumps(attachment_proof, indent=2) + "\n"
                )
                self.launch(
                    session,
                    folder,
                    mode=mode,
                    resume_no_shot=True,
                    previous_session=previous_session,
                )
            elif attach_loaded_ram:
                (folder / "loaded-ram-proof.json").write_text(
                    json.dumps(attachment_proof, indent=2) + "\n"
                )
                self.launch(
                    session,
                    folder,
                    mode=mode,
                    attach_loaded_ram=True,
                    previous_session=previous_session,
                )
            elif load_from_rom:
                self.launch(
                    session,
                    folder,
                    mode=mode,
                    load_from_rom=True,
                    previous_session=previous_session,
                )
            else:
                self.launch(session, folder, mode=mode)
            return self.status()

    def command(self, command, token):
        """Native command selection and append share the checkpoint copy barrier."""
        if self.job_action != "internal_sync" and self.session:
            from openflight.session_checkpoint import native_write_lock

            with native_write_lock(self.root / self.session):
                return self._command(command, token)
        return self._command(command, token)

    def _command(self, command, token):
        """Only phase-specific confirmations and Stop can reach the worker."""
        with self.lock:
            state = self.status()
            if self.job_action != "internal_sync" and state.get("phase") == "checkpoint":
                raise RuntimeError("Resume the paused checkpoint before changing native capture")
            if state.get("mode_error") and command not in {"stop", "end"}:
                raise RuntimeError("Retained session mode is invalid")
            if (
                not self.session
                or token != state.get("phase_token")
                or (self.job_action == "internal_sync" and not token)
            ):
                raise RuntimeError("Session changed; refresh status before confirming")
            if (
                command == "restored"
                and state.get("resources_released")
                and state.get("normal_boot_restore_needed")
            ):
                (self.root / self.session / "owner-restoration.json").write_text(
                    json.dumps(
                        {
                            "phase_token": token,
                            "owner_confirmed": True,
                            "firmware_independently_verified": False,
                        }
                    )
                    + "\n"
                )
                return {"accepted": True}
            if self.job_action != "internal_sync":
                if command in {"next", "manual"}:
                    if (
                        state.get("job", {}).get("action") != self.job_action
                        or state.get("job", {}).get("state") != "running"
                    ):
                        raise RuntimeError("No matching running session worker")
                    if not token or state.get("phase") != "next":
                        raise RuntimeError("Session changed; refresh status before confirming")
                    if command == "manual" and state.get("manual_available") is not True:
                        raise RuntimeError("Manual capture requires verified idle readiness")
                    reserve_native_capture(self.root / self.session, command, token)
                if command in {"retry", "end"}:
                    raise ValueError(
                        "Pause/Retry/End controls apply only to the standalone session"
                    )
                if (
                    command != "stop"
                    and COMMANDS.get(state["phase"]) != command
                    and not (command == "manual" and state["phase"] == "next")
                ):
                    raise ValueError("Command is not valid in the current phase")
                if command != "stop" or state.get("phase_token"):
                    with (self.root / self.session / "commands.jsonl").open(
                        "a", encoding="utf-8"
                    ) as stream:
                        stream.write(json.dumps({"command": command, "phase_token": token}) + "\n")
                if command == "stop":
                    self.jobs.cancel()
                return {"accepted": True}
            if (
                state.get("job", {}).get("action") != self.job_action
                or state.get("job", {}).get("state") != "running"
            ):
                raise RuntimeError("No matching running session worker")
            if command == "retry" and state.get("retry_available") is not True:
                raise RuntimeError(state.get("retry_reason", "Retry is not safe"))
            manual = (
                command == "manual"
                and state["phase"] == "next"
                and self.session_mode(state) == "capture"
            )
            if (
                command not in {"stop", "end"}
                and COMMANDS.get(state["phase"]) != command
                and not manual
            ):
                raise ValueError("Command is not valid in the current phase")
            path = self.root / self.session / "commands.jsonl"
            previous = (
                [json.loads(line) for line in path.read_text().splitlines()]
                if path.exists()
                else []
            )
            if command in {"next", "manual"} and any(
                row.get("phase_token") == token
                and row.get("command") in {"next", "manual"}
                and row.get("command") != command
                for row in previous
            ):
                raise RuntimeError(
                    "This phase already selected another capture action; refresh status"
                )
            if any(
                row.get("command") == command and row.get("phase_token") == token
                for row in previous
            ):
                return {"accepted": True, "duplicate": True}
            with path.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(
                        {
                            "command": command,
                            "phase_token": token,
                            "session_id": self.session,
                            "command_id": uuid.uuid4().hex,
                            "attempt_number": state.get("attempt_number"),
                        }
                    )
                    + "\n"
                )
            return {"accepted": True}


def register(app, controller, page):
    """Expose fixed experiment actions and files rooted in a saved session."""
    app.extensions["openflight_internal_sync"] = controller

    @app.get("/internal-sync.html")
    def sync_page():
        return send_file(page)

    @app.get("/api/tester/internal-sync")
    def sync_status():
        return jsonify(controller.status())

    @app.post("/api/tester/internal-sync/start")
    def sync_start():
        payload = request.get_json(silent=True) if request.get_data() else {}
        if not isinstance(payload, dict):
            return jsonify({"error": "JSON object required"}), 400
        if set(payload) - {"mode", "load_from_rom", "attach_loaded_ram", "resume_no_shot"}:
            return jsonify({"error": "Only a session mode is accepted"}), 409
        try:
            return jsonify(
                controller.start(
                    payload.get("mode", "capture"),
                    load_from_rom=payload.get("load_from_rom", False),
                    attach_loaded_ram=payload.get("attach_loaded_ram", False),
                    resume_no_shot=payload.get("resume_no_shot", False),
                )
            ), 202
        except (ValueError, RuntimeError) as error:
            return jsonify({"error": str(error)}), 409

    @app.post("/api/tester/internal-sync/command")
    def sync_command():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "JSON object required"}), 400
        if set(payload) != {"command", "phase_token"}:
            return jsonify({"error": "Only command and phase_token are accepted"}), 409
        try:
            return jsonify(controller.command(payload.get("command"), payload.get("phase_token")))
        except (ValueError, RuntimeError) as error:
            return jsonify({"error": str(error)}), 409

    @app.post("/api/tester/internal-sync/resume")
    def sync_resume_session():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "JSON object required"}), 400
        if set(payload) != {"phase_token"}:
            return jsonify({"error": "Only the current phase_token is accepted"}), 409
        try:
            return jsonify(controller.resume(payload["phase_token"])), 202
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
            return jsonify({"error": str(error)}), 409

    @app.get("/api/tester/internal-sync/file/<session>/<path:name>")
    def sync_file(session, name):
        if SESSION.fullmatch(session) is None:
            return jsonify({"error": "Unknown session"}), 404
        root = (controller.root / session).resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return jsonify({"error": "Unknown capture file"}), 404
        return send_file(path, as_attachment=path.suffix not in {".json", ".pgm"})
