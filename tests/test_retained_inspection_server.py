"""No-device checks for the retained inspection loopback adapter."""

import copy
import importlib.util
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/hardware-test/retained_inspection_server.py"
SPEC = importlib.util.spec_from_file_location("retained_inspection_server", SCRIPT)
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)
SESSION = "a" * 32
API = server.API


class FakeOwner:
    def __init__(self):
        self.state = {
            "session_id": SESSION,
            "mode": "ball_lock_inspection",
            "diagnostic": True,
            "resources_released": False,
            "phase": "next",
            "phase_token": "token-5",
            "attempt_number": 5,
            "attempts": [],
            "retry_available": False,
            "job": {"action": "internal_sync", "state": "running", "started_at": "original"},
        }
        self.commands = []
        self.events = []
        self.response = (200, {"ok": True})

    def status(self):
        return copy.deepcopy(self.state)

    def command(self, payload):
        self.commands.append(copy.deepcopy(payload))
        self.events.append("forwarded")
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeController:
    def __init__(self, owner):
        self.owner = owner
        self.view = {"state": "ready", "next_ready": True, "results": []}
        self.reservations = []
        self.notes = []
        self.on_reserve = lambda: None
        self.cached_preview = None

    def snapshot(self):
        return copy.deepcopy(self.view)

    def preview(self):
        return self.cached_preview

    def reserve_next(self, session_id, phase_token, *, command):
        self.reservations.append((session_id, phase_token, command))
        self.owner.events.append("baseline")
        self.on_reserve()
        self.view["next_ready"] = False

    def note_next_result(self, result):
        self.notes.append(result)


@pytest.fixture
def rig(tmp_path):
    owner = FakeOwner()
    controller = FakeController(owner)
    guard = server.OwnerGuard(owner, SESSION, 5)
    source, output = tmp_path / "original", tmp_path / "observer"
    source.mkdir()
    output.mkdir()
    screen = tmp_path / "screen.html"
    screen.write_text("screen")
    app = server.create_app(
        owner=owner,
        controller=controller,
        guard=guard,
        source_session_dir=source,
        output_dir=output,
        screen_path=screen,
    )
    app.testing = True
    return app, owner, controller, source, output


def post(client, command="next", **extra):
    return client.post(
        API + "/command", json={"command": command, "phase_token": "token-5", **extra}
    )


def test_get_enrichment_binds_exact_original_identity_and_never_commands(rig):
    app, owner, camera, _, _ = rig
    owner.state["attempts"] = [
        {
            "name": "attempt-005",
            "attempt_id": "b" * 32,
            "session_id": SESSION,
            "artifacts": ["RESULT.json"],
        }
    ]
    result = {
        "attempt_number": 5,
        "attempt_id": "b" * 32,
        "camera_evidence": {"status": "saved_unqualified"},
        "manifest": "attempt-005/manifest.json",
    }
    camera.view["results"] = [result]
    original = copy.deepcopy(owner.state)
    with app.test_client() as client:
        assert client.get("/").data == b"screen"
        for _ in range(3):
            response = client.get(API)
            assert response.json["attempts"][0]["retained_camera"] == result
            assert response.json["retained_camera"] == camera.view
        owner.state["attempts"][0]["attempt_id"] = "c" * 32
        assert "retained_camera" not in client.get(API).json["attempts"][0]
    assert original["attempts"][0].get("retained_camera") is None
    assert owner.commands == camera.reservations == camera.notes == []


def test_cached_preview_get_is_png_no_store_and_does_not_contact_owner(rig, monkeypatch):
    app, owner, camera, _, _ = rig
    monkeypatch.setattr(owner, "status", lambda: pytest.fail("preview contacted original owner"))
    with app.test_client() as client:
        assert client.get(API + "/camera-preview.png").status_code == 404
        png = b"\x89PNG\r\n\x1a\nunchanged-cached-preview"
        metadata = {"frame_id": "frame-1", "status": "too_dark", "p99": 9}
        camera.cached_preview = (png, metadata)
        for _ in range(3):
            response = client.get(API + "/camera-preview.png?frame=frame-1")
            assert response.status_code == 200
            assert response.data == png
            assert response.mimetype == "image/png"
            assert response.headers["Cache-Control"] == "no-store"
        assert client.post(API + "/camera-preview.png").status_code == 405
        assert camera.cached_preview == (png, metadata)
    assert owner.commands == camera.reservations == camera.notes == []


@pytest.mark.parametrize("visibility", ["too_dark", "saturated"])
def test_bad_visibility_keeps_stop_end_available_and_blocks_prepare(rig, visibility):
    app, owner, camera, _, _ = rig
    camera.view.update(next_ready=False, preview={"status": visibility})
    with app.test_client() as client:
        assert post(client).status_code == 409
        assert post(client, "stop").status_code == 200
        assert post(client, "end").status_code == 200
        owner.state.update(phase="paused", retry_available=True)
        assert post(client, "retry").status_code == 409
        camera.view.update(next_ready=True, preview={"status": "visible"})
        assert post(client, "retry").status_code == 200
    assert [command["command"] for command in owner.commands] == ["stop", "end", "retry"]


@pytest.mark.parametrize(
    "command", ["start", "resume", "restored", "reset_pressed", "switches_set", "GET", ""]
)
def test_rejects_unapproved_commands(rig, command):
    app, owner, camera, _, _ = rig
    with app.test_client() as client:
        assert post(client, command).status_code == 400
        assert client.post(API + "/" + command, json={}).status_code in (404, 405)
    assert owner.commands == camera.reservations == []


def test_exact_payload_and_same_origin_only(rig):
    app, owner, _, _, _ = rig
    with app.test_client() as client:
        assert post(client, url="http://remote/").status_code == 400
        assert client.post(API + "/command", json={"command": "stop"}).status_code == 400
        assert (
            client.post(
                API + "/command",
                json={"command": "stop", "phase_token": "token-5"},
                headers={"Origin": "http://remote"},
            ).status_code
            == 403
        )
        assert client.get(API + "/command").status_code == 405
    assert owner.commands == []


@pytest.mark.parametrize("command", ["next", "retry"])
def test_explicit_prepare_baselines_once_before_forward(rig, command):
    app, owner, camera, _, _ = rig
    if command == "retry":
        owner.state.update(phase="paused", retry_available=True)
    with app.test_client() as client:
        assert post(client, command).status_code == 200
        assert post(client, command).status_code == 409
    assert camera.reservations == [(SESSION, "token-5", command)]
    assert camera.notes == ["accepted"]
    assert owner.events == ["baseline", "forwarded"]
    assert owner.commands == [{"command": command, "phase_token": "token-5"}]


@pytest.mark.parametrize("command", ["stop", "end"])
def test_stop_end_bypass_camera_unavailable_and_preserve_upstream_response(rig, command):
    app, owner, camera, _, _ = rig
    camera.view.update(state="failed", next_ready=False)
    owner.response = (202, {"accepted": command})
    with app.test_client() as client:
        response = post(client, command)
        assert response.status_code == 202
        assert response.json == {"accepted": command}
    assert camera.reservations == camera.notes == []


def test_stop_handler_does_not_wait_for_next_baseline(rig):
    app, owner, camera, _, _ = rig
    entered, release = threading.Event(), threading.Event()

    def reserve():
        entered.set()
        assert release.wait(2)
        raise RuntimeError("Original phase changed during baseline")

    camera.on_reserve = reserve

    def next_request():
        with app.test_client() as client:
            assert post(client).status_code == 409

    thread = threading.Thread(target=next_request)
    thread.start()
    assert entered.wait(2)
    try:
        with app.test_client() as client:
            assert post(client, "stop").status_code == 200
    finally:
        release.set()
        thread.join(2)
    assert owner.commands == [{"command": "stop", "phase_token": "token-5"}]


def test_uncertain_next_is_never_repeated(rig):
    app, owner, camera, _, _ = rig
    owner.response = server.OwnerUnavailable("response lost")
    with app.test_client() as client:
        assert post(client).status_code == 409
        assert post(client).status_code == 409
    assert len(owner.commands) == 1
    assert camera.notes == ["uncertain"]


@pytest.mark.parametrize(
    "mutation",
    [
        {"session_id": "f" * 32},
        {"mode": "capture"},
        {"diagnostic": False},
        {"resources_released": True},
        {"job": {"action": "internal_sync", "state": "stopped", "started_at": "original"}},
        {"job": {"action": "internal_sync", "state": "running", "started_at": "replacement"}},
        {"phase_token": "changed"},
    ],
)
def test_replacement_dead_owner_and_stale_token_refused(rig, mutation):
    app, owner, camera, _, _ = rig
    owner.state.update(mutation)
    with app.test_client() as client:
        assert post(client, "stop").status_code == 409
    assert owner.commands == camera.reservations == []


def test_retry_requires_original_eligibility(rig):
    app, owner, camera, _, _ = rig
    owner.state.update(phase="paused", retry_available=False)
    with app.test_client() as client:
        assert post(client, "retry").status_code == 409
    assert owner.commands == camera.reservations == []


def test_separate_download_allowlists_and_containment(rig, tmp_path):
    app, owner, camera, source, output = rig
    (source / "attempt-004").mkdir()
    (source / "attempt-004/RESULT.json").write_text("original")
    (output / "attempt-005").mkdir()
    (output / "attempt-005/manifest.json").write_text("observer")
    (tmp_path / "secret").write_text("secret")
    owner.state["attempts"] = [
        {"name": "attempt-004", "artifacts": ["RESULT.json", "../../secret"]}
    ]
    camera.view["results"] = [{"manifest": "attempt-005/manifest.json", "archive": "../secret"}]
    with app.test_client() as client:
        radar = API + "/file/" + SESSION + "/"
        observer = API + "/observer-file/" + SESSION + "/"
        assert client.get(radar + "attempt-004/RESULT.json").data == b"original"
        assert client.get(observer + "attempt-005/manifest.json").data == b"observer"
        for route in (radar, observer):
            for name in (
                "../secret",
                "%2e%2e/secret",
                "attempt-004/../RESULT.json",
                "attempt-004%5cRESULT.json",
            ):
                assert client.get(route + name).status_code == 404
        assert client.get(radar + "attempt-005/manifest.json").status_code == 404
        assert client.get(observer + "attempt-004/RESULT.json").status_code == 404
        assert (
            client.get(radar.replace(SESSION, "f" * 32) + "attempt-004/RESULT.json").status_code
            == 404
        )
    assert owner.commands == []


def test_cli_without_execute_never_creates_output_or_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "LoopbackOwner", lambda: pytest.fail("owner contacted"))
    with pytest.raises(SystemExit):
        server.main(
            [
                "--expected-session",
                SESSION,
                "--expected-next-number",
                "5",
                "--source-session-dir",
                str(tmp_path),
                "--output-dir",
                str(tmp_path / "new"),
            ]
        )
    assert not (tmp_path / "new").exists()


def test_attach_paused_requires_completed_prefix_and_original_retry_proof():
    owner = FakeOwner()
    owner.state.update(
        phase="paused",
        retry_available=True,
        attempt_number=4,
        attempts=[
            {"name": f"attempt-{number:03d}", "attempt_id": str(number)} for number in range(1, 5)
        ],
    )
    assert server.OwnerGuard(owner, SESSION, 5).session_id == SESSION
    owner.state["attempts"][0]["name"] = "attempt-099"
    with pytest.raises(server.OwnerUnavailable):
        server.OwnerGuard(owner, SESSION, 5)
    owner.state["retry_available"] = False
    with pytest.raises(server.OwnerUnavailable):
        server.OwnerGuard(owner, SESSION, 5)


@pytest.mark.parametrize("bind_failure", [True, False])
def test_main_binds_loopback_before_starting_camera(tmp_path, monkeypatch, bind_failure):
    events = []
    source = tmp_path / SESSION
    source.mkdir()
    monkeypatch.setattr(server, "LoopbackOwner", FakeOwner)
    camera = SimpleNamespace(
        start=lambda: events.append("camera_start"), close=lambda: events.append("camera_close")
    )
    monkeypatch.setitem(
        sys.modules,
        "retained_inspection_camera",
        SimpleNamespace(RetainedInspectionCompanion=lambda *args, **kwargs: camera),
    )

    def bind(host, port, app, *, threaded):
        assert (host, port, threaded) == ("127.0.0.1", 8766, True)
        events.append("bind")
        if bind_failure:
            raise OSError("port occupied")
        return SimpleNamespace(
            serve_forever=lambda: events.append("serve"),
            server_close=lambda: events.append("socket_close"),
        )

    monkeypatch.setattr(server, "make_server", bind)
    args = [
        "--execute",
        "--expected-session",
        SESSION,
        "--expected-next-number",
        "5",
        "--source-session-dir",
        str(source),
        "--output-dir",
        str(tmp_path / "new"),
    ]
    if bind_failure:
        with pytest.raises(OSError, match="port occupied"):
            server.main(args)
        assert events == ["bind", "camera_close"]
    else:
        server.main(args)
        assert events == ["bind", "camera_start", "serve", "socket_close", "camera_close"]
