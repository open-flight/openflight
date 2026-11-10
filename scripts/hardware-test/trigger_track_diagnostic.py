"""Retain the held image's existing track diagnostic; never qualify a shot."""

import base64
import hashlib
import json


def validate_track_reply(normalized, prompt):
    """Recognize only this command's complete bounded text grammar."""
    tail = b"Done\nDone\n" + prompt
    if not normalized.endswith(tail):
        raise ValueError("track diagnostic completion refused")
    lines = normalized[: -len(tail)].splitlines()
    prefixes = (b"clubtrack ", b"delivery ", b" angle ", b"range impact ", b"leave ", b"impactfit ")
    if (
        not 6 <= len(lines) <= 38
        or any(not line.startswith(prefix) for line, prefix in zip(lines, prefixes))
        or any(not line.startswith(b"p ") for line in lines[6:])
    ):
        raise ValueError("unknown track diagnostic output")
    if any(len(line) > 192 or any(byte < 32 or byte > 126 for byte in line) for line in lines):
        raise ValueError("invalid track diagnostic text")
    return "complete"


def save_trigger_track(collector, folder, held):
    """One cooperative command boundary, preserving partial replies before rethrow."""
    from joint_clock_active import fields_for

    index = len(collector.rows)
    record = held["record"]
    proof = {
        "schema": "openflight.iwr-held-track-diagnostic.v1",
        "status": "refused",
        "command": "triggerLog track",
        "shot_id": record["shot_id"],
        "generation": record["generation"],
        "runtime": collector.context.boot,
        "build": collector.build,
        "host_boot": collector.host_boot,
        "clock": "host_monotonic_ns",
        "result_sha256": hashlib.sha256(base64.b64decode(held["result_b64"])).hexdigest(),
        "exchange_index": index,
        "raw_file": "iwr-track.raw",
        "metadata_file": "iwr-track.json",
        "uart_framing_verified": False,
        "physical_timing_qualified": False,
        "association": "same_owned_uart_sequence_after_authenticated_held_result",
        "device_identity_embedded": False,
        "meaning": "Diagnostic snapshot at query; held points may include post-trigger updates. Not launch or contact truth.",
    }
    try:
        if (
            record["generation"] != collector.generation
            or record["shot_id"] != collector.next_shot - 1
        ):
            raise ValueError("held diagnostic identity differs from owned collector")
        raw = collector.command("triggerLog track")
        proof["uart_framing_verified"] = True
        try:
            range_state = fields_for(raw, "range impact ", ("fired", "cause"))
            leave = fields_for(raw, "leave ", ("fired",))
            if range_state["cause"] not in {"none", "crossing", "end"} or any(
                value not in {"0", "1"} for value in (range_state["fired"], leave["fired"])
            ):
                raise ValueError("unrecognized range/leave diagnostic fields")
            if (range_state["fired"] == "1") != (range_state["cause"] != "none"):
                raise ValueError("inconsistent range diagnostic cause and fired state")
            proof.update(
                status="retained_unqualified",
                range_cause=range_state["cause"],
                range_fired=range_state["fired"] == "1",
                leave_fired=leave["fired"] == "1",
            )
        except ValueError as error:
            proof["refusal"] = str(error)
        return proof
    except BaseException as error:
        proof["refusal"] = repr(error)
        raise
    finally:
        rows = collector.rows[index:]
        row = rows[0] if rows and rows[0].get("command") == "triggerLog track" else {}
        if not row:
            proof["exchange_index"] = None
        raw = base64.b64decode(row.get("received_b64", ""))
        proof["exchange"] = row
        proof["raw_sha256"] = hashlib.sha256(raw).hexdigest()
        proof["raw_bytes"] = len(raw)
        (folder / proof["raw_file"]).write_bytes(raw)
        (folder / proof["metadata_file"]).write_text(json.dumps(proof, indent=2) + "\n")
