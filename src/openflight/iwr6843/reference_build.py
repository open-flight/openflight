"""Turn a recorded session and a reference monitor's export into a labelled dataset.

A shared session (#383) is a session JSONL, its ``.l3dump`` captures, the
setup manifest when the kiosk wrote one, and a TrackMan export (SwingSync
CSV). This module pairs each OpenFlight shot with its TrackMan shot and writes
the ``datasets`` layout: one capture and one ``ShotRecord`` sidecar per paired
shot, so ``scripts/analysis/reference_validation.py`` can score it.

Pairing does not trust either clock or the club setting. SwingSync stamps UTC
and the Pi local time, the two clocks drift by minutes, and the kiosk's club is
often left on the last club used. The shots whose ball speeds agree set the
offset; every shot is then paired on time alone, so a shot the OPS misread
still pairs and its error shows in the dataset.
"""

from __future__ import annotations

import csv
import json
import shutil
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

from openflight.iwr6843.datasets import RadarPosition, Reference, ShotRecord

KPH_TO_MPH = 0.621371
M_TO_YD = 1.093613
# |HLA| at or under this is labelled "straight"; beyond it, left or right.
SHAPE_STRAIGHT_DEG = 2.0
# OPS ball speed reads a few mph under TrackMan; a pair further apart is not
# the same shot.
DEFAULT_BALL_TOL_MPH = 10.0
DEFAULT_WINDOW_S = 15.0
# Once the offset is known, a shot pairs with the TrackMan shot closest in
# time, if within this; both clocks stamp to well under a second.
DEFAULT_MATCH_WINDOW_S = 3.0
# Candidate clock offsets matched in full, best supported first.
MAX_OFFSETS_TRIED = 40

# TrackMan's suffixes and the sign each gives: left/closed/out-to-in negative.
_NEGATIVE_SUFFIXES = ("l", "closed", "out-to-in")
_POSITIVE_SUFFIXES = ("r", "open", "in-to-out")


def parse_signed(text: str | None) -> float | None:
    """A TrackMan cell as a number: ``"1.890 L"`` is -1.89, ``"2.2° open"`` is
    2.2, ``"0.6° out-to-in"`` is -0.6. Blank or unreadable cells are None."""
    if text is None:
        return None
    cell = text.strip().replace("°", "").replace("�", "")
    if not cell:
        return None
    number, _, suffix = cell.partition(" ")
    try:
        value = float(number)
    except ValueError:
        return None
    suffix = suffix.strip().lower()
    if suffix in _NEGATIVE_SUFFIXES:
        return -abs(value)
    if suffix in _POSITIVE_SUFFIXES or not suffix:
        return value
    return None


@dataclass(frozen=True)
class TrackmanShot:
    """One TrackMan shot, in mph, degrees, rpm and yards; None where blank."""

    number: int
    time_utc: datetime
    club: str
    ball_speed_mph: float | None
    club_speed_mph: float | None
    vertical_launch_deg: float | None
    horizontal_launch_deg: float | None
    spin_rpm: float | None
    club_path_deg: float | None
    angle_of_attack_deg: float | None
    carry_yd: float | None


def _speed_factor(unit: str) -> float:
    return KPH_TO_MPH if unit.strip("[]").lower() in ("kph", "km/h") else 1.0


def _carry_factor(unit: str) -> float:
    return M_TO_YD if unit.strip("[]").lower() == "m" else 1.0


def load_swingsync(path: str | Path) -> list[TrackmanShot]:
    """A SwingSync TrackMan export: a header row, a units row, one row a shot.

    Speeds in kph and distances in metres are converted from the units row."""
    with open(path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    if len(rows) < 2:
        return []
    header = [name.strip() for name in rows[0]]
    units = dict(zip(header, rows[1])) if not rows[1][0].strip() else {}
    speed = _speed_factor(units.get("Ball speed", "mph"))
    carry = _carry_factor(units.get("Carry", "yd"))

    def scaled(cell: str | None, factor: float) -> float | None:
        value = parse_signed(cell)
        return None if value is None else value * factor

    shots: list[TrackmanShot] = []
    for row in rows[1:]:
        if not row or not row[0].strip().isdigit():
            continue
        cells = dict(zip(header, row))
        stamp = datetime.fromisoformat(cells["Date"].replace("Z", "+00:00"))
        shots.append(
            TrackmanShot(
                number=int(cells["Shot number"]),
                time_utc=stamp.replace(tzinfo=None) - (stamp.utcoffset() or timedelta(0)),
                club=cells.get("Club type", "").strip(),
                ball_speed_mph=scaled(cells.get("Ball speed"), speed),
                club_speed_mph=scaled(cells.get("Club speed"), speed),
                vertical_launch_deg=parse_signed(cells.get("Vertical Launch angle")),
                horizontal_launch_deg=parse_signed(cells.get("Horizontal Launch Angle")),
                spin_rpm=parse_signed(cells.get("Backspin")),
                club_path_deg=parse_signed(cells.get("Club path")),
                angle_of_attack_deg=parse_signed(cells.get("Angle of attack")),
                carry_yd=scaled(cells.get("Carry"), carry),
            )
        )
    return shots


@dataclass(frozen=True)
class SessionShot:
    """One OpenFlight shot from a session log, with its capture if it has one."""

    session_id: str
    number: int
    time_local: datetime
    ball_speed_mph: float
    capture: str | None  # .l3dump file name
    tee_bin: int | None
    logged: dict = field(default_factory=dict)


def _lcmf_fields(measurement: dict) -> dict:
    return {
        "lcmf_status": measurement.get("status"),
        "lcmf_vla_deg": measurement.get("launch_angle_deg"),
        "lcmf_tracker_quality": measurement.get("tracker_quality"),
        "lcmf_channels_deg": dict(measurement.get("components_deg") or {}),
    }


def _session_shot(session_id: str, shot: dict, capture: dict) -> SessionShot:
    measurement = capture.get("measurement") or {}
    fire = capture.get("fire_record") or {}
    onboard = shot.get("iwr6843_onboard") or {}
    ball = shot.get("ball_speed_raw_mph") or shot.get("ball_speed_mph")
    logged = {
        "ops_ball_speed_mph": ball,
        "ops_club_speed_mph": shot.get("club_speed_mph"),
        "spin_rpm": shot.get("spin_rpm"),
        "spin_at_upper_rail": shot.get("spin_at_upper_rail"),
        "displayed_vla_deg": shot.get("launch_angle_vertical"),
        "displayed_hla_deg": shot.get("launch_angle_horizontal"),
        "angle_source": shot.get("angle_source"),
        **_lcmf_fields(measurement),
        "onboard_verdict": onboard.get("verdict"),
        "onboard_ball_points": onboard.get("ball_points"),
        "fire_source": fire.get("source"),
        "fire_cause": fire.get("cause"),
        "club_setting": shot.get("club"),
        "pi_time": shot.get("timestamp"),
    }
    path = capture.get("capture_path")
    return SessionShot(
        session_id=session_id,
        number=int(shot["shot_number"]),
        time_local=datetime.fromisoformat(shot["timestamp"]),
        ball_speed_mph=float(ball),
        capture=Path(path.replace("\\", "/")).name if path else None,
        tee_bin=fire.get("tee_bin"),
        logged=logged,
    )


def load_session(path: str | Path) -> tuple[list[SessionShot], dict]:
    """Shots with a ball speed, and the session_start config (empty if absent)."""
    shots: dict[int, dict] = {}
    captures: dict[int, dict] = {}
    start: dict = {}
    session_id = Path(path).stem
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            entry = json.loads(line)
            kind = entry.get("type")
            if kind == "session_start":
                start = entry
                session_id = entry.get("session_id", session_id)
            elif kind == "shot_detected":
                shots[entry["shot_number"]] = entry
            elif kind == "iwr6843_capture":
                captures[entry["shot_number"]] = entry
    out = [
        _session_shot(session_id, shot, captures.get(number, {}))
        for number, shot in sorted(shots.items())
        if shot.get("ball_speed_raw_mph") or shot.get("ball_speed_mph")
    ]
    return out, start


@dataclass(frozen=True)
class Pairing:
    """Which OpenFlight shot is which TrackMan shot, and what was left over."""

    pairs: list[tuple[SessionShot, TrackmanShot]]
    offset_s: float  # Pi local time minus TrackMan UTC
    unpaired_session: list[SessionShot]
    unpaired_trackman: list[TrackmanShot]


def _signed_gap(shot: SessionShot, tm: TrackmanShot, offset_s: float) -> float:
    return (shot.time_local - tm.time_utc).total_seconds() - offset_s


def _match(
    session: Sequence[SessionShot],
    trackman: Sequence[TrackmanShot],
    offset_s: float,
    window_s: float,
    ball_tol_mph: float | None,
) -> list[tuple[SessionShot, TrackmanShot, float]]:
    """Closest pairs first, each shot used once. ``ball_tol_mph`` None pairs
    on time alone."""
    candidates = []
    for i, shot in enumerate(session):
        for j, tm in enumerate(trackman):
            gap = abs(_signed_gap(shot, tm, offset_s))
            if gap > window_s:
                continue
            if ball_tol_mph is not None and (
                tm.ball_speed_mph is None
                or abs(shot.ball_speed_mph - tm.ball_speed_mph) > ball_tol_mph
            ):
                continue
            candidates.append((gap, i, j))
    used_session: set[int] = set()
    used_tm: set[int] = set()
    out = []
    for gap, i, j in sorted(candidates):
        if i in used_session or j in used_tm:
            continue
        used_session.add(i)
        used_tm.add(j)
        out.append((session[i], trackman[j], gap))
    out.sort(key=lambda item: item[0].time_local)
    return out


def _speed_offset(
    session: Sequence[SessionShot],
    trackman: Sequence[TrackmanShot],
    window_s: float,
    ball_tol_mph: float,
) -> tuple[float, list[tuple[SessionShot, TrackmanShot, float]]] | None:
    """The clock offset that pairs the most speed-compatible shots (then the
    closest in time). Offsets are ranked first by how many proposals fall
    within ``window_s`` of them; only the best ``MAX_OFFSETS_TRIED`` are
    matched in full."""
    proposals = sorted(
        (shot.time_local - tm.time_utc).total_seconds()
        for shot in session
        for tm in trackman
        if tm.ball_speed_mph is not None
        and abs(shot.ball_speed_mph - tm.ball_speed_mph) <= ball_tol_mph
    )
    support = [
        (bisect_right(proposals, p + window_s) - bisect_left(proposals, p - window_s), p)
        for p in proposals
    ]
    support.sort(key=lambda item: (-item[0], item[1]))
    tried = list(dict.fromkeys(round(p) for _, p in support))[:MAX_OFFSETS_TRIED]
    best: tuple[tuple[int, float], float, list] | None = None
    for offset in tried:
        matched = _match(session, trackman, offset, window_s, ball_tol_mph)
        key = (len(matched), -sum(gap for *_, gap in matched))
        if best is None or key > best[0]:
            best = (key, float(offset), matched)
    return None if best is None or not best[2] else (best[1], best[2])


def pair_by_clock(
    session: Sequence[SessionShot],
    trackman: Sequence[TrackmanShot],
    *,
    window_s: float = DEFAULT_WINDOW_S,
    ball_tol_mph: float = DEFAULT_BALL_TOL_MPH,
    match_window_s: float = DEFAULT_MATCH_WINDOW_S,
) -> Pairing:
    """Pair shots without trusting either clock or the OPS ball speed.

    The shots whose ball speeds agree set the clock offset (the median of
    their gaps once a coarse offset has paired them); every shot is then
    paired on time alone within ``match_window_s``. A shot the OPS misread
    still pairs: its ball-speed error is what the dataset should show."""
    found = _speed_offset(session, trackman, window_s, ball_tol_mph)
    if found is None:
        return Pairing([], 0.0, list(session), list(trackman))
    coarse, agreeing = found
    offset = coarse + median(_signed_gap(s, tm, coarse) for s, tm, _ in agreeing)
    matched = _match(session, trackman, offset, match_window_s, None)
    paired_session = {id(s) for s, _, _ in matched}
    paired_tm = {tm.number for _, tm, _ in matched}
    return Pairing(
        pairs=[(s, tm) for s, tm, _ in matched],
        offset_s=offset,
        unpaired_session=[s for s in session if id(s) not in paired_session],
        unpaired_trackman=[tm for tm in trackman if tm.number not in paired_tm],
    )


@dataclass(frozen=True)
class Setup:
    """The rig as measured; from the manifest, else the session_start config."""

    firmware: str
    radar_config: str
    radar_to_ball_m: float  # tee tape plus the array depth
    radar_height_m: float
    pitch_deg: float

    @classmethod
    def from_manifest(cls, manifest: dict) -> Setup:
        """From the kiosk's setup manifest (firmware 1.0.5 on)."""
        geometry = manifest["geometry"]
        iwr = manifest["iwr6843"]
        firmware = iwr.get("firmware") or {}
        pitch = (iwr.get("board_calibration") or {}).get("pitch_deg", geometry["tilt_deg"])
        return cls(
            firmware=f"{firmware.get('version', '?')} ({firmware.get('git', '?')})",
            radar_config=Path(iwr["config"]).name,
            radar_to_ball_m=geometry["tee_slant_range_m"] + geometry["array_depth_m"],
            radar_height_m=geometry["radar_height_m"],
            pitch_deg=pitch,
        )

    @classmethod
    def from_session_start(cls, start: dict, *, firmware: str) -> Setup:
        """From a session_start entry; older logs do not name the firmware."""
        iwr = (start.get("config") or {}).get("iwr6843") or {}
        pitch = (iwr.get("board_calibration") or {}).get("pitch_deg", iwr["tilt_deg"])
        return cls(
            firmware=firmware,
            radar_config=Path(iwr["config"]).name,
            radar_to_ball_m=iwr["tee_slant_range_m"] + iwr.get("array_depth_m", 0.0),
            radar_height_m=iwr["radar_height_m"],
            pitch_deg=pitch,
        )


_CLUB_NAMES = {"7 iron": "7_iron", "driver": "driver", "5 wood": "5_wood", "3 wood": "3_wood"}
_CLUB_LABELS = {"7_iron": "7iron", "driver": "driver"}


def club_name(trackman_club: str) -> str:
    """TrackMan's club type in the dataset's spelling ("7 Iron" -> "7_iron")."""
    key = trackman_club.strip().lower()
    return _CLUB_NAMES.get(key, key.replace(" ", "_") or "unknown")


def labels_for(club: str, horizontal_launch_deg: float | None) -> tuple[str, ...]:
    """The club's label if the matrix has one, then the shape from TrackMan's HLA."""
    labels = []
    if club in _CLUB_LABELS:
        labels.append(_CLUB_LABELS[club])
    elif "wedge" in club:
        labels.append("wedge")
    if horizontal_launch_deg is not None:
        if abs(horizontal_launch_deg) <= SHAPE_STRAIGHT_DEG:
            labels.append("straight")
        else:
            labels.append("left" if horizontal_launch_deg < 0 else "right")
    return tuple(labels)


def shot_record(shot: SessionShot, tm: TrackmanShot, setup: Setup, *, source: str) -> ShotRecord:
    """The sidecar for one paired shot: TrackMan as the reference, the log as ``logged``."""
    club = club_name(tm.club)
    return ShotRecord(
        capture=f"{shot.session_id}_shot{shot.number:03d}.l3dump",
        firmware_commit=setup.firmware,
        radar_config=setup.radar_config,
        radar_position=RadarPosition(
            behind_ball_m=setup.radar_to_ball_m,
            height_m=setup.radar_height_m,
            pitch_deg=setup.pitch_deg,
        ),
        club=club,
        reference=Reference(
            "trackman",
            ball_speed_mph=tm.ball_speed_mph,
            vertical_launch_deg=tm.vertical_launch_deg,
            horizontal_launch_deg=tm.horizontal_launch_deg,
            club_speed_mph=tm.club_speed_mph,
            club_path_deg=tm.club_path_deg,
            angle_of_attack_deg=tm.angle_of_attack_deg,
            spin_rpm=tm.spin_rpm,
            carry_yd=tm.carry_yd,
        ),
        labels=labels_for(club, tm.horizontal_launch_deg),
        tee_bin=shot.tee_bin,
        notes=f"{source}; TrackMan shot {tm.number}",
        logged={**shot.logged, "trackman_shot": tm.number},
    )


@dataclass(frozen=True)
class BuildReport:
    """The sidecars written, the pairing behind them, and paired shots with no dump."""

    written: list[Path]
    pairing: Pairing
    no_capture: list[SessionShot]


def build_dataset(  # pylint: disable=too-many-arguments
    session_paths: Iterable[str | Path],
    dumps_dir: str | Path,
    trackman_path: str | Path,
    out_dir: str | Path,
    *,
    setup: Setup | None = None,
    firmware: str = "unknown",
    source: str = "",
    window_s: float = DEFAULT_WINDOW_S,
    ball_tol_mph: float = DEFAULT_BALL_TOL_MPH,
    match_window_s: float = DEFAULT_MATCH_WINDOW_S,
) -> BuildReport:
    """Pair every session's shots with TrackMan and write the paired ones that
    have a capture under ``out_dir/<first label>/`` (``unlabelled/`` if none).

    ``setup`` defaults to the first session's start config, with ``firmware``
    naming the image (older logs do not record it)."""
    shots: list[SessionShot] = []
    starts: list[dict] = []
    for path in session_paths:
        session_shots, start = load_session(path)
        shots.extend(session_shots)
        starts.append(start)
    if setup is None:
        setup = Setup.from_session_start(next(s for s in starts if s), firmware=firmware)
    pairing = pair_by_clock(
        shots,
        load_swingsync(trackman_path),
        window_s=window_s,
        ball_tol_mph=ball_tol_mph,
        match_window_s=match_window_s,
    )
    out_dir = Path(out_dir)
    # Logs name captures by their Pi path; shared zips nest them differently,
    # so find each by file name anywhere under dumps_dir.
    dumps = {path.name: path for path in Path(dumps_dir).rglob("*.l3dump")}
    written: list[Path] = []
    no_capture: list[SessionShot] = []
    for shot, tm in pairing.pairs:
        capture = dumps.get(shot.capture) if shot.capture else None
        if capture is None:
            no_capture.append(shot)
            continue
        record = shot_record(shot, tm, setup, source=source)
        folder = out_dir / (record.labels[0] if record.labels else "unlabelled")
        folder.mkdir(parents=True, exist_ok=True)
        sidecar = folder / record.capture.replace(".l3dump", ".json")
        shutil.copyfile(capture, folder / record.capture)
        sidecar.write_text(record.to_json() + "\n", encoding="utf-8")
        written.append(sidecar)
    return BuildReport(written, pairing, no_capture)


__all__ = [
    "DEFAULT_MATCH_WINDOW_S",
    "BuildReport",
    "Pairing",
    "SessionShot",
    "Setup",
    "TrackmanShot",
    "build_dataset",
    "club_name",
    "labels_for",
    "load_session",
    "load_swingsync",
    "pair_by_clock",
    "parse_signed",
    "shot_record",
]
