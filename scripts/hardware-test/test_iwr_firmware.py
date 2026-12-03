#!/usr/bin/env python3
"""Exercise every CLI command of the IWR6843 L3-dump firmware on a connected board.

Stop the kiosk first; this owns the TI UART. Each check prints PASS, FAIL or
SKIP and the script exits 1 if any check fails. SKIP never fails the run.

Sections (see --list): lifecycle, profiles, readback, trigger, ball-detect,
trigger-swing, solve. ball-detect needs --ball (or --swing) and prompts you
to clear the tee and then place a ball; trigger-swing needs --swing and
prompts you to swing; the others run hands-off.

    uv run python scripts/hardware-test/test_iwr_firmware.py
    uv run python scripts/hardware-test/test_iwr_firmware.py --only trigger
    uv run python scripts/hardware-test/test_iwr_firmware.py --swing --tee-m 1.575 --shots 2
    uv run python scripts/hardware-test/test_iwr_firmware.py --json /tmp/fw.json
"""

from __future__ import annotations

import argparse
import sys
import time

import serial

sys.path.insert(0, "src")

from openflight.iwr6843 import firmware_checks as fc  # noqa: E402
from openflight.iwr6843.calibration import (  # noqa: E402
    DEFAULT_TEE_RANGE_M,
    resolve_array_depth_m,
    resolve_calibration_path,
)
from openflight.iwr6843.driver import IWR6843Radar  # noqa: E402
from openflight.iwr6843.monitor import DEFAULT_IWR6843_CONFIG, SELF_TRIGGER_DEFAULT_SNR  # noqa: E402

DEFAULT_CONFIG = DEFAULT_IWR6843_CONFIG


def port_name_error(port: str | None, platform: str) -> str | None:
    """Windows ``COMn`` names are not device paths on the Pi."""
    if not port or platform == "win32":
        return None
    suffix = port[3:]
    if port.upper().startswith("COM") and suffix.isdigit():
        return (
            f"{port} is a Windows port name. On this machine leave --port off, "
            "or pass a device path such as /dev/ttyUSB0."
        )
    return None


def build_parser() -> argparse.ArgumentParser:
    """Command-line flags."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 2)[1])
    parser.add_argument("--port", default=None, help="serial port (default: auto-detect)")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="profile for the default sections")
    parser.add_argument("--only", default=None, help="comma-separated section names to run")
    parser.add_argument("--list", action="store_true", help="print the catalogue and exit")
    parser.add_argument(
        "--swing", action="store_true", help="run the prompted ball-detect and swing checks"
    )
    parser.add_argument(
        "--ball",
        action="store_true",
        help="run the prompted ball-detect checks (empty tee vs ball on tee) without swinging",
    )
    parser.add_argument("--shots", type=int, default=2, help="swings to validate with --swing")
    parser.add_argument("--tee-m", type=float, default=DEFAULT_TEE_RANGE_M)
    parser.add_argument(
        "--array-depth-m",
        type=float,
        default=None,
        help="antenna array depth behind the enclosure front, as the kiosk's "
        "--iwr6843-array-depth-m (default: this board's calibration, else 0.027)",
    )
    parser.add_argument(
        "--snr",
        type=float,
        default=SELF_TRIGGER_DEFAULT_SNR,
        help="candidate threshold as a multiple of the firmware's running noise floor",
    )
    parser.add_argument(
        "--wait-s", type=float, default=60.0, help="deadline for prompted and polled steps"
    )
    parser.add_argument(
        "--swing-wait-s",
        type=float,
        default=10.0,
        help="seconds 'swing now' waits for Triggered before diagnosing the miss",
    )
    parser.add_argument("--json", default=None, help="write results to this JSON file")
    parser.add_argument("--fail-fast", action="store_true", help="stop at the first FAIL")
    return parser


def print_catalogue(sections: tuple[fc.Section, ...]) -> None:
    """``--list`` output: one line per section, indented check names."""
    for section in sections:
        needs = ""
        if any(c.needs_swing for c in section.checks):
            needs = ", needs --swing"
        elif any(c.needs_ball for c in section.checks):
            needs = ", needs --ball or --swing"
        print(f"{section.name} (sensor: {section.sensor}{needs})")
        for check in section.checks:
            print(f"  {check.name}")


def _prompt(text: str) -> None:
    input(f"\n>>> {text} ")


def main(argv: list[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    args = build_parser().parse_args(argv)
    if args.shots < 1:
        print(f"error: --shots must be at least 1, got {args.shots}", file=sys.stderr)
        return 2
    sections = fc.build_sections(fc.default_profiles(), args.shots)
    if args.list:
        print_catalogue(sections)
        return 0
    only = tuple(name.strip() for name in args.only.split(",")) if args.only else None
    try:
        selected = fc.select_sections(sections, only)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.swing and not any(s.name == "trigger-swing" for s in selected):
        print("error: --swing needs the trigger-swing section in --only", file=sys.stderr)
        return 2
    problem = port_name_error(args.port, sys.platform)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return 2
    try:
        # The kiosk's order: the flag, this board's calibration, then 27 mm.
        array_depth_m, _source = resolve_array_depth_m(
            args.array_depth_m, resolve_calibration_path(None)
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        radar = IWR6843Radar(args.port)
    except (RuntimeError, serial.SerialException) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    ctx = fc.Context(
        radar=radar,
        config=args.config,
        tee_m=args.tee_m,
        array_depth_m=array_depth_m,
        snr=args.snr,
        wait_s=args.wait_s,
        swing_wait_s=args.swing_wait_s,
        shots=args.shots,
        profiles=fc.default_profiles(),
        prompt=_prompt,
        sleep=time.sleep,
        clock=time.monotonic,
        out=print,
    )
    print(f"IWR6843 on {radar.port}, default profile {args.config}")
    # fc.run appends into this list, so an interrupt keeps every finished result.
    results: list[fc.CheckResult] = []
    interrupted = False
    try:
        try:
            fc.run(
                ctx,
                sections,
                only=only,
                swing=args.swing,
                ball=args.ball or args.swing,
                fail_fast=args.fail_fast,
                results=results,
            )
        except KeyboardInterrupt:
            print("\ninterrupted", file=sys.stderr)
            interrupted = True
        results.extend(fc.cleanup(ctx))
    finally:
        radar.close()
    if args.json:
        fc.write_json(results, args.json)
    if interrupted:
        return 130
    failed = sum(1 for r in results if r.status == fc.FAIL)
    print("ALL PASS" if failed == 0 else f"{failed} FAILURE(S) ABOVE")
    return fc.exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
