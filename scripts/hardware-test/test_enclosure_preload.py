"""Actual preload producer/load/collector path with a deterministic UART, never hardware."""

import json
import sys
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest
import tester_sync_session as session

from openflight.camera import enclosure_startup as receipts
from tests.test_enclosure_startup import CONTEXT, KERNEL
from tests.test_internal_sync_resume import BUILD, STATS


def producer(tmp_path, monkeypatch, fault=None):
    from test_joint_shot_clock import WIRE, ShotCollector, ShotPort

    monkeypatch.setattr(WIRE, "BUILD", BUILD)
    clock, events = WIRE.Clock(), []
    port = ShotPort(clock, 17)
    port.edit = lambda _command, raw: raw.replace(b"frame_seq=101", b"frame_seq=0")
    port.is_open = False
    original_write = port.write

    def write(data):
        events.append(data.decode().strip())
        if data == b"stats\n":
            port.writes.append(data)
            port.pending = STATS
            return len(data)
        return original_write(data)

    monkeypatch.setattr(port, "write", write)

    @contextmanager
    def opened(_port):
        assert not port.is_open
        port.is_open = True
        try:
            yield port
        finally:
            events.append("close")
            if fault == "close":
                raise OSError("CP210x close failed")
            port.is_open = False

    tokens = iter(f"{number:016x}" for number in range(1, 100))

    def collector(handle, **kwargs):
        return ShotCollector(
            handle,
            **{**kwargs, "now": clock, "nonce": lambda: next(tokens), "sleep": lambda _delay: None},
        )

    monkeypatch.setitem(sys.modules, "joint_shot_clock", SimpleNamespace(ShotCollector=collector))
    helper = SimpleNamespace(
        verify_package=lambda: {"source_fingerprint": BUILD},
        require_unowned=lambda: None,
        enhanced_port=lambda: "fake-enhanced",
        IWR6843DeviceLock=lambda _port: opened_lock(),
        open_serial=opened,
        RamOnlyLoader=lambda _port: SimpleNamespace(load_ram=lambda _raw: events.append("load")),
        startup=lambda _port: b"OpenFlight usb-result-freeze-fix\nl3dump:/>",
        boot_identity=lambda: "host-boot",
    )

    @contextmanager
    def opened_lock():
        events.append("lock")
        yield
        events.append("unlock")

    monkeypatch.setattr(session, "load_package", lambda *_args, **_kwargs: helper)
    monkeypatch.setattr(
        session, "resource_ownership", lambda: {"resources_released": not port.is_open}
    )
    calls = []

    def context(*_args):
        calls.append(True)
        value = deepcopy(CONTEXT)
        if len(calls) > 1 and fault == "source_changed":
            value["source"] = {"head": "changed"}
        return value

    monkeypatch.setattr(receipts, "runtime_context", context)
    after = KERNEL
    if fault == "kernel_lost":
        after = b"[9.000] history lost\n"
    elif fault == "disconnect":
        after += b"[9.000] usb 1-1.3: USB disconnect\n"
    histories = iter((KERNEL, after))
    monkeypatch.setattr(receipts, "read_kernel_history", lambda: next(histories))

    def confirm(files, command):
        with (files.folder / "commands.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps({"command": command, "phase_token": files.state["phase_token"]}) + "\n"
            )
        return command

    monkeypatch.setattr(session.SessionFiles, "wait", confirm)
    package = tmp_path / "package"
    package.mkdir()
    (package / "clock.ram.bin").write_bytes(b"synthetic reviewed RAM")
    return package, port, events


def test_real_preload_producer_loads_once_and_releases_never_rf_owner(tmp_path, monkeypatch):
    package, port, events = producer(tmp_path, monkeypatch)
    folder = tmp_path / ("a" * 32)
    receipt = session.run_preload(package, folder)
    proof = receipts.inspect_preload(receipt, CONTEXT)
    status = json.loads((folder / "status.json").read_text())
    assert events.count("load") == events.count("close") == 1
    assert [row for row in events if row not in {"load", "close", "lock", "unlock"}] == [
        "triggerLog clockProbe 00000000 00000001 00000000",
        "stats",
    ]
    assert not port.is_open
    assert status["phase"] == "stopped" and status["attempts"] == []
    assert status["uart_close_verified"] is True and status["resources_released"] is True
    assert status["iwr_lifecycle"]["rf_start_attempted"] is False
    assert proof["prior"]["runtime"] == "0000000000000001"


@pytest.mark.parametrize("fault", ["close", "kernel_lost", "disconnect", "source_changed"])
def test_real_preload_failure_preserves_evidence_without_receipt_or_rf(
    tmp_path, monkeypatch, fault
):
    package, port, events = producer(tmp_path, monkeypatch, fault)
    folder = tmp_path / ("a" * 32)
    with pytest.raises((OSError, ValueError, RuntimeError)):
        session.run_preload(package, folder)
    assert not (folder / "preload.json").exists()
    assert (folder / "startup.bin").exists() and (folder / "iwr-exchanges.json").exists()
    assert (folder / "preload-kernel-before.bin").read_bytes() == KERNEL
    assert (folder / "preload-kernel-after.bin").exists()
    assert json.loads((folder / "status.json").read_text())["phase"] == "failed"
    assert events.count("load") == 1
    assert not any(b"sensorStart" in command or b"l3dump\n" == command for command in port.writes)


def test_repeated_producer_output_cannot_mutate_sealed_original(tmp_path, monkeypatch):
    package, _port, events = producer(tmp_path, monkeypatch)
    folder = tmp_path / ("a" * 32)
    session.run_preload(package, folder)
    original = {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}
    with pytest.raises(ValueError):
        session.run_preload(package, folder)
    assert {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()} == original
    assert events.count("load") == 1


@pytest.mark.parametrize("execute", [False, True])
def test_cli_dispatches_explicit_preload_only_without_starting_a_capture(
    tmp_path, monkeypatch, execute
):
    observed = []
    args = [
        "tester",
        "--clock-package",
        str(tmp_path),
        "--output",
        str(tmp_path / "output"),
        "--preload-only",
    ]
    if execute:
        args.append("--execute")
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(session, "load_package", lambda *_args, **_kwargs: SimpleNamespace())
    monkeypatch.setattr(session.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(
        session, "run", lambda *_args, **_kwargs: pytest.fail("capture worker selected")
    )
    monkeypatch.setattr(
        session, "run_preload", lambda *args, **kwargs: observed.append((args, kwargs))
    )
    session.main()
    assert len(observed) == int(execute)
