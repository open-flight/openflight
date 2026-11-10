"""Fresh failed-startup transaction authentication and actual zero-attempt attachment."""

import json
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import rom_recovery as recovery
import tester_sync_session as session
from test_rom_recovery import HELPER, PACKAGE, WIRE, Port

from openflight.camera import fresh_ram_attachment as proof_tools
from tests.test_internal_sync_resume import STATS


@pytest.mark.parametrize("fault", ["build", "ram_sha256", "pristine_resume", "normal_slot_clocks"])
def test_fresh_attachment_checks_exact_identity_and_both_capabilities(tmp_path, monkeypatch, fault):
    identity = proof_tools.reviewed_package_identity(
        proof_tools.digest((PACKAGE / "MANIFEST.json").read_bytes())
    )
    changed = replace(
        identity, **{fault: False if fault.endswith(("resume", "clocks")) else "0" * 64}
    )
    monkeypatch.setattr(proof_tools, "reviewed_package_identity", lambda _digest: changed)
    folder = tmp_path / ("d" * 32)
    folder.mkdir()
    with pytest.raises(ValueError, match="reviewed"):
        proof_tools.inspect_parent(folder, PACKAGE, host_boot="host")


def parent_fixture(root):
    folder = root / ("d" * 32)
    folder.mkdir(parents=True)
    port = Port()
    recovery.load_verified_rom(HELPER, port, (PACKAGE / "clock.ram.bin").read_bytes(), folder)
    usb = {
        "idVendor": "10c4",
        "idProduct": "ea70",
        "serial": "fixture",
        "interface": "00",
        "target": "fake",
        "stat": [1, 2, 3],
    }
    (folder / "rom-owner.json").write_text(
        json.dumps({"before": usb, "after": usb, "closed": True, "fstat": usb["stat"]})
    )
    (folder / "session.json").write_text(
        json.dumps({"mode": "capture", "recovery_kind": "fresh_ram_from_verified_rom"})
    )
    (folder / "status.json").write_text(
        json.dumps(
            {
                "phase": "failed",
                "phase_token": "token",
                "mode": "capture",
                "attempts": [],
                "resources_released": True,
                "normal_boot_restore_needed": True,
                "recovery_kind": "fresh_ram_from_verified_rom",
                "updated_mono_ns": time.monotonic_ns(),
                "error": "RuntimeError('complete startup prompt unavailable; no CLI command sent')",
            }
        )
    )
    return folder, usb


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "attempt",
        "cli",
        "image",
        "ack",
        "owner",
        "restored",
        "missing",
        "ping_only",
        "lifecycle",
        "attempt_number",
    ],
)
def test_parent_requires_exact_ram_transaction_and_never_used_session(tmp_path, fault):
    folder, _ = parent_fixture(tmp_path)
    if fault in {"attempt", "cli", "restored"}:
        (
            folder
            / {
                "attempt": "attempt-001",
                "cli": "iwr-exchanges.json",
                "restored": "owner-restoration.json",
            }[fault]
        ).write_text("{}")
    if fault in {"image", "ack"}:
        path = folder / "rom-load.json"
        value = json.loads(path.read_text())
        row = next(
            row
            for row in value["traffic"]
            if row["type"] == ("write_requested" if fault == "image" else "read")
        )
        row["raw_b64"] = "eA=="
        path.write_text(json.dumps(value))
    if fault == "owner":
        path = folder / "rom-owner.json"
        value = json.loads(path.read_text())
        value["closed"] = False
        path.write_text(json.dumps(value))
    if fault == "missing":
        (folder / "rom-uart.bin").unlink()
    if fault == "ping_only":
        path = folder / "rom-load.json"
        value = json.loads(path.read_text())
        value["traffic"] = value["traffic"][:5]
        path.write_text(json.dumps(value))
        (folder / "rom-uart.bin").write_bytes(b"\0\4\xcc\0\xcc")
    if fault in {"lifecycle", "attempt_number"}:
        path = folder / "status.json"
        value = json.loads(path.read_text())
        value["iwr_lifecycle" if fault == "lifecycle" else "attempt_number"] = (
            {"rf_start_attempted": True} if fault == "lifecycle" else 1
        )
        path.write_text(json.dumps(value))
    if fault:
        with pytest.raises(ValueError):
            proof_tools.inspect_parent(folder, PACKAGE, host_boot="host")
    else:
        proof = proof_tools.inspect_parent(folder, PACKAGE, host_boot="host")
        assert proof["rom_commands"] > 2000 and proof["startup_missing"]
        assert proof["ram_sha256"] == HELPER.verify_package()["ram_sha256"]


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "active",
        "frames",
        "pending",
        "held",
        "bad_packet",
        "usb",
        "changed_parent",
        "runtime",
        "queued",
        "host_boot",
    ],
)
def test_actual_fresh_attachment_no_load_reset_or_rf(tmp_path, monkeypatch, fault):
    folder, usb = parent_fixture(tmp_path)
    proof = proof_tools.inspect_parent(folder, PACKAGE, host_boot="host")
    output = tmp_path / ("e" * 32)
    files = session.SessionFiles(output, cooperative=True)
    (output / "loaded-ram-proof.json").write_text(json.dumps(proof))
    if fault == "changed_parent":
        (folder / "session.log").write_text("changed")
    port = WIRE.Port(WIRE.Clock())
    port.runtime = "1234567890abcdef"
    port.is_open = False
    port.port = "fake"
    if fault == "queued":
        port.pending = b"queued"
    original_write = port.write
    probes = []

    def write(raw):
        command = raw.decode().strip()
        if command == "stats":
            port.writes.append(raw)
            stats = STATS
            if fault in {"active", "frames", "pending"}:
                stats = stats.replace(f"{fault}=0".encode(), f"{fault}=1".encode())
            port.pending = stats
            return len(raw)
        if command == "triggerLog result":
            port.writes.append(raw)
            packet = (bytes([1]) + bytes(163) if fault == "bad_packet" else bytes(164)).hex()
            port.pending = f"result v0 shot=0 ready={int(fault == 'held')}\npacket {packet[:164]}\npacket+ {packet[164:]}\nDone\nDone\nl3dump:/>".encode()
            return len(raw)
        if command.startswith("triggerLog clockProbe"):
            probes.append(command)
            if fault == "runtime" and len(probes) == 2:
                port.runtime = "2234567890abcdef"
        count = original_write(raw)
        port.pending = port.pending.replace(b"frame_seq=101", b"frame_seq=0")
        return count

    port.write = write

    @contextmanager
    def lease(_helper, _folder):
        port.is_open = True
        try:
            yield port
        finally:
            port.is_open = False

    monkeypatch.setattr(recovery, "open_rom", lease)
    monkeypatch.setattr(recovery, "ownership", lambda: {"resources_released": not port.is_open})
    monkeypatch.setattr(
        recovery, "identity", lambda _: {**usb, "serial": "wrong"} if fault == "usb" else usb
    )
    monkeypatch.setattr(recovery, "handle_identity", lambda _: usb["stat"])
    monkeypatch.setattr(
        HELPER, "boot_identity", lambda: "wrong" if fault == "host_boot" else "host"
    )
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    if fault:
        with pytest.raises((RuntimeError, ValueError)):
            with session.open_runtime(PACKAGE, files, attach_loaded_ram=True):
                pytest.fail("unsafe attachment cannot yield")
    else:
        with session.open_runtime(PACKAGE, files, attach_loaded_ram=True) as collector:
            assert (
                collector.fresh_runtime and collector.generation == 0 and collector.next_shot == 1
            )
            assert collector.context.boot == port.runtime
            files.publish("next")
        assert not (output / "startup.bin").exists()
        assert json.loads((output / "loaded-ram-attachment.json").read_text())[
            "startup_missing_not_fabricated"
        ]
    assert not port.is_open
    assert all(
        raw.startswith(b"triggerLog clockProbe ") or raw in {b"stats\n", b"triggerLog result\n"}
        for raw in port.writes
    )
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


def test_server_selects_latest_failed_parent_without_mutating_it(tmp_path, monkeypatch):
    from flask import Flask

    from openflight.camera import internal_sync_routes as routes
    from tests.test_internal_sync_routes import Jobs

    folder, _ = parent_fixture(tmp_path / "sessions")
    jobs = Jobs()
    controller = routes.InternalSyncController(
        root=folder.parent,
        package=PACKAGE,
        source=Path(__file__).parents[2],
        jobs=jobs,
        release=lambda: None,
    )
    controller.session = folder.name
    monkeypatch.setattr(routes, "host_boot_identity", lambda: "host")
    monkeypatch.setattr(
        routes.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=1, stdout=b"", stderr=b""),
    )
    app = Flask(__name__)
    routes.register(app, controller, Path("unused"))
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    response = app.test_client().post(
        "/api/tester/internal-sync/start", json={"attach_loaded_ram": True}
    )
    assert response.status_code == 202
    assert (
        "--attach-loaded-ram" in jobs.started[0][1][0]
        and "--load-from-rom" not in jobs.started[0][1][0]
    )
    metadata = json.loads((controller.root / controller.session / "session.json").read_text())
    assert (
        metadata["recovery_kind"] == "verified_fresh_ram_attachment"
        and metadata["previous_session_id"] == folder.name
    )
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
