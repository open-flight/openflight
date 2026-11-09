"""Retained-runtime health worker ownership and failure evidence."""

import importlib
import itertools
import json
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def worker(tmp_path, monkeypatch):
    module = importlib.import_module("enclosure_preflight")
    factory = module.new_collector
    proof_callbacks = {
        name: getattr(module.proof, name)
        for name in ("inspect_preload", "seal_health", "validate_kernel_continuity")
    }
    events = []
    context = {"usb_identity": {"serial_number": "unit"}, "host_boot": "host"}
    receipt = tmp_path / "preload.json"
    receipt.write_text("original")
    (tmp_path / "preload-kernel-after.bin").write_bytes(b"kernel\n")
    port = SimpleNamespace(is_open=True)

    @contextmanager
    def lock(_name):
        events.append("lock")
        try:
            yield
        finally:
            events.append("unlock")

    @contextmanager
    def serial(_name):
        events.append("open")
        try:
            yield port
        finally:
            port.is_open = False
            events.append("close")

    helper = SimpleNamespace(
        require_unowned=lambda: events.append("unowned"),
        enhanced_port=lambda: "/dev/ttyUSB0",
        boot_identity=lambda: "host",
        verify_package=lambda: {"source_fingerprint": "build"},
        IWR6843DeviceLock=lock,
    )

    @dataclass
    class Context:
        boot: str = "runtime"

    class Collector:
        def __init__(self, _port, **_kwargs):
            assert port.is_open
            self.rows = [{"command": "read-only"}]
            self.context = Context()
            self.host_boot = "host"
            self.connection = "connection"

        def attach_zero_attempt_runtime(self, runtime):
            events.append("attach")
            assert runtime == "runtime"
            return {"read_only": True, "reused_clock_mapping": False}

    def inspect(_path, _context):
        events.append("inspect")
        return {"prior": {"runtime": "runtime"}, "sha256": "receipt"}

    def seal(output, _receipt, _context, _before, _after, attachment, release):
        events.append("seal")
        assert not port.is_open
        assert release == {"uart_closed": True, "resources_released": True}
        assert attachment["runtime"] == "runtime"
        assert (output / "iwr-exchanges.json").is_file()
        assert (output / "attachment.json").is_file()
        path = output / "health.json"
        path.write_text(json.dumps({"eligible": True}))
        return path

    monkeypatch.setattr(module, "load_package", lambda *_a, **_kw: helper)
    monkeypatch.setattr(module, "open_existing_serial", serial)
    monkeypatch.setattr(module, "new_collector", Collector)
    monkeypatch.setattr(module, "resource_ownership", lambda: {"resources_released": True})
    monkeypatch.setattr(module.proof, "runtime_context", lambda *_a: context)
    monkeypatch.setattr(module.proof, "inspect_preload", inspect)
    monkeypatch.setattr(module.proof, "read_kernel_history", lambda: b"kernel\n")
    monkeypatch.setattr(module.proof, "validate_kernel_continuity", lambda *_a: None)
    monkeypatch.setattr(module.proof, "seal_health", seal, raising=False)
    return SimpleNamespace(
        module=module,
        events=events,
        receipt=receipt,
        port=port,
        helper=helper,
        output=tmp_path / "health",
        context=context,
        tmp_path=tmp_path,
        factory=factory,
        proof_callbacks=proof_callbacks,
    )


def run(worker):
    return worker.module.run(
        worker.receipt,
        worker.tmp_path,
        worker.output,
        Path(worker.module.__file__).resolve().parents[2],
        "default",
    )


def test_health_rechecks_under_exclusive_lease_and_seals_after_close(worker):
    assert run(worker).name == "health.json"
    events = worker.events
    assert events.index("lock") < events.index("inspect") < events.index("open")
    assert events.index("attach") < events.index("close") < events.index("seal")
    assert events.index("unlock") < events.index("seal")
    assert worker.receipt.read_text() == "original"


def test_changed_receipt_refuses_before_uart_open(worker, monkeypatch):
    def reject(*_args):
        raise ValueError("changed receipt")

    monkeypatch.setattr(worker.module.proof, "inspect_preload", reject)
    with pytest.raises(ValueError, match="changed receipt"):
        run(worker)
    assert "open" not in worker.events and "seal" not in worker.events


def test_live_attachment_failure_closes_and_retains_probe_journal(worker, monkeypatch):
    def reject(self, _runtime):
        self.rows.append({"error": "reset"})
        raise ValueError("reset runtime")

    monkeypatch.setattr(worker.module.new_collector, "attach_zero_attempt_runtime", reject)
    with pytest.raises(ValueError, match="reset runtime"):
        run(worker)
    assert not worker.port.is_open and "seal" not in worker.events
    assert json.loads((worker.output / "iwr-exchanges.json").read_text())[-1]["error"] == "reset"


def test_uncertain_resource_release_never_seals_health(worker, monkeypatch):
    monkeypatch.setattr(worker.module, "resource_ownership", lambda: {"resources_released": False})
    with pytest.raises(ValueError, match="resources"):
        run(worker)
    assert "seal" not in worker.events


def test_close_failure_never_seals_health(worker, monkeypatch):
    @contextmanager
    def broken_close(_name):
        yield worker.port
        raise OSError("close uncertain")

    monkeypatch.setattr(worker.module, "open_existing_serial", broken_close)
    with pytest.raises(OSError, match="close uncertain"):
        run(worker)
    assert "seal" not in worker.events


def test_device_lock_release_failure_never_writes_eligible_health(worker, monkeypatch):
    @contextmanager
    def broken_lock(_name):
        yield
        raise OSError("lease release uncertain")

    monkeypatch.setattr(worker.helper, "IWR6843DeviceLock", broken_lock)
    with pytest.raises(OSError, match="lease release uncertain"):
        run(worker)
    assert not (worker.output / "health.json").exists()
    assert (worker.output / "failure.json").is_file()
    assert (worker.output / "iwr-exchanges.json").is_file()
    assert (worker.output / "probe-kernel-after.bin").is_file()


def test_reused_output_refuses_before_package_or_uart(worker):
    worker.output.mkdir()
    with pytest.raises(FileExistsError):
        run(worker)
    assert "open" not in worker.events


def test_lost_kernel_continuity_refuses_before_open_and_preserves_history(worker, monkeypatch):
    def reject(*_args):
        raise ValueError("kernel truncated")

    monkeypatch.setattr(worker.module.proof, "validate_kernel_continuity", reject)
    with pytest.raises(ValueError, match="kernel truncated"):
        run(worker)
    assert "open" not in worker.events and "seal" not in worker.events
    assert (worker.output / "probe-kernel-before.bin").read_bytes() == b"kernel\n"
    assert (worker.output / "probe-kernel-after.bin").read_bytes() == b"kernel\n"


def test_kernel_collection_timeout_does_not_mask_original_failure(worker, monkeypatch):
    def reject():
        raise subprocess.TimeoutExpired("dmesg", 5)

    monkeypatch.setattr(worker.module.proof, "read_kernel_history", reject)
    with pytest.raises(subprocess.TimeoutExpired):
        run(worker)
    assert (worker.output / "kernel-error.json").is_file()
    assert not (worker.output / "health.json").exists()


def test_context_change_after_probe_refuses_health(worker, monkeypatch):
    contexts = iter([worker.context, {**worker.context, "host_boot": "changed"}])
    monkeypatch.setattr(worker.module.proof, "runtime_context", lambda *_a: next(contexts))
    with pytest.raises(ValueError, match="context changed"):
        run(worker)
    assert not worker.port.is_open and "seal" not in worker.events


@pytest.mark.parametrize("unsafe", [None, "frames", "held"])
def test_real_collector_attachment_commands_never_configure_or_start_rf(
    worker, monkeypatch, unsafe
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from tests.test_internal_sync_resume import BUILD, RUNTIME, Port

    package = (
        Path(__file__).resolve().parents[3]
        / "research/native-fusion-continuation-2026-10-30/clock-freeze/package-001"
    )
    monkeypatch.syspath_prepend(str(package))
    port = Port(**({"frame": 1} if unsafe == "frames" else {"ready": 1} if unsafe else {}))
    port.is_open = True

    @contextmanager
    def serial(_name):
        try:
            yield port
        finally:
            port.is_open = False

    monkeypatch.setattr(worker.module, "open_existing_serial", serial)
    monkeypatch.setattr(worker.module, "new_collector", worker.factory)
    monkeypatch.setattr(worker.helper, "verify_package", lambda: {"source_fingerprint": BUILD})
    monkeypatch.setattr(
        worker.module.proof, "inspect_preload", lambda *_a: {"prior": {"runtime": RUNTIME}}
    )

    def seal(output, _receipt, _context, _before, _after, attachment, release):
        assert attachment["runtime"] == RUNTIME and attachment["read_only"] is True
        assert attachment["reused_clock_mapping"] is False
        assert release == {"uart_closed": True, "resources_released": True}
        path = output / "health.json"
        path.write_text("{}")
        return path

    monkeypatch.setattr(worker.module.proof, "seal_health", seal)
    if unsafe:
        with pytest.raises(ValueError):
            run(worker)
        assert not (worker.output / "health.json").exists()
        assert (worker.output / "failure.json").is_file()
    else:
        assert run(worker).is_file()
        assert ["clockProbe" in cmd for cmd in port.writes].count(True) == 2
    assert not port.is_open
    assert all(
        cmd == "stats" or cmd == "triggerLog result" or cmd.startswith("triggerLog clockProbe ")
        for cmd in port.writes
    )
    assert (worker.output / "iwr-exchanges.json").is_file()
    assert (worker.output / "probe-kernel-after.bin").is_file()


def test_actual_collector_and_health_sealer_keep_original_preload_immutable(worker, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from tests.test_internal_sync_resume import BUILD, MANIFEST, Port, prior as prior_fixture

    package = (
        Path(__file__).resolve().parents[3]
        / "research/native-fusion-continuation-2026-10-30/clock-freeze/package-001"
    )
    monkeypatch.syspath_prepend(str(package))
    for name, callback in worker.proof_callbacks.items():
        monkeypatch.setattr(worker.module.proof, name, callback)
    context = {
        "host_boot": "host",
        "source": {"head": "a" * 40},
        "manifest_sha256": MANIFEST,
        "capture_plan": "default",
        "usb_identity": {
            "device": "/dev/ttyUSB1",
            "vid": 0x10C4,
            "pid": 0xEA70,
            "serial_number": "unit",
            "location": "1-1.3:1.0",
        },
    }
    kernel = b"[0.001] Linux boot\n"
    prior = prior_fixture.__wrapped__(worker.tmp_path)
    worker.receipt = worker.module.proof.seal_preload(prior, context, kernel, kernel)
    originals = {path.name: path.read_bytes() for path in prior.iterdir()}
    monkeypatch.setattr(worker.module.proof, "runtime_context", lambda *_a: context)
    monkeypatch.setattr(worker.module.proof, "read_kernel_history", lambda: kernel)
    monkeypatch.setattr(worker.helper, "verify_package", lambda: {"source_fingerprint": BUILD})
    ticks = itertools.count(1)

    def collector(*args, **kwargs):
        return worker.factory(*args, now=lambda: next(ticks), **kwargs)

    monkeypatch.setattr(worker.module, "new_collector", collector)
    port = Port()
    port.is_open = True

    @contextmanager
    def serial(_name):
        try:
            yield port
        finally:
            port.is_open = False

    monkeypatch.setattr(worker.module, "open_existing_serial", serial)
    health = run(worker)
    actual = worker.module.proof.inspect_health(health, worker.receipt, context)
    assert actual["runtime"] == "1234567890abcdef"
    assert actual["release"] == {"uart_closed": True, "resources_released": True}
    assert len(json.loads((worker.output / "iwr-exchanges.json").read_text())) == 5
    assert {path.name: path.read_bytes() for path in prior.iterdir()} == originals
    assert not list(prior.glob("attempt-*")) and not (prior / "resume.json").exists()
