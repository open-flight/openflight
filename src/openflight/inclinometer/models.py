"""Value objects shared by inclinometer drivers and consumers."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass


def gravity_roll_deg(x_g: float, y_g: float, z_g: float) -> float:
    """The enclosure's roll from gravity in its axes: + when its +X (target-right) side is up."""
    return math.degrees(math.atan2(float(x_g), math.hypot(float(y_g), float(z_g))))


@dataclass(frozen=True)
class AccelerationSample:
    """One timestamped LIS3DH acceleration reading in units of gravity."""

    timestamp: float
    x_g: float
    y_g: float
    z_g: float


@dataclass(frozen=True)
class OrientationSnapshot:
    """Filtered enclosure orientation produced from a stationary sample window."""

    timestamp: float
    x_g: float
    y_g: float
    z_g: float
    gravity_g: float
    raw_pitch_deg: float
    calibrated_pitch_deg: float
    pitch_std_deg: float
    sample_count: int
    # the window's first sample; None (a snapshot built by hand) is its last
    window_start_timestamp: float | None = None
    roll_std_deg: float = 0.0

    @property
    def roll_deg(self) -> float:
        """The window's roll, from its median gravity."""
        return gravity_roll_deg(self.x_g, self.y_g, self.z_g)

    @property
    def window_start(self) -> float:
        if self.window_start_timestamp is None:
            return self.timestamp
        return self.window_start_timestamp

    def to_dict(self) -> dict:
        """Return JSON-safe rounded diagnostic fields."""
        data = asdict(self)
        for key in ("x_g", "y_g", "z_g", "gravity_g"):
            data[key] = round(data[key], 4)
        for key in ("raw_pitch_deg", "calibrated_pitch_deg", "pitch_std_deg", "roll_std_deg"):
            data[key] = round(data[key], 3)
        data["roll_deg"] = round(self.roll_deg, 3)
        data["stable"] = True
        return data


# A window's reading is the median of its samples: its standard error is this times the
# samples' scatter over the root of their number.
MEDIAN_STANDARD_ERROR_FACTOR = 1.2533
STEADY_AVERAGE = "steady_average"
SINGLE_WINDOW = "single_window"


def median_standard_error(std: float, count: int) -> float:
    """The standard error of the median of ``count`` samples that scatter ``std``."""
    return MEDIAN_STANDARD_ERROR_FACTOR * std / math.sqrt(max(count, 1))


@dataclass(frozen=True)
class SteadyOrientation:
    """The unit's mean gravity over the stretch it stood still before one impact.

    ``reading`` is that mean in a snapshot's form (its ``pitch_std_deg``/``roll_std_deg`` are
    one sample's scatter, its window the whole stretch); the sigmas are the mean's own.
    """

    reading: OrientationSnapshot
    pitch_sigma_deg: float
    roll_sigma_deg: float
    span_s: float
    # why the stretch reaches no further back: five_minute_limit, first_reading (the
    # unit's first kept readings) or readings_disagree (the unit moved or drifted)
    ended_by: str

    def to_dict(self) -> dict:
        """Return JSON-safe rounded diagnostic fields."""
        return {
            "sample_count": self.reading.sample_count,
            "span_s": round(self.span_s, 1),
            "pitch_sigma_deg": round(self.pitch_sigma_deg, 4),
            "roll_sigma_deg": round(self.roll_sigma_deg, 4),
            "ended_by": self.ended_by,
        }


@dataclass(frozen=True)
class SnapshotSelection:
    """Result of selecting a stable orientation for one impact."""

    snapshot: OrientationSnapshot | None
    status: str
    age_s: float | None = None
    # the rule that chose the reading: recent_stable or confirmed_after_impact
    rule: str | None = None
    reason: str | None = None
    # the first stable reading after impact, against the chosen one
    confirmation: dict | None = None
    # the unit's steady average up to this impact, when it agrees with ``snapshot``
    steady: SteadyOrientation | None = None
    steady_not_applied: str | None = None

    @property
    def applied(self) -> OrientationSnapshot | None:
        """The orientation the shot's sensors take: the steady average, else the reading."""
        return self.steady.reading if self.steady is not None else self.snapshot

    @property
    def pitch_reading_sigma_deg(self) -> float | None:
        """The applied pitch's own standard error."""
        if self.steady is not None:
            return self.steady.pitch_sigma_deg
        if self.snapshot is None:
            return None
        return median_standard_error(self.snapshot.pitch_std_deg, self.snapshot.sample_count)

    @property
    def roll_reading_sigma_deg(self) -> float | None:
        """The applied roll's own standard error."""
        if self.steady is not None:
            return self.steady.roll_sigma_deg
        if self.snapshot is None:
            return None
        return median_standard_error(self.snapshot.roll_std_deg, self.snapshot.sample_count)

    def to_dict(self) -> dict:
        """Return selection diagnostics suitable for shot/session logging.

        The orientation fields at the top are the applied ones; with a steady average the
        shot's own reading is kept under ``window_reading``.
        """
        data = {
            "status": self.status,
            "age_s": round(self.age_s, 3) if self.age_s is not None else None,
            "rule": self.rule,
            "reason": self.reason,
        }
        if self.confirmation is not None:
            data["confirmation"] = dict(self.confirmation)
        if self.snapshot is None:
            return data
        data.update(self.applied.to_dict())
        data["gravity_source"] = STEADY_AVERAGE if self.steady is not None else SINGLE_WINDOW
        data["pitch_reading_sigma_deg"] = round(self.pitch_reading_sigma_deg, 4)
        data["roll_reading_sigma_deg"] = round(self.roll_reading_sigma_deg, 4)
        if self.steady is not None:
            data["steady"] = self.steady.to_dict()
            data["window_reading"] = self.snapshot.to_dict()
        elif self.steady_not_applied is not None:
            data["steady_not_applied"] = self.steady_not_applied
        return data
