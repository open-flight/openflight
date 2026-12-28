"""The debug panel's picture of one shot (``openflight.iwr6843.shot_view``).

The map must be the dump viewer's own, the board's fire record and the
firmware replay must stay apart, and a replay that cannot run must not take
the map with it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from iwr6843_synth import synth_shot_dump

from openflight.iwr6843 import dump_viewer as dv, firmware_host as fw, shot_view as sv
from openflight.iwr6843.dump import parse_dump

TEE_RANGE_M = 1.372
TEE_BIN = int(TEE_RANGE_M / (6.0 / 128))  # 29, as the dump viewer tests use
OPTIONS = dv.ViewerOptions(tee_bin=TEE_BIN, tee_range_m=TEE_RANGE_M)

needs_compiler = pytest.mark.skipif(
    fw.host_compiler() is None, reason="no C compiler for the firmware modules"
)


@pytest.fixture(scope="module")
def shot_dump() -> bytes:
    return synth_shot_dump(
        path_deg=3.0, hla_deg=2.0, vla_deg=12.0, ball_speed_ms=60.0, tee_range_m=TEE_RANGE_M
    )


def test_mti_map_is_the_dump_viewers_map(shot_dump):
    meta, cube = parse_dump(shot_dump)
    full = dv.frame_maps(meta, cube)

    small = dv.mti_map(meta, cube)

    assert small == {"bin0": full["bin0"], "width": full["width"], "mti_db": full["mti_db"]}


def test_the_view_is_small_json_on_the_viewers_axes(shot_dump):
    meta, cube = parse_dump(shot_dump)
    full = dv.frame_maps(meta, cube)

    view = sv.build_shot_view(shot_dump, options=OPTIONS, replay=False)

    text = json.dumps(view, allow_nan=False)
    assert len(text) < len(shot_dump) / 10
    assert view["n_frames"] == int(meta["n_frames"]) == len(view["mti_db"])
    assert len(view["timestamps_ms"]) == view["n_frames"]
    assert view["timestamps_ms"] == sorted(view["timestamps_ms"])
    assert view["bin0"] == full["bin0"]
    assert view["bin_width_m"] == pytest.approx(6.0 / 128)
    assert view["tee_bin"] == TEE_BIN
    for row, full_row in zip(view["mti_db"], full["mti_db"], strict=True):
        assert len(row) == full["width"] - full["bin0"]
        for value, full_value in zip(row, full_row, strict=True):
            if full_value is None:
                assert value is None
            else:
                assert value == pytest.approx(full_value, abs=0.05)
    cells = [value for row in view["mti_db"] for value in row if value is not None]
    assert view["db_range"] == [min(cells), max(cells)]


def test_without_a_fire_record_there_is_no_board_section(shot_dump):
    view = sv.build_shot_view(shot_dump, options=OPTIONS, replay=False)

    assert view["board"] is None
    assert view["replay"] == {"ok": False, "error": "replay not run"}


def test_the_board_section_is_the_fire_record_cut_down(shot_dump, monkeypatch):
    record = {
        "source": "range",
        "cause": "crossing",
        "dest_bin": 31,
        "tee_bin": 29,
        "dest_source": "tee",
        "locked_bin": None,
        "band": [26.0, 32.0],
        "region": [19, 34],
        "fire_frame": 8,
        "impact_ms": 17.25,
        "points_held": 3,
        "floor": 12.5,  # not drawn: left out
        "max_stat": [[20, 1.0]],
        "points": [
            {"dump_frame": 6, "range_bin": 22.123456, "radial_velocity_mps": 30.0, "energy": 9.0},
            {"dump_frame": 7, "range_bin": 25.5, "radial_velocity_mps": 31.0, "energy": 9.5},
        ],
    }
    monkeypatch.setattr(sv, "board_fire", lambda _meta: record)

    board = sv.build_shot_view(shot_dump, options=OPTIONS, replay=False)["board"]

    assert board == {
        "source": "range",
        "cause": "crossing",
        "dest_bin": 31,
        "tee_bin": 29,
        "dest_source": "tee",
        "locked_bin": None,
        "band": [26.0, 32.0],
        "region": [19, 34],
        "fire_frame": 8,
        "impact_ms": 17.25,
        "points_held": 3,
        "points": [{"frame": 6, "range_bin": 22.12}, {"frame": 7, "range_bin": 25.5}],
    }


@needs_compiler
def test_the_replay_gives_the_firmwares_targets_club_and_ball(shot_dump):
    view = sv.build_shot_view(shot_dump, options=OPTIONS)

    json.dumps(view, allow_nan=False)
    replay = view["replay"]
    assert replay["ok"], replay.get("error")
    first, last = view["timestamps_ms"][0], view["timestamps_ms"][-1]
    lo, hi = view["bin0"], view["bin0"] + len(view["mti_db"][0])
    assert replay["targets"] and replay["club_points"] and replay["ball_points"]
    for name in ("targets", "club_points", "ball_points", "ball_dropped"):
        for point in replay[name]:
            assert first <= point["t_ms"] <= last
            assert lo <= point["range_bin"] <= hi
    # The club comes in toward the tee and the ball leaves it.
    club = [point["range_bin"] for point in replay["club_points"]]
    ball = [point["range_bin"] for point in replay["ball_points"]]
    assert club[0] < TEE_BIN + 1 and ball[-1] > TEE_BIN
    assert ball == sorted(ball)
    # Every club point belongs to an acquisition of the track, in order.
    segments = [point["segment"] for point in replay["club_points"]]
    assert segments[0] >= 1 and segments == sorted(segments)
    assert replay["fired_frame"] is not None
    assert replay["fired_ms"] == view["timestamps_ms"][replay["fired_frame"]]
    assert replay["aim_bin"] == pytest.approx(TEE_BIN)
    assert set(replay["status"]) == {"club_track", "shot", "ball_track", "impact"}
    assert replay["status"]["club_track"].startswith("clubtrack ")


def test_a_replay_that_cannot_run_keeps_the_map(shot_dump, monkeypatch):
    def no_compiler(_raw, _config):
        raise RuntimeError("no C compiler found")

    monkeypatch.setattr(sv.fr, "replay_dump", no_compiler)

    view = sv.build_shot_view(shot_dump, options=OPTIONS)

    assert view["replay"] == {"ok": False, "error": "RuntimeError: no C compiler found"}
    assert view["mti_db"] and view["db_range"] is not None


def test_bytes_that_are_not_a_dump_raise():
    with pytest.raises(Exception):  # noqa: B017, PT011 - whatever parse_dump raises
        sv.build_shot_view(b"not a dump")


def test_the_replay_runs_with_the_kiosks_settings_under_the_fire_record(monkeypatch):
    kiosk = {
        "self_trigger": "triggerCfg 42 1 1",
        "tee_slant_range_m": 1.9,
        "array_depth_m": 0.027,
        "board_tilt_deg": 11.5,
        "tilt_deg": 10.0,
        "ball_snr": 2.5,
        "radar_height_m": 0.05,
        "capture_format": "wide",  # not a viewer option: ignored
    }
    assert dv.kiosk_config_options(kiosk) == {
        "tee_bin": 42,
        "snr": 1.0,
        "tee_range_m": 1.9,
        "array_depth_m": 0.027,
        "pitch_deg": 11.5,
        "radar_height_m": 0.05,
        "ball_snr": 2.5,
    }

    plain = sv.viewer_options({}, kiosk)
    assert (plain.tee_bin, plain.snr, plain.ball_snr, plain.dest_bin) == (42, 1.0, 2.5, None)

    # What the board ran wins over what the kiosk asked for.
    fired = {
        "fire_record": {
            "valid": True,
            "tee_bin": 40,
            "dest_bin": 44,
            "snr": 2.0,
            "dest_source": "ball",
            "locked_bin": 44,
            "lead_bins": 1,
        }
    }
    board = sv.viewer_options(fired, kiosk)
    assert (board.tee_bin, board.snr, board.dest_bin, board.follow_lead_bins) == (40, 2.0, 44, 1)
    assert board.tee_range_m == 1.9 and board.ball_snr == 2.5

    assert sv.viewer_options({}, None) == dv.ViewerOptions()


def _replayed(whys: list[str], points: list[tuple[int, float]]) -> SimpleNamespace:
    """A replay result with one frame per ``whys`` entry and club points at (frame, bin)."""
    return SimpleNamespace(
        frames=[SimpleNamespace(frame=index, track_why=why) for index, why in enumerate(whys)],
        points=[
            SimpleNamespace(frame=frame, timestamp_us=frame * 2000, range_bin=range_bin)
            for frame, range_bin in points
        ],
    )


def test_each_club_point_says_which_acquisition_of_the_track_it_belongs_to():
    # The club comes in (frames 0-2), the track is dropped, then acquired again
    # on something else at frame 5: two runs, not one line.
    whys = ["acquired", "associated", "associated", "coasted", "dropped", "acquired", "associated"]
    result = _replayed(whys, [(0, 29.3), (1, 31.1), (2, 33.4), (5, 52.9), (6, 54.4)])

    points = sv._club_points(result)

    assert [point["segment"] for point in points] == [1, 1, 1, 2, 2]
    assert [point["frame"] for point in points] == [0, 1, 2, 5, 6]
    assert points[3] == {"t_ms": 10.0, "range_bin": 52.9, "frame": 5, "segment": 2}


def test_the_replays_club_track_is_checked_against_the_boards_own_points():
    board = {
        "points": [
            {"frame": 2, "range_bin": 31.1},
            {"frame": 3, "range_bin": 33.43},
            {"frame": 4, "range_bin": 34.63},
        ]
    }

    def replay(points: list[tuple[int, float]]) -> dict:
        return {"ok": True, "club_points": [{"frame": f, "range_bin": b} for f, b in points]}

    # The replay took the same bins on the same frames.
    same = sv._club_agreement(board, replay([(1, 29.9), (2, 31.1), (3, 33.43), (4, 34.63)]))
    assert same == {"board_points": 3, "matched": 3, "frame_shift": 0}

    # The same bins one frame earlier: the board's frame stamp ran one ahead.
    earlier = sv._club_agreement(board, replay([(1, 31.1), (2, 33.43), (3, 34.63)]))
    assert earlier == {"board_points": 3, "matched": 3, "frame_shift": -1}

    # A replay that tracked something else, and one that agrees only in part.
    other = sv._club_agreement(board, replay([(2, 40.0), (3, 41.5)]))
    assert other == {"board_points": 3, "matched": 0, "frame_shift": 0}
    part = sv._club_agreement(board, replay([(2, 31.1), (3, 36.0)]))
    assert part == {"board_points": 3, "matched": 1, "frame_shift": 0}

    # Nothing to compare: no record, no points in it, no replay.
    assert sv._club_agreement(None, replay([(2, 31.1)])) is None
    assert sv._club_agreement({"points": []}, replay([(2, 31.1)])) is None
    assert sv._club_agreement(board, {"ok": False, "error": "no C compiler"}) is None


def test_without_a_fire_record_the_view_has_no_agreement(shot_dump):
    view = sv.build_shot_view(shot_dump, options=OPTIONS, replay=False)

    assert view["club_agreement"] is None
