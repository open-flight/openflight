"""The fire record extension of the IWR6843 dump (version 11, firmware 1.0.5, #387;
version 12, firmware 1.0.6, #386).

Version 11 is version 10 plus, after the clutter map, l3_fire_record_t
(firmware/iwr6843/l3_fire.h): the state the self-trigger fired from. A replay
that starts cold cannot reproduce a false trigger; it starts from this.
Version 12 adds the record's aim tail: the destination's source, the locked
ball, the follow lead and when the Triggered notice was queued.
"""

from __future__ import annotations

import numpy as np
import pytest

from openflight.iwr6843 import dump as d
from openflight.iwr6843 import fire_record as fr
from openflight.iwr6843 import firmware_host as fw
from openflight.iwr6843 import firmware_replay as replay

TEMPERATURE = {key: 40 for key in d.TEMP_REPORT_KEYS}
EMPTY_MAP = {"first_bin": 20, "count": 0, "updates": 0, "avg": (), "dev": (), "seen": ()}


def fire_record(**overrides):
    record = {
        "valid": True,
        "source": "range",
        "cause": "crossing",
        "frame": 9,
        "impact_us": 41918,
        "dest_bin": 36,
        "tee_bin": 34,
        "approach_bins": 12,
        "past_bins": 3,
        "stat": "energy",
        "band": {"lo_bin": 31.0, "hi_bin": 37.0},
        "track_why": "associated",
        "leave_fired": False,
        "floor": 40.0,
        "threshold": 240.0,
        "snr": 6.0,
        "trig_frames": 812,
        "offset_ms": 1.5,
        "horizon_s": 0.0625,
        "end_m": 0.5,
        "end_min_mps": 20.0,
        "leave_speed_mps": 0.0,
        "leave_start_bin": 0.0,
        "max_first_bin": 22,
        "max_stat": [100.0, 900.0],
        "points": [
            {
                "frame": 7,
                "timestamp_us": 7000,
                "range_bin": 30.5,
                "radial_velocity_mps": -30.0,
                "energy": 5000.0,
            }
        ],
        "dest_source": "ball",
        "locked_bin": 37,
        "lead_bins": 1,
        "notice_us": 412,
    }
    record.update(overrides)
    return record


def timed_cube(n_frames=3, width=4):
    cube = np.zeros((n_frames, 6, 4, width), dtype=np.complex128)
    cube[..., 1] = 100 + 50j
    return cube


def pack(version=d.DUMP_VERSION_AIM, **overrides):
    n_frames = 3
    kwargs = dict(
        n_tx=3,
        version=version,
        sample_fmt=d.SAMPLE_RANGE_FFT_IQ16_VARIABLE_TIMED,
        range_bin_starts=(20,) * n_frames,
        range_bin_counts=(4,) * n_frames,
        frame_time_offsets_us=(0, 3000, 6000),
        temperature_report=TEMPERATURE,
        clutter_map=EMPTY_MAP,
        fire_record=fire_record(),
    )
    kwargs.update(overrides)
    return d.pack_dump(timed_cube(n_frames), **kwargs)


def _close(got, want):
    got, want = dict(got), dict(want)
    assert got.pop("offset_ms") == pytest.approx(want.pop("offset_ms"))
    assert got == want


def test_the_fire_record_round_trips_through_the_dump():
    meta, cube = d.parse_dump(pack())
    _close(meta["fire_record"], fire_record())
    assert meta["clutter_map"]["count"] == 0
    assert meta["temperature_report"] == TEMPERATURE
    assert np.allclose(cube[..., 1], 100 + 50j)


def test_a_version_11_dump_still_reads_with_no_aim():
    meta, cube = d.parse_dump(pack(version=d.DUMP_VERSION_FIRE))
    record = meta["fire_record"]
    assert (record["dest_bin"], record["tee_bin"], record["snr"]) == (36, 34, 6.0)
    assert {k: record[k] for k in ("dest_source", "locked_bin", "lead_bins", "notice_us")} == {
        "dest_source": None,
        "locked_bin": None,
        "lead_bins": None,
        "notice_us": None,
    }
    assert np.allclose(cube[..., 1], 100 + 50j)


@pytest.mark.parametrize(
    ("version", "layout"),
    [(d.DUMP_VERSION_FIRE, fr.FIRE_RECORD_V11), (d.DUMP_VERSION_AIM, fr.FIRE_RECORD)],
    ids=["v11", "v12"],
)
def test_the_header_accounts_for_the_record(version, layout):
    raw = pack(version=version)
    meta = d.parse_header(raw)
    clutter = d.CLUTTER_REPORT.size
    assert meta["header_nbytes"] == (d.HEADER.size + d.TEMP_REPORT.size + clutter + layout.size)
    assert len(raw) == meta["header_nbytes"] + d.payload_nbytes(meta, raw)


def test_a_board_that_did_not_fire_writes_a_cleared_record():
    """A GPIO edge, or a dump read without a fire since the rearm."""
    meta = d.parse_header(pack(fire_record=None))
    assert meta["fire_record"]["valid"] is False
    assert meta["fire_record"]["points"] == []


def test_older_versions_refuse_a_record_and_version_11_needs_the_map():
    with pytest.raises(ValueError, match="fire record"):
        pack(version=d.DUMP_VERSION_CLUTTER)
    with pytest.raises(ValueError, match="clutter map"):
        pack(clutter_map=None)
    meta = d.parse_header(pack(version=d.DUMP_VERSION_CLUTTER, fire_record=None))
    assert "fire_record" not in meta


def test_a_short_record_waits_for_more_bytes():
    raw = pack()
    cut = d.HEADER.size + d.TEMP_REPORT.size + d.CLUTTER_REPORT.size + 100
    with pytest.raises(ValueError, match="short fire record"):
        d.parse_header(raw[:cut])


def test_rewriting_a_dump_keeps_its_record():
    again = d.select_tdm_loops(pack(), start=0, count=1)
    assert d.parse_header(again)["fire_record"]["dest_bin"] == 36


def test_version_13_is_still_refused():
    raw = bytearray(pack())
    raw[4:6] = (d.MAX_SUPPORTED_DUMP_VERSION + 1).to_bytes(2, "little")
    with pytest.raises(ValueError, match="unsupported dump version"):
        d.parse_header(bytes(raw))


# --- the replay starts from the record ------------------------------------------------

needs_compiler = pytest.mark.skipif(
    fw.host_compiler() is None, reason="no C compiler for the firmware modules"
)
GOLFER_DUMP = (
    replay.RECORDINGS_DIR / "golfer_2026-09" / "iwr6843_20260919_190111_221_017.l3dump"
)


def with_record(raw: bytes, record: dict | None) -> bytes:
    """A recorded v7 capture re-packed as v12 carrying ``record``."""
    meta, cube = d.parse_dump(raw)
    return d.pack_dump(
        cube,
        n_tx=meta["n_tx"],
        trigger_frame=meta["trigger_frame"],
        version=d.DUMP_VERSION_AIM,
        frame_period_us=meta["frame_period_us"],
        sample_fmt=meta["sample_fmt"],
        range_bin_starts=meta["range_bin_starts"],
        range_bin_counts=meta["range_bin_counts"],
        frame_time_offsets_us=meta["frame_time_offsets_us"],
        temperature_report=meta["temperature_report"],
        clutter_map=EMPTY_MAP,
        fire_record=record,
    )


def kiosk() -> replay.ReplayConfig:
    return replay.ReplayConfig(tee_bin=52, band_bins=6.0, snr=1.0)


@needs_compiler
@pytest.mark.skipif(not GOLFER_DUMP.exists(), reason="recording missing")
def test_the_replay_starts_the_trigger_floor_from_the_record():
    """Cold, the floor starts from the capture's first frame; from a record it
    starts where the board's was. A floor far above any return never fires."""
    raw = GOLFER_DUMP.read_bytes()
    plain = replay.replay_dump(with_record(raw, None), kiosk())
    assert plain.fired_frame is not None, "the capture fires cold"
    deaf = replay.replay_dump(with_record(raw, fire_record(floor=1.0e15)), kiosk())
    assert deaf.fired_frame is None
    assert deaf.fire_record is not None and deaf.fire_record["floor"] == pytest.approx(1.0e15)
    assert plain.fire_record is None


@needs_compiler
@pytest.mark.skipif(not GOLFER_DUMP.exists(), reason="recording missing")
def test_a_cleared_record_replays_cold():
    raw = GOLFER_DUMP.read_bytes()
    plain = replay.replay_dump(raw, kiosk())
    cleared = replay.replay_dump(with_record(raw, None), kiosk())
    assert cleared.fired_frame == plain.fired_frame
