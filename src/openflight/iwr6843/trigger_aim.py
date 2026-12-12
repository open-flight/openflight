"""Where the self-trigger aims, and why (#386).

The tape measures the tee from the enclosure front. The radar sees the
resting ball further out: the array sits ``array_depth_m`` behind the front,
the board reports ranges ``range_bias_m`` long (the calibration's
``range_bias_const_m``), and what remains is this rig's ``range_correction_m``,
measured with ``scripts/analysis/tee_range_offset.py``. On two rigs (Max
2026-12-03, Mathijs 2026-12-04) the ball sat about 0.10 m (2 bins) past
tape + array depth, of which the range bias explains 0.066 m.

Two aims, chosen by whether a correction was measured:

* **measured**: the tape bin is ``round((tape + depth + bias + correction) /
  bin)`` and the trigger aims at it (no lead, no offset unless a flag asks).
* **unmeasured** (today's kiosk): the tape bin without the bias, less
  ``SELF_TRIGGER_TEE_LEAD_BINS``, plus the 0.2 m default offset. That lands
  about 2 bins past tape + depth, where the ball was measured: the offset
  stands in for the range correction.

A locked ball (the firmware's ball detector) that sits more than
``MISMATCH_WARN_BINS`` from the expected tape bin means the tape, the depth
or the correction is off; the kiosk warns at the lock and in the setup banner.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from .tracking import RANGE_SPAN_M

DEFAULT_FFT_SIZE = 128
# ball cfg followLeadBins' limit (L3_TRIG_FOLLOW_LEAD_MAX, l3_trigger.h).
FOLLOW_LEAD_MAX_BINS = 8
# Larger than any rig needs (measured: 0.03 m left over after the bias); a
# larger value is a tape typed in cm.
MAX_RANGE_CORRECTION_M = 0.30
# The locked ball may sit this many bins from the tape bin before the kiosk warns.
MISMATCH_WARN_BINS = 1

AIM_MEASURED = "measured"  # tape + depth + range bias + correction
AIM_UNMEASURED = "unmeasured"  # tape + depth - lead + the default offset
AIM_BIN_FLAG = "bin flag"  # --iwr6843-self-trigger-bin


def bin_width_m(fft_size: int = DEFAULT_FFT_SIZE) -> float:
    return RANGE_SPAN_M / fft_size


def check_range_correction_m(value: float) -> float:
    """``value`` when it is a plausible correction, else ValueError."""
    if not (math.isfinite(value) and abs(value) <= MAX_RANGE_CORRECTION_M):
        raise ValueError(
            f"range correction must be within +/-{MAX_RANGE_CORRECTION_M:g} m, got {value}"
        )
    return value


def tape_bin(
    antenna_range_m: float,
    range_bias_m: float,
    range_correction_m: float | None,
    fft_size: int = DEFAULT_FFT_SIZE,
) -> int:
    """Where the setup expects the radar to see the ball: the tape's antenna
    range plus the board's range bias and the measured correction (0 when
    unmeasured)."""
    correction = 0.0 if range_correction_m is None else range_correction_m
    return int(round((antenna_range_m + range_bias_m + correction) / bin_width_m(fft_size)))


@dataclass(frozen=True)
class TriggerAim:
    """The self-trigger's aim at startup, recorded with every shot."""

    source: str  # AIM_MEASURED, AIM_UNMEASURED or AIM_BIN_FLAG
    trigger_bin: int  # the triggerCfg bin
    tape_bin: int  # where the ball should be (tape_bin above)
    lead_bins: int  # bins short of the ball the kiosk aims (unmeasured: SELF_TRIGGER_TEE_LEAD_BINS)
    offset_m: float  # downrange shift applied after the lead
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
        "lead_bins": aim.lead_bins,
        "follow_lead_bins": (
            record["lead_bins"] if record.get("lead_bins") is not None else aim.follow_lead_bins
        ),
        "offset_m": aim.offset_m,
        "range_bias_m": aim.range_bias_m,
        "range_correction_m": aim.range_correction_m,
        "aim": aim.source,
        "mismatch_bins": aim.mismatch_bins(locked),
    }
