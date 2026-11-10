"""Bounded handoff of a stopped, never-enabled no-shot history, never a shot resume."""

import base64
import json
import re
from dataclasses import asdict
from pathlib import Path

from openflight.camera.fresh_ram_attachment import digest, inspect_parent, verify_empty_result
from openflight.camera.sync_resume import _fields, pristine_stats

PROFILE = (
    "flushCfg",
    "dfeDataOutputMode 1",
    "channelCfg 15 7 0",
    "adcCfg 2 1",
    "profileCfg 0 60.0 7 3 38 0 0 100 1 128 4000 0 0 30",
    "chirpCfg 0 0 0 0 0 0 0 1",
    "chirpCfg 1 1 0 0 0 0 0 2",
    "chirpCfg 2 2 0 0 0 0 0 4",
    "frameCfg 0 2 12 20000 3 1 0",
    "captureFormat iq16",
    "phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1",
    "lowPower 0 0",
)
START = (*PROFILE, "sensorStart", "debugCfg 0", "triggerCfg 32 1 0", "ball cfg 1 1")
PROBE = re.compile(r"triggerLog clockProbe ([a-f0-9]{8}) ([a-f0-9]{8}) ([a-f0-9]{8})")


def reply(row):
    command = row["command"]
    times = [row.get(key) for key in ("before_ns", "write_return_ns", "cli_ready_ns", "after_ns")]
    if (
        row.get("error")
        or any(type(value) is not int for value in times)
        or times != sorted(times)
        or row.get("written_bytes") != len(command.encode("ascii")) + 1
    ):
        raise ValueError("Uncertain/partial UART exchange cannot authorize handoff")
    raw = base64.b64decode(row["received_b64"], validate=True).replace(b"\r\n", b"\n")
    count = (
        2
        if command
        in {"debugCfg 0", "triggerCfg 32 1 0", "ball cfg 1 1", "ball status", "triggerLog result"}
        else 1
    )
    if (
        not raw.endswith(b"Done\n" * count + b"l3dump:/>")
        or raw.splitlines().count(b"Done") != count
        or b"Error" in raw
        or b"Triggered" in raw
        or b"dsp detect latched" in raw
        or len(raw) > 16384
    ):
        raise ValueError("Rejected, unsolicited or incomplete UART reply")
    reads = row.get("reads", [])
    if (
        not reads
        or reads[-1]["bytes_total"] != len(base64.b64decode(row["received_b64"]))
        or any(not times[1] <= read["received_ns"] <= times[-1] for read in reads)
    ):
        raise ValueError("Incomplete UART receive provenance")
    return raw


def stats(raw, *, stopped=False):
    capture, retention, trigger, ball = (
        _fields(raw, prefix) for prefix in ("frames=", "iq8_packed=", "trig phase=", "ball state=")
    )
    detection = _fields(raw, "detect dropped=")
    if (
        any(
            capture.get(key) != "0"
            for key in (
                "rf_faults",
                "hwa_missed",
                "hwa_rearm_err",
                "freeze_req",
                "freeze_done",
                "freeze_to",
            )
        )
        or any(
            retention.get(key) != "0"
            for key in (
                "pending",
                "post_kept",
                "post_seen",
                "iq8_overrun",
                "iq8_clipped",
                "iq8_edma_err",
                "iq8_edma_wait",
            )
        )
        or retention.get("iq8_busy") != "0/0"
        or trigger.get("enabled") != "0"
        or trigger.get("latched") != "0"
        or trigger.get("phase") != "off"
        or capture.get("active") != ("0" if stopped else "1")
    ):
        raise ValueError(
            "Runtime is not fault-free, never-enabled and free of pending capture data"
        )
    if any(
        detection.get(key) != "0"
        for key in ("dropped", "stale", "notice_dropped", "shed", "stale_read")
    ):
        raise ValueError("Detector/notice uncertainty excludes no-shot handoff")
    int(capture["frames"])
    return {"capture": capture, "retention": retention, "trigger": trigger, "ball": ball}


def probe_row(row, *, build, runtime, seen):
    match = PROBE.fullmatch(row["command"])
    if not match:
        raise ValueError("Expected a fresh clockProbe")
    token, sequence = match[1] + match[2], int(match[3], 16)
    if not int(token, 16) or token == runtime or token in seen:
        raise ValueError("Probe nonce is reused or can re-seed the retained runtime")
    seen.add(token)
    raw = reply(row)
    head, stamp, end = (
        _fields(raw, prefix) for prefix in ("OFCLKPROBE1 ", "OFCLKSTAMP1 ", "OFCLKPROBEEND1 ")
    )
    if (
        head.get("build") != build
        or head.get("boot") != runtime
        or head.get("request") != token
        or head.get("seq") != str(sequence)
        or head.get("tick_hz") != "200000000"
        or head.get("counter_bits") != "32"
        or end != {"request": token, "seq": str(sequence)}
    ):
        raise ValueError("Probe runtime/build/request/rate differs")
    if not 0 <= (int(stamp["tx_tick"]) - int(stamp["rx_tick"])) % 2**32 < 2**31:
        raise ValueError("Probe software counter order invalid")
    return int(stamp["frame_seq"])


def inspect_no_shot(folder, package, *, host_boot, released=True, ram_parent=None):
    try:
        return _inspect_no_shot(
            folder, package, host_boot=host_boot, released=released, ram_parent=ram_parent
        )
    except (OSError, KeyError, TypeError, IndexError, UnicodeError) as error:
        raise ValueError(f"Incomplete or malformed no-shot handoff evidence: {error}") from error


def _inspect_no_shot(folder, package, *, host_boot, released, ram_parent):
    """Paused inspection is static only; End closes without new UART, child queries live state."""
    folder, package = Path(folder), Path(package)
    if not re.fullmatch(r"[a-f0-9]{32}", folder.name) or folder.is_symlink():
        raise ValueError("Invalid no-shot parent identity")
    preflight = None
    preflight_raw = None
    if released:
        receipt = folder.parent / "no-shot-preflights" / f"{folder.name}.json"
        if receipt.is_symlink() or receipt.parent.is_symlink():
            raise ValueError("Static preflight must be a server-selected regular receipt")
        try:
            preflight_raw = receipt.read_bytes()
            preflight = json.loads(preflight_raw)
        except OSError as error:
            raise ValueError(
                "Reviewed paused static preflight receipt is required before End"
            ) from error
    state = json.loads((folder / "status.json").read_text())
    if (
        state.get("phase") != ("stopped" if released else "paused")
        or (released and state.get("resources_released") is not True)
        or state.get("mode") != "capture"
        or state.get("normal_boot_restore_needed") is not True
        or (not released and state.get("retry_available") is not True)
    ):
        raise ValueError(
            "No-shot handoff requires the expected paused preflight or released stopped parent"
        )
    origin = json.loads((folder / "loaded-ram-proof.json").read_text())
    if origin.get("admission_host_boot") != host_boot:
        raise ValueError("Host boot differs from original fresh attachment")
    ram = Path(ram_parent) if ram_parent is not None else folder.parent / origin["prior_session_id"]
    if inspect_parent(ram, package, host_boot=host_boot) != origin:
        raise ValueError("Initial authenticated RAM transaction changed")
    metadata = json.loads((folder / "session.json").read_text())
    attached = json.loads((folder / "loaded-ram-attachment.json").read_text())
    context = attached["context"]
    build, runtime = context["build"], context["boot"]
    if build != json.loads((package / "MANIFEST.json").read_text())["source_fingerprint"]:
        raise ValueError("Initial runtime differs from the reviewed package build")
    if (
        metadata
        != {
            "mode": "capture",
            "recovery_kind": "verified_fresh_ram_attachment",
            "previous_session_id": origin["prior_session_id"],
        }
        or attached.get("prior") != origin
        or attached.get("generation") != 0
        or attached.get("next_shot") != 1
        or context.get("frame_seq") != 0
    ):
        raise ValueError("Original fresh attachment context is not the supported chain")
    usb = origin["usb_identity"]
    if released:
        owner = json.loads((folder / "rom-owner.json").read_text())
        if (
            owner.get("closed") is not True
            or owner.get("before") != usb
            or owner.get("after") != usb
            or owner.get("fstat") != usb["stat"]
        ):
            raise ValueError("Final End did not release the same USB lease")
    allowed = {
        "status.json",
        "session.json",
        "session.log",
        "commands.jsonl",
        "iwr-exchanges.json",
        "iwr-notices.json",
        "loaded-ram-proof.json",
        "loaded-ram-precheck.json",
        "loaded-ram-attachment.json",
        "rom-owner.json",
    }
    attempts = sorted(folder.glob("attempt-*"))
    if (
        not 1 <= len(attempts) <= 100
        or any(path.is_symlink() for path in folder.rglob("*"))
        or any(
            path.name not in allowed and path.name != "control-proofs" and path not in attempts
            for path in folder.iterdir()
        )
    ):
        raise ValueError("Unsupported parent files/history")
    if json.loads((folder / "iwr-notices.json").read_text()) != [] or any(
        path.name in {"ops-response.raw", "metadata.json"}
        or path.suffix in {".bin", ".npz", ".pgm"}
        for path in folder.rglob("*")
    ):
        raise ValueError("Observed notice/raw/camera capture excludes no-shot handoff")
    rows = json.loads((folder / "iwr-exchanges.json").read_text())
    sequences = [int(match[3], 16) for row in rows if (match := PROBE.fullmatch(row["command"]))]
    if sequences != list(range(len(sequences))):
        raise ValueError("Original collector probe sequence is incomplete")
    if any(
        current["before_ns"] < previous["after_ns"] for previous, current in zip(rows, rows[1:])
    ):
        raise ValueError("UART exchanges overlap or reverse")
    for row in rows:
        reply(row)
    seen = set()
    precheck = json.loads((folder / "loaded-ram-precheck.json").read_text())
    ram_load = json.loads((ram / "rom-load.json").read_text())
    if precheck["exchanges"][0]["before_ns"] < ram_load["traffic"][-1]["mono_ns"]:
        raise ValueError("Application precheck predates completed RAM transaction")
    if (
        len(precheck["exchanges"]) != 2
        or probe_row(precheck["exchanges"][0], build=build, runtime=runtime, seen=seen) != 0
        or precheck["exchanges"][1]["command"] != "stats"
    ):
        raise ValueError("Initial application precheck invalid")
    pristine_stats(reply(precheck["exchanges"][1]))
    stats(reply(precheck["exchanges"][1]), stopped=True)
    if [rows[index]["command"] for index in (1, 2, 4)] != [
        "stats",
        "triggerLog result",
        "stats",
    ] or any(
        probe_row(rows[index], build=build, runtime=runtime, seen=seen) != 0 for index in (0, 3)
    ):
        raise ValueError("Initial zero-attempt attachment journal invalid")
    before = pristine_stats(reply(rows[1]))
    after = pristine_stats(reply(rows[4]))
    verify_empty_result(reply(rows[2]))
    stats(reply(rows[1]), stopped=True)
    stats(reply(rows[4]), stopped=True)
    if attached.get("before") != before or attached.get("after") != after:
        raise ValueError("Stored fresh attachment does not match its pristine UART replies")
    cursor, last_frame, last_stats = 5, 0, reply(rows[4])

    def proofs(position):
        nonlocal last_frame, last_stats
        while position < len(rows) and PROBE.fullmatch(rows[position]["command"]):
            if position + 2 >= len(rows) or [
                rows[position + 1]["command"],
                rows[position + 2]["command"],
            ] != ["stats", "triggerLog result"]:
                raise ValueError("Incomplete stopped retry proof")
            if probe_row(rows[position], build=build, runtime=runtime, seen=seen) != last_frame:
                raise ValueError("Stopped frame counter changed")
            raw = reply(rows[position + 1])
            stats(raw, stopped=True)
            if raw != last_stats:
                raise ValueError("Stopped state changed between owned proofs")
            verify_empty_result(reply(rows[position + 2]))
            position += 3
        return position

    for number, attempt in enumerate(attempts, 1):
        before_proofs = cursor
        cursor = proofs(cursor)
        if cursor - before_proofs != (0 if number == 1 else 6):
            raise ValueError(
                "Expected exact owned pause and explicit retry proofs before another attempt"
            )
        result = json.loads((attempt / "RESULT.json").read_text())
        chain = result["iwr_exchanges"]
        if (
            attempt.name != f"attempt-{number:03d}"
            or result.get("status") != "partial"
            or result.get("aborted") is not True
            or result.get("ops_capture_observed")
            or result.get("iwr_notices") != []
            or any(
                key in result
                for key in (
                    "armed_mono_ns",
                    "iwr_raw",
                    "iwr_trigger_observation",
                    "stop_error",
                    "companion_error",
                    "slot_clock_error",
                )
            )
            or not (
                result.get("expected_no_trigger") == "ball"
                or result.get("candidate_unavailable") is True
            )
        ):
            raise ValueError("Only aborted pre-enable no-shot attempts may hand off")
        expected_error = (
            "NoTriggerTimeout("
            if result.get("expected_no_trigger") == "ball"
            else "CandidateUnavailable("
        )
        if (
            not result.get("error", "").startswith(expected_error)
            or result.get("camera", {}).get("clips")
            or result.get("iwr_lifecycle")
            != {
                "rf_start_attempted": True,
                "stop_acknowledged": True,
                "stop_verified": True,
                "physical_timing_qualified": False,
            }
        ):
            raise ValueError("Attempt was not a verified clean no-shot stop")
        companion = attempt / "ops-camera/RESULT.json"
        if companion.exists():
            quiet = json.loads(companion.read_text())
            if (
                quiet.get("host_quiet") is not True
                or quiet.get("errors")
                or any(
                    quiet.get(key)
                    for key in (
                        "ops_capture_observed",
                        "native_capture_observed",
                        "software_control_capture_observed",
                    )
                )
            ):
                raise ValueError("Companion acquisition or cleanup is uncertain")
        if (
            rows[cursor : cursor + len(chain)] != chain
            or tuple(row["command"] for row in chain[: len(START)]) != START
            or [row["command"] for row in chain[-2:]] != ["sensorStop", "stats"]
        ):
            raise ValueError("Attempt profile/start/stop journal is incomplete or differs")
        frame = 0
        for row in chain[len(START) : -2]:
            if row["command"] not in {"stats", "ball status"}:
                raise ValueError("Attempt enabled/released/dumped or sent an unknown command")
            if row["command"] == "stats":
                current = int(stats(reply(row))["capture"]["frames"])
                if current < frame:
                    raise ValueError("RF frame sequence reversed")
                frame = current
        last_stats = reply(chain[-1])
        last_frame = int(stats(last_stats, stopped=True)["capture"]["frames"])
        if last_frame < frame:
            raise ValueError("Stop frame sequence reversed")
        cursor += len(chain)
    before_proofs = cursor
    cursor = proofs(cursor)
    if cursor - before_proofs != 3:
        raise ValueError("Expected exactly one complete owned paused retry proof")
    if cursor != len(rows):
        raise ValueError("Unaccounted UART commands in parent")
    commands = [json.loads(line) for line in (folder / "commands.jsonl").read_text().splitlines()]
    expected_commands = ["next"] + ["retry"] * (len(attempts) - 1) + (["end"] if released else [])
    if [row.get("command") for row in commands] != expected_commands or any(
        row.get("session_id") != folder.name or not row.get("phase_token") for row in commands
    ):
        raise ValueError("Unsupported operator command history")
    hashes = {
        str(path.relative_to(folder)): digest(path.read_bytes())
        for path in folder.rglob("*")
        if path.is_file()
    }
    if preflight is not None:
        if (
            preflight.get("released") is not False
            or preflight.get("acquisition_eligible") is not False
            or preflight.get("prior_session_id") != folder.name
            or preflight.get("admission_host_boot") != host_boot
            or not preflight.get("phase_token")
        ):
            raise ValueError(
                "Paused preflight belongs to another owner/boot or lacks its paused token"
            )
        mutable = {"status.json", "session.log", "commands.jsonl", "rom-owner.json"}
        if {key: value for key, value in hashes.items() if key not in mutable} != {
            key: value for key, value in preflight["parent_sha256"].items() if key not in mutable
        }:
            raise ValueError("Immutable history/UART changed after paused preflight")
        if (
            commands[:-1] != preflight["operator_commands"]
            or commands[-1].get("phase_token") != preflight["phase_token"]
        ):
            raise ValueError("Only the paused-token-bound End may follow static preflight")
        if any(
            preflight.get(key) != value
            for key, value in {
                "runtime": runtime,
                "build": build,
                "generation": len(attempts),
                "frame": last_frame,
                "last_stats_b64": base64.b64encode(last_stats).decode(),
                "usb_identity": usb,
            }.items()
        ):
            raise ValueError("Preflight context does not match the immutable stopped history")
    return {
        "prior_session_id": folder.name,
        "admission_host_boot": host_boot,
        "released": released,
        "phase_token": state["phase_token"],
        "runtime": runtime,
        "build": build,
        "usb_identity": usb,
        "generation": len(attempts),
        "next_shot": 1,
        "acquisition_eligible": False,
        "normal_slot_dump_sequence": 0,
        "prior_probe_nonces": sorted(seen),
        "frame": last_frame,
        "last_stats_b64": base64.b64encode(last_stats).decode(),
        "parent_sha256": hashes,
        "ram_parent_sha256": origin["parent_sha256"],
        "ram_parent_id": origin["prior_session_id"],
        "operator_commands": commands,
        "paused_preflight_sha256": digest(preflight_raw) if preflight_raw is not None else None,
        "end_semantics": "closed_after_verified_stopped_retry; no_new_uart_commands"
        if released
        else "static_paused_snapshot; no_live_UART_preflight",
        "generation_basis": "Authenticated original SRAM transaction and pristine attachment, then complete profile/sensorStart/never-enable/sensorStop journals. Generation counts successful sensorStart only; no dump/release/enable or previous shot is accepted.",
    }


def attach_no_shot(collector, proof):
    """Only after final journal authentication; no configuration, RF, clearing or map reuse."""
    if (
        proof.get("released") is not True
        or collector.context is not None
        or collector.generation
        or collector.fresh_runtime
        or collector.failed
    ):
        raise ValueError("Released authenticated history and a new collector required")
    expected = base64.b64decode(proof["last_stats_b64"], validate=True)
    old_exchange, old_nonce = collector.exchange, collector.nonce

    def distinct():
        token = old_nonce()
        if token == proof["runtime"] or token in proof["prior_probe_nonces"]:
            raise ValueError("Handoff request must not re-seed the prior runtime")
        return token

    def exchange(command, **kwargs):
        if command not in {"stats", "triggerLog result"} and not PROBE.fullmatch(command):
            raise ValueError("No-shot verification cannot change device state")
        count = collector.port.in_waiting
        if count:
            raw = collector.port.read(min(count, 16384))
            collector.rows.append(
                {
                    "command": None,
                    "error": "queued_uart_before_handoff",
                    "received_b64": base64.b64encode(raw).decode(),
                }
            )
            raise ValueError("Queued UART data retained; handoff framing uncertain")
        return old_exchange(command, **kwargs)

    collector.exchange, collector.nonce = exchange, distinct
    try:
        first = collector.identity(initial=False)
        if (
            first.boot != proof["runtime"]
            or first.build != proof["build"]
            or first.tick_hz != 200000000
            or first.frame_seq != proof["frame"]
        ):
            raise ValueError("Live runtime/frame differs from the stopped no-shot history")
        before = collector.exchange("stats")[0].replace(b"\r\n", b"\n")
        stats(before, stopped=True)
        if before != expected:
            raise ValueError("Live stopped counters differ from final End proof")
        verify_empty_result(collector.exchange("triggerLog result", done_count=2)[0])
        second = collector.identity()
        after = collector.exchange("stats")[0].replace(b"\r\n", b"\n")
        stats(after, stopped=True)
        if (
            second.frame_seq != first.frame_seq
            or second.tick_hz != 200000000
            or second.boot != proof["runtime"]
            or second.build != proof["build"]
            or after != before
        ):
            raise ValueError("Live no-shot state changed during attachment")
        collector.generation = proof["generation"]
        collector.next_shot = 1
        collector.normal_slot_dump_sequence = 0
        collector.fresh_runtime = True
        collector.state.update(rf_start_attempted=True, stop_acknowledged=True, stop_verified=True)
        return {
            "prior": proof,
            "context": asdict(collector.context),
            "connection": collector.connection,
            "generation": collector.generation,
            "next_shot": 1,
            "normal_slot_dump_sequence": 0,
            "reused_clock_mapping": False,
            "generation_basis": proof["generation_basis"],
        }
    except BaseException:
        collector.failed = True
        raise
    finally:
        collector.exchange, collector.nonce = old_exchange, old_nonce
