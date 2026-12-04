"""The self-trigger's fire record (#387, firmware 1.0.5): l3_fire.c on the host."""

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


def test_the_python_packer_round_trips():
    record = {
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
    }
    parsed = fr.parse_fire_record(fr.pack_fire_record(record))
    # offset_ms goes through float32 seconds; the rest is float32-exact.
    assert parsed.pop("offset_ms") == pytest.approx(record.pop("offset_ms"))
    assert parsed == record


def test_a_short_record_raises_short_so_a_streaming_reader_waits():
    with pytest.raises(ValueError, match="short fire record"):
        fr.parse_fire_record(b"\x01" * (fr.FIRE_RECORD.size - 1))
