"""Actual sealed package/helper verification runs without opening hardware."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "1d50a1fd3eea426b2ddffd8cac10fd6fe61339dc82b9b8020873eb791433af28"


@pytest.fixture
def package():
    selected = os.environ.get("OPENFLIGHT_NORMAL_SLOT_PACKAGE")
    if not selected:
        pytest.skip("OPENFLIGHT_NORMAL_SLOT_PACKAGE not supplied")
    return Path(selected)


def verify(folder):
    code = """import json,sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/"scripts/hardware-test"))
from run_joint_clock import load_package
helper=load_package(Path(sys.argv[1]),shot_dumps=True)
manifest=helper.verify_package()
print(json.dumps({"build":manifest["source_fingerprint"],"scope":manifest["scope"],
"ram":manifest["ram_sha256"],"segments":manifest["mss_load_segments_match"],
"hardware_tested":manifest["hardware_tested"],"physical_timing_qualified":manifest["physical_timing_qualified"],
"rf_allowed":manifest["rf_allowed"],"capability":manifest.get("normal_slot_clock"),"helper":helper.__file__}))"""
    return subprocess.run(
        [sys.executable, "-B", "-c", code, str(folder)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )


def test_real_candidate_package_and_helpers_verify_without_device_open(package):
    run = verify(package)
    assert run.returncode == 0, run.stderr
    actual = json.loads(run.stdout)
    assert actual["build"] == "6dda1b254c810af80d522c63313e08a1e0d774ba61aa9d12d11fc704a91554f8"
    assert actual["scope"] == "ram-clock-idle-no-rf"
    assert actual["segments"] is None
    assert (
        actual["hardware_tested"]
        is actual["physical_timing_qualified"]
        is actual["rf_allowed"]
        is False
    )
    assert actual["capability"] == {
        "schema_version": 1,
        "magic": "OFS1",
        "command": "triggerLog slotClock",
    }
    assert Path(actual["helper"]).resolve() == (package / "run_idle.py").resolve()


@pytest.mark.parametrize("member", ["MANIFEST.json", "clock.ram.bin", "run_idle.py"])
def test_modified_candidate_manifest_or_member_refuses_before_helper_import(
    package, tmp_path, member
):
    copied = tmp_path / "package"
    shutil.copytree(package, copied)
    path = copied / member
    path.write_bytes(path.read_bytes() + b"changed")
    run = verify(copied)
    assert run.returncode != 0
    assert (
        "expected sealed" in run.stderr
        if member == "MANIFEST.json"
        else "package member differs" in run.stderr
    )


def test_candidate_member_bytes_and_unknown_segment_claim_remain_unchanged(package):
    import hashlib

    raw = (package / "MANIFEST.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == MANIFEST
    manifest = json.loads(raw)
    assert manifest["mss_load_segments_match"] is None
    assert (
        manifest["parent_manifest_sha256"]
        == "949d3ea23069f65a57971facced48c5c4de1d7bbdfac18bdd583165b53b944e2"
    )
    assert all(
        manifest[key] is False
        for key in (
            "rf_allowed",
            "flash_allowed",
            "standard_allowed",
            "hardware_tested",
            "physical_timing_qualified",
            "default_enabled",
        )
    )
    assert manifest["software_admission"]["qualification"] == "offline software review only"


def test_original_offline_candidate_remains_unadmitted():
    selected = os.environ.get("OPENFLIGHT_OFFLINE_SLOT_PACKAGE")
    if not selected:
        pytest.skip("OPENFLIGHT_OFFLINE_SLOT_PACKAGE not supplied")
    run = verify(Path(selected))
    assert run.returncode != 0 and "expected sealed" in run.stderr


@pytest.mark.parametrize(
    "selected,allowed",
    [("OPENFLIGHT_CLOCK_FREEZE_PACKAGE", False), ("OPENFLIGHT_NORMAL_SLOT_PACKAGE", True)],
)
def test_actual_package_capability_is_required_for_explicit_slot_clocks(selected, allowed):
    folder = os.environ.get(selected)
    if not folder:
        pytest.skip(f"{selected} not supplied")
    code = """import sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/"scripts/hardware-test"))
from run_joint_clock import load_package
from normal_slot_clock_capture import package_capability
folder=Path(sys.argv[1])
helper=load_package(folder,shot_dumps=True)
print(package_capability(folder,helper)["source_fingerprint"])"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", code, folder],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    if allowed:
        assert run.returncode == 0 and "6dda1b25" in run.stdout, run.stderr
    else:
        assert run.returncode != 0 and "lacks the exact" in run.stderr
