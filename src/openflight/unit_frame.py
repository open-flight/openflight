"""The unit's own frame: one origin and one set of axes for every sensor and every point.

Origin: the camera's lens front, the point the rig file measures every sensor from.
Axes: (right, forward, up) in metres. "Right" is target-right, "up" is against gravity,
"forward" is level, toward the target. The sensors are fixed in the enclosure; the frame is
level, so a unit that is pitched or rolled has its sensors turned about the lens.

The ground is not in this frame. A ball, a club head or a radar is a point from the lens.
The heights above a floor that older code speaks are conversions out of it
(``to_floor_frame``, ``to_radar_surface_frame``), each a shift of the origin and nothing else.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from .rig_geometry import RigGeometry, camera_rdf_offset_to_target_lfu

ORIGIN = "lens_front"
AXES = ("right", "forward", "up")
IWR_PHASE_CENTRE = "iwr_virtual_array_phase_centre"
IWR_RX_ROW = "iwr_rx_row_centre"


def from_rig_mm(offset_mm) -> np.ndarray:
    """A rig-file offset (right, down, forward; mm from the lens front) in this frame's
    axes, for a level unit."""
    return np.array(camera_rdf_offset_to_target_lfu(offset_mm), dtype=float)


def _angle_deg(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"the unit's {name} must be a number of degrees, got {value!r}")
    if not math.isfinite(float(value)):
        raise ValueError(f"the unit's {name} must be finite, got {value!r}")
    return float(value)


def level_rotation(pitch_deg: float, roll_deg: float) -> np.ndarray:
    """Enclosure axes to level axes for a unit pitched back ``pitch_deg`` (front up) and
    rolled ``roll_deg`` (target-right side up): the LIS3DH's signs."""
    pitch = math.radians(_angle_deg(pitch_deg, "pitch"))
    roll = math.radians(_angle_deg(roll_deg, "roll"))
    about_right = np.array(
        [
            [1.0, 0.0, 0.0],
            [0.0, math.cos(pitch), -math.sin(pitch)],
            [0.0, math.sin(pitch), math.cos(pitch)],
        ]
    )
    about_forward = np.array(
        [
            [math.cos(roll), 0.0, -math.sin(roll)],
            [0.0, 1.0, 0.0],
            [math.sin(roll), 0.0, math.cos(roll)],
        ]
    )
    return about_right @ about_forward


@dataclass(frozen=True)
class UnitFrame:
    """Where each sensor is from the lens, for one attitude of the unit.

    ``pitch_deg`` and ``roll_deg`` are the enclosure's departure from standing as designed
    (0, 0: the rig file's offsets as they are).
    """

    # where the IWR's ranges start: its phase centre when the rig can place it
    iwr_m: np.ndarray
    iwr_rx_row_m: np.ndarray
    iwr_reference: str
    ops_m: np.ndarray | None
    mic_m: np.ndarray | None
    pitch_deg: float = 0.0
    roll_deg: float = 0.0

    @classmethod
    def from_rig(
        cls, rig: RigGeometry, *, pitch_deg: float = 0.0, roll_deg: float = 0.0
    ) -> "UnitFrame":
        """The rig file's sensors, turned with the unit."""
        if rig.iwr_offset_mm is None or rig.iwr_origin_mm is None:
            raise ValueError("the rig file has no iwr_offset_mm: the IWR cannot be placed")
        turn = level_rotation(pitch_deg, roll_deg)

        def placed(offset_mm):
            return None if offset_mm is None else turn @ from_rig_mm(offset_mm)

        return cls(
            iwr_m=placed(rig.iwr_origin_mm),
            iwr_rx_row_m=placed(rig.iwr_offset_mm),
            iwr_reference=(
                IWR_PHASE_CENTRE if rig.iwr_phase_centre_offset_mm is not None else IWR_RX_ROW
            ),
            ops_m=placed(rig.ops_offset_mm),
            mic_m=placed(rig.mic_offset_mm),
            pitch_deg=float(pitch_deg),
            roll_deg=float(roll_deg),
        )

    @property
    def lens_m(self) -> np.ndarray:
        """The lens front: the origin."""
        return np.zeros(3)

    def to_dict(self) -> dict:
        """JSON-safe record of the frame a shot was placed in."""

        def listed(point):
            return None if point is None else [float(value) for value in point]

        return {
            "origin": ORIGIN,
            "axes": list(AXES),
            "iwr_m": listed(self.iwr_m),
            "iwr_rx_row_m": listed(self.iwr_rx_row_m),
            "iwr_reference": self.iwr_reference,
            "ops_m": listed(self.ops_m),
            "mic_m": listed(self.mic_m),
            "pitch_deg": self.pitch_deg,
            "roll_deg": self.roll_deg,
        }


def point_at_range(
    rays, range_m: float, range_origin_m, *, ray_origin_m=(0.0, 0.0, 0.0)
) -> np.ndarray:
    """Where a ray meets a sensor's range: the point(s) along unit ``rays`` from
    ``ray_origin_m`` (the lens unless said) that lie ``range_m`` from ``range_origin_m``.

    The far meeting, in front of the ray's origin; the origin must be inside the range
    sphere, as a lens beside its radar always is.
    """
    directions = np.asarray(rays, dtype=float)
    start = np.asarray(ray_origin_m, dtype=float)
    centre = np.asarray(range_origin_m, dtype=float)
    if directions.shape[-1:] != (3,) or not np.all(np.isfinite(directions)):
        raise ValueError("rays must be finite three-dimensional vectors")
    if start.shape != (3,) or centre.shape != (3,) or not np.all(np.isfinite((start, centre))):
        raise ValueError("the ray's and the range's origins must be finite points")
    if isinstance(range_m, bool) or not math.isfinite(range_m) or range_m <= 0.0:
        raise ValueError(f"the range must be a finite positive number of metres, got {range_m!r}")
    if np.any(np.abs(np.linalg.norm(directions, axis=-1) - 1.0) > 1e-9):
        raise ValueError("rays must be unit length")
    offset = start - centre
    separation = float(np.linalg.norm(offset))
    if separation >= range_m:
        raise ValueError(
            f"the ray starts {separation:.3f} m from the sensor, not inside its "
            f"{range_m:.3f} m range"
        )
    along = directions @ offset
    distance = -along + np.sqrt(along**2 - (separation**2 - range_m**2))
    return start + distance[..., None] * directions


def forward_at_range(range_m: float, *, right_m: float, up_m: float) -> float:
    """How far forward of a sensor a point at ``range_m`` from it lies, given the point's
    sideways and vertical offsets from that sensor."""
    squared = float(range_m) ** 2 - float(right_m) ** 2 - float(up_m) ** 2
    if not math.isfinite(squared) or squared <= 0.0:
        raise ValueError(
            f"a {range_m!r} m range cannot reach a point {right_m!r} m across and {up_m!r} m up"
        )
    return math.sqrt(squared)


# Legacy frames. Each is this frame with its origin moved; none turns an axis.


def to_floor_frame(points_m, *, lens_height_m: float) -> np.ndarray:
    """Points as (right, forward, height above a floor ``lens_height_m`` under the lens)."""
    return np.asarray(points_m, dtype=float) + np.array([0.0, 0.0, float(lens_height_m)])


def from_floor_frame(points_m, *, lens_height_m: float) -> np.ndarray:
    """The inverse of ``to_floor_frame``."""
    return np.asarray(points_m, dtype=float) - np.array([0.0, 0.0, float(lens_height_m)])


def _radar_surface_origin(frame: UnitFrame, radar_height_m: float) -> np.ndarray:
    return frame.iwr_m - np.array([0.0, 0.0, float(radar_height_m)])


def to_radar_surface_frame(points_m, frame: UnitFrame, *, radar_height_m: float) -> np.ndarray:
    """Points as (right, forward) of the IWR and height above a surface ``radar_height_m``
    under it: the frame the scalar ball and the club stage are written in."""
    return np.asarray(points_m, dtype=float) - _radar_surface_origin(frame, radar_height_m)


def from_radar_surface_frame(points_m, frame: UnitFrame, *, radar_height_m: float) -> np.ndarray:
    """The inverse of ``to_radar_surface_frame``."""
    return np.asarray(points_m, dtype=float) + _radar_surface_origin(frame, radar_height_m)


def to_flu(points_m) -> np.ndarray:
    """(right, forward, up) reordered to the IWR code's (forward, lateral, up)."""
    return np.asarray(points_m, dtype=float)[..., (1, 0, 2)]


def from_flu(points_m) -> np.ndarray:
    """(forward, lateral, up) reordered to this frame's (right, forward, up)."""
    return np.asarray(points_m, dtype=float)[..., (1, 0, 2)]
