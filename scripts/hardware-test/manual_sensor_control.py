"""Explicit three-sensor snapshots on the normal session's existing IWR UART owner."""

import base64
import hashlib
import json
import time

from ops_camera_control import build_rig, require_unowned, run_control
from ops_serial_journal import SerialJournal

from openflight.iwr6843.driver import IWR6843Radar
from openflight.iwr6843.dump import parse_dump


def manual_attempt(collector, files, folder, *, rig=None, sleep=time.sleep):
    """Keep the owned runtime; force raw snapshots without detector or held-result claims."""
    folder.mkdir(exist_ok=False)
    result = {
        "status": "manual_control_failed",
        "control_type": "manual_forced_snapshot",
        "captured_shot": False,
        "native_detection_tested": False,
        "iwr_native_trigger_observed": False,
        "iwr_held_record_used": False,
        "iwr_result_clock_used": False,
        "physical_timing_qualified": False,
        "errors": [],
        "iwr_used": False,
        "pause_requested": False,
    }
    row_start, notice_start = len(collector.rows), len(collector.notice_rows)
    control, interruption, began = None, None, False

    def collect_iwr():
        files.cancelled()
        files.publish(
            "manual_capture",
            message="Capturing manually requested room snapshots; do not strike anything.",
        )
        borrowed = object.__new__(IWR6843Radar)
        uart_rows = []
        with (folder / "iwr-dump-uart.jsonl").open("x", encoding="utf-8") as journal:

            def emit(row):
                uart_rows.append(row)
                journal.write(json.dumps(row) + "\n")
                journal.flush()

            borrowed.ser = SerialJournal(collector.port, emit)
            try:
                raw, timing = collector.read_raw_dump(borrowed)
            except BaseException as error:
                partial = getattr(error, "raw", None)
                if partial is not None:
                    (folder / "iwr-dump.partial.bin").write_bytes(partial)
                raise
        (folder / "iwr-dump.bin").write_bytes(raw)
        writes = [row for row in uart_rows if row["type"] == "write"]
        if (
            len(writes) != 1
            or writes[0]["written_bytes"] != 7
            or base64.b64decode(writes[0]["bytes_base64"], validate=True) != b"l3dump\n"
        ):
            collector.failed = True
            raise ValueError("one complete seven-byte manual l3dump command required")
        if timing.get("transfer_timing", {}).get("cli_ready_ns") is None:
            collector.failed = True
            raise ValueError("manual dump did not return to known CLI framing")
        meta, cube = parse_dump(raw)
        if meta["n_frames"] <= 0 or len(cube) != meta["n_frames"]:
            raise ValueError("complete nonempty IWR frame array required")
        result["iwr_raw"] = {
            **timing,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "frames": meta["n_frames"],
            "source": "manual_l3dump",
            "physical_timing_qualified": False,
        }
        files.cancelled()
        return result["iwr_raw"]

    try:
        files.cancelled()
        if rig is None:
            require_unowned()
        files.publish(
            "manual_capture",
            message="Preparing manual room snapshots; no native detector test or strike.",
        )
        began = True
        collector.begin()
        result["iwr_used"] = True
        state = collector.snapshot()
        if (
            state["capture"]["active"] != "1"
            or state["trigger"]["enabled"] != "0"
            or state["trigger"]["latched"] != "0"
        ):
            raise ValueError(
                "manual capture requires running RF with self-trigger disabled and unlatched"
            )
        rig = rig or build_rig(folder / "ops-camera", collector.host_boot)
        control = run_control(
            folder, rig, collect_iwr=collect_iwr, result_name="ops-camera-control.json", sleep=sleep
        )
        result["ops_camera_control"] = control
        result["errors"].extend(control["errors"])
        if control["rig_errors"] or any(
            error["component"].startswith("cleanup") for error in control["errors"]
        ):
            result["companion_error"] = (
                "OPS/camera cleanup uncertain; preserve evidence and end session"
            )
    except BaseException as error:
        result["errors"].append({"component": "manual-control", "error": repr(error)})
        if isinstance(error, (InterruptedError, KeyboardInterrupt)) and not getattr(
            error, "pause_attempt", False
        ):
            interruption = error
    finally:
        boundary = collector.command_boundary
        collector.command_boundary = None
        try:
            if began:
                collector.finish()
            result["iwr_lifecycle"] = dict(collector.state)
            if collector.failed or (
                collector.state["rf_start_attempted"] and not collector.state["stop_verified"]
            ):
                raise RuntimeError("IWR framing or RF stop uncertain; end session")
            if getattr(collector, "normal_slot_binding", None) and "iwr_raw" in result:
                from normal_slot_clock_capture import collect_slot_clock

                result["iwr_slot_clock"] = collect_slot_clock(collector, folder, manual=True)
        except BaseException as error:
            result["companion_error"] = repr(error)
            result["errors"].append({"component": "iwr-cleanup", "error": repr(error)})
        finally:
            collector.command_boundary = boundary
        result["iwr_exchanges"] = collector.rows[row_start:]
        result["iwr_notices"] = collector.notice_rows[notice_start:]
        if result["iwr_notices"]:
            result["errors"].append(
                {"component": "iwr-origin", "error": "unexpected native notice"}
            )
        if control is not None and control["status"] == "complete" and not result["errors"]:
            result["status"] = "manual_control_complete_unqualified"
        result["pause_requested"] = bool(result["errors"]) and not files.ending
        result["end_requested"] = files.ending
        (folder / "RESULT.json").write_text(json.dumps(result, indent=2) + "\n")
        files.state["attempts"].append(
            {
                "name": folder.name,
                "status": result["status"],
                "control_type": result["control_type"],
                "captured_shot": False,
                "native_detection_tested": False,
                "errors": result["errors"],
            }
        )
    if interruption is not None:
        raise interruption
    if files.ending:
        raise InterruptedError("operator ended manual control session")
    return result
