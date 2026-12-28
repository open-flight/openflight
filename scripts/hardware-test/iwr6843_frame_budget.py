#!/usr/bin/env python3
"""Time the IWR6843's detect work in a frame, with the ball detector off, on and following (#488).

For each mode the sensor is restarted (the board's timing starts over), the
self-trigger is armed, and the board runs for ``--seconds`` while you swing:
an empty bay is not enough, the club track and the fire rules only work when
something moves. Then ``triggerLog perf``, ``triggerLog timing`` and ``stats``
are read and the three modes are printed side by side:

- the stages' mean total against the frame interval, and each stage's mean/max;
- the two deadlines (service against the interval, the ring slot's margin);
- the frames the board dropped, found stale or missed;
- which core scored the bins.

The last line answers #428: whether frames are late or lost only with the
ball detector running. Usage (stop the kiosk first; it owns the port)::

    uv run python scripts/hardware-test/iwr6843_frame_budget.py
    uv run python scripts/hardware-test/iwr6843_frame_budget.py --seconds 90 --save frame-budget
    uv run python scripts/hardware-test/iwr6843_frame_budget.py \\
        --config config/iwr6843_l3dump_adaptive_64f2ms_53bin_a16_window_hann.cfg

Exit status 0 when all three modes reported their timing (a measurement, not
a pass or fail), 1 otherwise.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, "src")

from openflight.iwr6843.driver import IWR6843Radar  # noqa: E402
from openflight.iwr6843.frame_budget import MODES, format_table, measure, verdict  # noqa: E402
from openflight.iwr6843.monitor import SelfTriggerConfig  # noqa: E402

DEFAULT_CONFIG = "config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg"
# The self-trigger at the kiosk's tee, as iwr6843_dsp_probe.py arms it.
DEFAULT_TRIGGER_BIN = 41
DEFAULT_TRIGGER_SNR = 1.0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="the capture profile to time")
    parser.add_argument("--port", default=None, help="CLI serial port (default: auto-detect)")
    parser.add_argument("--seconds", type=float, default=60.0, help="each mode's run")
    parser.add_argument("--trigger-bin", type=int, default=DEFAULT_TRIGGER_BIN)
    parser.add_argument("--trigger-snr", type=float, default=DEFAULT_TRIGGER_SNR)
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=MODES,
        default=list(MODES),
        help="ball detector modes to run (default: all three)",
    )
    parser.add_argument(
        "--save", type=Path, default=None, help="folder for each mode's raw replies"
    )
    args = parser.parse_args()

    trigger = SelfTriggerConfig(tee_bin=args.trigger_bin, snr=args.trigger_snr)
    readings = []
    with IWR6843Radar(port=args.port) as radar:
        print(f"IWR6843 on {radar.port}, {args.config}")

        def start() -> None:
            radar.send_config(args.config)
            reply = radar.cmd(trigger.command, 2.0)
            if "Error" in reply or "Done" not in reply:
                raise RuntimeError(f"the self-trigger was refused: {reply.strip()}")

        try:
            for mode in args.modes:
                print(f"ball detector {mode}: {args.seconds:.0f} s, swing now")
                result, raw = measure(radar, mode, args.seconds, start)
                print(f"  fired on {result.fired} swings")
                if result.restarts:
                    print(f"  found stopped and restarted {result.restarts} times")
                readings.append(result)
                if args.save is not None:
                    args.save.mkdir(parents=True, exist_ok=True)
                    text = "".join(f"### {command}\n{reply}\n" for command, reply in raw.items())
                    (args.save / f"frame_budget_{mode}.txt").write_text(text, encoding="utf-8")
        finally:
            radar.stop_sensor()

    print()
    for line in format_table(readings):
        print(line)
    code, sentence = verdict(readings)
    print(f"\n{code}: {sentence}")
    return 1 if code == "incomplete" else 0


if __name__ == "__main__":
    sys.exit(main())
