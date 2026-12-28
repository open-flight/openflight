"""The kiosk's picture of one shot: the dump viewer's range x time map, small.

``build_shot_view`` takes a capture's ``.l3dump`` bytes and returns what the
debug panel draws for the last shot, as plain JSON:

* the moving-energy map (``dump_viewer.mti_map``: the burst-MTI residual the
  trigger scores), one row per frame on a global range-bin axis;
* ``board``: what the board itself recorded about its fire (the dump's fire
  record: the rule, the aim, the tee band and the club points it tracked);
* ``replay``: the firmware's C code run again over the dump on this machine
  (``firmware_replay.replay_dump``, as the dump viewer does): the targets it
  extracted and which of them it took for the club and for the ball.

The two are kept apart because they are not the same thing. The fire record is
what the board did. The replay starts cold on the frames the dump kept, so it
can fire on another frame or track other points than the board did; it needs a
C compiler and the repository's ``firmware/`` folder, and reports why when it
cannot run instead of hiding the map.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Mapping
from typing import Any

from . import firmware_replay as fr
from .dump import parse_dump
from .dump_viewer import (
    ViewerOptions,
    bin_width_m,
    board_fire,
    fire_record_options,
    kiosk_config_options,
    mti_map,
    replay_config,
    tee_bin_for,
)

# The replay keeps its state in one compiled library: one shot at a time.
_REPLAY_LOCK = threading.Lock()

_BOARD_KEYS = (
    "source",
    "cause",
    "dest_bin",
    "tee_bin",
    "dest_source",
    "locked_bin",
    "band",
    "region",
    "fire_frame",
    "impact_ms",
    "points_held",
)


def viewer_options(meta: Mapping, iwr_config: Mapping | None) -> ViewerOptions:
    """The replay's settings for a kiosk capture: the kiosk's own IWR6843
    settings, overridden by what the dump's fire record says the board ran."""
    known = {field.name for field in dataclasses.fields(ViewerOptions)}
    values = {
        **kiosk_config_options(dict(iwr_config or {})),
        **fire_record_options(dict(meta)),
    }
    return ViewerOptions(**{key: value for key, value in values.items() if key in known})


def _ms(timestamp_us: float) -> float:
    return round(timestamp_us / 1000.0, 3)


def _bin(value: float) -> float:
    return round(float(value), 2)


def _board_section(meta: dict) -> dict | None:
    """The board's own fire record, cut down to what the picture draws."""
    record = board_fire(meta)
    if record is None:
        return None
    section = {key: record.get(key) for key in _BOARD_KEYS}
    section["points"] = [
        {"frame": point["dump_frame"], "range_bin": _bin(point["range_bin"])}
        for point in record.get("points") or ()
        if point.get("range_bin") is not None
    ]
    return section


def _points(points) -> list[dict]:
    return [{"t_ms": _ms(p.timestamp_us), "range_bin": _bin(p.range_bin)} for p in points]


def _club_points(result: fr.ReplayResult) -> list[dict]:
    """The club track's points, each with the acquisition it belongs to.

    Within one capture the track is dropped and acquired again, often on
    something else (the follow-through, a leg, the ball). ``segment`` counts
    the acquisitions so the picture draws each run as its own line instead of
    one line from track to track.
    """
    segment = 0
    segment_at: dict[int, int] = {}
    for frame in result.frames:
        if frame.track_why == "acquired":
            segment += 1
        segment_at[frame.frame] = segment
    return [
        {**point, "frame": summary.frame, "segment": segment_at.get(summary.frame, 0)}
        for point, summary in zip(_points(result.points), result.points)
    ]


# A board point and a replay point are the same point when they agree this closely (bins).
_SAME_POINT_BINS = 0.05


def _club_agreement(board: dict | None, replay: dict) -> dict | None:
    """How many of the board's own club points the replay's club track also took.

    The replay starts cold on the few frames the dump kept, so its club track
    is only what the board did when this says so. A board point counts when
    the replay took the same bin on the same dump frame; ``frame_shift`` is -1
    when they agree one frame earlier instead, which happens on captures where
    the board's frame stamp runs one ahead of the frame the dump holds.

    None when there is nothing to compare: no fire record, no points in it, or
    no replay.
    """
    if not board or not board.get("points") or not replay.get("ok"):
        return None
    club = {point["frame"]: point["range_bin"] for point in replay["club_points"]}

    def matched(shift: int) -> int:
        return sum(
            1
            for point in board["points"]
            if point["frame"] + shift in club
            and abs(club[point["frame"] + shift] - point["range_bin"]) <= _SAME_POINT_BINS
        )

    same, earlier = matched(0), matched(-1)
    return {
        "board_points": len(board["points"]),
        "matched": max(same, earlier),
        "frame_shift": -1 if earlier > same else 0,
    }


def _replay_section(raw: bytes, options: ViewerOptions) -> dict:
    """The firmware C replayed over the dump: its targets, club and ball."""
    with _REPLAY_LOCK:
        result = fr.replay_dump(raw, replay_config(options))
    targets = [
        {"t_ms": _ms(frame.timestamp_us), "range_bin": _bin(target.range_bin)}
        for frame in result.frames
        for target in frame.targets
    ]
    fit = result.impact_fit
    impact_us = getattr(fit, "impact_us", None) if fit is not None else None
    fired = result.fired_frame
    fired_us = next((frame.timestamp_us for frame in result.frames if frame.frame == fired), None)
    fired_ms = None if fired_us is None else _ms(fired_us)
    return {
        "ok": True,
        "targets": targets,
        "club_points": _club_points(result),
        "ball_points": _points(p for p in result.ball_points if p.held),
        "ball_dropped": _points(p for p in result.ball_points if not p.held),
        "fired_frame": fired,
        "fired_ms": fired_ms,
        "impact_ms": None if impact_us is None else _ms(impact_us),
        "band": [_bin(edge) for edge in result.band] if result.band is not None else None,
        "aim_bin": _bin(result.config.destination),
        # The firmware's own one-line verdicts at the end of the replay.
        "status": {
            "club_track": result.status,
            "shot": result.shot_status,
            "ball_track": result.ball_status,
            "impact": result.impact_status,
        },
    }


def _guarded_replay(raw: bytes, options: ViewerOptions) -> dict:
    try:
        return _replay_section(raw, options)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # No compiler, no firmware folder, a dump the replay cannot take: say so
        # where the tracks would draw, and keep the map.
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def build_shot_view(
    raw: bytes,
    *,
    iwr_config: Mapping[str, Any] | None = None,
    options: ViewerOptions | None = None,
    replay: bool = True,
) -> dict:
    """One capture as the debug panel draws it.

    ``iwr_config`` is the server's IWR6843 runtime config (the trigger's bin
    and SNR, the tee tape, the ball tracker's SNR): the replay runs with it,
    and with the dump's fire record over it. ``options`` replaces both, for a
    recording whose settings are known (``ViewerOptions.for_recording``).
    ``replay=False`` skips the firmware replay and returns the map and the
    board's record alone.

    Raises what ``parse_dump`` raises on bytes that are not a dump.
    """
    meta, cube = parse_dump(raw)
    grid = mti_map(meta, cube)
    if options is None:
        options = viewer_options(meta, iwr_config)
    cells = [value for row in grid["mti_db"] for value in row if value is not None]
    board = _board_section(meta)
    replayed = _guarded_replay(raw, options) if replay else {"ok": False, "error": "replay not run"}
    return {
        "n_frames": int(meta["n_frames"]),
        "timestamps_ms": [_ms(t) for t in fr.frame_timestamps_us(meta)],
        "bin0": int(grid["bin0"]),
        "bin_width_m": bin_width_m(),
        # dB to one decimal; null where a frame stored no bin or the bin is empty.
        "mti_db": [[None if v is None else round(v, 1) for v in row] for row in grid["mti_db"]],
        "db_range": [round(min(cells), 1), round(max(cells), 1)] if cells else None,
        # The frame the board froze on: the frames before it are from before the fire.
        "freeze_frame": fr.freeze_frame(meta),
        "tee_bin": tee_bin_for(options),
        "board": board,
        "replay": replayed,
        # The replay checked against the board's own record, for this shot.
        "club_agreement": _club_agreement(board, replayed),
    }


__all__ = ["build_shot_view", "viewer_options"]
