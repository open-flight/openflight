"""Pristine-runtime receipts for load, reassembly, fresh setup and one-shot attachment."""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from openflight.camera import sync_resume


class EnclosureStartupController:
    """Persist one explicit preload lifecycle independently of its running worker."""

    def __init__(
        self,
        *,
        root,
        package,
        jobs,
        source,
        release,
        invalidate,
        ownership,
        capture_plan="default",
        native_controls=None,
        ready_setup=None,
        load_guard=None,
    ):
        from openflight.camera.internal_sync_routes import InternalSyncController

        self.root, self.package, self.jobs = Path(root), package, jobs
        self.invalidate, self.ownership = invalidate, ownership
        self.source, self.capture_plan = Path(source), capture_plan
        self.native_controls, self.ready_setup = native_controls, ready_setup
        self.load_guard = load_guard
        self.lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "handoff-state.json"
        self.owner = InternalSyncController(
            root=self.root / "preloads",
            package=package,
            jobs=jobs,
            source=source,
            release=release,
            job_action="enclosure_preload",
            capture_plan=capture_plan,
        )
        self.state = (
            json.loads(read_regular(self.path))
            if self.path.exists()
            else {
                "phase": "failed" if self.owner.session else "idle",
                "pending": bool(self.owner.session),
                "phase_token": uuid.uuid4().hex,
                "session_id": self.owner.session,
            }
        )
        if not self.state["pending"]:
            self.owner.session = None

    def _save(self, **fields):
        self.state = {**self.state, **fields, "phase_token": uuid.uuid4().hex}
        write_json(self.path, self.state)

    def _proof(self):
        session = self.state.get("session_id")
        if not isinstance(session, str) or not re.fullmatch(r"[a-f0-9]{32}", session):
            raise RuntimeError("Original preload identity is unavailable")
        if session != self.owner.session:
            raise RuntimeError("Preload pointer differs from reserved controller identity")
        path = self.owner.root / session / "preload.json"
        context = json.loads(read_regular(path))["context"]
        if (
            context["manifest_sha256"] != digest(Path(self.package) / "MANIFEST.json")
            or context["capture_plan"] != self.capture_plan
        ):
            raise RuntimeError("Selected preload package or capture plan changed")
        return inspect_preload(path, context)

    def _refresh(self):
        pending_health = self.state.get("health_pending")
        job = self.jobs.status()
        callback = getattr(self.jobs, "_thread", None)
        if pending_health and not (
            job.get("action") == "preflight"
            and (job.get("state") == "running" or (callback is not None and callback.is_alive()))
        ):
            self._save(
                phase="failed",
                health_pending=None,
                unit_check_ok=False,
                failed_health_request=pending_health,
                message="Retained unit-check worker or completion receipt was lost. Restore normal boot before retrying.",
            )
        if self.state["phase"] not in {"loading", "starting", "switches", "reset"}:
            return
        worker = self.owner.status()
        running = self.jobs.status().get("state") == "running"
        if worker.get("phase") in {"switches", "reset", "loading"} and running:
            self.state = {
                **self.state,
                "phase": worker["phase"],
                "phase_token": worker["phase_token"],
                "message": worker.get("message"),
            }
            write_json(self.path, self.state)
        elif not running:
            try:
                proof = self._proof()
                self._save(
                    phase="reassemble",
                    preload=proof["path"],
                    context=proof["context"],
                    preload_sha256=proof["sha256"],
                    message="Reassemble and position the unit, then confirm below.",
                )
            except (OSError, ValueError, RuntimeError, KeyError) as error:
                self._save(
                    phase="failed",
                    error=repr(error),
                    message="Preload did not produce a valid release proof. Restore normal boot.",
                )

    def status(self, tester_id):
        with self.lock:
            self._refresh()
            active = self.jobs.status().get("state") == "running"
            released = self.ownership().get("resources_released") is True if not active else False
            pending = self.state["pending"]
            return {
                **self.state,
                "configured": self.package is not None,
                "active": active,
                "resources_released": released,
                "normal_boot_restore_needed": pending,
                "can_load": not pending and not active,
                "can_restore": pending
                and self.state["phase"] in {"failed", "claimed"}
                and not active
                and released,
                "restore_instructions": runtime_tools(self.source).RESTORE_INSTRUCTIONS
                if pending
                else None,
                "can_reassemble": self.state["phase"] == "reassemble" and not active,
                "setup_required": self.state["phase"] == "setup",
                "message": self.state.get("message", "Load firmware before reassembly."),
                "tester_id": tester_id,
            }

    def action(self, tester_id, action, token):
        with self.lock:
            current = self.status(tester_id)
            if token != current["phase_token"]:
                raise RuntimeError("Enclosure phase changed; refresh first")
            if self.state["pending"] and self.state.get("tester_id") != tester_id:
                raise RuntimeError("Loaded firmware belongs to another tester")
            if action == "load":
                if not current["can_load"]:
                    raise RuntimeError("Restore the retained runtime before a new load")
                if self.package is None:
                    raise ValueError("No reviewed firmware package is configured")
                if self.native_controls is not None:
                    self.native_controls.require_restored()
                if self.load_guard is not None:
                    self.load_guard()
                self._save(
                    phase="loading",
                    pending=True,
                    tester_id=tester_id,
                    session_id=None,
                    preload=None,
                    context=None,
                    health=None,
                    confirmation=None,
                    run_id=None,
                    control=None,
                )
                try:
                    self.owner.start("preload")
                    self._save(session_id=self.owner.session)
                except BaseException as error:
                    self._save(
                        phase="failed",
                        session_id=self.owner.session,
                        error=repr(error),
                        message="Preload failed. Restore normal boot before loading again.",
                    )
                    raise
            elif action in {"switches_set", "reset_pressed"}:
                self.owner.command(action, token)
            elif action == "reassembled":
                if not current["can_reassemble"]:
                    raise RuntimeError("A sealed, released preload is required before reassembly")
                self._proof()
                token = uuid.uuid4().hex
                self._save(
                    phase="setup",
                    reassembly_token=token,
                    health=None,
                    confirmation=None,
                    health_pending=None,
                    message="Check the unit, then complete fresh physical and camera setup.",
                )
                try:
                    self.invalidate(tester_id, token)
                except BaseException as error:
                    self._save(phase="failed", error=repr(error))
                    raise
            elif action == "restored":
                if not current["can_restore"]:
                    raise RuntimeError("Stop and release every hardware owner before restoration")
                owners = []
                if self.owner.session:
                    folder = self.owner.root / self.owner.session
                    owners.append(
                        (
                            folder,
                            json.loads(read_regular(folder / "status.json")).get("phase_token"),
                        )
                    )
                native = getattr(self.native_controls, "controller", None)
                if native is not None and self.state.get("control"):
                    folder = native.root / native.session
                    if folder.resolve() != Path(self.state["control"]).resolve():
                        raise RuntimeError("Native restoration owner differs from reserved run")
                    owners.append((folder, native.status().get("phase_token")))
                for folder, owner_token in owners:
                    marker = folder / "owner-restoration.json"
                    if marker.exists():
                        saved = json.loads(read_regular(marker))
                        if (
                            saved.get("phase_token") != owner_token
                            or saved.get("owner_confirmed") is not True
                        ):
                            raise RuntimeError(
                                "Existing restoration belongs to another owner phase"
                            )
                for folder, owner_token in owners:
                    marker = folder / "owner-restoration.json"
                    if not marker.exists():
                        write_json(
                            marker,
                            {
                                "phase_token": owner_token,
                                "owner_confirmed": True,
                                "firmware_independently_verified": False,
                                "ownership": self.ownership(),
                            },
                            exclusive=True,
                        )
                self.owner.session = None
                self._save(phase="idle", pending=False, error=None)
            else:
                raise ValueError("Unknown enclosure action")
            return self.status(tester_id)

    def require_no_rf(self):
        if self.state["pending"]:
            raise RuntimeError(
                "Loaded firmware is reserved for fresh setup/native attachment; static or standalone RF is unavailable"
            )

    def require_action(self, tester_id, action, mode, operator_reset=None):
        if not self.state["pending"]:
            return
        if self.state.get("tester_id") != tester_id:
            raise RuntimeError("Loaded firmware belongs to another tester")
        if self.state["phase"] not in {"setup", "ready"}:
            raise RuntimeError("Complete reassembly and fresh setup before starting this action")
        if (
            operator_reset is True
            or action not in {"preflight", "free_play"}
            or (action == "free_play" and mode != "native_internal")
        ):
            raise RuntimeError(
                "Retained firmware requires native capture without RESET, or explicit normal-boot restoration"
            )

    def prepare_preflight(self, tester_id, command):
        with self.lock:
            if not self.state["pending"]:
                return None
            self.require_action(tester_id, "preflight", None)
            if self.state.get("health_pending"):
                raise RuntimeError("A retained-runtime check is already pending")
            proof = self._proof()
            identity = uuid.uuid4().hex
            folder = self.root / "health" / identity
            self._save(
                phase="setup",
                health_pending={
                    "id": identity,
                    "folder": str(folder),
                    "reassembly_token": self.state["reassembly_token"],
                },
            )
            command.extend(
                [
                    "--retained-iwr-receipt",
                    proof["path"],
                    "--clock-package",
                    str(self.package),
                    "--retained-iwr-output",
                    str(folder),
                    "--retained-iwr-plan",
                    self.capture_plan,
                ]
            )
            return identity

    def finish_preflight(self, tester_id, identity, return_code):
        with self.lock:
            pending = self.state.get("health_pending")
            if (
                not pending
                or pending["id"] != identity
                or pending["reassembly_token"] != self.state.get("reassembly_token")
            ):
                return
            try:
                proof = self._proof()
                path = Path(pending["folder"]) / "health.json"
                health = inspect_health(path, Path(proof["path"]), proof["context"])
                self._save(
                    phase="setup",
                    health_pending=None,
                    health={"path": str(path), "sha256": health["sha256"]},
                    confirmation=None,
                    unit_check_ok=return_code == 0,
                    message="Retained IWR verified. Complete fresh physical and camera setup.",
                )
            except (OSError, ValueError, RuntimeError, KeyError) as error:
                self._save(
                    phase="failed",
                    health_pending=None,
                    error=repr(error),
                    message="Retained IWR check failed. Restore normal boot before retrying.",
                )

    def require_health(self, tester_id):
        if not self.state["pending"]:
            return None
        self.require_action(tester_id, "preflight", None)
        if self.state.get("health_pending") or not self.state.get("health"):
            raise RuntimeError("Run Check the unit after reassembly before confirming setup")
        if not self.state.get("unit_check_ok"):
            raise RuntimeError("Complete a successful Check the unit, including OPS and camera")
        proof = self._proof()
        health = inspect_health(
            Path(self.state["health"]["path"]), Path(proof["path"]), proof["context"]
        )
        if health["sha256"] != self.state["health"]["sha256"]:
            raise RuntimeError("Retained health receipt changed")
        return health

    def abort_preflight(self, identity, error):
        with self.lock:
            if (self.state.get("health_pending") or {}).get("id") == identity:
                self._save(
                    phase="failed", health_pending=None, error=repr(error), unit_check_ok=False
                )

    def lineage(self, tester_id):
        state = self.state
        if not state["pending"]:
            return {}
        if state.get("tester_id") != tester_id:
            raise RuntimeError("Retained firmware belongs to another tester")
        return {
            "enclosure_startup": {
                "preload_sha256": state.get("preload_sha256"),
                "reassembly_token": state.get("reassembly_token"),
                "health_sha256": (state.get("health") or {}).get("sha256"),
            }
        }

    def record_confirmation(self, tester_id, path):
        with self.lock:
            if not self.state["pending"]:
                return
            self.require_health(tester_id)
            confirmation = json.loads(read_regular(path))
            self._save(
                phase="setup",
                confirmation={
                    "path": str(path),
                    "sha256": digest(path),
                    "confirmation_id": confirmation["confirmation_id"],
                    "config_hash": confirmation["config_hash"],
                },
            )

    def mark_ready(self, tester_id, fresh_setup):
        with self.lock:
            self.require_health(tester_id)
            confirmation = self.state.get("confirmation")
            if (
                not confirmation
                or digest(Path(confirmation["path"])) != confirmation["sha256"]
                or fresh_setup["confirmation_id"] != confirmation["confirmation_id"]
            ):
                raise RuntimeError("A fresh post-health confirmation is required")
            if (
                self.state["phase"] != "ready"
                or self.state.get("guided_epoch_id") != fresh_setup["guided_epoch_id"]
            ):
                self._save(
                    phase="ready",
                    guided_epoch_id=fresh_setup["guided_epoch_id"],
                    message="Fresh setup complete. Start native capture without another load.",
                )

    def claim(self, tester_id, fresh_setup, control, run_id, *, prepare=None):
        with self.lock:
            if not self.state["pending"]:
                return None
            self.require_health(tester_id)
            confirmation = self.state.get("confirmation")
            if (
                not confirmation
                or digest(Path(confirmation["path"])) != confirmation["sha256"]
                or fresh_setup["confirmation_id"] != confirmation["confirmation_id"]
                or fresh_setup["config_hash"] != confirmation["config_hash"]
                or fresh_setup["reassembly_token"] != self.state["reassembly_token"]
            ):
                raise RuntimeError("Fresh post-health setup confirmation is required")
            from openflight.camera.enclosure_handoff import reserve_handoff

            self._save(
                phase="claimed",
                run_id=run_id,
                control=str(control),
                message="Native handoff reserved; it cannot be retried or reloaded silently.",
            )
            if prepare is not None:
                prepare()
            return reserve_handoff(
                Path(self.state["preload"]),
                Path(self.state["health"]["path"]),
                self.state["context"],
                fresh_setup,
                control,
                run_id,
            )


def runtime_tools(source):
    scripts = Path(source).resolve() / "scripts/hardware-test"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    module = importlib.import_module("tester_sync_session")
    if Path(module.__file__).resolve() != scripts / "tester_sync_session.py":
        raise ValueError("Runtime tools belong to another source checkout")
    return module


PRELOAD_SCHEMA = "openflight.enclosure_preload.v1"
KERNEL_FILES = ("preload-kernel-before.bin", "preload-kernel-after.bin")


def read_regular(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Required regular evidence file unavailable: {path.name}")
    return path.read_bytes()


def digest(path: Path) -> str:
    return hashlib.sha256(read_regular(path)).hexdigest()


def write_json(path: Path, value, *, exclusive=False):
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write("\n")
        if exclusive:
            os.link(temporary, path)
        else:
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def keep_bytes(path: Path, raw: bytes) -> None:
    if path.exists():
        if read_regular(path) != raw:
            raise ValueError("Refusing to overwrite retained evidence")
    else:
        with path.open("xb") as stream:
            stream.write(raw)


def validate_kernel_continuity(before: bytes, after: bytes, usb: dict) -> None:
    """Require the preserved full history and no new target USB/reset/driver event."""
    if (
        not isinstance(before, bytes)
        or not before
        or not before.endswith(b"\n")
        or not isinstance(after, bytes)
        or not after.endswith(b"\n")
        or not after.startswith(before)
    ):
        raise ValueError("Kernel history unavailable, truncated or changed")
    if not all(usb.get(key) for key in ("device", "serial_number", "location", "vid", "pid")):
        raise ValueError("Actual USB enumeration identity is incomplete")
    tokens = (
        Path(usb["device"]).name,
        usb["serial_number"],
        "usb " + usb["location"].split(":")[0],
    )
    for line in after[len(before) :].decode("utf-8", errors="strict").splitlines():
        if any(
            re.search(r"(?<![\w.-])" + re.escape(token) + r"(?![\w.-])", line) for token in tokens
        ) and re.search(
            r"disconnect|new .*USB|reset|cp210|failed|error|converter|device number", line, re.I
        ):
            raise ValueError("Target USB continuity or driver/close state changed")


def read_kernel_history() -> bytes:
    completed = subprocess.run(
        ["sudo", "-n", "dmesg", "--color=never", "--time-format=raw"],
        capture_output=True,
        timeout=5,
        check=False,
    )
    if (
        completed.returncode
        or completed.stderr
        or not re.search(rb"^\[\s*[0-9]+\.[0-9]+\]", completed.stdout, re.M)
    ):
        raise ValueError("Complete kernel history could not be collected")
    return completed.stdout


def enumerate_usb(port: str) -> dict:
    from serial.tools import list_ports  # pylint: disable=import-outside-toplevel

    matches = [
        item
        for item in list_ports.comports()
        if Path(item.device).resolve() == Path(port).resolve()
    ]
    if len(matches) != 1:
        raise ValueError("Selected IWR USB enumeration is unavailable or ambiguous")
    item = matches[0]
    result = {
        key: getattr(item, key, None)
        for key in ("device", "vid", "pid", "serial_number", "location", "interface")
    }
    validate_kernel_continuity(b"kernel\n", b"kernel\n", result)
    return result


def source_identity(root: Path) -> dict:
    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(root), *args], timeout=5, text=True
        ).strip()

    if git("status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("Preload requires an unchanged clean source checkout")
    paths = sorted(
        [*root.joinpath("src").rglob("*.py"), *root.joinpath("scripts/hardware-test").glob("*.py")]
    )
    return {
        "head": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "files": {str(path.relative_to(root)): digest(path) for path in paths},
    }


def runtime_context(
    package: Path, source: Path, capture_plan: str, host_boot: str, port: str
) -> dict:
    return {
        "host_boot": host_boot,
        "source": source_identity(source),
        "manifest_sha256": digest(package / "MANIFEST.json"),
        "capture_plan": capture_plan,
        "usb_identity": enumerate_usb(port),
    }


def seal_preload(folder: Path, context: dict, kernel_before: bytes, kernel_after: bytes) -> Path:
    for name, raw in zip(KERNEL_FILES, (kernel_before, kernel_after), strict=True):
        keep_bytes(folder / name, raw)
    validate_kernel_continuity(kernel_before, kernel_after, context["usb_identity"])
    prior = sync_resume.inspect_prior(
        folder, manifest_sha256=context["manifest_sha256"], capture_plan=context["capture_plan"]
    )
    receipt = {
        "schema": PRELOAD_SCHEMA,
        "context": context,
        "prior": prior,
        "files": {name: digest(folder / name) for name in (*sync_resume.FILES, *KERNEL_FILES)},
        "physical_timing_qualified": False,
    }
    path = folder / "preload.json"
    write_json(path, receipt, exclusive=True)
    return path


def inspect_preload(path: Path, context: dict) -> dict:
    raw = read_regular(path)
    receipt = json.loads(raw)
    if receipt.get("schema") != PRELOAD_SCHEMA or receipt.get("context") != context:
        raise ValueError("Preload source/host/package/plan/USB context changed")
    folder = path.parent
    names = (*sync_resume.FILES, *KERNEL_FILES)
    if receipt.get("files") != {name: digest(folder / name) for name in names}:
        raise ValueError("Original preload evidence changed")
    validate_kernel_continuity(
        read_regular(folder / KERNEL_FILES[0]),
        read_regular(folder / KERNEL_FILES[1]),
        context["usb_identity"],
    )
    prior = sync_resume.inspect_prior(
        folder, manifest_sha256=context["manifest_sha256"], capture_plan=context["capture_plan"]
    )
    if receipt.get("prior") != prior:
        raise ValueError("Preload no longer satisfies original zero-RF proof")
    return {**receipt, "sha256": hashlib.sha256(raw).hexdigest(), "path": str(path.resolve())}


HEALTH_FILES = (
    "iwr-exchanges.json",
    "attachment.json",
    "health-kernel-before.bin",
    "health-kernel-after.bin",
)


def _health_evidence(output, preload, context, attachment, release):
    if (output / "failure.json").exists() or any(
        release.get(key) is not True for key in ("uart_closed", "resources_released")
    ):
        raise ValueError("Failed or uncertain health attachment cannot authorize setup")
    runtime = preload["prior"]["runtime"]
    if (
        attachment.get("runtime") != runtime
        or attachment.get("host_boot") != context["host_boot"]
        or attachment.get("read_only") is not True
        or attachment.get("reused_clock_mapping") is not False
        or attachment.get("context", {}).get("build") != preload["prior"]["build"]
        or attachment.get("context", {}).get("boot") != runtime
        or attachment.get("context", {}).get("frame_seq") != 0
        or json.loads(read_regular(output / "attachment.json")) != attachment
    ):
        raise ValueError("Health attachment does not bind the original pristine runtime")
    rows = json.loads(read_regular(output / "iwr-exchanges.json"))
    if (
        not isinstance(rows, list)
        or len(rows) != 5
        or [rows[index].get("command") for index in (1, 2, 4)]
        != ["stats", "triggerLog result", "stats"]
    ):
        raise ValueError("Health journal is not the bounded read-only attachment")
    previous = -1
    nonces = set()
    for index, row in enumerate(rows):
        command = row.get("command", "")
        stamps = [
            row.get(key) for key in ("before_ns", "write_return_ns", "cli_ready_ns", "after_ns")
        ]
        if (
            row.get("error") is not None
            or any(type(value) is not int for value in stamps)
            or stamps != sorted(stamps)
            or stamps[0] <= previous
            or row.get("written_bytes") != len(command) + 1
        ):
            raise ValueError("Health UART exchange is partial or unordered")
        previous = stamps[-1]
        raw = base64.b64decode(row["received_b64"], validate=True).replace(b"\r\n", b"\n")
        if index in (0, 3):
            match = re.fullmatch(
                r"triggerLog clockProbe ([0-9a-f]{8}) ([0-9a-f]{8}) ([0-9a-f]{8})", command
            )
            if (
                not match
                or int(match[3], 16) != index // 3
                or match[1] + match[2] == runtime
                or not int(match[1] + match[2], 16)
            ):
                raise ValueError("Health identity request is not a fresh read-only probe")
            nonce, sequence = match[1] + match[2], index // 3
            if nonce in nonces:
                raise ValueError("Health probe nonce was reused")
            nonces.add(nonce)
            pattern = (
                rf"OFCLKPROBE1 build={preload['prior']['build']} request={nonce} boot={runtime} seq={sequence} tick_hz=200000000 counter_bits=32\n"
                rf"OFCLKSTAMP1 rx_tick=[0-9]+ tx_tick=[0-9]+ frame_seq=0 physical=unqualified\n"
                rf"OFCLKPROBEEND1 request={nonce} seq={sequence}\nDone\nl3dump:/>"
            )
            if not re.fullmatch(pattern, raw.decode("ascii")):
                raise ValueError("Health probe runtime/build or zero-RF counter changed")
        elif index in (1, 4):
            sync_resume.pristine_stats(raw)
        else:
            fields = sync_resume._fields(raw, "result ")
            if (
                fields.get("shot") != "0"
                or fields.get("ready") != "0"
                or raw.splitlines().count(b"Done") != 2
                or not raw.endswith(b"\nDone\nDone\nl3dump:/>")
                or b"Error" in raw
            ):
                raise ValueError("Health attachment has a held result or unknown UART framing")


def seal_health(
    output: Path,
    preload_path: Path,
    context: dict,
    kernel_before: bytes,
    kernel_after: bytes,
    attachment: dict,
    release: dict,
) -> Path:
    for name, raw in zip(HEALTH_FILES[2:], (kernel_before, kernel_after), strict=True):
        keep_bytes(output / name, raw)
    preload = inspect_preload(preload_path, context)
    validate_kernel_continuity(
        read_regular(preload_path.parent / KERNEL_FILES[1]), kernel_before, context["usb_identity"]
    )
    validate_kernel_continuity(kernel_before, kernel_after, context["usb_identity"])
    _health_evidence(output, preload, context, attachment, release)
    path = output / "health.json"
    write_json(
        path,
        {
            "schema": "openflight.enclosure_health.v1",
            "context": context,
            "preload_sha256": preload["sha256"],
            "runtime": preload["prior"]["runtime"],
            "release": release,
            "files": {name: digest(output / name) for name in HEALTH_FILES},
            "physical_timing_qualified": False,
        },
        exclusive=True,
    )
    return path


def inspect_health(path: Path, preload_path: Path, context: dict) -> dict:
    raw = read_regular(path)
    receipt = json.loads(raw)
    preload = inspect_preload(preload_path, context)
    output = path.parent
    if (
        receipt.get("schema") != "openflight.enclosure_health.v1"
        or receipt.get("context") != context
        or receipt.get("preload_sha256") != preload["sha256"]
        or receipt.get("runtime") != preload["prior"]["runtime"]
        or receipt.get("files") != {name: digest(output / name) for name in HEALTH_FILES}
    ):
        raise ValueError("Health receipt or original evidence changed")
    validate_kernel_continuity(
        read_regular(preload_path.parent / KERNEL_FILES[1]),
        read_regular(output / HEALTH_FILES[2]),
        context["usb_identity"],
    )
    validate_kernel_continuity(
        read_regular(output / HEALTH_FILES[2]),
        read_regular(output / HEALTH_FILES[3]),
        context["usb_identity"],
    )
    _health_evidence(
        output,
        preload,
        context,
        json.loads(read_regular(output / "attachment.json")),
        receipt["release"],
    )
    return {**receipt, "sha256": hashlib.sha256(raw).hexdigest(), "path": str(path.resolve())}
