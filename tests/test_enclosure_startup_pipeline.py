"""Real preload/health/claim/collector producers, with only hardware boundaries faked."""

import importlib
import itertools
import json
import shutil
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_enclosure_startup import CONTEXT, KERNEL
from tests.test_internal_sync_resume import BUILD, Port, collector_type as collector_fixture


@pytest.fixture
def collector_type(monkeypatch):
    return collector_fixture.__wrapped__(monkeypatch)


@pytest.fixture
def hardware(tmp_path, monkeypatch, collector_type):
    from openflight.camera import enclosure_startup as evidence

    tools = importlib.import_module("tester_sync_session")
    health_worker = importlib.import_module("enclosure_preflight")
    package = tmp_path / "package"
    package.mkdir()
    (package / "MANIFEST.json").write_text("{}")
    events = []
    # The instantaneous fake UART needs a deterministic clock boundary; Windows'
    # coarse monotonic clock can otherwise stamp consecutive exchanges identically.
    ticks = itertools.count(1000)
    original_collector_init = collector_type.__init__

    def collector_init(collector, *args, **kwargs):
        kwargs["now"] = lambda: next(ticks)
        original_collector_init(collector, *args, **kwargs)

    monkeypatch.setattr(collector_type, "__init__", collector_init)

    class Device(Port):
        is_open = False
        seeded = False

        def write(self, raw):
            if raw.startswith(b"triggerLog clockProbe") and not self.seeded:
                fields = raw.decode().split()
                self.runtime = fields[2] + fields[3]
                self.seeded = True
            return super().write(raw)

    device = Device()

    @contextmanager
    def locked(_port):
        assert not device.is_open
        events.append("lock")
        yield
        assert not device.is_open
        events.append("unlock")

    @contextmanager
    def opened(_port):
        assert not device.is_open
        device.is_open = True
        events.append("open")
        try:
            yield device
        finally:
            device.is_open = False
            events.append("close")

    class Loader:
        def __init__(self, handle):
            assert handle is device

        def load_ram(self, raw):
            assert raw == b"fixture RAM"
            events.append("load RAM")

    helper = SimpleNamespace(
        require_unowned=lambda: None,
        enhanced_port=lambda: "fake-enhanced-UART",
        IWR6843DeviceLock=locked,
        open_serial=opened,
        RamOnlyLoader=Loader,
        startup=lambda _port: b"OpenFlight usb-result-freeze-fix\nl3dump:/>",
        verify_package=lambda: {"source_fingerprint": BUILD},
        boot_identity=lambda: CONTEXT["host_boot"],
        kernel_errors=lambda: [],
    )
    (package / "clock.ram.bin").write_bytes(b"fixture RAM")
    monkeypatch.setattr(tools, "load_package", lambda *_args, **_kwargs: helper)
    monkeypatch.setattr(health_worker, "load_package", lambda *_args, **_kwargs: helper)
    monkeypatch.setattr(tools, "resource_ownership", lambda: {"resources_released": True})
    monkeypatch.setattr(health_worker, "resource_ownership", lambda: {"resources_released": True})
    monkeypatch.setattr(tools, "open_existing_serial", opened)
    monkeypatch.setattr(health_worker, "open_existing_serial", opened)
    monkeypatch.setattr(evidence, "runtime_context", lambda *_args: CONTEXT)
    monkeypatch.setattr(evidence, "read_kernel_history", lambda: KERNEL)
    return SimpleNamespace(
        tools=tools,
        health_worker=health_worker,
        package=package,
        events=events,
        device=device,
        helper=helper,
    )


def test_one_load_then_health_and_native_attach_use_original_runtime(
    tmp_path, monkeypatch, hardware
):
    from openflight.camera.enclosure_handoff import inspect_bundle, reserve_handoff

    tools, health_worker, package = hardware.tools, hardware.health_worker, hardware.package
    events, device = hardware.events, hardware.device
    original_wait = tools.SessionFiles.wait

    def confirm(files, expected):
        assert expected in {"switches_set", "reset_pressed"}
        with (files.folder / "commands.jsonl").open("a") as stream:
            stream.write(
                json.dumps({"command": expected, "phase_token": files.state["phase_token"]}) + "\n"
            )
        return original_wait(files, expected)

    monkeypatch.setattr(tools.SessionFiles, "wait", confirm)
    preload = tools.run_preload(package, tmp_path / ("a" * 32))
    original_bytes = {p.name: p.read_bytes() for p in preload.parent.iterdir()}
    health = health_worker.run(
        preload, package, tmp_path / "health", Path(tools.__file__).resolve().parents[2], "default"
    )
    assert original_bytes == {p.name: p.read_bytes() for p in preload.parent.iterdir()}
    setup = {
        "tester_id": "tester",
        "reassembly_token": "post-assembly",
        "confirmation_id": "fresh",
        "config_hash": "config",
        "guided_epoch_id": "new-epoch",
        "guided_reference": {"pose": "current"},
        "files": {},
    }
    for key in ("setup_confirmation", "guided_pointer", "guided_state", "tester_setup"):
        path = tmp_path / (key + ".json")
        path.write_text(json.dumps({"post_assembly": True, "identity": key}))
        setup["files"][key] = str(path)
    control = tmp_path / "run" / "native-sync" / "run-id"
    control.mkdir(parents=True)
    handoff = reserve_handoff(preload, health, CONTEXT, setup, control, "run-id")
    with tools.open_runtime(package, tools.SessionFiles(control), handoff=handoff) as collector:
        assert collector.context.boot == device.runtime
        assert collector.fresh_runtime and collector.generation == 0
        assert collector.next_shot == 1
        assert collector.state["rf_start_attempted"] is False
    assert events.count("load RAM") == 1
    assert events.count("open") == events.count("close") == 3
    assert events.count("lock") == events.count("unlock") == 3
    assert all(command.startswith("triggerLog") or command == "stats" for command in device.writes)
    assert inspect_bundle(handoff)["preload"]["prior"]["runtime"] == device.runtime
    assert (control / "handoff-consumed.json").is_file()


def test_http_camera_first_setup_claims_once_and_retains_portable_proof(
    tmp_path, monkeypatch, hardware
):
    from openflight import session_bundle, unit_check
    from openflight.camera import enclosure_startup as evidence, tester_server as ts
    from openflight.camera.enclosure_handoff import inspect_bundle
    from openflight.camera.native_fusion import NativeFusionExtension
    from tests.test_setup_eligibility import RIG, STABLE, TESTER, StaticTilt, policy
    from tests.test_tester_tee_range_flow import FakeLive, camera_result, confirm_box, phase, post

    class Tilt(StaticTilt):
        stopped = False

        def start(self):
            self.stopped = False

        def stop(self):
            self.stopped = True

        def reading(self):
            return {"status": "off"} if self.stopped else {**STABLE, "camera_pitch_deg": 0.0}

    class Jobs(ts.TesterJobManager):
        def __init__(self):
            super().__init__()
            self.calls, self.errors = [], []
            self.launch_gate = None

        def start(self, action, commands, _log, on_finish=None, **_kwargs):
            assert self._state["state"] != "running"
            self.calls.append((action, commands))
            self._state.update(state="running", action=action)
            if action == "free_play":
                return
            self.launch_gate = threading.Event()
            gate = self.launch_gate

            def worker():
                code = 0
                try:
                    assert gate.wait(8), "test process was not scheduled"
                    command = list(commands[0])

                    def value(flag):
                        return command[command.index(flag) + 1]

                    if action == "enclosure_preload":
                        hardware.tools.run_preload(hardware.package, Path(value("--output")))
                    else:
                        assert action == "preflight"
                        code = unit_check.main(command[2:])
                except BaseException as error:
                    self.errors.append((repr(error), traceback.format_exc()))
                    code = 1
                self._state.update(state="complete", returncode=code)
                if on_finish:
                    on_finish(action, code)

            self._thread = threading.Thread(target=worker, daemon=True)
            self._thread.start()

    # Process/USB/kernel/sensor boundaries are fake; all admission and file writers are real.
    original_digest = evidence.digest
    monkeypatch.setattr(
        evidence,
        "digest",
        lambda path: CONTEXT["manifest_sha256"]
        if Path(path) == hardware.package / "MANIFEST.json"
        else original_digest(path),
    )
    monkeypatch.setattr(
        unit_check, "check_ops", lambda _port: unit_check._result("ops243", True, "fixture UART")
    )
    monkeypatch.setattr(
        unit_check, "check_camera", lambda: unit_check._result("camera", True, "fixture camera")
    )
    monkeypatch.setattr(unit_check, "check_iwr", lambda *_args: pytest.fail("legacy IWR CLI used"))

    def retained_worker(command):
        def value(flag):
            return command[command.index(flag) + 1]

        hardware.health_worker.run(
            Path(value("--preload-receipt")),
            hardware.package,
            Path(value("--output")),
            Path(value("--source-root")),
            value("--capture-plan"),
        )
        return 0, "retained health worker complete"

    monkeypatch.setattr(unit_check, "_run", retained_worker)
    import run_joint_clock

    monkeypatch.setattr(run_joint_clock, "load_package", lambda *_args, **_kwargs: hardware.helper)
    monkeypatch.setattr(
        ts,
        "estimate_patch_ball",
        lambda _frames, camera, **_kwargs: camera_result(
            1.2, camera.image_width_px, camera.image_height_px
        ),
    )
    jobs, tilt = Jobs(), Tilt()
    waiting = {name: threading.Event() for name in ("switches_set", "reset_pressed")}
    proceed = {name: threading.Event() for name in waiting}
    original_wait = hardware.tools.SessionFiles.wait

    def scheduled_wait(files, expected):
        waiting[expected].set()
        result = original_wait(files, expected)
        assert proceed[expected].wait(8), "test confirmation response did not complete"
        return result

    monkeypatch.setattr(hardware.tools.SessionFiles, "wait", scheduled_wait)
    sessions = tmp_path / "sessions"
    setup_policy = policy(sessions)
    initial_hash = setup_policy.evaluate(TESTER, {**STABLE, "camera_pitch_deg": 0.0})["config_hash"]
    old_confirmation = setup_policy.confirm(
        TESTER, initial_hash, True, {**STABLE, "camera_pitch_deg": 0.0}
    )["operator_confirmation"]["confirmation_id"]
    app = ts.create_app(
        sessions_root=sessions,
        rig_geometry=RIG,
        tilt=tilt,
        manager=jobs,
        live_view=FakeLive(),
        internal_sync_clock_package=hardware.package,
        require_iwr_preflight=True,
        require_tee_range_flow=True,
        lens_settings_path=tmp_path / "lens.json",
        setup_policy=setup_policy,
    )
    client = app.test_client()
    query = {"tester_id": TESTER}

    def startup():
        response = client.get("/api/tester/enclosure-startup", query_string=query)
        assert response.status_code == 200, response.json
        return response.json

    def until(predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            result = predicate()
            if result:
                return result
            assert not jobs.errors, jobs.errors
            time.sleep(0.05)
        pytest.fail("producer phase timeout: " + repr(startup()))

    def action(name):
        response = client.post(
            "/api/tester/enclosure-startup",
            json={**query, "action": name, "phase_token": startup()["phase_token"]},
        )
        assert response.status_code == 200, response.json
        return response.json

    # Same nominal pose had a previous physical confirmation; reassembly must invalidate it.
    old = client.get("/api/tester/setup-eligibility", query_string=query).json
    action("load")
    jobs.launch_gate.set()
    assert waiting["switches_set"].wait(8)
    assert startup()["phase"] == "switches"
    action("switches_set")
    proceed["switches_set"].set()
    assert waiting["reset_pressed"].wait(8)
    assert startup()["phase"] == "reset"
    action("reset_pressed")
    proceed["reset_pressed"].set()
    jobs._thread.join(8)
    assert not jobs._thread.is_alive() and not jobs.errors, jobs.errors
    assert startup()["phase"] == "reassemble"
    action("reassembled")
    assert startup()["phase"] == "setup"
    assert not setup_policy.confirmation_valid(TESTER)
    assert not client.get("/api/tester/setup-eligibility", query_string=query).json["eligible"]
    body = {**query, "arm_id": "arm5", "environment": "indoors"}
    checked = client.post(
        "/api/tester/run", json={**body, "action": "preflight", "operator_reset": False}
    )
    assert checked.status_code == 202, checked.json
    jobs.launch_gate.set()
    jobs._thread.join(8)
    assert not jobs._thread.is_alive()
    assert not jobs.errors
    eligibility = client.get("/api/tester/setup-eligibility", query_string=query).json
    confirmed = client.post(
        "/api/tester/setup-eligibility",
        json={
            **query,
            "action": "confirm",
            "config_hash": eligibility["config_hash"],
            "physical_rig_confirmed": True,
        },
    )
    assert confirmed.status_code == 200 and confirmed.json["eligible"], confirmed.json
    assert confirmed.json["config_hash"] == old["config_hash"]
    assert confirmed.json["operator_confirmation"]["confirmation_id"] != old_confirmation
    box = confirm_box(client, TESTER, "post-assembly-box")
    assert box.status_code == 200, box.json
    for arm_id in ("arm5", "arm6"):
        params = ts.TesterParameters(TESTER, arm_id, "indoors")
        ts.write_arm_state(
            sessions,
            params,
            gain=4.0,
            gain_exposure_us=params.arm.exposure_us,
            black_floor_dn=FakeLive.background,
        )
    for index, name in enumerate(("start", "start_camera_arm5", "evaluate_camera_arm5")):
        response = post(client, TESTER, name, f"post-assembly-{index}")
        assert response.status_code == 200, response.json
    saved_flow = phase(client, TESTER)
    assert saved_flow["phase"] == "experimental"
    assert "iwr_candidate" not in saved_flow["evidence"]
    until(lambda: startup()["phase"] == "ready")
    run = {
        **body,
        "arm_id": "arm6",
        "resolution": "arm6",
        "action": "free_play",
        "capture_mode": "native_internal",
    }
    launched = client.post("/api/tester/run", json=run)
    assert launched.status_code == 202, launched.json
    assert tilt.stopped and tilt.reading()["status"] == "off"
    command = list(jobs.calls[-1][1][0])
    control = Path(command[command.index("--tester-native-sync-control") + 1])
    handoff = Path(command[command.index("--tester-native-sync-handoff") + 1])
    run_root = control.parent.parent
    before_duplicate = {
        str(p.relative_to(run_root)): p.read_bytes() for p in run_root.rglob("*") if p.is_file()
    }
    assert client.post("/api/tester/run", json=run).status_code == 409
    assert before_duplicate == {
        str(p.relative_to(run_root)): p.read_bytes() for p in run_root.rglob("*") if p.is_file()
    }
    owner = NativeFusionExtension(
        hardware.package,
        control,
        handoff=handoff,
        policy=command[command.index("--tester-trigger-policy") + 1],
    )
    owner.open_collector()
    owner.stack.close()
    assert hardware.events.count("load RAM") == 1
    assert hardware.events.count("open") == hardware.events.count("close") == 3
    assert all(
        command.startswith("triggerLog") or command == "stats" for command in hardware.device.writes
    )
    # The run's copied proof is self-contained after losing the unit workflow/setup paths.
    bundled = session_bundle.build_bundle(sessions, TESTER, viewer=None, provenance={})
    manifest = session_bundle.validate_bundle(Path(bundled["path"]))
    relative_handoff = handoff.relative_to(sessions)
    assert relative_handoff.as_posix() in {entry["path"] for entry in manifest["entries"]}
    export = session_bundle.extract_bundle(Path(bundled["path"]), tmp_path / "relocated")
    shutil.rmtree(sessions)
    from openflight.camera import enclosure_handoff

    original_reader = evidence.read_regular

    def portable_only(path):
        assert Path(path).resolve().is_relative_to(export.resolve()), (
            "external unit/source evidence read"
        )
        return original_reader(path)

    monkeypatch.setattr(evidence, "read_regular", portable_only)
    monkeypatch.setattr(enclosure_handoff, "read_regular", portable_only)
    portable = inspect_bundle(export / relative_handoff)
    assert portable["preload"]["prior"]["runtime"] == hardware.device.runtime
    assert portable["fresh_setup"]["guided_epoch_id"] == saved_flow["epoch_id"]
