"""Verify a retained pristine runtime without loading, configuring or starting RF."""

import argparse
import subprocess
import time
from dataclasses import asdict
from pathlib import Path

from run_joint_clock import load_package, open_existing_serial
from tester_sync_session import resource_ownership

from openflight.camera import enclosure_startup as proof


def new_collector(*args, **kwargs):
    """Import only after the selected package has authenticated its helper modules."""
    from joint_shot_clock import ShotCollector  # pylint: disable=import-outside-toplevel

    return ShotCollector(*args, **kwargs)


def run(preload_receipt, package, output, source_root, capture_plan):
    """Produce separate health evidence; never mutate or consume the original preload."""
    output.mkdir(parents=True, exist_ok=False)
    try:
        if source_root.resolve() != Path(__file__).resolve().parents[2]:
            raise ValueError("Preflight source root differs from the running worker")
        helper = load_package(package, shot_dumps=True)
        helper.require_unowned()
        if resource_ownership().get("resources_released") is not True:
            raise ValueError("Preflight requires released resources")
        port = helper.enhanced_port()
        with helper.IWR6843DeviceLock(port):
            context = proof.runtime_context(
                package, source_root, capture_plan, helper.boot_identity(), port
            )
            prior = proof.inspect_preload(preload_receipt, context)
            before = proof.read_kernel_history()
            (output / "probe-kernel-before.bin").write_bytes(before)
            proof.validate_kernel_continuity(
                proof.read_regular(preload_receipt.parent / "preload-kernel-after.bin"),
                before,
                context["usb_identity"],
            )
            with open_existing_serial(port) as handle:
                collector = new_collector(
                    handle,
                    build=helper.verify_package()["source_fingerprint"],
                    host_boot=context["host_boot"],
                    sleep=time.sleep,
                    capture_plan=capture_plan,
                )
                try:
                    attachment = collector.attach_zero_attempt_runtime(prior["prior"]["runtime"])
                    attachment.update(
                        runtime=collector.context.boot,
                        context=asdict(collector.context),
                        host_boot=collector.host_boot,
                        connection=collector.connection,
                    )
                    proof.write_json(output / "attachment.json", attachment, exclusive=True)
                finally:
                    proof.write_json(output / "iwr-exchanges.json", collector.rows, exclusive=True)
            if context != proof.runtime_context(
                package, source_root, capture_plan, helper.boot_identity(), port
            ):
                raise ValueError("Preflight source/host/package/USB context changed")
            if proof.inspect_preload(preload_receipt, context) != prior:
                raise ValueError("Preload evidence changed during preflight")
        release = {
            "uart_closed": handle.is_open is False,
            "resources_released": resource_ownership().get("resources_released") is True,
        }
        if not all(release.values()):
            raise ValueError("UART or resources release is uncertain")
        after = proof.read_kernel_history()
        (output / "probe-kernel-after.bin").write_bytes(after)
        return proof.seal_health(
            output, preload_receipt, context, before, after, attachment, release
        )
    except BaseException as error:
        try:
            if not (output / "probe-kernel-after.bin").exists():
                (output / "probe-kernel-after.bin").write_bytes(proof.read_kernel_history())
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as kernel_error:
            proof.write_json(output / "kernel-error.json", {"error": repr(kernel_error)})
        proof.write_json(output / "failure.json", {"error": repr(error), "eligible": False})
        raise


def main():
    """Run only the explicit retained-runtime health check requested by the host."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preload-receipt", type=Path, required=True)
    parser.add_argument("--clock-package", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--capture-plan", required=True)
    args = parser.parse_args()
    run(args.preload_receipt, args.clock_package, args.output, args.source_root, args.capture_plan)


if __name__ == "__main__":
    main()
