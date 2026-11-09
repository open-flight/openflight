"""Real preload/health/claim/collector producers, with only hardware boundaries faked."""

import importlib
import itertools
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_enclosure_startup import CONTEXT, KERNEL
from tests.test_internal_sync_resume import BUILD, Port, collector_type as collector_fixture


@pytest.fixture
def collector_type(monkeypatch):
    return collector_fixture.__wrapped__(monkeypatch)


def test_one_load_then_health_and_native_attach_use_original_runtime(
    tmp_path, monkeypatch, collector_type
):
    from openflight.camera import enclosure_startup as evidence
    from openflight.camera.enclosure_handoff import inspect_bundle, reserve_handoff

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
