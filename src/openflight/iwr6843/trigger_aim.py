"""Where the self-trigger aims, and why (#386).

The tape measures the tee from the enclosure front. The radar sees the
resting ball further out: the array sits ``array_depth_m`` behind the front,
the board reports ranges ``range_bias_m`` long (the calibration's
``range_bias_const_m``), and what remains is this rig's ``range_correction_m``,
measured with ``scripts/analysis/tee_range_offset.py``. On two rigs (Max
2026-12-03, Mathijs 2026-12-04) the ball sat about 0.10 m (2 bins) past
tape + array depth, of which the range bias explains 0.066 m.

The trigger aims at the tape bin, ``round((tape + depth + bias + correction)
/ bin)``, with no offset unless a flag asks. A rig that has not measured its
correction gets ``UNMEASURED_RANGE_CORRECTION_M``, the leftover those two rigs
showed, so the aim still lands on the ball. The kiosk before this aimed 2 bins
short of tape + depth and then 0.2 m (4 bins) out, which netted the same bin;
that rule is kept only to replay sessions recorded with it
(``legacy_trigger_bin``).

A locked ball (the firmware's ball detector) that sits more than
``MISMATCH_WARN_BINS`` from the expected tape bin means the tape, the depth
or the correction is off; the kiosk warns at the lock and in the setup banner.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from .calibration import ARRAY_DEPTH_M
from .tracking import RANGE_SPAN_M

DEFAULT_FFT_SIZE = 128
# ball cfg followLeadBins' limit (L3_TRIG_FOLLOW_LEAD_MAX, l3_trigger.h).
FOLLOW_LEAD_MAX_BINS = 8
# Larger than any rig needs (measured: 0.03 m left over after the bias); a
# larger value is a tape typed in cm.
MAX_RANGE_CORRECTION_M = 0.30
# The correction a rig gets until it measures its own: the resting ball sat a
# median 0.096 m past tape + depth on Max's 2026-12-03 and Mathijs's 2026-12-04
# sessions (tee_range_offset.py), less the reference board's 0.066 m bias.
# With it the unmeasured aim lands where the old 2-bin lead and 0.2 m offset
# did (they netted about +2 bins), which the 2026-11-30 live replay kept: 67 of
# 86 real shots fired, 65 within 2 ms; a bin onto the tee fired 4-6 ms early.
UNMEASURED_RANGE_CORRECTION_M = 0.03
# The reference board's range_bias_const_m (config/iwr6843_calibration_reference.json).
REFERENCE_RANGE_BIAS_M = 0.066
# The locked ball may sit this many bins from the tape bin before the kiosk warns.
MISMATCH_WARN_BINS = 1

AIM_MEASURED = "measured"  # tape + depth + range bias + correction
AIM_UNMEASURED = "unmeasured"  # tape + depth + range bias + UNMEASURED_RANGE_CORRECTION_M
AIM_BIN_FLAG = "bin flag"  # --iwr6843-self-trigger-bin


def bin_width_m(fft_size: int = DEFAULT_FFT_SIZE, span_m: float = RANGE_SPAN_M) -> float:
    """Range bin width. ``span_m`` is the loaded cfg's range span
    (sweep.range_span_m); the default is the 6 m of the full-band profiles."""
    return span_m / fft_size


def check_range_correction_m(value: float) -> float:
    """``value`` when it is a plausible correction, else ValueError."""
    if not (math.isfinite(value) and abs(value) <= MAX_RANGE_CORRECTION_M):
        raise ValueError(
            f"range correction must be within +/-{MAX_RANGE_CORRECTION_M:g} m, got {value}"
        )
    return value


def radar_extra_m(range_bias_m: float, range_correction_m: float | None) -> float:
    """How much further the radar puts the resting ball than its antenna range:
    the board's range bias plus the rig's correction (UNMEASURED_RANGE_CORRECTION_M
    when None)."""
    correction = UNMEASURED_RANGE_CORRECTION_M if range_correction_m is None else range_correction_m
    return range_bias_m + correction


def radar_minus_tape_m(
    array_depth_m: float, range_bias_m: float, range_correction_m: float | None
) -> float:
    """The radar's range to the resting ball minus the tape from the enclosure
    front: the array depth plus radar_extra_m."""
    return array_depth_m + radar_extra_m(range_bias_m, range_correction_m)


# radar_minus_tape_m on the reference rig with no measured correction:
# 0.027 + 0.066 + 0.03 = 0.123 m.
TYPICAL_RADAR_MINUS_TAPE_M = radar_minus_tape_m(ARRAY_DEPTH_M, REFERENCE_RANGE_BIAS_M, None)


def tape_bin(
    antenna_range_m: float,
    range_bias_m: float,
    range_correction_m: float | None,
    fft_size: int = DEFAULT_FFT_SIZE,
    span_m: float = RANGE_SPAN_M,
) -> int:
    """Where the setup expects the radar to see the ball: the tape's antenna
    range plus the board's range bias and the measured correction
    (UNMEASURED_RANGE_CORRECTION_M when None), in bins of the cfg's
    ``span_m``."""
    extra = radar_extra_m(range_bias_m, range_correction_m)
    return int(round((antenna_range_m + extra) / bin_width_m(fft_size, span_m)))


# Replays of the labelled swings (tests/test_iwr6843_labelled_replay.py,
# zone_report) aim this many bins short of the labelled launch point, the
# setting their thresholds were set at. The kiosk's own bin sits on the resting
# ball, up to a bin short of the launch point, so about a bin further out than
# this (#398). Measured on those swings: 2 short passes, 1 short loses one
# fallback-fired launch, the launch bin itself leaves 22 of 34 good launches
# (the test wants 25).
REPLAY_BINS_SHORT_OF_LAUNCH = 2


def replay_trigger_bin(launch_bin: int) -> int:
    """The trigger bin a labelled-swing replay aims at for a launch at ``launch_bin``."""
    return launch_bin - REPLAY_BINS_SHORT_OF_LAUNCH


# The kiosk's aim before the tape bin: 2 bins short of tape + depth, then 0.2 m
# (4 bins) downrange, with no range bias. Only for replaying sessions it ran.
LEGACY_LEAD_BINS = 2
LEGACY_OFFSET_BINS = 4


def legacy_trigger_bin(tape_depth_bin: int) -> int:
    """The bin the kiosk sent before the tape-bin aim, for a tape + depth bin
    (no range bias): what a replay of an older session must aim at."""
    return tape_depth_bin - LEGACY_LEAD_BINS + LEGACY_OFFSET_BINS


@dataclass(frozen=True)
class TriggerAim:
    """The self-trigger's aim at startup, recorded with every shot."""

    source: str  # AIM_MEASURED, AIM_UNMEASURED or AIM_BIN_FLAG
    trigger_bin: int  # the triggerCfg bin
    tape_bin: int  # where the ball should be (tape_bin above)
    offset_m: float  # downrange shift from the tape bin (--iwr6843-self-trigger-offset-m)
    range_bias_m: float
    range_correction_m: float | None  # None: not measured
    follow_lead_bins: int = 0  # ball cfg followLeadBins, when following the ball detector

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def mismatch_bins(self, locked_bin: int | None) -> int | None:
        """Locked ball minus tape bin; None without a lock."""
        return None if locked_bin is None else int(locked_bin) - self.tape_bin

    def mismatch_warning(self, locked_bin: int | None) -> str | None:
        """The warning for a locked ball more than MISMATCH_WARN_BINS from the tape bin."""
        delta = self.mismatch_bins(locked_bin)
        if delta is None or abs(delta) <= MISMATCH_WARN_BINS:
            return None
        return (
            f"The radar locked the ball at bin {locked_bin}, {delta:+d} bins "
            f"({delta * bin_width_m():+.2f} m) from the tape's bin {self.tape_bin}: "
            "check the tee tape, the array depth and the range correction"
        )


def check_follow_lead_bins(value: int) -> int:
    if not 0 <= value <= FOLLOW_LEAD_MAX_BINS:
        raise ValueError(f"follow lead must be 0..{FOLLOW_LEAD_MAX_BINS} bins, got {value}")
    return value


def shot_aim(
    aim: TriggerAim | None,
    fire_record: dict[str, Any] | None,
    locked_bin: int | None = None,
) -> dict[str, Any] | None:
    """The per-shot aim for the session log and the manifest: the startup aim,
    then what the board says it aimed at (a version 12 fire record) or, before
    1.0.6, the last locked ball the setup poll saw."""
    if aim is None:
        return None
    record = fire_record if fire_record and fire_record.get("valid") else {}
    # A version 11 record holds locked_bin=None: the poll's lock stands in.
    locked = record["locked_bin"] if record.get("locked_bin") is not None else locked_bin
    return {
        "dest_source": record.get("dest_source"),
        "dest_bin": record.get("dest_bin"),
        "locked_bin": locked,
        "tape_bin": aim.tape_bin,
        "trigger_bin": aim.trigger_bin,
        "follow_lead_bins": (
            record["lead_bins"] if record.get("lead_bins") is not None else aim.follow_lead_bins
        ),
        "offset_m": aim.offset_m,
        "range_bias_m": aim.range_bias_m,
        "range_correction_m": aim.range_correction_m,
        "aim": aim.source,
        "mismatch_bins": aim.mismatch_bins(locked),
    }
