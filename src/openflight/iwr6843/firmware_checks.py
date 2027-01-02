"""Hardware checks for the IWR6843 L3-dump firmware CLI.

Everything the hardware-test script ``scripts/hardware-test/test_iwr_firmware.py``
decides lives here so it can be unit-tested against a scripted serial port.
The checks talk to the firmware through ``IWR6843Radar`` only.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from openflight.iwr6843.driver import IWR6843Radar, UnsupportedCommand
from openflight.iwr6843.dump import parse_header
from openflight.iwr6843.firmware_replay import ReplayConfig, replay_dump
from openflight.iwr6843.monitor import (
    SELF_TRIGGER_OFF_COMMAND,
    SelfTriggerConfig,
    measure_trigger_level,
    read_capture_config,
    self_trigger_bin,
    tee_global_bin,
)
from openflight.iwr6843.rf_limits import parse_rf_stats, with_backoff
from openflight.iwr6843.sparse import (
    POWER_MAGIC,
    RANGE_FFT_SIZE,
    SPARSE_REQUEST_MAX_BYTES,
    PowerSummary,
    SparsePlan,
    fit_cell_request,
    format_cell_request,
    parse_power,
    power_packet_size,
)
from openflight.iwr6843.sweep import range_span_m
from openflight.iwr6843.tee_scan import (
    DEFAULT_MIN_RATIO,
    DEFAULT_SCANS,
    DEFAULT_SEARCH_HALF_WIDTH,
    BallDetection,
    average_scans,
    bin_range_m,
    classify_setup,
    detect_ball,
    parse_ball_status,
    parse_tee_scan,
)
from openflight.iwr6843.tracking import LOOP_PRI_S

_INT_FIELD = re.compile(r"(\w+)=(\d+)")
_USED = re.compile(r"used=(\d+)/(\d+)")
_PLAN = re.compile(r"plan=(\d+)pre/(\d+)post")
_FORMAT = re.compile(r"format=(iq8|iq16)")
_DETECT = re.compile(r"detect dropped=(\d+) stale=(\d+)")


def parse_stats(text: str) -> dict[str, int]:
    """Every ``key=<digits>`` pair of a firmware ``stats`` response.

    Compound fields (``format=iq8``, ``plan=24pre/0post``, ``used=100/200``,
    ``calib=0x0``) partially match on their leading digits; ``parse_snapshot``
    reads those with their own patterns.
    """
    return {key: int(value) for key, value in _INT_FIELD.findall(text)}


def parse_trig(line: str) -> dict[str, str] | None:
    """Fields from a ``trig phase=...`` debug or stats line."""
    text = line.strip()
    marker = text.find("trig ")
    if marker < 0 or "phase=" not in text[marker:]:
        return None
    fields: dict[str, str] = {}
    for token in text[marker + len("trig ") :].split():
        if "=" not in token:
            continue
        key, value = token.split("=", 1)
        fields[key] = value
    if "phase" not in fields or "tee" not in fields:
        return None
    return fields


@dataclass(frozen=True)
class StatsSnapshot:
    """Typed view of one ``stats`` reply; ``None`` where the image omits a field."""

    raw: str
    active: int | None = None
    frames: int | None = None
    pre_seen: int | None = None
    plan_pre: int | None = None
    plan_post: int | None = None
    freeze_req: int | None = None
    freeze_done: int | None = None
    format: str | None = None
    stride: int | None = None
    used: int | None = None
    capacity: int | None = None
    rearm_last_us: int | None = None
    rearm_max_us: int | None = None
    rearm_timed: int | None = None
    detect_dropped: int | None = None
    detect_stale: int | None = None
    phase: str | None = None
    tee: int | None = None
    latched: int | None = None
    enabled: int | None = None


def _trig_int(fields: dict[str, str] | None, key: str) -> int | None:
    if not fields or key not in fields:
        return None
    try:
        return int(float(fields[key]))
    except ValueError:
        return None


def parse_snapshot(text: str) -> StatsSnapshot:
    """Parse a whole ``stats`` reply into a ``StatsSnapshot``."""
    ints = parse_stats(text)
    used = _USED.search(text)
    plan = _PLAN.search(text)
    fmt = _FORMAT.search(text)
    detect = _DETECT.search(text)
    trig = None
    for line in text.splitlines():
        parsed = parse_trig(line)
        if parsed is not None:
            trig = parsed
    return StatsSnapshot(
        raw=text,
        active=ints.get("active"),
        frames=ints.get("frames"),
        pre_seen=ints.get("pre_seen"),
        plan_pre=int(plan.group(1)) if plan else None,
        plan_post=int(plan.group(2)) if plan else None,
        freeze_req=ints.get("freeze_req"),
        freeze_done=ints.get("freeze_done"),
        format=fmt.group(1) if fmt else None,
        stride=ints.get("stride"),
        used=int(used.group(1)) if used else None,
        capacity=int(used.group(2)) if used else None,
        rearm_last_us=ints.get("rearm_last_us"),
        rearm_max_us=ints.get("rearm_max_us"),
        rearm_timed=ints.get("rearm_timed"),
        detect_dropped=int(detect.group(1)) if detect else None,
        detect_stale=int(detect.group(2)) if detect else None,
        phase=trig.get("phase") if trig else None,
        tee=_trig_int(trig, "tee"),
        latched=_trig_int(trig, "latched"),
        enabled=_trig_int(trig, "enabled"),
    )


PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"


@dataclass(frozen=True)
class CheckResult:
    """One printed line of the suite."""

    name: str
    status: str
    detail: str = ""
    seconds: float = 0.0


@dataclass
class Context:
    """Everything a check needs; callables are injected so tests never wait."""

    radar: IWR6843Radar
    config: str
    tee_m: float
    snr: float  # candidate threshold over the firmware's noise floor
    wait_s: float
    shots: int
    profiles: tuple[str, ...]
    prompt: Callable[[str], None]
    sleep: Callable[[float], None]
    clock: Callable[[], float]
    out: Callable[[str], None]
    # The .cfg this suite last loaded, so a section can tell "sensor active" from
    # "sensor active with the profile I asked for". None means "never loaded here".
    loaded: str | None = None
    # Where ball-detect actually found the ball, when it ran and passed. The
    # swing checks arm on it instead of the computed tee bin, so a range
    # conversion that is a bin off does not read as a missed swing.
    observed_tee_bin: int | None = None
    ball_detection: BallDetection | None = None
    # How long "swing now" waits for Triggered. A swing takes a few seconds;
    # sixty of silence after one taught nothing that ten do not.
    swing_wait_s: float = 10.0
    # The antenna array's depth behind the enclosure front that tee_m is taped
    # from (None: ARRAY_DEPTH_M, the openflight-enclosure#12 radar front's).
    array_depth_m: float | None = None


@dataclass(frozen=True)
class Check:
    """A named check; ``needs_swing`` ones run only with ``--swing``, ``needs_ball``
    ones with ``--ball`` (which ``--swing`` implies): both prompt the operator."""

    name: str
    run: Callable[[Context], CheckResult]
    needs_swing: bool = False
    needs_ball: bool = False


@dataclass(frozen=True)
class Section:
    """Checks that share a required sensor state: active, stopped, or any."""

    name: str
    sensor: str
    checks: tuple[Check, ...] = field(default_factory=tuple)


def passed(name: str, detail: str = "") -> CheckResult:
    """A PASS line."""
    return CheckResult(name, PASS, detail)


def failed(name: str, detail: str = "") -> CheckResult:
    """A FAIL line."""
    return CheckResult(name, FAIL, detail)


def skipped(name: str, detail: str = "") -> CheckResult:
    """A SKIP line; never fails the run."""
    return CheckResult(name, SKIP, detail)


def cli(ctx: Context, line: str, window: float = 2.0) -> str:
    """Send one CLI line and return the reply; an unknown command raises.

    ``IWR6843Radar.cmd`` cannot tell a missing command from a silent one: an
    older image answers ``'<cmd>' is not recognized as a CLI command`` with no
    Done/Error, so ``cmd`` just waits out its window and hands back that text.
    Raising ``UnsupportedCommand`` here lets ``run_check`` report SKIP instead
    of blaming the firmware for a check it cannot run.
    """
    reply = ctx.radar.cmd(line, window)
    if "not recognized" in reply:
        raise UnsupportedCommand(f"{line.split()[0]}: {reply.strip()[:60]}")
    return reply


def stats_snapshot(ctx: Context) -> StatsSnapshot:
    """One ``stats`` round trip."""
    return parse_snapshot(ctx.radar.stats())


def expected_tee_bin(ctx: Context) -> int:
    """The ball's global range bin for a tee tape from the enclosure front."""
    from openflight.iwr6843.calibration import ARRAY_DEPTH_M, antenna_range_m

    depth_m = ARRAY_DEPTH_M if ctx.array_depth_m is None else ctx.array_depth_m
    return tee_global_bin(antenna_range_m(ctx.tee_m, depth_m), ctx.config)


def _bench_radar_minus_tape_m(ctx: Context) -> float:
    """Radar range minus tee tape for the setup bands: this bench's array depth
    with the reference board's bias and the unmeasured correction (the bench
    reads no calibration)."""
    from openflight.iwr6843.calibration import ARRAY_DEPTH_M
    from openflight.iwr6843.trigger_aim import REFERENCE_RANGE_BIAS_M, radar_minus_tape_m

    depth_m = ARRAY_DEPTH_M if ctx.array_depth_m is None else ctx.array_depth_m
    return radar_minus_tape_m(depth_m, REFERENCE_RANGE_BIAS_M, None)


def _tee_bin(ctx: Context) -> int:
    """Bin ``triggerCfg`` watches: the locked ball if known, else the tee's tape bin."""
    if ctx.observed_tee_bin is not None:
        return ctx.observed_tee_bin
    return self_trigger_bin(ctx.tee_m, ctx.config, array_depth_m=ctx.array_depth_m)


def _disarm(ctx: Context) -> str:
    """``triggerCfg 0 0 0``, then release the ring if a fire had frozen it.

    Disarming does not thaw a frozen ring: a fire nobody reads back leaves
    the BSS chirping into a stopped HWA, and ``l3release`` is the command
    that rearms it. Without this every later check saw a wedged sensor.
    """
    reply = cli(ctx, SELF_TRIGGER_OFF_COMMAND)
    release_if_latched(ctx)
    return reply


def release_if_latched(ctx: Context) -> bool:
    """``l3release`` when stats show a latched fire; True when one was released."""
    if stats_snapshot(ctx).latched != 1:
        return False
    try:
        ctx.radar.release_sparse_freeze()
    except RuntimeError as exc:
        ctx.out(f"  (could not release the frozen ring: {exc})")
        return False
    return True


def _plan_frames(snap: StatsSnapshot) -> int:
    """Frames the loaded plan promises: pre + post."""
    return (snap.plan_pre or 0) + (snap.plan_post or 0)


def _measure_level(ctx: Context) -> tuple[tuple[float, float] | None, str | None]:
    """``((floor, level), None)`` from an empty-lane sample, or ``(None, error)``.

    Always leaves the detector disarmed on failure: the probe arm that
    ``measure_trigger_level`` sends must not outlive a failed measurement.
    """
    try:
        floor, level = measure_trigger_level(
            ctx.radar, _tee_bin(ctx), snr=ctx.snr, clock=ctx.clock, pause=ctx.sleep
        )
    except RuntimeError as exc:
        if "latched" in str(exc):
            # A fire on an empty lane is the detector accepting something
            # that is not a club; the log says what, before the disarm
            # clears it.
            report_evidence(ctx, "fired during the floor sample")
        _disarm(ctx)
        return None, str(exc)
    return (floor, level), None


def wait_until(
    ctx: Context, predicate: Callable[[], bool], timeout_s: float, poll_s: float = 0.1
) -> bool:
    """Poll ``predicate`` until it is true or ``timeout_s`` passes."""
    deadline = ctx.clock() + timeout_s
    while True:
        if predicate():
            return True
        if ctx.clock() >= deadline:
            return False
        ctx.sleep(poll_s)


def complete_lines(text: str) -> list[str]:
    """The newline-terminated lines of ``text``; a trailing partial line is dropped.

    Port reads end at arbitrary bytes, so the last line of a window may still
    be arriving; parsed as-is it reads as a line with fields missing.
    """
    lines = text.splitlines(keepends=True)
    return [line.rstrip("\r\n") for line in lines if line.endswith("\n")]


def read_port_text(ctx: Context, seconds: float) -> str:
    """Raw CLI text that arrives within ``seconds`` (no command is sent)."""
    deadline = ctx.clock() + seconds
    collected = bytearray()
    while ctx.clock() < deadline:
        waiting = ctx.radar.ser.in_waiting
        chunk = ctx.radar.ser.read(waiting if waiting else 1)
        if chunk:
            collected.extend(chunk)
        else:
            ctx.sleep(0.02)
    return collected.decode(errors="replace")


def load_config(ctx: Context, path: str) -> None:
    """Stream ``path`` into the radar and record it as the loaded profile."""
    ctx.radar.send_config(path)
    ctx.loaded = path


def ensure_sensor(ctx: Context, state: str) -> None:
    """Bring the sensor to ``state`` ("active", "stopped", "any") if it is not there.

    "active" means active *on ``ctx.config``*: a profile check that leaves a
    dense capture running (or a board left over from another run) must not make
    the later sections judge a plan they never asked for.
    """
    if state == "any":
        return
    active = stats_snapshot(ctx).active
    if state == "active" and (active != 1 or ctx.loaded != ctx.config):
        load_config(ctx, ctx.config)
    elif state == "stopped" and active != 0:
        ctx.radar.stop_sensor()


def format_result(result: CheckResult) -> str:
    """``  PASS  name: detail`` — the line the operator reads."""
    suffix = f": {result.detail}" if result.detail else ""
    return f"  {result.status}  {result.name}{suffix}"


def select_sections(
    sections: tuple[Section, ...], only: tuple[str, ...] | None
) -> tuple[Section, ...]:
    """Sections named in ``only`` in catalogue order; all of them when ``only`` is None."""
    if only is None:
        return sections
    known = {section.name for section in sections}
    for name in only:
        if name not in known:
            raise ValueError(f"unknown section: {name} (choose from {', '.join(sorted(known))})")
    wanted = set(only)
    return tuple(section for section in sections if section.name in wanted)


def run_check(ctx: Context, check: Check) -> CheckResult:
    """Run one check under the suite's guard: exceptions become FAIL, unsupported commands SKIP."""
    started = ctx.clock()
    try:
        result = check.run(ctx)
    except UnsupportedCommand as exc:
        result = skipped(check.name, f"older firmware: {exc}")
    except Exception as exc:  # pylint: disable=broad-exception-caught
        result = failed(check.name, f"{type(exc).__name__}: {exc}")
    return CheckResult(result.name, result.status, result.detail, ctx.clock() - started)


def _emit(ctx: Context, results: list[CheckResult], result: CheckResult) -> None:
    results.append(result)
    ctx.out(format_result(result))


def _summarise(ctx: Context, section: Section, results: list[CheckResult]) -> None:
    names = {check.name for check in section.checks}
    mine = [r for r in results if r.name in names]
    counts = {status: sum(1 for r in mine if r.status == status) for status in (PASS, FAIL, SKIP)}
    ctx.out(f"{section.name}: {counts[PASS]} pass, {counts[FAIL]} fail, {counts[SKIP]} skip")


def run(
    ctx: Context,
    sections: tuple[Section, ...],
    *,
    only: tuple[str, ...] | None = None,
    swing: bool = False,
    ball: bool = False,
    fail_fast: bool = False,
    results: list[CheckResult] | None = None,
) -> list[CheckResult]:
    """Run the selected sections in catalogue order and return every result.

    Pass ``results`` to append into a list the caller already holds: a
    ``KeyboardInterrupt`` then leaves every completed result with the caller
    (the suite prints the interrupted section's summary and re-raises).
    """
    results = [] if results is None else results
    for section in select_sections(sections, only):
        try:
            try:
                ensure_sensor(ctx, section.sensor)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                for check in section.checks:
                    _emit(ctx, results, failed(check.name, f"sensor not {section.sensor}: {exc}"))
                _summarise(ctx, section, results)
                if fail_fast:
                    return results
                continue
            for check in section.checks:
                if check.needs_swing and not swing:
                    _emit(ctx, results, skipped(check.name, "needs --swing"))
                    continue
                if check.needs_ball and not (ball or swing):
                    _emit(ctx, results, skipped(check.name, "needs --ball or --swing"))
                    continue
                _emit(ctx, results, run_check(ctx, check))
                if fail_fast and results[-1].status == FAIL:
                    _summarise(ctx, section, results)
                    return results
            _summarise(ctx, section, results)
        except KeyboardInterrupt:
            _summarise(ctx, section, results)
            raise
    return results


def cleanup(ctx: Context) -> list[CheckResult]:
    """Leave the radar disarmed, quiet and stopped; report each step, never raise."""
    steps: tuple[tuple[str, Callable[[], None]], ...] = (
        ("cleanup/triggerCfg off", lambda: cli(ctx, "triggerCfg 0 0 0")),
        ("cleanup/debugCfg off", lambda: cli(ctx, "debugCfg 0")),
        # A fire left unread keeps the ring frozen; sensorStop on the current
        # firmware copes, but releasing first works on every image.
        ("cleanup/l3release if latched", lambda: release_if_latched(ctx)),
        ("cleanup/sensorStop", ctx.radar.stop_sensor),
    )
    results: list[CheckResult] = []
    for name, step in steps:
        started = ctx.clock()
        try:
            step()
            result = passed(name)
        except UnsupportedCommand:
            # Nothing to undo: an image without the command never armed anything.
            result = passed(name, "not supported by this firmware")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            result = failed(name, str(exc))
        _emit(
            ctx,
            results,
            CheckResult(result.name, result.status, result.detail, ctx.clock() - started),
        )
    return results


def exit_code(results: list[CheckResult]) -> int:
    """1 when any check failed, else 0. SKIP never fails the run."""
    return 1 if any(r.status == FAIL for r in results) else 0


def write_json(results: list[CheckResult], path: str | Path) -> None:
    """Persist results as a list of {name, status, detail, seconds}."""
    Path(path).write_text(json.dumps([asdict(r) for r in results], indent=2), encoding="utf-8")


_CONFIG_WHILE_ACTIVE = (
    "captureCfg 20 53 32 53 47 8",
    "phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1",
    "captureFormat iq16",
    "iq8Scale 64",
)


def _check_config_accepted(ctx: Context) -> CheckResult:
    name = "lifecycle/config accepted"
    load_config(ctx, ctx.config)
    snap = stats_snapshot(ctx)
    faults = parse_stats(snap.raw).get("rf_faults")
    if snap.active != 1 or faults != 0:
        return failed(name, f"active={snap.active} rf_faults={faults}")
    return passed(
        name,
        f"active=1 rf_faults=0 format={snap.format} plan={snap.plan_pre}pre/{snap.plan_post}post",
    )


def _check_frames_advance(ctx: Context) -> CheckResult:
    name = "lifecycle/frames advance"
    before = stats_snapshot(ctx).frames
    ctx.sleep(0.5)
    after = stats_snapshot(ctx).frames
    if before is None or after is None or after <= before:
        return failed(name, f"frames {before} -> {after} over 0.5 s")
    return passed(name, f"frames {before} -> {after} over 0.5 s")


def _check_config_refused_while_active(ctx: Context) -> CheckResult:
    name = "lifecycle/config commands refused while active"
    leaked = []
    for line in _CONFIG_WHILE_ACTIVE:
        reply = cli(ctx, line)
        if "Error" not in reply or "stop the sensor" not in reply:
            leaked.append(f"{line.split()[0]}: {reply.strip()[:60]!r}")
    if leaked:
        return failed(name, "; ".join(leaked))
    return passed(name, f"{len(_CONFIG_WHILE_ACTIVE)} commands refused")


def _check_sensor_stop(ctx: Context) -> CheckResult:
    name = "lifecycle/sensorStop idles the sensor"
    try:
        ctx.radar.stop_sensor()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return failed(name, str(exc))
    snap = stats_snapshot(ctx)
    if snap.active != 0:
        return failed(name, f"active={snap.active} after sensorStop")
    return passed(name, "active=0")


def _check_restart_resets(ctx: Context) -> CheckResult:
    name = "lifecycle/restart resets counters"
    before = stats_snapshot(ctx).frames
    load_config(ctx, ctx.config)
    after = stats_snapshot(ctx)
    if after.active != 1 or before is None or after.frames is None or after.frames >= before:
        return failed(name, f"active={after.active} frames {before} -> {after.frames}")
    return passed(name, f"frames {before} -> {after.frames}, latched={after.latched}")


def lifecycle_section() -> Section:
    """sensorStart/sensorStop/stats behave; the section ends with the sensor active."""
    return Section(
        "lifecycle",
        "active",
        (
            Check("lifecycle/config accepted", _check_config_accepted),
            Check("lifecycle/frames advance", _check_frames_advance),
            Check(
                "lifecycle/config commands refused while active", _check_config_refused_while_active
            ),
            Check("lifecycle/sensorStop idles the sensor", _check_sensor_stop),
            Check("lifecycle/restart resets counters", _check_restart_resets),
        ),
    )


# (line, accepted?) — the firmware rules are in l3_cli_captureCfg / l3_cli_phaseCaptureCfg /
# l3_cli_captureFormat / l3_cli_iq8Scale (firmware/iwr6843/l3_dump.c). N_SAMPLES is 128,
# L3_MAX_CAPTURE_FRAMES is 64, L3_MAX_POST_STRIDE is 16.
CAPTURE_CFG_CASES: tuple[tuple[str, bool], ...] = (
    ("captureCfg 20 53 32 53 47 8", True),
    ("captureCfg 20 53 32 53 47 8 2", True),
    ("captureCfg 20 53 32 53 47", False),
    ("captureCfg x 53 32 53 47 8", False),
    ("captureCfg 300 53 32 53 47 8", False),
    ("captureCfg 20 0 32 53 47 8", False),
    ("captureCfg 100 53 32 53 47 8", False),
    ("captureCfg 20 53 32 53 47 64", False),
    ("captureCfg 20 53 32 53 47 8 17", False),
    # The range window (l3_cli_captureCfgWindow); the last line puts the board
    # back to rectangular for the checks that follow.
    ("captureCfg window hann", True),
    ("captureCfg window blackman", False),
    ("captureCfg window", False),
    ("captureCfg window none", True),
)
# The radio profiles (l3_cli_captureCfgRf, firmware 1.2.0); the last line
# switches the check off again, because the cfgs the later sections load
# carry no TX back-off.
RF_PROFILE_CASES: tuple[tuple[str, bool], ...] = (
    ("captureCfg rf wide", True),
    ("captureCfg rf paused", True),
    ("captureCfg rf narrow", False),
    ("captureCfg rf", False),
    ("captureCfg rf off", True),
)
PHASE_CAPTURE_CFG_CASES: tuple[tuple[str, bool], ...] = (
    ("phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1", True),
    ("phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8", False),
    ("phaseCaptureCfg 20 53 x 32 53 7 47 53 47 8 1", False),
    ("phaseCaptureCfg 20 53 0 32 53 7 47 53 47 8 1", False),
    ("phaseCaptureCfg 20 53 9 32 53 30 47 53 47 34 1", False),
    ("phaseCaptureCfg 20 53 9 32 53 7 100 53 47 8 1", False),
    ("phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 17", False),
)
CAPTURE_FORMAT_CASES: tuple[tuple[str, bool], ...] = (
    ("captureFormat iq16", True),
    ("captureFormat iq8", True),
    ("captureFormat iq32", False),
    ("captureFormat", False),
)
IQ8_SCALE_CASES: tuple[tuple[str, bool], ...] = (
    ("iq8Scale 16", True),
    ("iq8Scale 32", True),
    ("iq8Scale 64", True),
    ("iq8Scale 128", True),
    ("iq8Scale 256", True),
    ("iq8Scale 8", False),
    ("iq8Scale 512", False),
    ("iq8Scale 48", False),
    ("iq8Scale abc", False),
)


def _run_validation_table(
    ctx: Context, name: str, cases: tuple[tuple[str, bool], ...], echo: str | None = None
) -> CheckResult:
    """Send each line; accepted ones must not Error (and must ``echo``), refused ones must."""
    wrong: list[str] = []
    for line, expect_ok in cases:
        reply = cli(ctx, line)
        refused = "Error" in reply
        if expect_ok and refused:
            wrong.append(f"refused {line!r}")
        elif not expect_ok and not refused:
            wrong.append(f"accepted {line!r}")
        elif expect_ok and echo is not None and echo not in reply:
            wrong.append(f"no {echo!r} echo for {line!r}")
    if wrong:
        return failed(name, "; ".join(wrong))
    return passed(name, f"{len(cases)} lines behaved")


def _check_capture_cfg(ctx: Context) -> CheckResult:
    return _run_validation_table(ctx, "profiles/captureCfg validation", CAPTURE_CFG_CASES)


def _check_phase_capture_cfg(ctx: Context) -> CheckResult:
    return _run_validation_table(
        ctx, "profiles/phaseCaptureCfg validation", PHASE_CAPTURE_CFG_CASES
    )


def _check_capture_format(ctx: Context) -> CheckResult:
    return _run_validation_table(
        ctx, "profiles/captureFormat", CAPTURE_FORMAT_CASES, echo="Capture format:"
    )


def _check_iq8_scale(ctx: Context) -> CheckResult:
    return _run_validation_table(ctx, "profiles/iq8Scale", IQ8_SCALE_CASES, echo="IQ8 fixed scale:")


def _has_rf_profiles(ctx: Context) -> bool:
    """An image before 1.2.0 reads ``captureCfg rf`` as a malformed captureCfg."""
    return "Error" not in cli(ctx, "captureCfg rf off")


def _check_rf_profile_cfg(ctx: Context) -> CheckResult:
    name = "profiles/captureCfg rf validation"
    if not _has_rf_profiles(ctx):
        return skipped(name, "this image has no captureCfg rf (before 1.2.0)")
    return _run_validation_table(ctx, name, RF_PROFILE_CASES)


def _start_under_rf_profile(ctx: Context, profile: str, backoff_db: int) -> str | None:
    """Start ``ctx.config`` under a radio profile; the refusal, or None when it started."""
    lines = Path(ctx.config).read_text(encoding="utf-8").splitlines()
    ctx.loaded = None  # not the profile the later sections ask for
    try:
        ctx.radar.send_config(
            ctx.config, lines=[f"captureCfg rf {profile}", *with_backoff(lines, backoff_db)]
        )
    except RuntimeError as exc:
        return str(exc)
    return None


def _check_rf_profile_holds(ctx: Context) -> CheckResult:
    """Under ``wide`` the board refuses full power and starts with 3 dB of back-off."""
    name = "profiles/radio profile holds the cfg"
    if not _has_rf_profiles(ctx):
        return skipped(name, "this image has no captureCfg rf (before 1.2.0)")
    try:
        refusal = _start_under_rf_profile(ctx, "wide", 0)
        if refusal is None:
            return failed(name, "started at 0 dB of back-off under wide")
        if "radio profile" not in refusal:
            return failed(name, f"refused for another reason: {refusal[:90]}")
        refusal = _start_under_rf_profile(ctx, "wide", 3)
        if refusal is not None:
            return failed(name, f"refused 3 dB of back-off: {refusal[:90]}")
        fields = parse_rf_stats(cli(ctx, "stats rf"))
        if fields.get("profile") != "wide" or fields.get("backoff_db") != "3,3,3":
            return failed(name, f"stats rf says {fields or 'nothing'}")
        return passed(
            name,
            "refused 0 dB; at 3 dB "
            f"{fields.get('start_mhz')}-{fields.get('end_mhz')} MHz "
            f"off_us_per_33ms={fields.get('off_us_per_33ms')} (from the cfg, not measured)",
        )
    finally:
        ctx.radar.stop_sensor()
        cli(ctx, "captureCfg rf off")


def expected_profile_shape(cfg_path: str | Path) -> tuple[str | None, int | None]:
    """``(format, stride)`` a .cfg declares; stride None for a 6-value captureCfg."""
    fmt: str | None = None
    stride: int | None = None
    for raw_line in Path(cfg_path).read_text(encoding="utf-8").splitlines():
        fields = raw_line.split()
        if not fields:
            continue
        if fields[0] == "captureFormat" and len(fields) > 1:
            fmt = fields[1]
        elif fields[0] == "phaseCaptureCfg" and len(fields) == 12:
            stride = int(fields[11])
        elif fields[0] == "captureCfg" and len(fields) == 8:
            stride = int(fields[7])
    return fmt, stride


def _profile_check(cfg_path: str) -> Check:
    stem = Path(cfg_path).stem
    name = f"profiles/profile {stem} loads"

    def run(ctx: Context) -> CheckResult:
        want_fmt, want_stride = expected_profile_shape(cfg_path)
        load_config(ctx, cfg_path)
        try:
            snap = stats_snapshot(ctx)
        finally:
            ctx.radar.stop_sensor()
        problems = []
        if snap.active != 1:
            problems.append(f"active={snap.active}")
        if want_fmt is not None and snap.format != want_fmt:
            problems.append(f"format={snap.format} want {want_fmt}")
        if want_stride is not None and snap.stride != want_stride:
            problems.append(f"stride={snap.stride} want {want_stride}")
        if snap.used is not None and snap.capacity is not None and snap.used > snap.capacity:
            problems.append(f"used={snap.used} > capacity={snap.capacity}")
        if problems:
            return failed(name, "; ".join(problems))
        return passed(
            name,
            f"format={snap.format} plan={snap.plan_pre}pre/{snap.plan_post}post used={snap.used}/{snap.capacity}",
        )

    return Check(name, run)


def profiles_section(profiles: tuple[str, ...]) -> Section:
    """Argument validation of the capture commands, then each shipped profile loads."""
    checks = [
        Check("profiles/captureCfg validation", _check_capture_cfg),
        Check("profiles/phaseCaptureCfg validation", _check_phase_capture_cfg),
        Check("profiles/captureFormat", _check_capture_format),
        Check("profiles/iq8Scale", _check_iq8_scale),
        Check("profiles/captureCfg rf validation", _check_rf_profile_cfg),
        Check("profiles/radio profile holds the cfg", _check_rf_profile_holds),
    ]
    checks.extend(_profile_check(path) for path in profiles)
    return Section("profiles", "stopped", tuple(checks))


# Mirrors L3_SPARSE_REQUEST_TIMEOUT_MS in firmware/iwr6843/dump_format.h.
SPARSE_REQUEST_TIMEOUT_S = 5.0

TRACK_CFG_CASES: tuple[tuple[str, bool], ...] = (
    ("trackCfg 9e-05 0.046875 0 0 0", True),
    ("trackCfg 9e-05 0.046875 0 0", False),
    ("trackCfg -1 0.046875 0 0 0", False),
    ("trackCfg 0 0.046875 0 0 0", False),
    ("trackCfg 9e-05 0 0 0 0", False),
)


def _every_cell(summary) -> list[tuple[int, int]]:
    geometry = summary.geometry
    return [
        (frame, local)
        for frame in range(geometry.n_frames)
        for local in range(geometry.frame_bin_count(frame))
    ]


def _wait_for_full_ring(ctx: Context) -> StatsSnapshot:
    """Stats once ``pre_seen`` reaches the plan's pre frames (or at once if unreported).

    A freeze before the ring has wrapped streams only the pre frames captured
    so far: on the Pi a dump taken right after sensorStart carried 5 of 9.
    """
    latest: dict[str, StatsSnapshot] = {}

    def full() -> bool:
        snap = stats_snapshot(ctx)
        latest["snap"] = snap
        return snap.pre_seen is None or snap.plan_pre is None or snap.pre_seen >= snap.plan_pre

    wait_until(ctx, full, ctx.wait_s, poll_s=0.05)
    return latest["snap"]


def _printable(text: str, limit: int = 60) -> str:
    """The tail of a CLI reply with binary noise summarised instead of escaped."""
    binary = sum(1 for ch in text if not ch.isprintable() and ch not in "\r\n\t")
    clean = "".join(ch for ch in text if ch.isprintable() or ch in "\r\n\t").strip()
    tail = repr(clean[-limit:])
    return f"<{binary} non-text bytes> {tail}" if binary else tail


def _check_l3dump(ctx: Context) -> CheckResult:
    name = "readback/l3dump streams a valid dump"
    plan = _wait_for_full_ring(ctx)
    raw = ctx.radar.read_dump()
    meta = parse_header(raw)
    after = stats_snapshot(ctx)
    problems = []
    want_frames = _plan_frames(plan)
    if meta["n_frames"] != want_frames:
        problems.append(f"n_frames={meta['n_frames']} want {want_frames}")
    loops = parse_stats(plan.raw).get("loops")
    if loops is not None and meta["chirps_per_frame"] != meta["n_tx"] * loops:
        problems.append(
            f"chirps_per_frame={meta['chirps_per_frame']} want n_tx*loops={meta['n_tx'] * loops}"
        )
    if after.active != 1:
        problems.append(f"active={after.active} after l3dump")
    if problems:
        return failed(name, "; ".join(problems))
    return passed(name, f"{len(raw)} bytes, v{meta['version']}, {meta['n_frames']} frames")


def _check_sparse_limit(ctx: Context) -> CheckResult:
    name = "readback/l3sparse returns every cell at the limit"
    seen: dict[str, int] = {}

    def plan(summary):
        cells = _every_cell(summary)
        _request, sent = fit_cell_request(cells)
        seen["sent"] = sent
        # The first cell doubles as the noise cell; the rest fill the budget.
        return SparsePlan(cells=tuple(cells[1:sent]), noise_cells=(cells[0],))

    capture = ctx.radar.read_sparse(plan)
    if capture is None:
        return failed(name, "firmware refused l3sparse before freezing")
    detail = f"{capture.sent_cells}/{seen['sent']} cells, noise {capture.noise_power:.1f}"
    if capture.sent_cells != seen["sent"] or not capture.noise_power or capture.noise_power <= 0:
        return failed(name, detail)
    return passed(name, detail)


def _start_sparse(ctx: Context) -> tuple[PowerSummary, bytes]:
    """Read the ILP1 power packet; also return whatever arrived right behind it.

    ``_read_packet`` reads everything the port already has waiting, which can
    include CLI text the firmware sent immediately after the packet (a scripted
    test posts it in the same batch; on hardware it is whatever beat the next
    poll). Callers that need that trailing text must not drop it.
    """
    ctx.radar.ser.reset_input_buffer()
    ctx.radar.ser.write(b"l3sparse\n")
    read = ctx.radar._read_packet(POWER_MAGIC, power_packet_size, 8.0)  # pylint: disable=protected-access
    if read is None:
        raise RuntimeError("firmware refused l3sparse")
    packet, rest = read
    return parse_power(packet), rest


def _cli_reply(ctx: Context, window_s: float, prefix: bytes = b"") -> str:
    deadline = ctx.clock() + window_s
    reply = bytearray(prefix)
    while ctx.clock() < deadline:
        if b"Error" in reply and b"\n" in reply.split(b"Error", 1)[1]:
            break
        waiting = ctx.radar.ser.in_waiting
        reply += ctx.radar.ser.read(waiting if waiting else 1)
        if not waiting:
            ctx.sleep(0.02)
    return bytes(reply).decode(errors="replace")


def _check_sparse_oversized(ctx: Context) -> CheckResult:
    name = "readback/l3sparse refuses an oversized request"
    summary, rest = _start_sparse(ctx)
    request = format_cell_request(_every_cell(summary) * 4)
    if len(request) <= SPARSE_REQUEST_MAX_BYTES:
        return failed(name, f"test request only {len(request)} bytes; cannot exceed the limit")
    ctx.radar.ser.write(request)
    reply = _cli_reply(ctx, 3.0, prefix=rest)
    health = ctx.radar.stats()
    problems = []
    if "longer than" not in reply:
        problems.append(f"not refused: {_printable(reply)}")
    if "Done" not in health or "not recognized" in health:
        problems.append(f"CLI dirty afterwards: {_printable(health)}")
    if problems:
        return failed(name, "; ".join(problems))
    return passed(name, f"{len(request)}-byte request refused, CLI clean")


def _check_sparse_late(ctx: Context) -> CheckResult:
    name = "readback/l3sparse refuses a late request, then works"
    _summary, rest = _start_sparse(ctx)
    ctx.sleep(SPARSE_REQUEST_TIMEOUT_S + 0.5)
    reply = _cli_reply(ctx, 2.0, prefix=rest)
    capture = ctx.radar.read_sparse(
        lambda summary: SparsePlan(cells=(), noise_cells=(_every_cell(summary)[0],))
    )
    problems = []
    if "request missing" not in reply:
        problems.append(f"late request not refused: {reply.strip()[-60:]!r}")
    if capture is None or not capture.noise_power or capture.noise_power <= 0:
        problems.append("next l3sparse did not work")
    if problems:
        return failed(name, "; ".join(problems))
    return passed(name, "late request refused, next exchange worked")


TRACK_ALREADY_CONFIGURED = (
    "trackCfg already configured since power-up; power-cycle the radar to test the refusal"
)


def _drain_track_stream(ctx: Context, name: str) -> CheckResult:
    """SKIP for an ``l3track`` that streamed: wait the stream out, then check the CLI is clean.

    ``gTrackConfigured`` is never cleared in the firmware (not by sensorStop,
    sensorStart or flushCfg), so after any earlier ``trackCfg`` — this suite's
    own later checks, or the kiosk runtime — ``l3track`` freezes the ring and
    streams instead of refusing. The refusal is only provable on the first run
    after a power cycle.
    """

    def settled() -> bool:
        snap = stats_snapshot(ctx)
        return snap.freeze_done is not None and snap.freeze_done == snap.freeze_req

    wait_until(ctx, settled, SPARSE_REQUEST_TIMEOUT_S)
    snap = stats_snapshot(ctx)
    if snap.active != 1:
        return failed(name, f"active={snap.active} after an unrequested l3track stream")
    return skipped(name, TRACK_ALREADY_CONFIGURED)


def _check_track_needs_cfg(ctx: Context) -> CheckResult:
    name = "readback/l3track without trackCfg is refused"
    before = stats_snapshot(ctx)
    reply = cli(ctx, "l3track", 3.0)
    after = stats_snapshot(ctx)
    froze = (
        before.freeze_req is not None
        and after.freeze_req is not None
        and after.freeze_req > before.freeze_req
    )
    # An ILT1 magic in the reply, or a ring that froze with no error, means the
    # firmware streamed: trackCfg is still configured from an earlier run.
    if "ILT1" in reply or (froze and "Error" not in reply):
        return _drain_track_stream(ctx, name)
    problems = []
    if "needs trackCfg" not in reply:
        problems.append(f"reply {reply.strip()[:60]!r}")
    if before.freeze_req != after.freeze_req:
        problems.append(f"freeze_req moved {before.freeze_req} -> {after.freeze_req}")
    if after.active != 1:
        problems.append(f"active={after.active}")
    if problems:
        return failed(name, "; ".join(problems))
    return passed(name, "refused without freezing")


def _check_track_cfg_validation(ctx: Context) -> CheckResult:
    return _run_validation_table(ctx, "readback/trackCfg validation", TRACK_CFG_CASES)


def track_config_command(cfg_path: str | Path) -> str:
    """``trackCfg`` with this cfg's loop period and range resolution, and no clamps."""
    loop_period = read_capture_config(cfg_path).loop_period_s or LOOP_PRI_S
    fields = (loop_period, range_span_m(cfg_path) / RANGE_FFT_SIZE, 0.0, 0.0, 0.0)
    return "trackCfg " + " ".join(f"{value:.17g}" for value in fields)


def _check_track_streams(ctx: Context) -> CheckResult:
    name = "readback/l3track streams the tracked cells"
    reply = cli(ctx, track_config_command(ctx.config))
    if "Done" not in reply or "Error" in reply:
        return failed(name, f"trackCfg rejected: {reply.strip()[:60]!r}")
    before = stats_snapshot(ctx)
    started = ctx.clock()
    result = ctx.radar.read_tracked()
    elapsed = ctx.clock() - started
    if result is None:
        if before.format == "iq8":
            return skipped(name, "IQ8 profile: l3track not available")
        return failed(name, "firmware refused l3track before streaming")
    raw, noise, track = result
    after = stats_snapshot(ctx)
    problems = []
    if (
        after.freeze_done is None
        or before.freeze_done is None
        or after.freeze_done != before.freeze_done + 1
    ):
        problems.append(f"freeze_done {before.freeze_done} -> {after.freeze_done}")
    if after.active != 1:
        problems.append(f"active={after.active}")
    detail = (
        f"{len(raw)} bytes, noise {noise:.1f}, "
        f"found={track.found} inliers={track.n_inliers}, {elapsed:.2f}s"
    )
    if problems:
        return failed(name, detail + "; " + "; ".join(problems))
    return passed(name, detail)


def _check_l3release(ctx: Context) -> CheckResult:
    name = "readback/l3release rearms without streaming"
    before = stats_snapshot(ctx)
    reply = cli(ctx, "l3release", 3.0)
    problems = []
    if "Done" not in reply or "Error" in reply:
        problems.append(f"reply {reply.strip()[:60]!r}")
    if any(magic in reply for magic in ("ILP1", "ILT1", "ILD1")):
        problems.append("streamed a packet")
    if problems:
        return failed(name, "; ".join(problems))

    def settled() -> bool:
        snap = stats_snapshot(ctx)
        return snap.freeze_done is not None and snap.freeze_done == snap.freeze_req

    wait_until(ctx, settled, ctx.wait_s)
    after = stats_snapshot(ctx)
    if after.active != 1:
        problems.append(f"active={after.active}")
    if after.latched != 0:
        problems.append(f"latched={after.latched}")
    if before.freeze_req is not None and after.freeze_req != before.freeze_req + 1:
        problems.append(f"freeze_req {before.freeze_req} -> {after.freeze_req}")
    if problems:
        return failed(name, "; ".join(problems))
    return passed(
        name, f"freeze_req {before.freeze_req} -> {after.freeze_req}, active={after.active}"
    )


def readback_section() -> Section:
    """l3dump, l3sparse and l3track all stream and rearm on the default profile."""
    return Section(
        "readback",
        "active",
        (
            Check("readback/l3dump streams a valid dump", _check_l3dump),
            Check("readback/l3sparse returns every cell at the limit", _check_sparse_limit),
            Check("readback/l3sparse refuses an oversized request", _check_sparse_oversized),
            Check("readback/l3sparse refuses a late request, then works", _check_sparse_late),
            Check("readback/l3track without trackCfg is refused", _check_track_needs_cfg),
            Check("readback/trackCfg validation", _check_track_cfg_validation),
            Check("readback/l3track streams the tracked cells", _check_track_streams),
            Check("readback/l3release rearms without streaming", _check_l3release),
        ),
    )


TRIGGER_CFG_CASES: tuple[tuple[str, bool], ...] = (
    ("triggerCfg 10 1000 2", True),
    ("triggerCfg 10 1000", False),
    ("triggerCfg x 1000 2", False),
    ("triggerCfg 10 -5 2", False),
    ("triggerCfg 10 1000 y", False),
    # The removed range gate's thresholds (minCoh minStep minSpeed minApproach)
    # are refused, not half applied: [approach past stat] is all that is left.
    ("triggerCfg 10 1000 2 12 3 1 0", False),
)
# Phases the detector reports while watching an empty or occupied tee (l3_triggerPhaseName).
LIVE_PHASES = frozenset({"tee-low", "occupying", "watching", "no-approach", "toward", "away"})
TRIG_DEBUG_FIELDS = (
    "phase",
    "tee",
    "approach",
    "ready",
    "toward",
    "away",
    "run",
    "peak",
    "have",
    "bin",
    "level",
    "latched",
)


# Firmware l3_trig_cfg_check requires the approach to reach further than the
# bins past the tee, and rejects an approach of 0. The default is 3 past (~0.14 m).
_TRIGGER_PAST_BINS = 3


def trigger_watch(tee_bin: int, near_bin: int) -> tuple[int, int]:
    """``(approach, past)`` so the watch starts at ``near_bin``.

    Bins closer than the configured tee are the golfer and the mat, not the
    club. ``approach`` is how many bins short of ``tee_bin`` are included.
    When the ball is only a few bins past ``near_bin``, ``past`` shrinks so
    the window can still start on that bin: the firmware will not arm a
    region that reaches as far past the tee as short of it.
    """
    short = tee_bin - near_bin
    if short < 1:
        return 1, 0
    return short, min(_TRIGGER_PAST_BINS, short - 1)


def arm_command(ctx: Context) -> str:
    """``triggerCfg`` for this rig's tee bin at ``ctx.snr`` over the firmware's floor.

    The second number is an SNR multiple, not a power: the earlier suite sent
    a measured absolute level (~3e7) there, which armed a threshold no swing
    could reach and read as "the radar does not see the club". The approach
    and the bins past the tee that follow keep the watch from starting closer
    than ``--tee-m``.
    """
    tee = _tee_bin(ctx)
    approach, past = trigger_watch(tee, expected_tee_bin(ctx))
    config = SelfTriggerConfig(tee_bin=tee, snr=ctx.snr)
    return f"{config.command} {approach} {past}"


def detector_evidence(ctx: Context) -> list[str]:
    """What the trigger saw: its raw-input trace, then the club track that fires.

    For a swing that did not fire. Read before disarming: ``triggerCfg``
    clears them. Empty on firmware without them.
    """
    lines: list[str] = []
    for command in ("triggerLog trace", "triggerLog track"):
        reply = ctx.radar.cmd(command, 6.0)
        if "not recognized" in reply:
            continue
        lines.extend(
            line.strip()
            for line in reply.splitlines()
            if line.strip().startswith(("trig", "t frame=", "clubtrack ", "range impact "))
            and not line.strip().startswith("triggerLog")  # the command's echo
        )
    return lines


def shot_evidence(ctx: Context) -> list[str]:
    """What the shot machine, the trackers and the result say after a fire.

    ``triggerLog track`` (club track, delivery, angle, impact verdict),
    ``triggerLog shot`` (machine, ball track, launch, settled angles) and the first line of
    ``triggerLog result`` (verdict, quality, smash). Empty on firmware without
    them. Read before rearming: the rearm resets all three.
    """
    lines: list[str] = []
    prefixes = (
        "clubtrack",
        "delivery",
        "angle",
        "impact",
        "shot",
        "balltrack",
        "launch",
        "ballangles",
        "result",
    )
    for command in ("triggerLog track", "triggerLog shot", "triggerLog result"):
        reply = ctx.radar.cmd(command, 6.0)
        if "not recognized" in reply:
            continue
        lines.extend(
            line.strip()
            for line in reply.splitlines()
            if line.strip().startswith(prefixes)
            and not line.strip().startswith("triggerLog")  # the command's echo
        )
    return lines


def report_shot(ctx: Context) -> None:
    ctx.out("  shot evidence (after the fire):")
    for line in shot_evidence(ctx) or ["(none: firmware without triggerLog track/shot/result)"]:
        ctx.out(f"    {line}")


def report_evidence(ctx: Context, why: str) -> None:
    ctx.out(f"  detector evidence ({why}):")
    for line in detector_evidence(ctx) or ["(none: firmware without triggerLog)"]:
        ctx.out(f"    {line}")


_KEY_VALUE = re.compile(r"(\S+?)=(\S+)")


def _fields(line: str) -> dict[str, str]:
    return dict(_KEY_VALUE.findall(line))


def parse_trace_lines(lines: list[str]) -> tuple[dict[str, str], list[dict[str, float]]]:
    """(``trigtrace`` header fields, traced frames) from ``triggerLog trace`` lines.

    Each frame is the region's strongest bin with energy, peak, loop0, floor,
    thr (the threshold in force), the e/f and p/f ratios and coh.
    """
    header: dict[str, str] = {}
    frames: list[dict[str, float]] = []
    for line in lines:
        text = line.strip()
        if text.startswith("trigtrace "):
            header = _fields(text[len("trigtrace ") :])
        elif text.startswith("t frame="):
            fields = _fields(text[2:])
            frame: dict[str, float] = {}
            for key, value in fields.items():
                try:
                    frame[key] = float(value)
                except ValueError:
                    continue  # state=idle and the like
            frames.append(frame)
    return header, frames


def parse_club_evidence(lines: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """(``clubtrack`` fields, ``range impact`` fields) from ``triggerLog track`` lines."""
    club: dict[str, str] = {}
    ranged: dict[str, str] = {}
    for line in lines:
        text = line.strip()
        if text.startswith("clubtrack "):
            club = _fields(text[len("clubtrack ") :])
        elif text.startswith("range impact "):
            ranged = _fields(text[len("range impact ") :])
    return club, ranged


def diagnose_missed_swing(
    evidence: list[str],
    *,
    snr: float,
    expected_bin: int,
    observed_bin: int | None,
    ball: BallDetection | None,
    stat: str | None = None,
) -> list[str]:
    """Human-readable diagnosis of a swing that did not fire, from the board's own words.

    Follows the decision table the instrumentation was built for: ball seen?
    club seen? which statistic crossed the threshold? did the club track hold
    the approach, and if so why did its range-only impact not fire?
    """
    header, frames = parse_trace_lines(evidence)
    club, ranged = parse_club_evidence(evidence)
    stat = stat or header.get("stat", "peak")
    out = ["Ball:", f"  expected bin: {expected_bin}"]
    if ball is not None:
        out.append(f"  observed bin: {ball.detected_bin} (stationary ratio {ball.ratio:.1f}x)")
    elif observed_bin is not None:
        out.append(f"  observed bin: {observed_bin}")
    else:
        out.append("  observed bin: not measured (run with --ball)")
    floor = float(header.get("floor", 0) or 0)
    out += [
        "Detector:",
        f"  statistic:  {stat}",
        f"  floor:      {floor:.0f}",
        f"  snr:        {snr:g}",
        f"  threshold:  {floor * snr:.0f}",
        f"  club track: acquired {club.get('acq', '0')}  associated {club.get('assoc', '0')}  "
        f"coasted {club.get('coast', '0')}  dropped {club.get('drop', '0')}  "
        f"points {club.get('total', '0')}",
        f"  range impact: fired={ranged.get('fired', '0')}  why={ranged.get('why', 'none')}",
    ]
    if not frames:
        out += [
            "Swing observation:",
            "  no moving return reached twice the floor in the approach window",
            "Likely failure:",
            "  club not seen: check the range window, l3_verticalResidual and the waveform",
        ]
        if ball is not None and ball.ratio < DEFAULT_MIN_RATIO:
            out[-1] = "  ball not seen either: stop on the trigger, check range FFT and geometry"
        return out
    strongest = max(
        frames, key=lambda f: f.get("p/f", 0.0) if stat == "peak" else f.get("e/f", 0.0)
    )
    max_energy = max(f.get("energy", 0.0) for f in frames)
    max_peak = max(f.get("peak", 0.0) for f in frames)
    max_ef = max(f.get("e/f", 0.0) for f in frames)
    max_pf = max(f.get("p/f", 0.0) for f in frames)
    out += [
        "Swing observation:",
        f"  traced frames:       {len(frames)}",
        f"  strongest bin:       {int(strongest.get('bin', -1))}",
        f"  max energy:          {max_energy:.0f}  ({max_ef:.2f}x floor)",
        f"  max peak:            {max_peak:.0f}  ({max_pf:.2f}x floor)",
    ]
    crossed = max_pf if stat == "peak" else max_ef
    other, other_name = (max_ef, "energy") if stat == "peak" else (max_pf, "peak")
    out.append("Likely failure:")
    why = ranged.get("why", "none")
    acquired = int(club.get("acq", "0") or 0)
    if ranged.get("fired") == "1":
        out.append(
            "  the club track fired but no Triggered notice reached the host: "
            "freeze/notification path"
        )
    elif why == "pending":
        out.append(
            "  the club's line was still short of the tee when the track ended: "
            "check the tee bin (--tee-m) against where the ball is"
        )
    elif why == "passed":
        out.append(
            "  the club's line crossed the tee's range more than a horizon before a frame "
            "judged it: frames dropped? check detect dropped/stale in stats"
        )
    elif acquired > 0:
        out.append(
            "  the club track never held enough of the approach to fit the club's line "
            f"(why={why}): check coasted/dropped above and the tee band"
        )
    elif crossed < snr:
        line = (
            f"  swing visible but the configured {stat} statistic peaked at {crossed:.2f}x floor, "
            f"under snr {snr:g}"
        )
        if other >= snr:
            line += f"; {other_name} reached {other:.2f}x and would have crossed"
        out.append(line)
    else:
        out.append(
            "  a frame crossed the threshold but the club track acquired nothing: "
            "check the region and arming"
        )
    return out


def report_diagnosis(ctx: Context, evidence: list[str]) -> None:
    ctx.out("  diagnosis:")
    for line in diagnose_missed_swing(
        evidence,
        snr=ctx.snr,
        expected_bin=expected_tee_bin(ctx),
        observed_bin=ctx.observed_tee_bin,
        ball=ctx.ball_detection,
    ):
        ctx.out(f"    {line}")


def _trig_state(snap: StatsSnapshot) -> str:
    return f"phase={snap.phase} latched={snap.latched} enabled={snap.enabled}"


def _check_fresh_session(ctx: Context) -> CheckResult:
    name = "trigger/fresh session untriggered"
    load_config(ctx, ctx.config)
    snap = stats_snapshot(ctx)
    if (snap.phase, snap.latched, snap.enabled) != ("off", 0, 0):
        return failed(name, _trig_state(snap))
    return passed(name, _trig_state(snap))


def _check_trigger_cfg_validation(ctx: Context) -> CheckResult:
    result = _run_validation_table(ctx, "trigger/triggerCfg validation", TRIGGER_CFG_CASES)
    _disarm(ctx)
    return result


def _check_arming(ctx: Context) -> CheckResult:
    name = "trigger/arming starts the detector"
    reply = cli(ctx, arm_command(ctx))
    if "Done" not in reply:
        _disarm(ctx)
        return failed(name, f"arm rejected: {reply.strip()[:60]!r}")
    latest: dict[str, StatsSnapshot] = {}

    def live() -> bool:
        snap = stats_snapshot(ctx)
        latest["snap"] = snap
        return snap.enabled == 1 and snap.phase in LIVE_PHASES and (snap.tee or 0) > 0

    reached = wait_until(ctx, live, ctx.wait_s)
    snap = latest["snap"]
    _disarm(ctx)
    problems = []
    if snap.enabled != 1:
        problems.append(f"enabled={snap.enabled}")
    if snap.phase not in LIVE_PHASES:
        problems.append(f"phase={snap.phase} never went live")
    if snap.latched:
        problems.append("latched=1 on an empty lane")
    if snap.pre_seen is not None and snap.plan_pre is not None and snap.pre_seen < snap.plan_pre:
        problems.append(f"pre_seen={snap.pre_seen} < plan {snap.plan_pre}")
    if not reached or problems:
        return failed(name, "; ".join(problems) or _trig_state(snap))
    return passed(name, f"{_trig_state(snap)} tee={snap.tee} pre_seen={snap.pre_seen}")


def _check_disarm(ctx: Context) -> CheckResult:
    name = "trigger/triggerCfg 0 0 0 disarms"
    _disarm(ctx)
    latest: dict[str, StatsSnapshot] = {}

    def settled() -> bool:
        # The detect task notes phase=off on the next frame, after the Done.
        latest["snap"] = stats_snapshot(ctx)
        return (latest["snap"].enabled, latest["snap"].phase, latest["snap"].latched) == (
            0,
            "off",
            0,
        )

    wait_until(ctx, settled, 2.0, poll_s=0.05)
    snap = latest["snap"]
    if (snap.enabled, snap.phase, snap.latched) != (0, "off", 0):
        return failed(name, _trig_state(snap))
    return passed(name, _trig_state(snap))


def _debug_lines(text: str) -> list[dict[str, str]]:
    """Every complete ``trig`` line in ``text`` (the stream carries no other trig lines)."""
    parsed = [parse_trig(line) for line in complete_lines(text)]
    return [fields for fields in parsed if fields is not None]


def _check_debug_cfg(ctx: Context) -> CheckResult:
    name = "trigger/debugCfg streams parsable lines"
    local_bin = _tee_bin(ctx)
    cli(ctx, arm_command(ctx))
    try:
        reply = cli(ctx, "debugCfg 1")
        lines = _debug_lines(reply)
        problems = []
        if not lines:
            problems.append("no trig line in the debugCfg 1 reply")
        for fields in lines:
            missing = [key for key in TRIG_DEBUG_FIELDS if key not in fields]
            if missing:
                problems.append(f"missing fields {missing}")
                break
            if fields["bin"] != str(local_bin) or fields["level"] != str(int(ctx.snr)):
                problems.append(
                    f"bin={fields['bin']} level={fields['level']} do not echo the armed values"
                )
                break
        off = cli(ctx, "debugCfg 0")
        if "Done" not in off:
            problems.append("debugCfg 0 rejected")
        if _debug_lines(read_port_text(ctx, 0.5)):
            problems.append("trig lines still streaming after debugCfg 0")
        bad = cli(ctx, "debugCfg 2")
        if "Error" not in bad:
            problems.append("debugCfg 2 accepted")
    finally:
        # The disarm must happen even if this image has no debugCfg at all.
        try:
            cli(ctx, "debugCfg 0")
        finally:
            _disarm(ctx)
    if problems:
        return failed(name, "; ".join(problems))
    return passed(name, f"{len(lines)} line(s), bin={local_bin} snr={int(ctx.snr)}")


def _check_debug_change_only(ctx: Context) -> CheckResult:
    name = "trigger/debug lines only change on phase change"
    cli(ctx, arm_command(ctx))
    try:
        # The debugCfg 1 reply carries the first line; anything after Done streams on.
        lines = _debug_lines(cli(ctx, "debugCfg 1"))
        lines += _debug_lines(read_port_text(ctx, 1.0))
    finally:
        try:
            cli(ctx, "debugCfg 0")
        finally:
            _disarm(ctx)
    repeats = sum(1 for a, b in zip(lines, lines[1:]) if a["phase"] == b["phase"])
    if repeats:
        return failed(name, f"{repeats} repeated same-phase line(s) in 1 s")
    return passed(name, f"{len(lines)} line(s) in 1 s, no repeats")


def _check_floor(ctx: Context) -> CheckResult:
    name = "trigger/floor measurement"
    measured, problem = _measure_level(ctx)
    if measured is None:
        return failed(name, problem or "floor measurement failed")
    floor, threshold = measured
    _disarm(ctx)
    if not floor > 0 or not threshold > floor:
        return failed(name, f"floor={floor:.1f} threshold={threshold:.1f}")
    return passed(name, f"floor={floor:.1f} threshold={threshold:.1f} at snr {ctx.snr:g}")


def _check_reconfigure_clears_arm(ctx: Context) -> CheckResult:
    name = "trigger/reconfigure clears a previous arm"
    cli(ctx, arm_command(ctx))
    load_config(ctx, ctx.config)
    snap = stats_snapshot(ctx)
    if (snap.enabled, snap.latched, snap.phase) != (0, 0, "off"):
        return failed(name, _trig_state(snap))
    return passed(name, _trig_state(snap))


def _check_trigger_log(ctx: Context) -> CheckResult:
    name = "trigger/triggerLog prints the floor and configuration"
    reply = cli(ctx, "triggerLog")
    if "Done" not in reply:
        return failed(name, reply.strip()[:80] or "no Done")
    if "trig frames=" not in reply or "trigcfg " not in reply:
        return failed(name, reply.strip()[:80] or "no trig/trigcfg lines")
    return passed(name, "Done")


# "trackCfg impact minPoints" and "trackCfg leave" (firmware 1.1.0, #491): how
# strict the fire rules are, settable on a running board.
TRIGGER_RULE_CASES: tuple[tuple[str, bool], ...] = (
    ("trackCfg impact minPoints 3", True),
    ("trackCfg impact minPoints 8", True),
    ("trackCfg impact minPoints 2", False),
    ("trackCfg impact minPoints 9", False),
    ("trackCfg impact minPoints 3.5", False),
    ("trackCfg impact minPoints", False),
    ("trackCfg leave 0", True),
    ("trackCfg leave 3 2 1.5 4", True),
    ("trackCfg leave 8 2 8 100", True),
    ("trackCfg leave", False),
    ("trackCfg leave 9", False),
    ("trackCfg leave 1 2", False),
    ("trackCfg leave 3 3", False),
    ("trackCfg leave 3 2 0.1", False),
    ("trackCfg leave 3 2 1.5 101", False),
    ("trackCfg leave 3 2 1.5 4 1", False),
)
TRIGGER_RULE_DEFAULTS = ("trackCfg impact minPoints 0", "trackCfg leave default")


def _rules_in_force(ctx: Context) -> dict[str, str]:
    """The fire rules' settings ``triggerLog track`` prints on its impact and leave lines."""
    rules: dict[str, str] = {}
    for line in cli(ctx, "triggerLog track", 3.0).splitlines():
        text = line.strip()
        if text.startswith(("range impact ", "leave ")):
            rules.update(_fields(text))
    return rules


def _check_trigger_rules(ctx: Context) -> CheckResult:
    """The settings validate, show in ``triggerLog track``, and go back to the defaults."""
    name = "trigger/fire rule settings validate and read back"
    if "Done" not in cli(ctx, TRIGGER_RULE_DEFAULTS[1]):
        return skipped(name, "firmware has no trackCfg leave (before 1.1.0)")
    try:
        result = _run_validation_table(ctx, name, TRIGGER_RULE_CASES)
        if result.status != "PASS":
            return result
        cli(ctx, "trackCfg impact minPoints 3")
        cli(ctx, "trackCfg leave 0")
        relaxed = _rules_in_force(ctx)
        if relaxed.get("minPoints") != "3" or relaxed.get("confirmFrames") != "0":
            return failed(name, f"set 3 points and 0 frames, the board reports {relaxed}")
    finally:
        restored = [cli(ctx, line) for line in TRIGGER_RULE_DEFAULTS]
    if not all("Done" in reply for reply in restored):
        return failed(name, "the defaults were refused")
    defaults = _rules_in_force(ctx)
    if defaults.get("minPoints") == "3" or defaults.get("confirmFrames") == "0":
        return failed(name, f"the defaults did not come back: {defaults}")
    return passed(
        name,
        f"{len(TRIGGER_RULE_CASES)} lines behaved; defaults minPoints={defaults.get('minPoints')} "
        f"confirm={defaults.get('confirmHits')}/{defaults.get('confirmFrames')}",
    )


def trigger_section() -> Section:
    """Self-trigger lifecycle and observability without a swing."""
    return Section(
        "trigger",
        "active",
        (
            Check("trigger/fresh session untriggered", _check_fresh_session),
            Check("trigger/triggerCfg validation", _check_trigger_cfg_validation),
            Check("trigger/arming starts the detector", _check_arming),
            Check("trigger/triggerCfg 0 0 0 disarms", _check_disarm),
            Check("trigger/debugCfg streams parsable lines", _check_debug_cfg),
            Check("trigger/debug lines only change on phase change", _check_debug_change_only),
            Check("trigger/floor measurement", _check_floor),
            Check("trigger/reconfigure clears a previous arm", _check_reconfigure_clears_arm),
            Check("trigger/triggerLog prints the floor and configuration", _check_trigger_log),
            Check("trigger/fire rule settings validate and read back", _check_trigger_rules),
        ),
    )


READBACK_LIMIT_S = 1.0  # docs/iwr6843/verify.md: readback latency must stay under 1.0 s per shot


@dataclass
class _SwingState:
    threshold: float | None = None  # floor x snr, for the report and the host replay
    armed: bool = False
    last_dump: bytes | None = None
    fired: bool = False


def wait_for_notice(ctx: Context, timeout_s: float, poll_s: float = 0.5) -> float | None:
    """Seconds until ``Triggered`` arrives, polling ``stats`` so the notice must survive a reply.

    Two ways to see it, because the notice can be split across the listener and
    a polled reply: hand our partial tail back to the driver before each poll so
    ``cmd`` can rejoin the halves (the driver keeps its own tail, and only it
    knows the right order), and read ``latched`` out of the polled reply — a
    latch is the notice, whatever happened to the text.
    """
    started = ctx.clock()
    pending = b""
    last_poll = started
    while ctx.clock() - started < timeout_s:
        found, pending = ctx.radar.wait_trigger_notice(pending)
        if found:
            return ctx.clock() - started
        if ctx.clock() - last_poll >= poll_s:
            ctx.radar._remember_trigger_notice(pending)  # pylint: disable=protected-access
            pending = b""
            reply = ctx.radar.cmd("stats", 2.0)  # cmd() keeps a notice it reads for the listener
            last_poll = ctx.clock()
            if parse_snapshot(reply).latched == 1:
                return ctx.clock() - started
        else:
            ctx.sleep(0.01)
    return None


def _arm_for_swing(ctx: Context, state: _SwingState) -> str | None:
    """Arm once; return an error string instead of arming when the lane is not empty."""
    if state.armed:
        return None
    reply = cli(ctx, arm_command(ctx))
    if "Done" not in reply:
        return f"arm rejected: {reply.strip()[:60]!r}"
    # The firmware owns the floor and reports it as tee= once armed; the
    # threshold is read from that at the watching check. The trace is
    # emptied so its first entries are the swing's.
    try:
        ctx.radar.clear_trigger_trace()
    except RuntimeError:
        pass  # firmware without the trace still runs the swing checks
    cli(ctx, track_config_command(ctx.config))
    state.armed = True
    return None


def _swing_checks(shot: int, state: _SwingState) -> tuple[Check, ...]:
    prefix = f"trigger-swing/shot {shot}"

    def ball_on_tee(ctx: Context) -> CheckResult:
        name = f"{prefix}: ball on tee reaches watching"
        problem = _arm_for_swing(ctx, state)
        if problem:
            return failed(name, problem)
        state.fired = False
        ctx.prompt(f"Shot {shot}: place a ball on the tee, then press Enter.")
        latest: dict[str, StatsSnapshot] = {}

        def watching() -> bool:
            latest["snap"] = stats_snapshot(ctx)
            return latest["snap"].phase == "watching" or latest["snap"].latched == 1

        settled = wait_until(ctx, watching, ctx.wait_s, poll_s=0.2)
        if latest["snap"].latched == 1:
            # Placing the ball fired the trigger: a hand reaching the tee
            # was taken for a club. Keep the evidence, thaw the ring.
            report_evidence(ctx, "fired while the ball was being placed")
            _disarm(ctx)
            state.armed = False
            return failed(
                name, f"fired while the ball was being placed: {_trig_state(latest['snap'])}"
            )
        if not settled:
            return failed(name, _trig_state(latest["snap"]))
        state.threshold = (latest["snap"].tee or 0) * ctx.snr
        return passed(
            name,
            f"tee bin {_tee_bin(ctx)} (expected {expected_tee_bin(ctx)}"
            f"{', observed' if ctx.observed_tee_bin is not None else ', not observed'}) "
            f"floor={latest['snap'].tee} threshold={state.threshold:.0f} at snr {ctx.snr:g} "
            f"{_trig_state(latest['snap'])}",
        )

    def swing_fires(ctx: Context) -> CheckResult:
        name = f"{prefix}: swing fires the trigger"
        if not state.armed:
            return skipped(name, "not armed")
        before = stats_snapshot(ctx)
        ctx.prompt(f"Shot {shot}: swing now. Waiting up to {ctx.swing_wait_s:.0f} s.")
        try:
            waited = wait_for_notice(ctx, ctx.swing_wait_s)
        except KeyboardInterrupt:
            # Cleanup disarms, which clears the log and trace: show them now.
            evidence = detector_evidence(ctx)
            ctx.out("  detector evidence (interrupted while waiting):")
            for line in evidence or ["(none: firmware without triggerLog)"]:
                ctx.out(f"    {line}")
            report_diagnosis(ctx, evidence)
            raise
        if waited is None:
            evidence = detector_evidence(ctx)
            ctx.out(f"  detector evidence (no Triggered within {ctx.swing_wait_s:.0f} s):")
            for line in evidence or ["(none: firmware without triggerLog)"]:
                ctx.out(f"    {line}")
            report_diagnosis(ctx, evidence)
            return failed(name, f"no Triggered within {ctx.swing_wait_s:.0f} s")
        notice_at = ctx.clock()
        latest: dict[str, StatsSnapshot] = {}

        def frozen() -> bool:
            latest["snap"] = stats_snapshot(ctx)
            snap = latest["snap"]
            return snap.latched == 1 and snap.freeze_done == snap.freeze_req

        settled = wait_until(ctx, frozen, ctx.wait_s, poll_s=0.05)
        snap = latest["snap"]
        problems = []
        if snap.latched != 1 or snap.phase != "fired":
            problems.append(_trig_state(snap))
        if before.freeze_req is not None and snap.freeze_req != before.freeze_req + 1:
            problems.append(f"freeze_req {before.freeze_req} -> {snap.freeze_req}")
        if not settled:
            problems.append(f"freeze_done={snap.freeze_done} != freeze_req={snap.freeze_req}")
        if problems:
            return failed(name, "; ".join(problems))
        state.fired = True
        report_shot(ctx)
        return passed(
            name, f"notice after {waited:.1f} s, latched {ctx.clock() - notice_at:.3f} s later"
        )

    def reads_back(ctx: Context) -> CheckResult:
        name = f"{prefix}: frozen ring reads back"
        if not state.fired:
            return skipped(name, "no fire to read back")
        plan = stats_snapshot(ctx)
        started = ctx.clock()
        tracked = ctx.radar.read_tracked()
        if tracked is not None:
            raw = tracked[0]
        else:
            capture = ctx.radar.read_sparse(
                lambda summary: SparsePlan(
                    cells=tuple(_every_cell(summary)[1:]), noise_cells=(_every_cell(summary)[0],)
                )
            )
            if capture is None:
                return failed(name, "both l3track and l3sparse refused")
            raw = capture.raw
        # The judged window is the wire transfer only (read_tracked/read_sparse),
        # not host-side parsing below, so a slow parser can't mask a hung radio
        # link or, conversely, get blamed for one.
        read_done = ctx.clock()
        state.last_dump = raw
        meta = parse_header(raw)
        elapsed = ctx.clock() - started
        wire_elapsed = read_done - started
        want_frames = _plan_frames(plan)
        problems = []
        if wire_elapsed >= READBACK_LIMIT_S:
            problems.append(f"readback {wire_elapsed:.2f} s >= {READBACK_LIMIT_S:.1f} s")
        if meta["n_frames"] != want_frames:
            problems.append(f"n_frames={meta['n_frames']} want {want_frames}")
        if (
            plan.pre_seen is not None
            and plan.plan_pre is not None
            and plan.pre_seen < plan.plan_pre
        ):
            problems.append(f"pre_seen={plan.pre_seen} < plan {plan.plan_pre}")
        if problems:
            return failed(name, "; ".join(problems))
        return passed(
            name,
            f"{len(raw)} bytes via {'l3track' if tracked else 'l3sparse'} "
            f"in {elapsed:.2f} s (wire {read_done - started:.2f} s)",
        )

    def replay_agrees(ctx: Context) -> CheckResult:
        """The same C detector the board ran, over the ring it froze, armed as the board was.

        The board was armed on ``_tee_bin(ctx)`` (where ball-detect saw the
        ball when it ran), so the replay is too: a replay on the computed
        bin watched a different stretch of air and disagreed with every
        swing. The floor is learned from the ring's own first frames, so a
        fire is expected near the plan's pre/post boundary, not at the same
        frame number the board logged.
        """
        name = f"{prefix}: host replay agrees"
        if state.last_dump is None:
            return skipped(name, "no ring to replay")
        raw, state.last_dump = state.last_dump, None
        config = ReplayConfig(tee_bin=_tee_bin(ctx), snr=ctx.snr, stop_at_fire=True)
        try:
            result = replay_dump(raw, config)
        except ValueError as exc:
            return failed(name, str(exc))
        except RuntimeError as exc:
            # No host C compiler: the firmware modules cannot be built here.
            return skipped(name, str(exc))
        frames = len(result.frames)
        armed = f"armed on bin {config.tee_bin} at snr {ctx.snr:g}"
        if result.fired_frame is None:
            return failed(name, f"host club track did not fire over {frames} frames ({armed})")
        return passed(
            name, f"host club track fired at frame {result.fired_frame} of {frames} ({armed})"
        )

    def rearmed(ctx: Context) -> CheckResult:
        name = f"{prefix}: rearmed"
        if not state.fired:
            return skipped(name, "no fire to rearm from")
        first = stats_snapshot(ctx)
        ctx.sleep(0.2)
        second = stats_snapshot(ctx)
        problems = []
        if second.latched != 0:
            problems.append(f"latched={second.latched}")
        if second.enabled != 1:
            problems.append(f"enabled={second.enabled}")
        if first.frames is None or second.frames is None or second.frames <= first.frames:
            problems.append(f"frames {first.frames} -> {second.frames}")
        if problems:
            return failed(name, "; ".join(problems))
        return passed(name, _trig_state(second))

    return (
        Check(f"{prefix}: ball on tee reaches watching", ball_on_tee, needs_swing=True),
        Check(f"{prefix}: swing fires the trigger", swing_fires, needs_swing=True),
        Check(f"{prefix}: frozen ring reads back", reads_back, needs_swing=True),
        Check(f"{prefix}: host replay agrees", replay_agrees, needs_swing=True),
        Check(f"{prefix}: rearmed", rearmed, needs_swing=True),
    )


def _latched_cleared(state: _SwingState) -> Check:
    name = "trigger-swing/latched session is cleared by reconfigure"

    def run(ctx: Context) -> CheckResult:
        if not state.armed:
            return skipped(name, "not armed")
        ctx.prompt("One more swing, which will NOT be read back. Place the ball, swing, then wait.")
        if wait_for_notice(ctx, ctx.wait_s) is None:
            return failed(name, f"no Triggered within {ctx.wait_s:.0f} s")
        load_config(ctx, ctx.config)
        snap = stats_snapshot(ctx)
        if (snap.latched, snap.enabled, snap.phase) != (0, 0, "off"):
            return failed(name, _trig_state(snap))
        return passed(name, _trig_state(snap))

    return Check(name, run, needs_swing=True)


@dataclass
class _BallState:
    baseline: dict[int, float] | None = None
    scan_first: int = 0
    scan_count: int = 0
    window_start: int = 0
    detector: bool = False  # the firmware accepted "ball cfg 1 0"


def _scan_region(ctx: Context) -> tuple[int, int, int]:
    """(first global bin, count, window start) from the expected tee out to the far search edge.

    Bins closer than ``--tee-m`` are not searched. On a raised mat those bins
    are the player, and a ball sits at the tee or farther.
    """
    summary = read_capture_config(ctx.config)
    if summary.first_window_start is None or summary.first_window_bins is None:
        raise ValueError(f"{ctx.config} has no phaseCaptureCfg")
    expected = expected_tee_bin(ctx)
    first = max(summary.first_window_start, expected)
    last = min(
        summary.first_window_start + summary.first_window_bins - 1,
        expected + DEFAULT_SEARCH_HALF_WIDTH,
    )
    return first, last - first + 1, summary.first_window_start


def _averaged_scan(ctx: Context, first: int, count: int) -> dict[int, float]:
    scans = []
    for _ in range(DEFAULT_SCANS):
        scans.append(parse_tee_scan(cli(ctx, f"ball scan {first} {count}", 4.0)))
    return average_scans(scans)


def ball_detect_section() -> Section:
    """Prove the radar sees a ball at the tee, and where, before any swing is judged.

    An empty-tee baseline and an occupied scan are compared bin by bin near
    the expected tee bin. Passing hands the observed bin to the swing checks.
    """
    state = _BallState()

    def baseline(ctx: Context) -> CheckResult:
        name = "ball-detect/empty tee baseline"
        state.scan_first, state.scan_count, state.window_start = _scan_region(ctx)
        ctx.prompt("Remove the ball from the tee, then press Enter.")
        # The firmware's own detector learns its background from the same
        # empty tee; its lock is compared with the scan later.
        state.detector = "Done" in cli(ctx, "ball cfg 1 0")
        state.baseline = _averaged_scan(ctx, state.scan_first, state.scan_count)
        expected = expected_tee_bin(ctx)
        at_tee = state.baseline.get(expected)
        return passed(
            name,
            f"{DEFAULT_SCANS} scans of bins {state.scan_first}-"
            f"{state.scan_first + state.scan_count - 1}, expected bin {expected} "
            f"reads {at_tee:.0f}"
            if at_tee is not None
            else f"{DEFAULT_SCANS} scans",
        )

    def stationary(ctx: Context) -> CheckResult:
        name = "ball-detect/stationary return"
        if state.baseline is None:
            return skipped(name, "no baseline")
        ctx.prompt(f"Place a ball on the tee at {ctx.tee_m:.3f} m, then press Enter.")
        occupied = _averaged_scan(ctx, state.scan_first, state.scan_count)
        expected = expected_tee_bin(ctx)
        found = detect_ball(state.baseline, occupied, expected)
        setup = classify_setup(
            bin_range_m(found.detected_bin), radar_minus_tape_m=_bench_radar_minus_tape_m(ctx)
        )
        detail = (
            f"expected={ctx.tee_m:.3f}m expected_bin={expected} detected_bin={found.detected_bin} "
            f"detected_range={setup.range_m:.2f}m "
            f"baseline={found.baseline:.0f} occupied={found.occupied:.0f} ratio={found.ratio:.2f}x "
            f"(searched bins {found.search_bins[0]}-{found.search_bins[1]}) "
            f"setup={setup.label}: {setup.message}"
        )
        ctx.ball_detection = found
        if found.ratio < DEFAULT_MIN_RATIO:
            return failed(name, f"no clear ball return: {detail}")
        ctx.observed_tee_bin = found.detected_bin
        return passed(name, detail)

    def detector_locks(ctx: Context) -> CheckResult:
        """The firmware's appearance detector agrees with the scan, then is turned off."""
        name = "ball-detect/firmware detector locks on the placed ball"
        if not state.detector:
            return skipped(name, "ball cfg not accepted by this firmware")
        if ctx.observed_tee_bin is None:
            cli(ctx, "ball cfg 0 0")
            return skipped(name, "no scan-detected ball to compare with")
        latest: dict[str, str] = {}

        def locked() -> bool:
            latest["reply"] = cli(ctx, "ball status")
            try:
                return parse_ball_status(latest["reply"]).locked
            except ValueError:
                return False

        settled = wait_until(ctx, locked, min(ctx.wait_s, 5.0), poll_s=0.2)
        cli(ctx, "ball cfg 0 0")
        try:
            status = parse_ball_status(latest["reply"])
        except ValueError:
            return failed(name, f"no ball status line: {latest['reply'].strip()[:60]!r}")
        if not settled:
            return failed(name, f"detector state={status.state} while a ball sits on the tee")
        offset = (status.bin or 0) - ctx.observed_tee_bin
        detail = (
            f"firmware bin={status.bin} ratio={status.ratio:.2f}x, scan bin={ctx.observed_tee_bin} "
            f"(offset {offset:+d}), range={bin_range_m(status.bin or 0):.2f}m"
        )
        if abs(offset) > 1:
            return failed(name, f"detector and scan disagree: {detail}")
        return passed(name, detail)

    return Section(
        "ball-detect",
        "active",
        (
            Check("ball-detect/empty tee baseline", baseline, needs_ball=True),
            Check("ball-detect/stationary return", stationary, needs_ball=True),
            Check(
                "ball-detect/firmware detector locks on the placed ball",
                detector_locks,
                needs_ball=True,
            ),
        ),
    )


def swing_section(shots: int) -> Section:
    """Real swings: fire, read back, host agreement, rearm; then a latched reconfigure."""
    state = _SwingState()
    checks: list[Check] = []
    for shot in range(1, shots + 1):
        checks.extend(_swing_checks(shot, state))
    checks.append(_latched_cleared(state))
    return Section("trigger-swing", "active", tuple(checks))


def _check_solve(_ctx: Context) -> CheckResult:
    return skipped("solve/on-chip solve", "no CLI entry point in this firmware image")


def solve_section() -> Section:
    """The DSS solve ships in the image but the MSS exposes no command for it yet."""
    return Section("solve", "any", (Check("solve/on-chip solve", _check_solve),))


# Every firmware CLI command some check sends; test_every_registered_firmware_cli_command_has_a_check
# compares this with the CLI table in firmware/iwr6843/l3_dump.c.
COMMANDS_COVERED = frozenset(
    {
        "sensorStart",  # through IWR6843Radar.send_config
        "sensorStop",
        "l3dump",
        "stats",
        "captureCfg",
        "phaseCaptureCfg",
        "captureFormat",
        "iq8Scale",
        "l3sparse",
        "triggerCfg",
        "l3track",
        "trackCfg",
        "debugCfg",
        "l3release",
        "triggerLog",
        "ball",
    }
)


def default_profiles() -> tuple[str, ...]:
    """Every shipped IWR6843 capture profile as a repo-relative path, sorted."""
    root = Path(__file__).resolve().parents[3]  # src/openflight/iwr6843 -> repo root
    return tuple(f"config/{path.name}" for path in sorted((root / "config").glob("iwr6843_*.cfg")))


def build_sections(profiles: tuple[str, ...], shots: int) -> tuple[Section, ...]:
    """The full catalogue in run order."""
    return (
        lifecycle_section(),
        profiles_section(profiles),
        readback_section(),
        trigger_section(),
        ball_detect_section(),
        swing_section(shots),
        solve_section(),
    )
