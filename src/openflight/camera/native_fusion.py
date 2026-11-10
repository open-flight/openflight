"""Experimental native acquisition feeding the normal tester's fusion and kiosk."""

from __future__ import annotations

import atexit
import base64
import hashlib
import importlib
import io
import json
import signal
import sys
import threading
import time
import uuid
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from openflight.camera import iwr_capture_plan, trigger_policy
from openflight.camera.internal_sync_routes import (
    reserve_native_capture,
    validate_stationary_ball_box,
)
from openflight.capture_trigger import CaptureRequest
from openflight.kiosk_extensions import KioskExtension
from openflight.ops_sync import analyze_recording
from openflight.rolling_buffer.trigger import HardwareTriggeredCapture


def prepare_native_pause(*, resuming: bool = False) -> None:
    """Require an idle native owner and cancel queued preparation before a photo pause."""
    from openflight import kiosk_extensions, tester_hooks  # noqa: PLC0415

    with tester_hooks._pause_lock:  # pylint: disable=protected-access
        owners = [
            owner
            for owner in kiosk_extensions.registered()
            if isinstance(owner, NativeFusionExtension)
        ]
        if not owners:
            raise RuntimeError("Wait for the native capture owner before pausing")
        for owner in owners:
            with owner.attempt_lock:
                if (
                    owner.files.state.get("phase") != "next"
                    or owner.files.state.get("command_pending")
                    or owner.worker_alive
                    or not owner.finished.is_set()
                    or owner.iwr_capture is not None
                    or owner.camera_path is not None
                ):
                    raise RuntimeError("Wait for the native capture to finish before pausing")
                owner.files.state["phase_token"] = uuid.uuid4().hex
                owner.files.publish(
                    "next",
                    manual_available=resuming,
                    message="Prepare a new capture when ready."
                    if resuming
                    else "Resume free play, then prepare a new capture.",
                )


def resume_native_pause() -> None:
    """Invalidate pause-era preparation; resuming never starts a capture."""
    prepare_native_pause(resuming=True)


def _verify_iwr_evidence(folder, result, held):
    notice = result.get("iwr_trigger_observation", {})
    for name in ("shot_id", "generation"):
        value = held["record"].get(name)
        if (
            value is None
            or result.get(f"iwr_{name}") != value
            or notice.get(f"expected_{name}") != value
        ):
            raise ValueError(f"IWR {name} differs between this attempt, notice and held result")
    try:
        raw = (folder / "iwr-dump.bin").read_bytes()
    except OSError as error:
        raise ValueError("IWR raw dump is unavailable; originals retained") from error
    saved = result.get("iwr_raw", {})
    if len(raw) != saved.get("bytes") or hashlib.sha256(raw).hexdigest() != saved.get("sha256"):
        raise ValueError("IWR raw dump differs from this attempt's retained size or digest")
    return raw


def _rows(folder, name):
    rows = [json.loads(line) for line in (folder / name).read_text().splitlines()]
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"{name} must contain evidence objects")
    return rows


def bind_radar_attempt(folder, result):
    """Prove software ownership from the IWR request, without qualifying contact."""
    dump_summary = importlib.import_module("ops_sample_clock").dump_summary

    policy = folder / "trigger-policy.json"
    settings = json.loads(policy.read_text()) if policy.exists() else {}
    if not isinstance(settings, dict) or settings.get("policy") != "iwr_led":
        raise ValueError("camera-free ownership requires the IWR-led policy")
    if (
        result.get("status") != "partial"
        or any(key in result for key in ("error", "stop_error", "pre_stop_error"))
        or any(result.get(key) for key in ("aborted", "pause_requested", "end_requested"))
        or result.get("iwr_lifecycle", {}).get("stop_verified") is not True
        or result.get("camera", {}).get("status") != "missing_or_ambiguous"
        or result.get("camera", {}).get("clips")
    ):
        raise ValueError("native attempt is incomplete beyond camera loss")
    if (
        result.get("iwr_trigger_source") != "firmware_self_trigger"
        or result.get("ops_trigger_source") != "iwr_request"
        or result.get("sound_gpio_used") is not False
        or result.get("iwr_forced_capture") is not False
        or result.get("ops_capture_requested") is not True
        or result.get("ops_capture_observed") is not True
    ):
        raise ValueError("IWR-led capture origins are unavailable or mismatched")
    held = json.loads((folder / "iwr-held.json").read_text())
    if not isinstance(held, dict) or not isinstance(held.get("record"), dict):
        raise ValueError("held IWR evidence is malformed")
    raw = _verify_iwr_evidence(folder, result, held)
    timing = result["iwr_raw"]["transfer_timing"]
    transfer_marks = [
        timing[key]
        for key in (
            "request_written_ns",
            "first_byte_ns",
            "header_complete_ns",
            "last_byte_ns",
            "cli_ready_ns",
        )
    ]
    if (
        timing.get("clock") != "host_monotonic_ns"
        or any(
            not isinstance(mark, int) or isinstance(mark, bool) or mark < 0
            for mark in transfer_marks
        )
        or transfer_marks != sorted(transfer_marks)
    ):
        raise ValueError("IWR raw transfer timing is incomplete or malformed")
    notice = json.loads((folder / "iwr-trigger-observation.json").read_text())
    if (
        notice != result["iwr_trigger_observation"]
        or notice.get("schema") != "openflight.iwr-trigger-observation.v1"
        or notice.get("notice_source") not in {"triggered_line", "polled_latch"}
    ):
        raise ValueError("retained IWR notice differs from this attempt")
    radar = folder / "ops-camera"
    routes = _rows(radar, "routing.jsonl")
    dispatched = [row["request"] for row in routes if row.get("status") == "dispatched"]
    if len(dispatched) != 1 or len(routes) != 1:
        raise ValueError("one owned OPS event required")
    request = dispatched[0]
    typed = CaptureRequest(
        **{
            key: tuple(value) if key == "kernel_mono_interval_ns" and value is not None else value
            for key, value in request.items()
            if key in {field.name for field in fields(CaptureRequest)}
        }
    )
    if request != typed.to_dict():
        raise ValueError("capture request serialization or clock provenance differs")
    consumers = routes[0].get("consumers")
    if (
        not isinstance(consumers, dict)
        or set(consumers) != {"camera"}
        or not isinstance(consumers["camera"], dict)
        or consumers["camera"].get("status") not in {"accepted", "rejected", "error"}
    ):
        raise ValueError("camera routing outcome is incomplete or ambiguous")
    rig = json.loads((radar / "RESULT.json").read_text())
    if not isinstance(rig, dict) or not isinstance(rig.get("errors"), list):
        raise ValueError("native companion evidence is malformed")
    errors = rig["errors"]
    if any(not isinstance(error, dict) for error in errors):
        raise ValueError("native companion errors are malformed")
    camera_errors = all(
        error.get("component") == "camera-clock"
        and isinstance(error.get("error"), str)
        or error.get("component") == "capture-routing"
        and error.get("event_id") == typed.event_id
        and isinstance(error.get("consumers"), dict)
        and set(error.get("consumers", {})) == {"camera"}
        and isinstance(error["consumers"]["camera"], dict)
        and error["consumers"]["camera"].get("status") in {"rejected", "error"}
        and error["consumers"] == consumers
        for error in errors
    )
    if (
        not camera_errors
        or (
            consumers["camera"]["status"] != "accepted"
            and not any(error.get("component") == "capture-routing" for error in errors)
        )
        or (
            errors
            and result.get("companion_error")
            != "RuntimeError('joint companion failed; original evidence retained')"
        )
        or (not errors and "companion_error" in result)
    ):
        raise ValueError("native companion failure is not camera-only")
    if (
        typed.source != "ops_requested_capture"
        or typed.boot_id != held["host_boot"]
        or rig.get("host_boot") != typed.boot_id
        or rig.get("arm_id") != typed.arm_id
        or rig.get("acquisition_mode") != "iwr_request"
        or rig.get("ops_capture_origin") != "iwr_request"
        or rig.get("ops_capture_observed") is not True
        or rig.get("ops_software_capture_requested") is not True
        or rig.get("pre_trigger_segments") != settings.get("ops_pre_trigger_segments")
        or rig.get("status") != ("failed" if errors else "complete")
    ):
        raise ValueError("OPS origin, boot or arm ownership differs")
    controls = _rows(radar, "ops-control.jsonl")
    requests = [row for row in controls if row.get("type") == "iwr_capture_request"]
    arms = [row for row in controls if row.get("type") == "arm_completed"]
    if (
        len(requests) != 1
        or len(arms) != 1
        or requests[0].get("outcome") != "requested"
        or requests[0].get("acquisition_mode") != "iwr_request"
        or requests[0].get("iwr_notice") != notice
        or requests[0].get("arm_id") != typed.arm_id
        or arms[0].get("arm_id") != typed.arm_id
    ):
        raise ValueError("one causal IWR notice and OPS request required")
    evidence = _rows(radar, "ops.jsonl")
    if len(evidence) != 1:
        raise ValueError("one complete owned OPS capture required")
    evidence = evidence[0]
    ops_raw = (radar / "ops-response.raw").read_bytes()
    summary = dump_summary(ops_raw, rig["pre_trigger_segments"])
    digest = hashlib.sha256(ops_raw).hexdigest()
    if (
        evidence.get("schema") != "openflight.ops-capture-evidence.v1"
        or evidence.get("boot_id") != typed.boot_id
        or evidence.get("arm_command_error") is not None
        or evidence.get("outcome") != "capture"
        or evidence.get("error") is not None
        or evidence.get("notifications") != []
        or evidence.get("evidence_issues") != []
        or base64.b64decode(evidence["raw_capture_base64"], validate=True) != ops_raw
        or evidence.get("raw_bytes_received") != len(ops_raw)
        or evidence.get("raw_sha256") != digest
        or summary.get("raw_sha256") != digest
        or summary.get("sample_count") != 4096
        or b'"trigger_velocity_detected"' in ops_raw
    ):
        raise ValueError("OPS bytes or capture evidence differ")
    edges = _rows(radar, "gpio.jsonl")
    audit = analyze_recording(edges, [{**evidence, **summary, "dump_complete": True}])
    associated = audit["captures"][0]
    if (
        audit["stream_issues"]
        or audit["boot_id"] != typed.boot_id
        or audit["edge_count"] != 2
        or associated["status"] != "associated_unqualified"
        or edges[0].get("line_offset") != 27
    ):
        raise ValueError("native OPS GPIO recording is incomplete or mismatched")
    command = evidence["software_trigger_command"]
    marks = [
        arms[0]["mono_ns"],
        notice["host_received_mono_ns"],
        command["started_mono_ns"],
        command["write_return_mono_ns"],
        command["flush_return_mono_ns"],
        evidence["dump_start_mono_ns"],
        evidence["response_completed_mono_ns"],
    ]
    requested = requests[0]["mono_ns"]
    finished = result["finished_mono_ns"]
    writes = [
        row
        for row in _rows(radar, "ops-serial.jsonl")
        if row.get("type") == "write"
        and base64.b64decode(row["bytes_base64"], validate=True) == b"S!\r"
    ]
    if (
        any(not isinstance(mark, int) or isinstance(mark, bool) or mark < 0 for mark in marks)
        or marks != sorted(marks)
        or command.get("bytes_written") != 3
        or command.get("error") is not None
        or len(writes) != 1
        or writes[0].get("written_bytes") != 3
        or not isinstance(requested, int)
        or isinstance(requested, bool)
        or not isinstance(finished, int)
        or isinstance(finished, bool)
        or not marks[1] <= requested <= finished
        or marks[-1] > finished
        or not marks[2] <= writes[0]["before_ns"] <= writes[0]["after_ns"] <= marks[3]
        or typed.kernel_mono_interval_ns != (associated["pulse"]["rising_ns"],) * 2
        or typed.received_mono_ns
        != next(row["received_mono_ns"] for row in edges if row.get("edge") == "rising")
        or not marks[2] <= associated["pulse"]["rising_ns"] <= marks[5]
    ):
        raise ValueError("one ordered actual S! write and own GPIO event required")
    association = {
        "status": "experimental_radar_candidate",
        "reason": "camera unavailable; software ownership verified",
        "event_id": typed.event_id,
        "arm_id": typed.arm_id,
        "host_boot": typed.boot_id,
        "iwr_shot_id": held["record"]["shot_id"],
        "iwr_generation": held["record"]["generation"],
        "ops_capture_id": evidence["capture_id"],
        "ops_raw_sha256": digest,
        "iwr_raw_sha256": hashlib.sha256(raw).hexdigest(),
        "gpio_recording_valid": True,
        "camera_available": False,
        "physical_timing_qualified": False,
        "impact_mono_interval_ns": None,
        "limitation": "Causal software ownership does not establish physical impact or sample overlap.",
    }
    return raw, typed, association, ops_raw


def bind_attempt(folder, result):
    """Check identity and actual clip coverage before offering a fusion candidate."""
    if result["status"] != "captured_unqualified":
        raise ValueError("native attempt is incomplete; originals retained")
    held = json.loads((folder / "iwr-held.json").read_text())
    _verify_iwr_evidence(folder, result, held)
    clip = result["camera"]["clips"]
    if len(clip) != 1:
        raise ValueError("one camera event required")
    metadata_path = Path(result["camera_root"]) / clip[0]["metadata"]
    metadata = json.loads(metadata_path.read_text())
    request = metadata["trigger_clocks"]["capture_request"]
    routes = [
        json.loads(line) for line in (folder / "ops-camera/routing.jsonl").read_text().splitlines()
    ]
    dispatched = [row["request"] for row in routes if row["status"] == "dispatched"]
    if len(dispatched) != 1 or dispatched[0] != request or request["boot_id"] != held["host_boot"]:
        raise ValueError("camera and OPS event ownership differs")
    edges = [
        json.loads(line) for line in (folder / "ops-camera/gpio.jsonl").read_text().splitlines()
    ]
    audit = analyze_recording(edges)
    if (
        audit["stream_issues"]
        or audit["boot_id"] != request["boot_id"]
        or edges[0].get("line_offset") != 27
    ):
        raise ValueError(f"native OPS GPIO recording is incomplete or mismatched: {audit}")
    edges = [
        row
        for row in edges
        if row["type"] == "edge" and row["timestamp_ns"] >= request["kernel_mono_interval_ns"][0]
    ]
    if [row["edge"] for row in edges] != ["rising", "falling"]:
        raise ValueError("one complete native OPS pulse required")
    frozen_camera = (metadata_path.parent / "frames.npz").read_bytes()
    with np.load(io.BytesIO(frozen_camera), allow_pickle=False) as arrays:
        stamps = np.asarray(arrays["sensor_timestamp_ns"])
        offset = metadata["trigger_clocks"]["boottime_minus_monotonic_bounds_ns"]
        coverage = [int(stamps[0]) - offset[1], int(stamps[-1]) - offset[0]]
    interval = held["mapping"]["observations"]["frame_start_isr"]["conditional_mono_interval_ns"]
    if interval[1] < coverage[0] or interval[0] > coverage[1]:
        raise ValueError(
            "IWR frame clock is outside this camera clip; do not fuse unrelated triggers"
        )
    association = {
        "status": "experimental_software_candidate",
        "event_id": request["event_id"],
        "arm_id": request["arm_id"],
        "host_boot": request["boot_id"],
        "iwr_shot_id": held["record"]["shot_id"],
        "iwr_generation": held["record"]["generation"],
        "gpio_recording_valid": True,
        "iwr_frame_conditional_mono_interval_ns": interval,
        "camera_coverage_mono_interval_ns": coverage,
        "camera_capture_sha256": hashlib.sha256(frozen_camera).hexdigest(),
        "physical_timing_qualified": False,
        "impact_mono_interval_ns": None,
        "limitation": "Clock coverage is a candidate association, not independent physical event validation.",
    }
    (folder / "fusion-association.json").write_text(json.dumps(association, indent=2) + "\n")
    return metadata_path.parent, association


class NativeCaptureMonitor:
    """Normal IWR runtime adapter; all serial ownership stays with the joint collector."""

    def __init__(self, owner, **_kwargs):
        self.owner = owner
        self.port = owner.collector.port.port
        self.radar = SimpleNamespace(baud=1_041_667, ser=owner.collector.port)

    def start(self, *, armed=True):
        """The RAM runtime is already identified and idle; no GPIO listener is opened."""

    def arm(self):
        """The joint trigger arms from the current observed ball lock."""

    def stop(self):
        """Joint ownership is closed by the extension after acquisition stops."""
        self.owner.stop_acquisition()

    def add_trigger_observer(self, _observer):
        """No sound observer or forced OPS request belongs on this native path."""

    def remove_trigger_observer(self, _observer):
        """No GPIO observer was installed."""

    def ready_snapshot(self):
        """Read flags without touching the UART from the kiosk's status thread."""
        owner = self.owner
        worker = getattr(owner.monitor, "_capture_thread", None)
        return {
            "running": not owner.closed,
            "worker_alive": bool(worker is not None and worker.is_alive()),
            "serial_open": bool(owner.collector.port.is_open),
            "armed": owner.files.state["phase"] == "armed",
            "dumping": owner.files.state["phase"] == "saving",
            "queued": False,
        }

    def capture_for_shot(self, _timestamp, *, timeout_s=0):
        """Consume only the completed capture explicitly bound to the pending attempt."""
        capture, self.owner.iwr_capture = self.owner.iwr_capture, None
        return capture


class NativeFusionTrigger(HardwareTriggeredCapture):
    """Use existing OPS processing after both independent native acquisitions finish."""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def wait_for_trigger(
        self, radar, processor, timeout=30, cancel_event=None, capture_started_callback=None
    ):
        owner = self.owner
        try:
            capture = owner.acquire(radar, processor, cancel_event, capture_started_callback)
            if capture is not None:
                capture._native_strike_identity = {
                    **deepcopy(owner.association or {}),
                    "capture_id": capture.capture_id,
                    "expected_iwr_sha256": getattr(owner, "owned_iwr_sha256", None),
                    "expected_camera_sha256": (owner.association or {}).get(
                        "camera_capture_sha256"
                    ),
                }
            return capture
        except InterruptedError:
            return None
        except Exception as error:
            owner.files.publish("failed", message=str(error), error=repr(error))
            owner.monitor._running = False  # pylint: disable=protected-access
            owner.monitor._stop_event.set()  # pylint: disable=protected-access
            raise


class NativeFusionExtension(KioskExtension):
    """One session's hardware owner; normal fusion, metrics and publication are reused."""

    name = "tester-native-fusion"

    def native_internal_fusion(self):
        """The native path is allowed only while this explicit owner is installed."""
        return True

    def __init__(
        self,
        package,
        control,
        *,
        policy="independent",
        ops_pre_trigger_segments=None,
        capture_plan=iwr_capture_plan.DEFAULT,
        stationary_ball_box=None,
        handoff=None,
    ):
        iwr_capture_plan.phase_line(capture_plan)  # refused before any firmware is loaded
        stationary_ball_box = validate_stationary_ball_box(stationary_ball_box)
        self.capture_plan = capture_plan
        self.policy = trigger_policy.snapshot(policy, ops_pre_trigger_segments)
        if policy == "sound":
            raise ValueError("native acquisition cannot use sound policy")
        saved = Path(control) / "trigger-policy.json"
        if saved.exists() and json.loads(saved.read_text()) != self.policy:
            raise ValueError("run trigger policy differs from launch selection")
        scripts = Path(__file__).resolve().parents[3] / "scripts/hardware-test"
        sys.path.insert(0, str(scripts))
        clock = importlib.import_module("run_joint_clock")
        self.tools = importlib.import_module("tester_sync_session")
        if Path(self.tools.__file__).resolve().parent != scripts:
            raise ValueError("native acquisition helpers belong to another checkout")
        clock.load_package(package, shot_dumps=True)
        self.package = package
        self.handoff = Path(handoff) if handoff is not None else None
        self.normal_slot_clocks = False
        if self.handoff is not None:
            from openflight.camera.clock_package_identity import reviewed_package_identity
            from openflight.camera.enclosure_handoff import inspect_bundle

            receipt = inspect_bundle(self.handoff)
            if self.handoff.resolve() != (Path(control) / "handoff.json").resolve():
                raise ValueError("Native handoff belongs to another control directory")
            if (Path(control) / "handoff-consumed.json").exists() or (
                Path(receipt["preload_original"]).parent / "handoff-consumed.json"
            ).exists():
                raise ValueError("Native handoff already consumed; original run retained")
            identity = reviewed_package_identity(receipt["context"]["manifest_sha256"])
            self.normal_slot_clocks = identity.normal_slot_clocks
        self.files = self.tools.SessionFiles(control)
        self.files.state["normal_slot_clocks"] = self.normal_slot_clocks
        if self.handoff is not None:
            self.files.state["enclosure_handoff"] = {
                "path": str(self.handoff.resolve()),
                "run_id": receipt["reservation"]["run_id"],
                "manifest_sha256": receipt["context"]["manifest_sha256"],
                "normal_slot_clocks": self.normal_slot_clocks,
                "physical_timing_qualified": False,
            }
        self.files.state["trigger_policy"] = deepcopy(self.policy)
        self.files.state["stationary_ball_policy"] = {
            "enabled": stationary_ball_box is not None,
            "qualification": "image_plane_only",
            "radar_camera_association": "unverified",
        }
        if stationary_ball_box is not None:
            self.files.state["stationary_ball_box"] = list(stationary_ball_box)
        self.stack = ExitStack()
        self.collector = self.monitor = self.camera = None
        self.iwr_capture = self.camera_path = self.association = None
        self.trigger_evidence = None
        self.closed, self.worker_alive, self.publishing = False, False, False
        self.finished = threading.Event()
        self.finished.set()
        self.attempt_lock = threading.Lock()
        self.sequence = 0
        self.current_attempt = None
        self.previous_result = None
        self.checkpoint_owner_id = uuid.uuid4().hex
        self.original_camera_match = None
        self.terminating = False

    def on_startup(self, args):
        """Load temporary firmware before normal sensor initialization."""
        from openflight import server

        atexit.register(server._cleanup_hardware_for_shutdown)  # pylint: disable=protected-access
        signal.signal(signal.SIGTERM, self.terminate)
        bootstrap = None
        self.normal_startup = None
        if getattr(self, "normal_native", False):
            from openflight.camera.clock_package_identity import reviewed_package_identity
            from openflight.camera.enclosure_startup import digest
            from openflight.camera.normal_native import NormalNativeStartup

            identity = reviewed_package_identity(digest(Path(self.package) / "MANIFEST.json"))
            if not identity.normal_slot_clocks:
                raise ValueError("Normal native requires a reviewed normal slot-clock package")
            self.normal_slot_clocks = True
            self.files.state["normal_slot_clocks"] = True

            self.normal_startup = NormalNativeStartup(self.files, lambda: server.setup_service)
            self.normal_startup.register(server.app)
            bootstrap = self.normal_startup.serve_bootstrap(
                args.host, args.web_port, server.FRONTEND_DIST_DIR
            )
        try:
            args.iwr6843_config = str(self.open_collector())
            if self.normal_startup is not None:
                if self.collector.state["rf_start_attempted"]:
                    raise RuntimeError("Normal setup requires a pristine never-RF collector")
                self.normal_startup.loaded()
        finally:
            if bootstrap is not None:
                bootstrap.shutdown()
                bootstrap.server_close()
        self.files.publish(
            "next",
            manual_available=True,
            message="Remove the ball and leave the hitting area empty, then prepare an attempt.",
        )
        from flask import jsonify, request

        @server.app.get("/api/native-sync")
        def native_status():
            return jsonify({**self.files.state, "enabled": True})

        def native_command(command):
            from openflight import tester_hooks  # noqa: PLC0415

            payload = request.get_json(silent=True) or {}
            if not isinstance(payload, dict) or not isinstance(payload.get("phase_token"), str):
                return jsonify({"error": "A capture action requires a phase identity"}), 400
            from openflight.session_checkpoint import native_write_lock  # noqa: PLC0415

            with tester_hooks._pause_lock, native_write_lock(self.files.folder):  # pylint: disable=protected-access
                if tester_hooks.free_play_pause:
                    return jsonify({"error": "Resume free play before preparing a capture"}), 409
                if (
                    self.files.state["phase"] != "next"
                    or payload.get("phase_token") != self.files.state["phase_token"]
                    or self.files.state.get("command_pending")
                    or (command == "manual" and not self.files.state.get("manual_available"))
                ):
                    return jsonify({"error": "Native capture phase changed; refresh first"}), 409
                if self.normal_startup is not None:
                    self.normal_startup.require_ready(reserve=True)
                try:
                    reserve_native_capture(self.files.folder, command, payload["phase_token"])
                except RuntimeError as error:
                    if self.normal_startup is not None:
                        self.normal_startup.capture_reserved = False
                    return jsonify({"error": str(error)}), 409
                with (self.files.folder / "commands.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(
                        json.dumps({"command": command, "phase_token": payload["phase_token"]})
                        + "\n"
                    )
                self.files.publish(
                    "next",
                    command_pending=True,
                    manual_available=False,
                    message="Manual no-swing control requested."
                    if command == "manual"
                    else "Preparing a fresh native capture.",
                )
            return jsonify({"accepted": True})

        @server.app.post("/api/native-sync/next")
        def native_next():
            try:
                return native_command("next")
            except RuntimeError as error:
                return jsonify({"error": str(error)}), 409

        @server.app.post("/api/native-sync/manual")
        def native_manual():
            try:
                return native_command("manual")
            except RuntimeError as error:
                return jsonify({"error": str(error)}), 409

    def open_collector(self):
        """Open the shared runtime on the selected plan; the kiosk decodes the same profile."""
        options = {}
        if getattr(self, "normal_native", False):
            options["normal_slot_clocks"] = self.normal_slot_clocks
        if getattr(self, "handoff", None) is not None:
            options = {"handoff": self.handoff, "normal_slot_clocks": self.normal_slot_clocks}
        self.collector = self.stack.enter_context(
            self.tools.open_runtime(
                self.package, self.files, capture_plan=self.capture_plan, **options
            )
        )
        config = self.files.folder / "native-profile.cfg"
        config.write_text("\n".join(self.collector.profile) + "\n")
        return config

    def before_setup_action(self, _section, _action, _payload):
        if getattr(self, "normal_native", False) and (
            (
                getattr(self, "normal_startup", None) is not None
                and self.normal_startup.capture_reserved
            )
            or self.files.state.get("command_pending")
            or self.files.state.get("phase") != "next"
            or self.worker_alive
            or self.publishing
        ):
            return "Wait for the native owner to finish before changing setup"
        return None

    def normal_native_sources(self):
        if getattr(self, "normal_native", False):
            return {"control": self.files.folder, "package": self.package}
        return None

    def camera_trigger_source(self):
        """The camera follows the OPS capture's GPIO edge, requested or native."""
        if (getattr(self, "policy", None) or {}).get("policy") == "iwr_led":
            return "ops_requested_capture"
        return "ops_speed_trigger"

    def iwr_capture_monitor_factory(self):
        """Replace only acquisition; the normal calibrated IWR runtime processes bytes."""
        return lambda **kwargs: NativeCaptureMonitor(self, **kwargs)

    def before_monitor_start(self):
        """Use the existing rolling-buffer processor and normal shot callback."""
        from openflight import server

        self.monitor, self.camera = server.monitor, server.camera_capture_runtime
        self.original_camera_match = self.camera.capture_for_shot
        self.camera.capture_for_shot = self.camera_for_shot
        self.camera.trigger_evidence_for_shot = self.evidence_for_shot
        self.monitor.trigger = NativeFusionTrigger(self)
        self.monitor.radar._send_command("PI")  # pylint: disable=protected-access
        server.camera_capture_config["trigger_source"] = self.camera_trigger_source()
        server.iwr6843_runtime_config["trigger_source"] = "firmware_self_trigger"
        server.iwr6843_runtime_config["physical_timing_qualified"] = False

    def camera_for_shot(self, _timestamp, *, timeout_s=2):
        """Match the saved event identity, never a previous attempt's nearest timestamp."""
        if self.camera_path is None:
            return None
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            capture = self.original_camera_match(None, timeout_s=0)
            if capture is None:
                return None
            if capture.path.resolve() == self.camera_path.resolve():
                self.camera_path = None
                return capture
        return None

    def evidence_for_shot(self, _timestamp):
        """Consume this owned capture's frozen setup without inventing an impact epoch."""
        evidence, self.trigger_evidence = self.trigger_evidence, None
        return deepcopy(evidence)

    def acquire(self, radar, processor, stop, started):
        """One controlled attempt; no new arm until the previous final publication."""
        from openflight import tester_hooks  # noqa: PLC0415
        from openflight.iwr6843.driver import DumpTransferTiming
        from openflight.iwr6843.monitor import IWR6843Capture

        if stop.is_set() and not self.publishing:
            raise InterruptedError("session stopped")
        if self.publishing:
            deadline = time.monotonic() + 60
            stalled = False
            while (
                not self.finished.is_set()
                or self.iwr_capture is not None
                or self.camera_path is not None
            ):
                if stop.is_set():
                    raise InterruptedError("stopped while fusion finished")
                observed = time.monotonic()
                if observed > deadline and not stalled:
                    folder = getattr(self, "current_attempt", None)
                    if folder is not None:
                        (folder / "publication-stall.json").write_text(
                            json.dumps(
                                {
                                    "reason": "publication_not_complete_after_60s",
                                    "observed_host_mono_s": observed,
                                    "captures_reused": False,
                                    "physical_timing_qualified": False,
                                },
                                indent=2,
                            )
                            + "\n"
                        )
                    self.files.publish(
                        "processing",
                        publication_stalled=True,
                        manual_available=False,
                        message="Processing is taking longer than expected. Captures remain owned; wait for completion or Stop safely.",
                    )
                    stalled = True
                time.sleep(0.05)
            self.publishing = False
        while True:
            with tester_hooks._pause_lock:  # pylint: disable=protected-access
                if (
                    not tester_hooks.free_play_pause
                    or tester_hooks.free_play_pause.get("cause") != "checkpoint"
                ):
                    with self.attempt_lock:
                        if getattr(self, "previous_result", None) is not None:
                            self.require_safe_retry(self.current_attempt, self.previous_result)
                        self.iwr_capture = self.camera_path = self.association = None
                        self.trigger_evidence = None
                        self.owned_iwr_sha256 = None
                    self.files.publish(
                        "next",
                        manual_available=True,
                        publication_stalled=False,
                        command_pending=False,
                        message=(
                            "Previous shot not confirmed; capture saved. "
                            if (
                                getattr(self.files, "state", {}).get("strike_corroboration") or {}
                            ).get("status")
                            == "unconfirmed"
                            else ""
                        )
                        + "Remove the ball, leave the hitting area empty, then prepare the next attempt.",
                    )
                    break
            if stop.wait(0.05):
                raise InterruptedError("session stopped during checkpoint pause")
        while True:
            with tester_hooks._pause_lock:  # pylint: disable=protected-access
                if stop.is_set():
                    raise InterruptedError("session stopped")
                command = self.files.command()
                if command in {"next", "manual"} and not tester_hooks.free_play_pause:
                    startup = getattr(self, "normal_startup", None)
                    if startup is not None:
                        startup.require_ready(reserve=True)
                    self.files.publish(
                        "manual_capture" if command == "manual" else "preparing",
                        manual_available=False,
                        message="Manual no-swing control; do not strike anything."
                        if command == "manual"
                        else "Preparing a fresh native capture.",
                    )
                    break
            if stop.wait(0.05):
                raise InterruptedError("session stopped")
        self.sequence += 1
        folder = self.files.folder / f"attempt-{self.sequence:03d}"
        with self.attempt_lock:
            self.current_attempt = folder
        self.worker_alive = True

        def cancelled():
            if stop.is_set():
                raise InterruptedError("session stopped")
            return self.files.cancelled()

        if command == "manual":
            self.manual_control(folder, radar)
            return None

        result = self.tools.attempt(
            self.collector, self.files, folder, camera=self.camera, radar=radar, cancelled=cancelled
        )
        self.previous_result = result
        self.worker_alive = False
        startup = getattr(self, "normal_startup", None)
        if startup is not None:
            (folder / "normal-setup-admission.json").write_text(
                json.dumps(startup.accepted, indent=2) + "\n"
            )
        settings = getattr(self, "policy", trigger_policy.snapshot("independent"))
        (folder / "trigger-policy.json").write_text(json.dumps(settings, indent=2) + "\n")
        if (
            result.get("candidate_unavailable")
            or result.get("expected_no_trigger")
            or not result.get("ops_capture_observed")
        ):
            self.save_policy_decision(folder, result, {"reason": "no_ops_capture"}, settings)
            self.require_safe_retry(folder, result)
            if result.get("candidate_unavailable"):
                self.files.publish(
                    "next",
                    publication_stalled=False,
                    message="Ball candidate changed before arming; evidence saved. Prepare a fresh capture when ready.",
                )
            return None
        try:
            camera_path, association = bind_attempt(folder, result)
            radar_candidate = None
        except (ValueError, KeyError) as error:
            camera_path = None
            association = {
                "status": "unpaired_ops_only",
                "reason": str(error),
                "attempt": folder.name,
                "physical_timing_qualified": False,
                "impact_mono_interval_ns": None,
            }
            radar_candidate = None
            if settings["policy"] == "iwr_led":
                try:
                    radar_candidate = bind_radar_attempt(folder, result)
                    association = radar_candidate[2]
                except (ValueError, KeyError, OSError, TypeError, AttributeError) as refusal:
                    association["radar_ownership_refusal"] = str(refusal)
            (folder / "fusion-association.json").write_text(
                json.dumps(association, indent=2) + "\n"
            )
        if result.get("slot_clock_diagnostic_refusal"):
            association["slot_clock_diagnostic_refusal"] = result["slot_clock_diagnostic_refusal"]
            (folder / "fusion-association.json").write_text(
                json.dumps(association, indent=2) + "\n"
            )
        outcome = self.save_policy_decision(folder, result, association, settings)
        if not outcome["publication_allowed"]:
            self.require_safe_retry(folder, result)
            self.files.publish(
                "next",
                message="Addressed candidate changed; evidence saved. Prepare another attempt."
                if outcome["reason"] == "addressed_candidate_replaced_before_trigger_observation"
                else "Hybrid unconfirmed; evidence saved. Prepare another attempt.",
            )
            return None
        raw = (
            radar_candidate[3].decode("ascii")
            if radar_candidate is not None
            else (folder / "ops-camera/ops-response.raw").read_text()
        )
        try:
            capture = processor.parse_capture(raw)
            decode_error = None if capture is not None else "OPS decoder returned no capture"
        except ValueError as error:
            capture, decode_error = None, str(error)
        if capture is None:
            (folder / "decode-failure.json").write_text(json.dumps({"error": decode_error}) + "\n")
            self.record_stage("decode_failed")
            self.require_safe_retry(folder, result)
            self.files.publish("next", message="Capture could not be decoded; evidence saved.")
            return None
        capture.trigger_type, capture.trigger_timestamp = "hardware", None
        capture.trigger_timestamp_source = "unavailable_unqualified_native_sample_mapping"
        capture.capture_id = association.get("event_id")
        with self.attempt_lock:
            self.camera_path, self.association = camera_path, association
        if camera_path is not None or radar_candidate is not None:
            self.owned_iwr_sha256 = result["iwr_raw"]["sha256"]
            timing = result["iwr_raw"]["transfer_timing"]
            duration = timing["cli_ready_ns"] - timing["request_written_ns"]
            if camera_path is not None:
                with (camera_path / "metadata.json").open() as stream:
                    metadata = json.load(stream)
                request_wall_s = metadata["trigger_clocks"]["capture_request"]["observer_wall_s"]
                self.trigger_evidence = deepcopy(metadata.get("tester_setup"))
                iwr_raw = (folder / "iwr-dump.bin").read_bytes()
            else:
                iwr_raw, request, _association, _ops_raw = radar_candidate
                request_wall_s = request.observer_wall_s
            self.iwr_capture = IWR6843Capture(
                sequence=self.sequence,
                trigger_timestamp=request_wall_s,
                completed_timestamp=time.time(),
                dump_duration_s=duration / 1e9,
                dump_duration_ns=duration,
                raw=iwr_raw,
                path=folder / "iwr-dump.bin",
                # the attempt's own transfer marks, as the kiosk capture path logs them
                dump_transfer_timing=DumpTransferTiming(**timing),
            )
        self.files.publish(
            "processing",
            slot_clock_diagnostic_refusal=result.get("slot_clock_diagnostic_refusal"),
            message=(
                "Camera unavailable; calculating metrics from this attempt's radar evidence."
                if radar_candidate is not None
                else "Normal fusion is calculating this attempt's metrics."
            )
            + (
                " Slot-clock diagnostic refused; timing remains unqualified."
                if result.get("slot_clock_diagnostic_refusal")
                else ""
            ),
        )
        self.record_stage("processing_started")
        if started:
            started()
        return capture

    def manual_control(self, folder, radar):
        """Borrow the session's sensors for raw evidence without entering shot processing."""
        from joint_clock_rig import RigControl
        from manual_sensor_control import manual_attempt
        from record_ops_sync import record_gpio

        rig = RigControl(
            folder=folder / "ops-camera",
            boot_id=self.collector.host_boot,
            radar=radar,
            camera=self.camera,
            recorder=record_gpio,
            keep_camera=True,
            keep_radar=True,
            mode="software_control",
            pre_trigger_segments=self.policy["ops_pre_trigger_segments"],
        )
        try:
            result = manual_attempt(self.collector, self.files, folder, rig=rig)
            self.previous_result = result
            if result.get("companion_error"):
                raise RuntimeError("Manual companion cleanup uncertain; end session")
            self.require_safe_retry(folder, result)
            self.files.publish(
                "next",
                manual_available=True,
                command_pending=False,
                manual_control=result["status"],
                message="Manual control saved; no shot accepted. Prepare a capture when ready."
                if not result["errors"]
                else "Manual control failed; evidence saved and safe retry verified. No shot accepted.",
            )
        finally:
            self.worker_alive = False

    def require_safe_retry(self, folder, result):
        """Retain fresh stopped-runtime proof before permitting another attempt."""
        if result.get("companion_error"):
            raise RuntimeError("Companion cleanup uncertain; end session")
        try:
            proof = self.tools.retry_safety(self.collector, result)
        except Exception as error:  # Evidence survives a strict identity/framing refusal.
            proof = {"available": False, "reason": f"Stopped runtime proof failed: {error!r}"}
        companion_path = folder / "ops-camera" / "RESULT.json"
        companion = json.loads(companion_path.read_text()) if companion_path.exists() else {}
        proof["companion_host_quiet"] = companion.get("host_quiet") is True or (
            not (folder / "ops-camera").exists() and not result.get("ops_capture_observed")
        )
        proof["ops_idle_verified"] = False
        if not proof["companion_host_quiet"]:
            proof.update(
                available=False, reason="Companion workers or idle command uncertain; end session."
            )
        camera = self.camera.ready_snapshot()
        proof["camera_idle"] = not any(
            camera[key]
            for key in ("collecting_tail", "awaiting_handoff", "saving", "pending_saves")
        )
        if not proof["camera_idle"]:
            proof.update(available=False, reason="Camera work is pending; end session.")
        if proof["available"]:
            for clip in (result.get("camera") or {}).get("clips", []):
                path = Path(result["camera_root"]) / Path(clip["metadata"]).parent
                self.camera.detach_control_capture(path)
            if self.camera.ready_snapshot()["saved_captures"]:
                proof.update(
                    available=False, reason="Unclaimed camera captures remain; end session."
                )
        (folder / "retry-safety.json").write_text(json.dumps(proof, indent=2) + "\n")
        if not proof["available"]:
            raise RuntimeError(proof["reason"])
        startup = getattr(self, "normal_startup", None)
        if startup is not None:
            startup.capture_reserved = False

    def save_policy_decision(self, folder, result, association, settings):
        """Retained attempts include failures and no-shot outcomes under every policy."""
        outcome = trigger_policy.decision(
            settings,
            ops=result.get("ops_capture_observed"),
            iwr="iwr_shot_id" in result,
            association=association,
        )
        if result.get("candidate_unavailable"):
            outcome.update(publication_allowed=False, reason="candidate_unavailable_before_iwr_arm")
        if result.get("expected_no_trigger"):
            outcome.update(publication_allowed=False, reason="expected_no_trigger_deadline")
        continuity = deepcopy(result.get("candidate_continuity")) or {
            "status": "unknown",
            "physical_timing_qualified": False,
        }
        association["candidate_continuity"] = continuity
        outcome["candidate_continuity"] = continuity
        if continuity.get("status") == "observed_replaced":
            outcome.update(
                publication_allowed=False,
                reason="addressed_candidate_replaced_before_trigger_observation",
            )
        (folder / "fusion-association.json").write_text(json.dumps(association, indent=2) + "\n")
        (folder / "policy-decision.json").write_text(json.dumps(outcome, indent=2) + "\n")
        return outcome

    def on_shot_detected(self, shot):
        """Freeze this attempt's identity before asynchronous normal enrichment."""
        shot.extras["native_sensor_timing"] = dict(self.association)
        self.save_buffer_coverage(shot)
        self.record_stage("capture_candidate", shot)
        if getattr(shot, "native_strike_required", False):
            self.finished.clear()
            self.publishing = True

    def save_buffer_coverage(self, shot):
        """Each attempt's OPS history before the ball and after it, against its split."""
        folder = getattr(self, "current_attempt", None)
        coverage = getattr(shot, "ops_buffer_coverage", None)
        if folder is None or coverage is None:
            return
        split = (getattr(self, "policy", None) or {}).get(
            "ops_pre_trigger_segments", trigger_policy.NATIVE_OPS_SPLIT
        )
        block_ms = 128 / 30
        record = {
            "ops_pre_trigger_segments": split,
            "planned_history_before_request_ms": split * block_ms,
            "planned_after_request_ms": (32 - split) * block_ms,
            **coverage,
        }
        (folder / "ops-coverage.json").write_text(json.dumps(record, indent=2) + "\n")

    def on_shot_accepted(self, shot):
        """Only accepted shots enter the asynchronous final-publication wait."""
        self.finished.clear()
        self.publishing = True
        self.record_stage("accepted", shot)

    def record_stage(self, stage, shot=None):
        """Record host processing/publication milestones without inventing screen paint."""
        folder = getattr(self, "current_attempt", None)
        if folder is not None:
            with (folder / "publication.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(
                        {
                            "stage": stage,
                            "host_mono_ns": time.monotonic_ns(),
                            "shot_number": getattr(shot, "shot_number", None),
                        }
                    )
                    + "\n"
                )

    def extend_shot_record(self, shot, record):
        """Publish timing qualification alongside the ordinary metric records."""
        if "native_sensor_timing" in shot.extras:
            record["native_sensor_timing"] = shot.extras["native_sensor_timing"]

    def after_shot_published(self, shot, *, update_kind):
        """Release acquisition only after this shot's final normal pipeline output."""
        if getattr(shot, "native_strike_required", False):
            return
        with self.attempt_lock:
            if self.association and shot.extras.get("native_sensor_timing") == self.association:
                self.record_stage("published", shot)
                self.finished.set()

    def on_capture_completed(self, shot, *, background_work_complete):
        """Retain ownership until this candidate's worker has stopped using its sensors."""
        with self.attempt_lock:
            if shot.extras.get("native_sensor_timing") != self.association:
                return
            record = shot.strike_corroboration or {}
            try:
                (self.current_attempt / "strike-corroboration.json").write_text(
                    json.dumps(record, indent=2, allow_nan=False) + "\n"
                )
                if background_work_complete:
                    self.record_stage("capture_completed", shot)
            finally:
                if background_work_complete:
                    self.iwr_capture = self.camera_path = None
                    self.finished.set()
                    self.files.publish(
                        "next",
                        strike_corroboration=record,
                        message=(
                            "Strike corroborated; prepare the next attempt."
                            if record.get("status") == "corroborated"
                            else "Shot not confirmed; capture saved. Prepare the next attempt."
                        ),
                    )
                else:
                    self.files.publish(
                        "processing",
                        strike_corroboration=record,
                        message="Shot not confirmed; capture saved. Waiting for processing to stop before Next.",
                    )

    def ready_light_states(self, states):
        """Keep native setup and processing instructions on the normal readiness light."""
        if states is None or self.files.state["phase"] == "armed":
            return states
        cause = ("amber", self.files.state.get("message") or "Preparing native capture")
        return replace(states, setup_causes=(*states.setup_causes, cause))

    def session_start_config(self, config):
        """Retain declared capture mode without inventing contact or sample timing."""
        config["native_sensor_timing"] = {
            "enabled": True,
            "physical_timing_qualified": False,
            "control_directory": str(self.files.folder),
            "iwr_capture_plan": deepcopy(getattr(self.collector, "capture_plan", None)),
        }
        config["trigger_policy"] = deepcopy(self.policy)
        config["camera_capture"]["trigger_source"] = self.camera_trigger_source()
        config["iwr6843"].update(trigger_source="firmware_self_trigger", trigger_pin_bcm=None)

    def terminate(self, *_args):
        """Let one cleanup owner finish even when the parent sends another Stop signal."""
        if self.terminating:
            return
        self.terminating = True
        from openflight import server

        if server.shutdown_cleanup_started:
            return
        server._cleanup_hardware_for_shutdown()  # pylint: disable=protected-access
        sys.exit(0)

    def on_shutdown(self):
        """Release the same UART lease and retain normal-boot restoration status."""
        if not self.closed:
            self.stop_acquisition()
            self.files.publish(
                "stopped", message="Native fusion session stopped; original data retained."
            )
            self.stack.close()
            self.closed = True

    def before_capture_stop(self):
        """Stop the shared worker before the normal camera and OPS ports close."""
        startup = getattr(self, "normal_startup", None)
        if startup is not None:
            startup.close()
        self.stop_acquisition()

    def after_capture_stop(self):
        """Write final clock exchanges and restoration state before packaging."""
        self.on_shutdown()

    def stop_acquisition(self):
        """Join the UART owner before any adapter, camera or port is closed."""
        if self.monitor is not None:
            self.monitor._running = False  # pylint: disable=protected-access
            self.monitor._stop_event.set()  # pylint: disable=protected-access
            worker = self.monitor._capture_thread  # pylint: disable=protected-access
            if worker is not None and worker is not threading.current_thread():
                worker.join(45)
                if worker.is_alive():
                    self.collector.failed = True
                    raise RuntimeError(
                        "native acquisition did not release its UART within the bound"
                    )
