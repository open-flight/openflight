"""Where the kiosk aims the self-trigger, and how it reports it (#386).

openflight.iwr6843.trigger_aim: the tape bin with the board's range bias and
the measured range correction (0 when not measured), with no lead or default
offset; the legacy aim kept for replays; the per-shot aim record; the warning when the locked ball sits
more than a bin off the tape bin.
"""

from __future__ import annotations

import json
import logging

import pytest

from openflight import capture_manifest as cm
from openflight.iwr6843 import calibration as cal
from openflight.iwr6843 import trigger_aim as ta
from openflight.iwr6843.monitor import (
    DEFAULT_IWR6843_CONFIG,
    self_trigger_bin,
    self_trigger_from_flags,
    self_trigger_pre_trigger_warning,
)
from openflight.iwr6843.setup_poll import SetupPoller, setup_payload
from openflight.iwr6843.tee_scan import parse_ball_status

BIN = 6.0 / 128  # 0.046875 m

# --- the tape bin and the correction ---------------------------------------------------


@pytest.mark.parametrize(
    ("antenna_m", "bias", "correction", "expected"),
    [
        (1.816, 0.0, 0.0, 39),  # 38.74: tape + depth only
        (1.816, 0.066, 0.0, 40),  # 40.15: a measured 0 adds only the board's bias
        (1.816, 0.066, None, 41),  # 40.79: unmeasured adds the typical 0.03 m
        (1.816, 0.066, 0.03, 41),  # 40.79: the leftover Mathijs's and Max's rigs show
        (1.597, 0.066, 0.03, 36),  # 1.57 m studio tape + 27 mm depth: 36.12
        (1.816, 0.066, -0.10, 38),  # 38.02: a correction can be negative
    ],
)
def test_the_tape_bin_adds_the_bias_and_the_correction(antenna_m, bias, correction, expected):
    assert ta.tape_bin(antenna_m, bias, correction) == expected


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 0.31, -0.31, 30.0])
def test_an_implausible_correction_is_refused(value):
    with pytest.raises(ValueError, match="range correction"):
        ta.check_range_correction_m(value)


@pytest.mark.parametrize("value", [0.0, 0.03, -0.3, 0.3])
def test_a_plausible_correction_is_kept(value):
    assert ta.check_range_correction_m(value) == value


@pytest.mark.parametrize("value", [-1, 9, 100])
def test_a_follow_lead_outside_0_to_8_is_refused(value):
    with pytest.raises(ValueError, match="0..8"):
        ta.check_follow_lead_bins(value)


# --- resolving the correction and the bias -------------------------------------------


def _cal(tmp_path, **values):
    path = tmp_path / "cal.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    return path


def test_the_flag_wins_then_the_calibration_then_unmeasured(tmp_path):
    path = _cal(tmp_path, range_correction_m=0.03, range_bias_const_m=0.066)
    assert cal.resolve_range_correction_m(0.05, path) == (0.05, "flag")
    assert cal.resolve_range_correction_m(None, path) == (0.03, "calibration")
    assert cal.resolve_range_correction_m(None, _cal(tmp_path)) == (None, "unmeasured")
    assert cal.resolve_range_correction_m(None, tmp_path / "missing.json") == (None, "unmeasured")
    # A measured 0 is a measurement, not "unmeasured".
    assert cal.resolve_range_correction_m(None, _cal(tmp_path, range_correction_m=0.0)) == (
        0.0,
        "calibration",
    )


def test_a_correction_in_cm_is_refused_from_either_source(tmp_path):
    with pytest.raises(ValueError):
        cal.resolve_range_correction_m(3.0, _cal(tmp_path))
    with pytest.raises(ValueError):
        cal.resolve_range_correction_m(None, _cal(tmp_path, range_correction_m=3.0))


def test_the_range_bias_comes_from_the_calibration_or_is_0(tmp_path):
    assert cal.calibration_range_bias_m(_cal(tmp_path, range_bias_const_m=0.066)) == 0.066
    assert cal.calibration_range_bias_m(_cal(tmp_path)) == 0.0
    assert cal.calibration_range_bias_m(tmp_path / "missing.json") == 0.0


def test_the_reference_calibration_holds_the_bias_and_no_correction():
    assert cal.calibration_range_bias_m(cal.DEFAULT_CAL_PATH) == pytest.approx(0.066, abs=1e-3)
    assert cal.resolve_range_correction_m(None, cal.DEFAULT_CAL_PATH) == (None, "unmeasured")


# --- the aim self_trigger_from_flags chooses -----------------------------------------


def _flags(**overrides):
    values = {
        "enabled": True,
        "tee_from_front_m": 1.8,
        "config_path": DEFAULT_IWR6843_CONFIG,
        "array_depth_m": 0.016,
        "range_bias_m": 0.066,
        "flag": "--x-self-trigger",
    }
    values.update(overrides)
    return self_trigger_from_flags(**values)


def test_unmeasured_aims_at_the_tape_bin_with_the_bias_and_records_why(caplog):
    with caplog.at_level(logging.INFO, logger="openflight.iwr6843.monitor"):
        config = _flags()
    # (1.8 + 0.016 + 0.066 + 0.03) / bin = 40.79: no lead, no default offset.
    expected = self_trigger_bin(
        1.8, DEFAULT_IWR6843_CONFIG, array_depth_m=0.016, range_bias_m=0.066
    )
    assert config.tee_bin == expected == 41
    aim = config.aim
    assert (aim.source, aim.trigger_bin, aim.tape_bin) == (ta.AIM_UNMEASURED, 41, 41)
    assert (aim.offset_m, aim.range_correction_m) == (0.0, None)
    logged = [r.getMessage() for r in caplog.records if "No range correction" in r.getMessage()]
    assert len(logged) == 1 and "tee_range_offset.py" in logged[0]
    assert "0.03 m correction" in logged[0]


def test_the_unmeasured_aim_lands_where_the_old_lead_and_offset_did():
    """2 short then 0.2 m out netted about +2 bins: the typical correction gives
    the same bin on almost every tape, and never one closer to the radar."""
    bin_m = ta.bin_width_m()
    same = 0
    for i in range(201):
        tape = 1.4 + i * 0.005
        new = ta.tape_bin(tape + 0.027, 0.066, None)
        old = ta.legacy_trigger_bin(int(round((tape + 0.027) / bin_m)))
        assert new - old in (0, 1), tape
        same += new == old
    assert same >= 0.9 * 201


def test_the_aim_has_no_lead_field():
    """The 2-bin lead and the 0.2 m default offset are gone from the kiosk's aim."""
    assert "lead_bins" not in ta.TriggerAim.__dataclass_fields__
    assert "lead_bins" not in ta.shot_aim(_flags().aim, None)


def test_an_offset_moves_an_unmeasured_aim_too():
    assert _flags(offset_m=0.1).tee_bin == 43  # +2 bins
    assert _flags(offset_m=0.1).aim.offset_m == 0.1


def test_the_legacy_bin_is_two_short_then_four_out_for_replays():
    """What the kiosk sent before the tape-bin aim: kept only to replay old sessions."""
    assert ta.legacy_trigger_bin(39) == 41


def test_a_measured_correction_aims_at_the_tape_bin_with_no_lead_or_offset(caplog):
    with caplog.at_level(logging.INFO, logger="openflight.iwr6843.monitor"):
        config = _flags(range_correction_m=0.03)
    assert config.tee_bin == 41  # (1.8 + 0.016 + 0.066 + 0.03) / bin = 40.79
    assert (config.aim.source, config.aim.offset_m) == (ta.AIM_MEASURED, 0.0)
    assert config.aim.tape_bin == config.tee_bin
    assert not [r for r in caplog.records if "No range correction" in r.getMessage()]


def test_an_offset_still_moves_a_measured_aim():
    assert _flags(range_correction_m=0.03, offset_m=0.1).tee_bin == 43  # +2 bins
    assert _flags(range_correction_m=0.03, offset_m=-0.05).tee_bin == 40


def test_a_measured_aim_outside_the_window_is_refused():
    with pytest.raises(ValueError, match="self-trigger bin"):
        _flags(range_correction_m=0.03, offset_m=1.0, tee_from_front_m=3.5)


def test_an_explicit_bin_records_the_bin_flag_and_ignores_the_correction():
    config = _flags(bin_index=38, range_correction_m=0.03)
    assert config.tee_bin == 38
    assert (config.aim.source, config.aim.offset_m) == (ta.AIM_BIN_FLAG, 0.0)
    assert config.aim.tape_bin == 41  # still reported, for the mismatch warning


def test_the_follow_lead_is_recorded_with_the_aim():
    assert _flags(follow_lead_bins=2).aim.follow_lead_bins == 2


def test_the_aim_does_not_change_the_configs_equality():
    assert _flags() == _flags(follow_lead_bins=3)


def test_without_a_range_bias_the_aim_is_tape_plus_depth():
    """Callers that pass no bias (calibrate.py, the firmware checks): 38.74 -> 39."""
    config = self_trigger_from_flags(
        enabled=True, tee_from_front_m=1.8, config_path=DEFAULT_IWR6843_CONFIG, array_depth_m=0.016
    )
    assert config.tee_bin == 39 and config.aim.range_bias_m == 0.0


# --- the mismatch warning -------------------------------------------------------------


def _aim(**overrides) -> ta.TriggerAim:
    values = {
        "source": ta.AIM_UNMEASURED,
        "trigger_bin": 40,
        "tape_bin": 40,
        "offset_m": 0.0,
        "range_bias_m": 0.066,
        "range_correction_m": None,
    }
    values.update(overrides)
    return ta.TriggerAim(**values)


@pytest.mark.parametrize(
    ("locked", "delta", "warns"),
    [
        (None, None, False),
        (40, 0, False),
        (41, 1, False),
        (39, -1, False),
        (42, 2, True),
        (37, -3, True),
    ],
)
def test_the_kiosk_warns_past_one_bin(locked, delta, warns):
    aim = _aim()
    assert aim.mismatch_bins(locked) == delta
    warning = aim.mismatch_warning(locked)
    assert (warning is not None) is warns
    if warns:
        assert f"bin {locked}" in warning and "tape's bin 40" in warning
        assert f"{delta:+d} bins" in warning


# --- the per-shot record --------------------------------------------------------------

V12 = {"valid": True, "dest_bin": 41, "dest_source": "ball", "locked_bin": 43, "lead_bins": 2}
V11 = {"valid": True, "dest_bin": 41, "dest_source": None, "locked_bin": None, "lead_bins": None}


def test_a_shot_records_the_aim_and_what_the_board_says_it_aimed_at():
    record = ta.shot_aim(_aim(follow_lead_bins=2), V12, locked_bin=40)
    assert record == {
        "dest_source": "ball",
        "dest_bin": 41,
        "locked_bin": 43,  # the board's own lock wins over the setup poll's
        "tape_bin": 40,
        "trigger_bin": 40,
        "follow_lead_bins": 2,
        "offset_m": 0.0,
        "range_bias_m": 0.066,
        "range_correction_m": None,
        "aim": ta.AIM_UNMEASURED,
        "mismatch_bins": 3,
    }


def test_before_1_0_6_the_setup_polls_lock_and_the_configured_lead_stand_in():
    record = ta.shot_aim(_aim(follow_lead_bins=1), V11, locked_bin=40)
    assert record["dest_source"] is None and record["dest_bin"] == 41
    assert (record["locked_bin"], record["follow_lead_bins"], record["mismatch_bins"]) == (
        40,
        1,
        0,
    )


def test_without_a_fire_record_or_a_lock_the_startup_aim_is_kept():
    record = ta.shot_aim(_aim(), None)
    assert record["locked_bin"] is None and record["mismatch_bins"] is None
    assert record["trigger_bin"] == 40
    assert ta.shot_aim(_aim(), {"valid": False, "locked_bin": 50})["locked_bin"] is None


def test_no_aim_no_record():
    assert ta.shot_aim(None, V12) is None


# --- the setup banner and its log -------------------------------------------------------

LOCKED = (
    "ball state=locked follow=1 bin={bin} ratio=8.65 confidence=0.93 delta=7650000 "
    "background=1000000 age=120 locks=3 releases=2 reason=none window=20+53\nDone\n"
)


def test_the_banner_carries_the_tape_bin_and_the_mismatch():
    payload = setup_payload(parse_ball_status(LOCKED.format(bin=43)), aim=_aim())
    assert (payload["tape_bin"], payload["aim_offset_bins"]) == (40, 3)
    assert "bin 43" in payload["aim_warning"]
    close = setup_payload(parse_ball_status(LOCKED.format(bin=41)), aim=_aim())
    assert (close["aim_offset_bins"], close["aim_warning"]) == (1, None)


def test_the_banner_without_an_aim_or_a_lock_has_no_mismatch():
    plain = setup_payload(parse_ball_status(LOCKED.format(bin=43)))
    assert (plain["tape_bin"], plain["aim_offset_bins"], plain["aim_warning"]) == (None, None, None)
    waiting = setup_payload(
        parse_ball_status(LOCKED.format(bin=43).replace("state=locked", "state=waiting")),
        aim=_aim(),
    )
    assert (waiting["tape_bin"], waiting["aim_offset_bins"]) == (40, None)


class _Radar:
    def __init__(self, bins):
        self.bins = list(bins)

    def ball_status(self):
        return LOCKED.format(bin=self.bins.pop(0))


def test_the_poll_warns_once_per_lock_and_keeps_the_last_locked_bin(caplog):
    poller = SetupPoller(lambda *_: True, lambda _payload: None, aim=_aim())
    radar = _Radar([43, 43, 43, 44, 41])
    with caplog.at_level(logging.WARNING, logger="openflight.iwr6843.setup_poll"):
        for _ in range(5):
            poller.poll(radar)
    warnings = [r.getMessage() for r in caplog.records if "locked the ball" in r.getMessage()]
    assert len(warnings) == 2  # bin 43 once, bin 44 once, bin 41 is within a bin
    assert poller.locked_bin == 41


# --- the manifest ----------------------------------------------------------------------


def test_the_manifest_lists_an_unmeasured_correction(tmp_path):
    (tmp_path / "cal.json").write_text("{}", encoding="utf-8")
    (tmp_path / "iwr.cfg").write_text("sensorStart\n", encoding="utf-8")
    base = {
        "array_depth_source": "calibration",
        "radar_height_m": 0.05,
        "tilt_source": "command_line",
        "config": str(tmp_path / "iwr.cfg"),
        "calibration": str(tmp_path / "cal.json"),
    }

    def manifest(aim):
        return cm.build_capture_manifest(
            session_id="s",
            session_log=tmp_path / "session_s.jsonl",
            app_version="0",
            git_commit="0",
            argv=[],
            iwr6843=dict(base, trigger_aim=aim),
            ops={},
        )

    unmeasured = manifest(_aim().as_dict())
    assert unmeasured["not_measured"] == ["range_correction_m"]
    assert unmeasured["iwr6843"]["trigger_aim"]["tape_bin"] == 40
    assert manifest(_aim(range_correction_m=0.03).as_dict())["not_measured"] == []
    assert manifest(None)["not_measured"] == []  # no self-trigger, nothing to aim


# --- step 9: the OPS pre-trigger under the self-trigger --------------------------------


@pytest.mark.parametrize("segments", [16, 20, 32])
def test_the_default_pre_trigger_or_more_does_not_warn(segments):
    assert self_trigger_pre_trigger_warning(segments) is None


@pytest.mark.parametrize(("segments", "held", "margin"), [(15, 64, 14), (12, 51, 1), (10, 43, -7)])
def test_a_shorter_pre_trigger_warns_with_what_it_holds(segments, held, margin):
    warning = self_trigger_pre_trigger_warning(segments)
    assert f"--sound-pre-trigger {segments} " in warning
    assert f"keeps {held} ms before S!, {margin:+d} ms" in warning
    assert "#388" in warning and "Keep 16 (68 ms)" in warning


def test_the_kiosk_warns_at_startup_only_with_the_self_trigger(caplog):
    from types import SimpleNamespace

    from openflight import server

    short = SimpleNamespace(sound_pre_trigger=10, iwr6843_self_trigger=True)
    with caplog.at_level(logging.WARNING, logger="openflight.server"):
        assert server._warn_short_self_trigger_pre_trigger(short, object()) is not None
    assert any("--sound-pre-trigger 10" in r.getMessage() for r in caplog.records)
    assert server._warn_short_self_trigger_pre_trigger(short, None) is None  # no self-trigger
    default = SimpleNamespace(sound_pre_trigger=None, iwr6843_self_trigger=True)
    assert server._warn_short_self_trigger_pre_trigger(default, object()) is None


def test_a_replay_from_a_labelled_launch_aims_two_bins_short_of_it():
    """The setting the labelled replays were tuned at (#398)."""
    assert ta.replay_trigger_bin(42) == 40


def test_the_radar_sees_the_ball_depth_bias_and_correction_past_the_tape():
    assert ta.radar_minus_tape_m(0.027, 0.066, None) == pytest.approx(0.123)
    assert ta.radar_minus_tape_m(0.016, 0.066, 0.05) == pytest.approx(0.132)
    assert ta.TYPICAL_RADAR_MINUS_TAPE_M == pytest.approx(0.123)


def test_tape_bin_and_the_setup_bands_share_one_offset():
    """The aim and the banner put the same tape at the same range."""
    depth, bias = 0.016, 0.066
    expected_range = 1.8 + ta.radar_minus_tape_m(depth, bias, None)
    assert ta.tape_bin(1.8 + depth, bias, None) == round(expected_range / ta.bin_width_m())


def _calibration(tmp_path, **values):
    path = tmp_path / "cal.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    return str(path)


def test_the_banner_offset_comes_from_the_aim_when_the_self_trigger_aims(tmp_path):
    from openflight import server  # pylint: disable=import-outside-toplevel

    path = _calibration(tmp_path, range_correction_m=0.25)
    aim = _aim(range_bias_m=0.07, range_correction_m=0.02)
    offset = server._setup_radar_minus_tape_m(aim, 0.016, 0.0, path)  # pylint: disable=protected-access
    assert offset == pytest.approx(0.016 + 0.07 + 0.02)


def test_the_banner_offset_comes_from_the_calibration_without_the_self_trigger(tmp_path):
    from openflight import server  # pylint: disable=import-outside-toplevel

    path = _calibration(tmp_path, range_correction_m=0.05)
    offset = server._setup_radar_minus_tape_m(None, None, 0.066, path)  # pylint: disable=protected-access
    assert offset == pytest.approx(cal.ARRAY_DEPTH_M + 0.066 + 0.05)


def test_a_rejected_correction_counts_as_unmeasured_for_the_banner(tmp_path, caplog):
    from openflight import server  # pylint: disable=import-outside-toplevel

    path = _calibration(tmp_path, range_correction_m=5.0)  # cm typed as metres
    with caplog.at_level(logging.WARNING):
        offset = server._setup_radar_minus_tape_m(None, 0.016, 0.066, path)  # pylint: disable=protected-access
    assert offset == pytest.approx(0.016 + 0.066 + ta.UNMEASURED_RANGE_CORRECTION_M)
    assert "ignoring the range correction" in caplog.text
