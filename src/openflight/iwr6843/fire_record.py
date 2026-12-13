"""The self-trigger's fire record in a version 11 or 12 ``.l3dump`` (#387).

The board copies the state its self-trigger fired from (``l3_fire_record_t``,
``firmware/iwr6843/l3_fire.h``) and the dump carries it byte for byte after
the clutter map. This module reads and writes that layout; ``dump.py`` calls
it, and the replay starts its trigger floor from it instead of cold.

Version 12 (firmware 1.0.6, #386) appends a tail: where the trigger aimed
(``tee``, ``ball`` or ``fallback``), the locked ball's bin, the follow lead and
how long after its frame was stored the board queued ``Triggered``. A version
11 record parses with those keys set to None.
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

# Dump versions that carry the record (dump.py: DUMP_VERSION_FIRE, DUMP_VERSION_AIM).
VERSION_FIRE, VERSION_AIM = 11, 12

# l3_fire_record_t, packed little-endian: the fixed part, the max-hold, the
# points, then (version 12) the aim tail.
_FIXED = "BBBBIIHHHHBBBBfffIffffffffHH"
_V11 = f"<{_FIXED}{FIRE_MAX_BINS}f" + "IIfff" * FIRE_POINTS
_AIM = "BBHI"  # destSource, leadBins, lockedBin, noticeUs
FIRE_RECORD_V11 = struct.Struct(_V11)
FIRE_RECORD = struct.Struct(_V11 + _AIM)  # what firmware 1.0.6 writes
_FIXED_FIELDS = len(_FIXED)

FIRE_RECORD_V11_FIELDS = _FIXED_FIELDS + FIRE_MAX_BINS + 5 * FIRE_POINTS

DEST_NAMES = ("tee", "ball", "fallback")  # L3_TRIG_DEST_*
NO_BIN = 0xFFFF  # L3_TRIG_NO_BIN as the record stores it
NO_TIME = 0xFFFFFFFF  # L3_FIRE_NO_TIME


def _name(names, index: int) -> str:
    return names[index] if 0 <= index < len(names) else str(index)


def fire_record_struct(version: int) -> struct.Struct:
    """The record's layout in a dump of ``version`` (11 or 12)."""
    if version == VERSION_FIRE:
        return FIRE_RECORD_V11
    if version == VERSION_AIM:
        return FIRE_RECORD
    raise ValueError(f"dump version {version} carries no fire record")


def parse_fire_record(raw: bytes, offset: int = 0, version: int = VERSION_AIM) -> dict[str, Any]:
    """The record at ``raw[offset:]``. Raises ``ValueError("short fire record ...")``
    on too few bytes, which a streaming reader takes as "wait for more"."""
    layout = fire_record_struct(version)
    if len(raw) - offset < layout.size:
        raise ValueError("short fire record extension")
    values = layout.unpack_from(raw, offset)
    aim = values[FIRE_RECORD_V11_FIELDS:]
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
    flat = values[_FIXED_FIELDS + FIRE_MAX_BINS : FIRE_RECORD_V11_FIELDS]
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
        **_parse_aim(aim if valid else ()),
    }


def _parse_aim(aim: tuple) -> dict[str, Any]:
    """The version 12 tail; every key None without one (version 11, no fire)."""
    if not aim:
        return {"dest_source": None, "locked_bin": None, "lead_bins": None, "notice_us": None}
    dest_source, lead_bins, locked_bin, notice_us = aim
    return {
        "dest_source": _name(DEST_NAMES, dest_source),
        "locked_bin": None if locked_bin == NO_BIN else locked_bin,
        "lead_bins": lead_bins,
        "notice_us": None if notice_us == NO_TIME else notice_us,
    }


def pack_fire_record(record: dict[str, Any] | None, version: int = VERSION_AIM) -> bytes:
    """The bytes the board writes for ``record`` (None: a cleared record, no fire)."""
    layout = fire_record_struct(version)
    if record is None or not record.get("valid"):
        return bytes(layout.size)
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
    body = (*fixed, *(max_stat + [0.0] * (FIRE_MAX_BINS - len(max_stat))), *flat)
    if version == VERSION_FIRE:
        return FIRE_RECORD_V11.pack(*body)
    source = record.get("dest_source")
    locked = record.get("locked_bin")
    notice = record.get("notice_us")
    return FIRE_RECORD.pack(
        *body,
        DEST_NAMES.index(source) if source is not None else 0,
        record.get("lead_bins") or 0,
        NO_BIN if locked is None else locked,
        NO_TIME if notice is None else notice,
    )
