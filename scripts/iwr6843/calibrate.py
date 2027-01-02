#!/usr/bin/env python3
"""Run an OPS+IWR6843 calibration session from the terminal.

The shot trigger is the sound detector on ``--trigger-pin``, or with
``--self-trigger`` the IWR6843 firmware's club track, as the kiosk's
``--iwr6843-self-trigger``: the board freezes its ring and the Pi sends
``S!`` to the OPS over its UART, so no sound detector is needed.
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
from datetime import datetime
from pathlib import Path

from openflight.iwr6843 import Calibration
from openflight.iwr6843.board_calibration import BoardCalibration
from openflight.iwr6843.calibration import (
    ARRAY_DEPTH_M,
    MIN_TEE_RANGE_M,
    antenna_range_m,
    calibration_range_bias_m,
    resolve_array_depth_m,
    resolve_calibration_path,
    resolve_range_correction_m,
)
from openflight.iwr6843.calibration_session import (
    CalibrationSummary,
    JsonlWriter,
    build_record,
    clone_calibration,
    parse_club,
    tilt_consistency_sweep,
)
from openflight.iwr6843.monitor import (
    DEFAULT_IWR6843_CONFIG,
    SELF_TRIGGER_DEFAULT_SNR,
    SELF_TRIGGER_OPS_PRE_TRIGGER_SEGMENTS,
    IWR6843CaptureMonitor,
    SelfTriggerConfig,
    self_trigger_from_flags,
    tx_order_from_config,
)
from openflight.iwr6843.radio_regions import (
    DEFAULT_TX_BACKOFF_DB,
    TX_BACKOFF_DB_CHOICES,
    RadioRulesError,
    RadioSetup,
    country_argument,
    host_decision,
    radio_setup,
)
from openflight.iwr6843.runtime import IWR6843Runtime
from openflight.iwr6843.shot import process_dump
from openflight.rolling_buffer.monitor import (
    SOUND_PRE_TRIGGER_SEGMENTS,
    RollingBufferMonitor,
    ops_pre_trigger_segments,
)

LOGGER = logging.getLogger("openflight.iwr6843.calibrate")


def _default_outdir() -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return Path.home() / "openflight_sessions" / "iwr6843_calibration" / stamp


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run a production-shaped calibration session: OPS speed, triggered by "
            "the sound detector or (--self-trigger) the IWR6843 firmware, plus "
            "matched IWR6843 L3 capture and LCMF-v1 diagnostics."
        )
    )
    parser.add_argument("--shots", type=int, default=20, help="Accepted OPS shots to record")
    parser.add_argument("--ops-port", default=None, help="OPS243 serial port (auto if omitted)")
    parser.add_argument(
        "--ops-baud",
        type=int,
        default=None,
        help="OPS243 UART baud to negotiate, as the kiosk's --ops-baud (UART-wired OPS only)",
    )
    parser.add_argument("--iwr6843-port", default=None, help="IWR6843 CLI serial port")
    parser.add_argument(
        "--trigger-pin",
        type=int,
        default=17,
        help="BCM GPIO for the sound trigger (not used with --self-trigger)",
    )
    parser.add_argument(
        "--self-trigger",
        action="store_true",
        help="Trigger on the IWR6843 firmware's club track instead of the sound detector, "
        "as the kiosk's --iwr6843-self-trigger: the board freezes its ring and the Pi "
        "sends S! to the OPS. Disconnect the sound detector GATE from OPS HOST_INT",
    )
    parser.add_argument(
        "--self-trigger-bin",
        type=int,
        default=None,
        help="Global range-FFT bin the trigger watches (default: from --tee-m and "
        "--self-trigger-offset-m, as the kiosk). Requires --self-trigger",
    )
    parser.add_argument(
        "--self-trigger-offset-m",
        type=float,
        default=None,
        help="Move the default trigger bin this far downrange (default: 0, the tape "
        "bin), as the kiosk's --iwr6843-self-trigger-offset-m. Requires --self-trigger",
    )
    parser.add_argument(
        "--self-trigger-snr",
        type=float,
        default=None,
        help="Club target threshold over the firmware's noise floor, at least 1 (default: "
        f"{SELF_TRIGGER_DEFAULT_SNR:g}), as the kiosk's --iwr6843-self-trigger-snr. "
        "Requires --self-trigger",
    )
    parser.add_argument(
        "--cfg",
        default=DEFAULT_IWR6843_CONFIG,
        help="IWR6843 L3 dump cfg file",
    )
    parser.add_argument(
        "--cal",
        default=None,
        help="IWR6843 array calibration JSON (default: this board's, "
        "~/.config/openflight/iwr6843_calibration.json, when measured; else the reference)",
    )
    parser.add_argument("--outdir", type=Path, default=None, help="Directory for dumps/logs")
    parser.add_argument(
        "--tee-m",
        type=float,
        required=True,
        help="Distance from the enclosure front to the ball centre, as the kiosk's "
        "--iwr6843-tee-m (the array's depth, --array-depth-m, is added)",
    )
    parser.add_argument(
        "--net-m",
        type=float,
        default=None,
        help="Distance from the enclosure front to the net, as the kiosk's --iwr6843-net-m",
    )
    parser.add_argument(
        "--array-depth-m",
        type=float,
        default=None,
        help="Depth of the antenna array behind the enclosure front, added to --tee-m and "
        "--net-m, as the kiosk's --iwr6843-array-depth-m (default: the calibration's "
        f"array_depth_m, else {ARRAY_DEPTH_M:g}, the openflight-enclosure#12 radar front's "
        "CAD)",
    )
    parser.add_argument("--tilt-deg", type=float, default=None, help="Measured mount tilt")
    parser.add_argument("--radar-height-m", type=float, default=None, help="Antenna center height")
    parser.add_argument("--ball-height-m", type=float, default=0.040, help="Ball center height")
    parser.add_argument(
        "--tx-order",
        choices=("auto", "normal", "reversed"),
        default="auto",
        help="Physical TX order; auto validates from cfg chirp masks",
    )
    parser.add_argument(
        "--club",
        default="unknown",
        help="Club label used for OPS spin plausibility and LCMF speed floor",
    )
    parser.add_argument(
        "--sound-pre-trigger",
        type=int,
        default=None,
        help="OPS rolling-buffer pre-trigger segments (default: "
        f"{SOUND_PRE_TRIGGER_SEGMENTS} with the sound trigger, "
        f"{SELF_TRIGGER_OPS_PRE_TRIGGER_SEGMENTS} with --self-trigger, as the kiosk)",
    )
    parser.add_argument(
        "--capture-timeout-s",
        type=float,
        default=12.0,
        help="Seconds to wait for the matched TI dump after an OPS shot",
    )
    parser.add_argument(
        "--no-tilt-sweep",
        action="store_true",
        help="Skip radar-consistency tilt estimate for faster shot turnaround",
    )
    parser.add_argument("--tilt-sweep-half-width-deg", type=float, default=3.0)
    parser.add_argument("--tilt-sweep-step-deg", type=float, default=1.0)
    parser.add_argument(
        "--country",
        type=country_argument,
        default=None,
        metavar="CODE",
        help="Two-letter country whose radio rules the IWR6843 is set up for "
        "(default: the Raspberry Pi's Wi-Fi country), as on the kiosk",
    )
    parser.add_argument(
        "--tx-backoff-db",
        type=int,
        choices=TX_BACKOFF_DB_CHOICES,
        default=DEFAULT_TX_BACKOFF_DB,
        help=f"IWR6843 transmit power back-off in dB (default: {DEFAULT_TX_BACKOFF_DB})",
    )
    parser.add_argument("--debug", action="store_true", help="Verbose logs")
    return parser


def _radio(args) -> tuple[RadioSetup, dict]:
    """The radio settings for this session, and what the session file records of them.

    Raises ValueError where the kiosk would leave the IWR6843 off: a calibration
    session has nothing to record without it.
    """
    try:
        decision = host_decision(args.country)
    except RadioRulesError as exc:
        raise ValueError(f"radio rules: {exc}") from exc
    setup = radio_setup(decision, args.tx_backoff_db)
    return setup, {**decision.as_dict(), "tx_backoff_db": setup.backoff_db}


def _resolve_tx_order(config_path: str, requested: str) -> str:
    configured = tx_order_from_config(config_path)
    if requested == "auto":
        return configured
    if requested != configured:
        raise ValueError(
            f"--tx-order {requested} conflicts with {Path(config_path).name} ({configured})"
        )
    return requested


def _ranges_from_tape(
    args: argparse.Namespace, array_depth_m: float = ARRAY_DEPTH_M
) -> tuple[float, float | None]:
    """Tee and net range from the array, from tapes read off the enclosure front.

    The kiosk takes --iwr6843-tee-m and --iwr6843-net-m the same way, so the
    same numbers give the calibration, the capture windows and the ball-track
    clamp the kiosk's geometry. ``array_depth_m`` is the array's depth behind
    the front (resolve_array_depth_m: --array-depth-m, the calibration, 27 mm).
    """
    tee_range_m = antenna_range_m(args.tee_m, array_depth_m)
    net_range_m = None if args.net_m is None else antenna_range_m(args.net_m, array_depth_m)
    return tee_range_m, net_range_m


def _self_trigger_config(
    args: argparse.Namespace, array_depth_m: float = ARRAY_DEPTH_M
) -> SelfTriggerConfig | None:
    """The firmware trigger the kiosk would arm for the same flags, or None.

    Built by the same self_trigger_from_flags as the kiosk's, with the
    board's range bias and range correction from the same calibration, so
    both aim at the same tape bin. Raises ValueError for tuning flags without
    --self-trigger, so a partial command line cannot silently change which
    trigger drives the session.
    """
    # The kiosk's rule: a closer tee puts the watch region among the
    # golfer's hands and body.
    if args.self_trigger and not args.tee_m >= MIN_TEE_RANGE_M:
        raise ValueError(f"--tee-m must be at least {MIN_TEE_RANGE_M:g} m, got {args.tee_m}")
    cal_path = resolve_calibration_path(args.cal)
    return self_trigger_from_flags(
        enabled=args.self_trigger,
        tee_from_front_m=args.tee_m,
        config_path=args.cfg,
        bin_index=args.self_trigger_bin,
        offset_m=args.self_trigger_offset_m,
        snr=args.self_trigger_snr,
        flag="--self-trigger",
        array_depth_m=array_depth_m,
        range_bias_m=calibration_range_bias_m(cal_path),
        range_correction_m=resolve_range_correction_m(None, cal_path)[0],
    )


def _pre_trigger_segments(args: argparse.Namespace) -> int:
    """Explicit --sound-pre-trigger wins; otherwise the trigger source decides,
    with the kiosk's split (ops_pre_trigger_segments)."""
    return ops_pre_trigger_segments(args.sound_pre_trigger, self_trigger=args.self_trigger)


def _print_record(summary: CalibrationSummary) -> None:
    record = summary.shots[-1]
    if record.accepted:
        print(
            f"[{record.shot_number:02d}] OPS {record.ball_speed_mph:5.1f} mph | "
            f"TI LA {record.launch_angle_deg:5.2f} deg | "
            f"rms {record.track_rms_bins:.2f} | "
            f"start {record.track_start_range_m:.2f} m"
        )
    else:
        print(
            f"[{record.shot_number:02d}] OPS {record.ball_speed_mph:5.1f} mph | "
            f"TI withheld: {record.lcmf_status or record.iwr_capture_error or 'no measurement'}"
        )
    data = summary.to_dict()
    print(
        "     coverage "
        f"{data['accepted_shots']}/{data['shots']} "
        f"({100.0 * data['coverage']:.0f}%), "
        f"median LA {data['median_launch_angle_deg']}, "
        f"median start {data['median_track_start_range_m']} m, "
        f"tilt candidate {data['median_tilt_candidate_deg']} deg"
    )


def main() -> int:
    args = _build_parser().parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    if args.shots <= 0:
        raise SystemExit("--shots must be positive")

    try:
        array_depth_m, array_depth_source = resolve_array_depth_m(
            args.array_depth_m, resolve_calibration_path(args.cal)
        )
        self_trigger = _self_trigger_config(args, array_depth_m)
        radio, radio_entry = _radio(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    outdir = (args.outdir or _default_outdir()).expanduser()
    outdir.mkdir(parents=True, exist_ok=True)
    writer = JsonlWriter(outdir / "calibration_session.jsonl")
    tx_order = _resolve_tx_order(args.cfg, args.tx_order)
    club = parse_club(args.club)
    tee_range_m, net_range_m = _ranges_from_tape(args, array_depth_m)

    calibration = clone_calibration(
        Calibration.load(str(resolve_calibration_path(args.cal))),
        tee_range_m=tee_range_m,
        tilt_deg=args.tilt_deg,
        radar_height_m=args.radar_height_m,
        ball_height_m=args.ball_height_m,
    )
    center_tilt_deg = (
        args.tilt_deg if args.tilt_deg is not None else float(calibration.meta.get("tilt_deg", 0.0))
    )

    writer.write(
        {
            "type": "iwr6843_calibration_start",
            "outdir": str(outdir),
            "shots_requested": args.shots,
            "club": club.value,
            "cfg": args.cfg,
            "cal": str(resolve_calibration_path(args.cal)),
            "tee_m": args.tee_m,
            "net_m": args.net_m,
            "tee_range_m": tee_range_m,
            "array_depth_m": array_depth_m,
            "array_depth_source": array_depth_source,
            "net_range_m": net_range_m,
            "tilt_deg": center_tilt_deg,
            "radar_height_m": calibration.radar_height_m,
            "ball_height_m": calibration.tee_ball_height_m,
            "tx_order": tx_order,
            "trigger": "iwr6843_self_trigger" if self_trigger is not None else "sound",
            "self_trigger": self_trigger.command if self_trigger is not None else None,
            "ops_pre_trigger_segments": _pre_trigger_segments(args),
            "tilt_sweep": not args.no_tilt_sweep,
            "raw_dump_saved": args.debug,
            "radio": radio_entry,
        }
    )

    iwr_monitor = IWR6843CaptureMonitor(
        config_path=args.cfg,
        output_dir=outdir / "iwr6843",
        port=args.iwr6843_port,
        gpio_pin=args.trigger_pin,
        save_dumps=args.debug,
        # The kiosk's capture windows: placed on the tee, not the cfg's fixed ones.
        tee_range_m=tee_range_m,
        self_trigger=self_trigger,
        radio=radio,
        # The self-trigger's club track runs on the board, which gets this
        # board's calibration as on the kiosk.
        board_calibration=(
            BoardCalibration.from_calibration(calibration) if self_trigger is not None else None
        ),
    )
    runtime = IWR6843Runtime(
        capture_monitor=iwr_monitor,
        calibration=calibration,
        net_range_m=net_range_m,
        tx_order=tx_order,
        capture_timeout_s=args.capture_timeout_s,
    )
    # Sound mode either way: with the self-trigger the OPS rolling buffer is
    # dumped by S! over its UART instead of the HOST_INT edge, as on the kiosk.
    ops_monitor = RollingBufferMonitor(
        port=args.ops_port,
        trigger_type="sound",
        ops_baud=args.ops_baud,
        pre_trigger_segments=_pre_trigger_segments(args),
        source="iwr6843" if self_trigger is not None else "sound",
    )

    done = threading.Event()
    summary = CalibrationSummary()

    def on_shot(shot):
        shot.club = club
        shot_number = len(summary.shots) + 1
        result = runtime.process_shot(
            impact_timestamp=shot.impact_timestamp,
            ball_speed_mph=shot.ball_speed_mph,
            club=shot.club.value,
        )
        capture = result.capture
        track_measurement = None
        tilt_candidate = (None, None)
        if capture is not None and capture.valid and capture.raw is not None:
            track_measurement = process_dump(
                capture.raw,
                calibration,
                club=shot.club.value,
                net_range_m=net_range_m,
                tx_order=tx_order,
                tdm_sign_policy="positive",
            )
            if not args.no_tilt_sweep and result.measurement and result.measurement.accepted:
                tilt_candidate = tilt_consistency_sweep(
                    raw=capture.raw,
                    base_calibration=calibration,
                    ball_speed_mph=shot.ball_speed_mph,
                    club=shot.club.value,
                    net_range_m=net_range_m,
                    tx_order=tx_order,
                    center_tilt_deg=center_tilt_deg,
                    half_width_deg=args.tilt_sweep_half_width_deg,
                    step_deg=args.tilt_sweep_step_deg,
                )
        record = build_record(
            shot_number=shot_number,
            shot=shot,
            capture_path=str(capture.path) if capture and capture.path else None,
            capture_error=(
                capture.error
                if capture is not None
                else "no capture matched the OPS impact timestamp"
            ),
            measurement=result.measurement,
            track_measurement=track_measurement,
            calibration=calibration,
            tilt_candidate=tilt_candidate,
        )
        summary.shots.append(record)
        writer.write(record.to_dict())
        writer.write(summary.to_dict())
        _print_record(summary)
        if len(summary.shots) >= args.shots:
            done.set()

    def stop(_signum=None, _frame=None):
        done.set()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    print("Starting OPS+IWR6843 calibration session")
    print(f"Output: {outdir}")
    print(f"Raw .l3dump files: {'enabled' if args.debug else 'disabled'}")
    print(f"Club: {club.value}; TX order: {tx_order}; target shots: {args.shots}")
    if self_trigger is not None:
        print(
            f"Trigger: IWR6843 self-trigger ({self_trigger.command}) -> S! to the OPS. "
            "Disconnect the sound detector GATE from OPS HOST_INT, or both will trigger it."
        )
    else:
        print(f"Trigger: sound detector on BCM{args.trigger_pin}")
    print("Hit shots when ready. Press Ctrl+C to stop early.")

    try:
        # The self-trigger arms only once the OPS can take S!, as on the kiosk.
        iwr_monitor.start(armed=self_trigger is None)
        ops_monitor.connect()
        ops_monitor.set_club(club)
        ops_monitor.start(shot_callback=on_shot)
        if self_trigger is not None:
            ops_radar = ops_monitor.radar
            iwr_monitor.add_trigger_observer(
                lambda _timestamp, radar=ops_radar: radar.request_capture()
            )
            iwr_monitor.arm()
        done.wait()
    finally:
        LOGGER.info("Stopping calibration session")
        ops_monitor.disconnect()
        runtime.stop()
        writer.write(summary.to_dict())

    print("Calibration session complete")
    print(f"JSONL: {outdir / 'calibration_session.jsonl'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
