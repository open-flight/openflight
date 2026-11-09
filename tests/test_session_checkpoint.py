"""Native checkpoints retain a live owner while isolating portable evidence replay."""

import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from openflight import kiosk_extensions, server, session_bundle, tester_hooks
from openflight.camera.native_fusion import NativeFusionExtension
from openflight.session_checkpoint import NativeCheckpoint, inventory, native_write_lock
from openflight.session_logger import SessionLogger


@pytest.fixture
def checkpoint(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts/hardware-test"))
    from tester_sync_session import SessionFiles

    run = tmp_path / "sessions/tester/arm5/paired/run-01"
    session = SessionLogger(run, provenance_collector=lambda *_a: {})
    session.start_session(config={"tester_run_id": "run-01"})
    owner = object.__new__(NativeFusionExtension)
    owner.collector = SimpleNamespace(
        context=SimpleNamespace(boot="runtime-1"), connection="connection-1"
    )
    owner.files = SessionFiles(run / "native-sync" / ("a" * 32))
    owner.files.publish("next", manual_available=True)
    owner.attempt_lock = threading.Lock()
    owner.closed = owner.worker_alive = owner.publishing = False
    owner.finished = threading.Event()
    owner.finished.set()
    owner.iwr_capture = owner.camera_path = owner.previous_result = None
    owner.checkpoint_owner_id = uuid.uuid4().hex
    owner.camera = SimpleNamespace(
        ready_snapshot=lambda: {
            key: 0
            for key in (
                "collecting_tail",
                "awaiting_handoff",
                "saving",
                "pending_saves",
                "saved_captures",
            )
        }
    )
    config = {
        "enabled": True,
        "tester_id": "tester",
        "run_id": "run-01",
        "native_sync_enabled": True,
        "phase": "recording",
    }
    monkeypatch.setattr(tester_hooks, "free_play_config", config)
    monkeypatch.setattr(tester_hooks, "free_play_pause", {})
    monkeypatch.setattr(server, "shot_processing_pending", lambda: False)
    monkeypatch.setattr(server, "get_session_logger", lambda: session)
    monkeypatch.setattr(kiosk_extensions, "_extensions", [owner])
    item = NativeCheckpoint(owner, config, session)
    owner.checkpoint = item
    yield item
    if item.thread:
        item.thread.join(5)
    session.end_session()


def payload(item):
    state = item.status()
    return {key: state[key] for key in ("tester_id", "run_id", "owner_id", "phase_token")} | {
        "request_id": str(uuid.uuid4())
    }


@pytest.mark.parametrize(
    "fault", ["worker", "pending", "journal", "processing", "stale_owner", "stale_token"]
)
def test_busy_or_stale_checkpoint_cannot_pause_or_close_owner(checkpoint, monkeypatch, fault):
    item = checkpoint
    request = payload(item)
    if fault == "worker":
        item.owner.worker_alive = True
    elif fault == "pending":
        item.owner.camera.ready_snapshot = lambda: {"collecting_tail": 1}
    elif fault == "journal":
        item.owner.attempt_lock.acquire()
    elif fault == "processing":
        monkeypatch.setattr(server, "shot_processing_pending", lambda: True)
    else:
        request["owner_id" if fault == "stale_owner" else "phase_token"] = "stale"
    try:
        with pytest.raises(RuntimeError):
            item.create(request)
        assert not tester_hooks.free_play_pause and not item.owner.closed
        assert item.owner.files.state["phase"] == "next"
    finally:
        if fault == "journal":
            item.owner.attempt_lock.release()


def test_snapshot_barrier_refuses_cross_process_commands_and_legacy_resume(checkpoint, monkeypatch):
    item = checkpoint
    entered, release = threading.Event(), threading.Event()
    copy = __import__("shutil").copytree

    def slow_copy(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return copy(*args, **kwargs)

    monkeypatch.setattr("openflight.session_checkpoint.shutil.copytree", slow_copy)
    monkeypatch.setattr(
        "openflight.session_checkpoint.subprocess.run",
        lambda *_a, **_kw: SimpleNamespace(returncode=1),
    )
    request = payload(item)
    assert item.create(request)["phase"] == "snapshotting"
    assert entered.wait(1)
    with pytest.raises(session_bundle.SnapshotBusy):
        with native_write_lock(item.owner.files.folder):
            pytest.fail("command writer entered snapshot copy")
    with pytest.raises(RuntimeError, match="snapshot"):
        item.resume(payload(item))
    release.set()
    item.thread.join(4)
    assert item.status()["phase"] == "failed" and item.status()["snapshot_sealed"]
    assert item.create(request)["checkpoint_id"] == item.state["checkpoint_id"]
    with pytest.raises(RuntimeError, match="checkpoint"):
        tester_hooks.resume_free_play()
    collector = item.owner.collector
    token = item.owner.files.state["phase_token"]
    item.resume(payload(item))
    assert item.owner.collector is collector and not item.owner.closed
    assert (
        item.owner.files.state["phase"] == "next" and item.owner.files.state["phase_token"] != token
    )
    assert not (item.owner.files.folder / "commands.jsonl").exists()


def test_checkpoint_pause_does_not_allow_next_acquire_to_write_or_poll_uart(checkpoint):
    item = checkpoint
    tester_hooks.free_play_pause.update(cause="checkpoint")
    item.owner.files.publish("checkpoint")
    item.owner.previous_result = {"saved": True}
    item.owner.require_safe_retry = lambda *_a: pytest.fail("UART proof ran during snapshot pause")
    item.owner.files.command = lambda: pytest.fail("command reader ran before checkpoint resume")
    stop = threading.Event()
    before = inventory(item.run)
    errors = []

    def acquire():
        try:
            item.owner.acquire(None, None, stop, None)
        except InterruptedError as error:
            errors.append(str(error))

    thread = threading.Thread(target=acquire)
    thread.start()
    assert not stop.wait(0.05)
    stop.set()
    thread.join(2)
    assert errors and inventory(item.run) == before


def test_checkpoint_http_identity_and_legacy_mutations_are_authoritative(checkpoint):
    item = checkpoint
    client = server.app.test_client()
    assert client.get("/api/free-play/checkpoint?tester_id=other").status_code == 409
    state = client.get("/api/free-play/checkpoint?tester_id=tester&run_id=run-01").get_json()
    assert state["owner_id"] == item.binding["owner_id"] and state["checkpoint_available"]
    assert client.post("/api/free-play/checkpoint", json=[]).status_code == 400
    assert (
        client.post(
            "/api/free-play/checkpoint", json={**payload(item), "owner_id": "old"}
        ).status_code
        == 409
    )
    tester_hooks.free_play_pause.update(cause="checkpoint")
    item.owner.files.publish("checkpoint")
    item.state["phase"] = "snapshotting"
    for route, body in (
        ("resume", {}),
        ("photo", {"action": "skip"}),
        ("target-line", {}),
        ("next-exposure", {}),
    ):
        assert client.post("/api/free-play/" + route, json=body).status_code == 409
    assert client.post("/api/free-play/checkpoint/resume", json=payload(item)).status_code == 409
    item.state["phase"] = "failed"
    previous = item.state["phase_token"]
    answer = client.post("/api/free-play/checkpoint/resume", json=payload(item))
    assert answer.status_code == 200 and answer.get_json()["paused"] is False
    assert item.state["phase_token"] != previous
    item.owner.collector.connection = "replacement"
    assert client.get("/api/free-play/checkpoint?tester_id=tester&run_id=run-01").status_code == 409


def test_parent_checkpoint_proxy_refuses_stale_run_before_overwriting_identity(
    tmp_path, monkeypatch
):
    from flask import Flask

    from openflight.free_play import FreePlayController

    controller = FreePlayController(tmp_path, None, None, kiosk_port=5000)
    (tmp_path / "tester").mkdir()
    controller.begin("tester", "new-run", tmp_path / "tester/run")
    calls = []
    monkeypatch.setattr(
        controller, "_kiosk", lambda *args: calls.append(args) or (200, b'{"artifacts":{}}')
    )
    app = Flask(__name__)
    controller.register(app)
    client = app.test_client()
    for method in (client.get, client.post):
        response = method(
            "/api/tester/free-play/checkpoint",
            **(
                {"query_string": {"tester_id": "tester", "run_id": "old-run"}}
                if method == client.get
                else {"json": {"tester_id": "tester", "run_id": "old-run"}}
            ),
        )
        assert response.status_code == 409
    assert (
        client.post(
            "/api/tester/free-play/checkpoint/resume",
            json={"tester_id": "tester", "run_id": "old-run"},
        ).status_code
        == 409
    )
    assert calls == []


def test_failed_checkpoint_with_unfinished_work_can_stop_but_cannot_resume(checkpoint, monkeypatch):
    from flask import Flask

    from openflight.free_play import register_kiosk_routes

    item = checkpoint
    tester_hooks.free_play_pause.update(cause="checkpoint")
    item.owner.files.publish("checkpoint")
    item.owner.worker_alive = True
    item.state["phase"] = "snapshotting"
    closed = threading.Event()
    config = tester_hooks.free_play_config
    monkeypatch.setattr("openflight.free_play.tester_request", lambda *_a, **_kw: {})
    app = Flask(__name__)
    register_kiosk_routes(app, config, closed.set)
    client = app.test_client()
    assert client.post("/api/free-play", json={"action": "stop"}).status_code == 409
    item.state["phase"] = "failed"
    assert item.status()["stop_available"] and not item.status()["resume_available"]
    with pytest.raises(RuntimeError):
        item.resume(payload(item))
    assert client.post("/api/free-play", json={"action": "stop"}).status_code == 200
    assert closed.wait(2) and item.owner.files.state["phase"] == "checkpoint"


def test_actual_manual_checkpoint_child_is_portable_and_keeps_owner_until_explicit_resume(
    checkpoint, tmp_path, monkeypatch
):
    from manual_sensor_control import manual_attempt
    from test_manual_sensor_control import Collector
    from test_ops_camera_control import FakeRig

    item = checkpoint
    collector = Collector([])
    collector.context, collector.connection = (
        item.owner.collector.context,
        item.owner.collector.connection,
    )
    item.owner.collector = collector
    folder = item.owner.files.folder / "attempt-001"
    result = manual_attempt(
        collector,
        item.owner.files,
        folder,
        rig=FakeRig(folder / "ops-camera"),
        sleep=lambda _: None,
    )
    assert result["status"] == "manual_control_complete_unqualified"
    item.owner.files.publish("next", manual_available=True)
    item.owner.previous_result, item.owner.current_attempt = result, folder
    proofs = []

    def proof(_folder, retained):
        assert retained is result and collector.state["stop_verified"]
        proofs.append(True)

    item.owner.require_safe_retry = proof
    sentinel = object()
    monkeypatch.setattr(server, "monitor", sentinel)
    port, writes = collector.port, list(collector.port.writes)
    before = inventory(item.run)
    item.create(payload(item))
    item.thread.join(60)
    assert not item.thread.is_alive(), item.state
    assert item.state["phase"] == "paused", item.state
    assert item.state["report"]["worker_pid"] != os.getpid()
    assert (
        server.monitor is sentinel and item.owner.collector is collector and collector.port is port
    )
    assert collector.port.writes == writes and proofs == [True]
    assert {
        key: value for key, value in inventory(item.run).items() if not key.endswith("status.json")
    } == {key: value for key, value in before.items() if not key.endswith("status.json")}
    assert item.status()["resume_available"] and item.state["snapshot_sealed"]
    archive = item.artifact("snapshot.zip", item.state)
    report = item.artifact("report.json", item.state)
    assert report.is_file() and session_bundle.validate_bundle(archive)
    client = server.app.test_client()
    downloaded = client.get(item.status()["artifacts"]["snapshot"])
    assert downloaded.status_code == 200 and downloaded.data[:2] == b"PK"
    assert "attachment" in downloaded.headers["Content-Disposition"]
    downloaded.close()
    downloaded_report = client.get(item.status()["artifacts"]["report"])
    assert downloaded_report.status_code == 200
    assert downloaded_report.get_json()["checkpoint_id"] == item.state["checkpoint_id"]
    downloaded_report.close()
    with pytest.raises(RuntimeError, match="another"):
        item.artifact("snapshot.zip", {**item.state, "owner_id": "old-owner"})
    item.resume(payload(item))
    assert not tester_hooks.free_play_pause and collector.port.writes == writes
    assert item.owner.files.state["phase"] == "next" and not item.owner.closed
    assert not (item.owner.files.folder / "commands.jsonl").exists()

    portable = tmp_path / "portable"
    portable.mkdir()
    shutil.copyfile(archive, portable / "snapshot.zip")
    request = json.loads((archive.parent / "request.json").read_text())
    request["archive"] = str(portable / "snapshot.zip")
    request["source"] = "/nonexistent-old-pi-checkout/src/openflight/session_checkpoint.py"
    (portable / "request.json").write_text(json.dumps(request))
    item.session.end_session()
    original = item.run.resolve()
    assert original.is_relative_to(tmp_path.resolve())
    shutil.rmtree(original)
    root = Path(__file__).parents[1]
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join((str(root / "src"), str(root))))
    completed = subprocess.run(
        [sys.executable, "-m", "openflight.session_checkpoint", str(portable / "request.json")],
        cwd=portable,
        env=environment,
        capture_output=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr.decode()
    replay = json.loads((portable / "report.json").read_text())
    assert replay["archive_sha256"] == request["archive_sha256"]
    assert replay["worker_pid"] != os.getpid() and server.monitor is sentinel
    assert replay["physical_timing_qualified"] is False


def test_checkpoint_proxy_streams_allowlisted_artifact_without_buffering(tmp_path, monkeypatch):
    from flask import Flask

    from openflight.free_play import FreePlayController

    (tmp_path / "tester").mkdir()
    controller = FreePlayController(tmp_path, None, None, kiosk_port=5000)
    controller.begin("tester", "run-01", tmp_path / "tester/run")
    reads, closed = [], []

    class Stream:
        headers = {"Content-Type": "application/zip"}

        def read(self, size):
            reads.append(size)
            return b"ZIP" if len(reads) == 1 else b""

        def close(self):
            closed.append(True)

    monkeypatch.setattr("openflight.free_play.urllib.request.urlopen", lambda *_a, **_kw: Stream())
    app = Flask(__name__)
    controller.register(app)
    client = app.test_client()
    assert client.get("/api/tester/free-play/checkpoint/artifact/private.txt").status_code == 404
    response = client.get(
        "/api/tester/free-play/checkpoint/artifact/snapshot.zip?tester_id=tester&run_id=run-01&owner_id=owned&checkpoint_id=sealed"
    )
    assert response.status_code == 200 and response.data == b"ZIP"
    response.close()
    assert reads == [1024 * 1024, 1024 * 1024] and closed == [True]


def test_actual_checkpoint_proxy_preserves_parent_pause_mapping_and_tester_mirror(
    checkpoint, monkeypatch
):
    from flask import Flask

    from openflight.free_play import FreePlayController

    item = checkpoint
    item.config["control_port"] = 8765
    mirrors = []

    def mirror():
        with native_write_lock(item.owner.files.folder):
            mirrors.append(tester_hooks._pause_state())

    monkeypatch.setattr(tester_hooks, "_tell_tester", mirror)
    monkeypatch.setattr(item, "_snapshot", lambda: None)
    parent = FreePlayController(item.tester.parent, None, None, kiosk_port=5000)
    parent.begin("tester", "run-01", item.run)
    child = server.app.test_client()

    def kiosk(path, body=None):
        answer = child.post("/api/free-play" + path, json=body)
        return answer.status_code, answer.get_data()

    monkeypatch.setattr(parent, "_kiosk", kiosk)
    app = Flask(__name__)
    parent.register(app)
    client = app.test_client()
    response = client.post("/api/tester/free-play/checkpoint", json=payload(item))
    assert response.status_code == 202 and response.get_json()["paused"] is True
    assert parent.run["paused"]["cause"] == "checkpoint"
    item.thread.join(2)
    item.state["phase"] = "failed"
    response = client.post("/api/tester/free-play/checkpoint/resume", json=payload(item))
    assert response.status_code == 200 and parent.run["paused"] is None
    assert mirrors[0]["cause"] == "checkpoint" and mirrors[1] is None
    monkeypatch.setattr(parent, "_kiosk", lambda *_a: (200, b'{"paused":true}'))
    parent.to_kiosk("tester", "/checkpoint", {})
    assert parent.run["paused"] == {"cause": "checkpoint", "controls": None}


def test_photo_writer_finishes_under_pause_barrier_before_snapshot_copy(checkpoint, monkeypatch):
    import zipfile

    item = checkpoint
    request = payload(item)
    entered, release, created = threading.Event(), threading.Event(), threading.Event()
    photo = item.run / "face-photos/photo.pgm"

    def photo_write():
        with tester_hooks._pause_lock:
            photo.parent.mkdir()
            photo.write_bytes(b"first-half")
            entered.set()
            assert release.wait(2)
            photo.write_bytes(b"complete-photo")

    writer = threading.Thread(target=photo_write)
    writer.start()
    assert entered.wait(1)
    monkeypatch.setattr(
        "openflight.session_checkpoint.subprocess.run",
        lambda *_a, **_kw: SimpleNamespace(returncode=1),
    )
    caller = threading.Thread(target=lambda: (item.create(request), created.set()))
    caller.start()
    assert not created.wait(0.05)
    release.set()
    writer.join(2)
    caller.join(2)
    item.thread.join(5)
    assert created.is_set() and item.state["snapshot_sealed"]
    archive = item.artifact("snapshot.zip", item.state)
    with zipfile.ZipFile(archive) as saved:
        assert saved.read("tester/arm5/paired/run-01/face-photos/photo.pgm") == b"complete-photo"
