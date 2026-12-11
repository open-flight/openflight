"""Tests for openflight.iwr6843.reference_build and the datasets' logged scoring."""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from openflight.iwr6843 import reference_build as rb
from openflight.iwr6843.datasets import (
    LOGGED_FIELDS,
    DatasetShot,
    RadarPosition,
    Reference,
    ShotRecord,
    load_dataset,
    measure_logged,
)

REPO = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 12, 10, 19, 0, 0)  # TrackMan UTC of shot 1
SKEW_S = 3795.0  # Pi local minus TrackMan UTC: one hour of time zone plus clock drift

SWINGSYNC_HEADER = (
    "Shot number,Date,Classification,Club type,Club name,Carry,Club speed,Ball speed,"
    "Horizontal Launch Angle,Vertical Launch angle,Backspin,Club path,Angle of attack"
)


def swingsync(path: Path, shots: list[tuple], *, kph: bool = False) -> Path:
    """shots: (number, utc, club, ball, club_speed, hla, vla, spin, path, aoa) in mph/deg."""
    factor = 1 / rb.KPH_TO_MPH if kph else 1.0
    speed_unit = "[kph]" if kph else "[mph]"
    lines = [SWINGSYNC_HEADER, f",,,,,[m],{speed_unit},{speed_unit},[°],[°],[rpm],[°],[°]"]
    for number, utc, club, ball, club_speed, hla, vla, spin, path_text, aoa in shots:
        lines.append(
            f"{number},{utc.isoformat(timespec='milliseconds')}Z,Fade,{club},,150.0,"
            f"{club_speed * factor:.3f},{ball * factor:.3f},{hla},{vla},{spin},{path_text},{aoa}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def tm_row(number: int, seconds: float, ball: float, **kw) -> tuple:
    return (
        number,
        T0 + timedelta(seconds=seconds),
        kw.get("club", "7 Iron"),
        ball,
        kw.get("club_speed", ball / 1.3),
        kw.get("hla", "1.0 R"),
        kw.get("vla", 18.0),
        kw.get("spin", 6000),
        kw.get("path", "2.0° in-to-out"),
        kw.get("aoa", -3.0),
    )


def session_log(path: Path, shots: list[dict], *, start: dict | None = None) -> Path:
    """shots: number, seconds (TrackMan clock), ball, and optional capture fields."""
    entries = []
    if start is not None:
        entries.append({"type": "session_start", "session_id": path.stem, **start})
    for shot in shots:
        stamp = (T0 + timedelta(seconds=shot["seconds"] + SKEW_S)).isoformat()
        entries.append(
            {
                "type": "shot_detected",
                "shot_number": shot["number"],
                "timestamp": stamp,
                "ball_speed_raw_mph": shot["ball"],
                "club_speed_mph": shot.get("club_speed", 80.0),
                "spin_rpm": shot.get("spin", 5000.0),
                "spin_at_upper_rail": shot.get("rail", False),
                "launch_angle_vertical": shot.get("vla", 19.3),
                "launch_angle_horizontal": shot.get("hla", -1.0),
                "angle_source": "estimated",
                "club": "7-iron",
                "iwr6843_onboard": {"verdict": "partial", "ball_points": 3},
            }
        )
        if shot.get("capture"):
            entries.append(
                {
                    "type": "iwr6843_capture",
                    "shot_number": shot["number"],
                    "capture_path": f"/home/pi/openflight_sessions/l3dumps/{shot['capture']}",
                    "fire_record": {"source": "range", "cause": "none", "tee_bin": 36},
                    "measurement": {
                        "status": shot.get("lcmf_status", "accepted"),
                        "launch_angle_deg": shot.get("lcmf", 17.0),
                        "tracker_quality": shot.get("quality", "ok"),
                        "components_deg": {
                            "channel_two8_deg": shot.get("two8", 16.0),
                            "channel_four4_path_tdm_deg": shot.get("four4", 18.0),
                        },
                    },
                }
            )
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    return path


START = {
    "config": {
        "iwr6843": {
            "config": "config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg",
            "tee_slant_range_m": 1.57,
            "array_depth_m": 0.03,
            "radar_height_m": 0.04,
            "tilt_deg": 10.1,
        }
    }
}


def session_shot(number: int, seconds: float, ball: float) -> rb.SessionShot:
    return rb.SessionShot(
        session_id="s",
        number=number,
        time_local=T0 + timedelta(seconds=seconds + SKEW_S),
        ball_speed_mph=ball,
        capture=None,
        tee_bin=None,
    )


def trackman_shot(number: int, seconds: float, ball: float | None) -> rb.TrackmanShot:
    return rb.TrackmanShot(
        number,
        T0 + timedelta(seconds=seconds),
        "7 Iron",
        ball,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )


# --- parse_signed ---------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1.890 L", -1.89),
        ("4.850 R", 4.85),
        ("2.2° open", 2.2),
        ("6° closed", -6.0),
        ("9.48° in-to-out", 9.48),
        ("0.6° out-to-in", -0.6),
        ("-2.010", -2.01),
        ("21.070", 21.07),
        ("", None),
        ("   ", None),
        (None, None),
        ("n/a", None),
        ("3.0 sideways", None),
    ],
)
def test_parse_signed(text, value):
    assert rb.parse_signed(text) == (pytest.approx(value) if value is not None else None)


def test_parse_signed_drops_a_mangled_degree_sign():
    assert rb.parse_signed("3.5\ufffd open") == pytest.approx(3.5)


# --- load_swingsync -------------------------------------------------------


def test_load_swingsync_converts_kph_and_metres(tmp_path):
    path = swingsync(tmp_path / "tm.csv", [tm_row(1, 0, 120.0, club_speed=90.0)], kph=True)
    (shot,) = rb.load_swingsync(path)
    assert shot.ball_speed_mph == pytest.approx(120.0, abs=1e-3)
    assert shot.club_speed_mph == pytest.approx(90.0, abs=1e-3)
    assert shot.carry_yd == pytest.approx(150.0 * rb.M_TO_YD)


def test_load_swingsync_reads_signs_and_utc(tmp_path):
    path = swingsync(
        tmp_path / "tm.csv",
        [tm_row(7, 12.5, 110.0, hla="3.1 L", path="1.5° out-to-in", aoa=-4.2, vla=21.0, spin=5900)],
    )
    (shot,) = rb.load_swingsync(path)
    assert shot.number == 7
    assert shot.time_utc == T0 + timedelta(seconds=12.5)
    assert shot.time_utc.tzinfo is None
    assert shot.horizontal_launch_deg == pytest.approx(-3.1)
    assert shot.club_path_deg == pytest.approx(-1.5)
    assert shot.angle_of_attack_deg == pytest.approx(-4.2)
    assert shot.vertical_launch_deg == pytest.approx(21.0)
    assert shot.spin_rpm == pytest.approx(5900)
    assert shot.club == "7 Iron"


def test_load_swingsync_skips_rows_without_a_shot_number(tmp_path):
    path = swingsync(tmp_path / "tm.csv", [tm_row(1, 0, 100.0)])
    path.write_text(path.read_text(encoding="utf-8") + ",,,,,,,,,,,,\n", encoding="utf-8")
    assert len(rb.load_swingsync(path)) == 1


def test_load_swingsync_without_a_units_row_keeps_mph(tmp_path):
    path = swingsync(tmp_path / "tm.csv", [tm_row(1, 0, 100.0)])
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([lines[0], *lines[2:]]) + "\n", encoding="utf-8")
    (shot,) = rb.load_swingsync(path)
    assert shot.ball_speed_mph == pytest.approx(100.0)


def test_load_swingsync_empty_file(tmp_path):
    path = tmp_path / "tm.csv"
    path.write_text(SWINGSYNC_HEADER + "\n", encoding="utf-8")
    assert rb.load_swingsync(path) == []


# --- load_session ---------------------------------------------------------


def test_load_session_joins_capture_and_logs_live_values(tmp_path):
    log = session_log(
        tmp_path / "session_a.jsonl",
        [{"number": 1, "seconds": 0, "ball": 100.0, "capture": "a_001.l3dump", "two8": 15.5}],
        start=START,
    )
    (shot,), start = rb.load_session(log)
    assert start["config"]["iwr6843"]["tilt_deg"] == 10.1
    assert shot.capture == "a_001.l3dump"
    assert shot.tee_bin == 36
    assert shot.ball_speed_mph == 100.0
    assert shot.logged["lcmf_channels_deg"]["channel_two8_deg"] == 15.5
    assert shot.logged["onboard_verdict"] == "partial"
    assert shot.logged["fire_source"] == "range"
    assert set(shot.logged) <= set(LOGGED_FIELDS)


def test_load_session_shot_without_capture_or_ball_speed(tmp_path):
    log = session_log(
        tmp_path / "session_b.jsonl",
        [{"number": 1, "seconds": 0, "ball": 100.0}, {"number": 2, "seconds": 20, "ball": None}],
    )
    shots, start = rb.load_session(log)
    assert start == {}
    assert [s.number for s in shots] == [1]
    assert shots[0].capture is None
    assert shots[0].logged["lcmf_status"] is None


def test_load_session_windows_capture_path(tmp_path):
    log = session_log(
        tmp_path / "s.jsonl", [{"number": 1, "seconds": 0, "ball": 90.0, "capture": "x.l3dump"}]
    )
    text = log.read_text(encoding="utf-8").replace(
        "/home/pi/openflight_sessions/l3dumps/x.l3dump", "C:\\\\caps\\\\x.l3dump"
    )
    log.write_text(text, encoding="utf-8")
    (shot,), _ = rb.load_session(log)
    assert shot.capture == "x.l3dump"


# --- pair_by_clock --------------------------------------------------------


def test_pairing_finds_the_clock_offset():
    session = [session_shot(i, i * 30 + 0.4, 100.0 + i) for i in range(1, 6)]
    trackman = [trackman_shot(i, i * 30, 102.0 + i) for i in range(1, 6)]
    pairing = rb.pair_by_clock(session, trackman)
    assert [(s.number, tm.number) for s, tm in pairing.pairs] == [(i, i) for i in range(1, 6)]
    assert pairing.offset_s == pytest.approx(SKEW_S + 0.4, abs=0.01)
    assert not pairing.unpaired_session
    assert not pairing.unpaired_trackman


def test_pairing_keeps_a_shot_the_ops_misread():
    """The studio 2026-11-01 OPS read ~1.47x TrackMan on many shots: they
    still pair on time, so their ball-speed error shows in the dataset."""
    session = [session_shot(i, i * 30, 100.0) for i in range(1, 6)]
    session[2] = session_shot(3, 90, 147.0)
    trackman = [trackman_shot(i, i * 30, 101.0) for i in range(1, 6)]
    pairing = rb.pair_by_clock(session, trackman)
    assert (3, 3) in [(s.number, tm.number) for s, tm in pairing.pairs]
    assert len(pairing.pairs) == 5


def test_pairing_leaves_a_mis_trigger_and_a_missed_shot_unpaired():
    session = [session_shot(i, i * 30, 100.0) for i in range(1, 5)]
    session.append(session_shot(9, 15, 18.0))  # a trigger between two shots
    trackman = [trackman_shot(i, i * 30, 101.0) for i in range(1, 5)]
    trackman.append(trackman_shot(9, 200, 101.0))  # a shot the kiosk never saw
    pairing = rb.pair_by_clock(session, trackman)
    assert len(pairing.pairs) == 4
    assert [s.number for s in pairing.unpaired_session] == [9]
    assert [tm.number for tm in pairing.unpaired_trackman] == [9]


def test_pairing_does_not_trust_order_when_the_kiosk_missed_shots():
    session = [session_shot(n, n * 30, 100.0 + n) for n in (1, 3, 4)]
    trackman = [trackman_shot(n, n * 30, 101.0 + n) for n in (1, 2, 3, 4)]
    pairing = rb.pair_by_clock(session, trackman)
    assert [(s.number, tm.number) for s, tm in pairing.pairs] == [(1, 1), (3, 3), (4, 4)]
    assert [tm.number for tm in pairing.unpaired_trackman] == [2]


def test_pairing_closest_in_time_wins_a_contested_shot():
    session = [session_shot(1, 0.2, 100.0), session_shot(2, 2.0, 100.0)]
    session += [session_shot(n, n * 30, 100.0) for n in range(3, 6)]
    trackman = [trackman_shot(1, 0.0, 100.0)] + [
        trackman_shot(n, n * 30, 100.0) for n in range(3, 6)
    ]
    pairing = rb.pair_by_clock(session, trackman)
    first = [(s.number, tm.number) for s, tm in pairing.pairs if tm.number == 1]
    assert first == [(1, 1)]
    assert [s.number for s in pairing.unpaired_session] == [2]


def test_pairing_with_no_speed_agreement_pairs_nothing():
    session = [session_shot(1, 0, 40.0)]
    trackman = [trackman_shot(1, 0, 120.0), trackman_shot(2, 30, None)]
    pairing = rb.pair_by_clock(session, trackman)
    assert pairing.pairs == []
    assert len(pairing.unpaired_session) == 1
    assert len(pairing.unpaired_trackman) == 2


def test_pairing_empty_inputs():
    assert rb.pair_by_clock([], []).pairs == []


# --- labels and setup -----------------------------------------------------


@pytest.mark.parametrize(
    ("club", "hla", "labels"),
    [
        ("7_iron", 1.0, ("7iron", "straight")),
        ("driver", -2.5, ("driver", "left")),
        ("5_wood", 3.0, ("right",)),
        ("sand_wedge", None, ("wedge",)),
        ("unknown", 2.0, ("straight",)),
    ],
)
def test_labels_for(club, hla, labels):
    assert rb.labels_for(club, hla) == labels


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("7 Iron", "7_iron"),
        ("Driver", "driver"),
        ("5 Wood", "5_wood"),
        ("Pitching Wedge", "pitching_wedge"),
        ("", "unknown"),
    ],
)
def test_club_name(raw, name):
    assert rb.club_name(raw) == name


def test_setup_from_manifest_prefers_board_calibration():
    manifest = {
        "geometry": {
            "tee_slant_range_m": 1.57,
            "array_depth_m": 0.027,
            "radar_height_m": 0.05,
            "tilt_deg": 10.0,
        },
        "iwr6843": {
            "config": "config/a.cfg",
            "firmware": {"version": "1.0.5", "git": "02edff41"},
            "board_calibration": {"pitch_deg": 9.5},
        },
    }
    setup = rb.Setup.from_manifest(manifest)
    assert setup.radar_to_ball_m == pytest.approx(1.597)
    assert setup.pitch_deg == 9.5
    assert setup.firmware == "1.0.5 (02edff41)"
    assert setup.radar_config == "a.cfg"


def test_setup_from_session_start_falls_back_to_tilt():
    setup = rb.Setup.from_session_start(START, firmware="1.0.3")
    assert setup.pitch_deg == 10.1
    assert setup.radar_to_ball_m == pytest.approx(1.60)
    assert setup.firmware == "1.0.3"


# --- build_dataset end to end ---------------------------------------------


def build_fixture(tmp_path: Path) -> rb.BuildReport:
    dumps = tmp_path / "zip" / "nested"
    dumps.mkdir(parents=True)
    for name in ("a_001.l3dump", "a_002.l3dump"):
        (dumps / name).write_bytes(b"L3DUMP")
    log = session_log(
        tmp_path / "session_a.jsonl",
        [
            {"number": 1, "seconds": 0, "ball": 99.0, "capture": "a_001.l3dump"},
            {"number": 2, "seconds": 30, "ball": 147.0, "capture": "a_002.l3dump"},  # OPS misread
            {
                "number": 3,
                "seconds": 60,
                "ball": 101.0,
                "capture": "a_003.l3dump",
            },  # dump not shared
            {"number": 4, "seconds": 90, "ball": 100.0},
        ],
        start=START,
    )
    tm = swingsync(
        tmp_path / "tm.csv",
        [
            tm_row(1, 0, 101.0),
            tm_row(2, 30, 100.0, hla="3.0 L"),
            tm_row(3, 60, 102.0),
            tm_row(4, 90, 101.0),
        ],
    )
    return rb.build_dataset(
        [log], tmp_path / "zip", tm, tmp_path / "out", firmware="1.0.3", source="test"
    )


def test_build_dataset_writes_paired_shots_with_a_dump(tmp_path):
    report = build_fixture(tmp_path)
    assert len(report.pairing.pairs) == 4
    assert sorted(p.name for p in report.written) == [
        "session_a_shot001.json",
        "session_a_shot002.json",
    ]
    assert sorted(s.number for s in report.no_capture) == [3, 4]
    shots = load_dataset(tmp_path / "out")
    assert len(shots) == 2
    by_number = {s.record.logged["trackman_shot"]: s for s in shots}
    misread = by_number[2]
    assert misread.sidecar.parent.name == "7iron"
    assert misread.record.labels == ("7iron", "left")
    assert misread.record.reference.ball_speed_mph == pytest.approx(100.0)
    assert misread.record.logged["ops_ball_speed_mph"] == 147.0
    assert misread.record.firmware_commit == "1.0.3"
    assert misread.record.radar_position.pitch_deg == 10.1
    assert misread.record.tee_bin == 36
    assert misread.capture_path.read_bytes() == b"L3DUMP"
    assert "TrackMan shot 2" in misread.record.notes


def test_reference_validation_scores_the_log(tmp_path, capsys):
    build_fixture(tmp_path)
    spec = importlib.util.spec_from_file_location(
        "reference_validation", REPO / "scripts" / "analysis" / "reference_validation.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main([str(tmp_path / "out"), "--logged", "--vla-source", "lcmf"]) == 0
    out = capsys.readouterr().out
    assert "ball_speed_mph" in out
    assert "vertical_launch_deg" in out


def test_build_reference_dataset_cli(tmp_path, capsys):
    report = build_fixture(tmp_path)
    assert report.written
    spec = importlib.util.spec_from_file_location(
        "build_reference_dataset", REPO / "scripts" / "analysis" / "build_reference_dataset.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    args = [
        "--sessions", str(tmp_path / "session_a.jsonl"),
        "--dumps", str(tmp_path / "zip"),
        "--trackman", str(tmp_path / "tm.csv"),
        "--out", str(tmp_path / "cli_out"),
        "--firmware", "1.0.3",
    ]  # fmt: skip
    assert module.main(args) == 0
    assert "4 shots paired" in capsys.readouterr().out
    assert len(load_dataset(tmp_path / "cli_out")) == 2


# --- datasets: the logged block and measure_logged ------------------------


def logged_shot(logged: dict, tmp_path: Path | None = None) -> DatasetShot:
    record = ShotRecord(
        capture="x.l3dump",
        firmware_commit="1.0.5",
        radar_config="a.cfg",
        radar_position=RadarPosition(behind_ball_m=1.6),
        club="7_iron",
        reference=Reference("trackman", ball_speed_mph=100.0, vertical_launch_deg=18.0),
        logged=logged,
    )
    return DatasetShot(record, Path(tmp_path or ".") / "x.json")


LOGGED = {
    "ops_ball_speed_mph": 97.6,
    "ops_club_speed_mph": 72.0,
    "spin_rpm": 5200.0,
    "displayed_vla_deg": 19.3,
    "displayed_hla_deg": -1.2,
    "lcmf_status": "accepted_ops_guided",
    "lcmf_vla_deg": 17.0,
    "lcmf_tracker_quality": "ok",
    "lcmf_channels_deg": {"channel_two8_deg": 16.0, "channel_four4_path_tdm_deg": 18.0},
}


@pytest.mark.parametrize(
    ("source", "vla"), [("displayed", 19.3), ("lcmf", 17.0), ("lcmf_two8", 16.0)]
)
def test_measure_logged_sources(source, vla):
    measured = measure_logged(logged_shot(LOGGED), vla_source=source)
    assert measured["vertical_launch_deg"] == vla
    assert measured["ball_speed_mph"] == 97.6
    assert measured["club_speed_mph"] == 72.0
    assert measured["spin_rpm"] == 5200.0
    assert measured["horizontal_launch_deg"] == -1.2
    assert measured["carry_yd"] is None


@pytest.mark.parametrize("source", ["lcmf", "lcmf_two8"])
def test_measure_logged_rejected_lcmf_measures_no_angle(source):
    shot = logged_shot({**LOGGED, "lcmf_status": "rejected_track_quality"})
    assert measure_logged(shot, vla_source=source)["vertical_launch_deg"] is None


def test_measure_logged_two8_skips_low_quality_tracks():
    shot = logged_shot({**LOGGED, "lcmf_tracker_quality": "low"})
    assert measure_logged(shot, vla_source="lcmf_two8")["vertical_launch_deg"] is None
    assert measure_logged(shot, vla_source="lcmf")["vertical_launch_deg"] == 17.0


def test_measure_logged_two8_without_channels():
    shot = logged_shot({**LOGGED, "lcmf_channels_deg": None})
    assert measure_logged(shot, vla_source="lcmf_two8")["vertical_launch_deg"] is None


def test_measure_logged_without_a_log_measures_nothing():
    measured = measure_logged(logged_shot({}))
    assert all(value is None for value in measured.values())


def test_measure_logged_rejects_an_unknown_source():
    with pytest.raises(ValueError, match="vla_source"):
        measure_logged(logged_shot(LOGGED), vla_source="four4")


def test_logged_block_round_trips_and_old_sidecars_still_load():
    record = logged_shot(LOGGED).record
    again = ShotRecord.from_json(record.to_json())
    assert again.logged == LOGGED
    raw = json.loads(record.to_json())
    del raw["logged"]
    assert ShotRecord.from_json(json.dumps(raw)).logged == {}
