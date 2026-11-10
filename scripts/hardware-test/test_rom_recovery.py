"""Real sealed RAM protocol and fresh collector; deterministic serial, no hardware."""

import importlib.util
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import rom_recovery as recovery
import tester_sync_session as session
from run_joint_clock import load_package

PACKAGE = Path(os.environ["OPENFLIGHT_CLOCK_PACKAGE"])
HELPER = load_package(PACKAGE, shot_dumps=True)
from bootloader import ACK_FRAME  # noqa: E402

SPEC = importlib.util.spec_from_file_location("rom_wire", PACKAGE / "test_usb_collector.py")
WIRE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WIRE)
WIRE.BUILD = HELPER.verify_package()["source_fingerprint"]


class Port(WIRE.Port):
    def __init__(self, fault=None):
        super().__init__(WIRE.Clock())
        self.fault = fault
        self.is_open = True
        self.breaks = []
        self.baudrate = 115200
        self.image_writes = []
        if fault == "pending":
            self.pending = b"unexpected\n"

    @property
    def break_condition(self):
        return bool(self.breaks and self.breaks[-1])

    @break_condition.setter
    def break_condition(self, value):
        self.breaks.append(value)
        raise AssertionError("Initialized ROM recovery must never send BREAK")

    def write(self, raw):
        if raw.startswith(b"\xaa"):
            self.writes.append(raw)
            opcode = raw[4]
            if opcode != 0x20:
                self.image_writes.append(opcode)
            if self.fault not in {"no_ack", "no_ping"}:
                self.pending = (
                    ACK_FRAME[:-1]
                    if self.fault in {"partial_ack", "partial_ping"}
                    else b"\x00\x04\xcc\x00\x33"
                    if self.fault == "malformed"
                    else ACK_FRAME
                )
            return len(raw) - 1 if self.fault == "short" else len(raw)
        result = super().write(raw)
        self.pending = self.pending.replace(b"frame_seq=101", b"frame_seq=0")
        return result


@pytest.mark.parametrize(
    "fault", ["no_ack", "no_ping", "pending", "malformed", "short", "partial_ack", "partial_ping"]
)
def test_rom_must_be_proven_before_any_image_or_rf_write(tmp_path, fault):
    port = Port(fault)
    with pytest.raises((RuntimeError, ValueError)):
        recovery.load_verified_rom(HELPER, port, (PACKAGE / "clock.ram.bin").read_bytes(), tmp_path)
    assert port.image_writes == []
    assert not port.breaks
    assert all(raw.startswith(b"\xaa") and raw[4] == 0x20 for raw in port.writes)
    assert json.loads((tmp_path / "rom-load.json").read_text())["ram_loaded"] is False
    if fault == "pending":
        assert not port.breaks and (tmp_path / "rom-uart.bin").read_bytes() == b"unexpected\n"


def test_complete_ram_transfer_remains_true_if_application_baud_setter_fails(tmp_path):
    class FailingBaud(Port):
        @property
        def baudrate(self):
            return 115200

        @baudrate.setter
        def baudrate(self, value):
            if value == 1_041_667:
                raise OSError("baud setter failed")

    port = FailingBaud()
    with pytest.raises(OSError, match="baud setter failed"):
        recovery.load_verified_rom(HELPER, port, (PACKAGE / "clock.ram.bin").read_bytes(), tmp_path)
    proof = json.loads((tmp_path / "rom-load.json").read_text())
    assert proof["ram_loaded"] is True and "baud setter failed" in proof["error"]
    assert port.image_writes[-1] == 0x22


@pytest.mark.parametrize("startup_fails", [False, True])
def test_actual_rom_load_fresh_collector_stops_at_next_without_rf(
    tmp_path, monkeypatch, startup_fails
):
    port = Port()

    @contextmanager
    def opened(_helper, _folder):
        try:
            yield port
        finally:
            port.is_open = False

    monkeypatch.setattr(recovery, "open_rom", opened)
    monkeypatch.setattr(recovery, "ownership", lambda: {"resources_released": not port.is_open})
    # Initial ownership is checked before the mocked lease begins.
    port.is_open = False
    original_open = opened

    @contextmanager
    def lease(helper, folder):
        port.is_open = True
        with original_open(helper, folder) as handle:
            yield handle

    monkeypatch.setattr(recovery, "open_rom", lease)
    original_write_text = Path.write_text

    def delayed_proof_write(path, *args, **kwargs):
        if path.name == "rom-load.json":
            assert port.baudrate == 1_041_667, (
                "startup baud must change before slow proof serialization/write"
            )
            assert port.timeout == 0.05 and port.write_timeout == 0.25
        return original_write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", delayed_proof_write)
    startup_raw = b"OpenFlight normal-slot-clock-v1\nl3dump:/>"

    def startup(_handle):
        if startup_fails:
            error = RuntimeError("incomplete startup")
            error.raw = b"retained partial startup"
            raise error
        return startup_raw

    monkeypatch.setattr(HELPER, "startup", startup)
    monkeypatch.setattr(HELPER, "boot_identity", lambda: "fake-host-boot")
    files = session.SessionFiles(tmp_path / "session", cooperative=True)
    if startup_fails:
        with pytest.raises(RuntimeError, match="incomplete startup"):
            with session.open_runtime(PACKAGE, files, load_from_rom=True):
                pytest.fail("startup failure cannot yield a collector")
        assert (files.folder / "startup.bin").read_bytes() == b"retained partial startup"
    else:
        with session.open_runtime(PACKAGE, files, load_from_rom=True) as collector:
            files.publish("next")
            assert (
                collector.fresh_runtime and collector.generation == 0 and collector.next_shot == 1
            )
            assert collector.normal_slot_binding["boot"] == collector.context.boot
            assert files.state["phase"] == "next"
    assert not port.is_open
    assert not port.breaks
    assert port.writes[0] == b"\xaa\x00\x03\x20\x20"
    assert 0x21 in port.image_writes and 0x26 in port.image_writes and port.image_writes[-1] == 0x22
    assert all(
        raw.startswith(b"\xaa") or raw.startswith(b"triggerLog clockProbe ") or raw == b"stats\n"
        for raw in port.writes
    )
    assert not (files.folder / "commands.jsonl").exists()


@pytest.mark.parametrize("option", ["resume", "diagnostic", "preload_only", "handoff"])
def test_rom_rejects_other_runtime_modes_before_device_actions(tmp_path, option):
    files = session.SessionFiles(tmp_path / "session")
    with pytest.raises(ValueError):
        with session.open_runtime(PACKAGE, files, load_from_rom=True, **{option: True}):
            pytest.fail("must refuse")


@pytest.mark.parametrize("fault", [None, "owner", "identity"])
def test_open_preserves_implicit_purge_bytes_and_refuses_owner_or_identity(
    tmp_path, monkeypatch, fault
):
    info = {"target": "fake", "stat": [1, 2, 3]}
    checks = []

    def current(_link):
        checks.append(True)
        return {**info, "target": "changed"} if fault == "identity" and len(checks) > 1 else info

    class Serial(Port):
        def __init__(self, **kwargs):
            super().__init__("pending")
            self.settings = kwargs
            self.is_open = False

        def open(self):
            self._reset_input_buffer()
            self.is_open = True

        def _reset_input_buffer(self):
            self.pending = b""

        def close(self):
            self.is_open = False

        def fileno(self):
            return 123

    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=Serial))
    monkeypatch.setattr(recovery, "discover", lambda: (Path("fake"), info))
    monkeypatch.setattr(recovery, "identity", current)

    def unowned():
        if fault == "owner":
            raise ValueError("busy")

    monkeypatch.setattr(recovery, "require_unowned", unowned)
    monkeypatch.setattr(recovery, "handle_identity", lambda _: [1, 2, 3])

    @contextmanager
    def lock(_port):
        yield

    helper = SimpleNamespace(IWR6843DeviceLock=lock)
    if fault:
        with pytest.raises(ValueError):
            with recovery.open_rom(helper, tmp_path):
                pytest.fail("must refuse")
    else:
        with recovery.open_rom(helper, tmp_path) as port:
            assert port.pending == b"unexpected\n"
            with pytest.raises(ValueError):
                recovery.load_verified_rom(
                    HELPER, port, (PACKAGE / "clock.ram.bin").read_bytes(), tmp_path
                )
            assert port.writes == [] and port.breaks == []
        assert not port.is_open
