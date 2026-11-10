"""Explicit fresh RAM load only after a same-handle quiet ROM handshake; no reset."""

import base64
import json
import os
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path


def identity(link):
    target = link.resolve(strict=True)
    tty = (Path("/sys/class/tty") / target.name / "device").resolve(strict=True)
    interface = next(p for p in (tty, *tty.parents) if (p / "bInterfaceNumber").is_file())
    device = next(p for p in interface.parents if (p / "idVendor").is_file())
    values = {
        key: (device / key).read_text().strip() for key in ("idVendor", "idProduct", "serial")
    }
    values["interface"] = (interface / "bInterfaceNumber").read_text().strip()
    if (
        values["idVendor"] != "10c4"
        or values["idProduct"] != "ea70"
        or values["interface"] != "00"
        or not values["serial"]
    ):
        raise ValueError("Expected identified CP2105 Enhanced interface")
    info = target.stat()
    if not stat.S_ISCHR(info.st_mode):
        raise ValueError("Enhanced UART must be a character device")
    return {**values, "target": str(target), "stat": [info.st_dev, info.st_ino, info.st_rdev]}


def discover():
    candidates = []
    for link in Path("/dev/serial/by-id").glob("*if00*"):
        try:
            candidates.append((link, identity(link)))
        except (OSError, ValueError, StopIteration):
            continue
    if len(candidates) != 1:
        raise ValueError("One uniquely identified CP2105 Enhanced UART required")
    return candidates[0]


def require_unowned():
    devices = sorted(Path("/dev").glob("ttyUSB*"))
    if not devices:
        raise ValueError("USB UART enumeration unavailable")
    result = subprocess.run(
        ["sudo", "-n", "fuser", *map(str, devices), "/dev/ttyAMA0", "/dev/video0"],
        capture_output=True,
        timeout=5,
        check=False,
    )
    if result.returncode != 1 or result.stdout or result.stderr:
        raise ValueError("IWR, OPS and camera must be unowned")


def ownership():
    try:
        require_unowned()
        return {"resources_released": True}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"resources_released": False, "ownership_error": repr(error)}


def handle_identity(port):
    opened = os.fstat(port.fileno())
    return [opened.st_dev, opened.st_ino, opened.st_rdev]


class Transport:
    """Retain raw traffic; never discard input to make an uncertain exchange appear idle."""

    def __init__(self, port):
        self.port = port
        self.rows, self.received = [], bytearray()
        self.deadline = time.monotonic() + 3
        self.break_active = False
        self.rom_verified = False

    def record(self, kind, **values):
        self.rows.append({"type": kind, "mono_ns": time.monotonic_ns(), **values})

    def quiet(self):
        count = self.port.in_waiting
        if count:
            raw = self.port.read(min(count, 16384))
            self.received.extend(raw)
            self.record(
                "unexpected_queued_rx", queued=count, raw_b64=base64.b64encode(raw).decode()
            )
            raise ValueError("Queued UART data; no input discarded or further writes allowed")

    def reset_input_buffer(self):
        self.quiet()

    @property
    def break_condition(self):
        return self.break_active

    @break_condition.setter
    def break_condition(self, value):
        if value:
            self.quiet()
        self.record("break_requested", asserted=bool(value))
        self.port.break_condition = bool(value)
        self.break_active = bool(value)
        self.record("break_completed", asserted=bool(value))

    def read(self, count):
        if not self.rom_verified and time.monotonic() >= self.deadline:
            raise TimeoutError("ROM handshake deadline")
        raw = self.port.read(count)
        self.received.extend(raw)
        self.record("read", raw_b64=base64.b64encode(raw).decode())
        return raw

    def write(self, raw):
        from bootloader import OP_PING, encode_command

        if not self.rom_verified and raw != encode_command(OP_PING):
            raise ValueError("Image writes require verified ROM handshake")
        self.quiet()
        self.record("write_requested", raw_b64=base64.b64encode(raw).decode())
        count = self.port.write(raw)
        self.record("write_completed", written_bytes=count)
        return count


def load_verified_rom(helper, port, image, folder):
    """Same handle: BREAK/ACK/PING first, then sealed storage-4-only RAM loader."""
    from bootloader import ACK_FRAME, OP_PING

    transport = Transport(port)

    class Loader(helper.RamOnlyLoader):
        def _send(self, opcode, data=b"", **kwargs):
            if not transport.rom_verified:
                received = bytes(transport.received)
                if (
                    opcode != OP_PING
                    or data
                    or not received.endswith(ACK_FRAME)
                    or received[: -len(ACK_FRAME)].strip(b"\0")
                ):
                    raise ValueError("Only a clean ROM ACK followed by empty PING permits RAM load")
            return super()._send(opcode, data, **kwargs)

    loader = Loader(transport)
    proof = {"rom_verified": False, "ram_loaded": False, "physical_reset_performed": False}
    try:
        loader.handshake()
        transport.quiet()
        proof["rom_verified"] = transport.rom_verified = True
        loader.load_ram(image, handshake=False)
        proof["ram_loaded"] = True
    except BaseException as error:
        proof["error"] = repr(error)
        raise
    finally:
        if transport.break_active:
            transport.break_condition = False
        proof["traffic"] = transport.rows
        (folder / "rom-load.json").write_text(json.dumps(proof, indent=2) + "\n")
        (folder / "rom-uart.bin").write_bytes(transport.received)


@contextmanager
def open_rom(helper, folder):
    import serial

    link, before = discover()
    with helper.IWR6843DeviceLock(before["target"]):
        if identity(link) != before:
            raise ValueError("USB identity changed while acquiring ownership")
        require_unowned()

        class NoPurgeSerial(serial.Serial):
            def _reset_input_buffer(self):
                """POSIX open must preserve queued evidence for the strict quiet check."""

        port = NoPurgeSerial(baudrate=115200, timeout=0.1, write_timeout=0.25, exclusive=True)
        port.port = str(link)
        port.dtr = port.rts = False
        receipt = {"before": before, "closed": False}
        try:
            port.open()
            receipt["after"] = identity(link)
            receipt["fstat"] = handle_identity(port)
            if receipt["after"] != before or receipt["fstat"] != before["stat"]:
                raise ValueError("USB identity changed during open")
            yield port
        finally:
            port.close()
            receipt["closed"] = not port.is_open
            (folder / "rom-owner.json").write_text(json.dumps(receipt, indent=2) + "\n")
