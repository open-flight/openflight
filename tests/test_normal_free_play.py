"""Normal Stop packages only the stopped current run, without tester services."""

import hashlib
import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

from openflight import free_play, session_bundle
from openflight.camera import clock_package_identity


@pytest.fixture
def normal(tmp_path, monkeypatch):
    roots = {name: tmp_path / name for name in ("session", "control", "package")}
    for root in roots.values():
        root.mkdir()
    (roots["session"] / "shots.jsonl").write_text('{"shot":1}\n')
    (roots["session"] / "face.jpg").write_bytes(b"face")
    (roots["session"] / "camera.pgm").write_bytes(b"camera")
    (roots["control"] / "attempt-001").mkdir()
    (roots["control"] / "attempt-001" / "iwr-track.raw").write_bytes(b"track")
    (roots["control"] / "normal-setup-admission.json").write_text('{"revision":1}')
    (roots["package"] / "clock.ram.bin").write_bytes(b"sealed")
    sha = hashlib.sha256(b"sealed").hexdigest()
    (roots["package"] / "MANIFEST.json").write_text(
        json.dumps(
            {
                "source_fingerprint": "build",
                "ram_sha256": sha,
                "files": {"clock.ram.bin": {"bytes": 6, "sha256": sha}},
            }
        )
    )
    monkeypatch.setattr(
        clock_package_identity,
        "reviewed_package_identity",
        lambda _digest: SimpleNamespace(build="build", ram_sha256=sha),
    )

    def no_tester(*_args, **_kwargs):
        pytest.fail("Normal run called a tester service")

    monkeypatch.setattr(free_play, "tester_request", no_tester)
    config = {
        "enabled": True,
        "phase": "recording",
        "session_mode": "normal_native",
        "run_id": "current",
    }
    stopped = []

    def finish():
        stopped.append(True)
        (roots["control"] / "stop.json").write_text('{"verified":true}')

    app = Flask(__name__)
    free_play.register_kiosk_routes(app, config, finish, normal_sources=lambda: roots)
    return app.test_client(), config, roots, stopped


def wait(config):
    deadline = time.monotonic() + 5
    while config["phase"] in {"stopping", "packaging"} and time.monotonic() < deadline:
        time.sleep(0.005)
    assert config["phase"] not in {"stopping", "packaging"}


def test_actual_normal_cli_defaults_archive_only_dedicated_session(normal, tmp_path, monkeypatch):
    from openflight import kiosk_extensions, server, tester_hooks
    from openflight.camera import native_fusion
    from openflight.session_logger import SessionLogger

    client, config, roots, _stopped = normal
    historical = roots["session"]
    (historical / "old-history-secret").write_text("earlier unrelated capture")
    monkeypatch.setattr(
        native_fusion, "NativeFusionExtension", lambda *_args, **_kwargs: SimpleNamespace()
    )
    monkeypatch.setattr(kiosk_extensions, "register", lambda _owner: None)
    for name in ("tester_setup_required", "tester_config_hash", "study_mode_enabled"):
        monkeypatch.setattr(tester_hooks, name, getattr(tester_hooks, name))
    monkeypatch.setattr(tester_hooks, "free_play_config", {})
    monkeypatch.setattr(tester_hooks.tester_page, "configure", lambda _port: None)
    parser = server.build_parser()
    args = parser.parse_args(
        [
            "--normal-native-package",
            str(roots["package"]),
            "--normal-native-control",
            str(tmp_path / "current-control"),
            "--trigger",
            "hardware",
            "--iwr6843",
            "--camera-capture",
        ]
    )
    tester_hooks._configure(args, parser)
    logger = SessionLogger(log_dir=args.log_dir, enabled=True)
    logger.start_session(config={"session_mode": "normal_native"})
    logger.end_session()
    roots.update(session=logger.log_dir, control=args.normal_native_control)
    assert client.post("/api/free-play", json={"action": "stop"}).status_code == 200
    wait(config)
    assert config["phase"] == "ready", config
    archive = tmp_path / "scoped.zip"
    archive.write_bytes(client.get(config["bundle"]["download_url"]).data)
    with zipfile.ZipFile(archive) as zipped:
        assert not any("old-history-secret" in name for name in zipped.namelist())
        assert not any("shots.jsonl" in name for name in zipped.namelist())
        assert any(name.startswith("current/session/") for name in zipped.namelist())


def test_stop_download_and_done_are_local_and_portable(normal, tmp_path):
    client, config, roots, stopped = normal
    (tmp_path / "unrelated-secret").write_text("do not package")
    assert client.post("/api/free-play", json={"action": "close"}).status_code == 409
    assert client.post("/api/free-play", json={"action": "stop"}).status_code == 200
    wait(config)
    assert config["phase"] == "ready", config
    assert stopped == [True] and config["capture_closed"]
    assert "path" not in config["bundle"]
    response = client.get(config["bundle"]["download_url"])
    assert response.status_code == 200
    archive = tmp_path / "download.zip"
    archive.write_bytes(response.data)
    session_bundle.validate_bundle(archive)
    with zipfile.ZipFile(archive) as zipped:
        names = set(zipped.namelist())
        assert "current/session/face.jpg" in names
        assert "current/session/camera.pgm" in names
        assert "current/session/shots.jsonl" in names
        assert "current/native/attempt-001/iwr-track.raw" in names
        assert "current/native/normal-setup-admission.json" in names
        assert "current/native/stop.json" in names
        assert "current/package/MANIFEST.json" in names
        assert "current/package/clock.ram.bin" in names
        assert not any("unrelated-secret" in name for name in names)
        receipt = json.loads(zipped.read("current/normal-session.json"))
        assert receipt["artifact_roots"][str(roots["control"].resolve())] == "current/native"
    assert client.get("/api/free-play/bundle/other").status_code == 404
    assert client.get("/api/free-play/bundle/../session").status_code == 404
    assert (
        client.post("/api/free-play", json={"action": "close", "run_id": "old"}).status_code == 409
    )
    assert client.post("/api/free-play", json={"action": "close"}).json["phase"] == "closed"
    assert client.get("/api/free-play").json == {"enabled": False}
    assert client.get(config["bundle"]["download_url"]).status_code == 200


def test_failed_stop_never_claims_a_saved_bundle(tmp_path, monkeypatch):
    app = Flask(__name__)
    config = {
        "enabled": True,
        "phase": "recording",
        "session_mode": "normal_native",
        "run_id": "current",
    }

    def fail():
        raise RuntimeError("native RF stop unverified")

    def forbidden():
        pytest.fail("Unsafe stop reached evidence packaging")

    monkeypatch.setattr(free_play, "tester_request", lambda *_: pytest.fail("tester request"))
    free_play.register_kiosk_routes(app, config, fail, normal_sources=forbidden)
    client = app.test_client()
    client.post("/api/free-play", json={"action": "stop"})
    wait(config)
    assert config["phase"] == "error" and "unverified" in config["error"]
    assert not config.get("capture_closed") and not config.get("bundle")
    assert client.get("/api/free-play/bundle/current").status_code == 404


def test_package_failure_can_retry_without_repeating_native_stop(normal, monkeypatch):
    client, config, _, stopped = normal
    original = free_play._normal_bundle
    monkeypatch.setattr(
        free_play, "_normal_bundle", lambda *_: (_ for _ in ()).throw(RuntimeError("disk busy"))
    )
    client.post("/api/free-play", json={"action": "stop"})
    wait(config)
    assert config["phase"] == "error" and config["capture_closed"]
    monkeypatch.setattr(free_play, "_normal_bundle", original)
    client.post("/api/free-play", json={"action": "stop"})
    wait(config)
    assert config["phase"] == "ready", config.get("error")
    assert stopped == [True]


def test_disjoint_control_root_uses_session_disk_and_excludes_siblings(normal, tmp_path):
    _, config, roots, _ = normal
    external = tmp_path / "elsewhere" / "startup" / "owner"
    external.mkdir(parents=True)
    (external / "journal.bin").write_bytes(b"journal")
    (external.parent / "other-owner-secret").write_bytes(b"excluded")
    roots["control"] = external
    built = free_play._normal_bundle(config, roots)
    assert (
        Path(built["path"]).parent == roots["session"].parent / ".normal-native-bundles" / "current"
    )
    with zipfile.ZipFile(built["path"]) as zipped:
        assert "current/native/journal.bin" in zipped.namelist()
        assert not any("other-owner-secret" in name for name in zipped.namelist())


def test_evidence_changes_during_copy_refuse_bundle(normal, monkeypatch):
    _, config, roots, _ = normal
    original = free_play.shutil.copytree

    def changed(source, target):
        result = original(source, target)
        (Path(source) / "late-write").write_bytes(b"changed")
        return result

    monkeypatch.setattr(free_play.shutil, "copytree", changed)
    with pytest.raises(session_bundle.SnapshotChanged):
        free_play._normal_bundle(config, roots)


def test_output_inside_control_root_is_refused(normal):
    _, config, roots, _ = normal
    roots["control"] = roots["session"].parent
    with pytest.raises(ValueError, match="overlaps"):
        free_play._normal_bundle(config, roots)


def test_package_tamper_refuses_bundle(normal):
    _, config, roots, _ = normal
    (roots["package"] / "clock.ram.bin").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="package member changed"):
        free_play._normal_bundle(config, roots)
