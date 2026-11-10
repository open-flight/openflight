"""Software admission preserves sealed candidate payloads and fails closed."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import run_joint_clock
from test_normal_package_admission import verify

from openflight.camera.clock_package_identity import VALIDATION_MANIFEST


@pytest.fixture
def package():
    selected = os.environ.get("OPENFLIGHT_VALIDATION_PACKAGE")
    if not selected:
        pytest.skip("OPENFLIGHT_VALIDATION_PACKAGE not supplied")
    return Path(selected)


def test_validation_helpers_verify_without_opening_device(package):
    run = verify(package)
    assert run.returncode == 0, run.stderr
    actual = json.loads(run.stdout)
    assert actual["build"] == "00d0fb0e7f01c249f1977959aecc392fb111f22c4711c61774f982b75e7f0344"
    assert actual["ram"] == "87ae0803858963f0f6b1c9b1786a621e43e19d529a339e317c6dfbf390d9c8da"
    assert actual["scope"] == "ram-clock-idle-no-rf"
    assert actual["segments"] is None
    assert (
        actual["hardware_tested"]
        is actual["physical_timing_qualified"]
        is actual["rf_allowed"]
        is False
    )


def test_explicit_slot_clock_capability(package):
    code = """import sys
from pathlib import Path
from run_joint_clock import load_package
from normal_slot_clock_capture import package_capability
folder=Path(sys.argv[1])
helper=load_package(folder,shot_dumps=True)
print(package_capability(folder,helper)["manifest_sha256"])"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", code, str(package)],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == VALIDATION_MANIFEST


def test_payloads_are_identical_to_unadmitted_original(package):
    original = os.environ.get("OPENFLIGHT_VALIDATION_CANDIDATE")
    if not original:
        pytest.skip("OPENFLIGHT_VALIDATION_CANDIDATE not supplied")
    original = Path(original)
    manifest_bytes = (package / "MANIFEST.json").read_bytes()
    assert hashlib.sha256(manifest_bytes).hexdigest() == VALIDATION_MANIFEST
    manifest = json.loads(manifest_bytes)
    assert (
        hashlib.sha256((original / "MANIFEST.json").read_bytes()).hexdigest()
        == manifest["parent_manifest_sha256"]
    )
    assert len(manifest["files"]) == 40
    assert all(
        (package / name).read_bytes() == (original / name).read_bytes()
        for name in manifest["files"]
    )
    assert all(
        manifest[key] is False
        for key in (
            "rf_allowed",
            "flash_allowed",
            "standard_allowed",
            "default_enabled",
            "hardware_used",
            "hardware_tested",
            "firmware_loaded",
            "physical_timing_qualified",
        )
    )
    assert isinstance(manifest["software_admission"], dict)
    run = verify(original)
    assert run.returncode != 0 and "expected sealed" in run.stderr


@pytest.mark.parametrize("member", ["MANIFEST.json", "clock.ram.bin", "run_idle.py"])
def test_tamper_refuses_before_import(package, tmp_path, monkeypatch, member):
    copied = tmp_path / "package"
    shutil.copytree(package, copied)
    path = copied / member
    path.write_bytes(path.read_bytes() + b"changed")

    def unexpected_import(_name):
        pytest.fail("Tampered package reached helper import")

    monkeypatch.setattr(run_joint_clock.importlib, "import_module", unexpected_import)
    with pytest.raises(ValueError, match="expected sealed|package member differs"):
        run_joint_clock.load_package(copied, shot_dumps=True)


def test_unknown_manifest_refuses_before_import(tmp_path, monkeypatch):
    (tmp_path / "MANIFEST.json").write_text("{}")

    def unexpected_import(_name):
        pytest.fail("Unknown manifest reached helper import")

    monkeypatch.setattr(run_joint_clock.importlib, "import_module", unexpected_import)
    with pytest.raises(ValueError, match="expected sealed"):
        run_joint_clock.load_package(tmp_path, shot_dumps=True)


def test_original_candidate_refuses_before_import(monkeypatch):
    original = os.environ.get("OPENFLIGHT_VALIDATION_CANDIDATE")
    if not original:
        pytest.skip("OPENFLIGHT_VALIDATION_CANDIDATE not supplied")

    def unexpected_import(_name):
        pytest.fail("Unadmitted candidate reached helper import")

    monkeypatch.setattr(run_joint_clock.importlib, "import_module", unexpected_import)
    with pytest.raises(ValueError, match="expected sealed"):
        run_joint_clock.load_package(Path(original), shot_dumps=True)
