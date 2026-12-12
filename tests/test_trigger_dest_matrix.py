"""scripts/analysis/trigger_dest_matrix.py: the candidate trigger bins and their scoring."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from openflight.iwr6843 import firmware_replay as fr

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "analysis" / "trigger_dest_matrix.py"


@pytest.fixture(scope="module")
def tdm():
    spec = importlib.util.spec_from_file_location("trigger_dest_matrix", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _item(tdm, **kwargs):
    defaults = dict(
        corpus="c",
        path=Path("a.l3dump"),
        kind=tdm.SHOT,
        ball_bin=43,
        ball_source="test",
        kiosk_bin=43,
        base=fr.ReplayConfig(tee_bin=1, snr=7.0, dest_bin=50),
    )
    defaults.update(kwargs)
    return tdm.Item(**defaults)


def _outcome(tdm, setting="kiosk", kind="shot", fired=7, rule="crossing", **kwargs):
    defaults = dict(
        corpus="c",
        name="a.l3dump",
        kind=kind,
        setting=setting,
        tee_bin=41,
        ball_bin=43,
        ball_source="test",
        fired_frame=fired,
        rule=rule if fired is not None else "none",
        fire_minus_refined_ms=None,
        fire_minus_launch_ms=None,
    )
    defaults.update(kwargs)
    return tdm.Outcome(**defaults)


def test_the_kiosk_bin_for_a_correct_tape_is_the_tape_bin_plus_two(tdm):
    # Ball 43, range offset 2: tape bin 41; lead 2 back, 0.2 m (4 bins) out.
    assert tdm._kiosk_from_ball(43, 2) == 43


def test_each_setting_aims_relative_to_the_ball_and_drops_any_locked_destination(tdm):
    item = _item(tdm, kiosk_bin=40)
    bins = {s.name: s.config(item).tee_bin for s in tdm.SETTINGS}
    # No tape on record: the 1A+2A column has nothing to aim at.
    assert bins == {"kiosk": 40, "ball-2": 41, "ball-1": 42, "ball+0": 43, "1A+2A": None}
    aimed = [s for s in tdm.SETTINGS if s.tee_bin(item) is not None]
    assert all(s.config(item).dest_bin is None for s in aimed)
    assert all(s.config(item).snr == 7.0 for s in aimed)
    with_tape = _item(tdm, tape_bias_bin=40)
    assert {s.name: s.tee_bin(with_tape) for s in tdm.SETTINGS}["1A+2A"] == 40


def test_the_snr_settings_sweep_the_threshold_at_the_kiosk_bin(tdm):
    """Part B step 6: SNR 1-7 at the kiosk's bin, with and without club confidence 0.4."""
    item = _item(tdm, kiosk_bin=40)
    configs = {s.name: s.config(item) for s in tdm.SNR_SETTINGS}
    assert list(configs) == [
        "snr1", "snr2", "snr3", "snr5", "snr7",
        "snr1 conf0.4", "snr2 conf0.4", "snr3 conf0.4", "snr5 conf0.4", "snr7 conf0.4",
    ]  # fmt: skip
    assert {c.tee_bin for c in configs.values()} == {40}
    assert configs["snr3"].snr == 3.0 and "club.minConfidence" not in configs["snr3"].overrides
    assert configs["snr3 conf0.4"].overrides["club.minConfidence"] == 0.4
    assert tdm.SETTING_SETS == {"aim": tdm.SETTINGS, "snr": tdm.SNR_SETTINGS}


def test_the_tape_bias_bin_adds_the_depth_and_the_boards_range_bias(tdm):
    # Max at 1.8 m: 1.8 + 0.016 + 0.066 = 1.882 m = bin 40.15; the kiosk sends 41.
    assert tdm.tape_bias_bin(1.8, 0.016, 0.066) == 40
    # The studio: 1.57 + 0.027 + 0.066 = 1.663 m = bin 35.48; the kiosk watched 36.
    assert tdm.tape_bias_bin(1.57, 0.027, 0.066) == 35


def test_the_common_reference_is_the_median_refined_impact_of_the_settings_that_fired(tdm):
    outcomes = [
        _outcome(tdm, "a", fire_us=14000, refined_impact_us=17000.0),
        _outcome(tdm, "b", fire_us=12000, refined_impact_us=15000.0),
        _outcome(tdm, "c", fire_us=16000, refined_impact_us=16000.0),
        _outcome(tdm, "d", fired=None),
    ]
    judged = tdm.with_common_reference(outcomes)
    assert [o.fire_minus_common_ms for o in judged] == [-2.0, -4.0, 0.0, None]


def test_without_any_refined_impact_nothing_is_timed(tdm):
    outcomes = [_outcome(tdm, "a", fire_us=14000), _outcome(tdm, "b", fired=None)]
    assert tdm.with_common_reference(outcomes) == outcomes


def test_the_summary_counts_shots_timing_rules_and_non_shots(tdm):
    outcomes = [
        _outcome(tdm, "kiosk", fire_minus_common_ms=-1.0),
        _outcome(tdm, "kiosk", name="b", fire_minus_common_ms=-5.0, rule="end"),
        _outcome(tdm, "kiosk", name="c", fired=None),
        _outcome(tdm, "kiosk", name="d", kind=tdm.NONSHOT, fired=3),
        _outcome(tdm, "kiosk", name="e", kind=tdm.NONSHOT, fired=None),
        _outcome(tdm, "kiosk", name="f", kind=tdm.EARLY_SHOT, fired=None),
    ]
    table = tdm.summarise(outcomes)
    assert "| Shots fired (of 3) | 2 |" in table
    assert "| vs common refined impact: within +/-2 ms | 1 |" in table
    assert "| vs common refined impact: early | 1 |" in table
    assert "| vs common refined impact: late | 0 |" in table
    assert "| vs common refined impact: median ms | -3.0 |" in table
    assert "| Rule (crossing/end/leave) | 1/1/0 |" in table
    assert "| Non-shots that fire (of 2) | 1 |" in table
    assert "| Fired early live, fires again (of 1) | 0 |" in table
    assert "vs labelled launch" not in table  # no labelled launch in this corpus


def test_fires_without_an_ops_shot_are_counted_apart(tdm):
    outcomes = [
        _outcome(tdm, "kiosk"),
        _outcome(tdm, "kiosk", name="b", kind=tdm.NO_OPS_SHOT, fired=4),
        _outcome(tdm, "kiosk", name="c", kind=tdm.NO_OPS_SHOT, fired=None),
    ]
    table = tdm.summarise(outcomes)
    assert "| Shots fired (of 1) | 1 |" in table
    assert "| No-OPS-shot fires that fire again (of 2) | 1 |" in table


def test_a_session_argument_names_a_folder_and_optionally_its_tape(tdm):
    assert tdm.parse_session_arg("max=/data/max") == ("max", Path("/data/max"), None)
    assert tdm.parse_session_arg("m=/data/m170@1.70") == ("m", Path("/data/m170"), 1.70)
    for bad in ("nofolder", "=/data", "name="):
        with pytest.raises(ValueError):
            tdm.parse_session_arg(bad)


def test_a_dump_is_a_shot_only_when_the_session_log_tied_it_to_one(tdm, tmp_path):
    entries = [
        {"type": "session_start"},
        {"type": "iwr6843_capture", "capture_path": "/home/x/iwr6843_a_001.l3dump"},
        {"type": "trigger_event", "capture_path": "/home/x/iwr6843_b_002.l3dump"},
        {"type": "iwr6843_capture", "capture_path": None},
    ]
    (tmp_path / "session_1.jsonl").write_text(
        "\n".join(json.dumps(e) for e in entries) + "\nnot json\n", encoding="utf-8"
    )
    assert tdm._captured_dumps(tmp_path) == {"iwr6843_a_001.l3dump"}
