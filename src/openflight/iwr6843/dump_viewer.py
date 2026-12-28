"""Everything the dump viewer draws for one ``.l3dump``, as plain JSON.

``scripts/iwr6843/dump_viewer`` serves a page that plots a capture as a
range x time x power surface, timelines of the trigger decisions and a
per-frame inspector. This module does the work behind it so it can be tested
without a browser:

* the per-bin maps come from :func:`firmware_replay.bin_observations`, the
  exact ``l3_verticalResidual`` observations the R4F scores, so the colours
  on the page are the numbers the trigger saw;
* the firmware verdicts come from :func:`firmware_replay.replay_dump`, the
  compiled ``l3_*.c`` trigger, club track, impact, shot and ball tracker.

A failure in the replay (no C compiler, a raw-ADC dump the firmware path
cannot take) is reported in the result instead of hiding the rest.
"""

from __future__ import annotations

import json
import math
import re
import struct
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

import numpy as np

from openflight.iwr6843 import firmware_replay as fr, self_trigger as st
from openflight.iwr6843.board_calibration import BoardCalibration
from openflight.iwr6843.calibration import (
    ARRAY_DEPTH_M,
    DEFAULT_PITCH_DEG,
    antenna_range_m,
    calibration_range_bias_m,
    resolve_calibration_path,
    resolve_range_correction_m,
)
from openflight.iwr6843.dump import is_range_snapshot, parse_dump, parse_header, range_data
from openflight.iwr6843.firmware_host import OBS_WAVELENGTH_M
from openflight.iwr6843.labels import OBJECTS, Labels
from openflight.iwr6843.swing_zone import (
    SwingZone,
    check_points,
    tee_forward_m,
    zone_cfg_dict,
    zone_summary,
)
from openflight.iwr6843.tracking import RANGE_SPAN_M, same_tx_loop_period_s
from openflight.iwr6843.trigger_aim import REFERENCE_RANGE_BIAS_M, tape_bin

_TRIGGER_CFG = re.compile(r"triggerCfg\s+(\d+)\s+([0-9.]+)\s+(\d+)")
# Floor for log power so empty bins plot instead of turning into -inf.
_POWER_FLOOR = 1.0


@dataclass(frozen=True)
class ViewerOptions:  # pylint: disable=too-many-instance-attributes
    """What the page lets you change before a run. None means "use the default"."""

    tee_bin: int | None = st.FIRMWARE_TRIGGER_DEFAULT_BIN  # None: from tee_range_m
    # A locked ball's bin, as `--iwr6843-ball-detector follow` aims at it.
    # None, the kiosk's default (ball detector off): the trigger aims at the tee.
    dest_bin: int | None = None
    # ball cfg followLeadBins (firmware 1.0.6, #386): with dest_bin, the
    # trigger aims this many bins short of the ball.
    follow_lead_bins: int = 0
    snr: float = st.FIRMWARE_TRIGGER_DEFAULT_SNR  # the trigger's (triggerCfg)
    stat: str = "peak"
    subbin: str = "parabolic"
    post_from_frame: int | None = None
    stop_at_fire: bool = False
    pitch_deg: float = DEFAULT_PITCH_DEG
    tee_range_m: float = st.DEFAULT_TEE_RANGE_M
    # The array's depth behind the enclosure front tee_range_m is taped from:
    # the session log's when it has one, else the openflight-enclosure#12 front's.
    array_depth_m: float = ARRAY_DEPTH_M
    ball_hypotheses: bool | None = None  # the ball search; None: the firmware default
    # The tee band's width, placed automatically; 0 turns it off.
    band_bins: float | None = st.TEE_BAND_DEFAULT_BINS
    ball_snr: float | None = st.FIRMWARE_BALL_DEFAULT_SNR  # the ball tracker's (trackCfg ballSnr)
    # This board's calibration (the kiosk's: ~/.config/openflight, else the
    # reference) for the elements, azimuth offset, range bias and radar
    # height, so positions are the board's; pitch_deg above still sets the tilt.
    board_calibration: bool = True
    # The rig's mount (#431): the antenna centre and the resting ball centre
    # above the ground, for the ball fit and the swing zone alike. None: the
    # board calibration's (above), as the session log or manifest may set.
    radar_height_m: float | None = None
    ball_height_m: float | None = None
    # The swing zone (l3_zone.h); None keeps the firmware's starting value.
    zone_short_m: float | None = None
    zone_past_m: float | None = None
    zone_half_width_m: float | None = None
    zone_lateral_m: float | None = None
    zone_min_height_m: float | None = None
    zone_max_height_m: float | None = None

    @classmethod
    def from_mapping(cls, raw: dict) -> ViewerOptions:
        """Build from query/JSON values; blank strings are "not set", unknown keys an error."""
        return cls(**cls._parse(raw))

    @classmethod
    def for_recording(cls, raw: dict) -> ViewerOptions:
        """Options to replay a recorded capture as the board ran it: what the
        session log says (``raw``, as ``from_mapping``) over the settings the
        recordings were made with (triggerCfg snr 6, ball snr 3, the tee bin
        from the slant range, no tee band), not today's defaults. The range
        gate that froze them is gone; the replay fires on the club track."""
        recorded = {
            "tee_bin": None,
            "dest_bin": None,
            "snr": fr.DEFAULT_SNR,
            "ball_snr": fr.DEFAULT_BALL_SNR,
            "band_bins": 0.0,
        }
        return cls(**{**recorded, **cls._parse(raw)})

    @classmethod
    def _parse(cls, raw: dict) -> dict:
        """The set values of ``raw`` converted to their field types."""
        known = {f.name: f for f in fields(cls)}
        unknown = sorted(set(raw) - set(known))
        if unknown:
            raise ValueError(f"unknown options: {', '.join(unknown)}")
        values: dict = {}
        for name, value in raw.items():
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            kind = str(known[name].type)
            if "bool" in kind:
                values[name] = (
                    value
                    if isinstance(value, bool)
                    else str(value).lower()
                    in (
                        "1",
                        "true",
                        "yes",
                        "on",
                    )
                )
            elif "int" in kind:
                values[name] = int(value)
            elif "float" in kind:
                values[name] = float(value)
            else:
                values[name] = str(value)
        return values


def bin_width_m(fft_size: int = fr.DEFAULT_FFT_SIZE) -> float:
    """Metres per range-FFT bin: every cfg keeps a 6 m span."""
    return RANGE_SPAN_M / fft_size


def kiosk_range_terms(calibration_path: str | Path | None = None) -> tuple[float, float | None]:
    """The range bias and correction the kiosk aims with (#386): the
    calibration's ``range_bias_const_m`` and ``range_correction_m`` (None:
    unmeasured, or out of range). No calibration file: the reference bias."""
    path = resolve_calibration_path() if calibration_path is None else Path(calibration_path)
    if not path.is_file():
        return REFERENCE_RANGE_BIAS_M, None
    try:
        correction, _ = resolve_range_correction_m(None, path)
    except ValueError:
        correction = None
    return calibration_range_bias_m(path), correction


def tee_bin_for(
    options: ViewerOptions,
    fft_size: int = fr.DEFAULT_FFT_SIZE,
    *,
    calibration_path: str | Path | None = None,
) -> int:
    """The firmware tee bin: the explicit one, else where the kiosk aims, the
    tape bin (``tee_range_m`` is measured from the enclosure front, as the
    session log holds it, plus the array depth, the range bias and the
    correction; ``trigger_aim.tape_bin``)."""
    if options.tee_bin is not None:
        return options.tee_bin
    bias, correction = kiosk_range_terms(calibration_path)
    return tape_bin(
        antenna_range_m(options.tee_range_m, options.array_depth_m), bias, correction, fft_size
    )


def _finite(value: float | None) -> float | None:
    """JSON has no NaN or infinity; both become null."""
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _db(values: np.ndarray) -> np.ndarray:
    """Power in dB; at or below the floor (an empty bin, the MTI-cancelled zero
    Doppler bin) is NaN, so it plots as a gap rather than a pit."""
    values = np.asarray(values, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(values > _POWER_FLOOR, 10.0 * np.log10(values), np.nan)


def _grid(rows: list[np.ndarray], starts: list[int], bin0: int, width: int) -> list[list]:
    """Per-frame local rows on the global bins ``bin0 .. width - 1``, null where not stored."""
    out = []
    for row, start in zip(rows, starts, strict=True):
        line: list = [None] * (width - bin0)
        for local, value in enumerate(row):
            if bin0 <= start + local < width:
                line[start + local - bin0] = _finite(value)
        out.append(line)
    return out


def _frame_windows(meta: dict, ranged: np.ndarray) -> list[tuple[int, int]]:
    """Each frame's (first global bin, bin count) as the maps lay it out."""
    n_frames = ranged.shape[0]
    if not is_range_snapshot(meta):
        # A raw-ADC dump range-FFTs to every bin of every frame.
        return [(0, ranged.shape[-1] // 2) for _ in range(n_frames)]
    return [fr.frame_window(meta, frame) for frame in range(n_frames)]


def mti_map(meta: dict, cube: np.ndarray) -> dict:
    """``frame_maps``' ``mti_db`` alone, on the same global-bin axis.

    The cheap part of the page (no static, velocity or range-Doppler maps),
    for the kiosk's picture of the last shot (``shot_view``).
    """
    ranged = range_data(meta, cube)
    n_tx = int(meta["n_tx"])
    windows = _frame_windows(meta, ranged)
    bin0 = min(start for start, _ in windows)
    width = max(start + count for start, count in windows)
    rows = [
        _db(fr.bin_observation_table(ranged, frame, 0, count, n_tx)["energy"].astype(float))
        for frame, (_, count) in enumerate(windows)
    ]
    starts = [start for start, _ in windows]
    return {"bin0": bin0, "width": width, "mti_db": _grid(rows, starts, bin0, width)}


def frame_maps(meta: dict, cube: np.ndarray) -> dict:
    """Range x time maps on a global-bin axis, plus each frame's range-Doppler map.

    ``mti_db``: the burst-MTI residual energy the trigger scores
    (``l3_verticalResidual`` energy). ``static_db``: the loop-mean return, the
    stationary scene (ball, tee, hands). ``velocity``: the lag-1 Doppler
    radial velocity per bin, aliased as the firmware reads it.
    ``range_doppler_db``: per frame, an FFT over the loops of the MTI
    residual, summed over the vertical channels.
    """
    ranged = range_data(meta, cube)
    _, chirps, n_rx, _ = ranged.shape
    n_tx = int(meta["n_tx"])
    loops = chirps // n_tx
    loop_period_s = same_tx_loop_period_s(n_tx)
    windows = _frame_windows(meta, ranged)
    bin0 = min(start for start, _ in windows)
    width = max(start + count for start, count in windows)
    tx = list(fr.vertical_tx_indices(n_tx))
    mti, static, velocity, doppler = [], [], [], []
    for frame, (start, count) in enumerate(windows):
        table = fr.bin_observation_table(ranged, frame, 0, count, n_tx)
        mti.append(_db(table["energy"].astype(float)))
        phase = np.arctan2(table["r1Im"], table["r1Re"]).astype(float)
        velocity.append(phase * OBS_WAVELENGTH_M / (4.0 * math.pi * loop_period_s))
        data = ranged[frame, :, :, :count].reshape(loops, n_tx, n_rx, count)[:, tx]
        static.append(_db((np.abs(data.mean(axis=0)) ** 2).sum(axis=(0, 1))))
        residual = data - data.mean(axis=0, keepdims=True)
        spectrum = np.fft.fftshift(np.fft.fft(residual, axis=0), axes=0)
        doppler.append(_db((np.abs(spectrum) ** 2).sum(axis=(1, 2))))
    starts = [start for start, _ in windows]
    velocity_span = OBS_WAVELENGTH_M / (4.0 * loop_period_s)
    return {
        "bin0": bin0,  # the global bin of every grid row's first column
        "width": width,  # one past the last global bin
        "starts": starts,
        "counts": [count for _, count in windows],
        "mti_db": _grid(mti, starts, bin0, width),
        "static_db": _grid(static, starts, bin0, width),
        "velocity_mps": _grid(velocity, starts, bin0, width),
        "range_doppler_db": [
            [[_finite(v) for v in row] for row in frame_map.T] for frame_map in doppler
        ],  # [frame][local bin][doppler bin]
        "doppler_axis_mps": [
            _finite(v) for v in np.linspace(-velocity_span, velocity_span, loops, endpoint=False)
        ],
        "velocity_span_mps": velocity_span,
    }


def _jsonable(value):
    """Dataclasses, tuples and floats from the replay made JSON-safe."""
    if hasattr(value, "__dataclass_fields__"):
        return {
            f.name: _jsonable(getattr(value, f.name))
            for f in fields(value)
            if f.repr  # the ctypes state is repr=False
        }
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, float):
        return _finite(value)
    return value


# The drawn segment of a fitted track: from this long before its crossing.
FIT_LINE_SPAN_US = 12_000.0  # the K = 4 points at 3 ms frames


def _impact_fit_json(result: fr.ReplayResult) -> dict | None:
    """The impact fit with, per kept track, the fitted line as two (t_us, range_m) points.

    Every number is run through ``_finite`` before it reaches JSON: a track
    with a non-finite speed or time drops its line instead of poisoning the
    whole payload.
    """
    if result.impact_fit is None:
        return None
    ball_m = result.config.destination * bin_width_m(result.config.fft_size)
    out = _jsonable(result.impact_fit)
    for name, track in result.impact_fit.tracks.items():
        line = None
        if track.why == "ok" and track.time_us is not None:
            t0 = track.time_us - FIT_LINE_SPAN_US
            r0 = ball_m + track.speed_mps * (t0 - track.time_us) * 1e-6
            points = [_finite(t0), _finite(r0), _finite(track.time_us), _finite(ball_m)]
            if all(v is not None for v in points):
                t0, r0, t1, r1 = points
                line = [[t0, r0], [t1, r1]]
        out["tracks"][name]["line"] = line
    return out


def board_for(options: ViewerOptions) -> BoardCalibration:
    """The calibration a run uses: this board's (as the kiosk loads it) or
    identity elements, with the page's pitch either way."""
    board = (
        BoardCalibration.from_file(resolve_calibration_path())
        if options.board_calibration
        else BoardCalibration.identity()
    )
    heights = {}
    if options.radar_height_m is not None:
        heights["radar_height_m"] = float(options.radar_height_m)
    if options.ball_height_m is not None:
        heights["tee_ball_height_m"] = float(options.ball_height_m)
    return replace(board, pitch_deg=options.pitch_deg, **heights)


# The ball fit's defaults (l3_ball_fit) when a height is outside the firmware's limits.
_FIT_HEIGHTS = (
    ("ball.fit.radarHeightM", "radar_height_m", BoardCalibration.radar_height_m),
    ("ball.fit.teeBallHeightM", "ball_height_m", BoardCalibration.tee_ball_height_m),
)


def heights_used(board: BoardCalibration) -> dict:
    """The radar and ball heights a replay uses: the board's when the
    firmware's ``trackCfg fitGeom`` limits allow them, else the firmware's
    default (``*_source`` "firmware default"; other sources come from
    ``height_sources``)."""
    overrides = board.tunable_overrides()
    used = {}
    for name, key, default in _FIT_HEIGHTS:
        used[key] = overrides.get(name, default)
        if name not in overrides:
            used[key.replace("_height_m", "_source")] = "firmware default"
    return used


def height_sources(options: ViewerOptions, context_defaults: dict | None) -> dict:
    """Where each height came from: "page" when the option was set by hand,
    "session" when it matches what the session log or manifest offered, and
    "board calibration" when unset."""
    offered = context_defaults or {}
    sources = {}
    for key in ("radar_height_m", "ball_height_m"):
        value = getattr(options, key)
        if value is None:
            source = "board calibration"
        elif offered.get(key) is not None and math.isclose(float(offered[key]), float(value)):
            source = "session"
        else:
            source = "page"
        sources[key.replace("_height_m", "_source")] = source
    return sources


def zone_section(
    points: list[fr.PointSummary], tee_bin: int, board: BoardCalibration, options: ViewerOptions
) -> dict:
    """The swing zone around the tee bin's range and each club point's verdict."""
    zone = SwingZone(
        short_m=options.zone_short_m,
        past_m=options.zone_past_m,
        half_width_m=options.zone_half_width_m,
        lateral_m=options.zone_lateral_m,
        min_height_m=options.zone_min_height_m,
        max_height_m=options.zone_max_height_m,
    )
    lib = fr._default_library()  # pylint: disable=protected-access
    used = heights_used(board)  # the fit's heights, so the zone and the fit agree
    tee_x = tee_forward_m(tee_bin * bin_width_m(), used["radar_height_m"], used["ball_height_m"])
    cfg = zone.cfg(lib, tee_x, used["radar_height_m"])
    verdicts = check_points(lib, cfg, points)
    return {
        "cfg": zone_cfg_dict(cfg),
        "verdicts": [list(v.reasons) for v in verdicts],
        "summary": zone_summary(verdicts),
    }


def replay_config(options: ViewerOptions) -> fr.ReplayConfig:
    """The firmware replay's settings for the page's options: the tracks and the
    placed labels both use these, so they share one golf frame."""
    board = board_for(options)
    return fr.ReplayConfig(
        **board.replay_overrides(),
        tee_bin=tee_bin_for(options),
        dest_bin=options.dest_bin,
        follow_lead_bins=options.follow_lead_bins,
        snr=options.snr,
        stat=options.stat,
        subbin=options.subbin,
        post_from_frame=options.post_from_frame,
        stop_at_fire=options.stop_at_fire,
        ball_hypotheses=options.ball_hypotheses,
        band_bins=options.band_bins,
        ball_snr=options.ball_snr,
        # The rig's heights for the ball fit, as trackCfg fitGeom gives the board (#431).
        overrides=board.tunable_overrides(),
    )


def place_labels(raw: bytes, labels: Labels, options: ViewerOptions) -> dict:
    """Each labelled object's points placed in the golf frame, as the board
    places a tracked point (``fr.place_points``), for the down-the-line view."""
    config = replay_config(options)
    return {
        obj: _jsonable(
            fr.place_points(raw, [(p.frame, p.range_bin) for p in labels.points(obj)], config)
        )
        for obj in OBJECTS
    }


def firmware_section(raw: bytes, meta: dict, cube: np.ndarray, options: ViewerOptions) -> dict:
    """The compiled firmware's replay, with each frame's watched-stat peak against its threshold."""
    board = board_for(options)
    config = replay_config(options)
    result = fr.replay_dump(raw, config)
    n_tx = int(meta["n_tx"])
    watched = []
    for frame in result.frames:
        start, _ = fr.frame_window(meta, frame.frame)
        if frame.count <= 0:
            watched.append(None)
            continue
        table = fr.bin_observation_table(
            cube, frame.frame, frame.first_bin - start, frame.count, n_tx
        )
        values = table[options.stat].astype(float)
        best = int(np.argmax(values))
        watched.append({"bin": frame.first_bin + best, "stat": _finite(values[best])})
    return {
        "config": asdict(config),
        "frames": _jsonable(result.frames),
        "watched_peak": watched,
        "points": _jsonable(result.points),
        "zone": zone_section(list(result.points), config.tee_bin, board, options),
        "calibration": str(resolve_calibration_path()) if options.board_calibration else None,
        "ball_points": _jsonable(result.ball_points),
        "fired_frame": result.fired_frame,
        "impact_timestamp_us": result.impact_timestamp_us,
        "delivery": _jsonable(result.delivery),
        "launch": _jsonable(result.launch),
        "ball_angle": _jsonable(result.ball_angle),
        "speed_mps": _finite(result.speed_mps),
        "longest_run": result.longest_run,
        "acquisitions": result.acquisitions,
        "track_counters": result.track_counters,
        "trigger_summary": result.trigger_summary,
        "report": fr.format_report(result, points=True),
        "band": list(result.band) if result.band is not None else None,
        "range_frame": result.range_frame,
        "ball_range_m": _finite(result.config.destination * bin_width_m(result.config.fft_size)),
        "impact_fit": _impact_fit_json(result),
        # The swings the replayed trigger did not fire on (#427), newest first.
        "near_misses": [
            {**miss.as_dict(), "summary": miss.summary()} for miss in result.near_misses
        ],
    }


def _guarded(builder, *args) -> dict:
    try:
        return {"ok": True, **builder(*args)}
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # One broken replay must not blank the page: report it where it would draw.
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def board_fire(meta: dict) -> dict | None:
    """What the board says about its own fire (#386, #387), None without one.

    A version 11 or 12 dump's fire record, when the board fired: why it fired,
    the bin it aimed at and the configured tee. Version 12 adds the aim's
    source (tee, ball or fallback), the locked ball's bin, the follow lead and
    the frame-to-``Triggered`` time; on version 11 those are None.

    The record's ``frame`` and its club points' frames count pre frames
    captured (``gPreFramesCaptured``), and the board freezes on the fire, so
    the fire is the last pre frame (``freeze_frame - 1``) and a point taken
    ``n`` frames earlier is ``n`` dump frames before it. ``fire_frame`` and
    each point's ``dump_frame`` are those dump indices; None, and the point
    left out, when the dump cannot place them (no freeze frame, or the point
    is older than the frames kept).
    """
    record = meta.get("fire_record")
    if not record or not record.get("valid"):
        return None
    keys = (
        "source",
        "cause",
        "dest_bin",
        "tee_bin",
        "dest_source",
        "locked_bin",
        "lead_bins",
        "notice_us",
        "snr",
        "floor",
        "threshold",
        "track_why",
        "leave_fired",
        "offset_ms",
    )
    summary = {key: record.get(key) for key in keys}
    freeze = fr.freeze_frame(meta)
    fire_frame = freeze - 1 if freeze is not None and freeze > 0 else None
    points = []
    for point in record.get("points") or ():
        if fire_frame is None:
            break
        dump_frame = fire_frame - (int(record["frame"]) - int(point["frame"]))
        if 0 <= dump_frame <= fire_frame:
            points.append(
                {
                    "dump_frame": dump_frame,
                    "range_bin": point["range_bin"],
                    "radial_velocity_mps": point["radial_velocity_mps"],
                    "energy": point["energy"],
                }
            )
    summary["fire_frame"] = fire_frame
    summary["impact_ms"] = board_impact_ms(record, meta, fire_frame)
    band = record.get("band")
    summary["band"] = [band["lo_bin"], band["hi_bin"]] if band else None
    # The trigger's region: approach bins short of the destination to past bins beyond.
    summary["region"] = [
        int(record["dest_bin"]) - int(record.get("approach_bins") or 0),
        int(record["dest_bin"]) + int(record.get("past_bins") or 0),
    ]
    summary["trig_frames"] = record.get("trig_frames")
    summary["horizon_ms"] = float(record.get("horizon_s") or 0.0) * 1000.0
    for key in ("end_m", "end_min_mps", "leave_speed_mps", "leave_start_bin"):
        summary[key] = record.get(key)
    first = int(record.get("max_first_bin") or 0)
    summary["max_stat"] = [[first + i, v] for i, v in enumerate(record.get("max_stat") or ())]
    summary["points"] = points
    summary["points_held"] = len(record.get("points") or ())
    summary["version"] = int(meta.get("version", 0))
    return _jsonable(summary)


def fire_record_options(meta: dict) -> dict:
    """Replay options from the dump's own fire record: what the board ran.

    The tee bin and the SNR in force; with a locked ball the trigger aimed
    at (follow mode), its bin and the follow lead. Version 12 says so with
    ``dest_source``; on version 11 (firmware 1.0.5, no lead) an aim off the
    tee bin is the locked ball. ``on`` mode locks a ball without aiming at
    it, and the record has no lock then, so such a replay places the ball
    at the tee. {} without a valid record.
    """
    record = meta.get("fire_record")
    if not record or not record.get("valid"):
        return {}
    tee_bin = int(record["tee_bin"])
    options = {"tee_bin": tee_bin, "follow_lead_bins": 0, "snr": float(record["snr"])}
    if record.get("dest_source") is not None:
        if record["dest_source"] == "ball" and record.get("locked_bin") is not None:
            options["dest_bin"] = int(record["locked_bin"])
            options["follow_lead_bins"] = int(record.get("lead_bins") or 0)
    elif int(record["dest_bin"]) != tee_bin:
        options["dest_bin"] = int(record["dest_bin"])
    return options


def _dump_fire_options(dump_path: Path) -> dict:
    """``fire_record_options`` for a dump on disk; {} when its header doesn't parse."""
    try:
        return fire_record_options(parse_header(dump_path.read_bytes()))
    except (OSError, ValueError, KeyError, struct.error):
        return {}


def board_impact_ms(record: dict, meta: dict, fire_frame: int | None) -> float | None:
    """The impact the board's fire predicted, in ms on the dump's clock.

    The board stamps frame ``k`` as ``k`` x its frame period, and the record's
    ``frame`` is the fire frame's ``k``, so the impact sits ``impact_us`` less
    that stamp (wrap-safe, as the firmware takes it) after the fire frame.
    None when the dump has no frame period or cannot place the fire.
    """
    period = int(meta.get("frame_period_us") or 0)
    if fire_frame is None or period <= 0 or record.get("impact_us") is None:
        return None
    stamps = fr.frame_timestamps_us(meta)
    if not 0 <= fire_frame < len(stamps):
        return None
    fire_stamp = (int(record["frame"]) * period) & 0xFFFFFFFF
    delta = (int(record["impact_us"]) - fire_stamp) & 0xFFFFFFFF
    if delta >= 2**31:
        delta -= 2**32
    return (stamps[fire_frame] + delta) / 1000.0


def clutter_section(meta: dict) -> dict | None:
    """The board's clutter map (dump v10+): each bin's static return as the
    idle frames saw it (mean and deviation, in the trigger statistic's
    units), how many frames saw it, and the range window. None without one."""
    clutter = meta.get("clutter_map")
    if not clutter:
        return None
    first = int(clutter["first_bin"])
    return {
        "bins": [first + i for i in range(int(clutter["count"]))],
        "avg": _jsonable(list(clutter["avg"])),
        "dev": _jsonable(list(clutter["dev"])),
        "seen": list(clutter["seen"]),
        "updates": int(clutter["updates"]),
        "window": meta.get("range_window"),
    }


def analyze_dump(raw: bytes, options: ViewerOptions | None = None) -> dict:
    """The whole page's data for one capture."""
    options = options or ViewerOptions()
    meta, cube = parse_dump(raw)
    timestamps = fr.frame_timestamps_us(meta)
    width_m = bin_width_m()
    header = {
        k: v
        for k, v in meta.items()
        if k not in ("range_bin_starts", "range_bin_counts", "frame_time_offsets_us", "iq8_scales")
    }
    return {
        "meta": _jsonable(header),
        "n_frames": int(meta["n_frames"]),
        "timestamps_ms": [t / 1000.0 for t in timestamps],
        "bin_width_m": width_m,
        # A saved capture's pre/post boundary: the frame the board froze on.
        "freeze_frame": fr.freeze_frame(meta),
        "board_fire": board_fire(meta),
        "clutter": clutter_section(meta),
        "heights": {**height_sources(options, None), **heights_used(board_for(options))},
        "tee_bin": tee_bin_for(options),
        "options": asdict(options),
        "maps": frame_maps(meta, cube),
        "firmware": _guarded(firmware_section, raw, meta, cube, options),
    }


def parse_trigger_cfg(text: str | None) -> dict:
    """``triggerCfg <bin> <snr> <on>`` -> viewer options, {} when absent or off."""
    match = _TRIGGER_CFG.search(text or "")
    if not match or int(match.group(3)) == 0:
        return {}
    return {"tee_bin": int(match.group(1)), "snr": float(match.group(2))}


def kiosk_config_options(iwr: dict) -> dict:
    """Viewer options from the kiosk's IWR6843 settings: the session log's
    ``config.iwr6843`` at the start, which is the server's runtime config.

    The trigger's bin and SNR (``triggerCfg``), the tee tape and array depth,
    the tilt the board's fit ran, the rig's heights and the ball tracker's SNR;
    only the keys the settings give.
    """
    options = parse_trigger_cfg(iwr.get("self_trigger"))
    if iwr.get("tee_slant_range_m") is not None:
        options["tee_range_m"] = float(iwr["tee_slant_range_m"])
    if iwr.get("array_depth_m") is not None:
        options["array_depth_m"] = float(iwr["array_depth_m"])
    # The tilt the board's fit ran: tilt_deg plus the enclosure's pitch
    # when an inclinometer was read at startup (board_tilt_deg).
    tilt = iwr.get("board_tilt_deg")
    if tilt is None:
        tilt = iwr.get("tilt_deg")
    if tilt is not None:
        options["pitch_deg"] = float(tilt)
    for key in ("radar_height_m", "ball_height_m"):  # the rig's mount (#431)
        if iwr.get(key) is not None:
            options[key] = float(iwr[key])
    if iwr.get("ball_snr") is not None:
        options["ball_snr"] = float(iwr["ball_snr"])
    return options


def _read_jsonl(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a torn last line from a killed session
    return rows


def manifest_options(dump_path: Path) -> dict:
    """The options the folder's ``manifest.json`` sets for this dump, as the tests replay it.

    Only keys the manifest actually gives (default merged with the file's own
    entry) that are also viewer options; ``null`` means "not set". Empty when
    there is no manifest or it yields no tee bin.
    """
    try:
        entry = fr.recording_entry(dump_path)
    except ValueError:
        return {}
    known = {f.name for f in fields(ViewerOptions)}
    return {k: v for k, v in entry.items() if k in known and v is not None}


def session_context(dump_path: Path, search_dirs: list[Path] | None = None) -> dict | None:
    """The session log entry that saved this capture, and the options it implies.

    Looks through ``*.jsonl`` in the dump's folder, its parent and the
    parent's ``session_logs`` (or ``search_dirs``) for an ``iwr6843_capture``
    whose ``capture_path`` names this file. The dump's own fire record (``fire_record_options``: what the board
    ran) overrides the session's triggerCfg, and the folder's manifest
    options (``manifest_options``) override both for the keys they set.
    Either alone makes a context (``session_file`` None) when no session
    mentions the dump. Returns None when none of the three exists.
    """
    context = _session_entry(dump_path, search_dirs)
    board = _dump_fire_options(dump_path)
    manifest = manifest_options(dump_path)
    if not board and not manifest:
        return context
    if context is None:
        context = {"session_file": None, "defaults": {}}
    context["defaults"] = {**context["defaults"], **board, **manifest}
    return context


def _ball_snr_at_capture(start_value, rows: list[dict], capture: dict) -> float | None:
    """The ball tracker's snr when the board saved ``capture``: the session's
    start value, then each menu change (``config_change`` with
    ``iwr6843_ball_snr``) logged before it. None (the firmware's own default,
    which depends on the firmware that ran) when neither sets it."""
    value = start_value
    for row in rows:
        if row is capture:
            break
        if row.get("type") == "config_change":
            changed = (row.get("config") or {}).get("iwr6843_ball_snr")
            if changed is not None:
                value = changed
    return None if value is None else float(value)


def _session_entry(dump_path: Path, search_dirs: list[Path] | None) -> dict | None:
    """The session log's view of this capture (``session_context`` without the manifest)."""
    name = dump_path.name
    dirs = search_dirs or [
        dump_path.parent,
        dump_path.parent.parent,
        dump_path.parent.parent / "session_logs",  # the trackman export layout
    ]
    for directory in dirs:
        if not directory.is_dir():
            continue
        for log in sorted(directory.glob("*.jsonl")):
            if name not in log.read_text(encoding="utf-8", errors="replace"):
                continue
            rows = _read_jsonl(log)
            capture = next(
                (
                    r
                    for r in rows
                    if r.get("type") == "iwr6843_capture"
                    and Path(str(r.get("capture_path", ""))).name == name
                ),
                None,
            )
            if capture is None:
                continue
            start = next((r for r in rows if r.get("type") == "session_start"), {})
            iwr = (start.get("config") or {}).get("iwr6843") or {}
            defaults = kiosk_config_options(iwr)
            defaults.pop("ball_snr", None)  # the menu may have changed it since the start
            ball_snr = _ball_snr_at_capture(iwr.get("ball_snr"), rows, capture)
            if ball_snr is not None:
                defaults["ball_snr"] = ball_snr
            shot = next(
                (
                    r
                    for r in rows
                    if r.get("type") == "shot_detected"
                    and r.get("shot_number") == capture.get("shot_number")
                ),
                None,
            )
            return {
                "session_file": log.name,
                "trigger_type": start.get("trigger_type"),
                "cfg": iwr.get("config"),
                "self_trigger": iwr.get("self_trigger"),
                "shot_number": capture.get("shot_number"),
                "ball_speed_mph": capture.get("ball_speed_mph"),
                "trigger_delta_ms": capture.get("trigger_delta_ms"),
                "capture_error": capture.get("capture_error"),
                "trigger_aim": capture.get("trigger_aim"),
                "measurement": capture.get("measurement"),
                "shot": _jsonable(shot) if shot else None,
                "defaults": defaults,
            }
    return None


__all__ = [
    "ViewerOptions",
    "analyze_dump",
    "board_fire",
    "board_impact_ms",
    "clutter_section",
    "bin_width_m",
    "fire_record_options",
    "height_sources",
    "heights_used",
    "firmware_section",
    "frame_maps",
    "kiosk_config_options",
    "mti_map",
    "parse_trigger_cfg",
    "replay_config",
    "session_context",
    "tee_bin_for",
]
