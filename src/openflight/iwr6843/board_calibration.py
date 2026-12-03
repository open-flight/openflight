"""What the board (``trackCfg cal`` / ``trackCfg elem``) and the replay are
told about the array: one mapping from the loaded ``Calibration``, so the
onboard angles and the host LCMF share a source (late-flight spec 2026-09-29)."""

from __future__ import annotations

import logging
import math
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from openflight.iwr6843 import tunables
from openflight.iwr6843.calibration import Calibration

logger = logging.getLogger(__name__)

N_ELEMENTS = 8


def _azimuth_offset_rad(meta: dict) -> float:
    """The calibration JSON's ``azimuth_offset_rad``, 0 when it has none.

    The firmware subtracts it from TX1's phase against the vertical pair
    (l3_angle.c), so it is a phase: finite and within +/-pi. The bench
    azimuth check (scripts/iwr6843/azimuth_check.py) measures it.
    """
    value = meta.get("azimuth_offset_rad", 0.0)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or abs(value) > math.pi
    ):
        raise ValueError(f"azimuth_offset_rad must be a phase within +/-pi, got {value!r}")
    return float(value)


@dataclass(frozen=True)
class BoardCalibration:  # pylint: disable=too-many-instance-attributes
    """``trackCfg cal`` values in the firmware's units, and the 8 elements."""

    pitch_deg: float
    yaw_deg: float
    roll_deg: float
    az_offset_rad: float
    el_offset_deg: float
    range_bias_m: float
    elem_phase_rad: tuple[float, ...]
    elem_gain: tuple[float, ...]
    # The ball fit's heights above the floor; the defaults are the firmware's
    # own (l3_ball_fit_cfg_defaults), which a board without trackCfg fitGeom keeps.
    radar_height_m: float = 0.152  # antenna centre
    tee_ball_height_m: float = 0.04  # resting ball centre

    def __post_init__(self) -> None:
        if len(self.elem_phase_rad) != N_ELEMENTS or len(self.elem_gain) != N_ELEMENTS:
            raise ValueError(f"board calibration needs {N_ELEMENTS} element phases and gains")
        if not all(math.isfinite(g) and g > 0.0 for g in self.elem_gain):
            raise ValueError("every element gain must be finite and positive")
        if not all(math.isfinite(v) for v in (*self.cal_args, *self.elem_phase_rad)):
            raise ValueError("board calibration values must be finite")

    @classmethod
    def identity(cls) -> BoardCalibration:
        return cls(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, (0.0,) * N_ELEMENTS, (1.0,) * N_ELEMENTS)

    @classmethod
    def from_calibration(cls, cal: Calibration) -> BoardCalibration:
        correction = np.asarray(cal.elem_correction, dtype=complex)
        return cls(
            pitch_deg=math.degrees(cal.tilt_rad),
            yaw_deg=0.0,
            roll_deg=0.0,
            az_offset_rad=_azimuth_offset_rad(cal.meta),
            el_offset_deg=0.0,
            range_bias_m=float(cal.range_bias_m),
            elem_phase_rad=tuple(float(-np.angle(c)) for c in correction),
            elem_gain=tuple(float(1.0 / abs(c)) for c in correction),
            radar_height_m=float(cal.radar_height_m),
            tee_ball_height_m=float(cal.tee_ball_height_m),
        )

    @classmethod
    def from_file(cls, path: str | Path) -> BoardCalibration:
        return cls.from_calibration(Calibration.load(str(path)))

    @property
    def is_identity(self) -> bool:
        """True when ``trackCfg cal`` and ``elem`` are the identity; the mount
        heights are geometry, not angle calibration, and do not count."""
        identity = BoardCalibration.identity()
        return (
            self.cal_args == identity.cal_args
            and self.elem_phase_rad == identity.elem_phase_rad
            and self.elem_gain == identity.elem_gain
        )

    @property
    def ball_fit_heights_are_the_firmware_defaults(self) -> bool:
        """True when firmware without ``trackCfg fitGeom`` loses nothing by refusing
        it: each height is the firmware's default, or 0 (keep the default)."""
        defaults = (BoardCalibration.radar_height_m, BoardCalibration.tee_ball_height_m)
        return all(
            value in (0.0, default) for value, default in zip(self.ball_fit_heights, defaults)
        )

    @property
    def ball_fit_heights(self) -> tuple[float, float]:
        """``trackCfg fitGeom <radarHeightM> <teeBallHeightM>``: 0 for a height
        outside the firmware's limits, so the board keeps that default."""
        overrides = self.tunable_overrides()
        return (
            overrides.get("ball.fit.radarHeightM", 0.0),
            overrides.get("ball.fit.teeBallHeightM", 0.0),
        )

    @property
    def cal_args(self) -> tuple[float, ...]:
        """``trackCfg cal <pitchDeg> <yawDeg> <rollDeg> <azOffsetRad> <elOffsetDeg> <rangeBiasM>``."""
        return (
            self.pitch_deg,
            self.yaw_deg,
            self.roll_deg,
            self.az_offset_rad,
            self.el_offset_deg,
            self.range_bias_m,
        )

    def replay_overrides(self) -> dict:
        """The same values as ``ReplayConfig`` fields."""
        return {
            "pitch_deg": self.pitch_deg,
            "yaw_deg": self.yaw_deg,
            "roll_deg": self.roll_deg,
            "azimuth_offset_rad": self.az_offset_rad,
            "elevation_offset_deg": self.el_offset_deg,
            "range_bias_m": self.range_bias_m,
            "elem_phase_rad": self.elem_phase_rad,
            "elem_gain": self.elem_gain,
        }

    def tunable_overrides(self) -> dict[str, float]:
        """Firmware tunables the calibration sets (``ReplayConfig.overrides``): the radar
        and resting-ball heights the ball fit anchors the tee and the floor mirror on.
        Each is skipped, with a warning, outside the tunables registry's bounds (the
        firmware's ``trackCfg fitGeom`` limits)."""
        overrides: dict[str, float] = {}
        for name, label, value in (
            ("ball.fit.radarHeightM", "radar height", self.radar_height_m),
            ("ball.fit.teeBallHeightM", "ball height", self.tee_ball_height_m),
        ):
            tunable = tunables.BY_NAME[name]
            if not tunable.low <= value <= tunable.high:
                logger.warning(
                    "%s %.3f m is outside %.2f..%.2f m; the ball fit keeps its default",
                    label,
                    value,
                    tunable.low,
                    tunable.high,
                )
                continue
            overrides[name] = value
        return overrides

    def to_dict(self) -> dict:
        return asdict(self)
