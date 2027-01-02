"""scripts/iwr6843/calibrate.py: the calibration session's command line."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from openflight.iwr6843.calibration import ARRAY_DEPTH_M
from openflight.launch_monitor import Shot

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "iwr6843" / "calibrate.py"
spec = importlib.util.spec_from_file_location("iwr6843_calibrate", SCRIPT)
calibrate = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = calibrate
spec.loader.exec_module(calibrate)


def _args(*extra: str):
    return calibrate._build_parser().parse_args(  # pylint: disable=protected-access
        ["--tee-m", "1.9", *extra]
    )


def test_tee_and_net_are_tapes_from_the_enclosure_front_as_on_the_kiosk():
    tee, net = calibrate._ranges_from_tape(_args("--net-m", "4.6"))  # pylint: disable=protected-access
    assert tee == pytest.approx(1.9 + ARRAY_DEPTH_M)
    assert net == pytest.approx(4.6 + ARRAY_DEPTH_M)


def test_the_tapes_take_another_fronts_array_depth():
    """The enclosure repo's v1 radar front: the array about 16 mm behind the face."""
    tee, net = calibrate._ranges_from_tape(  # pylint: disable=protected-access
        _args("--net-m", "4.6"), 0.016
    )
    assert tee == pytest.approx(1.9 + 0.016)
    assert net == pytest.approx(4.6 + 0.016)


def test_without_a_net_there_is_no_net_range():
    _, net = calibrate._ranges_from_tape(_args())  # pylint: disable=protected-access
    assert net is None


def test_the_sound_trigger_is_the_default():
    args = _args()
    assert calibrate._self_trigger_config(args) is None  # pylint: disable=protected-access
    assert calibrate._pre_trigger_segments(args) == calibrate.SOUND_PRE_TRIGGER_SEGMENTS  # pylint: disable=protected-access


@pytest.mark.parametrize(
    "flag",
    [
        ("--self-trigger-bin", "34"),
        ("--self-trigger-offset-m", "0.3"),
        ("--self-trigger-snr", "1.5"),
    ],
)
def test_tuning_flags_need_the_self_trigger(flag):
    with pytest.raises(ValueError, match="requires --self-trigger"):
        calibrate._self_trigger_config(_args(*flag))  # pylint: disable=protected-access


@pytest.mark.parametrize(
    "extra",
    [
        (),
        ("--self-trigger-offset-m", "0.3"),
        ("--self-trigger-snr", "1.5"),
        ("--self-trigger-bin", "34"),
    ],
)
def test_the_self_trigger_is_the_kiosks_for_the_same_flags(extra):
    """Same tee tape, cfg and tuning as the kiosk: the same triggerCfg line."""
    from openflight import server as server_module  # pylint: disable=import-outside-toplevel

    cfg = "config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg"
    ours = calibrate._self_trigger_config(  # pylint: disable=protected-access
        _args("--cfg", cfg, "--self-trigger", *extra)
    )
    kiosk_flags = {
        "--self-trigger-bin": ("iwr6843_self_trigger_bin", int),
        "--self-trigger-offset-m": ("iwr6843_self_trigger_offset_m", float),
        "--self-trigger-snr": ("iwr6843_self_trigger_snr", float),
    }
    kiosk_args = argparse.Namespace(
        iwr6843_self_trigger=True,
        iwr6843_self_trigger_bin=None,
        iwr6843_self_trigger_snr=None,
        iwr6843_self_trigger_offset_m=None,
        iwr6843_tee_m=1.9,
        iwr6843_config=cfg,
        sound_pre_trigger=None,
    )
    if extra:
        name, kind = kiosk_flags[extra[0]]
        setattr(kiosk_args, name, kind(extra[1]))
    kiosk = server_module._self_trigger_config(kiosk_args)  # pylint: disable=protected-access

    assert ours is not None and kiosk is not None
    assert ours.command == kiosk.command
    assert server_module._ops_pre_trigger_segments(kiosk_args) == (  # pylint: disable=protected-access
        calibrate._pre_trigger_segments(_args("--self-trigger"))  # pylint: disable=protected-access
    )


@pytest.mark.parametrize("self_trigger", [False, True])
def test_the_ops_pre_trigger_is_the_kiosks_for_either_trigger(self_trigger):
    """The sound session used 12 segments while the kiosk used 16: a calibration
    captured the OPS buffer differently from the shots it calibrated."""
    from openflight import server as server_module  # pylint: disable=import-outside-toplevel

    kiosk_args = argparse.Namespace(iwr6843_self_trigger=self_trigger, sound_pre_trigger=None)
    ours = _args("--self-trigger") if self_trigger else _args()
    assert calibrate._pre_trigger_segments(ours) == (  # pylint: disable=protected-access
        server_module._ops_pre_trigger_segments(kiosk_args)  # pylint: disable=protected-access
    )


def test_an_explicit_pre_trigger_wins():
    args = _args("--self-trigger", "--sound-pre-trigger", "8")
    assert calibrate._pre_trigger_segments(args) == 8  # pylint: disable=protected-access


def test_the_bin_and_its_offset_are_exclusive():
    with pytest.raises(ValueError, match="cannot be combined"):
        calibrate._self_trigger_config(  # pylint: disable=protected-access
            _args("--self-trigger", "--self-trigger-bin", "34", "--self-trigger-offset-m", "0.3")
        )


def test_the_session_runs_under_the_radio_rules_of_the_pis_country():
    # conftest.py sets the test host's Wi-Fi country to Germany.
    setup, entry = calibrate._radio(_args())  # pylint: disable=protected-access
    assert (setup.profile, setup.backoff_db) == ("wide", 3)
    assert (entry["country"], entry["source"], entry["tx_backoff_db"]) == ("DE", "wifi", 3)

    setup, entry = calibrate._radio(_args("--country", "se", "--tx-backoff-db", "6"))  # pylint: disable=protected-access
    assert (entry["country"], entry["source"], setup.backoff_db) == ("SE", "flag", 6)


def test_the_session_does_not_start_where_the_kiosk_leaves_the_radar_off(monkeypatch):
    with pytest.raises(ValueError, match="stays off"):
        calibrate._radio(_args("--country", "JP"))  # pylint: disable=protected-access

    monkeypatch.setattr("openflight.iwr6843.radio_regions.wifi_country", lambda: None)
    with pytest.raises(ValueError, match="no country"):
        calibrate._radio(_args())  # pylint: disable=protected-access


def test_the_self_trigger_refuses_a_tee_among_the_golfer():
    with pytest.raises(ValueError, match="at least 1.4"):
        calibrate._self_trigger_config(  # pylint: disable=protected-access
            calibrate._build_parser().parse_args(  # pylint: disable=protected-access
                ["--tee-m", "1.2", "--self-trigger"]
            )
        )


class _Recorder:
    """The order the session starts its two monitors in, and what S! reaches."""

    def __init__(self):
        self.events: list[str] = []
        self.iwr_kwargs: dict = {}
        self.ops_kwargs: dict = {}


def _fake_monitors(monkeypatch, recorder: _Recorder):
    class FakeIWRMonitor:
        def __init__(self, **kwargs):
            recorder.iwr_kwargs = kwargs
            self.observers = []

        def start(self, *, armed=True):
            recorder.events.append(f"iwr start armed={armed}")

        def add_trigger_observer(self, observer):
            self.observers.append(observer)
            recorder.events.append("iwr observer")

        def arm(self):
            recorder.events.append("iwr arm")
            # The board's Triggered notice reaches the observers: S! to the OPS.
            for observer in self.observers:
                observer(0.0)

    class FakeRuntime:
        def __init__(self, **kwargs):
            del kwargs

        def process_shot(self, **kwargs):
            del kwargs
            return SimpleNamespace(capture=None, measurement=None)

        def stop(self):
            recorder.events.append("runtime stop")

    class FakeOpsRadar:
        def request_capture(self):
            recorder.events.append("ops S!")

    class FakeOpsMonitor:
        def __init__(self, **kwargs):
            recorder.ops_kwargs = kwargs
            self.radar = FakeOpsRadar()

        def connect(self):
            recorder.events.append("ops connect")

        def set_club(self, club):
            del club

        def start(self, *, shot_callback):
            recorder.events.append("ops start")
            self.shot_callback = shot_callback

        def disconnect(self):
            recorder.events.append("ops disconnect")

    created = {}

    def make_ops(**kwargs):
        created["ops"] = FakeOpsMonitor(**kwargs)
        return created["ops"]

    # done.wait(): one shot from the OPS ends the one-shot session.
    original_event = calibrate.threading.Event

    class OneShotEvent(original_event):
        def wait(self, timeout=None):
            created["ops"].shot_callback(
                Shot(ball_speed_mph=120.0, timestamp=datetime.now(), impact_timestamp=1.0)
            )
            return super().wait(timeout)

    monkeypatch.setattr(calibrate, "IWR6843CaptureMonitor", FakeIWRMonitor)
    monkeypatch.setattr(calibrate, "IWR6843Runtime", FakeRuntime)
    monkeypatch.setattr(calibrate, "RollingBufferMonitor", make_ops)
    monkeypatch.setattr(calibrate.threading, "Event", OneShotEvent)
    monkeypatch.setattr(calibrate.signal, "signal", lambda *_args: None)


def _run(monkeypatch, tmp_path, *extra):
    recorder = _Recorder()
    _fake_monitors(monkeypatch, recorder)
    argv = [
        "calibrate.py",
        "--shots",
        "1",
        "--tee-m",
        "1.9",
        "--outdir",
        str(tmp_path),
        "--no-tilt-sweep",
        *extra,
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert calibrate.main() == 0
    return recorder


def test_a_self_trigger_session_arms_the_board_only_once_the_ops_takes_s(monkeypatch, tmp_path):
    recorder = _run(monkeypatch, tmp_path, "--self-trigger", "--ops-baud", "230400")

    assert recorder.events[:6] == [
        "iwr start armed=False",
        "ops connect",
        "ops start",
        "iwr observer",
        "iwr arm",
        "ops S!",
    ]
    assert recorder.iwr_kwargs["self_trigger"] is not None
    assert recorder.iwr_kwargs["board_calibration"] is not None
    assert recorder.iwr_kwargs["tee_range_m"] == pytest.approx(1.9 + ARRAY_DEPTH_M)
    assert recorder.ops_kwargs["trigger_type"] == "sound"
    assert recorder.ops_kwargs["source"] == "iwr6843"
    assert recorder.ops_kwargs["ops_baud"] == 230400
    assert (
        recorder.ops_kwargs["pre_trigger_segments"]
        == calibrate.SELF_TRIGGER_OPS_PRE_TRIGGER_SEGMENTS
    )
    start = json.loads((tmp_path / "calibration_session.jsonl").read_text().splitlines()[0])
    assert start["trigger"] == "iwr6843_self_trigger"
    assert start["self_trigger"].startswith("triggerCfg ")


def test_a_sound_session_starts_as_it_always_did(monkeypatch, tmp_path):
    recorder = _run(monkeypatch, tmp_path)

    assert recorder.events[:3] == ["iwr start armed=True", "ops connect", "ops start"]
    assert "iwr observer" not in recorder.events and "ops S!" not in recorder.events
    assert recorder.iwr_kwargs["self_trigger"] is None
    assert recorder.iwr_kwargs["board_calibration"] is None
    assert recorder.ops_kwargs["source"] == "sound"
    assert recorder.ops_kwargs["pre_trigger_segments"] == calibrate.SOUND_PRE_TRIGGER_SEGMENTS


def test_the_array_depth_flag_reaches_the_monitor_and_the_session_log(monkeypatch, tmp_path):
    recorder = _run(monkeypatch, tmp_path, "--array-depth-m", "0.016")

    assert recorder.iwr_kwargs["tee_range_m"] == pytest.approx(1.9 + 0.016)
    start = json.loads((tmp_path / "calibration_session.jsonl").read_text().splitlines()[0])
    assert (start["array_depth_m"], start["array_depth_source"]) == (0.016, "flag")


def test_a_session_without_the_flag_logs_where_its_depth_came_from(monkeypatch, tmp_path):
    _run(monkeypatch, tmp_path)

    start = json.loads((tmp_path / "calibration_session.jsonl").read_text().splitlines()[0])
    assert start["array_depth_source"] in {"calibration", "default"}
    assert 0.0 <= start["array_depth_m"] <= 0.1


def test_a_bad_array_depth_stops_the_session(monkeypatch, tmp_path):
    monkeypatch.setattr(
        sys,
        "argv",
        ["calibrate.py", "--tee-m", "1.9", "--outdir", str(tmp_path), "--array-depth-m", "16"],
    )
    with pytest.raises(SystemExit, match="array depth"):
        calibrate.main()
