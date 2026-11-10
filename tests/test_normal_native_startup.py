"""Cold native controls retain the real worker and require fresh normal setup."""

from types import SimpleNamespace

import pytest
from flask import Flask

from openflight.camera.normal_native import NormalNativeStartup
from tests.test_setup_service import (
    BALL_PX,
    _confirm_box,
    make as make_fixture,
    scene as scene_fixture,
)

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


def test_closed_owner_never_reopens_setup_or_prepare(startup):
    owner, _service = startup
    owner.close()
    assert owner.status()["enabled"] is False
    with pytest.raises(RuntimeError):
        owner.action("reassembled", owner.status()["phase_token"])
    with pytest.raises(RuntimeError):
        owner.require_ready()


@pytest.mark.parametrize(
    "logging_case", ["default", "explicit", "shared", "disabled", "external_iwr", "escape"]
)
def test_normal_cli_reserves_new_owner_without_tester_admission(
    monkeypatch, tmp_path, logging_case
):
    from openflight import kiosk_extensions, server, tester_hooks
    from openflight.camera import native_fusion

    built = []
    monkeypatch.setattr(
        native_fusion,
        "NativeFusionExtension",
        lambda *args, **kwargs: (built.append((args, kwargs)) or SimpleNamespace()),
    )
    monkeypatch.setattr(kiosk_extensions, "register", lambda _owner: None)
    for name in ("tester_setup_required", "tester_config_hash", "study_mode_enabled"):
        monkeypatch.setattr(tester_hooks, name, getattr(tester_hooks, name))
    monkeypatch.setattr(tester_hooks, "free_play_config", {})
    monkeypatch.setattr(tester_hooks.tester_page, "configure", lambda _port: None)
    control = tmp_path / "new-owner"
    argv = [
        "--normal-native-package",
        str(tmp_path / "package"),
        "--normal-native-control",
        str(control),
        "--trigger",
        "hardware",
        "--iwr6843",
        "--camera-capture",
    ]
    historical = tmp_path / "historical"
    historical.mkdir()
    sentinel = historical / "old-capture.bin"
    sentinel.write_bytes(b"old unrelated session")
    if logging_case == "explicit":
        argv.extend(["--log-dir", str(tmp_path / "dedicated")])
    elif logging_case == "shared":
        argv.extend(["--log-dir", str(historical)])
    elif logging_case == "disabled":
        argv.append("--no-logging")
    elif logging_case == "external_iwr":
        argv.extend(["--iwr6843-output-dir", str(historical)])
    elif logging_case == "escape":
        argv.extend(["--session-location", "../outside"])
    parser = server.build_parser()
    args = parser.parse_args(argv)
    if logging_case not in {"default", "explicit"}:
        with pytest.raises(SystemExit):
            tester_hooks._configure(args, parser)
        assert not built and not control.exists()
        assert sentinel.read_bytes() == b"old unrelated session"
        return
    tester_hooks._configure(args, parser)
    from openflight.session_logger import SessionLogger

    log = SessionLogger(log_dir=args.log_dir, enabled=True)
    assert log.log_dir == (
        tmp_path / ("new-owner-session" if logging_case == "default" else "dedicated")
    )
    assert log.log_dir.is_dir()
    assert sentinel not in log.log_dir.rglob("*")
    assert control not in log.log_dir.parents and log.log_dir not in control.parents
    assert control.is_dir()
    assert built[0][0][1] == control
    assert tester_hooks.free_play_config["session_mode"] == "normal_native"
    assert "tester_id" not in tester_hooks.free_play_config
    assert not tester_hooks.tester_setup_required
    assert tester_hooks.tester_config_hash is None
    with pytest.raises(RuntimeError, match="Stop & save"):
        tester_hooks.checkpoint_controller()
    with server_request_context(tester_hooks):
        assert tester_hooks._free_play_extra()["tester_url"] is None
    with pytest.raises(SystemExit):
        tester_hooks._configure(parser.parse_args(argv), parser)
    assert len(built) == 1


def server_request_context(tester_hooks):
    return tester_hooks.server.app.test_request_context("/")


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
    assert "Complete fresh measured setup" in owner.status()["message"]
    with pytest.raises(RuntimeError):
        owner.require_ready()


@pytest.mark.parametrize("previously_accepted", [False, True])
def test_failed_admission_write_never_authorizes_prepare(
    startup, scene, monkeypatch, previously_accepted
):
    owner, service = startup
    owner.loaded()
    owner.action("reassembled", owner.status()["phase_token"])
    _confirm_box(service, scene)
    assert service.aim("skip")["ok"]
    scene.in_box = BALL_PX
    assert service.range("measure")["ok"]
    if previously_accepted:
        owner.action("accept_setup", owner.status()["phase_token"])
        assert service.range("clear")["ok"]
        assert service.range("measure")["ok"]
    previous = owner.accepted
    previous_token = owner.status()["phase_token"]

    def fail_write(*_args):
        raise OSError("Admission storage unavailable")

    app = Flask(__name__)
    owner.register(app)
    with monkeypatch.context() as patch:
        patch.setattr("openflight.camera.enclosure_startup.write_json", fail_write)
        response = app.test_client().post(
            "/api/normal-native/startup",
            json={"action": "accept_setup", "phase_token": previous_token},
        )
    assert response.status_code == 409
    assert "Admission storage unavailable" in response.json["error"]
    assert owner.accepted == previous
    assert owner.status()["phase"] == "setup"
    assert owner.status()["phase_token"] == previous_token
    with pytest.raises(RuntimeError, match="Complete fresh measured setup"):
        owner.require_ready(reserve=True)
    assert not owner.capture_reserved
    owner.action("accept_setup", previous_token)
    owner.require_ready(reserve=True)
    assert owner.capture_reserved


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


def test_real_native_startup_hook_exposes_controls_before_open_then_gates_prepare(
    startup, monkeypatch, tmp_path, scene
):
    import atexit
    import signal

    from tester_sync_session import SessionFiles

    from openflight import server, tester_hooks
    from openflight.camera.clock_package_identity import NORMAL_SLOT_MANIFEST
    from openflight.camera.native_fusion import NativeFusionExtension

    _old, service = startup
    owner = NativeFusionExtension.__new__(NativeFusionExtension)
    owner.normal_native = True
    owner.package = tmp_path / "package"
    owner.package.mkdir()
    (owner.package / "MANIFEST.json").write_text("fixture")
    monkeypatch.setattr(
        "openflight.camera.enclosure_startup.digest", lambda _path: NORMAL_SLOT_MANIFEST
    )
    owner.files = SessionFiles(tmp_path / "native")
    monkeypatch.setattr(server, "app", Flask(__name__))
    monkeypatch.setattr(server, "setup_service", service)
    monkeypatch.setattr(atexit, "register", lambda *_args: None)
    monkeypatch.setattr(signal, "signal", lambda *_args: None)
    monkeypatch.setattr(tester_hooks, "free_play_pause", {})

    def open_collector():
        assert owner.normal_startup.status()["setup_required"]
        owner.files.publish("switches", message="Set physical switches")
        state = owner.normal_startup.status()
        owner.normal_startup.action("switches_set", state["phase_token"])
        owner.collector = SimpleNamespace(state={"rf_start_attempted": False})
        return tmp_path / "profile.cfg"

    monkeypatch.setattr(owner, "open_collector", open_collector)
    owner.on_startup(SimpleNamespace(host="127.0.0.1", web_port=0))
    client = server.app.test_client()
    phase = owner.files.state["phase_token"]
    assert client.post("/api/native-sync/next", json={"phase_token": phase}).status_code == 409
    assert not owner.collector.state["rf_start_attempted"]
    owner.normal_startup.action("reassembled", owner.normal_startup.status()["phase_token"])
    _confirm_box(service, scene)
    assert service.aim("skip")["ok"]
    assert service.range("measure")["ok"]
    owner.normal_startup.action("accept_setup", owner.normal_startup.status()["phase_token"])
    assert client.post("/api/native-sync/next", json={"phase_token": phase}).status_code == 200
    assert owner.normal_startup.capture_reserved
    assert client.post("/api/native-sync/next", json={"phase_token": phase}).status_code == 409
    assert not owner.collector.state["rf_start_attempted"]
