"""Portable, single-use authority to attach the original never-RF runtime."""

import json
import re
import uuid
from pathlib import Path

from openflight.camera.enclosure_startup import (
    HEALTH_FILES,
    KERNEL_FILES,
    digest,
    inspect_health,
    inspect_preload,
    keep_bytes,
    read_regular,
    validate_kernel_continuity,
    write_json,
)
from openflight.camera.sync_resume import FILES

SCHEMA = "openflight.enclosure_handoff.v1"
SETUP_FILES = {"setup_confirmation", "guided_pointer", "guided_state", "tester_setup"}


def _member(root, name):
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Handoff member must remain inside its portable bundle")
    path = root / relative
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("Handoff member may not traverse symbolic links")
    path.resolve().relative_to(root.resolve())
    return path


def _copy(source, root, relative, inventory):
    destination = _member(root, relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    keep_bytes(destination, read_regular(source))
    inventory[relative] = digest(destination)


def reserve_handoff(preload_receipt, health_receipt, context, fresh_setup, control, run_id):
    """Reserve once after the controller has admitted fresh post-reassembly setup."""
    preload_receipt, health_receipt, control = map(Path, (preload_receipt, health_receipt, control))
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]+", run_id)
        or control.name != run_id
        or not control.is_dir()
        or control.is_symlink()
        or any(
            not fresh_setup.get(key)
            for key in (
                "tester_id",
                "reassembly_token",
                "confirmation_id",
                "config_hash",
                "guided_epoch_id",
                "guided_reference",
            )
        )
        or not isinstance(fresh_setup.get("files"), dict)
        or not SETUP_FILES <= fresh_setup["files"].keys()
    ):
        raise ValueError("Handoff requires an owned run and complete fresh setup")
    inspect_preload(preload_receipt, context)
    inspect_health(health_receipt, preload_receipt, context)
    # Exclusive original reservation is permanent even if later copying/launch fails.
    reservation = {"id": uuid.uuid4().hex, "run_id": run_id, "control": str(control.resolve())}
    write_json(preload_receipt.parent / "handoff-reservation.json", reservation, exclusive=True)
    root = control / "handoff-evidence"
    root.mkdir(exist_ok=False)
    inventory = {}
    prior_prefix = "preload/" + preload_receipt.parent.name
    for name in (*FILES, *KERNEL_FILES, "preload.json"):
        _copy(preload_receipt.parent / name, root, prior_prefix + "/" + name, inventory)
    for name in (*HEALTH_FILES, "health.json"):
        _copy(health_receipt.parent / name, root, "health/" + name, inventory)
    setup = {key: value for key, value in fresh_setup.items() if key != "files"}
    setup["files"] = {}
    for name, original in fresh_setup["files"].items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError("Invalid setup evidence name")
        relative = "setup/" + name
        _copy(Path(original), root, relative, inventory)
        setup["files"][name] = {
            "original": str(Path(original).resolve()),
            "portable": relative,
            "sha256": inventory[relative],
        }
    path = control / "handoff.json"
    write_json(
        path,
        {
            "schema": SCHEMA,
            "reservation": reservation,
            "context": context,
            "preload_original": str(preload_receipt.resolve()),
            "health_original": str(health_receipt.resolve()),
            "preload": prior_prefix + "/preload.json",
            "health": "health/health.json",
            "fresh_setup": setup,
            "files": inventory,
            "physical_timing_qualified": False,
        },
        exclusive=True,
    )
    inspect_bundle(path)
    write_json(
        preload_receipt.parent / "handoff-bound.json",
        {"reservation": reservation, "handoff_sha256": digest(path)},
        exclusive=True,
    )
    return path


def inspect_bundle(path):
    """Verify retained bytes after relocation without consulting the original unit."""
    path = Path(path)
    receipt = json.loads(read_regular(path))
    if receipt.get("schema") != SCHEMA or not isinstance(receipt.get("files"), dict):
        raise ValueError("Invalid enclosure handoff receipt")
    root = path.parent / "handoff-evidence"
    if not receipt["files"] or any(
        digest(_member(root, name)) != sha for name, sha in receipt["files"].items()
    ):
        raise ValueError("Portable handoff evidence changed")
    preload = _member(root, receipt["preload"])
    health = _member(root, receipt["health"])
    proof = inspect_preload(preload, receipt["context"])
    inspect_health(health, preload, receipt["context"])
    for item in receipt["fresh_setup"]["files"].values():
        if receipt["files"].get(item["portable"]) != item["sha256"]:
            raise ValueError("Portable setup evidence changed")
    return {**receipt, "preload": proof}


def consume_handoff(path, context, kernel, control):
    """Call under the IWR device lease, immediately before read-only UART attach."""
    path, control = Path(path), Path(control)
    receipt = inspect_bundle(path)
    reservation = receipt["reservation"]
    if (
        path.resolve() != (control / "handoff.json").resolve()
        or reservation["control"] != str(control.resolve())
        or reservation["run_id"] != control.name
        or receipt["context"] != context
    ):
        raise ValueError("Native run or current source/boot/package/USB/plan changed")
    preload = Path(receipt["preload_original"])
    health = Path(receipt["health_original"])
    if (
        digest(preload) != receipt["preload"]["sha256"]
        or digest(health) != receipt["files"][receipt["health"]]
    ):
        raise ValueError("Original preload or health receipt changed after reservation")
    if json.loads(read_regular(preload.parent / "handoff-reservation.json")) != reservation:
        raise ValueError("Original preload reservation changed")
    if json.loads(read_regular(preload.parent / "handoff-bound.json")) != {
        "reservation": reservation,
        "handoff_sha256": digest(path),
    }:
        raise ValueError("Handoff receipt changed after original reservation")
    live = inspect_preload(preload, context)
    inspect_health(health, preload, context)
    validate_kernel_continuity(
        read_regular(health.parent / "health-kernel-after.bin"), kernel, context["usb_identity"]
    )
    for item in receipt["fresh_setup"]["files"].values():
        if digest(Path(item["original"])) != item["sha256"]:
            raise ValueError("Fresh setup evidence changed before native attachment")
    consumed = {
        **reservation,
        "handoff_sha256": digest(path),
        "runtime": live["prior"]["runtime"],
        "rf_start_attempted": False,
    }
    write_json(preload.parent / "handoff-consumed.json", consumed, exclusive=True)
    write_json(control / "handoff-consumed.json", consumed, exclusive=True)
    keep_bytes(control / "handoff-kernel-before.bin", kernel)
    return live["prior"]
