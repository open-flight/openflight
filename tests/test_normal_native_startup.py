"""Cold native controls retain the real worker and require fresh normal setup."""

from types import SimpleNamespace

import pytest
from flask import Flask

from openflight.camera.normal_native import NormalNativeStartup
from tests.test_setup_service import BALL_PX, _confirm_box
from tests.test_setup_service import make as make_fixture, scene as scene_fixture

make = make_fixture
scene = scene_fixture


@pytest.fixture
def startup(tmp_path, make):
    service, _recorder = make()
    files = SimpleNamespace(folder=tmp_path, state={"phase": "switches", "phase_token": "a"})
    return NormalNativeStartup(files, lambda: service), service


def test_actual_worker_confirmations_are_phase_bound_and_single_use(startup):
    owner, _service = startup
    app = Flask(__name__)
    owner.register(app)
    client = app.test_client()
    assert (
        client.post(
            "/api/normal-native/startup", json={"action": "switches_set", "phase_token": "stale"}
        ).status_code
        == 409
    )
    assert not (owner.files.folder / "commands.jsonl").exists()
    assert (
        client.post(
            "/api/normal-native/startup", json={"action": "switches_set", "phase_token": "a"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/normal-native/startup", json={"action": "switches_set", "phase_token": "a"}
        ).status_code
        == 409
    )
    assert '"command": "switches_set"' in (owner.files.folder / "commands.jsonl").read_text()
    with pytest.raises(RuntimeError):
        owner.require_ready()


def test_real_measured_setup_after_reassembly_and_revision_change(startup, scene):
    owner, service = startup
    owner.loaded()
    with pytest.raises(RuntimeError):
        owner.require_ready()

    owner.action("reassembled", owner.status()["phase_token"])
    assert service.snapshot()["box"]["state"] == "not_set"
    with pytest.raises(RuntimeError):
        owner.action("accept_setup", owner.status()["phase_token"])
    _confirm_box(service, scene)
    assert service.aim("skip")["ok"]
    scene.in_box = BALL_PX
    assert service.range("measure")["ok"]
    assert owner.status()["can_accept_setup"]
    owner.action("accept_setup", owner.status()["phase_token"])
    owner.require_ready()
    assert (owner.files.folder / "normal-setup-admission.json").is_file()
    assert owner.accepted["revision"] == service.applied_revision
    assert owner.accepted["context"]["rig_sha256"] == "rig-a"
    assert service.range("clear")["ok"]
    assert owner.status()["phase"] == "setup"
    with pytest.raises(RuntimeError):
        owner.require_ready()


def test_bootstrap_http_serves_before_hardware_initialization(startup, tmp_path):
    import urllib.request

    owner, _service = startup
    (tmp_path / "index.html").write_text("native startup")
    http = owner.serve_bootstrap("127.0.0.1", 0, tmp_path)
    try:
        origin = f"http://127.0.0.1:{http.server_port}"
        assert urllib.request.urlopen(origin).read() == b"native startup"
        assert (
            b'"phase":"switches"'
            in urllib.request.urlopen(origin + "/api/normal-native/startup").read()
        )
        with pytest.raises(RuntimeError):
            owner.require_ready()
    finally:
        http.shutdown()
        http.server_close()
