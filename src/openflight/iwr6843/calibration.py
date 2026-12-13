"""Array and geometry calibration for the IWR6843 elevation array.

The checked-in reference was produced with a corner reflector at three
tape-measured positions. It is a validated starting point, not a universal
factory calibration. Conventions:

- Element corrections apply AFTER the physical-orientation flip (x8[::-1]).
- ``tilt_rad`` rotates measured angles into ground coordinates.
- ``range_bias_m`` subtracts from measured range (radar-face referenced).

Re-run array calibration whenever the board, enclosure, or antenna orientation
changes, and measure installation geometry whenever the mount moves.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# The shipped reference: a validated starting point measured on one board.
DEFAULT_CAL_PATH = "config/iwr6843_calibration_reference.json"
# This machine's own board, once measured (scripts/iwr6843/azimuth_check.py
# --save saves it here), beside the other per-machine settings.
BOARD_CAL_PATH = Path.home() / ".config" / "openflight" / "iwr6843_calibration.json"


def resolve_calibration_path(
    override: str | Path | None = None, *, board_path: Path | None = None
) -> Path:
    """The calibration a live run uses: ``override`` when given (an explicit
    --iwr6843-cal / --cal), else this board's measured calibration
    (``board_path``, BOARD_CAL_PATH by default) when it exists, else the
    shipped reference."""
    if override is not None:
        return Path(override)
    board_path = BOARD_CAL_PATH if board_path is None else board_path
    if board_path.is_file():
        return board_path
    return Path(DEFAULT_CAL_PATH)


# Mount tilt used when no session log or --iwr6843-tilt-deg supplies one;
# 0 silently zeros VLA. Round number: per-board cal can override.
DEFAULT_PITCH_DEG = 10.0


# Antenna-center to tee slant range when the setup has not measured one.
# Tape readings for the kiosk and scripts are from the enclosure front; add
# ARRAY_DEPTH_M (or call antenna_range_m) before converting to a range bin.
DEFAULT_TEE_RANGE_M = 1.575

# Closest tee the kiosk accepts, tape from the enclosure front. Nearer than
# this the self-trigger's watch region starts under a metre from the radar,
# where the golfer's hands and body stand (and a desk test fires it).
MIN_TEE_RANGE_M = 1.4

# Enclosure face to the antenna array, 27 mm. A tape measured from the face
# reads this much less than the radar's range, which is measured from the array.
# The openflight-enclosure#12 radar front's CAD (a tape on one unit read 30 mm); a front
# that holds the board elsewhere (the enclosure repo's v1 front: about 16 mm)
# sets its own in the calibration JSON (``array_depth_m``) or per run
# (--iwr6843-array-depth-m, --array-depth-m). See resolve_array_depth_m.
ARRAY_DEPTH_M = 0.027
# Deepest array a front can hold. Larger is a tape in cm or mm typed as metres.
MAX_ARRAY_DEPTH_M = 0.100


def check_array_depth_m(depth_m: float) -> float:
    """``depth_m`` when it is a real depth behind the face, else ValueError."""
    if not (math.isfinite(depth_m) and 0.0 <= depth_m <= MAX_ARRAY_DEPTH_M):
        raise ValueError(
            f"array depth must be 0 to {MAX_ARRAY_DEPTH_M:g} m behind the enclosure front, "
            f"got {depth_m}"
        )
    return depth_m


def antenna_range_m(face_range_m: float, array_depth_m: float = ARRAY_DEPTH_M) -> float:
    """Range from the antenna array for a distance measured from the enclosure face."""
    return face_range_m + check_array_depth_m(array_depth_m)


def resolve_array_depth_m(
    explicit: float | None, calibration_path: str | Path
) -> tuple[float, str]:
    """The array depth for this run, and where it came from.

    An explicit value (the command line) wins, then this board's calibration
    JSON (``array_depth_m``), then ARRAY_DEPTH_M. A calibration that cannot be
    read falls back to the default: loading it reports its own error. Raises
    ValueError for a depth outside 0 to MAX_ARRAY_DEPTH_M from either source.
    """
    if explicit is not None:
        return check_array_depth_m(float(explicit)), "flag"
    value = calibration_value(calibration_path, "array_depth_m")
    if value is not None:
        return check_array_depth_m(value), "calibration"
    return ARRAY_DEPTH_M, "default"


def calibration_value(calibration_path: str | Path, key: str) -> float | None:
    """``key`` from a calibration JSON as a float, or None when the file
    cannot be read or does not hold it (loading it reports its own error)."""
    try:
        with open(calibration_path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return None
    if isinstance(raw, dict) and raw.get(key) is not None:
        return float(raw[key])
    return None


def resolve_range_correction_m(
    explicit: float | None, calibration_path: str | Path
) -> tuple[float | None, str]:
    """This rig's range correction (#386, trigger_aim.py), and where it came from.

    An explicit value (the command line) wins, then the calibration JSON's
    ``range_correction_m``. Neither: (None, "unmeasured"), and the
    self-trigger aims with trigger_aim.UNMEASURED_RANGE_CORRECTION_M. Raises ValueError for a
    correction past trigger_aim.MAX_RANGE_CORRECTION_M from either source.
    """
    from .trigger_aim import check_range_correction_m  # pylint: disable=import-outside-toplevel

    if explicit is not None:
        return check_range_correction_m(float(explicit)), "flag"
    value = calibration_value(calibration_path, "range_correction_m")
    if value is not None:
        return check_range_correction_m(value), "calibration"
    return None, "unmeasured"


def calibration_range_bias_m(calibration_path: str | Path) -> float:
    """The calibration's ``range_bias_const_m``, 0 when it holds none."""
    value = calibration_value(calibration_path, "range_bias_const_m")
    return 0.0 if value is None else value


@dataclass
class Calibration:
    """Loaded calibration constants, ready to apply to snapshots."""

    elem_correction: np.ndarray  # complex, len n_virtual elements
    tilt_rad: float
    range_bias_m: float
    source: str = "unset"
    tee_range_m: float | None = None  # tape-measured launch point (slant)
    # Ball height at launch ABOVE THE FLOOR (ball on mat ~0.04 m). The old
    # field meant "above the radar plane" and silently anchored every tee
    # fit ~0.15 m high on a 0.152 m mount: -0.15/lever-arm of slope bias
    # (SW read -12 deg). Floor-referenced + radar height fixes the anchor.
    tee_ball_height_m: float = 0.04
    meta: dict = field(default_factory=dict)

    @property
    def radar_height_m(self) -> float:
        """Antenna center height above the floor (from the cal solve)."""
        return float(self.meta.get("radar_height_m", 0.152))

    @property
    def array_depth_m(self) -> float:
        """This board's antenna array depth behind the enclosure front."""
        return check_array_depth_m(float(self.meta.get("array_depth_m", ARRAY_DEPTH_M)))

    @property
    def tee_anchor_h_m(self) -> float:
        """Tee anchor height in radar-plane coordinates (h=0 at radar)."""
        return self.tee_ball_height_m - self.radar_height_m

    @classmethod
    def load(cls, path: str = DEFAULT_CAL_PATH) -> "Calibration":
        """Load a cal JSON written by the corner-reflector solve."""
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        corr = np.exp(-1j * np.asarray(raw["elem_phase_rad"])) / np.asarray(raw["elem_gain"])
        return cls(
            elem_correction=corr,
            tilt_rad=float(np.radians(raw["tilt_deg"])),
            range_bias_m=float(raw["range_bias_const_m"]),
            source=path,
            meta=raw,
        )

    @classmethod
    def identity(cls, n_elements: int = 8) -> "Calibration":
        """No-op calibration (uncalibrated array, zero tilt/bias)."""
        return cls(
            elem_correction=np.ones(n_elements, dtype=complex),
            tilt_rad=0.0,
            range_bias_m=0.0,
            source="identity",
        )

    def apply(self, snapshot: np.ndarray) -> np.ndarray:
        """Correct a physical-order snapshot (post-flip) element-wise."""
        return snapshot * self.elem_correction

    def true_range(self, measured_m: float) -> float:
        """Bias-corrected range from a measured (apparent) range."""
        return measured_m - self.range_bias_m
