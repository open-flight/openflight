"""The self-trigger's fire record in a version 11 ``.l3dump`` (#387).

The board copies the state its self-trigger fired from (``l3_fire_record_t``,
``firmware/iwr6843/l3_fire.h``) and the dump carries it byte for byte after
the clutter map. This module reads and writes that layout; ``dump.py`` calls
it, and the replay starts its trigger floor from it instead of cold.
"""

from __future__ import annotations

import struct
from typing import Any

from openflight.iwr6843 import firmware_host as fw

SOURCE_NONE, SOURCE_RANGE, SOURCE_LEAVE = 0, 1, 2
SOURCE_NAMES = ("none", "range", "leave")
STAT_NAMES = {value: name for name, value in fw.STAT_NAMES.items()}

FIRE_POINTS = fw.TRACK_POINTS
FIRE_MAX_BINS = fw.TRIG_MAX_BINS

# l3_fire_record_t, packed little-endian: the fixed part, the max-hold, the points.
_FIXED = "BBBBIIHHHHBBBBfffIffffffffHH"
_POINT = struct.Struct("<IIfff")
FIRE_RECORD = struct.Struct(f"<{_FIXED}{FIRE_MAX_BINS}f" + "IIfff" * FIRE_POINTS)
_FIXED_FIELDS = len(_FIXED)


def _name(names, index: int) -> str:
    return names[index] if 0 <= index < len(names) else str(index)


def parse_fire_record(raw: bytes, offset: int = 0) -> dict[str, Any]:
    """The record at ``raw[offset:]``. Raises ``ValueError("short fire record ...")``
    on too few bytes, which a streaming reader takes as "wait for more"."""
    if len(raw) - offset < FIRE_RECORD.size:
        raise ValueError("short fire record extension")
    values = FIRE_RECORD.unpack_from(raw, offset)
    (
        valid,
        source,
        cause,
        points,
        frame,
        impact_us,
        dest_bin,
        tee_bin,
        approach_bins,
        past_bins,
        stat,
        band_valid,
        track_why,
        leave_fired,
        floor,
        threshold,
        snr,
        trig_frames,
        band_lo,
        band_hi,
        offset_s,
        horizon_s,
        end_m,
        end_min_mps,
        leave_speed,
        leave_start,
        max_first_bin,
        max_bins,
    ) = values[:_FIXED_FIELDS]
    max_stat = values[_FIXED_FIELDS : _FIXED_FIELDS + FIRE_MAX_BINS]
    flat = values[_FIXED_FIELDS + FIRE_MAX_BINS :]
    points = min(points, FIRE_POINTS) if valid else 0
    return {
        "valid": bool(valid),
        "source": _name(SOURCE_NAMES, source),
        "cause": _name(fw.IMPACT_CAUSE_NAMES, cause),
        "frame": frame,
        "impact_us": impact_us,
        "dest_bin": dest_bin,
        "tee_bin": tee_bin,
        "approach_bins": approach_bins,
        "past_bins": past_bins,
        "stat": STAT_NAMES.get(stat, str(stat)),
        "band": {"lo_bin": band_lo, "hi_bin": band_hi} if band_valid else None,
        "track_why": _name(fw.TRACK_WHY_NAMES, track_why),
        "leave_fired": bool(leave_fired),
        "floor": floor,
        "threshold": threshold,
        "snr": snr,
        "trig_frames": trig_frames,
        "offset_ms": offset_s * 1000.0,
        "horizon_s": horizon_s,
        "end_m": end_m,
        "end_min_mps": end_min_mps,
        "leave_speed_mps": leave_speed,
        "leave_start_bin": leave_start,
        "max_first_bin": max_first_bin,
        "max_stat": list(max_stat[: min(max_bins, FIRE_MAX_BINS)]),
        "points": [
            {
                "frame": flat[5 * i],
                "timestamp_us": flat[5 * i + 1],
                "range_bin": flat[5 * i + 2],
                "radial_velocity_mps": flat[5 * i + 3],
                "energy": flat[5 * i + 4],
            }
            for i in range(points)
        ],
    }


def pack_fire_record(record: dict[str, Any] | None) -> bytes:
    """The bytes the board writes for ``record`` (None: a cleared record, no fire)."""
    if record is None or not record.get("valid"):
        return bytes(FIRE_RECORD.size)
    band = record.get("band")
    points = list(record.get("points", ()))[:FIRE_POINTS]
    max_stat = list(record.get("max_stat", ()))[:FIRE_MAX_BINS]
    stat_values = {name: value for value, name in STAT_NAMES.items()}
    fixed = (
        1,
        SOURCE_NAMES.index(record["source"]),
        fw.IMPACT_CAUSE_NAMES.index(record["cause"]),
        len(points),
        record["frame"],
        record["impact_us"],
        record["dest_bin"],
        record["tee_bin"],
        record["approach_bins"],
        record["past_bins"],
        stat_values[record["stat"]],
        1 if band else 0,
        fw.TRACK_WHY_NAMES.index(record["track_why"]),
        1 if record["leave_fired"] else 0,
        record["floor"],
        record["threshold"],
        record["snr"],
        record["trig_frames"],
        band["lo_bin"] if band else 0.0,
        band["hi_bin"] if band else 0.0,
        record["offset_ms"] / 1000.0,
        record["horizon_s"],
        record["end_m"],
        record["end_min_mps"],
        record["leave_speed_mps"],
        record["leave_start_bin"],
        record["max_first_bin"],
        len(max_stat),
    )
    flat: list[float | int] = []
    for point in points:
        flat += [
            point["frame"],
            point["timestamp_us"],
            point["range_bin"],
            point["radial_velocity_mps"],
            point["energy"],
        ]
    flat += [0, 0, 0.0, 0.0, 0.0] * (FIRE_POINTS - len(points))
    return FIRE_RECORD.pack(
        *fixed, *(max_stat + [0.0] * (FIRE_MAX_BINS - len(max_stat))), *flat
    )
