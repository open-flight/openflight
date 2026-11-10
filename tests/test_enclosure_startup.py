"""Pristine preload continuity and fresh post-assembly setup, without hardware."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from openflight.camera.enclosure_startup import (
    inspect_preload,
    seal_preload,
    validate_kernel_continuity,
)
from tests.test_internal_sync_resume import (
    BUILD,
    MANIFEST,
    RUNTIME,
    STATS,
    prior as prior_fixture,
    probe,
    row,
)
from tests.test_setup_eligibility import STABLE, TESTER, policy

USB = {
    "device": "/dev/ttyUSB1",
    "vid": 0x10C4,
    "pid": 0xEA70,
    "serial_number": "unit-serial",
    "location": "1-1.3:1.0",
    "interface": "Enhanced",
}
KERNEL = b"[0.001] Linux boot\n[1.000] usb 1-1.3: attached ttyUSB1\n"
CONTEXT = {
    "host_boot": "host-boot",
    "source": {"head": "a" * 40, "files": {"producer.py": "b" * 64}},
    "manifest_sha256": MANIFEST,
    "capture_plan": "default",
    "usb_identity": USB,
}


@pytest.fixture
def prior(tmp_path):
    return prior_fixture.__wrapped__(tmp_path)


def test_actual_prior_contract_is_sealed_without_mutating_initial_journal(prior):
    original = (prior / "iwr-exchanges.json").read_bytes()
    path = seal_preload(prior, CONTEXT, KERNEL, KERNEL + b"[2.000] unrelated message\n")
    proof = inspect_preload(path, CONTEXT)
    assert proof["prior"]["runtime"] == "1234567890abcdef"
    assert proof["context"] == CONTEXT
    assert (prior / "iwr-exchanges.json").read_bytes() == original
    assert not list(prior.glob("attempt-*"))


@pytest.mark.parametrize(
    "field", ["host_boot", "source", "manifest_sha256", "capture_plan", "usb_identity"]
)
def test_preload_refuses_changed_owned_context(prior, field):
    path = seal_preload(prior, CONTEXT, KERNEL, KERNEL)
    changed = deepcopy(CONTEXT)
    changed[field] = "changed"
    with pytest.raises(ValueError):
        inspect_preload(path, changed)


@pytest.mark.parametrize(
    "artifact",
    [
        "status.json",
        "startup.bin",
        "commands.jsonl",
        "iwr-exchanges.json",
        "preload-kernel-after.bin",
    ],
)
def test_changed_or_replaced_preload_evidence_refuses(prior, artifact):
    path = seal_preload(prior, CONTEXT, KERNEL, KERNEL)
    with (prior / artifact).open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError):
        inspect_preload(path, CONTEXT)


@pytest.mark.parametrize(
    "after",
    [
        b"",
        b"[2.000] kernel history lost\n",
        KERNEL + b"[2.000] usb 1-1.3: USB disconnect, device number 4\n",
        KERNEL + b"[2.000] cp210x ttyUSB1: failed to set line control\n",
    ],
)
def test_missing_history_disconnect_or_close_fault_refuses(after):
    with pytest.raises(ValueError):
        validate_kernel_continuity(KERNEL, after, USB)


def test_unrelated_kernel_activity_does_not_claim_a_target_disconnect():
    validate_kernel_continuity(KERNEL, KERNEL + b"[2.000] usb 1-1.9: unrelated disconnect\n", USB)


def test_same_prefix_other_usb_device_is_not_the_retained_target():
    validate_kernel_continuity(
        KERNEL, KERNEL + b"[2.000] usb 1-1.30: USB disconnect ttyUSB10 unit-serial0\n", USB
    )


def test_full_kernel_read_uses_existing_passwordless_sudo_convention(monkeypatch):
    from openflight.camera import enclosure_startup as module

    observed = []

    def run(command, **_kwargs):
        observed.append(command)
        return SimpleNamespace(returncode=0, stderr=b"", stdout=KERNEL)

    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.read_kernel_history() == KERNEL
    assert observed[0][:3] == ["sudo", "-n", "dmesg"]


def test_reassembly_invalidates_cached_confirmation_even_at_identical_pose(tmp_path):
    setup = policy(tmp_path)
    config = setup.evaluate(TESTER, STABLE)["config_hash"]
    old = setup.confirm(TESTER, config, True, STABLE)["operator_confirmation"]
    assert setup.confirmation_valid(TESTER)
    setup.invalidate(TESTER, reason="post-assembly fresh setup required")
    assert not setup.confirmation_valid(TESTER)
    new = setup.confirm(TESTER, config, True, STABLE)["operator_confirmation"]
    assert old["confirmation_id"] != new["confirmation_id"]
    saved = json.loads((tmp_path / TESTER / "setup-confirmation.json").read_text())
    assert saved["confirmation_id"] == new["confirmation_id"]
    assert saved["reconfirmed_at"] is None


def health_input(prior, tmp_path):
    path = seal_preload(prior, CONTEXT, KERNEL, KERNEL)
    output = tmp_path / "health"
    output.mkdir()
    attachment = {
        "runtime": RUNTIME,
        "host_boot": CONTEXT["host_boot"],
        "read_only": True,
        "reused_clock_mapping": False,
        "context": {"build": BUILD, "boot": RUNTIME, "frame_seq": 0, "tick_hz": 200000000},
    }
    records = [
        row(
            "triggerLog clockProbe 00000000 00000002 00000000",
            probe(request="0000000000000002"),
            100,
        ),
        row("stats", STATS, 200),
        row("triggerLog result", b"result shot=0 ready=0\nDone\nDone\nl3dump:/>", 300),
        row(
            "triggerLog clockProbe 00000000 00000003 00000001",
            probe(request="0000000000000003", seq=1),
            400,
        ),
        row("stats", STATS, 500),
    ]
    (output / "attachment.json").write_text(json.dumps(attachment))
    (output / "iwr-exchanges.json").write_text(json.dumps(records))
    return output, path, attachment


def test_health_receipt_is_bound_without_changing_original_prior(prior, tmp_path):
    from openflight.camera.enclosure_startup import inspect_health, seal_health

    output, preload, attachment = health_input(prior, tmp_path)
    original = (prior / "preload.json").read_bytes()
    path = seal_health(
        output,
        preload,
        CONTEXT,
        KERNEL,
        KERNEL,
        attachment,
        {"uart_closed": True, "resources_released": True},
    )
    proof = inspect_health(path, preload, CONTEXT)
    assert proof["runtime"] == RUNTIME
    assert (prior / "preload.json").read_bytes() == original
    (output / "iwr-exchanges.json").write_text("[]")
    with pytest.raises(ValueError):
        inspect_health(path, preload, CONTEXT)


def test_health_failure_evidence_cannot_be_sealed(prior, tmp_path):
    from openflight.camera.enclosure_startup import seal_health

    output, preload, attachment = health_input(prior, tmp_path)
    (output / "failure.json").write_text('{"error":"close failed"}')
    with pytest.raises(ValueError):
        seal_health(
            output,
            preload,
            CONTEXT,
            KERNEL,
            KERNEL,
            attachment,
            {"uart_closed": True, "resources_released": True},
        )
    assert not (output / "health.json").exists()


def test_health_header_runtime_cannot_override_original_runtime(prior, tmp_path):
    from openflight.camera.enclosure_startup import inspect_health, seal_health

    output, preload, attachment = health_input(prior, tmp_path)
    path = seal_health(
        output,
        preload,
        CONTEXT,
        KERNEL,
        KERNEL,
        attachment,
        {"uart_closed": True, "resources_released": True},
    )
    changed = json.loads(path.read_text())
    changed["runtime"] = "foreign-runtime"
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError):
        inspect_health(path, preload, CONTEXT)


def test_health_probe_nonce_cannot_be_reused(prior, tmp_path):
    from openflight.camera.enclosure_startup import seal_health

    output, preload, attachment = health_input(prior, tmp_path)
    records = json.loads((output / "iwr-exchanges.json").read_text())
    records[3] = row(
        "triggerLog clockProbe 00000000 00000002 00000001",
        probe(request="0000000000000002", seq=1),
        400,
    )
    (output / "iwr-exchanges.json").write_text(json.dumps(records))
    with pytest.raises(ValueError):
        seal_health(
            output,
            preload,
            CONTEXT,
            KERNEL,
            KERNEL,
            attachment,
            {"uart_closed": True, "resources_released": True},
        )


@pytest.mark.parametrize("fault", [None, "old_marker", "wrong_build", "frozen_manifest"])
@pytest.mark.parametrize("package", ["NORMAL_SLOT_MANIFEST", "VALIDATION_MANIFEST"])
def test_new_exact_package_uses_shared_build_and_startup_identity(prior, fault, package):
    from openflight.camera import clock_package_identity
    from openflight.camera.clock_package_identity import (
        reviewed_package_identity,
    )
    from openflight.camera.sync_resume import inspect_prior

    package_manifest = getattr(clock_package_identity, package)
    identity = reviewed_package_identity(package_manifest)
    (prior / "startup.bin").write_bytes(
        b"OpenFlight "
        + (b"usb-result-freeze-fix" if fault == "old_marker" else identity.startup_marker)
        + b"\nl3dump:/>"
    )
    records = json.loads((prior / "iwr-exchanges.json").read_text())
    records[0] = row(
        records[0]["command"], probe(build=BUILD if fault == "wrong_build" else identity.build)
    )
    (prior / "iwr-exchanges.json").write_text(json.dumps(records))
    manifest = "949d3ea2" + "0" * 56 if fault == "frozen_manifest" else package_manifest
    if fault is None:
        assert (
            inspect_prior(prior, manifest_sha256=manifest, capture_plan="default")["build"]
            == identity.build
        )
    else:
        with pytest.raises(ValueError):
            inspect_prior(prior, manifest_sha256=manifest, capture_plan="default")
