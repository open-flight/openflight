"""--iwr6843-ops-freeze (#494): the OPS243's own trigger freezes the IWR6843
through the Pi: on the message firmware 1.3.3 sends when it triggers, or on its
dump starting, where the IWR's capture plan keeps the frames before the freeze.
The freeze needs no trigger pin, and the host pipeline's numbers go on the shot."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from iwr6843_fakes import FakeIWRRuntime
from test_iwr6843_monitor import FakeButton, FakeRadar, SelfTriggerRadar, _raw_dump

from openflight import ops243 as ops243_module, server as server_module
from openflight.clubs import ClubType
from openflight.iwr6843.monitor import (
    DEFAULT_IWR6843_CONFIG,
    HOST_FREEZE_BEFORE_TEE_BINS,
    HOST_FREEZE_EARLY_BEFORE_TEE_BINS,
    HOST_FREEZE_EARLY_WAIT_S,
    IWR6843CaptureMonitor,
    SelfTriggerConfig,
    host_freeze_config,
    host_freeze_reach_s,
)
from openflight.launch_monitor import Shot
from openflight.ops243 import OPS243Radar
from openflight.rolling_buffer import HardwareTriggeredCapture, IQCapture

WIDE_3MS_CONFIG = "config/iwr6843_l3dump_wide_24f3ms_53bin_iq16_window_hann.cfg"
ADAPTIVE_CONFIG = "config/iwr6843_l3dump_adaptive_64f2ms_53bin_a16_window_hann.cfg"
PHASE = "phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1"


def _phase_values(lines: list[str]) -> list[int]:
    (line,) = [line for line in lines if line.startswith("phaseCaptureCfg")]
    return [int(field) for field in line.split()[1:]]


# --- the capture plan ------------------------------------------------------------------------


def test_the_plan_keeps_all_but_two_frames_before_the_freeze():
    values = _phase_values(host_freeze_config([PHASE], 43, late=True))
    pre_frames, impact_frames, ball_frames, stride = values[2], values[5], values[9], values[10]
    assert (pre_frames, impact_frames, ball_frames, stride) == (22, 1, 1, 1)
    assert pre_frames + impact_frames + ball_frames == 9 + 7 + 8


def test_every_frame_keeps_the_same_window_short_of_the_tee():
    values = _phase_values(host_freeze_config([PHASE], 43, late=True))
    start = 43 - HOST_FREEZE_BEFORE_TEE_BINS
    # pre, impact, post and late: the single ball frame reads the late start.
    assert [values[0], values[3], values[6], values[8]] == [start] * 4
    assert [values[1], values[4], values[7]] == [53, 53, 53]


def test_the_window_stays_inside_the_fft():
    near = _phase_values(host_freeze_config([PHASE], 5, late=True))
    far = _phase_values(host_freeze_config([PHASE], 120, late=True))
    assert near[0] == 0
    assert far[0] == 128 - 53


def test_adaptive_windows_are_sent_switched_off():
    """The board keeps ``captureCfg adaptive`` from an earlier session."""
    lines = ["captureFormat iq16", "captureCfg adaptive 1 23 4", PHASE, "sensorStart"]
    out = host_freeze_config(lines, 43, late=True)
    adaptive = [line for line in out if line.startswith("captureCfg adaptive")]
    assert adaptive == [f"captureCfg adaptive 0 {HOST_FREEZE_BEFORE_TEE_BINS} 4"]
    assert out.index(adaptive[0]) < next(i for i, x in enumerate(out) if x.startswith("phase"))
    assert out[0] == "captureFormat iq16" and out[-1] == "sensorStart"


@pytest.mark.parametrize(
    "lines, message",
    [
        (["sensorStart"], "expected one phaseCaptureCfg"),
        ([PHASE, PHASE], "expected one phaseCaptureCfg"),
        (["phaseCaptureCfg 20 53 9"], "needs 11 values"),
        (["phaseCaptureCfg 20 53 1 32 53 1 47 53 47 0 1"], "holds 2 frames"),
    ],
)
def test_a_plan_it_cannot_rewrite_is_refused(lines, message):
    with pytest.raises(ValueError, match=message):
        host_freeze_config(lines, 43, late=True)


def test_the_shipped_profiles_reach_44_and_66_ms_back():
    assert host_freeze_reach_s(DEFAULT_IWR6843_CONFIG, True) == pytest.approx((0.044, 0.004))
    assert host_freeze_reach_s(WIDE_3MS_CONFIG, True) == pytest.approx((0.066, 0.006))


def test_a_freeze_before_impact_keeps_nearly_every_frame_for_after_it():
    values = _phase_values(host_freeze_config([PHASE], 39, late=False))
    assert (values[2], values[5], values[9], values[10]) == (2, 21, 1, 1)
    start = 39 - HOST_FREEZE_EARLY_BEFORE_TEE_BINS
    assert [values[0], values[3], values[6], values[8]] == [start] * 4


@pytest.mark.parametrize("impact_after_ops_trigger_ms", [5.5, 24.1, 26.8, 27.9, 32.1, 36.9])
def test_the_ball_stays_in_the_window_for_the_leads_measured_on_real_shots(
    impact_after_ops_trigger_ms,
):
    """2027-01-02, ball at 1.79 m: the cfg's own plan had it in 4 frames or fewer on 13 of 14."""
    message_ms, tee_bin, bin_m, ball_mps = 12.0, 38.8, 0.046875, 41.0

    def ball_frames(values, freeze_ms):
        starts = [values[0]] * values[2] + [values[3]] * values[5]
        starts += [values[6]] * (values[9] // 2) + [values[8]] * (values[9] - values[9] // 2)
        seen = 0
        for index, start in enumerate(starts):
            at_ms = freeze_ms + (index - values[2] + 0.5) * 2.0
            flown_ms = at_ms - impact_after_ops_trigger_ms
            ball_bin = tee_bin + ball_mps * flown_ms / 1000.0 / bin_m
            seen += flown_ms > 1.0 and start < ball_bin < start + 52
        return seen

    ours = _phase_values(host_freeze_config([PHASE], 39, late=False))
    assert ball_frames(ours, message_ms + HOST_FREEZE_EARLY_WAIT_S * 1000.0) >= 13
    if impact_after_ops_trigger_ms > 20.0:
        assert ball_frames([20, 53, 9, 35, 53, 7, 35, 53, 61, 8, 1], message_ms) <= 4


def test_a_cfg_without_a_phased_plan_reaches_nowhere(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("frameCfg 0 2 12 0 2 1 0\nsensorStart\n", encoding="utf-8")
    assert host_freeze_reach_s(config, True) is None
    assert host_freeze_reach_s(config, False) is None


# --- the capture monitor ---------------------------------------------------------------------


class _LinesRadar(FakeRadar):
    """Keeps the cfg lines the monitor sent, and counts result reads."""

    def __init__(self, raw: bytes):
        super().__init__(raw)
        self.lines: list[list[str] | None] = []
        self.result_reads = 0

    def send_config(self, path: str, lines=None):
        super().send_config(path, lines)
        self.lines.append(lines)

    def shot_result(self):
        self.result_reads += 1
        return None


def _host_freeze_monitor(tmp_path, radar, **kwargs) -> IWR6843CaptureMonitor:
    def no_pin(*_args, **_kwargs):
        raise AssertionError("a host freeze must not open the trigger pin")

    kwargs.setdefault("config_path", Path(DEFAULT_IWR6843_CONFIG))
    return IWR6843CaptureMonitor(
        output_dir=tmp_path / "dumps",
        radar=radar,
        button_factory=no_pin,
        tee_range_m=2.027,
        host_freeze=True,
        **kwargs,
    )


def test_a_host_freeze_captures_without_the_trigger_pin(tmp_path):
    radar = _LinesRadar(_raw_dump())
    monitor = _host_freeze_monitor(tmp_path, radar)
    monitor.start()

    before = time.time()
    assert monitor.notify_trigger()
    capture = monitor.capture_for_shot(before, timeout_s=2.0)
    monitor.stop()

    assert capture is not None and capture.valid
    assert capture.freeze_timestamp is not None
    assert before <= capture.trigger_timestamp <= capture.freeze_timestamp
    # The board has no result without its own trigger: asking only delays the freeze.
    assert radar.result_reads == 0


def test_a_host_freeze_sends_the_plan_that_keeps_the_frames_before_it(tmp_path, caplog):
    radar = _LinesRadar(_raw_dump())
    monitor = _host_freeze_monitor(tmp_path, radar)
    with caplog.at_level(logging.INFO, logger="openflight.iwr6843.monitor"):
        monitor.start()
    monitor.stop()

    (lines,) = radar.lines
    assert _phase_values(lines)[2] == 22
    assert any(line.startswith("captureCfg adaptive 0") for line in lines)
    assert "the plan keeps the frames before the freeze" in caplog.text
    assert "the host's freeze (no pin)" in caplog.text


def test_a_freeze_on_the_trigger_message_waits_and_records_forward(tmp_path):
    """The OPS fires on the downswing, before impact."""
    radar = _LinesRadar(_raw_dump())
    monitor = _host_freeze_monitor(tmp_path, radar, host_freeze_late=False)
    monitor.start()
    before = time.time()
    assert monitor.notify_trigger()
    capture = monitor.capture_for_shot(before, timeout_s=2.0)
    monitor.stop()

    (lines,) = radar.lines
    values = _phase_values(lines)
    assert (values[2], values[5], values[9]) == (2, 21, 1)
    assert capture is not None and capture.freeze_timestamp is not None
    # time.time() against a sleep: a clock tick of slack.
    assert capture.freeze_timestamp - capture.trigger_timestamp >= HOST_FREEZE_EARLY_WAIT_S - 0.002
    assert radar.result_reads == 0


class _SlowReadRadar(_LinesRadar):
    """A readback that lasts until the test lets go."""

    def __init__(self, raw):
        super().__init__(raw)
        self.reading = threading.Event()
        self.let_go = threading.Event()

    def read_dump(self):
        self.reading.set()
        self.let_go.wait(timeout=5.0)
        return super().read_dump()


def test_a_trigger_during_a_readback_is_remembered_as_busy(tmp_path):
    radar = _SlowReadRadar(_raw_dump())
    monitor = _host_freeze_monitor(tmp_path, radar, full_capture=True)
    monitor.start()
    first = time.time()
    try:
        assert monitor.notify_trigger(first)
        assert radar.reading.wait(timeout=2.0)
        # The first swing's own second edge is not another shot.
        assert monitor.notify_trigger(first + 0.05) is False
        assert monitor.refused_as_busy(first) is False
        assert monitor.notify_trigger(first + 3.0) is False
    finally:
        radar.let_go.set()
    assert monitor.refused_as_busy(first + 2.99) is True
    assert monitor.refused_as_busy(first) is False
    assert monitor.refused_as_busy(None) is False
    monitor.stop()


def test_a_freeze_is_refused_until_the_monitor_is_armed(tmp_path):
    """The OPS can dump while it starts up; the IWR waits for arm()."""
    radar = _LinesRadar(_raw_dump())
    monitor = _host_freeze_monitor(tmp_path, radar)
    monitor.start(armed=False)
    assert monitor.notify_trigger() is False
    monitor.arm()
    assert monitor.notify_trigger() is True
    monitor.stop()


def test_a_pin_edge_still_records_no_freeze_time_when_nothing_is_read_back(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=_LinesRadar(_raw_dump()),
        button_factory=FakeButton,
        readback=False,
    )
    monitor.start()
    edge = time.time()
    assert monitor.notify_trigger(edge)
    capture = monitor.capture_for_shot(edge, timeout_s=2.0)
    monitor.stop()
    assert capture is not None and capture.freeze_timestamp is None


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"self_trigger": SelfTriggerConfig(tee_bin=43, snr=2.0)}, "cannot run together"),
        ({"readback": False}, "needs the readback"),
        ({"tee_range_m": None}, "needs the tee range"),
    ],
)
def test_a_host_freeze_refuses_what_it_cannot_run_with(tmp_path, kwargs, message):
    arguments = {
        "config_path": Path(DEFAULT_IWR6843_CONFIG),
        "output_dir": tmp_path,
        "radar": SelfTriggerRadar(_raw_dump()),
        "tee_range_m": 2.027,
        "host_freeze": True,
    }
    arguments.update(kwargs)
    with pytest.raises(ValueError, match=message):
        IWR6843CaptureMonitor(**arguments)


def test_a_compact_profile_is_refused_at_start(tmp_path):
    radar = _LinesRadar(_raw_dump())
    monitor = _host_freeze_monitor(tmp_path, radar, config_path=Path(ADAPTIVE_CONFIG))
    with pytest.raises(ValueError, match="adaptive16 profile"):
        monitor.start()
    assert radar.lines == []


# --- the OPS side ----------------------------------------------------------------------------


def _ball_capture() -> IQCapture:
    return IQCapture(sample_time=0.0, trigger_time=0.1, i_samples=[2048], q_samples=[2048])


def test_without_an_observer_the_ops_wait_is_unchanged():
    radar = MagicMock()
    radar.wait_for_hardware_trigger.return_value = ""
    radar.last_hardware_trigger_orphaned_dump = False
    HardwareTriggeredCapture().wait_for_trigger(radar, MagicMock(), timeout=1.0)
    radar.wait_for_hardware_trigger.assert_called_once_with(
        timeout=1.0, discard_pending_input=False, detect_orphaned_dump=True
    )


def test_watching_the_dump_start_hands_the_observer_and_a_fast_poll_to_the_driver():
    radar = MagicMock()
    radar.wait_for_hardware_trigger.return_value = ""
    radar.last_hardware_trigger_orphaned_dump = False
    trigger = HardwareTriggeredCapture()
    observer = MagicMock()
    trigger.watch_dump_start(observer)
    trigger.wait_for_trigger(radar, MagicMock(), timeout=1.0)
    radar.wait_for_hardware_trigger.assert_called_once_with(
        timeout=1.0,
        discard_pending_input=False,
        detect_orphaned_dump=True,
        on_first_byte=observer,
        idle_poll_s=0.001,
    )


def test_the_dump_start_poll_must_be_positive():
    with pytest.raises(ValueError, match="poll_s must be positive"):
        HardwareTriggeredCapture().watch_dump_start(lambda: None, poll_s=0.0)


@pytest.mark.parametrize("segments, post_ms", [(6, 110.93), (25, 29.87), (20, 51.2), (32, 0.0)])
def test_the_post_trigger_window_follows_the_split(segments, post_ms):
    trigger = HardwareTriggeredCapture(pre_trigger_segments=segments)
    assert trigger.post_trigger_ms == pytest.approx(post_ms, abs=0.01)


class _ScheduledSerial:
    """Releases bytes on a wall-clock schedule, as test_ops243's does."""

    def __init__(self, schedule):
        self.is_open = True
        self._schedule = sorted(schedule, key=lambda item: item[0])
        self._t0 = time.time()
        self._consumed = 0

    def _released(self) -> bytes:
        elapsed = time.time() - self._t0
        return b"".join(data for at, data in self._schedule if at <= elapsed)

    @property
    def in_waiting(self) -> int:
        return len(self._released()) - self._consumed

    def read(self, count: int) -> bytes:
        chunk = self._released()[self._consumed : self._consumed + count]
        self._consumed += len(chunk)
        return chunk


_DUMP = b'{"sample_time":"1.0"}\n{"trigger_time":"1.1"}\n{"I":[1,2]}\n{"Q":[3,4]}\n'


def _ops_radar(serial_obj) -> OPS243Radar:
    radar = OPS243Radar.__new__(OPS243Radar)
    radar.serial = serial_obj
    radar.last_hardware_trigger_first_byte_timestamp = None
    return radar


def test_the_idle_wait_polls_at_the_asked_rate_until_the_dump_starts(monkeypatch):
    sleeps: list[tuple[float, bool]] = []
    started: list[float] = []
    real_sleep = time.sleep

    def recording_sleep(seconds):
        sleeps.append((seconds, bool(started)))
        real_sleep(min(seconds, 0.001))

    monkeypatch.setattr(ops243_module.time, "sleep", recording_sleep)
    radar = _ops_radar(_ScheduledSerial([(0.05, _DUMP)]))
    response = radar.wait_for_hardware_trigger(
        timeout=2.0,
        discard_pending_input=False,
        on_first_byte=lambda: started.append(time.time()),
        idle_poll_s=0.001,
    )

    assert response == _DUMP.decode("ascii")
    assert len(started) == 1
    before = [seconds for seconds, dump_started in sleeps if not dump_started]
    assert before and set(before) == {0.001}


def test_the_default_idle_poll_is_the_old_20_ms(monkeypatch):
    sleeps: list[float] = []
    real_sleep = time.sleep

    def recording_sleep(seconds):
        sleeps.append(seconds)
        real_sleep(min(seconds, 0.001))

    monkeypatch.setattr(ops243_module.time, "sleep", recording_sleep)
    radar = _ops_radar(_ScheduledSerial([]))
    assert radar.wait_for_hardware_trigger(timeout=0.05, discard_pending_input=False) == ""
    assert sleeps and set(sleeps) == {0.02}


# --- the OPS's trigger message (firmware 1.3.3) ----------------------------------------------

# As an OPS243 on 1.3.3 sent it on 2027-01-02.
_MESSAGE = (
    b'{"trigger_velocity_detected" : {"time":280.070, "magnitude":25.00, "velocity":-8.11}}\r\n'
)


def _wait(schedule, **kwargs):
    """(response, seconds into the wait at which the message was acted on, radar)."""
    radar = _ops_radar(_ScheduledSerial(schedule))
    calls: list[float] = []
    started = time.time()
    response = radar.wait_for_hardware_trigger(
        timeout=kwargs.pop("timeout", 1.0),
        dump_grace=1.0,
        discard_pending_input=False,
        idle_poll_s=0.001,
        on_trigger_message=lambda: calls.append(time.time() - started),
        **kwargs,
    )
    return response, calls, radar


def test_the_trigger_message_is_acted_on_before_the_dump():
    dump_started: list[float] = []
    response, calls, radar = _wait(
        [(0.02, _MESSAGE), (0.15, _DUMP)], on_first_byte=lambda: dump_started.append(time.time())
    )
    assert response == _DUMP.decode("ascii")
    assert len(calls) == 1 and calls[0] < 0.12
    assert len(dump_started) == 1
    assert radar.last_hardware_trigger_message_timestamp < dump_started[0] - 0.05


def test_the_opening_is_enough_and_a_split_message_is_one_trigger():
    response, calls, _ = _wait([(0.02, _MESSAGE[:32]), (0.12, _MESSAGE[32:]), (0.2, _DUMP)])
    assert response == _DUMP.decode("ascii")
    assert len(calls) == 1 and calls[0] < 0.1


def test_a_message_that_comes_with_the_dump_is_too_late_to_act_on():
    response, calls, radar = _wait([(0.02, _MESSAGE + _DUMP)])
    assert response == _DUMP.decode("ascii")
    assert calls == [] and radar.last_hardware_trigger_message_timestamp is None


def test_a_dump_without_a_message_acts_on_nothing():
    response, calls, radar = _wait([(0.02, _DUMP)])
    assert response == _DUMP.decode("ascii")
    assert calls == [] and radar.last_hardware_trigger_message_timestamp is None


def test_the_wait_does_not_end_between_the_message_and_its_dump():
    response, calls, _ = _wait([(0.05, _MESSAGE), (0.25, _DUMP)], timeout=0.12)
    assert len(calls) == 1
    assert response == _DUMP.decode("ascii")


def test_a_failing_observer_does_not_lose_the_dump():
    radar = _ops_radar(_ScheduledSerial([(0.02, _MESSAGE), (0.06, _DUMP)]))
    response = radar.wait_for_hardware_trigger(
        timeout=1.0, discard_pending_input=False, on_trigger_message=MagicMock(side_effect=OSError)
    )
    assert response == _DUMP.decode("ascii")


@pytest.mark.parametrize("version, sends", [("1.3.2", False), ("1.3.3", True), ("1.3.9", True)])
def test_the_firmware_version_says_whether_the_message_exists(monkeypatch, version, sends):
    radar = _ops_radar(None)
    monkeypatch.setattr(radar, "_probe_firmware_version", lambda: version)
    radar.validate_internal_trigger_firmware()
    assert radar.sends_trigger_message is sends


@pytest.mark.parametrize("stamp, warned", [(None, True), (1000.0, False)])
def test_a_capture_without_its_message_is_a_warning(caplog, stamp, warned):
    radar = MagicMock()
    radar.wait_for_hardware_trigger.return_value = "dump"
    radar.last_hardware_trigger_message_timestamp = stamp
    processor = MagicMock()
    processor.parse_capture.return_value = None
    trigger = HardwareTriggeredCapture()
    observer = MagicMock()
    trigger.watch_trigger_message(observer)
    with caplog.at_level(logging.WARNING):
        trigger.wait_for_trigger(radar, processor, timeout=1.0)
    kwargs = radar.wait_for_hardware_trigger.call_args.kwargs
    assert kwargs["on_trigger_message"] is observer and kwargs["idle_poll_s"] == 0.001
    assert "on_first_byte" not in kwargs
    assert ("without a trigger message" in caplog.text) is warned


def test_the_message_poll_must_be_positive():
    with pytest.raises(ValueError, match="poll_s must be positive"):
        HardwareTriggeredCapture().watch_trigger_message(lambda: None, poll_s=0.0)


# --- the kiosk's settings --------------------------------------------------------------------


def _args(**overrides) -> SimpleNamespace:
    values = {
        "iwr6843": True,
        "iwr6843_ops_freeze": "data",
        "iwr6843_ops_freeze_wait_ms": None,
        "iwr6843_self_trigger": False,
        "iwr6843_config": DEFAULT_IWR6843_CONFIG,
        "trigger": "hardware",
        "pre_trigger_segments": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_the_default_split_is_the_longest_the_ring_still_follows():
    assert server_module.ops_freeze_default_segments(44.0) == 25
    assert server_module.ops_freeze_default_segments(66.0) == 20
    # A ring too short for one segment still leaves the OPS one.
    assert server_module.ops_freeze_default_segments(5.0) == 31


def test_the_kiosk_picks_the_split_from_the_profile():
    assert server_module._hardware_pre_trigger_segments(_args()) == 25
    assert server_module._hardware_pre_trigger_segments(_args(iwr6843_config=WIDE_3MS_CONFIG)) == 20


def test_an_explicit_split_wins_and_the_plain_hardware_trigger_keeps_six():
    assert server_module._hardware_pre_trigger_segments(_args(pre_trigger_segments=12)) == 12
    assert server_module._hardware_pre_trigger_segments(_args(iwr6843_ops_freeze=None)) == 6


def test_freezing_on_the_message_leaves_the_ops_its_own_split():
    args = _args(iwr6843_ops_freeze="message")
    assert server_module._ops_freeze_error(args) is None
    assert server_module._hardware_pre_trigger_segments(args) == 6


@pytest.mark.parametrize(
    "config, mode, kept, after",
    [
        (DEFAULT_IWR6843_CONFIG, "message", 4.0, 44.0),
        (DEFAULT_IWR6843_CONFIG, "data", 44.0, 4.0),
        (WIDE_3MS_CONFIG, "message", 6.0, 66.0),
        (WIDE_3MS_CONFIG, "data", 66.0, 6.0),
    ],
)
def test_what_the_ring_keeps_around_each_freeze(config, mode, kept, after):
    assert server_module._ops_freeze_kept_before_ms(config, mode) == pytest.approx(kept)
    assert server_module._ops_freeze_after_ms(config, mode) == pytest.approx(after)


def test_the_lead_window_says_when_the_ops_may_fire():
    # S#25 on the 2 ms profile: 29.9 ms of post-trigger data, 44 ms back, 4 ms past.
    earliest, latest = server_module.ops_freeze_lead_window_ms(29.87, 44.0, 4.0)
    assert earliest == pytest.approx(22.87)
    assert latest == pytest.approx(-9.13)
    # S#6: the OPS would have to fire 72 ms before impact at the latest.
    earliest, latest = server_module.ops_freeze_lead_window_ms(110.93, 44.0, 4.0)
    assert latest == pytest.approx(71.93) and earliest == pytest.approx(103.93)


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"iwr6843": False}, "requires --iwr6843"),
        ({"iwr6843_self_trigger": True}, "cannot run together"),
        ({"trigger": "sound"}, "use --trigger hardware"),
        ({"trigger": "speed"}, "use --trigger hardware"),
        ({"iwr6843_config": ADAPTIVE_CONFIG}, "cannot use a adaptive16 profile"),
        ({"iwr6843_config": "config/no_such_profile.cfg"}, "no_such_profile.cfg"),
    ],
)
def test_the_flag_is_refused_with_what_it_cannot_run_with(overrides, message):
    assert message in server_module._ops_freeze_error(_args(**overrides))


def test_the_flag_is_accepted_with_the_hardware_trigger_and_off_by_default():
    assert server_module._ops_freeze_error(_args()) is None
    assert server_module._ops_freeze_error(_args(iwr6843_ops_freeze=None, iwr6843=False)) is None


def test_a_cfg_without_a_plan_is_refused(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("captureFormat iq16\nsensorStart\n", encoding="utf-8")
    error = server_module._ops_freeze_error(_args(iwr6843_config=str(config)))
    assert "has no phaseCaptureCfg plan" in error


# --- the wiring ------------------------------------------------------------------------------


def _wired(monkeypatch, segments: int):
    monkeypatch.setattr(
        server_module,
        "iwr6843_runtime_config",
        {"ops_freeze": "data", "kept_before_freeze_ms": 44.0, "after_freeze_ms": 4.0},
    )
    trigger = HardwareTriggeredCapture(pre_trigger_segments=segments)
    capture_monitor = MagicMock()
    server_module._watch_ops_trigger(SimpleNamespace(trigger=trigger), capture_monitor)
    return trigger, capture_monitor


def test_the_ops_dump_start_freezes_the_iwr(monkeypatch, caplog):
    with caplog.at_level(logging.INFO, logger="openflight.server"):
        trigger, capture_monitor = _wired(monkeypatch, 25)
    trigger._dump_start_observer()  # pylint: disable=protected-access
    capture_monitor.notify_trigger.assert_called_once_with()
    (record,) = [r for r in caplog.records if "OPS freeze" in r.getMessage()]
    assert record.levelno == logging.INFO
    assert "on the start of the OPS's data (S#25" in record.getMessage()
    assert "30 ms after it triggers" in record.getMessage()
    assert "from 23 ms before impact to 9 ms after it" in record.getMessage()


def _wire_message(monkeypatch, sends_trigger_message):
    monkeypatch.setattr(
        server_module,
        "iwr6843_runtime_config",
        {
            "ops_freeze": "message",
            "kept_before_freeze_ms": 4.0,
            "after_freeze_ms": 44.0,
            "ops_freeze_wait": server_module._ops_freeze_wait_settings(0.008, 4.0, 44.0),
        },
    )
    trigger = HardwareTriggeredCapture()
    capture_monitor = MagicMock()
    radar = SimpleNamespace(sends_trigger_message=sends_trigger_message)
    server_module._watch_ops_trigger(SimpleNamespace(trigger=trigger, radar=radar), capture_monitor)
    return trigger, capture_monitor


def test_the_ops_trigger_message_freezes_the_iwr(monkeypatch, caplog):
    with caplog.at_level(logging.INFO, logger="openflight.server"):
        trigger, capture_monitor = _wire_message(monkeypatch, True)
    assert trigger._dump_start_observer is None  # pylint: disable=protected-access
    trigger._trigger_message_observer()  # pylint: disable=protected-access
    capture_monitor.notify_trigger.assert_called_once_with()
    (record,) = [r for r in caplog.records if "OPS freeze" in r.getMessage()]
    assert record.levelno == logging.INFO
    assert "8 ms after the OPS's trigger message" in record.getMessage()
    assert "from about 21 to 69 ms after the OPS triggers" in record.getMessage()


@pytest.mark.parametrize("sends_trigger_message", [False, None])
def test_firmware_without_the_message_is_refused_with_the_way_out(
    monkeypatch, sends_trigger_message
):
    with pytest.raises(RuntimeError, match="--iwr6843-ops-freeze data"):
        _wire_message(monkeypatch, sends_trigger_message)


def test_a_split_the_ring_cannot_follow_is_a_startup_warning(monkeypatch, caplog):
    with caplog.at_level(logging.INFO, logger="openflight.server"):
        _wired(monkeypatch, 6)
    (record,) = [r for r in caplog.records if "OPS freeze" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert "raise --pre-trigger-segments" in record.getMessage()


def test_a_trigger_that_cannot_report_its_dump_is_refused():
    with pytest.raises(RuntimeError, match="--trigger hardware"):
        server_module._watch_ops_trigger(SimpleNamespace(trigger=object()), MagicMock())


# --- the shot --------------------------------------------------------------------------------


def _shot(**kwargs) -> Shot:
    return Shot(ball_speed_mph=100.0, timestamp=datetime.now(), club=ClubType.IRON_9, **kwargs)


def _measurement(**overrides) -> SimpleNamespace:
    values = {
        "accepted": True,
        "status": "accepted",
        "angle_deg": 17.4,
        "n_snapshots": 40,
        "n_frames": 9,
        "component_std_deg": 0.6,
        "horizontal_deg": -1.2,
        "horizontal_confidence": 0.8,
        "horizontal_status": "ok",
        "impact_t_s": 0.031,
        "single_channel": False,
        "to_dict": lambda: {"status": "accepted"},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _capture(**overrides) -> SimpleNamespace:
    values = {
        "valid": True,
        "raw": b"dump",
        "error": None,
        "sequence": 4,
        "path": None,
        "trigger_timestamp": 1000.030,
        "freeze_timestamp": 1000.034,
        "dump_duration_s": 1.2,
        "onboard_only": False,
        "fire_record": None,
        "outward": None,
        "onboard_result": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _ops_freeze_server(monkeypatch, shot_result):
    runtime = FakeIWRRuntime(process_shot=lambda **_kwargs: shot_result)
    monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
    monkeypatch.setattr(server_module, "get_session_logger", lambda: None)
    statuses = []
    monkeypatch.setattr(
        server_module.socketio,
        "emit",
        lambda _event, payload=None, **_k: statuses.append((payload or {}).get("iwr6843")),
    )
    monkeypatch.setattr(
        server_module,
        "iwr6843_runtime_config",
        {"ops_freeze": "data", "kept_before_freeze_ms": 44.0, "after_freeze_ms": 4.0},
    )
    monkeypatch.setattr(server_module, "vertical_confidence", lambda _measurement: 0.77)
    return statuses


def test_the_host_pipelines_angles_go_on_the_shot(monkeypatch, caplog):
    result = SimpleNamespace(capture=_capture(), measurement=_measurement(), club_path=None)
    statuses = _ops_freeze_server(monkeypatch, result)
    shot = _shot(impact_timestamp=1000.0)
    with caplog.at_level(logging.INFO, logger="openflight.server"):
        server_module._process_iwr6843_angle(shot)

    assert shot.launch_angle_vertical == 17.4
    assert shot.launch_angle_vertical_source == "radar" and shot.angle_source == "radar"
    assert shot.launch_angle_vertical_confidence == 0.77
    assert shot.launch_angle_horizontal == -1.2
    assert shot.launch_angle_horizontal_source == "radar"
    assert statuses[-1] == {"state": "accepted", "reason": "accepted", "angle_deg": 17.4}
    assert (
        "OPS trigger -> IWR freeze: 34.0 ms (OPS data began after 30.0 ms); "
        "impact in the IWR's ring: 31 ms into its 48 ms" in caplog.text
    )
    assert "carried no onboard result" not in caplog.text


def test_the_wait_can_be_set_and_changed_between_triggers(tmp_path):
    radar = _LinesRadar(_raw_dump())
    monitor = _host_freeze_monitor(tmp_path, radar, host_freeze_late=False, host_freeze_wait_s=0.0)
    pauses = []
    monitor.start()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("openflight.iwr6843.monitor._pause", pauses.append)
        for wait_s in (0.0, 0.020):
            monitor.host_freeze_wait_s = wait_s
            before = time.time()
            assert monitor.notify_trigger()
            assert monitor.capture_for_shot(before, timeout_s=2.0) is not None
            # Past the 0.1 s in which a second edge counts as the same one.
            time.sleep(0.15)
    monitor.stop()

    waits = [pause for pause in pauses if pause <= 0.020]
    assert waits[0] == 0.0 and 0.0 < waits[-1] <= 0.020


@pytest.mark.parametrize("wait_s", [-0.001, 0.021, float("nan")])
def test_a_wait_outside_its_range_is_refused(tmp_path, wait_s):
    monitor = _host_freeze_monitor(tmp_path, _LinesRadar(_raw_dump()), host_freeze_late=False)
    with pytest.raises(ValueError, match="0-20 ms"):
        monitor.host_freeze_wait_s = wait_s
    assert monitor.host_freeze_wait_s == HOST_FREEZE_EARLY_WAIT_S


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"iwr6843_ops_freeze": "message"}, None),
        ({"iwr6843_ops_freeze": "data"}, "needs --iwr6843-ops-freeze message"),
        ({"iwr6843_ops_freeze": None}, "needs --iwr6843-ops-freeze message"),
        ({"iwr6843_ops_freeze": "message", "iwr6843_ops_freeze_wait_ms": 21.0}, "0-20 ms"),
    ],
)
def test_the_wait_flag_is_checked(overrides, message):
    error = server_module._ops_freeze_error(
        _args(**{"iwr6843_ops_freeze_wait_ms": 12.0, **overrides})
    )
    assert error is None if message is None else message in error


def _wait_server(monkeypatch, config):
    emitted, logged = [], []
    monitor = SimpleNamespace(host_freeze_wait_s=HOST_FREEZE_EARLY_WAIT_S)
    monkeypatch.setattr(server_module, "iwr6843_runtime", SimpleNamespace(capture_monitor=monitor))
    monkeypatch.setattr(server_module, "iwr6843_runtime_config", config)
    monkeypatch.setattr(server_module, "_get_trigger_status", lambda: {"mode": "rolling-buffer"})
    monkeypatch.setattr(
        server_module.socketio, "emit", lambda event, *_a, **_k: emitted.append(event)
    )
    monkeypatch.setattr(
        server_module,
        "get_session_logger",
        lambda: SimpleNamespace(log_config_change=lambda config, source: logged.append(config)),
    )
    return monitor, emitted, logged


def test_the_debug_panel_changes_the_wait_and_the_session_log_says_so(monkeypatch):
    config = {
        "kept_before_freeze_ms": 4.0,
        "after_freeze_ms": 44.0,
        "ops_freeze_wait": server_module._ops_freeze_wait_settings(0.008, 4.0, 44.0),
    }
    monitor, emitted, logged = _wait_server(monkeypatch, config)
    server_module.handle_set_iwr6843_ops_freeze_wait({"wait_ms": 12})

    assert monitor.host_freeze_wait_s == pytest.approx(0.012)
    assert config["ops_freeze_wait"] == pytest.approx(
        {"wait_ms": 12.0, "default_ms": 8.0, "max_ms": 20.0, "starts_ms": 25.0, "ends_ms": 73.0}
    )
    assert logged[0]["iwr6843_ops_freeze_wait_ms"] == 12
    assert emitted == ["trigger_status"]


@pytest.mark.parametrize("data", [None, {}, {"wait_ms": "12"}, {"wait_ms": True}])
def test_a_wait_the_server_cannot_read_changes_nothing(monkeypatch, data):
    config = {"ops_freeze_wait": server_module._ops_freeze_wait_settings(0.008, 4.0, 44.0)}
    monitor, emitted, logged = _wait_server(monkeypatch, config)
    server_module.handle_set_iwr6843_ops_freeze_wait(data)
    assert monitor.host_freeze_wait_s == HOST_FREEZE_EARLY_WAIT_S
    assert not logged and emitted == ["trigger_status"]


def test_the_wait_cannot_be_changed_in_another_mode(monkeypatch):
    monitor, _emitted, logged = _wait_server(monkeypatch, {"ops_freeze": "data"})
    server_module.handle_set_iwr6843_ops_freeze_wait({"wait_ms": 12})
    assert monitor.host_freeze_wait_s == HOST_FREEZE_EARLY_WAIT_S and not logged


def test_the_estimators_last_resort_is_not_shown(monkeypatch, caplog):
    """It gave practice swings, with no ball, an angle on 2027-01-02."""
    status = "accepted_ops_guided_single_channel"
    result = SimpleNamespace(
        capture=_capture(), measurement=_measurement(status=status), club_path=None
    )
    statuses = _ops_freeze_server(monkeypatch, result)
    shot = _shot(impact_timestamp=1000.0)
    with caplog.at_level(logging.WARNING, logger="openflight.server"):
        server_module._process_iwr6843_angle(shot)

    assert shot.launch_angle_vertical is None and shot.launch_angle_horizontal is None
    assert statuses[-1] == {"state": "rejected", "reason": status}
    assert "not shown" in caplog.text


def test_a_withheld_angle_leaves_the_ops_shot_alone(monkeypatch, caplog):
    measurement = _measurement(accepted=False, status="no_ball_track", impact_t_s=None)
    result = SimpleNamespace(capture=_capture(), measurement=measurement, club_path=None)
    statuses = _ops_freeze_server(monkeypatch, result)
    shot = _shot(impact_timestamp=1000.0)
    with caplog.at_level(logging.INFO, logger="openflight.server"):
        server_module._process_iwr6843_angle(shot)

    assert shot.launch_angle_vertical is None and shot.launch_angle_horizontal is None
    assert statuses[-1] == {"state": "rejected", "reason": "no_ball_track"}
    assert "impact in the IWR's ring: not found" in caplog.text


def test_a_failed_readback_is_an_error_on_the_trigger_row(monkeypatch):
    capture = _capture(valid=False, raw=None, error="short IWR6843 dump: 18 bytes")
    result = SimpleNamespace(capture=capture, measurement=None, club_path=None)
    statuses = _ops_freeze_server(monkeypatch, result)
    shot = _shot(impact_timestamp=1000.0)
    server_module._process_iwr6843_angle(shot)

    assert shot.launch_angle_vertical is None
    assert statuses[-1] == {"state": "error", "reason": "short IWR6843 dump: 18 bytes"}


@pytest.mark.parametrize(
    "busy, reason",
    [
        (True, "the radar was still reading out the capture before this shot"),
        (False, "no capture matched the OPS impact timestamp"),
    ],
)
def test_a_shot_without_a_capture_says_why(monkeypatch, caplog, busy, reason):
    result = SimpleNamespace(capture=None, measurement=None, club_path=None)
    statuses = _ops_freeze_server(monkeypatch, result)
    asked = []
    server_module.iwr6843_runtime.capture_monitor = SimpleNamespace(
        refused_as_busy=lambda impact: asked.append(impact) or busy
    )
    shot = _shot(impact_timestamp=1000.0)
    with caplog.at_level(logging.WARNING, logger="openflight.server"):
        server_module._process_iwr6843_angle(shot)

    assert asked == [1000.0]
    assert shot.launch_angle_vertical is None
    assert statuses[-1]["state"] == "error"
    assert statuses[-1]["reason"].startswith(reason)
    assert reason in caplog.text


def test_the_host_club_path_goes_out_as_experimental(monkeypatch):
    club_path = SimpleNamespace(
        accepted=True,
        path_deg=2.34,
        status="accepted",
        attack_angle_status="accepted",
        candidate_path_deg=None,
        candidate_attack_angle_deg=-3.21,
        candidate_path_status=None,
        range_evidence=None,
        to_dict=lambda: {"status": "accepted"},
    )
    result = SimpleNamespace(capture=_capture(), measurement=_measurement(), club_path=club_path)
    _ops_freeze_server(monkeypatch, result)
    shot = _shot(impact_timestamp=1000.0)
    server_module._process_iwr6843_angle(shot)

    assert shot.experimental_club_path_deg == 2.3
    assert shot.experimental_club_path_status == "accepted"
    assert shot.experimental_attack_angle_deg == -3.2


def test_without_the_flag_the_host_numbers_stay_off_the_shot(monkeypatch):
    """Every other mode publishes the board's result and never the host's."""
    result = SimpleNamespace(capture=_capture(), measurement=_measurement(), club_path=None)
    _ops_freeze_server(monkeypatch, result)
    monkeypatch.setattr(server_module, "iwr6843_runtime_config", {"ops_freeze": False})
    shot = _shot(impact_timestamp=1000.0)
    server_module._process_iwr6843_angle(shot)
    assert shot.launch_angle_vertical is None
