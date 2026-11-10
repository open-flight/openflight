"""Authenticate one completed RAM-only load that failed before its first CLI command."""

import base64
import hashlib
import json
import re
import struct
from pathlib import Path

from openflight.camera.clock_package_identity import reviewed_package_identity


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def inspect_parent(folder, package, *, host_boot):
    folder, package = Path(folder), Path(package)
    if not re.fullmatch(r"[a-f0-9]{32}", folder.name) or folder.is_symlink() or not host_boot:
        raise ValueError("Invalid fresh RAM parent identity")
    manifest_bytes = (package / "MANIFEST.json").read_bytes()
    manifest_sha256 = digest(manifest_bytes)
    identity = reviewed_package_identity(manifest_sha256)
    if not identity.pristine_resume or not identity.normal_slot_clocks:
        raise ValueError("Fresh RAM attachment requires exact reviewed normal slot package")
    manifest = json.loads(manifest_bytes)
    if (manifest["source_fingerprint"], manifest["ram_sha256"]) != (
        identity.build,
        identity.ram_sha256,
    ):
        raise ValueError("Wrong reviewed firmware identity")
    image = (package / "clock.ram.bin").read_bytes()
    if digest(image) != manifest["ram_sha256"]:
        raise ValueError("Sealed RAM image differs")
    allowed = {
        "status.json",
        "session.json",
        "session.log",
        "rom-load.json",
        "rom-owner.json",
        "rom-uart.bin",
        "startup.bin",
    }
    if any(
        path.name not in allowed or not path.is_file() or path.is_symlink()
        for path in folder.iterdir()
    ):
        raise ValueError("Parent must contain only a failed never-attempted ROM load")
    raw = {path.name: path.read_bytes() for path in folder.iterdir()}
    if (
        not {"status.json", "session.json", "rom-load.json", "rom-owner.json", "rom-uart.bin"}
        <= raw.keys()
    ):
        raise ValueError("Required failed RAM-load evidence is missing")
    state, metadata, load, owner = (
        json.loads(raw[name])
        for name in ("status.json", "session.json", "rom-load.json", "rom-owner.json")
    )
    if (
        state.get("phase") != "failed"
        or state.get("attempts") != []
        or state.get("mode") != "capture"
        or state.get("resources_released") is not True
        or state.get("recovery_kind") != "fresh_ram_from_verified_rom"
        or state.get("error")
        != "RuntimeError('complete startup prompt unavailable; no CLI command sent')"
        or metadata.get("recovery_kind") != "fresh_ram_from_verified_rom"
        or "iwr_lifecycle" in state
        or "attempt_number" in state
    ):
        raise ValueError("Parent failure is not the supported pre-CLI startup timeout")
    if b"l3dump:/>" in raw.get("startup.bin", b""):
        raise ValueError("Parent already received a complete startup prompt")
    usb = owner["before"]
    if (
        owner.get("closed") is not True
        or owner.get("after") != usb
        or owner.get("fstat") != usb["stat"]
        or (usb.get("idVendor"), usb.get("idProduct"), usb.get("interface"))
        != ("10c4", "ea70", "00")
        or not usb.get("serial")
    ):
        raise ValueError("Parent USB lease did not close with stable Enhanced identity")
    if (
        load.get("rom_verified") is not True
        or load.get("ram_loaded") is not True
        or load.get("physical_reset_performed") is not False
        or load.get("error")
    ):
        raise ValueError("Completed verified RAM-only transaction required")
    packets, response, current = [], bytearray(), None
    last_ns = -1
    all_rx = bytearray()
    for row in load["traffic"]:
        stamp = row["mono_ns"]
        if type(stamp) is not int or stamp < last_ns:
            raise ValueError("ROM journal timestamps reversed")
        last_ns = stamp
        kind = row["type"]
        if kind == "write_requested":
            if current is not None:
                if not current["complete"] or bytes(response) != b"\0\4\xcc\0\xcc":
                    raise ValueError("Every RAM command requires its exact complete ACK")
                packets.append(current["packet"])
            current = {"packet": base64.b64decode(row["raw_b64"], validate=True), "complete": False}
            response.clear()
        elif kind == "write_completed":
            if (
                current is None
                or current["complete"]
                or row["written_bytes"] != len(current["packet"])
            ):
                raise ValueError("Incomplete/duplicate ROM command write")
            current["complete"] = True
        elif kind == "read":
            if current is None or not current["complete"]:
                raise ValueError("Unassociated ROM response")
            chunk = base64.b64decode(row["raw_b64"], validate=True)
            response.extend(chunk)
            all_rx.extend(chunk)
        else:
            raise ValueError("Unexpected ROM journal operation")
    if current is None or not current["complete"] or bytes(response) != b"\0\4\xcc\0\xcc":
        raise ValueError("Final CLOSE ACK incomplete")
    packets.append(current["packet"])
    if bytes(all_rx) != raw["rom-uart.bin"]:
        raise ValueError("ROM raw UART differs from authenticated journal")
    payloads = []
    for packet in packets:
        if (
            len(packet) < 5
            or packet[0] != 0xAA
            or int.from_bytes(packet[1:3], "big") != len(packet) - 2
            or sum(packet[4:]) & 255 != packet[3]
        ):
            raise ValueError("Invalid ROM command framing/checksum")
        payloads.append(packet[4:])
    if (
        len(payloads) < 4
        or payloads[0] != b"\x20"
        or payloads[1] != b"\x21" + struct.pack(">IIII", len(image), 4, 4, 0)
        or payloads[-1] != b"\x22" + struct.pack(">I", 4)
    ):
        raise ValueError("Expected exact PING, SRAM4/META4 OPEN and SRAM4 CLOSE")
    chunks = payloads[2:-1]
    if (
        not chunks
        or any(not 2 <= len(chunk) <= 241 or chunk[0] != 0x26 for chunk in chunks)
        or b"".join(chunk[1:] for chunk in chunks) != image
    ):
        raise ValueError("RAM write payloads do not reconstruct the sealed image")
    if state["updated_mono_ns"] < last_ns:
        raise ValueError("Parent state predates completed RAM load")
    return {
        "prior_session_id": folder.name,
        "admission_host_boot": host_boot,
        "manifest_sha256": manifest_sha256,
        "ram_sha256": digest(image),
        "usb_identity": usb,
        "parent_sha256": {name: digest(value) for name, value in raw.items()},
        "rom_commands": len(packets),
        "startup_missing": "startup.bin" not in raw,
        "generation_basis": "Completed exact SRAM4 transaction with missing startup evidence, matching current USB identity and live full pristine verification. Admission host boot is checked now; historical parent host boot was not recorded. No prior clock map or used-runtime state reused.",
    }


def verify_empty_result(raw):
    lines = raw.decode("ascii").splitlines()
    heads = [line for line in lines if line.startswith("result v0 ")]
    pieces = [line.split(maxsplit=1) for line in lines if line.startswith(("packet ", "packet+ "))]
    if (
        len(heads) != 1
        or "shot=0" not in heads[0].split()
        or "ready=0" not in heads[0].split()
        or [p[0] for p in pieces] != ["packet", "packet+"]
        or bytes.fromhex("".join(p[1] for p in pieces)) != bytes(164)
    ):
        raise ValueError("Fresh RAM attachment requires the exact empty v0 result packet")
