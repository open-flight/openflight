"""Opt-in, same-owner collection of a frozen normal clock adjunct after RF stop."""

import base64
import hashlib
import json
import struct
from dataclasses import asdict, replace

from openflight.iwr6843.normal_clock import (
    HEADER,
    HEADER_FIELDS,
    MAX_PACKET_BYTES,
    ExpectedCapture,
    parse_normal_slot_clock,
)

CAPABILITY = {"schema_version": 1, "magic": "OFS1", "command": "triggerLog slotClock"}
PROMPT = b"l3dump:/>"
INFORMATION = b"dsp detect latched to mss\n"


def _prefix_information(prefix, command):
    if len(prefix) > 512:
        raise ValueError("slot-clock prefix exceeded byte budget")
    lines, retained = [], bytearray()
    for line in prefix.splitlines(keepends=True):
        if line in (INFORMATION, PROMPT + INFORMATION):
            if line.startswith(PROMPT):
                retained.extend(PROMPT)
            lines.append(INFORMATION.decode("ascii").strip())
        else:
            retained.extend(line)
    if bytes(retained) not in (b"", PROMPT, command, PROMPT + command):
        raise ValueError("unexpected slot-clock prefix")
    return lines


def package_capability(package, helper):
    """Call only after load_package authenticates the selected reviewed package."""
    raw = (package / "MANIFEST.json").read_bytes()
    manifest = json.loads(raw)
    capability = manifest.get("normal_slot_clock")
    if (
        capability != CAPABILITY
        or type(capability.get("schema_version")) is not int
        or manifest["source_fingerprint"] != helper.verify_package()["source_fingerprint"]
    ):
        raise ValueError("verified package lacks the exact normal slot-clock capability")
    return {
        "capability": capability,
        "source_fingerprint": manifest["source_fingerprint"],
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
    }


def remember_dump(collector, raw, generation):
    """Bind successful bytes to the configuration and generation before dump rearm."""
    lines = {line.split()[0]: line.split()[1:] for line in collector.profile}
    frame, channel = lines["frameCfg"], lines["channelCfg"]
    phase = collector.capture_plan["phase_capture"]
    expected = ExpectedCapture(
        build=collector.build,
        boot=collector.context.boot,
        nonce="1" * 16,
        request_sequence=0,
        dump_sequence=collector.normal_slot_dump_sequence,
        generation=generation,
        capture_kind=1 if collector.trigger_observation else 2,
        pre_capacity=phase["pre"]["frames"],
        post_stride=phase["ball"]["stride"],
        geometry=(
            (int(frame[1]) - int(frame[0]) + 1) * int(frame[2]),
            int(channel[1]).bit_count(),
            int(channel[0]).bit_count(),
        ),
        tick_hz=collector.context.tick_hz,
    )
    collector.normal_slot_pending = {
        "expected": asdict(expected),
        "post_dump_generation": collector.generation,
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
    }


def _expected(collector, folder, manual):
    binding, pending = collector.normal_slot_binding, collector.normal_slot_pending
    if (
        collector.failed
        or not collector.state["stop_verified"]
        or not pending
        or pending["post_dump_generation"] != collector.generation
        or binding["capability"] != CAPABILITY
        or binding["source_fingerprint"] != collector.build
        or collector.context.build != collector.build
        or collector.context.boot != binding["boot"]
    ):
        raise ValueError("verified stopped owner and pending same-runtime dump required")
    expected = ExpectedCapture(**pending["expected"])
    if (
        expected.build != collector.build
        or expected.boot != collector.context.boot
        or expected.tick_hz != collector.context.tick_hz
        or expected.capture_kind != (2 if manual else 1)
    ):
        raise ValueError("pending capture kind/runtime changed")
    raw = (folder / "iwr-dump.bin").read_bytes()
    if hashlib.sha256(raw).hexdigest() != pending["raw_sha256"]:
        raise ValueError("saved original raw dump differs from completed transfer")
    nonce, sequence = collector.nonce(), collector.sequence
    if (
        not isinstance(nonce, str)
        or len(nonce) != 16
        or any(char not in "0123456789abcdef" for char in nonce)
        or not int(nonce, 16)
        or nonce in collector.seen
        or type(sequence) is not int
        or not 0 <= sequence < 1 << 32
    ):
        raise ValueError("fresh bounded request identity required")
    collector.seen.add(nonce)
    collector.sequence += 1
    return replace(expected, nonce=nonce, request_sequence=sequence), raw


def _exchange(collector, command, received, emit):
    before = collector.now()
    data = (command + "\n").encode("ascii")
    written = collector.port.write(data)
    emit(
        {
            "type": "write",
            "before_ns": before,
            "return_ns": collector.now(),
            "bytes_base64": base64.b64encode(data).decode(),
            "written_bytes": written,
        }
    )
    if type(written) is not int or written != len(data):
        raise ValueError("short slot-clock request write")
    offset, size = None, None
    limit = MAX_PACKET_BYTES + 512
    while collector.now() < before + 2_000_000_000:
        chunk = collector.port.read(min(max(1, collector.port.in_waiting), limit - len(received)))
        stamp = collector.now()
        if chunk:
            received.extend(chunk)
            emit(
                {
                    "type": "read",
                    "received_ns": stamp,
                    "bytes_base64": base64.b64encode(chunk).decode(),
                }
            )
        if offset is None:
            found = received.find(b"OFS1")
            if found >= 0:
                prefix = bytes(received[:found]).replace(b"\r\n", b"\n")
                information = _prefix_information(prefix, data)
                offset = found
        if offset is not None and size is None and len(received) >= offset + 12:
            size = struct.unpack_from("<I", received, offset + 8)[0]
            if not HEADER.size + 4 <= size <= MAX_PACKET_BYTES:
                raise ValueError("unbounded slot-clock packet length")
        if size is not None and len(received) >= offset + size:
            tail = bytes(received[offset + size :]).replace(b"\r\n", b"\n")
            if tail.lstrip(b"\n") == b"Done\n" + PROMPT:
                pending = collector.port.in_waiting
                if type(pending) is not int or pending != 0:
                    raise ValueError("queued bytes after slot-clock completion")
                return bytes(received[offset : offset + size]), information
            if PROMPT in tail:
                raise ValueError("malformed slot-clock completion")
        elif (
            offset is None
            and bytes(received).endswith(PROMPT)
            and bytes(received).replace(b"\r\n", b"\n") != PROMPT
        ):
            raise ValueError("slot-clock command rejected or truncated")
        if len(received) >= limit:
            raise ValueError("slot-clock reply byte limit exceeded")
    raise TimeoutError("incomplete slot-clock reply")


def _require_reply_identity(packet, expected):
    magic, version, header_bytes, *words = HEADER.unpack_from(packet)
    header = dict(zip(HEADER_FIELDS, words, strict=True))
    observed = (
        header["request_nonce_hi"],
        header["request_nonce_lo"],
        header["request_sequence"],
        header["boot_hi"],
        header["boot_lo"],
    )
    required = (
        int(expected.nonce[:8], 16),
        int(expected.nonce[8:], 16),
        expected.request_sequence,
        int(expected.boot[:8], 16),
        int(expected.boot[8:], 16),
    )
    if (magic, version, header_bytes) != (b"OFS1", 1, HEADER.size) or observed != required:
        raise ValueError("slot-clock reply request/runtime identity is uncertain")


def collect_slot_clock(collector, folder, *, manual):
    """Save diagnostics; only known complete UART framing permits semantic refusal."""
    if not getattr(collector, "normal_slot_binding", None):
        return None
    received = bytearray()
    record = {
        "eligible": False,
        "physical_timing_qualified": False,
        "uart_framing_verified": False,
        "request_identity_verified": False,
    }
    try:
        expected, raw = _expected(collector, folder, manual)
        record.update(
            expected_capture=asdict(expected), package_binding=collector.normal_slot_binding
        )
        (folder / "iwr-slot-clock.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
        command = (
            f"triggerLog slotClock {expected.nonce[:8]} {expected.nonce[8:]} "
            f"{expected.request_sequence:08x}"
        )
        with (folder / "iwr-slot-clock-uart.jsonl").open("x", encoding="utf-8") as journal:

            def emit(row):
                journal.write(json.dumps(row) + "\n")
                journal.flush()

            packet, information = _exchange(collector, command, received, emit)
        record.update(uart_framing_verified=True, informational_lines=information)
        (folder / "iwr-slot-clock.bin").write_bytes(packet)
        _require_reply_identity(packet, expected)
        record["request_identity_verified"] = True
        result = None if manual else (folder / "iwr-result.bin").read_bytes()
        try:
            record.update(parse_normal_slot_clock(packet, raw, expected, result=result))
        except ValueError as error:
            record.update(diagnostic_refusal=repr(error), eligible=False)
        return record
    except BaseException as error:
        collector.failed = True
        record["error"] = repr(error)
        raise
    finally:
        collector.normal_slot_pending = None
        (folder / "iwr-slot-clock-uart.bin").write_bytes(received)
        (folder / "iwr-slot-clock.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
