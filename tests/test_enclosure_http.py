"""The real tester exposes an explicit recoverable preload workflow, never a default load."""

from types import SimpleNamespace

from openflight.camera import enclosure_startup, tester_server
from tests.test_setup_eligibility import RIG, TESTER, StaticTilt


class Jobs(tester_server.TesterJobManager):
    def start(self, action, commands, log_path, on_finish=None):
        self.started = action, commands
        raise RuntimeError("synthetic process launch failure")


def test_real_job_manager_accepts_preload_action_without_hardware(tmp_path):
    import threading

    finished = threading.Event()
    process = SimpleNamespace(stdout=[], pid=42, wait=lambda: 0)
    jobs = tester_server.TesterJobManager(cwd=tmp_path, popen=lambda *_args, **_kwargs: process)
    jobs.start(
        "enclosure_preload",
        [["synthetic"]],
        tmp_path / "preload.log",
        on_finish=lambda *_args: finished.set(),
    )
    assert finished.wait(2)
    jobs._thread.join(2)
    assert jobs.status()["returncode"] == 0


def client(tmp_path, monkeypatch, manager=None):
    package = tmp_path / "package"
    package.mkdir(exist_ok=True)
    (package / "MANIFEST.json").write_text("{}")
    monkeypatch.setattr(
        enclosure_startup,
        "runtime_tools",
        lambda _root: SimpleNamespace(
            resource_ownership=lambda: {"resources_released": True},
            RESTORE_INSTRUCTIONS="Restore normal boot then reconnect IWR USB.",
        ),
    )
    return tester_server.create_app(
        sessions_root=tmp_path / "sessions",
        rig_geometry=RIG,
        tilt=StaticTilt(),
        manager=manager or Jobs(),
        internal_sync_clock_package=package,
    ).test_client()


def test_real_http_preload_failure_survives_restart_and_has_explicit_restore(tmp_path, monkeypatch):
    app = client(tmp_path, monkeypatch)
    state = app.get("/api/tester/enclosure-startup", query_string={"tester_id": TESTER})
    assert state.status_code == 200
    response = app.post(
        "/api/tester/enclosure-startup",
        json={
            "tester_id": TESTER,
            "action": "load",
            "phase_token": state.get_json()["phase_token"],
        },
    )
    assert response.status_code == 409
    app = client(tmp_path, monkeypatch)
    failed = app.get("/api/tester/enclosure-startup", query_string={"tester_id": TESTER}).get_json()
    assert failed["phase"] == "failed" and failed["pending"]
    assert failed["active"] is False and failed["can_restore"] is True
    restored = app.post(
        "/api/tester/enclosure-startup",
        json={"tester_id": TESTER, "action": "restored", "phase_token": failed["phase_token"]},
    )
    assert restored.status_code == 200
    assert restored.get_json()["can_load"] is True


def test_busy_refusal_happens_before_retained_health_reservation(tmp_path, monkeypatch):
    class Busy(Jobs):
        def status(self):
            return {"state": "running", "action": "gain"}

    app = client(tmp_path, monkeypatch, Busy())
    controller = app.application.extensions["enclosure_startup"]
    controller._save(phase="setup", pending=True, tester_id=TESTER)
    called = []

    def reserve(_tester, _command):
        called.append(True)
        controller.state["health_pending"] = {"id": "stuck"}

    monkeypatch.setattr(controller, "prepare_preflight", reserve)
    response = app.post(
        "/api/tester/run",
        json={
            "tester_id": TESTER,
            "arm_id": "arm1",
            "environment": "indoors",
            "action": "preflight",
        },
    )
    assert response.status_code == 409
    assert called == []
    assert controller.state.get("health_pending") is None


def test_other_tester_cannot_acknowledge_retained_workflow(tmp_path, monkeypatch):
    app = client(tmp_path, monkeypatch)
    state = app.get("/api/tester/enclosure-startup", query_string={"tester_id": TESTER}).get_json()
    app.post(
        "/api/tester/enclosure-startup",
        json={"tester_id": TESTER, "action": "load", "phase_token": state["phase_token"]},
    )
    failed = app.get("/api/tester/enclosure-startup", query_string={"tester_id": TESTER}).get_json()
    response = app.post(
        "/api/tester/enclosure-startup",
        json={"tester_id": "other", "action": "restored", "phase_token": failed["phase_token"]},
    )
    assert response.status_code == 409


def test_standalone_start_serializes_guard_through_spawn_against_preload(tmp_path, monkeypatch):
    import threading

    class Counting(Jobs):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def start(self, *args, **kwargs):
            self.calls += 1
            return super().start(*args, **kwargs)

    jobs = Counting()
    app = client(tmp_path, monkeypatch, jobs)
    owner = app.application.extensions["enclosure_startup"]
    token = owner.status(TESTER)["phase_token"]
    reached, release = threading.Event(), threading.Event()
    original = owner.require_no_rf

    def guard():
        original()
        reached.set()
        assert release.wait(2)

    monkeypatch.setattr(owner, "require_no_rf", guard)
    old = threading.Thread(
        target=lambda: app.application.test_client().post(
            "/api/tester/internal-sync/start", json={}
        )
    )
    new = threading.Thread(
        target=lambda: app.application.test_client().post(
            "/api/tester/enclosure-startup",
            json={"tester_id": TESTER, "action": "load", "phase_token": token},
        )
    )
    old.start()
    try:
        assert reached.wait(2)
        new.start()
        threading.Event().wait(0.05)
        assert new.is_alive(), "Preload passed the standalone guard before its spawn boundary"
    finally:
        release.set()
        old.join(2)
        if new.ident is not None:
            new.join(2)
    assert not old.is_alive() and not new.is_alive()
    assert jobs.calls == 1
