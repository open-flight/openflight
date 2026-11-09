"""Paused native-owner snapshots and replay in a separate, input-bound process."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import urlencode

from openflight import session_bundle
from openflight.runtime_provenance_export import source_content_manifest_sha256


def replay_source_identity():
    """Current replay code identity is separate from recorded acquisition provenance."""
    root = Path(__file__).resolve().parents[2]
    return {
        "runtime_content_sha256": source_content_manifest_sha256(root),
        "analysis_scripts": {
            p.relative_to(root).as_posix(): digest(p)
            for p in sorted((root / "scripts/analysis").glob("*.py"))
        },
    }


def digest(path):
    """Hash a retained file without loading a capture into memory."""
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root):
    """Reject links and record every selected input, including nonstandard evidence."""
    root = Path(root).resolve(strict=True)
    records = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Checkpoint inputs cannot contain symbolic links")
        if path.is_file():
            records[path.relative_to(root).as_posix()] = digest(path)
    return records


def native_write_lock(folder):
    """The exact run's native command writers share its snapshot exclusion."""
    folder = Path(folder).resolve()
    run = folder.parent.parent
    return session_bundle.snapshot_lock(run, timeout_s=0)


@contextmanager
def owner_guard(owner):
    """A busy native callback cannot be treated as a completed evidence writer."""
    if not owner.attempt_lock.acquire(blocking=False):
        raise RuntimeError("Native journal writer is busy")
    try:
        yield
    finally:
        owner.attempt_lock.release()


@contextmanager
def processing_guard():
    """Refuse an occupied shot admission lock instead of waiting under the pause lock."""
    from openflight import server

    if not server._shot_callback_lock.acquire(blocking=False):
        raise RuntimeError("Shot admission or processing is busy")
    try:
        if server.shot_processing_pending():
            raise RuntimeError("Shot processing has not completed")
        yield
    finally:
        server._shot_callback_lock.release()


def owner_binding(owner):
    """A restarted extension or a different UART connection cannot inherit authority."""
    collector = owner.collector
    return {
        "owner_id": owner.checkpoint_owner_id,
        "runtime": collector.context.boot,
        "connection": collector.connection,
        "native_session": owner.files.folder.name,
    }


class NativeCheckpoint:
    """One active owner's explicit checkpoint; stored outputs never restore authority."""

    def __init__(self, owner, config, session):
        self.owner, self.config, self.session = owner, dict(config), session
        self.binding = owner_binding(owner)
        self.session_uuid = session.active_session_uuid
        if not self.session_uuid:
            raise RuntimeError("A checkpoint requires an active retained session")
        self.run = Path(session.log_dir).resolve(strict=True)
        self.tester = next((p for p in self.run.parents if p.name == config["tester_id"]), None)
        if self.tester is None or not owner.files.folder.resolve().is_relative_to(self.run):
            raise ValueError("Native owner and logger must belong to the selected tester run")
        self.base = self.tester.parent / ".checkpoints" / self.binding["owner_id"]
        self.lock = threading.RLock()
        self.thread = None
        self.state = {
            "tester_id": config["tester_id"],
            "run_id": config["run_id"],
            **self.binding,
            "phase_token": uuid.uuid4().hex,
            "phase": "idle",
            "checkpoint_id": None,
            "request_id": None,
            "snapshot_sealed": False,
            "report": None,
            "error": None,
            "physical_timing_qualified": False,
        }

    def _live(self):
        from openflight import server, tester_hooks

        if (
            self.owner.closed
            or owner_binding(self.owner) != self.binding
            or self.session._session_uuid != self.session_uuid
            or server.get_session_logger() is not self.session
            or tester_hooks.free_play_config.get("phase") != "recording"
            or any(
                tester_hooks.free_play_config.get(key) != self.config[key]
                for key in ("tester_id", "run_id")
            )
        ):
            raise RuntimeError("Checkpoint belongs to an ended or replaced native owner")

    def _idle(self):
        from openflight import kiosk_extensions, server

        owner = self.owner
        if (
            owner.worker_alive
            or owner.publishing
            or not owner.finished.is_set()
            or owner.iwr_capture is not None
            or owner.camera_path is not None
            or owner.files.state.get("command_pending")
            or server.shot_processing_pending()
        ):
            raise RuntimeError("Wait for all native capture and processing work to finish")
        commands = owner.files.folder / "commands.jsonl"
        if commands.exists():
            with commands.open(encoding="utf-8") as stream:
                stream.seek(owner.files.offset)
                for line in stream:
                    row = json.loads(line)
                    if row.get("phase_token") == owner.files.state.get("phase_token") and row.get(
                        "command"
                    ) in {"next", "manual", "stop"}:
                        raise RuntimeError("A native capture action is already queued")
        camera = owner.camera.ready_snapshot()
        if any(
            camera[key]
            for key in (
                "collecting_tail",
                "awaiting_handoff",
                "saving",
                "pending_saves",
                "saved_captures",
            )
        ):
            raise RuntimeError("Camera evidence is still pending")
        for extension in kiosk_extensions.registered():
            dispatcher = getattr(extension, "dispatcher", None)
            if dispatcher is not None:
                with dispatcher.checkpoint_guard():
                    pass

    def status(self):
        """Expose fresh run authority and separately qualified operator actions."""
        from openflight import tester_hooks

        with self.lock:
            self._live()
            paused = tester_hooks.free_play_pause.get("cause") == "checkpoint"
            copying = self.state["phase"] == "snapshotting"
            try:
                self._idle()
                idle = True
            except RuntimeError:
                idle = False
            return {
                **self.state,
                "paused": paused,
                "pause_state": dict(tester_hooks.free_play_pause) or None,
                "checkpoint_available": self.state["phase"] not in {"snapshotting", "replaying"}
                and not tester_hooks.free_play_pause
                and self.owner.files.state.get("phase") == "next"
                and idle,
                "resume_available": paused and not copying and idle,
                "controls_locked": copying or paused,
                "stop_available": not copying,
                "artifacts": self._artifacts(),
            }

    def _artifacts(self):
        query = urlencode(
            {key: self.state[key] for key in ("tester_id", "run_id", "owner_id", "checkpoint_id")}
        )
        root = "/api/free-play/checkpoint/artifact/"
        return {
            **(
                {"snapshot": root + "snapshot.zip?" + query}
                if self.state["snapshot_sealed"]
                else {}
            ),
            **(
                {"report": root + "report.json?" + query} if self.state.get("report_sha256") else {}
            ),
        }

    def artifact(self, name, identity):
        """Only this current owner's sealed snapshot and verified report are downloadable."""
        with self.lock:
            self._live()
            if any(
                identity.get(key) != self.state[key]
                for key in ("tester_id", "run_id", "owner_id", "checkpoint_id")
            ):
                raise RuntimeError("Checkpoint artifact belongs to another run or owner")
            expected = self.state.get(
                "archive_sha256" if name == "snapshot.zip" else "report_sha256"
            )
            if name not in {"snapshot.zip", "report.json"} or not expected:
                raise RuntimeError("Checkpoint artifact is not available")
            path = self.base / self.state["checkpoint_id"] / name
            if digest(path) != expected:
                raise RuntimeError("Checkpoint artifact changed after sealing")
            return path

    def _identity(self, payload):
        self._live()
        if any(
            payload.get(key) != self.state[key]
            for key in ("tester_id", "run_id", "owner_id", "phase_token")
        ):
            raise RuntimeError("Checkpoint identity changed; refresh status")

    def create(self, payload):
        """Pause exactly one idle owner and schedule one idempotent snapshot request."""
        from openflight import tester_hooks

        with tester_hooks._pause_lock, self.lock:
            self._live()
            if (
                payload.get("request_id") == self.state["request_id"]
                and self.state["checkpoint_id"]
                and all(
                    payload.get(key) == self.state[key]
                    for key in ("tester_id", "run_id", "owner_id")
                )
            ):
                return self.status()
            self._identity(payload)
            try:
                request_id = str(uuid.UUID(payload.get("request_id", "")))
            except (ValueError, TypeError, AttributeError) as error:
                raise ValueError("A checkpoint request UUID is required") from error
            if tester_hooks.free_play_pause or self.state["phase"] in {"snapshotting", "replaying"}:
                raise RuntimeError("Finish the current pause or checkpoint first")

            def admit():
                with owner_guard(self.owner), native_write_lock(self.owner.files.folder):
                    self._idle()
                    if self.owner.files.state.get("phase") != "next":
                        raise RuntimeError("Native capture is not at an idle checkpoint")
                    if self.owner.previous_result is not None:
                        self.owner.require_safe_retry(
                            self.owner.current_attempt, self.owner.previous_result
                        )
                    tester_hooks.free_play_pause.update(cause="checkpoint", since=time.time())
                    self.owner.files.publish("checkpoint", manual_available=False)
                    self.state.update(
                        phase="snapshotting",
                        checkpoint_id=uuid.uuid4().hex,
                        request_id=request_id,
                        phase_token=uuid.uuid4().hex,
                        snapshot_sealed=False,
                        report=None,
                        archive_sha256=None,
                        report_sha256=None,
                        error=None,
                    )

            with processing_guard():
                admit()
            self.thread = threading.Thread(
                target=self._snapshot, name="native-checkpoint", daemon=True
            )
            self.thread.start()
            if self.config.get("control_port"):
                tester_hooks._tell_tester()
            return self.status()

    def resume(self, payload):
        """Release only the pause; preparation and arming remain separate explicit actions."""
        from openflight import tester_hooks

        with self.lock:
            self._identity(payload)
            if self.state["phase"] == "snapshotting":
                raise RuntimeError("The checkpoint snapshot has not finished writing")
        with tester_hooks._pause_lock, self.lock:
            self._identity(payload)
            if not self.status()["resume_available"]:
                raise RuntimeError("The checkpoint snapshot has not finished writing")
            with (
                processing_guard(),
                owner_guard(self.owner),
                native_write_lock(self.owner.files.folder),
            ):
                self._idle()
                self.owner.files.state["phase_token"] = uuid.uuid4().hex
                self.owner.files.publish(
                    "next",
                    manual_available=True,
                    command_pending=False,
                    message="Checkpoint retained. Prepare a fresh capture when ready.",
                )
                tester_hooks.free_play_pause.clear()
                self.state["phase_token"] = uuid.uuid4().hex
            if self.config.get("control_port"):
                tester_hooks._tell_tester()
            return self.status()

    def _snapshot(self):
        from openflight import kiosk_extensions, tester_hooks

        folder = self.base / self.state["checkpoint_id"]
        identity = {key: self.state[key] for key in ("checkpoint_id", "run_id", "owner_id")}
        try:
            folder.mkdir(parents=True, exist_ok=False)
            staging = folder / "staging"
            relative = self.run.relative_to(self.tester.parent)
            target = staging / relative

            def freeze():
                with ExitStack() as stack:
                    stack.enter_context(owner_guard(self.owner))
                    stack.enter_context(native_write_lock(self.owner.files.folder))
                    self._live()
                    self._idle()
                    for extension in kiosk_extensions.registered():
                        dispatcher = getattr(extension, "dispatcher", None)
                        if dispatcher is not None:
                            stack.enter_context(dispatcher.checkpoint_guard())
                    stack.enter_context(self.session.frozen_evidence())
                    before = inventory(self.run)
                    shutil.copytree(self.run, target)
                    if inventory(self.run) != before or inventory(target) != before:
                        raise session_bundle.SnapshotChanged(
                            "Run evidence changed during checkpoint"
                        )
                    (target / "checkpoint-receipt.json").write_text(
                        json.dumps({**identity, **self.binding, "inputs": before}, indent=2) + "\n"
                    )

            with tester_hooks._pause_lock:
                with processing_guard():
                    freeze()
            archive = session_bundle.build_bundle(
                staging, self.config["tester_id"], viewer=None, provenance={"checkpoint": identity}
            )
            sealed = folder / "snapshot.zip"
            shutil.copyfile(archive["path"], sealed)
            session_bundle.validate_bundle(sealed)
            request = {
                **identity,
                "archive": str(sealed),
                "archive_sha256": digest(sealed),
                "run_relative": relative.as_posix(),
                "source": str(Path(__file__).resolve()),
                "source_sha256": digest(__file__),
                "replay_source": replay_source_identity(),
            }
            request_path = folder / "request.json"
            request_path.write_text(json.dumps(request, indent=2) + "\n")
            with self.lock:
                self.state.update(
                    phase="replaying",
                    snapshot_sealed=True,
                    archive_sha256=request["archive_sha256"],
                )
                (folder / "checkpoint-state.json").write_text(
                    json.dumps(self.state, indent=2) + "\n"
                )
            source_root = Path(__file__).resolve().parents[2]
            environment = dict(
                os.environ, PYTHONPATH=os.pathsep.join((str(source_root / "src"), str(source_root)))
            )
            with (folder / "worker.log").open("wb") as log:
                completed = subprocess.run(
                    [sys.executable, "-m", "openflight.session_checkpoint", str(request_path)],
                    env=environment,
                    cwd=folder,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=180,
                    check=False,
                )
            if completed.returncode:
                raise RuntimeError(
                    "Isolated checkpoint replay failed; retained worker log explains the refusal"
                )
            report = json.loads((folder / "report.json").read_text())
            if (
                any(report.get(key) != value for key, value in identity.items())
                or digest(sealed) != request["archive_sha256"]
            ):
                raise RuntimeError("Checkpoint report or snapshot identity changed")
            with self.lock:
                self._live()
                self.state.update(
                    phase="paused", report=report, report_sha256=digest(folder / "report.json")
                )
                (folder / "checkpoint-state.json").write_text(
                    json.dumps(self.state, indent=2) + "\n"
                )
        except Exception as error:
            with self.lock:
                self.state.update(phase="failed", error=str(error))
                if folder.is_dir():
                    (folder / "checkpoint-state.json").write_text(
                        json.dumps(self.state, indent=2) + "\n"
                    )


def worker(request_path):
    """Validate/extract only sealed inputs; no live path may supply missing evidence."""
    from openflight.checkpoint_report import generate_checkpoint_report

    request_path = Path(request_path).resolve(strict=True)
    request = json.loads(request_path.read_text())
    if digest(__file__) != request["source_sha256"]:
        raise ValueError("Checkpoint worker source differs from its requested producer")
    if replay_source_identity() != request["replay_source"]:
        raise ValueError("Replay source changed before the worker started")
    archive = Path(request["archive"]).resolve(strict=True)
    if archive.parent != request_path.parent or digest(archive) != request["archive_sha256"]:
        raise ValueError("Checkpoint archive identity differs")
    inputs = request_path.parent / "inputs"
    session_bundle.extract_bundle(archive, inputs)
    before = inventory(inputs)
    run = (inputs / request["run_relative"]).resolve(strict=True)
    if not run.is_relative_to(inputs):
        raise ValueError("Checkpoint run escaped immutable inputs")
    report = generate_checkpoint_report(run, request_path.parent / "replay")
    if (
        inventory(inputs) != before
        or digest(archive) != request["archive_sha256"]
        or replay_source_identity() != request["replay_source"]
    ):
        raise ValueError("Checkpoint replay changed immutable inputs")
    report.update({key: request[key] for key in ("checkpoint_id", "run_id", "owner_id")})
    report.update(
        archive_sha256=request["archive_sha256"],
        input_hashes=before,
        worker_source=str(Path(__file__).resolve()),
        requested_worker_source=request["source"],
        replay_source=request["replay_source"],
        physical_timing_qualified=False,
        worker_pid=os.getpid(),
    )
    root = Path(__file__).resolve().parents[2]
    origins = {
        name: str(Path(module.__file__).resolve())
        for name, module in list(sys.modules.items())
        if name.startswith(("openflight.", "scripts.analysis."))
        and getattr(module, "__file__", None)
    }
    if any(not Path(path).is_relative_to(root) for path in origins.values()):
        raise ValueError("Replay imported another source checkout")
    report["source_origins"] = origins
    (request_path.parent / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request")
    worker(parser.parse_args().request)
