"""Tests for the dump viewer's data layer and its Flask front end.

``openflight.iwr6843.dump_viewer`` turns one ``.l3dump`` into the JSON the
page plots; ``scripts/iwr6843/dump_viewer.py`` serves it. The maps must be
the firmware's own observations on a global-bin axis, the replays must
survive each other's failure, the session log must fill the options in, and
the server must only read captures under its folder.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import io
import json
import math
import re
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import pytest
from iwr6843_synth import synth_shot_dump

from openflight.iwr6843 import dump_viewer as dv, firmware_host as fw, firmware_replay as fr
from openflight.iwr6843.dump import (
    SAMPLE_INT16_IQ,
    SAMPLE_RANGE_FFT_IQ16_VARIABLE_TIMED,
    pack_dump,
    parse_dump,
    parse_header,
    synth_target,
)
from openflight.iwr6843.labels import LabelPoint, Labels, dump_sha256
from openflight.iwr6843.trigger_aim import REFERENCE_RANGE_BIAS_M, tape_bin

SCRIPT = Path(__file__).parents[1] / "scripts" / "iwr6843" / "dump_viewer.py"
TEE_RANGE_M = 1.372
TEE_BIN = int(TEE_RANGE_M / (6.0 / 128))  # 29, as the firmware replay tests use

needs_compiler = pytest.mark.skipif(
    fw.host_compiler() is None, reason="no C compiler for the firmware modules"
)


def _variable_dump(
    *,
    starts=(20, 20, 22, 22),
    counts=(16, 16, 12, 12),
    n_tx=2,
    loops=4,
    n_rx=4,
    width=16,
    moving_local=5,
    static_local=9,
) -> bytes:
    """A timed variable-width IQ16 snapshot: a mover and a static return."""
    frames = len(starts)
    cube = np.zeros((frames, loops * n_tx, n_rx, width), dtype=complex)
    for loop in range(loops):
        # A whole cycle over the 4 loops: burst-MTI mean removal leaves it unbiased.
        doppler = np.exp(1j * (math.pi / 2) * loop)
        cube[:, loop * n_tx : (loop + 1) * n_tx, :, moving_local] = 2000.0 * doppler
    cube[..., static_local] += 3000.0
    for frame, count in enumerate(counts):
        cube[frame, ..., count:] = 0.0
    return pack_dump(
        cube,
        n_tx=n_tx,
        version=6,
        sample_fmt=SAMPLE_RANGE_FFT_IQ16_VARIABLE_TIMED,
        range_bin_starts=starts,
        range_bin_counts=counts,
        frame_time_offsets_us=[2000 * f for f in range(frames)],
    )


# --- options ---------------------------------------------------------------


def test_default_pitch_is_ten_degrees():
    """The page's /api/defaults fill pitch from ViewerOptions; 0 silently zeros VLA."""
    assert dv.ViewerOptions().pitch_deg == pytest.approx(10.0)


def test_default_options_lock_no_ball_like_the_kiosk():
    """The kiosk runs --iwr6843-ball-detector off: no ball locked, so the
    trigger aims at the tee bin. A default dest_bin would replay every dump
    as if follow mode had a ball locked there."""
    options = dv.ViewerOptions()
    assert options.tee_bin == 32
    assert options.dest_bin is None
    assert options.follow_lead_bins == 0


def test_options_coerce_form_strings_and_skip_blanks():
    options = dv.ViewerOptions.from_mapping(
        {
            "tee_bin": "41",
            "dest_bin": "",
            "snr": "6.5",
            "stat": "energy",
            "stop_at_fire": False,
            "post_from_frame": None,
            "tee_range_m": " ",
        }
    )
    assert options.tee_bin == 41
    assert options.dest_bin is None  # blank means unset → form default
    assert options.snr == 6.5
    assert options.stat == "energy"
    assert options.stop_at_fire is False
    assert options.post_from_frame is None
    assert options.tee_range_m == dv.ViewerOptions().tee_range_m


@pytest.mark.parametrize("text", ["off", "0", "no", ""])
def test_options_read_falsy_checkbox_strings_as_false(text):
    assert dv.ViewerOptions.from_mapping({"stop_at_fire": text}).stop_at_fire is False


def test_the_gate_options_are_gone():
    """The range gate, its track-frame count and the geometric detector were
    removed (2026-09-30)."""
    for gone in ("track_frames", "fire_mode", "impact_armed", "geometry_armed"):
        with pytest.raises(ValueError, match=f"unknown options: {gone}"):
            dv.ViewerOptions.from_mapping({gone: "1"})


def test_options_reject_unknown_keys_and_bad_numbers():
    with pytest.raises(ValueError, match="unknown options: bogus"):
        dv.ViewerOptions.from_mapping({"bogus": 1})
    with pytest.raises(ValueError):
        dv.ViewerOptions.from_mapping({"tee_bin": "forty"})


REFERENCE_CAL = Path(__file__).parents[1] / "config" / "iwr6843_calibration_reference.json"


def test_tee_bin_is_explicit_or_the_kiosks_tape_bin_when_cleared():
    """Cleared, the tee bin is where the kiosk aims (#386): tape + array depth
    + the calibration's range bias + the range correction (0.03 m unmeasured).
    It used to round tape + depth alone, two bins short of the kiosk."""
    assert dv.tee_bin_for(dv.ViewerOptions(tee_bin=12), calibration_path=REFERENCE_CAL) == 12
    cleared = lambda tape, **kw: dv.tee_bin_for(  # noqa: E731
        dv.ViewerOptions(tee_bin=None, tee_range_m=tape, **kw), calibration_path=REFERENCE_CAL
    )
    assert cleared(1.845) == 42
    assert cleared(1.524) == 35
    for i in range(201):
        tape = 1.4 + 0.005 * i
        expected = tape_bin(tape + 0.027, REFERENCE_RANGE_BIAS_M, None)
        assert cleared(tape) == expected, tape


def test_the_tee_bin_takes_the_array_depth():
    """1.55 m tape: 27 mm deep is bin 36, the enclosure repo's v1 front (16 mm) bin 35."""
    assert dv.ViewerOptions().array_depth_m == pytest.approx(0.027)
    options = dv.ViewerOptions(tee_bin=None, tee_range_m=1.55)
    assert dv.tee_bin_for(options, calibration_path=REFERENCE_CAL) == 36
    shallow = dv.ViewerOptions(tee_bin=None, tee_range_m=1.55, array_depth_m=0.016)
    assert dv.tee_bin_for(shallow, calibration_path=REFERENCE_CAL) == 35
    assert dv.bin_width_m() == pytest.approx(6.0 / 128)


def test_a_measured_correction_moves_the_cleared_tee_bin(tmp_path):
    """A calibration's range_correction_m replaces the 0.03 m default, as on the kiosk."""
    cal = json.loads(REFERENCE_CAL.read_text(encoding="utf-8"))
    cal["range_correction_m"] = 0.15
    path = tmp_path / "cal.json"
    path.write_text(json.dumps(cal), encoding="utf-8")
    options = dv.ViewerOptions(tee_bin=None, tee_range_m=1.55)
    assert dv.tee_bin_for(options, calibration_path=path) == tape_bin(
        1.577, REFERENCE_RANGE_BIAS_M, 0.15
    )
    assert dv.tee_bin_for(options, calibration_path=path) > dv.tee_bin_for(
        options, calibration_path=REFERENCE_CAL
    )


def test_a_rejected_or_missing_calibration_aims_with_the_reference(tmp_path):
    """A correction out of range is ignored (unmeasured), and with no
    calibration file at all the reference bias stands in."""
    cal = json.loads(REFERENCE_CAL.read_text(encoding="utf-8"))
    cal["range_correction_m"] = 5.0
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(cal), encoding="utf-8")
    options = dv.ViewerOptions(tee_bin=None, tee_range_m=1.8)
    reference = dv.tee_bin_for(options, calibration_path=REFERENCE_CAL)
    assert dv.tee_bin_for(options, calibration_path=bad) == reference
    assert dv.tee_bin_for(options, calibration_path=tmp_path / "missing.json") == reference


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("triggerCfg 41 6.0 2", {"tee_bin": 41, "snr": 6.0}),
        ("  triggerCfg 7 3 1 ", {"tee_bin": 7, "snr": 3.0}),
        ("triggerCfg 0 0 0", {}),  # SELF_TRIGGER_OFF_COMMAND
        (None, {}),
        ("", {}),
        ("sensorStop", {}),
    ],
)
def test_parse_trigger_cfg(text, expected):
    assert dv.parse_trigger_cfg(text) == expected


# --- maps ------------------------------------------------------------------


def test_maps_sit_on_the_global_bins_the_frames_stored():
    raw = _variable_dump()
    meta, cube = parse_dump(raw)
    maps = dv.frame_maps(meta, cube)

    assert maps["bin0"] == 20
    assert maps["width"] == 36  # frames 0-1 store 20..35
    assert maps["starts"] == [20, 20, 22, 22]
    assert maps["counts"] == [16, 16, 12, 12]
    for key in ("mti_db", "static_db", "velocity_mps"):
        assert len(maps[key]) == 4
        assert all(len(row) == 16 for row in maps[key])
    # Frames 2-3 start at 22: columns 0-1 (bins 20-21) were not stored.
    assert maps["static_db"][2][:2] == [None, None]
    assert maps["static_db"][2][2] is None or isinstance(maps["static_db"][2][2], float)
    # ... and neither were bins 34-35.
    assert maps["static_db"][2][14:] == [None, None]


def test_the_mover_is_in_the_mti_map_and_the_static_return_is_not():
    raw = _variable_dump()
    meta, cube = parse_dump(raw)
    maps = dv.frame_maps(meta, cube)
    mover, static = 20 + 5 - maps["bin0"], 20 + 9 - maps["bin0"]
    row = maps["mti_db"][0]
    assert row[mover] is not None and row[mover] > 60
    # Burst MTI removes a constant return exactly: a gap, not a -inf pit.
    assert row[static] is None
    # ... and the loop mean keeps the static return, which a whole-cycle mover averages out of.
    assert maps["static_db"][0][static] > 60
    assert maps["static_db"][0][mover] is None


def test_mti_energy_is_the_firmware_observation():
    raw = _variable_dump()
    meta, cube = parse_dump(raw)
    maps = dv.frame_maps(meta, cube)
    table = fr.bin_observation_table(cube, 0, 0, 16, 2)
    expected = 10 * math.log10(float(table["energy"][5]))
    assert maps["mti_db"][0][5] == pytest.approx(expected, abs=1e-3)


def test_lag1_velocity_reads_the_per_loop_phase_step():
    raw = _variable_dump()
    meta, cube = parse_dump(raw)
    maps = dv.frame_maps(meta, cube)
    loop_period_s = fr.same_tx_loop_period_s(2)
    expected = (math.pi / 2) * fw.OBS_WAVELENGTH_M / (4 * math.pi * loop_period_s)
    assert maps["velocity_mps"][0][5] == pytest.approx(expected, rel=1e-3)
    assert maps["velocity_span_mps"] == pytest.approx(fw.OBS_WAVELENGTH_M / (4 * loop_period_s))


def test_range_doppler_peaks_in_the_movers_doppler_bin():
    raw = _variable_dump()
    meta, cube = parse_dump(raw)
    maps = dv.frame_maps(meta, cube)
    rd = maps["range_doppler_db"][0]  # [local bin][doppler bin]
    assert len(rd) == 16 and len(rd[5]) == 4
    axis = maps["doppler_axis_mps"]
    assert len(axis) == 4 and axis[0] < 0 < axis[-1]
    values = [v if v is not None else -1 for v in rd[5]]
    assert axis[int(np.argmax(values))] > 0  # +pi/2 per loop is a positive velocity


def test_raw_adc_dumps_map_every_positive_range_bin():
    cube = synth_target(0.0, 10, n_frames=3, n_samples=32)
    raw = pack_dump(cube, n_tx=2, version=3, frame_period_us=3000, sample_fmt=SAMPLE_INT16_IQ)
    meta, parsed = parse_dump(raw)
    maps = dv.frame_maps(meta, parsed)
    assert maps["bin0"] == 0 and maps["width"] == 16
    assert maps["static_db"][0][10] == max(v for v in maps["static_db"][0] if v is not None)


# --- analyze ----------------------------------------------------------------


def test_analyze_is_strict_json_and_reports_a_failed_replay_in_place(monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no host C compiler")

    monkeypatch.setattr(dv.fr, "replay_dump", broken)
    data = dv.analyze_dump(_variable_dump(), dv.ViewerOptions(tee_bin=25, tee_range_m=1.2))
    json.dumps(data, allow_nan=False)
    assert data["firmware"] == {"ok": False, "error": "RuntimeError: no host C compiler"}
    assert "python_trigger" not in data, "the host ball-leave detector was removed"
    assert data["n_frames"] == 4
    assert data["timestamps_ms"] == [0.0, 2.0, 4.0, 6.0]
    assert data["tee_bin"] == 25
    # No retention report before v8: the plan's window switch (frame 2) is the freeze.
    assert data["freeze_frame"] == 2


def test_analyze_reports_the_retention_boundary_as_the_freeze(monkeypatch):
    monkeypatch.setattr(
        dv,
        "parse_dump",
        lambda raw: (
            {**parse_dump(raw)[0], "retention": {"reason": "complete", "pre_frames": 3}},
            parse_dump(raw)[1],
        ),
    )
    data = dv.analyze_dump(_variable_dump())
    assert data["freeze_frame"] == 3


def test_freeze_frame_without_retention_is_where_the_plan_switches_windows():
    """Older captures (2026-08-24) carry no retention report; the capture
    plan's first post-impact window is the frame the sound trigger froze on,
    so "post = freeze frame" must still work on them."""
    data = dv.analyze_dump(
        _variable_dump(starts=(20, 20, 20, 32, 32, 47), counts=(16,) * 6), dv.ViewerOptions()
    )
    assert data["freeze_frame"] == 3


def test_freeze_frame_is_unknown_for_a_single_window_capture():
    data = dv.analyze_dump(_variable_dump(starts=(20,) * 4, counts=(16,) * 4), dv.ViewerOptions())
    assert data["freeze_frame"] is None


def test_raw_adc_dump_keeps_the_maps_when_the_firmware_path_refuses_it():
    cube = synth_target(0.0, 10, n_frames=3, n_samples=32)
    raw = pack_dump(cube, n_tx=2, version=3, frame_period_us=3000, sample_fmt=SAMPLE_INT16_IQ)
    data = dv.analyze_dump(raw, dv.ViewerOptions(tee_bin=10))
    json.dumps(data, allow_nan=False)
    assert data["firmware"]["ok"] is False
    assert "range-FFT snapshot" in data["firmware"]["error"]
    assert data["maps"]["width"] == 16


@needs_compiler
def test_a_whole_shot_carries_the_gate_the_tracks_and_their_3d_points():
    raw = synth_shot_dump(
        path_deg=3.0, hla_deg=2.0, vla_deg=12.0, ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M
    )
    data = dv.analyze_dump(raw, dv.ViewerOptions(tee_bin=TEE_BIN, tee_range_m=TEE_RANGE_M))
    json.dumps(data, allow_nan=False)
    firmware = data["firmware"]
    assert firmware["ok"], firmware.get("error")
    assert firmware["fired_frame"] is not None
    assert firmware["points"] and firmware["ball_points"]
    assert firmware["launch"] is not None
    assert len(firmware["watched_peak"]) == len(firmware["frames"])
    fired = firmware["frames"][firmware["fired_frame"]]
    assert fired["fired"] is True
    # The frame that fired still reports what the trigger watched. The removed
    # range gate fired on that peak (above snr x floor); the club track fires
    # from its own span, and the scan plan clips the trigger's region to short
    # of the band (l3_scan.h), where it is the floor's source only.
    assert firmware["watched_peak"][firmware["fired_frame"]] is not None
    for point in firmware["points"] + firmware["ball_points"]:
        assert len(point["position"]) == 3
    assert "clubtrack" in firmware["report"]


@needs_compiler
def test_every_club_point_carries_its_swing_zone_verdict():
    raw = synth_shot_dump(ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M)
    firmware = dv.analyze_dump(raw, dv.ViewerOptions(tee_bin=TEE_BIN, tee_range_m=TEE_RANGE_M))[
        "firmware"
    ]
    assert firmware["ok"], firmware.get("error")
    zone = firmware["zone"]
    assert len(zone["verdicts"]) == len(firmware["points"]) > 0
    assert zone["summary"]["points"] == len(firmware["points"])
    assert zone["summary"]["inside"] == sum(not v for v in zone["verdicts"])
    from openflight.iwr6843 import firmware_host as fw  # pylint: disable=import-outside-toplevel

    known = set(fw.ZONE_REASON_NAMES)
    assert all(set(v) <= known for v in zone["verdicts"])
    tee_slant = TEE_BIN * dv.bin_width_m()
    assert zone["cfg"]["teeForwardM"] == pytest.approx(tee_slant, abs=0.02)


@needs_compiler
def test_the_page_sets_the_zone_and_a_narrow_one_refuses_more(tmp_path):
    raw = synth_shot_dump(path_deg=3.0, hla_deg=8.0, ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M)
    base = dict(tee_bin=TEE_BIN, tee_range_m=TEE_RANGE_M)
    wide = dv.analyze_dump(raw, dv.ViewerOptions(**base, zone_half_width_m=2.0))["firmware"]
    narrow = dv.analyze_dump(raw, dv.ViewerOptions(**base, zone_half_width_m=0.0))["firmware"]
    assert wide["zone"]["cfg"]["halfWidthM"] == pytest.approx(2.0)
    assert narrow["zone"]["cfg"]["halfWidthM"] == 0.0
    assert narrow["zone"]["summary"]["inside"] <= wide["zone"]["summary"]["inside"]
    assert (
        narrow["zone"]["summary"]["reasons"]["left"] + narrow["zone"]["summary"]["reasons"]["right"]
        >= wide["zone"]["summary"]["reasons"]["left"] + wide["zone"]["summary"]["reasons"]["right"]
    )


def test_the_viewer_uses_this_boards_calibration_unless_told_not_to(monkeypatch, tmp_path):
    raw = json.loads(Path("config/iwr6843_calibration_reference.json").read_text(encoding="utf-8"))
    raw["azimuth_offset_rad"] = 0.3
    board_file = tmp_path / "iwr6843_calibration.json"
    board_file.write_text(json.dumps(raw), encoding="utf-8")
    from openflight.iwr6843 import (
        calibration as cal_module,  # pylint: disable=import-outside-toplevel
    )

    monkeypatch.setattr(cal_module, "BOARD_CAL_PATH", board_file)
    board = dv.board_for(dv.ViewerOptions(pitch_deg=12.0))
    assert board.az_offset_rad == pytest.approx(0.3) and board.pitch_deg == pytest.approx(12.0)
    plain = dv.board_for(dv.ViewerOptions(board_calibration=False, pitch_deg=12.0))
    assert plain.az_offset_rad == 0.0 and plain.elem_gain == (1.0,) * 8
    assert plain.pitch_deg == pytest.approx(12.0)


def test_zone_options_parse_from_the_page():
    options = dv.ViewerOptions.from_mapping(
        {"zone_half_width_m": "0.25", "zone_max_height_m": "", "board_calibration": "false"}
    )
    assert options.zone_half_width_m == pytest.approx(0.25)
    assert options.zone_max_height_m is None
    assert options.board_calibration is False


@needs_compiler
def test_a_whole_shot_carries_the_band_and_the_impact_fit():
    raw = synth_shot_dump(ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M)
    data = dv.analyze_dump(
        raw,
        dv.ViewerOptions(tee_bin=TEE_BIN, dest_bin=TEE_BIN, tee_range_m=TEE_RANGE_M, band_bins=6.0),
    )
    json.dumps(data, allow_nan=False)
    firmware = data["firmware"]
    assert firmware["ok"], firmware.get("error")
    lo, hi = firmware["band"]
    assert lo < TEE_BIN < hi
    fit = firmware["impact_fit"]
    assert fit is not None and fit["verdict"] in fw.FIT_VERDICT_NAMES
    ball_m = firmware["ball_range_m"]
    assert ball_m == pytest.approx(TEE_BIN * 6.0 / 128)
    drawn = 0
    for track in fit["tracks"].values():
        if track["why"] != "ok":
            assert track["line"] is None
            continue
        (t0, r0), (t1, r1) = track["line"]
        assert t1 == pytest.approx(track["time_us"])
        assert r1 == pytest.approx(ball_m)
        assert r0 == pytest.approx(ball_m + track["speed_mps"] * (t0 - t1) * 1e-6)
        drawn += 1
    assert drawn >= 1


def test_default_options_are_the_boards():
    """Tee bin 32 with no ball locked, trigger snr 1 and ball snr 2.5 on the peak statistic, a 6-bin band."""
    options = dv.ViewerOptions()
    assert options.tee_bin == 32
    assert options.dest_bin is None
    assert options.snr == 1.0
    assert options.stat == "peak"
    assert options.band_bins == 6.0
    assert options.ball_snr == 2.5
    assert dv.tee_bin_for(options) == 32


@needs_compiler
def test_default_options_place_the_band():
    raw = synth_shot_dump(ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M)
    data = dv.analyze_dump(raw, dv.ViewerOptions(tee_bin=TEE_BIN, tee_range_m=TEE_RANGE_M))
    assert data["firmware"]["band"] is not None


@needs_compiler
def test_band_zero_turns_the_band_off():
    raw = synth_shot_dump(ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M)
    options = dv.ViewerOptions(tee_bin=TEE_BIN, tee_range_m=TEE_RANGE_M, band_bins=0.0)
    assert dv.analyze_dump(raw, options)["firmware"]["band"] is None


def test_ball_snr_reaches_the_replay(monkeypatch):
    seen = {}

    def capture(_raw, config):
        seen["config"] = config
        raise RuntimeError("stop here")

    monkeypatch.setattr(dv.fr, "replay_dump", capture)
    dv.analyze_dump(_variable_dump(), dv.ViewerOptions.from_mapping({"ball_snr": "4.5"}))
    assert seen["config"].ball_snr == 4.5
    assert seen["config"].snr == 1.0


@needs_compiler
def test_impact_fit_json_stays_json_safe_when_a_track_speed_is_non_finite():
    raw = synth_shot_dump(ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M)
    config = fr.ReplayConfig(tee_bin=TEE_BIN, dest_bin=TEE_BIN, band_bins=6.0)
    result = fr.replay_dump(raw, config)
    ok_name = next(name for name, t in result.impact_fit.tracks.items() if t.why == "ok")
    broken = dataclasses.replace(result.impact_fit.tracks[ok_name], speed_mps=float("nan"))
    tracks = dict(result.impact_fit.tracks)
    tracks[ok_name] = broken
    result = dataclasses.replace(
        result, impact_fit=dataclasses.replace(result.impact_fit, tracks=tracks)
    )

    out = dv._impact_fit_json(result)
    json.dumps(out, allow_nan=False)
    assert out["tracks"][ok_name]["line"] is None


# --- session context ---------------------------------------------------------


def _write_session(path: Path, capture_name: str, *, torn: bool = False, **iwr_extra) -> None:
    rows = [
        {
            "type": "session_start",
            "trigger_type": "sound",
            "config": {
                "iwr6843": {
                    "config": "config/x.cfg",
                    "self_trigger": "triggerCfg 41 6.0 2",
                    "tee_slant_range_m": 1.845,
                    "tilt_deg": 10.4,
                    **iwr_extra,
                }
            },
        },
        {
            "type": "iwr6843_capture",
            "shot_number": 2,
            "capture_path": f"/home/pi/openflight_sessions/iwr6843/{capture_name}",
            "ball_speed_mph": 53.1,
            "trigger_delta_ms": -462.8,
            "capture_error": "adaptive retention stopped: ambiguous",
        },
        {"type": "shot_detected", "shot_number": 1, "club_speed_mph": 10.0},
        {"type": "shot_detected", "shot_number": 2, "club_speed_mph": 43.0},
    ]
    text = "\n".join(json.dumps(r) for r in rows) + "\n"
    if torn:
        text += '{"type": "session_end", "ts'
    path.write_text(text, encoding="utf-8")


def test_session_context_finds_the_log_in_the_parent_folder(tmp_path):
    dumps = tmp_path / "iwr6843"
    dumps.mkdir()
    dump = dumps / "iwr6843_x_002.l3dump"
    dump.write_bytes(b"")
    _write_session(tmp_path / "session_a.jsonl", dump.name, torn=True)
    (tmp_path / "unrelated.jsonl").write_text('{"type": "session_start"}\n', encoding="utf-8")

    context = dv.session_context(dump)

    assert context["session_file"] == "session_a.jsonl"
    assert context["trigger_type"] == "sound"
    assert context["ball_speed_mph"] == 53.1
    assert context["shot"]["club_speed_mph"] == 43.0  # shot 2, not shot 1
    assert context["defaults"] == {
        "tee_bin": 41,
        "snr": 6.0,
        "tee_range_m": 1.845,
        "pitch_deg": 10.4,
    }
    dv.ViewerOptions.from_mapping(context["defaults"])  # the page can post them back


def test_session_context_offers_the_array_depth_the_kiosk_logged(tmp_path):
    """A session on another radar front logged its depth: the tee bin uses it."""
    dumps = tmp_path / "iwr6843"
    dumps.mkdir()
    dump = dumps / "iwr6843_x_002.l3dump"
    dump.write_bytes(b"")
    _write_session(tmp_path / "session_a.jsonl", dump.name, array_depth_m=0.016)

    defaults = dv.session_context(dump)["defaults"]

    assert defaults["array_depth_m"] == 0.016
    assert dv.ViewerOptions.from_mapping(defaults).array_depth_m == 0.016


def test_session_context_is_none_without_a_matching_capture(tmp_path):
    dump = tmp_path / "iwr6843_y_001.l3dump"
    dump.write_bytes(b"")
    # Mentions the name only as a substring of another capture.
    _write_session(tmp_path / "session_b.jsonl", "iwr6843_y_001.l3dump.bak")
    assert dv.session_context(dump) is None


# --- server ------------------------------------------------------------------


@pytest.fixture(scope="module")
def viewer_module():
    spec = importlib.util.spec_from_file_location("dump_viewer_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def client(viewer_module, tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.l3dump").write_bytes(_variable_dump())
    (tmp_path / "notes.txt").write_text("not a capture", encoding="utf-8")
    (tmp_path.parent / f"{tmp_path.name}-outside.l3dump").write_bytes(_variable_dump())
    return viewer_module.create_app(tmp_path).test_client()


def test_server_lists_captures_recursively(client):
    body = client.get("/api/files").get_json()
    assert [f["path"] for f in body["files"]] == ["sub/a.l3dump"]
    assert body["files"][0]["bytes"] > 0


def test_server_serves_the_default_options(client):
    """The page fills its form from these, so the defaults live in one place."""
    body = client.get("/api/defaults").get_json()
    assert body == dataclasses.asdict(dv.ViewerOptions())
    assert (body["tee_bin"], body["dest_bin"], body["snr"], body["stat"], body["band_bins"]) == (
        32,
        None,
        1.0,
        "peak",
        6.0,
    )
    assert body["pitch_deg"] == pytest.approx(10.0)


def test_page_has_a_box_for_every_option(client):
    page = client.get("/").data.decode()
    for name in dataclasses.asdict(dv.ViewerOptions()):
        assert f'id="{name}"' in page, name


def test_server_serves_the_page(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"L3 Dump Viewer" in response.data


def test_server_analyzes_a_listed_capture(client, monkeypatch):
    monkeypatch.setattr(dv.fr, "replay_dump", _raise)
    response = client.post(
        "/api/analyze", json={"path": "sub/a.l3dump", "options": {"tee_bin": "25"}}
    )
    assert response.status_code == 200, response.get_json()
    body = json.loads(response.data)
    assert body["name"] == "a.l3dump"
    assert body["context"] is None
    assert body["tee_bin"] == 25


@pytest.mark.parametrize(
    "path",
    ["../outside.l3dump", "notes.txt", "sub/missing.l3dump", "", "/etc/passwd"],
)
def test_server_refuses_paths_outside_the_folder_or_not_captures(client, tmp_path, path):
    if path == "../outside.l3dump":
        path = f"../{tmp_path.name}-outside.l3dump"
    response = client.post("/api/analyze", json={"path": path})
    assert response.status_code == 400
    assert "not a capture" in response.get_json()["error"]
    assert client.get("/api/context", query_string={"path": path}).status_code == 400


def test_server_analyzes_an_upload(client, monkeypatch):
    monkeypatch.setattr(dv.fr, "replay_dump", _raise)
    response = client.post(
        "/api/analyze",
        data={
            "file": (io.BytesIO(_variable_dump()), "dropped.l3dump"),
            "options": json.dumps({"tee_bin": 25}),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["name"] == "dropped.l3dump"


def test_server_reports_bad_options_and_bad_dumps_as_400(client):
    response = client.post("/api/analyze", json={"path": "sub/a.l3dump", "options": {"x": 1}})
    assert response.status_code == 400
    assert "unknown options" in response.get_json()["error"]
    response = client.post(
        "/api/analyze",
        data={"file": (io.BytesIO(b"NOPE" + bytes(40)), "bad.l3dump")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert "bad magic" in response.get_json()["error"]


def _raise(*_args, **_kwargs):
    raise RuntimeError("firmware replay disabled in this test")


def test_session_context_finds_a_log_in_a_sibling_session_logs_folder(tmp_path):
    """The trackman export layout: <day>/openflight/{iwr6843,session_logs}/."""
    dumps = tmp_path / "iwr6843"
    logs = tmp_path / "session_logs"
    dumps.mkdir()
    logs.mkdir()
    dump = dumps / "iwr6843_z_001.l3dump"
    dump.write_bytes(b"")
    _write_session(logs / "session_c_trackman.jsonl", dump.name)
    context = dv.session_context(dump)
    assert context is not None and context["session_file"] == "session_c_trackman.jsonl"


@needs_compiler
def test_the_viewer_can_switch_the_ball_search_and_shows_the_hypotheses():
    raw = synth_shot_dump(
        path_deg=3.0, hla_deg=2.0, vla_deg=12.0, ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M
    )
    options = dv.ViewerOptions.from_mapping({"tee_bin": TEE_BIN, "ball_hypotheses": "true"})
    assert options.ball_hypotheses is True
    data = dv.analyze_dump(raw, options)
    json.dumps(data, allow_nan=False)
    frames = data["firmware"]["frames"]
    assert any(frame["ball_hypotheses"] for frame in frames)
    first = next(frame["ball_hypotheses"] for frame in frames if frame["ball_hypotheses"])
    assert {"id", "points"} <= set(first[0])


# --- CSS colour tokens ------


def _css_tokens() -> dict[str, str]:
    html = (Path(__file__).parents[1] / "scripts" / "iwr6843" / "dump_viewer.html").read_text(
        encoding="utf-8"
    )
    return dict(re.findall(r"--([a-z-]+):\s*(#[0-9a-fA-F]{6})", html))


def test_the_ball_is_blue_and_nothing_else_uses_that_blue():
    tokens = _css_tokens()
    assert tokens["ball"].lower() == "#339af0"
    others = {name: value.lower() for name, value in tokens.items() if name != "ball"}
    assert "#339af0" not in others.values(), others


def test_the_page_has_no_host_ball_leave_panel():
    """The host ball-leave detector was removed (2026-09-30)."""
    html = (Path(__file__).parents[1] / "scripts" / "iwr6843" / "dump_viewer.html").read_text(
        encoding="utf-8"
    )
    assert "py" not in _css_tokens()
    for gone in ("python_trigger", "py_level", "py_hits", "Host ball-leave"):
        assert gone not in html, gone


# --- labels ------------------------------------------------------------------


def _label_payload(**over):
    body = {
        "version": 1,
        "reviewed": True,
        "ball": {"points": [{"frame": 2, "range_bin": 41.5, "doppler_mps": 30.0}]},
        "club": {"points": []},
        "tolerances": {"range_bins": 1.0, "min_coverage": 0.8},
        "notes": "n",
    }
    body.update(over)
    return body


def test_get_labels_without_a_file_is_an_empty_unreviewed_template(client):
    body = client.get("/api/labels", query_string={"path": "sub/a.l3dump"}).get_json()
    assert body["dump"] == "a.l3dump"
    assert body["reviewed"] is False
    assert body["ball"] == {"points": []} and body["club"] == {"points": []}
    assert len(body["dump_sha256"]) == 64


def test_put_labels_saves_a_sidecar_next_to_the_dump_and_get_returns_it(client, tmp_path):
    response = client.put(
        "/api/labels", query_string={"path": "sub/a.l3dump"}, json=_label_payload()
    )
    assert response.status_code == 200, response.get_json()
    assert (tmp_path / "sub" / "a.l3dump.labels.json").is_file()
    body = client.get("/api/labels", query_string={"path": "sub/a.l3dump"}).get_json()
    assert body["ball"]["points"] == [{"frame": 2, "range_bin": 41.5, "doppler_mps": 30.0}]
    assert body["reviewed"] is True
    # The sidecar is not itself listed as a capture.
    assert [f["path"] for f in client.get("/api/files").get_json()["files"]] == ["sub/a.l3dump"]


def test_put_labels_ignores_a_stale_client_hash(client):
    body = _label_payload(dump="x.l3dump", dump_sha256="stale")
    response = client.put("/api/labels", query_string={"path": "sub/a.l3dump"}, json=body)
    assert response.status_code == 200
    assert response.get_json()["dump"] == "a.l3dump"


def test_put_labels_refuses_a_frame_beyond_the_dump(client, tmp_path):
    body = _label_payload(ball={"points": [{"frame": 4, "range_bin": 41.0}]})  # 4 frames: 0..3
    response = client.put("/api/labels", query_string={"path": "sub/a.l3dump"}, json=body)
    assert response.status_code == 400
    assert "frame 4" in response.get_json()["error"]
    assert not (tmp_path / "sub" / "a.l3dump.labels.json").exists()


@pytest.mark.parametrize(
    "body",
    [
        _label_payload(version=9),
        _label_payload(ball={"points": [{"frame": 1, "range_bin": float("nan")}]}),
        _label_payload(bogus=1),
        _label_payload(ball={"points": 5}),
        _label_payload(club={"points": None}),
        [],
    ],
)
def test_put_labels_reports_invalid_labels_as_400(client, body):
    response = client.put("/api/labels", query_string={"path": "sub/a.l3dump"}, json=body)
    assert response.status_code == 400


@pytest.mark.parametrize("method", ["get", "put"])
@pytest.mark.parametrize(
    "path", ["notes.txt", "sub/missing.l3dump", "", "/etc/passwd", "../x.l3dump"]
)
def test_labels_endpoints_refuse_paths_outside_the_folder_or_not_captures(client, method, path):
    kwargs = {"json": _label_payload()} if method == "put" else {}
    response = getattr(client, method)("/api/labels", query_string={"path": path}, **kwargs)
    assert response.status_code == 400


def test_get_labels_reports_a_changed_dump_as_400(client, tmp_path):
    client.put("/api/labels", query_string={"path": "sub/a.l3dump"}, json=_label_payload())
    dump = tmp_path / "sub" / "a.l3dump"
    dump.write_bytes(dump.read_bytes() + b"\0")
    response = client.get("/api/labels", query_string={"path": "sub/a.l3dump"})
    assert response.status_code == 400
    assert "changed since it was labelled" in response.get_json()["error"]


ANNOTATE_IDS = [
    "annotate",
    "ann-ball",
    "ann-club",
    "ann-seed",
    "ann-clear",
    "ann-reviewed",
    "ann-range-tol",
    "ann-min-cov",
    "ann-notes",
    "ann-save",
    "ann-status",
]


def test_page_has_the_annotate_controls(client):
    page = client.get("/").data.decode()
    for name in ANNOTATE_IDS:
        assert f'id="{name}"' in page, name
    assert "/api/labels" in page


def test_annotate_marks_are_not_the_ball_blue_reused_for_something_else(client):
    """The ball keeps its colour: labels use the object colours, no new blue."""
    page = client.get("/").data.decode()
    assert "ball label" in page and "club label" in page


def test_upload_drops_annotate_and_map_keeps_zoom(client):
    page = client.get("/").data.decode()
    upload = page.split("function useUpload", 1)[1].split("loadFiles();", 1)[0]
    assert "annOff(true)" in upload and "ANN_NEEDS_CAPTURE" in upload
    assert 'uirevision: "map"' in page
    assert "!current" in page.split("async function annSave", 1)[1][:200]


class _AncestorIds(HTMLParser):
    """The ids of every open element around each element that has an id."""

    def __init__(self):
        super().__init__()
        self.stack: list[str | None] = []
        self.ancestors: dict[str, list[str]] = {}

    def handle_starttag(self, tag, attrs):
        if tag in ("input", "br", "img", "meta", "link", "hr"):
            element_id = dict(attrs).get("id")
            if element_id:
                self.ancestors[element_id] = [i for i in self.stack if i]
            return
        element_id = dict(attrs).get("id")
        if element_id:
            self.ancestors[element_id] = [i for i in self.stack if i]
        self.stack.append(element_id)

    def handle_endtag(self, tag):
        if self.stack:
            self.stack.pop()


def test_the_annotate_status_is_visible_when_the_annotate_body_is_hidden(client):
    """Load errors and the upload hint are written before #annBody is ever shown."""
    parser = _AncestorIds()
    parser.feed(client.get("/").data.decode())
    assert "annBody" in parser.ancestors and "ann-status" in parser.ancestors
    assert "annBody" not in parser.ancestors["ann-status"]
    assert "annPanel" in parser.ancestors["ann-status"]


def test_seeding_without_a_firmware_track_says_so_and_drops_the_aliased_doppler(client):
    page = client.get("/").data.decode()
    seed = page.split('$("#ann-seed").addEventListener', 1)[1].split("});", 1)[0]
    assert "no firmware track to seed from" in seed
    assert "doppler_mps" not in seed


def test_the_reviewed_checkbox_says_it_covers_both_objects(client):
    page = client.get("/").data.decode()
    label = re.search(r'<input type="checkbox" id="ann-reviewed">([^<]*)<', page).group(1)
    assert "BOTH ball and club" in label


# --- a manifest beside the dump configures the page like it configures the tests ---


def _write_manifest(folder, entry=None, default=None):
    manifest = {
        "default": default
        or {"tee_bin": 34, "dest_bin": 49, "post_from_frame": 9, "notes": "range session"},
        "a.l3dump": entry
        or {"pitch_deg": 10.4, "band_bins": 3.0, "expect": {"ball_speed_mps": [28, 45]}},
    }
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_session_context_offers_the_manifest_options_when_no_session_mentions_the_dump(tmp_path):
    dump = tmp_path / "a.l3dump"
    dump.write_bytes(b"")
    _write_manifest(tmp_path)

    context = dv.session_context(dump)

    assert context["session_file"] is None
    assert context["defaults"] == {
        "tee_bin": 34,
        "dest_bin": 49,
        "post_from_frame": 9,
        "pitch_deg": 10.4,
        "band_bins": 3.0,
    }
    dv.ViewerOptions.from_mapping(context["defaults"])  # the page can post them back


def test_the_manifest_wins_over_the_session_log_for_the_keys_it_sets(tmp_path):
    dump = tmp_path / "a.l3dump"
    dump.write_bytes(b"")
    _write_session(tmp_path / "session_a.jsonl", dump.name)
    _write_manifest(tmp_path, entry={"tee_bin": 39, "dest_bin": None})

    context = dv.session_context(dump)

    assert context["session_file"] == "session_a.jsonl"
    defaults = context["defaults"]
    assert defaults["tee_bin"] == 39  # the session log said 41
    assert defaults["post_from_frame"] == 9
    assert defaults["snr"] == 6.0  # the manifest is silent on it: the session still applies
    assert defaults["pitch_deg"] == 10.4
    assert "dest_bin" not in defaults  # a null entry is "not set", never the string "None"


def test_a_manifest_that_gives_the_dump_no_tee_bin_is_no_manifest_options(tmp_path):
    dump = tmp_path / "a.l3dump"
    dump.write_bytes(b"")
    (tmp_path / "manifest.json").write_text(json.dumps({"a.l3dump": {"notes": "x"}}))
    assert dv.session_context(dump) is None


def test_a_dump_without_a_manifest_entry_gets_the_manifest_default(tmp_path):
    dump = tmp_path / "other.l3dump"
    dump.write_bytes(b"")
    _write_manifest(tmp_path)
    assert dv.session_context(dump)["defaults"]["tee_bin"] == 34


def test_context_endpoint_returns_the_manifest_options(client, tmp_path):
    _write_manifest(tmp_path / "sub")
    context = client.get("/api/context?path=sub/a.l3dump").get_json()
    assert context["defaults"]["dest_bin"] == 49
    assert context["defaults"]["post_from_frame"] == 9


def test_the_analysed_firmware_config_uses_the_manifest_options(client, tmp_path, monkeypatch):
    _write_manifest(tmp_path / "sub")
    seen = []

    def record(_raw, config):
        seen.append(config)
        raise ValueError("stop after the config")

    monkeypatch.setattr(dv.fr, "replay_dump", record)
    context = client.get("/api/context?path=sub/a.l3dump").get_json()
    response = client.post(
        "/api/analyze", json={"path": "sub/a.l3dump", "options": context["defaults"]}
    )
    assert response.status_code == 200, response.get_json()
    (config,) = seen
    assert (config.tee_bin, config.dest_bin, config.post_from_frame) == (34, 49, 9)
    assert config.pitch_deg == 10.4


def test_the_page_applies_checkbox_and_select_defaults(client):
    page = client.get("/").data.decode()
    apply = page.split("function applyDefaults", 1)[1].split("function readForm", 1)[0]
    assert "checkbox" in apply


def test_the_page_says_when_no_session_log_was_found_even_with_manifest_options(client):
    page = client.get("/").data.decode()
    ctx = page.split("function renderCtx", 1)[1].split("function chip", 1)[0]
    assert "!c || !c.session_file" in ctx


def test_hide_removes_the_open_dump_from_the_list_and_remembers_it(client):
    """Hiding is a list filter for this served folder, remembered in the browser."""
    page = client.get("/").data.decode()
    assert 'id="hide"' in page and 'id="show-hidden"' in page
    assert "openflight.dumpViewer.hidden" in page
    render = page.split("function renderFiles()", 1)[1].split("async function selectFile", 1)[0]
    assert "hidden.has(f.path)" in render
    hide = page.split("async function hideCurrent()", 1)[1].split("async function run", 1)[0]
    assert "setHidden" in hide and "selectFile" in hide and "filesRoot" in page
    opening = page.split("function openFromHash()", 1)[1].split("function renderFiles", 1)[0]
    assert "hidden.has" in opening


def test_switching_dumps_keeps_only_the_users_edits(client):
    """Each capture opens on its own session's settings, with what the user
    changed laid over them. A session's defaults are never saved as the user's:
    opening a Studio capture after a Swisscanuck one used to replay it at
    Swisscanuck's tee, trigger snr, tilt and heights."""
    page = client.get("/").data.decode()
    run = page.split("async function run(fresh)", 1)[1].split("\nfunction ", 1)[0]
    assert "formFor(ctx.defaults)" in run
    assert "saveForm" not in page and "keepSettings" not in page
    form_for = page.split("function formFor(defaults)", 1)[1].split("\n}", 1)[0]
    assert form_for.index("resetForm()") < form_for.index("applyDefaults(defaults)")
    assert form_for.index("applyDefaults(defaults)") < form_for.index("applyDefaults(edits)")
    assert "openflight.dumpViewer.edits:" in page
    load = page.split("async function loadFiles()", 1)[1].split("function openFromHash", 1)[0]
    assert "restoreEdits()" in load
    reset = page.split('$("#reset").onclick', 1)[1].split('$("#useFreeze")', 1)[0]
    assert "clearEdits()" in reset and "formFor(" in reset
    assert 'OPTS.forEach((k) => $("#" + k).addEventListener("change", () => { saveEdit(k);' in page


def _page() -> str:
    return (Path(__file__).parents[1] / "scripts" / "iwr6843" / "dump_viewer.html").read_text(
        encoding="utf-8"
    )


def test_the_trajectory_view_has_a_raw_fitted_both_toggle():
    html = _page()
    assert 'id="tabsTraj"' in html
    for value in ("both", "raw", "fitted"):
        assert f'data-t="{value}"' in html
    assert 'let trajShow = "both"' in html


def test_the_trajectory_view_draws_the_reconstruction_and_tolerates_its_absence():
    """Review Focus 5: an older payload (no filtered_position) still draws the raw track."""
    html = _page()
    body = html[html.index("function renderTraj(") : html.index("// ---------- annotate")]
    assert "filtered_position" in body
    assert ".filter((p) => p.filtered_position)" in body, (
        "points with no reconstruction are skipped"
    )
    assert "filter_hypothesis" in body and "angle_confidence" in body


@needs_compiler
def test_shot_points_carry_their_reconstruction_to_the_page():
    raw = synth_shot_dump(
        path_deg=3.0, hla_deg=2.0, vla_deg=12.0, ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M
    )
    data = dv.analyze_dump(raw, dv.ViewerOptions(tee_bin=TEE_BIN, tee_range_m=TEE_RANGE_M))
    json.dumps(data, allow_nan=False)
    firmware = data["firmware"]
    for point in firmware["points"] + firmware["ball_points"]:
        assert {
            "filtered_position",
            "filter_accepted",
            "filter_hypothesis",
            "angle_confidence",
        } <= set(point)
        assert point["filter_hypothesis"] in fw.FILTER_HYP_NAMES
    assert "angle_why" in firmware["launch"]


def test_the_hover_only_reports_a_fit_for_reconstructed_points():
    html = _page()
    body = html[html.index("function renderTraj(") : html.index("// ---------- annotate")]
    assert "p.filter_accepted === false" in body
    assert 'p.filter_hypothesis ?? "unfiltered"' not in body


def test_a_track_without_a_reconstruction_is_still_drawn_raw():
    page = _page()
    assert 'const alone = trajShow === "raw" || !list.some((p) => p.filtered_position);' in page
    assert (
        'if (trajShow !== "fitted" || !(list || []).some((p) => p.filtered_position)) raw(' in page
    )


def test_the_launch_chip_says_why_the_angles_are_missing():
    page = _page()
    assert "F.launch.angle_why" in page and "F.launch.angles_accepted" in page
    assert "angles: " in page


def _dtl_body(page: str) -> str:
    return page[page.index("// ---------- down the line") : page.index("// ---------- annotate")]


def test_the_down_the_line_view_plays_back_with_the_frame_cursor():
    page = _page()
    assert 'id="pdtl"' in page and 'id="tabsDtl"' in page
    assert 'let dtlShow = "raw"' in page
    set_frame = page[page.index("function setFrame(") : page.index("function renderProfile(")]
    assert "renderDtl()" in set_frame, "the view follows the slider and play"
    body = _dtl_body(page)
    assert "p.frame <= frame" in body, "the trail stops at the current frame"
    assert 'uirevision: "dtl"' in body, "playback keeps the user's camera"


def test_the_down_the_line_view_looks_downrange_from_behind_the_radar():
    body = _dtl_body(_page())
    assert "eye: { x: -" in body
    assert "range: [yh, -yh]" in body, "+y (right) is drawn on the right from behind"


def test_the_down_the_line_view_skips_unplaced_points_and_falls_back_to_raw():
    body = _dtl_body(_page())
    assert 'dtlShow === "fitted" && p.filtered_position ? p.filtered_position : p.position' in body
    assert ".filter((p) => dtlPos(p))" in body


# --- the board's own fire record and aim (#386) ---------------------------------------


def test_the_page_carries_the_boards_fire_record_and_its_aim():
    from test_iwr6843_dump_fire import fire_record, pack

    from openflight.iwr6843.dump import DUMP_VERSION_FIRE

    page = dv.analyze_dump(pack())
    fire = page["board_fire"]
    assert (fire["source"], fire["cause"], fire["version"]) == ("range", "crossing", 12)
    assert (fire["dest_bin"], fire["tee_bin"], fire["dest_source"]) == (36, 34, "ball")
    assert (fire["locked_bin"], fire["lead_bins"], fire["notice_us"]) == (37, 1, 412)
    assert fire["points_held"] == 1
    json.dumps(fire)  # the page gets it as JSON

    v11 = dv.analyze_dump(pack(version=DUMP_VERSION_FIRE))["board_fire"]
    assert v11["dest_bin"] == 36 and v11["version"] == 11
    assert (v11["dest_source"], v11["locked_bin"], v11["lead_bins"]) == (None, None, None)

    assert dv.analyze_dump(pack(fire_record=None))["board_fire"] is None  # did not fire
    assert dv.board_fire({"version": 10}) is None  # no record before version 11
    assert dv.board_fire({"fire_record": fire_record(valid=False)}) is None


def test_the_boards_club_points_land_on_the_dump_frames_before_the_freeze(monkeypatch):
    """Points and the record count pre frames captured; the fire is the last pre frame."""
    from test_iwr6843_dump_fire import fire_record

    def point(frame, bin_):
        return {
            "frame": frame,
            "timestamp_us": frame * 2000,
            "range_bin": bin_,
            "radial_velocity_mps": -30.0,
            "energy": 1.0,
        }

    record = fire_record(frame=500, points=[point(490, 30.0), point(497, 33.0), point(500, 35.5)])
    monkeypatch.setattr(dv.fr, "freeze_frame", lambda meta: 8)  # fire on dump frame 7
    fire = dv.board_fire({"version": 12, "fire_record": record})
    assert fire["fire_frame"] == 7
    assert [(p["dump_frame"], p["range_bin"]) for p in fire["points"]] == [(4, 33.0), (7, 35.5)]
    assert fire["points_held"] == 3  # frame 490 is older than the frames kept

    monkeypatch.setattr(dv.fr, "freeze_frame", lambda meta: None)
    unplaced = dv.board_fire({"version": 12, "fire_record": record})
    assert unplaced["fire_frame"] is None and unplaced["points"] == []


def test_session_context_carries_the_shots_trigger_aim(tmp_path):
    dumps = tmp_path / "iwr6843"
    dumps.mkdir()
    dump = dumps / "iwr6843_x_002.l3dump"
    dump.write_bytes(b"")
    log = tmp_path / "session_a.jsonl"
    _write_session(log, dump.name)
    assert dv.session_context(dump)["trigger_aim"] is None  # a session before #386

    aim = {"aim": "unmeasured", "trigger_bin": 41, "tape_bin": 40, "locked_bin": 43}
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    rows[1]["trigger_aim"] = aim
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert dv.session_context(dump)["trigger_aim"] == aim


def test_the_page_draws_the_boards_fire_and_aim():
    page = _page()
    assert "function boardFireText" in page
    assert 'chip(C.gate, "board fire", boardFireText(D.board_fire, m.version))' in page
    assert 'mark("board aim (fire record)", vmark(B.dest_bin' in page
    assert 'mark("board locked ball (fire record)", vmark(B.locked_bin' in page
    assert "c.trigger_aim" in page


def _render_function(page: str, name: str) -> str:
    start = page.index(f"function {name}(")
    return page[start : page.index("\n}\n", start)]


@pytest.mark.parametrize("plot", ["renderMap", "renderClutter", "renderTimeline", "renderProfile"])
def test_every_line_and_band_on_a_2d_plot_is_in_its_legend(plot):
    """Plotly keeps shapes out of the legend: each plot draws its lines, bands
    and boxes through marking(), which adds a named legend entry for each."""
    body = _render_function(_page(), plot)
    assert "shapes.push(" not in body, "a shape drawn without a legend entry"
    assert "marking(shapes, traces" in body


def test_the_legend_names_the_tee_the_events_and_the_frame_cursor():
    page = _page()
    marking = _render_function(page, "marking")
    assert 'meta: "marking"' in marking and "x: [null], y: [null]" in marking
    assert 't.meta === "marking" && t.name === name' in marking, "each name once"
    assert 'mark("tee", vmark(D.tee_bin, "#ffffff", "dash"))' in page
    assert "events().forEach((e) => mark(e.name, hmark(" in page
    assert "events().forEach((e) => marking(shapes, traces, e.name, tmark(" in page
    assert page.count("cursorLegend(traces);") == 2
    # The cursor the legend names is the one setFrame draws.
    assert "hmark(t, CURSOR.color, \"solid\", CURSOR.width)" in page
    assert "tmark(t, CURSOR.color, \"solid\", CURSOR.width)" in page


# --- replaying a dump as the board ran it (#386) --------------------------------------


@pytest.mark.parametrize(
    "record, version, want",
    [
        (  # follow with a locked ball: aims lead bins short of it
            {
                "dest_source": "ball",
                "dest_bin": 36,
                "tee_bin": 34,
                "locked_bin": 37,
                "lead_bins": 1,
            },
            12,
            {"tee_bin": 34, "dest_bin": 37, "follow_lead_bins": 1, "snr": 6.0},
        ),
        (  # off or on: the trigger aims at the tee, no lock recorded
            {
                "dest_source": "tee",
                "dest_bin": 34,
                "tee_bin": 34,
                "locked_bin": None,
                "lead_bins": 0,
            },
            12,
            {"tee_bin": 34, "follow_lead_bins": 0, "snr": 6.0},
        ),
        (  # follow with nothing locked falls back to the tee
            {
                "dest_source": "fallback",
                "dest_bin": 34,
                "tee_bin": 34,
                "locked_bin": None,
                "lead_bins": 0,
            },
            12,
            {"tee_bin": 34, "follow_lead_bins": 0, "snr": 6.0},
        ),
        (  # 1.0.5 (v11): follow aimed straight at the locked ball, no lead
            {"dest_bin": 36, "tee_bin": 34},
            11,
            {"tee_bin": 34, "dest_bin": 36, "follow_lead_bins": 0, "snr": 6.0},
        ),
        (
            {"dest_bin": 34, "tee_bin": 34},
            11,
            {"tee_bin": 34, "follow_lead_bins": 0, "snr": 6.0},
        ),
    ],
)
def test_the_fire_record_says_how_to_replay_the_dump(record, version, want):
    from test_iwr6843_dump_fire import fire_record, pack

    raw = pack(version=version, fire_record=fire_record(**record))
    assert dv.fire_record_options(parse_header(raw)) == want


def test_a_dump_without_a_fire_record_sets_nothing():
    from test_iwr6843_dump_fire import pack

    assert dv.fire_record_options(parse_header(pack(fire_record=None))) == {}


def test_the_context_replays_as_the_board_ran_with_the_manifest_on_top(tmp_path):
    """The dump's own fire record beats the session log's triggerCfg; a
    hand-written manifest entry still wins over both."""
    from test_iwr6843_dump_fire import fire_record, pack

    dump = tmp_path / "iwr6843_x_001.l3dump"
    dump.write_bytes(
        pack(
            fire_record=fire_record(
                dest_source="ball", dest_bin=36, tee_bin=34, locked_bin=37, lead_bins=1
            )
        )
    )
    context = dv.session_context(dump)
    assert context["session_file"] is None
    assert context["defaults"] == {"tee_bin": 34, "dest_bin": 37, "follow_lead_bins": 1, "snr": 6.0}

    _write_manifest(tmp_path, default={"tee_bin": 39})
    assert dv.session_context(dump)["defaults"]["tee_bin"] == 39


def test_the_replay_aims_the_follow_lead_short_of_the_ball():
    from test_iwr6843_dump_fire import pack

    page = dv.analyze_dump(pack(), dv.ViewerOptions(tee_bin=34, dest_bin=37, follow_lead_bins=2))
    config = page["firmware"]["config"]
    assert (config["tee_bin"], config["dest_bin"], config["follow_lead_bins"]) == (34, 37, 2)


def test_the_page_has_a_follow_lead_input():
    page = _page()
    assert 'id="follow_lead_bins"' in page
    assert '"follow_lead_bins"' in page.split("const OPTS = [", 1)[1].split("];", 1)[0]


# --- the rig's mount heights in the replay (#431) -------------------------------------


def _replay_heights(options):
    from test_iwr6843_dump_fire import pack

    page = dv.analyze_dump(pack(), options)
    return page["firmware"]["config"]["overrides"], page["heights"]


def test_heights_set_in_the_options_reach_the_replays_ball_fit():
    overrides, heights = _replay_heights(
        dv.ViewerOptions(board_calibration=False, radar_height_m=0.05, ball_height_m=0.051)
    )
    assert overrides["ball.fit.radarHeightM"] == pytest.approx(0.05)
    assert overrides["ball.fit.teeBallHeightM"] == pytest.approx(0.051)
    assert heights["radar_height_m"] == pytest.approx(0.05)
    assert heights["ball_height_m"] == pytest.approx(0.051)


def test_without_options_the_board_calibration_heights_are_used():
    overrides, heights = _replay_heights(dv.ViewerOptions(board_calibration=False))
    assert overrides["ball.fit.radarHeightM"] == pytest.approx(0.152)
    assert overrides["ball.fit.teeBallHeightM"] == pytest.approx(0.04)
    assert (heights["radar_height_m"], heights["ball_height_m"]) == pytest.approx((0.152, 0.04))


def test_the_ball_height_reaches_both_the_swing_zone_and_the_fit():
    """The zone's tee position moves with the ball height, as the fit's does."""
    from test_iwr6843_dump_fire import pack

    def zone_cfg(ball):
        page = dv.analyze_dump(
            pack(),
            dv.ViewerOptions(board_calibration=False, radar_height_m=0.3, ball_height_m=ball),
        )
        return page["firmware"]["zone"]["cfg"]

    assert zone_cfg(0.02) != zone_cfg(0.3)


def test_an_out_of_range_height_is_rejected_and_the_firmware_default_kept(caplog):
    with caplog.at_level("WARNING"):
        overrides, heights = _replay_heights(
            dv.ViewerOptions(board_calibration=False, radar_height_m=0.9)
        )
    assert "ball.fit.radarHeightM" not in overrides
    assert heights["radar_height_m"] == pytest.approx(0.152)
    assert heights["radar_source"] == "firmware default"
    assert "outside" in caplog.text


def test_a_dump_with_a_session_log_picks_up_the_rigs_heights(tmp_path):
    dump = tmp_path / "iwr6843_x_002.l3dump"
    dump.write_bytes(b"")
    _write_session(
        tmp_path / "session_a.jsonl", dump.name, radar_height_m=0.05, ball_height_m=0.051
    )
    defaults = dv.session_context(dump)["defaults"]
    assert (defaults["radar_height_m"], defaults["ball_height_m"]) == (0.05, 0.051)


def test_a_dump_replays_at_the_ball_snr_its_session_ran(tmp_path):
    """meiguopiwang's 2026-12-11 session started at 1.0; replaying it at the
    recordings' 3 hid what the board did (#441)."""
    dump = tmp_path / "iwr6843_x_002.l3dump"
    dump.write_bytes(b"")
    _write_session(tmp_path / "session_a.jsonl", dump.name, ball_snr=1.0)
    assert dv.session_context(dump)["defaults"]["ball_snr"] == 1.0


def test_a_menu_change_before_the_capture_sets_its_ball_snr_and_one_after_does_not(tmp_path):
    dump = tmp_path / "iwr6843_x_002.l3dump"
    dump.write_bytes(b"")
    log = tmp_path / "session_a.jsonl"
    _write_session(log, dump.name, ball_snr=1.0)
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    change = lambda v: {"type": "config_change", "config": {"iwr6843_ball_snr": v}}  # noqa: E731
    rows = [rows[0], change(1.5), change(2.0), rows[1], change(3.0), *rows[2:]]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert dv.session_context(dump)["defaults"]["ball_snr"] == 2.0


def test_a_dump_replays_at_the_tilt_the_board_ran(tmp_path):
    """With an inclinometer the board's fit runs at tilt_deg plus the enclosure's
    pitch (board_tilt_deg). meiguopiwang's 12-11 board ran 8.51 and 13.54 deg
    against a configured 9.4: replaying at tilt_deg moved every VLA."""
    dump = tmp_path / "iwr6843_x_002.l3dump"
    dump.write_bytes(b"")
    _write_session(tmp_path / "session_a.jsonl", dump.name, board_tilt_deg=13.54)
    assert dv.session_context(dump)["defaults"]["pitch_deg"] == 13.54


def test_a_session_without_a_board_tilt_replays_at_its_configured_tilt(tmp_path):
    dump = tmp_path / "iwr6843_x_002.l3dump"
    dump.write_bytes(b"")
    _write_session(tmp_path / "session_a.jsonl", dump.name, board_tilt_deg=None)
    assert dv.session_context(dump)["defaults"]["pitch_deg"] == 10.4


def test_a_session_that_left_the_ball_snr_to_the_firmware_sets_none(tmp_path):
    """null in the log is "the firmware's default", which depends on the
    firmware that ran: the replay keeps its own (fr.DEFAULT_BALL_SNR)."""
    dump = tmp_path / "iwr6843_x_002.l3dump"
    dump.write_bytes(b"")
    _write_session(tmp_path / "session_a.jsonl", dump.name, ball_snr=None)
    assert "ball_snr" not in dv.session_context(dump)["defaults"]


@pytest.mark.parametrize(
    "options, context, want",
    [
        ({}, {}, ("board calibration", "board calibration")),
        (
            {"radar_height_m": 0.05, "ball_height_m": 0.051},
            {"radar_height_m": 0.05, "ball_height_m": 0.051},
            ("session", "session"),
        ),
        ({"radar_height_m": 0.08}, {"radar_height_m": 0.05}, ("page", "board calibration")),
    ],
)
def test_the_page_says_where_each_height_came_from(options, context, want):
    sources = dv.height_sources(dv.ViewerOptions(**options), context)
    assert (sources["radar_source"], sources["ball_source"]) == want


def test_the_page_has_radar_and_ball_height_inputs_and_shows_the_heights_used():
    page = _page()
    assert 'id="radar_height_m"' in page and 'id="ball_height_m"' in page
    opts = page.split("const OPTS = [", 1)[1].split("];", 1)[0]
    assert '"radar_height_m"' in opts and '"ball_height_m"' in opts
    assert "D.heights" in page


# --- more of what the dump already carries (#386, #424, #429) -------------------------


def test_the_boards_impact_lands_on_the_dumps_clock():
    """The board stamps frame k as k x its frame period, so the impact sits
    (impact - fire frame's stamp) after the fire frame on the dump's clock."""
    meta = {"frame_period_us": 3000, "n_frames": 4, "frame_time_offsets_us": (0, 3100, 6050, 9000)}
    record = {"frame": 20, "impact_us": 20 * 3000 + 1500}
    assert dv.board_impact_ms(record, meta, fire_frame=2) == pytest.approx((6050 + 1500) / 1000)
    # Before the fire frame (a negative difference), and across a 32-bit wrap.
    assert dv.board_impact_ms(
        {"frame": 20, "impact_us": 20 * 3000 - 2000}, meta, 2
    ) == pytest.approx(4.05)
    wrap = {"frame": 2_000_000, "impact_us": (2_000_000 * 3000 + 500) % 2**32}
    assert dv.board_impact_ms(wrap, meta, 2) == pytest.approx(6.55)
    # The dump cannot place it without a frame period or a fire frame.
    assert dv.board_impact_ms(record, {**meta, "frame_period_us": 0}, 2) is None
    assert dv.board_impact_ms(record, meta, None) is None


def test_the_fire_record_carries_its_band_region_rules_and_peaks():
    from test_iwr6843_dump_fire import pack

    fire = dv.analyze_dump(pack())["board_fire"]
    assert fire["band"] == [31.0, 37.0]
    assert fire["region"] == [36 - 12, 36 + 3]  # destination less approach, plus past
    assert (fire["trig_frames"], fire["horizon_ms"]) == (812, pytest.approx(62.5))
    assert (fire["end_m"], fire["end_min_mps"]) == (0.5, 20.0)
    assert (fire["leave_fired"], fire["leave_speed_mps"], fire["leave_start_bin"]) == (
        False,
        0.0,
        0.0,
    )
    assert fire["max_stat"] == [[22, 100.0], [23, 900.0]]
    json.dumps(fire)


def test_the_clutter_map_comes_with_its_bins():
    from test_iwr6843_dump_fire import pack

    clutter = dv.analyze_dump(pack())["clutter"]
    assert set(clutter) == {"bins", "avg", "dev", "seen", "updates", "window"}
    assert (
        len(clutter["bins"]) == len(clutter["avg"]) == len(clutter["dev"]) == len(clutter["seen"])
    )


def test_a_dump_without_a_clutter_map_has_none():
    assert dv.clutter_section({"version": 9}) is None


def test_the_page_draws_the_clutter_map_and_the_boards_band_region_and_impact():
    page = _page()
    assert 'id="pclutter"' in page and "function renderClutter" in page
    assert "B.band" in page and "B.region" in page and "B.impact_ms" in page
    assert "B.max_stat" in page


# --- hover help -----------------------------------------------------------------------


def _help_keys(page: str) -> set[str]:
    start = page.index("const HELP = {")
    block = page[start : page.index("\n};", start)]
    entries = re.findall(r'^ +(?:"([^"\n]+)"|([\w-]+)): "', block, re.MULTILINE)
    return {quoted or bare for quoted, bare in entries}


def test_every_help_entry_points_at_something_on_the_page():
    """A help text for a control, tab, card or chip that is gone (or renamed)
    would never show: each key names an id, a data-v/data-t tab, a card
    heading, a chip label or a session row the page renders."""
    page = _page()
    keys = _help_keys(page)
    assert len(keys) > 60
    chips = page.split("function renderChips", 1)[1].split("\nfunction ", 1)[0]
    rows = page.split("function renderCtx", 1)[1].split("\nfunction ", 1)[0]
    for key in keys:
        kind, _, name = key.partition(":")
        if not name:
            assert f'id="{key}"' in page or key == "zone", key
        elif kind == "v":
            assert f'data-v="{name}"' in page, key
        elif kind == "t":
            assert f'data-t="{name}"' in page, key
        elif kind == "card":
            assert f"<h3>{name}</h3>" in page, key
        elif kind == "chip":
            assert f'"{name}"' in chips, key
        elif kind == "ctx":
            assert f'["{name}"' in rows, key
        else:
            raise AssertionError(f"unknown help kind {key}")


def test_every_sidebar_control_card_and_tab_has_hover_help():
    """Hover help is the page's documentation: a new setting, button, card or
    tab without an entry fails here."""
    page = _page()
    keys = _help_keys(page)
    aside = page[page.index("<aside>") : page.index("</aside>")]
    controls = set(re.findall(r'<(?:input|select|button)[^>]*\bid="([^"]+)"', aside))
    zone = {i for i in controls if i.startswith("zone_")}
    undocumented = controls - keys - zone - {"pick", "show-hidden"}
    assert not undocumented, f"no hover help for {sorted(undocumented)}"
    cards = set(re.findall(r'<div class="card-h"><h3>([^<]+)</h3>', page))
    assert len(cards) >= 7
    assert not {f"card:{c}" for c in cards} - keys
    tabs = {f"v:{v}" for v in re.findall(r'data-v="([^"]+)"', page)}
    tabs |= {f"t:{t}" for t in re.findall(r'data-t="([^"]+)"', page)}
    assert tabs and not tabs - keys


def test_the_help_box_replaces_native_titles_and_links_the_guide():
    page = _page()
    assert 'tip.id = "helpTip"' in page and 'el.removeAttribute("title")' in page
    assert "docs/iwr6843/dump-viewer.md" in page
    assert (Path(__file__).parents[1] / "docs" / "iwr6843" / "dump-viewer.md").exists()


def test_session_and_replay_settings_fold_and_annotating_folds_the_settings():
    """On a 1080p screen the labelling panel sits below the replay settings:
    both sections fold, remember it, and Annotate tracks folds the settings."""
    page = _page()
    aside = page[page.index("<aside>") : page.index("</aside>")]
    for section in ("sectSession", "sectReplay"):
        assert f'<details class="sect" id="{section}" open>' in aside
    replay = aside[aside.index('id="sectReplay"') : aside.index("</details>", aside.index('id="sectReplay"'))]
    assert 'id="tee_bin"' in replay and 'id="useFreeze"' in replay
    assert 'id="run"' not in replay and 'id="annPanel"' not in replay  # always in view
    assert '$("#annotate").addEventListener("change", (e) => { if (e.target.checked) $("#sectReplay").open = false; });' in page
    assert "storageSet(SECTIONS_KEY, sectionState)" in page


def test_save_labels_is_pinned_to_the_sidebar_and_ctrl_s_saves():
    """Save is in reach however far the sidebar is scrolled: a bar pinned to
    its bottom, shown while annotating, and Ctrl+S from anywhere."""
    page = _page()
    aside = page[page.index("<aside>") : page.index("</aside>")]
    bar = aside.index('<div class="savebar" id="annSaveBar" hidden>')
    assert aside.index('id="ann-save"') > bar
    assert aside.index('id="ann-reviewed"') > bar, "reviewed sits in the bar with Save"
    assert aside.index('id="annBody"') < bar  # outside the panel, a child of the sidebar
    assert ".savebar { position: sticky; bottom: -12px;" in page
    assert '$("#annBody").hidden = false; $("#annSaveBar").hidden = false;' in page
    assert '$("#annBody").hidden = true; $("#annSaveBar").hidden = true;' in page
    assert '(e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s" && ann.on' in page


def test_the_labelling_guide_shows_a_good_replay_and_one_to_fix():
    """The guide's examples are committed images, not dead links."""
    docs = Path(__file__).parents[1] / "docs"
    guide = (docs / "iwr6843" / "dump-viewer.md").read_text(encoding="utf-8")
    images = re.findall(r"!\[[^\]]*\]\(\.\./assets/([^)]+)\)", guide)
    assert {"dump-viewer-label-good.png", "dump-viewer-label-fix.png"} <= set(images)
    for name in images:
        assert (docs / "assets" / name).is_file(), name


def _js_function(page: str, name: str) -> str:
    start = page.index(f"function {name}(")
    return page[start : page.index("\n}\n", start)]


def test_saving_reviewed_with_an_empty_object_asks_first():
    """Reviewed with no club points tells the test there was no club: right
    for nothing, wrong for a real shot whose club is not marked yet."""
    save = _js_function(_page(), "annSave")
    assert 'const empty = ["ball", "club"].filter((o) => !L[o].points.length);' in save
    assert "if (L.reviewed && empty.length && !confirm(" in save
    assert save.index("confirm(") < save.index("fetch(")


def test_every_label_edit_keeps_a_draft_and_save_drops_it():
    page = _page()
    changed = _js_function(page, "annChanged")
    assert "ann.dirty = true;" in changed and "annDraftKeep();" in changed
    # No edit marks the labels dirty except through annChanged.
    assert page.count("ann.dirty = true") == 1
    assert "annChanged(" in _js_function(page, "annSet")  # a map click
    assert 'annChanged("seeded from firmware (unsaved)")' in page
    assert 'annChanged("cleared (unsaved)")' in page
    assert 'if (ann.on) annChanged(annCounts() + " (unsaved)")' in page
    assert "ann.dirty = false; annDraftDrop();" in _js_function(page, "annSave")


def test_a_draft_comes_back_only_onto_its_own_dump():
    page = _page()
    assert "d.sha === body.dump_sha256" in _js_function(page, "annDraftFor")
    load = _js_function(page, "annLoad")
    assert "const draft = annDraftFor(body);" in load
    assert "ann.labels = draft ? draft.labels : body; ann.dirty = !!draft;" in load
    assert "restored (Save labels to keep it)" in load


def test_leaving_a_capture_keeps_its_draft_and_unticking_discards_it():
    page = _page()
    off = _js_function(page, "annOff")
    assert "const keep = leavingCapture && ann.dirty && ann.draftKept;" in off
    assert "if (ann.dirty && !keep) annDraftDrop();" in off
    assert page.count("annOff(true)") == 3, "another capture, hiding it, an upload"
    assert '(e.target.checked ? annLoad() : annOff())' in page
    # Back on a capture with a draft (a reload keeps the capture in the URL).
    select = _js_function(page, "selectFile")
    assert "else if (storageGet(draftKey()))" in select


def test_the_page_warns_on_leaving_only_when_no_draft_was_kept():
    page = _page()
    assert "if (ann.dirty && !ann.draftKept) { e.preventDefault();" in page
    assert "return true; } catch (e) { return false; }" in _js_function(page, "storageSet")



# --- a link to a capture (#path) shows that capture -------------------------------------
# 2026-12-09: links to captures sent for re-checking opened, but the list did not
# show which capture was open: a hidden capture was ignored, the selected row
# stayed scrolled out of view, and the title had no folder.


def test_a_link_to_a_hidden_capture_unhides_and_opens_it():
    body = _js_function(_page(), "openFromHash")
    assert "hidden.has(hit.path) ||" not in body, "a link is explicit: never ignored"
    assert "hidden.delete(hit.path); setHidden(hidden);" in body
    assert body.index("setHidden(hidden)") < body.index("selectFile(hit.path)")


def test_the_selected_capture_is_scrolled_into_view_in_the_list():
    body = _js_function(_page(), "renderFiles")
    assert 'const sel = box.querySelector(".sel");' in body
    assert 'if (sel) sel.scrollIntoView({ block: "nearest" });' in body


def test_the_title_shows_the_captures_folder():
    assert '$("#title").textContent = current || D.name;' in _page()


# --- labels down the line -------------------------------------------------------------


def _shot_options() -> dv.ViewerOptions:
    return dv.ViewerOptions(tee_bin=TEE_BIN, tee_range_m=TEE_RANGE_M, board_calibration=False)


@needs_compiler
def test_a_labelled_point_lands_where_the_replay_puts_its_own_point():
    """A label is placed as the board places a tracked point: the angles the
    firmware measures at that frame and bin, then l3_frames_observe. Fed the
    replay's own ball points, it puts them where the replay did."""
    raw = synth_shot_dump(ball_speed_ms=60.0, hla_deg=6.0, vla_deg=12.0, tee_range_m=TEE_RANGE_M)
    config = dv.replay_config(_shot_options())
    result = fr.replay_dump(raw, config)
    aimed = [p for p in result.ball_points if p.angles_valid]
    assert len(aimed) >= 3, "the synthetic shot needs a ball with angles"
    placed = fr.place_points(raw, [(p.frame, p.range_bin) for p in result.ball_points], config)
    assert [q.frame for q in placed] == [p.frame for p in result.ball_points]
    for point, place in zip(result.ball_points, placed):
        if not point.angles_valid:
            continue
        assert place.angles_valid
        assert place.position == pytest.approx(point.position, abs=0.02), point.frame


@needs_compiler
def test_a_labelled_point_is_as_far_from_the_radar_as_its_range():
    raw = synth_shot_dump(ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M)
    config = dv.replay_config(_shot_options())
    (place,) = fr.place_points(raw, [(12, TEE_BIN + 4.3)], config)
    distance = math.dist((0.0, 0.0, 0.0), place.position)
    assert distance == pytest.approx((TEE_BIN + 4.3) * dv.bin_width_m() - config.range_bias_m, abs=1e-4)


@needs_compiler
def test_a_label_outside_its_frames_bins_or_frames_has_no_position():
    raw = synth_shot_dump(ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M)
    config = dv.replay_config(_shot_options())
    meta, _ = parse_dump(raw)
    start, count = fr.frame_window(meta, 3)
    beyond = [(3, start + count + 5.0), (3, start - 3.0), (meta["n_frames"] + 2, TEE_BIN)]
    for place in fr.place_points(raw, beyond, config):
        assert place.position is None and not place.angles_valid


def test_the_range_rate_through_labelled_points_is_their_fitted_slope():
    """The rate that picks the TDM branch, as l3_track_recent_rate gives the
    firmware's own track: range against time through the object's points."""
    stamps = [0, 2000, 4000, 6000]
    rate = fr.label_range_rate([(0, 40.0), (1, 42.0), (2, 44.0), (3, 46.0)], stamps, bin_width_m=0.05)
    assert rate == pytest.approx(2.0 * 0.05 / 0.002)
    assert fr.label_range_rate([(1, 42.0)], stamps, bin_width_m=0.05) is None
    assert fr.label_range_rate([(1, 42.0), (1, 43.0)], stamps, bin_width_m=0.05) is None


@needs_compiler
def test_place_labels_places_each_object_in_its_order():
    raw = synth_shot_dump(ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M)
    labels = Labels(
        dump="x.l3dump",
        dump_sha256=dump_sha256(raw),
        ball=(LabelPoint(12, TEE_BIN + 6.0), LabelPoint(13, TEE_BIN + 8.5)),
        club=(LabelPoint(2, TEE_BIN - 6.0),),
    )
    placed = dv.place_labels(raw, labels, _shot_options())
    assert [p["frame"] for p in placed["ball"]] == [12, 13]
    assert [p["range_bin"] for p in placed["ball"]] == [TEE_BIN + 6.0, TEE_BIN + 8.5]
    assert [p["frame"] for p in placed["club"]] == [2]
    assert all(len(p["position"]) == 3 for p in placed["ball"] + placed["club"] if p["position"])


def test_the_firmware_section_and_the_label_placement_share_one_replay_config():
    """Both read the same settings, so a label sits in the frame the tracks use."""
    source = Path(dv.__file__).read_text(encoding="utf-8")
    assert source.count("fr.ReplayConfig(") == 1
    assert "config = replay_config(options)" in source.split("def firmware_section", 1)[1]
    assert "replay_config(options)" in source.split("def place_labels", 1)[1]


def test_server_places_the_labels_it_is_sent(client, monkeypatch):
    seen = {}

    def fake_place(raw, labels, options):
        seen.update(raw=len(raw), ball=len(labels.ball), tee=options.tee_bin)
        return {"ball": [{"frame": 1, "range_bin": 30.0, "position": [1.0, 0.0, 0.1], "angles_valid": True}], "club": []}

    monkeypatch.setattr(dv, "place_labels", fake_place)
    labels = client.get("/api/labels?path=sub/a.l3dump").get_json()
    labels["ball"]["points"] = [{"frame": 1, "range_bin": 30.0}]
    response = client.post(
        "/api/place", json={"path": "sub/a.l3dump", "options": {"tee_bin": "25"}, "labels": labels}
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["ball"][0]["position"] == [1.0, 0.0, 0.1]
    assert seen == {"raw": len(_variable_dump()), "ball": 1, "tee": 25}


@pytest.mark.parametrize(
    "payload",
    [
        {"path": "sub/a.l3dump", "options": {}, "labels": "not labels"},
        {"path": "sub/a.l3dump", "options": {}},
        {"path": "../outside.l3dump", "options": {}, "labels": {}},
        "not an object",
    ],
)
def test_server_refuses_a_bad_place_request(client, payload):
    response = client.post("/api/place", json=payload)
    assert response.status_code == 400
    assert response.get_json()["error"]


def test_server_refuses_to_place_a_label_beyond_the_dumps_frames(client):
    labels = client.get("/api/labels?path=sub/a.l3dump").get_json()
    labels["ball"]["points"] = [{"frame": 999, "range_bin": 30.0}]
    response = client.post("/api/place", json={"path": "sub/a.l3dump", "options": {}, "labels": labels})
    assert response.status_code == 400
    assert "beyond" in response.get_json()["error"]


def test_the_down_the_line_view_draws_the_labels_with_the_tracks():
    page = _page()
    body = _dtl_body(page)
    assert "ann.on && ann.placed" in body
    assert '"ball label"' in body and '"club label"' in body
    assert 'symbol: "diamond"' in body, "labels are diamonds, as on the range map"
    assert "p.frame <= frame" in body, "labels play back with the cursor like the tracks"
    assert "fetch(\"/api/place\"" in page
    # Placed again after every edit, on loading and on a new replay; cleared when annotate goes off.
    assert "annPlace()" in page.split("function annChanged", 1)[1].split("\n}", 1)[0]
    assert "annPlace()" in page.split("async function annLoad", 1)[1].split("\n}", 1)[0]
    assert "annPlace()" in page.split("async function run(", 1)[1].split("\n}", 1)[0]
    assert "ann.placed = null" in page.split("function annOff", 1)[1].split("\n}", 1)[0]


DROPPED_HEAD_DUMP = (
    Path(__file__).parent
    / "radar"
    / "recordings"
    / "golfer_2026-09"
    / "iwr6843_20260916_184748_410_001.l3dump"
)


@needs_compiler
def test_ball_points_the_tracker_dropped_are_marked_not_held():
    """The tracker takes returns it later drops (too slow, stalled, a head off
    the ball's line). They used to be drawn as the ball track; each point now
    says whether the track still holds it."""
    context = dv.session_context(DROPPED_HEAD_DUMP) or {"defaults": {}}
    data = dv.analyze_dump(
        DROPPED_HEAD_DUMP.read_bytes(), dv.ViewerOptions.for_recording(context["defaults"])
    )
    json.dumps(data, allow_nan=False)
    points = data["firmware"]["ball_points"]
    held = [p for p in points if p["held"]]
    dropped = [p for p in points if not p["held"]]
    assert held and dropped
    # The dropped points come first: the club's follow-through before the ball.
    assert max(p["frame"] for p in dropped) < min(p["frame"] for p in held)
    # The held track climbs: a ball does not come back toward the radar.
    bins = [p["range_bin"] for p in held]
    assert bins == sorted(bins)


@needs_compiler
def test_the_replay_holds_exactly_the_points_left_on_the_ball_track():
    context = dv.session_context(DROPPED_HEAD_DUMP) or {"defaults": {}}
    config = dv.replay_config(dv.ViewerOptions.for_recording(context["defaults"]))
    result = fr.replay_dump(DROPPED_HEAD_DUMP.read_bytes(), config)
    assert sum(p.held for p in result.ball_points) == result.ball_track.core.count


def test_the_viewer_draws_dropped_ball_points_apart_from_the_track():
    html = _page()
    assert "const heldPts = " in html and "const droppedPts = " in html
    assert html.count('"ball dropped"') == 2  # the range x time map and the 3D surface
    assert 'pl(heldPts(F.ball_points), "ball track", C.ball)' in html
    assert 'add(heldPts(F.ball_points), "ball track", C.ball)' in html
    # Seeding labels from the firmware takes the held track, not the dropped candidates.
    assert 'ann.obj === "ball" ? heldPts(F.ball_points) : F.points' in html


def test_the_label_map_keeps_the_plot_toolbar_off_its_cells():
    """Plotly draws its toolbar (download, zoom) in the top right corner. With a
    small top margin it lies over the map's last range bins, and a click there
    presses a toolbar button instead of placing a label point."""
    html = _page()
    margin = re.search(r"const MAP_MARGIN = \{([^}]*)\}", html)
    assert margin, "the range x time map has no named margin"
    top = re.search(r"\bt:\s*(\d+)", margin.group(1))
    assert top and int(top.group(1)) >= 34
    assert 'uirevision: "map", margin: MAP_MARGIN' in html
