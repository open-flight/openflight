"""Self-trigger settings the Pi, the replay and the viewer share.

The board's self-trigger fires on the club track's range-only impact
(``firmware/iwr6843/l3_impact.c``); ``firmware_replay`` replays it. What is
left here is what the host needs around it: the ``triggerCfg`` and tracker
defaults the Pi sends, and the empty-lane floor sample the monitor takes when
it arms. The host ball-leave detector that once replayed an older firmware
trigger was removed on 2026-09-30.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from openflight.iwr6843.calibration import DEFAULT_TEE_RANGE_M

# The ``triggerCfg`` values the replay and the dump viewer start from. The bin
# is the kiosk's aim before the tape-bin aim (trigger_aim.py, #386) for the
# stock setup: tee 1.575 m from the enclosure front, bin 34 at the array,
# watched two bins short. The kiosk itself now sends trigger_aim's tape bin.
FIRMWARE_TRIGGER_DEFAULT_BIN = 32
FIRMWARE_TRIGGER_DEFAULT_SNR = 1.0
# The ball tracker's own snr on the board (l3_ball_track_cfg_defaults), which
# "trackCfg ballSnr 0" restores.
FIRMWARE_BALL_DEFAULT_SNR = 2.5
# The tee band's width the Pi sends by default ("trackCfg impactFit"):
# l3_impact_fit_cfg_defaults', the ridge on the 2026-09-28 capture. 0: off.
TEE_BAND_DEFAULT_BINS = 6.0
# "trackCfg ballSnr"'s limit (L3_BALL_SNR_MAX in l3_dump.c).
BALL_SNR_MAX = 1.0e6
# "trackCfg impact minPoints"'s limits (l3_impact.h): the club points the
# range rules need. 3 is the rule before firmware 1.0.7.
CLUB_MIN_POINTS_RANGE = (3, 8)
# "trackCfg leave"'s limits (l3_leave.h, l3_leave_cfg_confirm), in the order
# the command takes them: frames looked at after the ball's step (0 fires on
# the step, the rule before firmware 1.0.7), frames of those that must hold
# the ball, bins it may lie beside its line, and its level over the median.
LEAVE_CONFIRM_NAMES = ("frames", "hits", "bins", "snr")
LEAVE_CONFIRM_RANGES = ((0, 8), (0, 2), (0.25, 8.0), (1.0, 100.0))


def check_ball_snr(snr: float) -> float:
    """The ball tracker's snr as ``trackCfg ballSnr`` accepts it: 1..1e6.

    Below 1 every bin would be a target; ``not`` in the test also refuses NaN.
    """
    if not 1.0 <= snr <= BALL_SNR_MAX:
        raise ValueError(f"ball snr must be 1..{BALL_SNR_MAX:g}, got {snr}")
    return float(snr)


def check_club_min_points(points: float) -> int:
    """The club points the range rules need, as ``trackCfg impact minPoints`` takes them."""
    low, high = CLUB_MIN_POINTS_RANGE
    if not low <= points <= high or points != int(points):
        raise ValueError(f"club points must be a whole number {low}..{high}, got {points}")
    return int(points)


def check_leave_confirm(values: Sequence[float]) -> tuple[float, ...]:
    """The ball-leave rule's confirmation as ``trackCfg leave`` takes it.

    One to four values in the order of LEAVE_CONFIRM_NAMES; the board fills
    those left out with its defaults. Frames and hits are whole numbers, and
    hits is no more than frames. ``not`` in the tests also refuses NaN.
    """
    values = tuple(values)
    if not 1 <= len(values) <= len(LEAVE_CONFIRM_NAMES):
        raise ValueError(
            f"leave confirmation must be 1..{len(LEAVE_CONFIRM_NAMES)} values "
            f"({' '.join(LEAVE_CONFIRM_NAMES)}), got {len(values)}"
        )
    checked: list[float] = []
    for name, (low, high), value in zip(LEAVE_CONFIRM_NAMES, LEAVE_CONFIRM_RANGES, values):
        whole = isinstance(low, int)
        if not low <= value <= high or (whole and value != int(value)):
            kind = "a whole number " if whole else ""
            raise ValueError(
                f"leave confirmation {name} must be {kind}{low:g}..{high:g}, got {value}"
            )
        checked.append(int(value) if whole else float(value))
    if len(checked) >= 2 and checked[1] > checked[0]:
        raise ValueError(
            f"leave confirmation hits must be no more than frames, "
            f"got {checked[1]:g} of {checked[0]:g}"
        )
    return tuple(checked)


# Wide 24-frame profile; replay reads the real period from the dump header.
DEFAULT_FRAME_PERIOD_S = 0.003
FLOOR_PERCENTILE = 95.0
# Empty-lane tee power moves by about this much over a couple of seconds.
FLOOR_MARGIN = 1.5
FLOOR_MIN_SAMPLES = 8
FLOOR_SAMPLE_S = 2.0
FLOOR_PAUSE_S = 0.05


def tee_power_from_stats(text: str) -> float | None:
    """Tee residual from a stats ``trig`` line, or None when that line is absent."""
    latest: float | None = None
    for line in text.splitlines():
        marker = line.find("trig ")
        if marker < 0:
            continue
        for token in line[marker:].split():
            if not token.startswith("tee="):
                continue
            try:
                latest = float(token.split("=", 1)[1])
            except ValueError:
                continue
    return latest


def level_above_floor(samples: list[float]) -> tuple[float, float]:
    """Return ``(p95 floor, armed level)`` from empty-lane tee samples."""
    values = [float(sample) for sample in samples if math.isfinite(sample) and sample > 0.0]
    if len(values) < FLOOR_MIN_SAMPLES:
        raise ValueError(f"need at least {FLOOR_MIN_SAMPLES} background samples, got {len(values)}")
    floor = float(np.percentile(values, FLOOR_PERCENTILE))
    if not math.isfinite(floor) or floor <= 0.0:
        raise ValueError(f"background floor must be > 0, got {floor}")
    return floor, floor * FLOOR_MARGIN


__all__ = [
    "BALL_SNR_MAX",
    "CLUB_MIN_POINTS_RANGE",
    "DEFAULT_FRAME_PERIOD_S",
    "DEFAULT_TEE_RANGE_M",
    "FIRMWARE_BALL_DEFAULT_SNR",
    "FIRMWARE_TRIGGER_DEFAULT_BIN",
    "FIRMWARE_TRIGGER_DEFAULT_SNR",
    "FLOOR_MARGIN",
    "FLOOR_MIN_SAMPLES",
    "FLOOR_PAUSE_S",
    "FLOOR_PERCENTILE",
    "FLOOR_SAMPLE_S",
    "LEAVE_CONFIRM_NAMES",
    "LEAVE_CONFIRM_RANGES",
    "TEE_BAND_DEFAULT_BINS",
    "check_ball_snr",
    "check_club_min_points",
    "check_leave_confirm",
    "level_above_floor",
    "tee_power_from_stats",
]
