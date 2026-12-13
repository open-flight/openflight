"""The self-trigger's fire record (#387, firmware 1.0.5; the aim tail #386,
1.0.6): l3_fire.c and l3_trig_destination on the host."""

from __future__ import annotations

import ctypes

import pytest

from openflight.iwr6843 import fire_record as fr
from openflight.iwr6843 import firmware_host as fw


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_fire"))


def _trig() -> fw.Trig:
    trig = fw.Trig()
    trig.cfg.teeBin = 34
    trig.cfg.snr = 6.0
    trig.cfg.approachBins = 12
    trig.cfg.pastBins = 3
    trig.cfg.stat = fw.STAT_ENERGY
    trig.floor = 41.5
    trig.frames = 812
    trig.maxFirstBin = 22
    trig.maxBins = 3
    for i, value in enumerate((100.0, 900.0, 250.0)):
        trig.maxStat[i] = value
    return trig


def _track(bins, *, start=0) -> fw.ClubTrack:
    """A club track holding ``bins`` oldest first, its ring starting at ``start``."""
    track = fw.ClubTrack()
    track.why = fw.TRACK_WHY_NAMES.index("associated")
    for i, rng in enumerate(bins):
        point = track.points[(start + i) % fw.TRACK_POINTS]
        point.frame = 100 + i
        point.timestampUs = 1000 * (100 + i)
        point.rangeBin = rng
        point.radialVelocityMps = -30.0 - i
        point.energy = 5000.0 + i
    track.count = len(bins)
    track.next = (start + len(bins)) % fw.TRACK_POINTS
    return track


def _impact() -> fw.Impact:
    impact = fw.Impact()
    impact.cfg.horizonS = 0.004
    impact.cfg.endM = 0.40
    impact.cfg.endMinMps = 20.0
    impact.fired = 1
    impact.cause = fw.IMPACT_CAUSE_NAMES.index("crossing")
    impact.offsetS = 0.00175
    impact.impactTimestampUs = 41918
    return impact


def _leave() -> fw.Leave:
    leave = fw.Leave()
    leave.startBin = 35.5
    leave.speedMps = 0.0
    return leave


def _band(valid=1) -> fw.Band:
    band = fw.Band()
    band.valid = valid
    band.loBin = 31.0
    band.hiBin = 37.0
    return band


def _take(lib, *, track=None, source=fr.SOURCE_RANGE, band=None) -> fw.FireRecord:
    record = fw.FireRecord()
    lib.l3_fire_record_take(
        ctypes.byref(record),
        source,
        57,
        36,
        ctypes.byref(_trig()),
        ctypes.byref(track if track is not None else _track([30.0, 32.5, 35.0])),
        ctypes.byref(_impact()),
        ctypes.byref(_leave()),
        ctypes.byref(band if band is not None else _band()),
    )
    return record


def test_the_c_the_mirror_and_the_parser_agree_on_the_size(lib):
    assert lib.l3_fire_record_size() == ctypes.sizeof(fw.FireRecord) == fr.FIRE_RECORD.size


def test_the_record_holds_the_state_the_trigger_fired_from(lib):
    record = fr.parse_fire_record(bytes(_take(lib)))

    assert record["valid"] is True
    assert record["source"] == "range"
    assert record["cause"] == "crossing"
    assert record["frame"] == 57
    assert (record["dest_bin"], record["tee_bin"]) == (36, 34)
    assert (record["approach_bins"], record["past_bins"]) == (12, 3)
    assert record["stat"] == "energy"
    assert record["floor"] == pytest.approx(41.5)
    assert record["threshold"] == pytest.approx(41.5 * 6.0)
    assert record["snr"] == pytest.approx(6.0)
    assert record["trig_frames"] == 812
    assert record["band"] == {"lo_bin": pytest.approx(31.0), "hi_bin": pytest.approx(37.0)}
    assert record["offset_ms"] == pytest.approx(1.75)
    assert record["impact_us"] == 41918
    assert (record["horizon_s"], record["end_m"], record["end_min_mps"]) == pytest.approx(
        (0.004, 0.40, 20.0)
    )
    assert record["track_why"] == "associated"
    assert record["leave_fired"] is False
    assert record["max_first_bin"] == 22
    assert record["max_stat"] == pytest.approx([100.0, 900.0, 250.0])
    assert [p["range_bin"] for p in record["points"]] == pytest.approx([30.0, 32.5, 35.0])
    assert record["points"][0] == {
        "frame": 100,
        "timestamp_us": 100000,
        "range_bin": pytest.approx(30.0),
        "radial_velocity_mps": pytest.approx(-30.0),
        "energy": pytest.approx(5000.0),
    }


def test_points_are_oldest_first_across_the_ring_wrap(lib):
    track = _track([float(b) for b in range(5)], start=fw.TRACK_POINTS - 2)
    record = fr.parse_fire_record(bytes(_take(lib, track=track)))
    assert [p["range_bin"] for p in record["points"]] == pytest.approx([0, 1, 2, 3, 4])


def test_a_full_track_keeps_every_point(lib):
    track = _track([float(b) for b in range(fw.TRACK_POINTS)], start=7)
    record = fr.parse_fire_record(bytes(_take(lib, track=track)))
    assert len(record["points"]) == fw.TRACK_POINTS
    assert record["points"][-1]["range_bin"] == pytest.approx(fw.TRACK_POINTS - 1)


def test_no_band_is_recorded_as_none(lib):
    record = fr.parse_fire_record(bytes(_take(lib, band=_band(valid=0))))
    assert record["band"] is None


def test_a_cleared_record_says_no_fire(lib):
    record = _take(lib)
    lib.l3_fire_record_clear(ctypes.byref(record))
    parsed = fr.parse_fire_record(bytes(record))
    assert parsed["valid"] is False
    assert parsed["points"] == []


def test_triggerlog_fire_prints_the_record_then_its_points(lib):
    record = _take(lib, source=fr.SOURCE_LEAVE)
    line = ctypes.create_string_buffer(256)

    lib.l3_fire_record_format(ctypes.byref(record), line, len(line))
    text = line.value.decode()
    assert text.startswith("fire valid=1 source=leave cause=crossing frame=57 dest=36 tee=34 ")
    assert "floor=41.50 thr=249.00 snr=6.00" in text
    assert "offsetms=1.75" in text and "points=3" in text

    assert lib.l3_fire_record_format_point(ctypes.byref(record), 1, line, len(line)) > 0
    assert line.value.decode().startswith("firept i=1 frame=101 t=101000 bin=32.50 vr=-31.00")
    assert lib.l3_fire_record_format_point(ctypes.byref(record), 3, line, len(line)) == 0


def test_a_cleared_record_prints_valid_0(lib):
    record = fw.FireRecord()
    lib.l3_fire_record_clear(ctypes.byref(record))
    line = ctypes.create_string_buffer(256)
    lib.l3_fire_record_format(ctypes.byref(record), line, len(line))
    assert line.value.decode() == "fire valid=0"


def _python_record(**aim):
    return {
        "valid": True,
        "source": "range",
        "cause": "end",
        "frame": 9,
        "impact_us": 5,
        "dest_bin": 36,
        "tee_bin": 34,
        "approach_bins": 12,
        "past_bins": 3,
        "stat": "peak",
        "band": None,
        "track_why": "coasted",
        "leave_fired": True,
        "floor": 2.0,
        "threshold": 12.0,
        "snr": 6.0,
        "trig_frames": 3,
        "offset_ms": -0.5,
        "horizon_s": 0.0625,
        "end_m": 0.5,
        "end_min_mps": 20.0,
        "leave_speed_mps": 31.0,
        "leave_start_bin": 35.0,
        "max_first_bin": 20,
        "max_stat": [1.0, 2.0],
        "points": [
            {
                "frame": 1,
                "timestamp_us": 2,
                "range_bin": 3.0,
                "radial_velocity_mps": -4.0,
                "energy": 5.0,
            }
        ],
        **aim,
    }


AIM = {"dest_source": "ball", "locked_bin": 43, "lead_bins": 2, "notice_us": 310}
NO_AIM = {"dest_source": None, "locked_bin": None, "lead_bins": None, "notice_us": None}


@pytest.mark.parametrize(
    ("version", "aim", "expected"),
    [
        (fr.VERSION_AIM, AIM, AIM),
        (
            fr.VERSION_AIM,
            {"dest_source": "fallback", "locked_bin": None, "lead_bins": 0, "notice_us": None},
            {"dest_source": "fallback", "locked_bin": None, "lead_bins": 0, "notice_us": None},
        ),
        (fr.VERSION_FIRE, AIM, NO_AIM),  # a version 11 record has no tail
    ],
    ids=["v12-ball", "v12-fallback", "v11"],
)
def test_the_python_packer_round_trips(version, aim, expected):
    record = _python_record(**aim)
    raw = fr.pack_fire_record(record, version)
    assert len(raw) == fr.fire_record_struct(version).size
    parsed = fr.parse_fire_record(raw, version=version)
    # offset_ms goes through float32 seconds; the rest is float32-exact.
    assert parsed.pop("offset_ms") == pytest.approx(record.pop("offset_ms"))
    assert parsed == {**record, **expected}


def test_the_v11_layout_is_the_v12_layout_less_its_tail():
    assert fr.FIRE_RECORD.size - fr.FIRE_RECORD_V11.size == 8
    raw = fr.pack_fire_record(_python_record(**AIM))
    v11 = fr.parse_fire_record(raw[: fr.FIRE_RECORD_V11.size], version=fr.VERSION_FIRE)
    v12 = fr.parse_fire_record(raw)
    assert {k: v for k, v in v12.items() if k not in AIM} == {
        k: v for k, v in v11.items() if k not in AIM
    }


def test_no_other_version_carries_a_record():
    with pytest.raises(ValueError, match="no fire record"):
        fr.fire_record_struct(10)


def test_a_record_taken_without_an_aim_says_tee_and_unknown(lib):
    record = fr.parse_fire_record(bytes(_take(lib)))
    assert (record["dest_source"], record["locked_bin"], record["lead_bins"]) == ("tee", None, 0)
    assert record["notice_us"] is None


def test_the_aim_and_the_notice_time_reach_the_record_and_its_line(lib):
    record = _take(lib)
    dest = fw.TrigDest(bin=41, lockedBin=43, source=fw.TRIG_DEST_BALL, leadBins=2)
    lib.l3_fire_record_set_aim(ctypes.byref(record), ctypes.byref(dest), 310)
    parsed = fr.parse_fire_record(bytes(record))
    assert {k: parsed[k] for k in AIM} == AIM
    line = ctypes.create_string_buffer(128)
    lib.l3_fire_record_format_aim(ctypes.byref(record), line, len(line))
    assert line.value.decode() == "fireaim dest=ball locked=43 lead=2 noticeus=310"


def test_the_aim_line_marks_no_lock_and_no_time(lib):
    record = _take(lib)
    dest = fw.TrigDest(bin=36, lockedBin=fw.TRIG_NO_BIN, source=fw.TRIG_DEST_FALLBACK)
    lib.l3_fire_record_set_aim(ctypes.byref(record), ctypes.byref(dest), 0xFFFFFFFF)
    line = ctypes.create_string_buffer(128)
    lib.l3_fire_record_format_aim(ctypes.byref(record), line, len(line))
    assert line.value.decode() == "fireaim dest=fallback locked=- lead=0 noticeus=-"


def test_a_cleared_record_prints_no_aim_line(lib):
    record = fw.FireRecord()
    lib.l3_fire_record_clear(ctypes.byref(record))
    line = ctypes.create_string_buffer(128)
    assert lib.l3_fire_record_format_aim(ctypes.byref(record), line, len(line)) == 0


def _destination(lib, tee, follow, locked, ball, lead):
    dest = fw.TrigDest()
    lib.l3_trig_destination(tee, follow, locked, ball, lead, ctypes.byref(dest))
    return dest.bin, dest.source, dest.lockedBin, dest.leadBins


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        # Not following: the tee, whatever the detector holds.
        ((41, 0, 1, 44, 2), (41, fw.TRIG_DEST_TEE, fw.TRIG_NO_BIN, 0)),
        # Following without a lock: the tee, as the fallback.
        ((41, 1, 0, 0, 2), (41, fw.TRIG_DEST_FALLBACK, fw.TRIG_NO_BIN, 0)),
        # Following a lock: the ball less the lead.
        ((41, 1, 1, 44, 0), (44, fw.TRIG_DEST_BALL, 44, 0)),
        ((41, 1, 1, 44, 2), (42, fw.TRIG_DEST_BALL, 44, 2)),
        ((41, 1, 1, 44, 8), (36, fw.TRIG_DEST_BALL, 44, 8)),
        # A lead past the maximum is clamped to it.
        ((41, 1, 1, 44, 200), (36, fw.TRIG_DEST_BALL, 44, 8)),
        # Never below bin 0: the applied lead is what was taken off.
        ((41, 1, 1, 3, 8), (0, fw.TRIG_DEST_BALL, 3, 3)),
    ],
    ids=["tee", "fallback", "ball", "ball-2", "ball-8", "clamped", "floor-0"],
)
def test_the_destination_is_the_tee_the_fallback_or_the_ball_less_the_lead(lib, args, expected):
    assert _destination(lib, *args) == expected


def test_the_destination_names(lib):
    names = [lib.l3_trig_dest_name(i).decode() for i in range(4)]
    assert names == ["tee", "ball", "fallback", "?"]


def test_a_short_record_raises_short_so_a_streaming_reader_waits():
    with pytest.raises(ValueError, match="short fire record"):
        fr.parse_fire_record(b"\x01" * (fr.FIRE_RECORD.size - 1))
