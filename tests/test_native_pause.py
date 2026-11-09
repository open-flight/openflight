"""Photo pauses cannot prepare a native capture or revive a queued Next."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

from openflight import kiosk_extensions, server, tester_hooks
from openflight.camera import native_fusion
from openflight.camera.native_free_play import FreePlayNativeControls


class AttemptStarted(Exception):
    pass


@pytest.fixture
def owner(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/hardware-test"))
    from tester_sync_session import SessionFiles

    item = object.__new__(native_fusion.NativeFusionExtension)
    item.files = SessionFiles(tmp_path)
    item.files.publish("next")
    item.finished = threading.Event()
    item.finished.set()
    item.attempt_lock = threading.Lock()
    item.iwr_capture = item.camera_path = item.association = None
    item.publishing, item.sequence = False, 0
    item.worker_alive = False
    item.collector = item.camera = object()

    def attempt(*_args, **_kwargs):
        assert item.files.state["phase"] == "preparing"
        with pytest.raises(RuntimeError, match="finish"):
            native_fusion.prepare_native_pause()
        raise AttemptStarted()

    item.tools = SimpleNamespace(attempt=attempt)
    monkeypatch.setattr(tester_hooks, "free_play_pause", {})
    monkeypatch.setattr(kiosk_extensions, "_extensions", [item])
    return item


def _queue_next(owner, token=None):
    with (owner.files.folder / "commands.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {"command": "next", "phase_token": token or owner.files.state["phase_token"]}
            )
            + "\n"
        )


def test_pause_invalidates_queued_next_even_if_resumed_before_worker_polls(owner):
    previous = owner.files.state["phase_token"]
    _queue_next(owner)
    with tester_hooks._pause_lock:
        native_fusion.prepare_native_pause()
        tester_hooks.free_play_pause["cause"] = "photo"
    assert owner.files.state["phase_token"] != previous
    tester_hooks.free_play_pause.clear()

    class Stop:
        def is_set(self):
            return False

        def wait(self, _seconds):
            assert owner.sequence == 0
            assert owner.files.state["phase"] == "next"
            _queue_next(owner)
            return False

    with pytest.raises(AttemptStarted):
        owner.acquire(None, None, Stop(), None)
    assert owner.sequence == 1
    assert owner.files.state["phase"] == "preparing"


def test_paused_worker_discards_even_current_token_next_and_stays_stoppable(owner):
    tester_hooks.free_play_pause["cause"] = "aim"
    _queue_next(owner)

    class Stop:
        def is_set(self):
            return False

        def wait(self, _seconds):
            assert owner.sequence == 0
            assert owner.files.command() is None
            return True

    with pytest.raises(InterruptedError, match="session stopped"):
        owner.acquire(None, None, Stop(), None)


def test_resume_invalidates_pause_era_request_before_worker_polls(owner):
    app = Flask(__name__)
    controls = FreePlayNativeControls(None, None, None, pause_reader=lambda: None)
    controls.controller = SimpleNamespace(
        command=lambda _command, token: _queue_next(owner, token) or {"accepted": True}
    )
    controls.register(app)
    with tester_hooks._pause_lock:
        native_fusion.prepare_native_pause()
        tester_hooks.free_play_pause["cause"] = "photo"
    pause_token = owner.files.state["phase_token"]
    assert (
        app.test_client()
        .post(
            "/api/tester/free-play/native-sync/command",
            json={"command": "next", "phase_token": pause_token},
        )
        .status_code
        == 200
    )
    with tester_hooks._pause_lock:
        native_fusion.resume_native_pause()
        tester_hooks.free_play_pause.clear()
    assert owner.files.state["phase_token"] != pause_token

    class Stop:
        def is_set(self):
            return False

        def wait(self, _seconds):
            assert owner.sequence == 0
            _queue_next(owner)
            return False

    with pytest.raises(AttemptStarted):
        owner.acquire(None, None, Stop(), None)
    assert owner.sequence == 1


def test_paused_worker_honors_stop_command(owner):
    tester_hooks.free_play_pause["cause"] = "photo"
    (owner.files.folder / "commands.jsonl").write_text(
        json.dumps({"command": "stop", "phase_token": owner.files.state["phase_token"]}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(InterruptedError, match="operator stopped"):
        owner.acquire(None, None, threading.Event(), None)
    assert owner.sequence == 0


def test_stop_already_set_cannot_start_a_queued_capture(owner):
    _queue_next(owner)
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError, match="session stopped"):
        owner.acquire(None, None, stop, None)
    assert owner.sequence == 0
    assert owner.files.offset == 0


def test_missing_native_owner_refuses_pause(monkeypatch):
    monkeypatch.setattr(kiosk_extensions, "_extensions", [])
    with pytest.raises(RuntimeError, match="owner"):
        native_fusion.prepare_native_pause()


@pytest.mark.parametrize("busy", ["phase", "unfinished", "iwr", "camera", "worker", "queued"])
def test_pause_rejects_native_work_without_rotating_token(owner, busy):
    if busy == "phase":
        owner.files.publish("processing")
    elif busy == "unfinished":
        owner.finished.clear()
    elif busy == "worker":
        owner.worker_alive = True
    elif busy == "queued":
        owner.files.state["command_pending"] = True
    else:
        setattr(owner, "iwr_capture" if busy == "iwr" else "camera_path", object())
    token = owner.files.state["phase_token"]
    with pytest.raises(RuntimeError, match="finish"):
        native_fusion.prepare_native_pause()
    assert owner.files.state["phase_token"] == token


@pytest.mark.parametrize("command", ["next", "manual"])
def test_native_next_route_refuses_pause_and_accepts_same_token_after_resume(
    owner, monkeypatch, command
):
    app = Flask(__name__)
    monkeypatch.setattr(server, "app", app)
    monkeypatch.setattr(native_fusion.atexit, "register", lambda *_args: None)
    monkeypatch.setattr(native_fusion.signal, "signal", lambda *_args: None)
    owner.open_collector = lambda: owner.files.folder / "profile.cfg"
    owner.on_startup(SimpleNamespace())
    token = owner.files.state["phase_token"]
    tester_hooks.free_play_pause["cause"] = "photo"
    route = f"/api/native-sync/{command}"
    assert app.test_client().post(route, json=[1]).status_code == 400
    response = app.test_client().post(route, json={"phase_token": token})
    assert response.status_code == 409
    assert not (owner.files.folder / "commands.jsonl").exists()
    tester_hooks.free_play_pause.clear()
    assert app.test_client().post(route, json={"phase_token": token}).status_code == 200
    assert owner.files.command() == command
    assert app.test_client().post(route, json={"phase_token": token}).status_code == 409


def test_tester_native_next_refuses_pause_without_touching_command_token():
    app = Flask(__name__)
    pause = {"cause": "photo"}
    controls = FreePlayNativeControls(None, None, None, pause_reader=lambda: pause)
    calls = []
    controls.controller = SimpleNamespace(
        command=lambda *args: calls.append(args) or {"accepted": True}
    )
    controls.register(app)
    client = app.test_client()
    body = {"command": "next", "phase_token": "same-token"}
    assert client.post("/api/tester/free-play/native-sync/command", json=body).status_code == 409
    assert calls == []
    pause.clear()
    assert client.post("/api/tester/free-play/native-sync/command", json=body).status_code == 200
    assert calls == [("next", "same-token")]
