"""Pristine-runtime receipts for load, reassembly, fresh setup and one-shot attachment."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import uuid
from pathlib import Path

from openflight.camera import sync_resume

PRELOAD_SCHEMA = "openflight.enclosure_preload.v1"
KERNEL_FILES = ("preload-kernel-before.bin", "preload-kernel-after.bin")


def read_regular(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Required regular evidence file unavailable: {path.name}")
    return path.read_bytes()


def digest(path: Path) -> str:
    return hashlib.sha256(read_regular(path)).hexdigest()


def write_json(path: Path, value, *, exclusive=False):
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write("\n")
        if exclusive:
            os.link(temporary, path)
        else:
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def keep_bytes(path: Path, raw: bytes) -> None:
    if path.exists():
        if read_regular(path) != raw:
            raise ValueError("Refusing to overwrite retained evidence")
    else:
        with path.open("xb") as stream:
            stream.write(raw)


def validate_kernel_continuity(before: bytes, after: bytes, usb: dict) -> None:
    """Require the preserved full history and no new target USB/reset/driver event."""
    if (
        not isinstance(before, bytes)
        or not before
        or not before.endswith(b"\n")
        or not isinstance(after, bytes)
        or not after.endswith(b"\n")
        or not after.startswith(before)
    ):
        raise ValueError("Kernel history unavailable, truncated or changed")
    if not all(usb.get(key) for key in ("device", "serial_number", "location", "vid", "pid")):
        raise ValueError("Actual USB enumeration identity is incomplete")
    tokens = (
        Path(usb["device"]).name,
        usb["serial_number"],
        "usb " + usb["location"].split(":")[0],
    )
    for line in after[len(before) :].decode("utf-8", errors="strict").splitlines():
        if any(
            re.search(r"(?<![\w.-])" + re.escape(token) + r"(?![\w.-])", line) for token in tokens
        ) and re.search(
            r"disconnect|new .*USB|reset|cp210|failed|error|converter|device number", line, re.I
        ):
            raise ValueError("Target USB continuity or driver/close state changed")


def read_kernel_history() -> bytes:
    completed = subprocess.run(
        ["sudo", "-n", "dmesg", "--color=never", "--time-format=raw"],
        capture_output=True,
        timeout=5,
        check=False,
    )
    if (
        completed.returncode
        or completed.stderr
        or not re.search(rb"^\[\s*[0-9]+\.[0-9]+\]", completed.stdout, re.M)
    ):
        raise ValueError("Complete kernel history could not be collected")
    return completed.stdout


def enumerate_usb(port: str) -> dict:
    from serial.tools import list_ports  # pylint: disable=import-outside-toplevel

    matches = [
        item
        for item in list_ports.comports()
        if Path(item.device).resolve() == Path(port).resolve()
    ]
    if len(matches) != 1:
        raise ValueError("Selected IWR USB enumeration is unavailable or ambiguous")
    item = matches[0]
    result = {
        key: getattr(item, key, None)
        for key in ("device", "vid", "pid", "serial_number", "location", "interface")
    }
    validate_kernel_continuity(b"kernel\n", b"kernel\n", result)
    return result


def source_identity(root: Path) -> dict:
    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(root), *args], timeout=5, text=True
        ).strip()

    if git("status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("Preload requires an unchanged clean source checkout")
    paths = sorted(
        [*root.joinpath("src").rglob("*.py"), *root.joinpath("scripts/hardware-test").glob("*.py")]
    )
    return {
        "head": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "files": {str(path.relative_to(root)): digest(path) for path in paths},
    }


def runtime_context(
    package: Path, source: Path, capture_plan: str, host_boot: str, port: str
) -> dict:
    return {
        "host_boot": host_boot,
        "source": source_identity(source),
        "manifest_sha256": digest(package / "MANIFEST.json"),
        "capture_plan": capture_plan,
        "usb_identity": enumerate_usb(port),
    }


def seal_preload(folder: Path, context: dict, kernel_before: bytes, kernel_after: bytes) -> Path:
    for name, raw in zip(KERNEL_FILES, (kernel_before, kernel_after), strict=True):
        keep_bytes(folder / name, raw)
    validate_kernel_continuity(kernel_before, kernel_after, context["usb_identity"])
    prior = sync_resume.inspect_prior(
        folder, manifest_sha256=context["manifest_sha256"], capture_plan=context["capture_plan"]
    )
    receipt = {
        "schema": PRELOAD_SCHEMA,
        "context": context,
        "prior": prior,
        "files": {name: digest(folder / name) for name in (*sync_resume.FILES, *KERNEL_FILES)},
        "physical_timing_qualified": False,
    }
    path = folder / "preload.json"
    write_json(path, receipt, exclusive=True)
    return path


def inspect_preload(path: Path, context: dict) -> dict:
    raw = read_regular(path)
    receipt = json.loads(raw)
    if receipt.get("schema") != PRELOAD_SCHEMA or receipt.get("context") != context:
        raise ValueError("Preload source/host/package/plan/USB context changed")
    folder = path.parent
    names = (*sync_resume.FILES, *KERNEL_FILES)
    if receipt.get("files") != {name: digest(folder / name) for name in names}:
        raise ValueError("Original preload evidence changed")
    validate_kernel_continuity(
        read_regular(folder / KERNEL_FILES[0]),
        read_regular(folder / KERNEL_FILES[1]),
        context["usb_identity"],
    )
    prior = sync_resume.inspect_prior(
        folder, manifest_sha256=context["manifest_sha256"], capture_plan=context["capture_plan"]
    )
    if receipt.get("prior") != prior:
        raise ValueError("Preload no longer satisfies original zero-RF proof")
    return {**receipt, "sha256": hashlib.sha256(raw).hexdigest(), "path": str(path.resolve())}


HEALTH_FILES = (
    "iwr-exchanges.json",
    "attachment.json",
    "health-kernel-before.bin",
    "health-kernel-after.bin",
)


def _health_evidence(output, preload, context, attachment, release):
    if (output / "failure.json").exists() or any(
        release.get(key) is not True for key in ("uart_closed", "resources_released")
    ):
        raise ValueError("Failed or uncertain health attachment cannot authorize setup")
    runtime = preload["prior"]["runtime"]
    if (
        attachment.get("runtime") != runtime
        or attachment.get("host_boot") != context["host_boot"]
        or attachment.get("read_only") is not True
        or attachment.get("reused_clock_mapping") is not False
        or attachment.get("context", {}).get("build") != preload["prior"]["build"]
        or attachment.get("context", {}).get("boot") != runtime
        or attachment.get("context", {}).get("frame_seq") != 0
        or json.loads(read_regular(output / "attachment.json")) != attachment
    ):
        raise ValueError("Health attachment does not bind the original pristine runtime")
    rows = json.loads(read_regular(output / "iwr-exchanges.json"))
    if (
        not isinstance(rows, list)
        or len(rows) != 5
        or [rows[index].get("command") for index in (1, 2, 4)]
        != ["stats", "triggerLog result", "stats"]
    ):
        raise ValueError("Health journal is not the bounded read-only attachment")
    previous = -1
    nonces = set()
    for index, row in enumerate(rows):
        command = row.get("command", "")
        stamps = [
            row.get(key) for key in ("before_ns", "write_return_ns", "cli_ready_ns", "after_ns")
        ]
        if (
            row.get("error") is not None
            or any(type(value) is not int for value in stamps)
            or stamps != sorted(stamps)
            or stamps[0] <= previous
            or row.get("written_bytes") != len(command) + 1
        ):
            raise ValueError("Health UART exchange is partial or unordered")
        previous = stamps[-1]
        raw = base64.b64decode(row["received_b64"], validate=True).replace(b"\r\n", b"\n")
        if index in (0, 3):
            match = re.fullmatch(
                r"triggerLog clockProbe ([0-9a-f]{8}) ([0-9a-f]{8}) ([0-9a-f]{8})", command
            )
            if (
                not match
                or int(match[3], 16) != index // 3
                or match[1] + match[2] == runtime
                or not int(match[1] + match[2], 16)
            ):
                raise ValueError("Health identity request is not a fresh read-only probe")
            nonce, sequence = match[1] + match[2], index // 3
            if nonce in nonces:
                raise ValueError("Health probe nonce was reused")
            nonces.add(nonce)
            pattern = (
                rf"OFCLKPROBE1 build={preload['prior']['build']} request={nonce} boot={runtime} seq={sequence} tick_hz=200000000 counter_bits=32\n"
                rf"OFCLKSTAMP1 rx_tick=[0-9]+ tx_tick=[0-9]+ frame_seq=0 physical=unqualified\n"
                rf"OFCLKPROBEEND1 request={nonce} seq={sequence}\nDone\nl3dump:/>"
            )
            if not re.fullmatch(pattern, raw.decode("ascii")):
                raise ValueError("Health probe runtime/build or zero-RF counter changed")
        elif index in (1, 4):
            sync_resume.pristine_stats(raw)
        else:
            fields = sync_resume._fields(raw, "result ")
            if (
                fields.get("shot") != "0"
                or fields.get("ready") != "0"
                or raw.splitlines().count(b"Done") != 2
                or not raw.endswith(b"\nDone\nDone\nl3dump:/>")
                or b"Error" in raw
            ):
                raise ValueError("Health attachment has a held result or unknown UART framing")


def seal_health(
    output: Path,
    preload_path: Path,
    context: dict,
    kernel_before: bytes,
    kernel_after: bytes,
    attachment: dict,
    release: dict,
) -> Path:
    for name, raw in zip(HEALTH_FILES[2:], (kernel_before, kernel_after), strict=True):
        keep_bytes(output / name, raw)
    preload = inspect_preload(preload_path, context)
    validate_kernel_continuity(
        read_regular(preload_path.parent / KERNEL_FILES[1]), kernel_before, context["usb_identity"]
    )
    validate_kernel_continuity(kernel_before, kernel_after, context["usb_identity"])
    _health_evidence(output, preload, context, attachment, release)
    path = output / "health.json"
    write_json(
        path,
        {
            "schema": "openflight.enclosure_health.v1",
            "context": context,
            "preload_sha256": preload["sha256"],
            "runtime": preload["prior"]["runtime"],
            "release": release,
            "files": {name: digest(output / name) for name in HEALTH_FILES},
            "physical_timing_qualified": False,
        },
        exclusive=True,
    )
    return path


def inspect_health(path: Path, preload_path: Path, context: dict) -> dict:
    raw = read_regular(path)
    receipt = json.loads(raw)
    preload = inspect_preload(preload_path, context)
    output = path.parent
    if (
        receipt.get("schema") != "openflight.enclosure_health.v1"
        or receipt.get("context") != context
        or receipt.get("preload_sha256") != preload["sha256"]
        or receipt.get("runtime") != preload["prior"]["runtime"]
        or receipt.get("files") != {name: digest(output / name) for name in HEALTH_FILES}
    ):
        raise ValueError("Health receipt or original evidence changed")
    validate_kernel_continuity(
        read_regular(preload_path.parent / KERNEL_FILES[1]),
        read_regular(output / HEALTH_FILES[2]),
        context["usb_identity"],
    )
    validate_kernel_continuity(
        read_regular(output / HEALTH_FILES[2]),
        read_regular(output / HEALTH_FILES[3]),
        context["usb_identity"],
    )
    _health_evidence(
        output,
        preload,
        context,
        json.loads(read_regular(output / "attachment.json")),
        receipt["release"],
    )
    return {**receipt, "sha256": hashlib.sha256(raw).hexdigest(), "path": str(path.resolve())}
