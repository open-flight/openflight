"""Persisted enclosure workflow state never turns a failed preload into a fresh launch."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from openflight.camera.enclosure_startup import EnclosureStartupController


class Jobs:
    def __init__(self):
        self.commands = []

    def status(self):
        return {"state": "idle"}

    def start(self, action, commands, _log, **_kwargs):
        self.commands.append((action, commands))
        raise RuntimeError("synthetic child launch failure")


def controller(tmp_path, jobs):
    package = tmp_path / "package"
    package.mkdir(exist_ok=True)
    (package / "MANIFEST.json").write_text("{}")
    return EnclosureStartupController(
        root=tmp_path / "workflow",
        package=package,
        jobs=jobs,
        source=Path(__file__).parents[1],
        release=lambda: None,
        invalidate=lambda _tester, _token: None,
        ownership=lambda: {"resources_released": True},
    )


def test_stale_load_token_is_rejected_without_launch(tmp_path):
    jobs = Jobs()
    owner = controller(tmp_path, jobs)
    with pytest.raises(RuntimeError):
        owner.action("tester", "load", "stale")
    assert jobs.commands == []


def test_failed_preload_is_persisted_and_cannot_silently_reload_after_restart(tmp_path):
    jobs = Jobs()
    owner = controller(tmp_path, jobs)
    with pytest.raises(RuntimeError, match="synthetic"):
        owner.action("tester", "load", owner.status("tester")["phase_token"])
    state = controller(tmp_path, jobs).status("tester")
    assert state["phase"] == "failed" and state["active"] is False
    assert state["pending"] is True
    assert state["can_load"] is False and state["can_restore"] is True
    with pytest.raises(RuntimeError):
        controller(tmp_path, jobs).action("tester", "load", state["phase_token"])
    assert len(jobs.commands) == 1
    command = jobs.commands[0][1][0]
    assert "--preload-only" in command and "--resume-zero-attempt" not in command


def test_explicit_restore_preserves_failure_and_allows_intentional_new_load(tmp_path):
    jobs = Jobs()
    owner = controller(tmp_path, jobs)
    with pytest.raises(RuntimeError):
        owner.action("tester", "load", owner.status("tester")["phase_token"])
    failed = owner.status("tester")
    restored = owner.action("tester", "restored", failed["phase_token"])
    assert restored["phase"] == "idle" and restored["can_load"] is True
    assert list((tmp_path / "workflow").rglob("owner-restoration.json"))
    assert list((tmp_path / "workflow" / "preloads").glob("*/status.json"))


def test_restoration_validates_native_identity_before_writing_any_marker(tmp_path):
    owner = controller(tmp_path, Jobs())
    with pytest.raises(RuntimeError):
        owner.action("tester", "load", owner.status("tester")["phase_token"])
    owner._save(control=str(tmp_path / "expected"))
    owner.native_controls = SimpleNamespace(
        controller=SimpleNamespace(root=tmp_path / "other", session="run")
    )
    with pytest.raises(RuntimeError, match="differs"):
        owner.action("tester", "restored", owner.status("tester")["phase_token"])
    assert not list((tmp_path / "workflow").rglob("owner-restoration.json"))


def test_restoration_can_finish_after_one_marker_write_failed(tmp_path, monkeypatch):
    import json

    from openflight.camera import enclosure_startup as module

    owner = controller(tmp_path, Jobs())
    with pytest.raises(RuntimeError):
        owner.action("tester", "load", owner.status("tester")["phase_token"])
    native = tmp_path / "native" / "run"
    native.mkdir(parents=True)
    (native / "status.json").write_text(json.dumps({"phase_token": "native-token"}))
    owner._save(control=str(native))
    owner.native_controls = SimpleNamespace(
        controller=SimpleNamespace(
            root=native.parent, session=native.name, status=lambda: {"phase_token": "native-token"}
        )
    )
    original = module.write_json
    failed = []

    def write(path, value, **kwargs):
        if path.parent == native and path.name == "owner-restoration.json" and not failed:
            failed.append(True)
            raise OSError("synthetic marker failure")
        return original(path, value, **kwargs)

    monkeypatch.setattr(module, "write_json", write)
    token = owner.status("tester")["phase_token"]
    with pytest.raises(OSError):
        owner.action("tester", "restored", token)
    restored = owner.action("tester", "restored", token)
    assert restored["phase"] == "idle" and restored["can_load"]


def test_orphaned_health_request_after_restart_requires_explicit_recovery(tmp_path):
    owner = controller(tmp_path, Jobs())
    owner._save(
        phase="setup",
        pending=True,
        tester_id="tester",
        health_pending={"id": "orphan", "folder": str(tmp_path / "health")},
    )
    recovered = controller(tmp_path, Jobs()).status("tester")
    assert recovered["phase"] == "failed" and recovered["can_restore"]
    assert recovered["health_pending"] is None and recovered["unit_check_ok"] is False


def test_finishing_preflight_callback_is_not_mistaken_for_an_orphan(tmp_path):
    jobs = Jobs()
    jobs.status = lambda: {"state": "done", "action": "preflight"}
    jobs._thread = SimpleNamespace(is_alive=lambda: True)
    owner = controller(tmp_path, jobs)
    owner._save(phase="setup", pending=True, tester_id="tester", health_pending={"id": "finishing"})
    state = owner.status("tester")
    assert state["phase"] == "setup" and state["health_pending"]["id"] == "finishing"
