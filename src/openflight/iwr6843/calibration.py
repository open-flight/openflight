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

DEFAULT_CAL_PATH = "config/iwr6843_calibration_reference.json"

# Antenna array behind the radar front's face, at antenna height, and above the
# front's bottom edge. Both are the openflight-enclosure#12 radar front's CAD;
# a front that holds the board elsewhere sets its own in the calibration JSON
# (``array_depth_m``, ``array_above_edge_m``) or per run
# (--iwr6843-array-depth-m, --iwr6843-array-above-edge-m).
ARRAY_DEPTH_M = 0.027
ARRAY_ABOVE_EDGE_M = 0.0453
# Larger is a tape in cm or mm typed as metres.
MAX_ARRAY_DEPTH_M = 0.100
MAX_ARRAY_ABOVE_EDGE_M = 0.300


def _resolve_front_measure(
    key: str, explicit: float | None, calibration_path: str | Path, default: float, high: float
) -> tuple[float, str]:
    """One measure of the radar front, and where it came from.

    An explicit value (the command line) wins, then ``key`` in the calibration
    JSON, then the default. A calibration that cannot be read falls back to
    the default: loading it reports its own error. Raises ValueError for a
    value outside 0 to ``high`` from either source.
    """
    value, source = explicit, "flag"
    if value is None:
        source = "calibration"
        try:
            with open(calibration_path, encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            raw = None
        value = raw.get(key) if isinstance(raw, dict) else None
    if value is None:
        return default, "default"
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number, got {value!r}") from None
    if not (math.isfinite(value) and 0.0 <= value <= high):
        raise ValueError(f"{key} must be between 0 and {high:g} m, got {value:g}")
    return value, source


def resolve_array_depth_m(
    explicit: float | None, calibration_path: str | Path
) -> tuple[float, str]:
    """The array's depth behind the front's face, and its source."""
    return _resolve_front_measure(
        "array_depth_m", explicit, calibration_path, ARRAY_DEPTH_M, MAX_ARRAY_DEPTH_M
    )


def resolve_array_above_edge_m(
    explicit: float | None, calibration_path: str | Path
) -> tuple[float, str]:
    """The array's height above the front's bottom edge, and its source."""
    return _resolve_front_measure(
        "array_above_edge_m",
        explicit,
        calibration_path,
        ARRAY_ABOVE_EDGE_M,
        MAX_ARRAY_ABOVE_EDGE_M,
    )


def front_edge_to_antenna_m(
    tilt_deg: float,
    array_depth_m: float = ARRAY_DEPTH_M,
    array_above_edge_m: float = ARRAY_ABOVE_EDGE_M,
) -> float:
    """Horizontal distance from the radar front's bottom edge to the antenna.

    The front is parallel to the antenna face, so it leans back by the same
    tilt: over the height of the antenna the face recedes from its bottom edge
    by ``array_above_edge_m * tan(tilt)``, and the array sits
    ``array_depth_m`` behind the face there.
    """
    return array_depth_m + array_above_edge_m * math.tan(math.radians(tilt_deg))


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
