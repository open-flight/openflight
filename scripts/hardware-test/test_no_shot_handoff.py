"""Actual sealed collectors and recorded static preflight; never hardware."""

import json
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest
import rom_recovery
import tester_sync_session as session
from test_fresh_ram_attachment import parent_fixture
from test_joint_shot_clock import ShotCollector
from test_rom_recovery import HELPER, PACKAGE, WIRE

from openflight.camera import no_shot_handoff as handoff
from openflight.camera.fresh_ram_attachment import inspect_parent
from tests.test_internal_sync_resume import STATS


class Port(WIRE.Port):
    def __init__(self):
        super().__init__(WIRE.Clock())
        self.clock.ns = time.monotonic_ns() + 1000000
        self.runtime = "1234567890abcdef"
        self.active = False
        self.frames = 0
        self.configured = False
        self.ball = "waiting"
        self.is_open = False
        self.port = "fake"

    def state(self):
        raw = STATS.replace(b"frames=0", f"frames={self.frames}".encode(), 1)
        if self.configured:
            raw = raw.replace(b"calib=0x0", b"calib=0x1ffe").replace(
                b"plan=0pre/16post loops=0 used=0/786432",
                b"plan=9pre/15post loops=12 used=732672/786432",
            )
            raw = raw.replace(
                b"ball state=off follow=0 bin=0",
                f"ball state={self.ball} follow=1 bin=21 reason=none locks=1 releases=0 window=20+53".encode(),
            )
        return raw.replace(b"active=0", f"active={int(self.active)}".encode()).replace(
            b"Done\nl3dump:/>",
            b"detect dropped=0 stale=0 notice_dropped=0 shed=0 stale_read=0\nDone\nl3dump:/>",
        )

    def write(self, raw):
        command = raw.decode().strip()
        if command.startswith("triggerLog clockProbe"):
            count = super().write(raw)
            self.pending = self.pending.replace(
                b"frame_seq=101", f"frame_seq={self.frames}".encode()
            )
            return count
        self.writes.append(raw)
        if command == "sensorStart":
            self.active, self.configured, self.frames = True, True, 1
        elif command == "sensorStop":
            if self.active:
                self.frames += 3
            self.active = False
        if command == "stats":
            self.pending = self.state()
        elif command == "triggerLog result":
            packet = bytes(164).hex()
            self.pending = f"result v0 shot=0 ready=0\npacket {packet[:164]}\npacket+ {packet[164:]}\nDone\nDone\nl3dump:/>".encode()
        elif command == "ball status":
            self.pending = b"ball state=waiting\nDone\nDone\nl3dump:/>"
        elif command in handoff.START or command == "sensorStop":
            count = 2 if command in {"debugCfg 0", "triggerCfg 32 1 0", "ball cfg 1 1"} else 1
            self.pending = b"Done\n" * count + b"l3dump:/>"
        else:
            raise AssertionError(f"forbidden fake command {command}")
        return len(raw)


def collector(port):
    return ShotCollector(
        port,
        build=HELPER.verify_package()["source_fingerprint"],
        host_boot="host",
        now=port.clock,
        sleep=lambda delay: setattr(port.clock, "ns", port.clock.ns + round(delay * 1e9)),
    )


def history(tmp_path, monkeypatch, *, released=True, return_owner=False, write_preflight=True):
    import joint_clock_rig

    ram, usb = parent_fixture(tmp_path)
    folder = tmp_path / ("c" * 32)
    files = session.SessionFiles(folder, cooperative=True)
    origin = inspect_parent(ram, PACKAGE, host_boot="host")
    port = Port()
    pre = collector(port)
    pre.identity(initial=False)
    pre.exchange("stats")
    (folder / "loaded-ram-precheck.json").write_text(
        json.dumps({"context": asdict(pre.context), "exchanges": pre.rows})
    )
    owned = collector(port)
    initial = owned.attach_zero_attempt_runtime(port.runtime)
    initial.update(
        prior=origin,
        context=asdict(owned.context),
        generation=0,
        next_shot=1,
        connection=owned.connection,
    )
    (folder / "loaded-ram-proof.json").write_text(json.dumps(origin))
    (folder / "loaded-ram-attachment.json").write_text(json.dumps(initial))
    (folder / "session.json").write_text(
        json.dumps(
            {
                "mode": "capture",
                "recovery_kind": "verified_fresh_ram_attachment",
                "previous_session_id": ram.name,
            }
        )
    )

    class Rig:
        native_capture = False
        trace_attempt_id = None

        def __init__(self, **kwargs):
            self.folder = kwargs["folder"]
            self.stop = threading.Event()

        def prepare(self):
            self.folder.mkdir()

        def close(self):
            (self.folder / "RESULT.json").write_text(json.dumps({"host_quiet": True, "errors": []}))

    monkeypatch.setattr(joint_clock_rig, "RigControl", Rig)
    monkeypatch.setattr(
        session,
        "camera_evidence",
        lambda *_a, **_k: {"status": "missing_or_ambiguous", "clips": []},
    )
    original_begin, original_arm = owned.begin, owned.arm

    def begin():
        original_begin()
        owned.deadline_ns = owned.now() + 150000000

    def arm(index):
        port.ball = "waiting"
        original_arm(index)

    monkeypatch.setattr(owned, "begin", begin)
    monkeypatch.setattr(owned, "arm", arm)
    commands = []
    result = None
    for number in (1, 2):
        if number > 1:
            # Existing worker checks again for the explicit Retry, after its pause proof.
            assert session.retry_safety(owned, result)["available"]
        files.publish("preparing_attempt", mode="capture", attempt_number=number)
        commands.append(
            {
                "command": "next" if number == 1 else "retry",
                "session_id": folder.name,
                "phase_token": "token",
            }
        )
        port.ball = "waiting" if number == 1 else "locked"
        result = session.attempt(
            owned,
            files,
            folder / f"attempt-{number:03d}",
            camera=SimpleNamespace(output_dir=tmp_path / "camera"),
            radar=object(),
        )
        assert session.retry_safety(owned, result)["available"]
    (folder / "iwr-exchanges.json").write_text(json.dumps(owned.rows, indent=2) + "\n")
    (folder / "iwr-notices.json").write_text("[]")
    (folder / "commands.jsonl").write_text("".join(json.dumps(row) + "\n" for row in commands))
    files.publish(
        "paused",
        resources_released=False,
        normal_boot_restore_needed=True,
        retry_available=True,
    )
    if write_preflight:
        receipt = tmp_path / "no-shot-preflights" / f"{folder.name}.json"
        receipt.parent.mkdir(exist_ok=True)
        receipt.write_text(
            json.dumps(handoff.inspect_no_shot(folder, PACKAGE, host_boot="host", released=False))
        )
    if released:
        commands.append(
            {"command": "end", "session_id": folder.name, "phase_token": files.state["phase_token"]}
        )
        (folder / "commands.jsonl").write_text("".join(json.dumps(row) + "\n" for row in commands))
        (folder / "rom-owner.json").write_text(
            json.dumps({"before": usb, "after": usb, "fstat": usb["stat"], "closed": True})
        )
        files.publish("stopped", resources_released=True, retry_available=False)
    assert (
        owned.port.writes.count(b"sensorStart\n") == owned.port.writes.count(b"sensorStop\n") == 2
    )
    if return_owner:
        return folder, usb, owned, files
    return folder, usb


def test_recorded_paused_snapshot_is_static_preflight_only():
    workspace = Path(__file__).resolve().parents[3]
    root = workspace / "research/iwr-usb-recovery-2026-11-09"
    folder = root / "placement-control/61c9b650c89043dca197570f16e427f3"
    if not folder.exists():
        pytest.skip("retained rig snapshot not installed")
    proof = handoff.inspect_no_shot(
        folder,
        PACKAGE,
        host_boot="2e030b72-cd92-46cc-8ef2-6f45cedbabb7",
        released=False,
        ram_parent=root / "deployment/dff1bc8ac0fb4700a8465b30a79626d9",
    )
    assert (
        proof["generation"],
        proof["frame"],
        proof["next_shot"],
        proof["normal_slot_dump_sequence"],
    ) == (2, 3155, 1, 0)
    assert not proof["released"] and not proof["acquisition_eligible"]


@pytest.mark.parametrize(
    "fault", [None, "enable", "notice", "partial", "dump", "held", "host", "paused", "end_eio"]
)
def test_complete_no_shot_history_only(tmp_path, monkeypatch, fault):
    folder, _ = history(tmp_path, monkeypatch, released=fault != "paused")
    if fault in {"enable", "partial", "dump"}:
        p = folder / "iwr-exchanges.json"
        rows = json.loads(p.read_text())
        row = next(r for r in rows if r["command"] == "triggerCfg 32 1 0")
        if fault == "partial":
            row["written_bytes"] -= 1
        else:
            row["command"] = "triggerCfg 32 1 1" if fault == "enable" else "l3dump"
        p.write_text(json.dumps(rows))
    if fault == "notice":
        (folder / "iwr-notices.json").write_text('[{"notice":"Triggered"}]')
    if fault == "end_eio":
        p = folder / "iwr-exchanges.json"
        rows = json.loads(p.read_text())
        rows[-2]["error"] = "SerialException"
        p.write_text(json.dumps(rows))
    if fault == "held":
        (folder / "attempt-002/iwr-result.bin").write_bytes(b"held")
    if fault:
        with pytest.raises(ValueError):
            handoff.inspect_no_shot(
                folder, PACKAGE, host_boot="wrong" if fault == "host" else "host"
            )
    else:
        proof = handoff.inspect_no_shot(folder, PACKAGE, host_boot="host")
        assert proof["generation"] == 2 and proof["released"]


@pytest.mark.parametrize("fault", [None, "runtime", "frame", "stats", "result", "queued", "nonce"])
def test_real_new_collector_attaches_without_config_or_rf(tmp_path, monkeypatch, fault):
    folder, usb = history(tmp_path, monkeypatch)
    proof = handoff.inspect_no_shot(folder, PACKAGE, host_boot="host")
    port = Port()
    port.configured = True
    port.frames = proof["frame"]
    port.ball = "waiting"
    if fault == "runtime":
        port.runtime = "2234567890abcdef"
    if fault == "frame":
        port.frames += 1
    original = port.write

    def write(raw):
        count = original(raw)
        if raw == b"stats\n" and fault == "stats":
            port.pending = port.pending.replace(b"pending=0", b"pending=1")
        if raw == b"triggerLog result\n" and fault == "result":
            port.pending = port.pending.replace(b"ready=0", b"ready=1")
        return count

    port.write = write
    if fault == "queued":
        port.pending = b"uncertain"
    owned = collector(port)
    if fault == "nonce":
        owned.nonce = lambda: proof["runtime"]
    before = {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    if fault:
        with pytest.raises((ValueError, RuntimeError)):
            handoff.attach_no_shot(owned, proof)
        assert owned.failed and owned.generation == 0 and not owned.fresh_runtime
    else:
        result = handoff.attach_no_shot(owned, proof)
        assert (
            owned.fresh_runtime
            and owned.generation == 2
            and owned.next_shot == 1
            and owned.normal_slot_dump_sequence == 0
        )
        assert owned.state["stop_verified"] and result["reused_clock_mapping"] is False
    assert all(
        raw.startswith(b"triggerLog clockProbe ") or raw in {b"stats\n", b"triggerLog result\n"}
        for raw in port.writes
    )
    assert before == {
        str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


def test_server_no_shot_flag_selects_only_latest_stopped_parent(tmp_path, monkeypatch):
    from flask import Flask

    from openflight.camera import internal_sync_routes as routes
    from tests.test_internal_sync_routes import Jobs

    folder, _ = history(tmp_path, monkeypatch)
    jobs = Jobs()
    controller = routes.InternalSyncController(
        root=tmp_path,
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
    response = app.test_client().post(
        "/api/tester/internal-sync/start", json={"resume_no_shot": True}
    )
    assert response.status_code == 202
    assert (
        "--resume-no-shot" in jobs.started[0][1][0]
        and "--load-from-rom" not in jobs.started[0][1][0]
    )
    assert (
        json.loads((tmp_path / controller.session / "no-shot-proof.json").read_text())[
            "prior_session_id"
        ]
        == folder.name
    )


def test_actual_worker_new_application_lease_preserves_no_shot_owner_state(tmp_path, monkeypatch):
    folder, usb = history(tmp_path, monkeypatch)
    proof = handoff.inspect_no_shot(folder, PACKAGE, host_boot="host")
    output = tmp_path / ("e" * 32)
    files = session.SessionFiles(output, cooperative=True)
    (output / "no-shot-proof.json").write_text(json.dumps(proof))
    port = Port()
    port.configured = True
    port.frames = proof["frame"]
    port.ball = "waiting"

    @contextmanager
    def lease(_helper, _output):
        port.is_open = True
        try:
            yield port
        finally:
            port.is_open = False

    monkeypatch.setattr(rom_recovery, "open_rom", lease)
    monkeypatch.setattr(rom_recovery, "ownership", lambda: {"resources_released": not port.is_open})
    monkeypatch.setattr(rom_recovery, "identity", lambda _: usb)
    monkeypatch.setattr(rom_recovery, "handle_identity", lambda _: usb["stat"])
    monkeypatch.setattr(HELPER, "boot_identity", lambda: "host")
    with session.open_runtime(PACKAGE, files, resume_no_shot=True) as owned:
        files.publish("next")
        assert (
            owned.generation == 2 and owned.next_shot == 1 and owned.normal_slot_dump_sequence == 0
        )
        assert (
            owned.normal_slot_binding["boot"] == proof["runtime"] and owned.state["stop_verified"]
        )
    assert not port.is_open and not (output / "startup.bin").exists()
    assert all(
        raw.startswith(b"triggerLog clockProbe ") or raw in {b"stats\n", b"triggerLog result\n"}
        for raw in port.writes
    )
    assert (
        json.loads((output / "no-shot-attachment.json").read_text())["reused_clock_mapping"]
        is False
    )


def test_actual_run_end_closes_stopped_owner_without_new_uart_commands(tmp_path, monkeypatch):
    folder, usb, owned, files = history(
        tmp_path, monkeypatch, released=False, return_owner=True, write_preflight=False
    )
    monkeypatch.setattr(session, "SessionFiles", lambda *_a, **_k: files)
    paused_journal = []

    @contextmanager
    def lease(*_a, **_k):
        owned.port.is_open = True
        try:
            yield owned
        finally:
            owned.port.is_open = False
            (folder / "rom-owner.json").write_text(
                json.dumps({"before": usb, "after": usb, "fstat": usb["stat"], "closed": True})
            )
            (folder / "iwr-exchanges.json").write_text(json.dumps(owned.rows, indent=2) + "\n")
            files.state["resources_released"] = True

    monkeypatch.setattr(session, "open_runtime", lease)

    def already_paused(_collector, _files, _result=None):
        # Resume at the old worker's existing wait, whose one pause proof is in the journal.
        files.publish("paused", retry_available=True, resources_released=False)
        return files.wait("retry")

    monkeypatch.setattr(session, "wait_retry", already_paused)

    def wait(expected):
        if expected == "next":
            raise session.AttemptStopped("already paused")
        assert expected == "retry"
        receipt = tmp_path / "no-shot-preflights" / f"{folder.name}.json"
        receipt.parent.mkdir(exist_ok=True)
        proof = handoff.inspect_no_shot(folder, PACKAGE, host_boot="host", released=False)
        receipt.write_text(json.dumps(proof))
        paused_journal.append((folder / "iwr-exchanges.json").read_bytes())
        with (folder / "commands.jsonl").open("a") as stream:
            stream.write(
                json.dumps(
                    {
                        "command": "end",
                        "session_id": folder.name,
                        "phase_token": files.state["phase_token"],
                    }
                )
                + "\n"
            )
        raise session.SessionEnded("End")

    monkeypatch.setattr(files, "wait", wait)
    session.run(PACKAGE, folder)
    assert (
        owned.port.writes.count(b"sensorStart\n") == owned.port.writes.count(b"sensorStop\n") == 2
    )
    assert (folder / "iwr-exchanges.json").read_bytes() == paused_journal[0]
    proof = handoff.inspect_no_shot(folder, PACKAGE, host_boot="host")
    assert proof["end_semantics"] == "closed_after_verified_stopped_retry; no_new_uart_commands"


def test_original_zero_attempt_guard_still_refuses_used_history(tmp_path, monkeypatch):
    folder, _ = history(tmp_path, monkeypatch)
    proof = handoff.inspect_no_shot(folder, PACKAGE, host_boot="host")
    port = Port()
    port.frames = proof["frame"]
    port.configured = True
    with pytest.raises(ValueError, match="RF frames"):
        collector(port).attach_zero_attempt_runtime(proof["runtime"])
    assert len(port.writes) == 1 and port.writes[0].startswith(b"triggerLog clockProbe ")


@pytest.mark.parametrize("fault", ["running", "paused", "missing_receipt", "changed_immutable"])
def test_no_shot_api_refuses_active_or_unreviewed_history(tmp_path, monkeypatch, fault):
    from flask import Flask

    from openflight.camera import internal_sync_routes as routes
    from tests.test_internal_sync_routes import Jobs

    folder, _ = history(tmp_path, monkeypatch, released=fault != "paused")
    if fault == "missing_receipt":
        (tmp_path / "no-shot-preflights" / f"{folder.name}.json").unlink()
    if fault == "changed_immutable":
        (folder / "attempt-002/trigger-policy.json").write_text("changed")
    jobs = Jobs()
    if fault == "running":
        jobs.state = {"state": "running", "action": "internal_sync"}
    controller = routes.InternalSyncController(
        root=tmp_path,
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
    response = app.test_client().post(
        "/api/tester/internal-sync/start", json={"resume_no_shot": True}
    )
    assert response.status_code == 409 and not jobs.started and controller.session == folder.name


def test_next_explicit_begin_advances_authenticated_generation_only_once(tmp_path, monkeypatch):
    folder, _ = history(tmp_path, monkeypatch)
    proof = handoff.inspect_no_shot(folder, PACKAGE, host_boot="host")
    port = Port()
    port.configured = True
    port.frames = proof["frame"]
    owned = collector(port)
    handoff.attach_no_shot(owned, proof)
    assert port.writes.count(b"sensorStart\n") == 0
    owned.begin()
    assert owned.generation == 3 and owned.next_shot == 1 and owned.normal_slot_dump_sequence == 0
    assert port.writes.count(b"sensorStart\n") == 1
    owned.finish()


def test_paused_preflight_requires_its_complete_owned_retry_proof(tmp_path, monkeypatch):
    folder, _ = history(tmp_path, monkeypatch, released=False)
    path = folder / "iwr-exchanges.json"
    rows = json.loads(path.read_text())
    path.write_text(json.dumps(rows[:-3]))
    with pytest.raises(ValueError, match="retry proof"):
        handoff.inspect_no_shot(folder, PACKAGE, host_boot="host", released=False)
