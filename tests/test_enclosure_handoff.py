"""One-shot native attachment retains portable evidence and rechecks live inputs."""

import importlib
import json
import shutil
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest

from tests.test_enclosure_startup import CONTEXT, KERNEL, health_input
from tests.test_internal_sync_resume import (
    BUILD,
    Port,
    collector_type as collector_fixture,
    prior as prior_fixture,
)


@pytest.fixture
def collector_type(monkeypatch):
    return collector_fixture.__wrapped__(monkeypatch)


@pytest.fixture
def prepared(tmp_path):
    from openflight.camera.enclosure_startup import seal_health

    prior = prior_fixture.__wrapped__(tmp_path)
    output, preload, attachment = health_input(prior, tmp_path)
    health = seal_health(
        output,
        preload,
        CONTEXT,
        KERNEL,
        KERNEL,
        attachment,
        {"uart_closed": True, "resources_released": True},
    )
    setup = {
        "tester_id": "tester",
        "reassembly_token": "reassembled",
        "confirmation_id": "new-confirmation",
        "config_hash": "new-config",
        "guided_epoch_id": "fresh-epoch",
        "guided_reference": {"pose": "fresh"},
        "files": {},
    }
    for name in ("setup_confirmation", "guided_pointer", "guided_state", "tester_setup"):
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps({"identity": name}))
        setup["files"][name] = str(path)
    control = tmp_path / "run" / "native-sync" / "run-id"
    control.mkdir(parents=True)
    return preload, health, setup, control


def reserve(prepared):
    from openflight.camera.enclosure_handoff import reserve_handoff

    preload, health, setup, control = prepared
    return reserve_handoff(preload, health, CONTEXT, setup, control, "run-id")


def test_reservation_is_exclusive_even_for_another_run(prepared):
    from openflight.camera.enclosure_handoff import reserve_handoff

    path = reserve(prepared)
    assert path == prepared[3] / "handoff.json"
    other = prepared[3].parent / "other-run"
    other.mkdir()
    with pytest.raises((ValueError, FileExistsError)):
        reserve_handoff(*prepared[:2], CONTEXT, prepared[2], other, "other-run")


def test_live_claim_is_consumed_once_and_proof_survives_relocation(prepared, tmp_path):
    from openflight.camera.enclosure_handoff import consume_handoff, inspect_bundle

    path = reserve(prepared)
    proof = consume_handoff(path, CONTEXT, KERNEL, prepared[3])
    assert proof["runtime"] == "1234567890abcdef"
    with pytest.raises((ValueError, FileExistsError)):
        consume_handoff(path, CONTEXT, KERNEL, prepared[3])
    relocated = tmp_path / "exported"
    shutil.copytree(prepared[3], relocated)
    shutil.rmtree(prepared[0].parent)
    shutil.rmtree(prepared[1].parent)
    for name in prepared[2]["files"].values():
        from pathlib import Path

        Path(name).unlink()
    portable = inspect_bundle(relocated / "handoff.json")
    assert portable["preload"]["prior"]["runtime"] == proof["runtime"]
    assert portable["fresh_setup"]["guided_epoch_id"] == "fresh-epoch"


@pytest.mark.parametrize("change", ["source", "host_boot", "usb_identity", "capture_plan"])
def test_changed_live_context_refuses_before_consumption(prepared, change):
    from openflight.camera.enclosure_handoff import consume_handoff

    path = reserve(prepared)
    context = deepcopy(CONTEXT)
    context[change] = "changed"
    with pytest.raises(ValueError):
        consume_handoff(path, context, KERNEL, prepared[3])
    assert not (prepared[0].parent / "handoff-consumed.json").exists()


@pytest.mark.parametrize("change", ["setup", "kernel", "health", "control"])
def test_changed_setup_health_kernel_or_run_refuses(prepared, change, tmp_path):
    from openflight.camera.enclosure_handoff import consume_handoff

    path = reserve(prepared)
    kernel, control = KERNEL, prepared[3]
    if change == "setup":
        from pathlib import Path

        Path(prepared[2]["files"]["guided_pointer"]).write_text("changed epoch")
    elif change == "kernel":
        kernel += b"[4.0] usb 1-1.3: USB disconnect\n"
    elif change == "health":
        prepared[1].write_text("{}")
    else:
        control = tmp_path / "other-control"
    with pytest.raises(ValueError):
        consume_handoff(path, CONTEXT, kernel, control)
    assert not (prepared[0].parent / "handoff-consumed.json").exists()


def test_replaced_valid_original_receipt_is_not_the_reserved_receipt(prepared):
    from openflight.camera.enclosure_handoff import consume_handoff
    from openflight.camera.enclosure_startup import inspect_health

    path = reserve(prepared)
    # Independently valid, semantically identical JSON is still changed retained evidence.
    raw = json.loads(prepared[1].read_text())
    prepared[1].write_text(json.dumps(raw, separators=(",", ":")))
    inspect_health(prepared[1], prepared[0], CONTEXT)
    with pytest.raises(ValueError):
        consume_handoff(path, CONTEXT, KERNEL, prepared[3])
    assert not (prepared[0].parent / "handoff-consumed.json").exists()


def test_real_runtime_attaches_once_under_lease_without_loader_or_rf(
    prepared, collector_type, monkeypatch, tmp_path
):
    from openflight.camera import enclosure_startup

    path = reserve(prepared)
    package = tmp_path / "package"
    package.mkdir()
    (package / "MANIFEST.json").write_text("{}")
    tools = importlib.import_module("tester_sync_session")
    events, port = [], Port()

    @contextmanager
    def locked(_port):
        events.append("lock")
        yield
        events.append("unlock")

    @contextmanager
    def opened(_port):
        assert (prepared[0].parent / "handoff-consumed.json").exists()
        events.append("existing UART")
        yield port
        events.append("close UART")

    helper = SimpleNamespace(
        require_unowned=lambda: None,
        enhanced_port=lambda: "test-port",
        IWR6843DeviceLock=locked,
        verify_package=lambda: {"source_fingerprint": BUILD},
        boot_identity=lambda: "host-boot",
        kernel_errors=lambda: [],
    )
    monkeypatch.setattr(tools, "load_package", lambda *_args, **_kwargs: helper)
    monkeypatch.setattr(tools, "resource_ownership", lambda: {"resources_released": True})
    monkeypatch.setattr(tools, "open_existing_serial", opened)
    monkeypatch.setattr(enclosure_startup, "runtime_context", lambda *_args: CONTEXT)
    monkeypatch.setattr(enclosure_startup, "read_kernel_history", lambda: KERNEL)
    files = tools.SessionFiles(prepared[3])
    with tools.open_runtime(package, files, handoff=path) as collector:
        assert collector.fresh_runtime and collector.generation == 0
        assert collector.context.boot == "1234567890abcdef"
        events.append("attached")
    assert events == ["lock", "existing UART", "attached", "close UART", "unlock"]
    assert port.writes and all(
        command.startswith("triggerLog") or command == "stats" for command in port.writes
    )
    assert not (prepared[3] / "startup.bin").exists()
    assert (prepared[3] / "handoff-attachment.json").exists()
    with pytest.raises((ValueError, FileExistsError)):
        with tools.open_runtime(package, files, handoff=path):
            pytest.fail("one-shot handoff reopened")
    assert events.count("existing UART") == 1


@pytest.mark.parametrize("wrong", [None, "tester", "run", "config"])
def test_actual_kiosk_parser_binds_handoff_to_selected_run_setup(prepared, monkeypatch, wrong):
    from openflight import kiosk_extensions, tester_hooks
    from openflight.camera import native_fusion
    from tests.test_native_fusion import _kiosk_parser

    path = reserve(prepared)
    built = []
    monkeypatch.setattr(
        native_fusion,
        "NativeFusionExtension",
        lambda *_args, **kwargs: built.append(kwargs) or object(),
    )
    monkeypatch.setattr(kiosk_extensions, "register", lambda _extension: None)
    monkeypatch.setattr(tester_hooks, "free_play_config", {})
    for name in ("tester_setup_required", "tester_config_hash", "study_mode_enabled"):
        monkeypatch.setattr(tester_hooks, name, getattr(tester_hooks, name))
    argv = [
        "--tester-free-play",
        "--tester-setup-required",
        "--tester-config-hash",
        "wrong" if wrong == "config" else "new-config",
        "--tester-id",
        "wrong" if wrong == "tester" else "tester",
        "--tester-run-id",
        "wrong" if wrong == "run" else "run-id",
        "--tester-native-sync-package",
        str(prepared[3] / "package"),
        "--tester-native-sync-control",
        str(prepared[3]),
        "--tester-native-sync-handoff",
        str(path),
        "--tester-trigger-policy",
        "independent",
        "--trigger",
        "hardware",
        "--iwr6843",
        "--camera-capture",
    ]
    parser = _kiosk_parser()
    if wrong:
        with pytest.raises(SystemExit):
            tester_hooks._configure(parser.parse_args(argv), parser)
        assert not built
    else:
        tester_hooks._configure(parser.parse_args(argv), parser)
        assert built[0]["handoff"] == path.resolve()


@pytest.mark.parametrize("capable", [False, True])
def test_exact_package_capability_is_visible_in_native_status(tmp_path, monkeypatch, capable):
    from openflight.camera import enclosure_handoff, native_fusion
    from openflight.camera.clock_package_identity import NORMAL_SLOT_MANIFEST
    from tests.test_internal_sync_resume import MANIFEST

    monkeypatch.syspath_prepend(
        str(native_fusion.Path(__file__).resolve().parents[1] / "scripts/hardware-test")
    )
    import run_joint_clock

    monkeypatch.setattr(run_joint_clock, "load_package", lambda *_args, **_kwargs: None)
    control = tmp_path / "run"
    monkeypatch.setattr(
        enclosure_handoff,
        "inspect_bundle",
        lambda _path: {
            "context": {"manifest_sha256": NORMAL_SLOT_MANIFEST if capable else MANIFEST},
            "reservation": {"run_id": "run"},
            "preload_original": str(tmp_path / "preload" / "preload.json"),
        },
    )
    owner = native_fusion.NativeFusionExtension(tmp_path, control, handoff=control / "handoff.json")
    assert owner.files.state["normal_slot_clocks"] is capable
    assert owner.files.state["enclosure_handoff"]["normal_slot_clocks"] is capable


def test_consumed_child_restart_refuses_before_overwriting_status(prepared, monkeypatch):
    from openflight.camera.enclosure_handoff import consume_handoff
    from openflight.camera.native_fusion import NativeFusionExtension

    path = reserve(prepared)
    consume_handoff(path, CONTEXT, KERNEL, prepared[3])
    status = prepared[3] / "status.json"
    status.write_bytes(b"original terminal native status")
    import run_joint_clock

    monkeypatch.setattr(run_joint_clock, "load_package", lambda *_args, **_kwargs: None)
    with pytest.raises(ValueError, match="already consumed"):
        NativeFusionExtension(prepared[3], prepared[3], handoff=path)
    assert status.read_bytes() == b"original terminal native status"
