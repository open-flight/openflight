"""One no-shot S! -> GPIO27 -> production camera control; timing stays unqualified."""

import argparse
import base64
import json
import math
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ops_sample_clock import dump_summary  # noqa: E402
from tester_sync_session import camera_evidence  # noqa: E402

from openflight.camera import swing_exposure  # noqa: E402
from openflight.camera.optical_quality import controls_match  # noqa: E402
from openflight.capture_trigger import CaptureRequest  # noqa: E402
from openflight.ops_sync import analyze_recording  # noqa: E402


def read_rows(folder, name):
    """Read retained evidence without treating absent acquisition as success."""
    return [json.loads(line) for line in (folder / name).read_text().splitlines() if line]


def verify(folder, rig):
    """Require original UART, a unique associated pulse, and the same saved camera event."""
    evidence = rig.radar.last_hardware_capture_evidence
    outcome = evidence.get("outcome") if isinstance(evidence, dict) else None
    if (
        outcome != "capture"
        or not rig.native_capture
        or rig.ops_capture_origin != "software_control"
    ):
        raise ValueError(f"no accepted OPS software-control capture: outcome={outcome!r}")
    raw = base64.b64decode(evidence["raw_capture_base64"], validate=True)
    if raw != (folder / "ops-response.raw").read_bytes():
        raise ValueError("OPS response differs from original UART bytes")
    summary = dump_summary(raw, rig.pre_trigger_segments)
    command = evidence.get("software_trigger_command") or {}
    serial_rows = read_rows(folder, "ops-serial.jsonl")
    writes = [
        row
        for row in serial_rows
        if row.get("type") == "write"
        and base64.b64decode(row["bytes_base64"], validate=True) == b"S!\r"
    ]
    requests = [
        row
        for row in read_rows(folder, "ops-control.jsonl")
        if row.get("type") == "software_control_capture_request"
    ]
    if (
        rig.ops_capture_origin != "software_control"
        or not rig.native_capture
        or evidence.get("outcome") != "capture"
        or evidence.get("error") is not None
        or evidence.get("arm_command_error") is not None
        or evidence.get("evidence_issues") != []
        or evidence.get("notifications") != []
        or evidence.get("boot_id") != rig.boot_id
        or evidence.get("raw_sha256") != summary["raw_sha256"]
        or evidence.get("raw_bytes_received") != len(raw)
        or command.get("bytes_written") != 3
        or command.get("error") is not None
        or type(command.get("flush_return_mono_ns")) is not int
        or b'"trigger_velocity_detected"' in raw
        or len(writes) != 1
        or writes[0].get("written_bytes") != 3
        or len(requests) != 1
        or requests[0].get("outcome") != "requested"
        or requests[0].get("arm_id") != rig.arm_id
    ):
        raise ValueError("one verified software-control S! capture required")
    audit = analyze_recording(
        read_rows(folder, "gpio.jsonl"),
        [
            {
                **evidence,
                **summary,
                "dump_complete": True,
            }
        ],
    )
    if audit["stream_issues"] or len(audit["captures"]) != 1:
        raise ValueError("clean GPIO recording required")
    capture = audit["captures"][0]
    if capture["status"] != "associated_unqualified":
        raise ValueError("one associated GPIO pulse required")
    stamps = [
        command.get(key)
        for key in ("started_mono_ns", "write_return_mono_ns", "flush_return_mono_ns")
    ]
    if (
        any(type(stamp) is not int for stamp in stamps)
        or stamps != sorted(stamps)
        or not stamps[0] <= capture["pulse"]["rising_ns"]
        or stamps[-1] > evidence["dump_start_mono_ns"]
    ):
        raise ValueError("GPIO pulse must follow the observed software request write")
    routing = read_rows(folder, "routing.jsonl")
    camera_root = rig.camera.output_dir.parent if getattr(rig, "keep_camera", False) else folder
    camera = camera_evidence(camera_root, rig)
    if len(routing) != 1 or camera["status"] != "captured":
        raise ValueError("one routed saved camera clip required")
    route = routing[0]
    request = route.get("request", {})
    typed = CaptureRequest(
        **{
            key: request[key]
            for key in (
                "event_id",
                "source",
                "boot_id",
                "arm_id",
                "received_mono_ns",
                "observer_wall_s",
            )
        },
        kernel_mono_interval_ns=tuple(request["kernel_mono_interval_ns"]),
    )
    clip = camera["clips"][0]
    metadata = json.loads((camera_root / clip["metadata"]).read_text())
    saved_request = metadata.get("trigger_clocks", {}).get("capture_request", {})
    if (
        route.get("status") != "dispatched"
        or route.get("consumers") != {"camera": {"status": "accepted"}}
        or request != typed.to_dict()
        or request.get("source") != "ops_requested_capture"
        or request.get("boot_id") != rig.boot_id
        or request.get("arm_id") != rig.arm_id
        or not request.get("event_id")
        or clip["event_id"] != request["event_id"]
        or saved_request != request
        or request.get("kernel_mono_interval_ns") != [capture["pulse"]["rising_ns"]] * 2
    ):
        raise ValueError("saved clip does not match the accepted GPIO capture request")
    settings = rig.camera.settings
    count = clip["pre_frames"] + clip["post_frames"]
    with np.load(
        camera_root / Path(clip["metadata"]).parent / "frames.npz", allow_pickle=False
    ) as arrays:
        if (
            np.shape(arrays["frames"]) != (count, settings.height, settings.width)
            or clip["pre_frames"] != settings.pre_frames
            or metadata.get("frame_count") != count
        ):
            raise ValueError(
                "saved camera dimensions or pre/post counts differ from requested mode"
            )
        clocks = metadata["trigger_clocks"]
        bounds = clocks["boottime_minus_monotonic_bounds_ns"]
        event_interval = [
            request["kernel_mono_interval_ns"][index] + bounds[index] for index in range(2)
        ]
        cut = event_interval[1]
        sensor = np.asarray(arrays["sensor_timestamp_ns"])
        tail_count = int(np.count_nonzero(sensor > cut))
        exposure_pre = int(np.count_nonzero(sensor <= clocks["boottime_ns"]))
        if (
            clocks["capture_event_boottime_interval_ns"] != event_interval
            or not np.array_equal(arrays["capture_event_boottime_interval_ns"], event_interval)
            or metadata.get("tail_after_sensor_ns") != cut
            or tail_count != settings.post_frames
            or metadata.get("post_tail_frames_by_sensor_timestamp") != tail_count
            or metadata.get("pre_trigger_frames_by_exposure") != exposure_pre
        ):
            raise ValueError(
                "saved sensor tail differs from the mapped capture event or required tail"
            )
        expected_scalars = {
            "pre_trigger_count": settings.pre_frames,
            "tail_after_sensor_ns": cut,
            "pre_trigger_count_by_capture_event": count - tail_count,
            "pre_trigger_count_by_exposure": exposure_pre,
            "trigger_boottime_ns": clocks["boottime_ns"],
        }
        for key, expected in expected_scalars.items():
            value = np.asarray(arrays[key])
            if np.shape(value) != () or value.dtype.kind not in "iu" or int(value) != expected:
                raise ValueError(f"saved camera sensor-tail field differs: {key}")
        controls = {}
        for key in ("exposure_us", "analogue_gain"):
            values = arrays[key]
            if np.shape(values) != (count,) or not np.all(np.isfinite(values) & (values > 0)):
                raise ValueError("saved camera control arrays incomplete")
            controls[key] = {"min": float(np.min(values)), "max": float(np.max(values))}
        if not getattr(rig, "keep_camera", False) and not all(
            controls_match(settings.exposure_us, settings.gain, exposure, gain)
            for exposure, gain in zip(arrays["exposure_us"], arrays["analogue_gain"])
        ):
            raise ValueError("saved camera controls differ from requested diagnostic profile")
    camera["saved_profile"] = {
        "width": settings.width,
        "height": settings.height,
        "frame_count": count,
        "post_tail_frames_by_sensor_timestamp": tail_count,
        "tail_after_sensor_ns": cut,
        "observed_controls": controls,
        "controls_policy": "preserved_session_profile"
        if getattr(rig, "keep_camera", False)
        else "fixed_diagnostic_profile",
    }
    return {
        "ops_summary": summary,
        "gpio_audit": audit,
        "camera_evidence": camera,
        "camera_root": str(camera_root),
        "capture_request": request,
    }


def detach_borrowed_captures(rig):
    """Retain and detach only this control's exact arm, even after verification fails."""
    retained = []
    for metadata in rig.camera.output_dir.rglob("metadata.json"):
        event = (
            json.loads(metadata.read_text()).get("trigger_clocks", {}).get("capture_request", {})
        )
        if event.get("arm_id") != rig.arm_id or event.get("boot_id") != rig.boot_id:
            continue
        target = rig.folder / "camera" / metadata.parent.name
        target.parent.mkdir(exist_ok=True)
        shutil.copytree(metadata.parent, target)
        if not rig.camera.detach_control_capture(metadata.parent):
            raise ValueError("manual camera capture was not detached from shot matching")
        retained.append(str(target))
    return retained


def wait_camera(camera, *, warm, timeout_s=5, now=time.monotonic, sleep=time.sleep):
    """Bound operational readiness; callback age does not qualify physical frame timing."""
    deadline = now() + timeout_s
    snapshot = {}
    while now() < deadline:
        snapshot = camera.ready_snapshot()
        age = snapshot.get("latest_frame_age_s")
        fresh = (
            isinstance(age, (int, float))
            and not isinstance(age, bool)
            and math.isfinite(age)
            and 0 <= age <= 0.25
        )
        buffered, required = snapshot.get("buffered_frames"), snapshot.get("required_pre_frames")
        ready = (
            snapshot.get("running") is True
            and fresh
            and type(buffered) is int
            and type(required) is int
            and required > 0
            and buffered >= required
        )
        quiet = not any(
            snapshot.get(key)
            for key in ("collecting_tail", "awaiting_handoff", "saving", "pending_saves")
        )
        if ready and quiet:
            return snapshot
        sleep(0.02)
    raise TimeoutError(f"camera {'prebuffer' if warm else 'tail/save'} deadline: {snapshot!r}")


def run_control(
    folder,
    rig,
    *,
    collect_iwr=None,
    collect_iwr_first=None,
    start_iwr=None,
    result_name="RESULT.json",
    now=time.monotonic,
    sleep=time.sleep,
):
    """Always close ownership, preserving partial UART and cleanup failures."""
    if collect_iwr is not None and collect_iwr_first is not None:
        raise ValueError("select one IWR collection order")
    if start_iwr is not None and collect_iwr_first is None:
        raise ValueError("IWR startup requires IWR-first collection")
    iwr_used = collect_iwr is not None or collect_iwr_first is not None
    result = {
        "status": "failed",
        "acquisition_mode": "software_control",
        "iwr_used": iwr_used,
        "production_self_trigger": False,
        "sound_gpio_used": False,
        "physical_timing_qualified": False,
        "sample_mapping": None,
        "errors": [],
    }
    interruption = None
    try:
        rig.prepare()
        result["ops_rearm_settle"] = {"requested_s": 0.35, "started_mono_s": now()}
        sleep(0.35)
        result["ops_rearm_settle"]["completed_mono_s"] = now()
        result["camera_ready"] = wait_camera(rig.camera, warm=True, now=now, sleep=sleep)
        if start_iwr is not None:
            result["iwr_start"] = start_iwr()
        rig.start_wait()
        if collect_iwr_first is not None:
            result["iwr_raw"] = collect_iwr_first(rig.request_software_control_capture)
        else:
            if not rig.request_software_control_capture():
                raise RuntimeError("software capture request refused")
            if collect_iwr is not None:
                result["iwr_raw"] = collect_iwr()
        rig.capture_thread.join(rig.wait_s + 9)
        if rig.capture_thread.is_alive():
            raise TimeoutError("OPS reader exceeded capture bound")
        result["camera_settled"] = wait_camera(rig.camera, warm=False, now=now, sleep=sleep)
    except BaseException as error:  # Preserve interruption as a failed bounded control.
        result["errors"].append({"component": "acquisition", "error": repr(error)})
        if (
            iwr_used
            and isinstance(error, (InterruptedError, KeyboardInterrupt))
            and not getattr(error, "pause_attempt", False)
        ):
            interruption = error
    finally:
        try:
            rig.close()
        except BaseException as error:
            result["errors"].append({"component": "cleanup", "error": repr(error)})
        try:
            worker = getattr(rig.camera, "_worker", None)
            camera_state = rig.camera.ready_snapshot()
            result["cleanup"] = {
                "camera_worker_alive": worker is not None and worker.is_alive(),
                "camera_running": camera_state.get("running"),
                "ops_serial_open": bool(
                    getattr(getattr(rig.radar, "serial", None), "is_open", False)
                ),
            }
            result["cleanup"]["camera_pending"] = any(
                camera_state.get(key)
                for key in ("collecting_tail", "awaiting_handoff", "saving", "pending_saves")
            )
            owned_active = (
                result["cleanup"]["camera_worker_alive"]
                and not getattr(rig, "keep_camera", False)
                or result["cleanup"]["camera_running"]
                and not getattr(rig, "keep_camera", False)
                or result["cleanup"]["ops_serial_open"]
                and not getattr(rig, "keep_radar", False)
                or result["cleanup"]["camera_pending"]
            )
            if owned_active:
                raise RuntimeError("owned camera or OPS resource remains active after close")
        except Exception as error:
            result["errors"].append({"component": "cleanup-state", "error": repr(error)})
        result["rig_errors"] = list(rig.errors)
        evidence = getattr(rig.radar, "last_hardware_capture_evidence", None)
        try:
            if evidence is not None:
                (rig.folder / "ops-evidence.json").write_text(json.dumps(evidence, indent=2) + "\n")
                (rig.folder / "ops-uart.raw").write_bytes(
                    base64.b64decode(evidence["raw_capture_base64"], validate=True)
                )
            result.update(verify(rig.folder, rig))
        except Exception as error:
            result["errors"].append({"component": "verification", "error": repr(error)})
        if getattr(rig, "keep_camera", False):
            try:
                result["detached_camera_captures"] = detach_borrowed_captures(rig)
                if "camera_evidence" in result:
                    for clip in result["camera_evidence"]["clips"]:
                        clip["metadata"] = str(
                            Path("camera") / Path(clip["metadata"]).parent.name / "metadata.json"
                        )
                    result["camera_root"] = str(rig.folder)
            except Exception as error:
                result["errors"].append({"component": "cleanup-detach", "error": repr(error)})
        if not result["errors"] and not result["rig_errors"]:
            result["status"] = "complete"
        (folder / result_name).write_text(json.dumps(result, indent=2) + "\n")
    if interruption is not None:
        raise interruption
    return result


def require_unowned(*, run=subprocess.run):
    """Refuse competing application/UART owners; camera and GPIO acquire exclusively."""
    owner = run(["fuser", "/dev/ttyAMA0"], capture_output=True, timeout=5, check=False)
    service = run(
        ["systemctl", "is-active", "openflight"], capture_output=True, timeout=5, check=False
    )
    if (
        owner.returncode != 1
        or owner.stdout
        or owner.stderr
        or service.returncode != 3
        or service.stdout.strip() != b"inactive"
        or service.stderr
    ):
        raise RuntimeError("inactive application and unowned OPS UART required")


def build_rig(folder, boot_id, *, wait_s=4):
    """Construct the same diagnostic camera and software OPS owner for both controls."""
    from joint_clock_rig import RigControl
    from record_ops_sync import record_gpio

    from openflight.camera.capture_runtime import CameraCaptureRuntime, CameraCaptureSettings
    from openflight.ops243 import OPS243Radar

    camera = CameraCaptureRuntime(
        output_dir=folder / "camera",
        use_gpio_trigger=False,
        settings=CameraCaptureSettings(
            width=640,
            height=400,
            fps=300,
            pre_ms=200,
            post_ms=150,
            exposure_us=300,
            gain=4,
            auto_exposure=False,
            diagnostic_capture=True,
        ),
        vertical_offset_path=folder.parent / "private-view-offset.txt",
    )
    return RigControl(
        folder=folder,
        boot_id=boot_id,
        radar=OPS243Radar(port="/dev/ttyAMA0"),
        camera=camera,
        recorder=record_gpio,
        mode="software_control",
        wait_s=wait_s,
    )


def execute(args):
    """Hardware path only after explicit opt-in; never opens an IWR device."""
    args.output.mkdir(parents=True, exist_ok=False)
    try:
        swing_exposure.load_config()
        require_unowned()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        rig = build_rig(args.output / "ops-camera", boot, wait_s=args.wait_s)
    except Exception as error:
        (args.output / "RESULT.json").write_text(
            json.dumps(
                {
                    "status": "refused",
                    "error": repr(error),
                    "acquisition_mode": "software_control",
                    "iwr_used": False,
                    "production_self_trigger": False,
                    "physical_timing_qualified": False,
                },
                indent=2,
            )
            + "\n"
        )
        return 1
    return 0 if run_control(args.output, rig)["status"] == "complete" else 1


def main(argv=None):
    """Default preflight opens no devices and does not require a clock package."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--wait-s", type=int, choices=range(4, 31), default=4)
    args = parser.parse_args(argv)
    if not args.execute:
        try:
            swing_exposure.load_config()
        except (OSError, ValueError, TypeError, KeyError) as error:
            parser.error(f"camera configuration validation failed: {error}")
        print(
            json.dumps(
                {
                    "devices_opened": False,
                    "configuration_checked": True,
                    "configuration_check": "structural_only",
                    "acquisition_mode": "software_control",
                    "iwr_used": False,
                    "production_self_trigger": False,
                    "physical_timing_qualified": False,
                }
            )
        )
        return 0
    if args.output is None or args.output.exists():
        parser.error("--execute requires a new, unique --output directory")
    return execute(args)


if __name__ == "__main__":
    raise SystemExit(main())
