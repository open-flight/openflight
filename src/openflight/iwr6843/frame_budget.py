"""How much of a frame the self-trigger's detect work takes on the board (#488).

``triggerLog perf`` prints each stage's cost, ``triggerLog timing`` the two
deadlines and ``stats`` the frames the board lost. One run per ball-detector
mode (off, on, follow), read after real swings, says whether the detector
takes the trigger's time (#428) and which stage costs most (#489). This
module parses the per-stage lines, holds one mode's readings and judges the
three together; ``scripts/hardware-test/iwr6843_frame_budget.py`` runs it.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable

from .dsp_link import (
    DetectCoreStatus,
    DetectHealth,
    DetectTiming,
    DspLinkError,
    parse_detect_core,
    parse_detect_health,
    parse_detect_timing,
)
from .firmware_checks import parse_stats

# The ball detector's modes, as ``--iwr6843-ball-detector`` names them, in
# the order they are run: off is the baseline the other two are judged against.
MODES = ("off", "on", "follow")

# Stages the frame total leaves out (l3_profile_frame_us): dspwait is inside
# residual, reconstruct runs once a shot.
OUTSIDE_TOTAL = ("dspwait", "reconstruct")

_STAGE = re.compile(
    r"^perf (?P<name>[a-z]+) n=(?P<n>\d+) last=(?P<last>\d+) "
    r"mean=(?P<mean>\d+)(?P<floor>\+?) max=(?P<max>\d+)\s*$",
    re.MULTILINE,
)
_SUMMARY = re.compile(
    r"^perf frames=(?P<frames>\d+) total=(?P<total>\d+)us clock=(?P<clock>\d+)\s*$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class StageTime:
    """One ``perf <stage>`` line, microseconds. ``mean_is_floor``: the
    board's sum overflowed, so the true mean is at least this."""

    count: int
    last_us: int
    mean_us: int
    max_us: int
    mean_is_floor: bool = False


@dataclass(frozen=True)
class ModeReading:  # pylint: disable=too-many-instance-attributes
    """What the board reported after one mode's run."""

    mode: str
    fired: int
    restarts: int
    frames: int | None
    total_us: int | None
    stages: dict[str, StageTime]
    timing: DetectTiming | None
    health: DetectHealth | None
    core: DetectCoreStatus | None
    hwa_missed: int | None

    @property
    def budget_us(self) -> int | None:
        """The frame interval, from the board's timing summary."""
        return None if self.timing is None else self.timing.budget_us

    @property
    def spare_us(self) -> int | None:
        """The frame interval less the stages' mean total (negative: over)."""
        if self.total_us is None or self.budget_us is None:
            return None
        return self.budget_us - self.total_us

    @property
    def late(self) -> int | None:
        """Frames that ran past a deadline or were lost: service over the
        interval, a ring slot reused before it was decided, and the frames
        the detect task dropped or found stale. None without the lines."""
        if self.timing is None or self.health is None:
            return None
        return (
            self.timing.over_budget
            + self.timing.margin_negative
            + self.health.dropped
            + self.health.stale
            + self.health.stale_read
        )


def parse_perf_stages(text: str) -> dict[str, StageTime]:
    """Every ``perf <stage> n= last= mean= max=`` line of ``triggerLog perf``."""
    return {
        match.group("name"): StageTime(
            count=int(match.group("n")),
            last_us=int(match.group("last")),
            mean_us=int(match.group("mean")),
            max_us=int(match.group("max")),
            mean_is_floor=match.group("floor") == "+",
        )
        for match in _STAGE.finditer(text)
    }


def parse_perf_total(text: str) -> tuple[int, int] | None:
    """(frames, the stages' mean total in us) of ``triggerLog perf``; None
    when the image prints no total."""
    match = _SUMMARY.search(text)
    if match is None:
        return None
    return int(match.group("frames")), int(match.group("total"))


def reading(  # pylint: disable=too-many-arguments
    mode: str, *, perf: str, timing: str, stats: str, fired: int = 0, restarts: int = 0
) -> ModeReading:
    """One mode's replies as a reading. A line the board did not print
    leaves its field None: nothing is assumed."""
    total = parse_perf_total(perf)
    try:
        core = parse_detect_core(perf)
    except DspLinkError:
        core = None
    try:
        detect_timing = parse_detect_timing(timing)
    except DspLinkError:
        detect_timing = None
    return ModeReading(
        mode=mode,
        fired=fired,
        restarts=restarts,
        frames=None if total is None else total[0],
        total_us=None if total is None else total[1],
        stages=parse_perf_stages(perf),
        timing=detect_timing,
        health=parse_detect_health(stats),
        core=core,
        hwa_missed=parse_stats(stats).get("hwa_missed"),
    )


def hold(
    radar,
    seconds: float,
    restart: Callable[[], None],
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[int, int]:
    """Let the detector run for ``seconds``, releasing the freeze after each
    swing it fires on, as the kiosk does: fired, the board scores nothing
    more until released. A board found stopped and not latched is restarted
    with ``restart()``. Returns (fired, restarts)."""
    fired = restarts = 0
    end = clock() + seconds
    while clock() < end:
        sleep(1.0)
        stats = radar.stats()
        if "latched=1" in stats:
            radar.release_sparse_freeze()
            fired += 1
        elif re.search(r"\bactive=0\b", stats):
            restart()
            restarts += 1
    return fired, restarts


def measure(  # pylint: disable=too-many-arguments
    radar,
    mode: str,
    seconds: float,
    start: Callable[[], None],
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[ModeReading, dict[str, str]]:
    """Run one mode: ``start()`` restarts the sensor and arms the trigger
    (the board's timing starts over with it), the ball detector is set, the
    operator swings for ``seconds``, then the three replies are read.
    Returns the reading and the raw replies by command."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")

    def restart() -> None:
        start()
        radar.configure_ball(mode != "off", mode == "follow")

    restart()
    fired, restarts = hold(radar, seconds, restart, sleep=sleep, clock=clock)
    raw = {
        "triggerLog perf": radar.cmd("triggerLog perf", 2.0),
        "triggerLog timing": radar.cmd("triggerLog timing", 2.0),
        "stats": radar.stats(),
    }
    return (
        reading(
            mode,
            perf=raw["triggerLog perf"],
            timing=raw["triggerLog timing"],
            stats=raw["stats"],
            fired=fired,
            restarts=restarts,
        ),
        raw,
    )


def _cell(value: int | None, unit: str = "") -> str:
    return "-" if value is None else f"{value}{unit}"


def format_table(readings: list[ModeReading]) -> list[str]:
    """The comparison, one column a mode: the frame's mean total and what is
    left of the interval, each stage's mean/max, the deadlines and the
    frames lost."""
    if not readings:
        return ["no readings"]
    width = 14
    head = f"{'':<22}" + "".join(f"{r.mode:>{width}}" for r in readings)
    lines = [head]

    def row(label: str, cells: list[str]) -> None:
        lines.append(f"{label:<22}" + "".join(f"{cell:>{width}}" for cell in cells))

    row("swings fired on", [str(r.fired) for r in readings])
    row("frames profiled", [_cell(r.frames) for r in readings])
    row("frame interval us", [_cell(r.budget_us) for r in readings])
    row("stages mean total us", [_cell(r.total_us) for r in readings])
    row("left of the frame us", [_cell(r.spare_us) for r in readings])
    names: list[str] = []
    for r in readings:
        names += [name for name in r.stages if name not in names]
    for name in names:
        cells = []
        for r in readings:
            stage = r.stages.get(name)
            if stage is None or stage.count == 0:
                cells.append("-")
            else:
                floor = "+" if stage.mean_is_floor else ""
                cells.append(f"{stage.mean_us}{floor}/{stage.max_us}")
        outside = " (not in total)" if name in OUTSIDE_TOTAL else ""
        row(f"  {name} mean/max{outside}"[:22], cells)

    def stat(r: ModeReading, name: str) -> str:
        entry = None if r.timing is None else r.timing.stats.get(name)
        return "-" if entry is None else f"{entry.mean}/{entry.max}"

    row("service mean/max us", [stat(r, "service") for r in readings])
    row("latency mean/max us", [stat(r, "latency") for r in readings])
    row(
        "over the interval",
        [_cell(None if r.timing is None else r.timing.over_budget) for r in readings],
    )
    row(
        "margin_min_us",
        [_cell(None if r.timing is None else r.timing.margin_min_us) for r in readings],
    )
    row(
        "margin_negative",
        [_cell(None if r.timing is None else r.timing.margin_negative) for r in readings],
    )
    row("dropped", [_cell(None if r.health is None else r.health.dropped) for r in readings])
    row("stale", [_cell(None if r.health is None else r.health.stale) for r in readings])
    row("stale_read", [_cell(None if r.health is None else r.health.stale_read) for r in readings])
    row("hwa_missed", [_cell(r.hwa_missed) for r in readings])
    row("scored on the DSS", [_cell(None if r.core is None else r.core.dss) for r in readings])
    row("scored on the MSS", [_cell(None if r.core is None else r.core.mss) for r in readings])
    row("DSS fallbacks", [_cell(None if r.core is None else r.core.fallbacks) for r in readings])
    row(
        "not DSS-eligible", [_cell(None if r.core is None else r.core.ineligible) for r in readings]
    )
    row("late or lost frames", [_cell(r.late) for r in readings])
    return lines


def verdict(readings: list[ModeReading]) -> tuple[str, str]:
    """(code, sentence) for #428 from the three modes.

    ``incomplete``: a mode is missing or printed no timing or health line.
    ``detector_takes_time``: no late or lost frame with the detector off,
    some with it on or following. ``late_in_every_mode``: frames are late
    with the detector off too, so the detector is not the only cause.
    ``fits``: no late or lost frame in any mode.
    """
    by_mode = {r.mode: r for r in readings}
    missing = [mode for mode in MODES if mode not in by_mode or by_mode[mode].late is None]
    if missing:
        return "incomplete", f"no timing or detect line for: {', '.join(missing)}"
    late = {mode: by_mode[mode].late for mode in MODES}
    summary = ", ".join(f"{mode} {late[mode]}" for mode in MODES)
    if late["off"] == 0 and (late["on"] or late["follow"]):
        return (
            "detector_takes_time",
            f"late or lost frames only with the ball detector running ({summary})",
        )
    if late["off"]:
        return (
            "late_in_every_mode",
            f"frames are late or lost with the ball detector off too ({summary})",
        )
    return "fits", f"no late or lost frame in any mode ({summary})"
