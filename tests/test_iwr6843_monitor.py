"""Tests for GPIO-triggered TI capture and OPS shot correlation."""

from __future__ import annotations

import inspect
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import openflight.iwr6843.monitor as iwr_monitor
from openflight.iwr6843.board_calibration import BoardCalibration
from openflight.iwr6843.driver import UnsupportedCommand
from openflight.iwr6843.dump import pack_dump
from openflight.iwr6843.firmware_version import FirmwareVersion
from openflight.iwr6843.monitor import (
    DEFAULT_IWR6843_CONFIG,
    RESULT_WAIT_FALLBACK_S,
    SELF_TRIGGER_DEFAULT_SNR,
    SELF_TRIGGER_OFF_COMMAND,
    TEE_BAND_DEFAULT_BINS,
    IWR6843CaptureMonitor,
    SelfTriggerConfig,
    measure_trigger_level,
    onboard_result_wait_s,
    read_capture_config,
    self_trigger_bin,
    self_trigger_from_flags,
    tee_global_bin,
    tx_order_from_config,
)
from openflight.iwr6843.near_miss import parse_near_miss_reply
from openflight.iwr6843.outward_line import OutwardVerdict
from openflight.iwr6843.sparse import SparseCapture


def test_default_iwr6843_config_is_the_2ms_hann_wide_iq16():
    path = Path(DEFAULT_IWR6843_CONFIG)
    assert path.name == "iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg"
    text = path.read_text(encoding="utf-8")
    assert "captureFormat iq16" in text
    assert "captureCfg window hann" in text
    assert "frameCfg 0 2 12 0 2 1 0" in text  # 2 ms frames
    # The self-trigger's default bins sit in its first capture window.
    tee_global_bin(1.605, path)


# A capture running and the self-trigger not latched: nothing to rearm.
ARMED_STATS = "frames=10 wraps=0 active=1\ntrig phase=watching tee=1 latched=0 enabled=1\nDone\n"
# Frozen on a self-trigger: the readback that should have rearmed it failed.
FROZEN_STATS = "frames=10 wraps=0 active=0\ntrig phase=fired tee=1 latched=1 enabled=1\nDone\n"
# Stopped and not latched: l3release refuses (l3_awaitFrozenRing), only a restart runs it.
STOPPED_STATS = "frames=10 wraps=0 active=0\ntrig phase=fired tee=1 latched=0 enabled=1\nDone\n"


class FakeRadar:
    """Small transport double with a complete L3 dump."""

    port = "/dev/fake-iwr6843"

    def __init__(self, raw: bytes, error: Exception | None = None):
        self.raw = raw
        self.error = error
        self.configs = []
        self.closed = False
        self.read_started_at = None
        self.shutdown_events = []
        self.ball_snrs = []
        self.club_min_points = []
        self.leave_confirms = []
        self.stats_replies: list[str | Exception] = []
        self.stats_reads = 0
        self.releases = 0
        self.release_error: Exception | None = None
        self.config_errors: list[Exception] = []
        self.version_reply: FirmwareVersion | None | Exception = FirmwareVersion(
            version="1.2.3", git="abc123", variant="hybrid-cadence", built="2026-09-30T00:00:00Z"
        )

    def stats(self) -> str:
        """Armed unless a test queued other replies (or errors) first."""
        self.stats_reads += 1
        reply = self.stats_replies.pop(0) if self.stats_replies else ARMED_STATS
        if isinstance(reply, Exception):
            raise reply
        return reply

    def release_sparse_freeze(self) -> None:
        if self.release_error is not None:
            raise self.release_error
        self.releases += 1

    def firmware_version(self):
        if isinstance(self.version_reply, Exception):
            raise self.version_reply
        return self.version_reply

    def send_config(self, path: str, lines=None):
        if self.config_errors:
            raise self.config_errors.pop(0)
        self.configs.append(path)

    def set_tee_band(self, bins: float) -> bool:
        """The monitor sends the band (0 included) at every start."""
        return True

    def set_ball_snr(self, snr: float) -> bool:
        """The monitor sends the ball snr (0: the firmware default) at every start."""
        self.ball_snrs.append(snr)
        return True

    def set_club_min_points(self, points) -> bool:
        """The monitor sends the club points (None: the firmware's) at every start."""
        self.club_min_points.append(points)
        return True

    def set_leave_confirm(self, values) -> bool:
        """And the leave rule's confirmation (None: the firmware's)."""
        self.leave_confirms.append(values)
        return True

    def trigger_rules(self) -> dict[str, float]:
        """What the board says is in force: firmware 1.1.0's defaults."""
        return {
            "minPoints": 4.0,
            "confirmFrames": 3.0,
            "confirmHits": 2.0,
            "confirmBins": 1.5,
            "confirmSnr": 4.0,
        }

    def set_radar_cal(self, args):
        """The monitor sends the board calibration (identity included) at every start."""
        return True

    def set_elements(self, phases, gains):
        return True

    def set_ball_fit_heights(self, radar_height_m, tee_ball_height_m):
        return True

    def read_dump(self):
        self.read_started_at = time.monotonic()
        if self.error is not None:
            raise self.error
        return self.raw

    def close(self):
        self.shutdown_events.append("close")
        self.closed = True

    def stop_sensor(self):
        self.shutdown_events.append("sensorStop")


class FakeButton:
    """gpiozero-compatible button double."""

    def __init__(self, pin, pull_up, bounce_time):
        self.pin = pin
        self.pull_up = pull_up
        self.bounce_time = bounce_time
        self.when_pressed = None
        self.closed = False

    def close(self):
        self.closed = True


def _temperature_report() -> dict[str, int]:
    return {
        "device_time_ms": 123456,
        "rx0_c": 42,
        "rx1_c": 43,
        "rx2_c": 44,
        "rx3_c": 45,
        "tx0_c": 46,
        "tx1_c": 47,
        "tx2_c": 48,
        "pm_c": 49,
        "dig0_c": 50,
        "dig1_c": 51,
    }


def _raw_dump(temperature_report: dict[str, int] | None = None) -> bytes:
    cube = np.zeros((2, 4, 4, 8), dtype=complex)
    return pack_dump(
        cube,
        n_tx=2,
        version=5 if temperature_report is not None else 3,
        frame_period_us=6000,
        temperature_report=temperature_report,
    )


def test_capture_config_reports_physical_timing_and_format(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text(
        "\n".join(
            (
                "profileCfg 0 60.0 7 3 38 0 0 100 1 128 4000 0 0 30",
                "chirpCfg 0 0 0 0 0 0 0 1",
                "chirpCfg 1 1 0 0 0 0 0 2",
                "chirpCfg 2 2 0 0 0 0 0 4",
                "frameCfg 0 2 12 0 2 1 0",
                "captureFormat iq16",
                "phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1",
            )
        )
        + "\n",
        encoding="utf-8",
    )

    summary = read_capture_config(config)

    assert summary.n_tx == 3
    assert summary.loops == 12
    assert summary.frame_period_s == pytest.approx(0.002)
    assert summary.chirp_period_s == pytest.approx(45e-6)
    assert summary.loop_period_s == pytest.approx(135e-6)
    assert summary.capture_format == "iq16"


def test_capture_monitor_accepts_iq8_self_trigger_and_says_so(tmp_path, caplog):
    """IQ8 rings are read by the firmware's detect path (int8 times the frame
    scale), so the monitor no longer refuses them; it notes the firmware need."""
    config = tmp_path / "radar.cfg"
    config.write_text(
        "captureFormat iq8\nphaseCaptureCfg 20 53 14 32 53 10 47 53 64 12 1\n",
        encoding="utf-8",
    )
    radar = SelfTriggerRadar(_raw_dump())
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=radar,
        self_trigger=SelfTriggerConfig(tee_bin=1, snr=2.0),
    )

    with caplog.at_level(logging.INFO):
        monitor.start(armed=False)
    try:
        assert radar.configs == [str(config)]
        assert radar.commands[0][0] == "triggerCfg 1 2.0 1"
        assert any("IQ8 detect" in record.getMessage() for record in caplog.records)
    finally:
        monitor.stop()


def test_capture_monitor_matches_gpio_edge_to_ops_impact(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    radar = FakeRadar(_raw_dump())
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=radar,
        button_factory=FakeButton,
        save_dumps=True,
    )
    monitor.start()

    edge = time.time()
    assert monitor.notify_trigger(edge)
    capture = monitor.capture_for_shot(edge + 0.012, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert capture.trigger_timestamp == edge
    assert capture.path is not None and capture.path.read_bytes() == _raw_dump()
    assert radar.configs == [str(config)]
    assert monitor._button.bounce_time is None  # pylint: disable=protected-access

    monitor.stop()
    assert radar.closed


def test_capture_monitor_keeps_valid_raw_in_memory_without_writing_dump(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    raw = _raw_dump()
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=FakeRadar(raw),
        button_factory=FakeButton,
    )
    monitor.start()

    edge = time.time()
    assert monitor.notify_trigger(edge)
    capture = monitor.capture_for_shot(edge, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert capture.raw == raw
    assert capture.path is None
    assert not (tmp_path / "dumps").exists()
    monitor.stop()


def test_capture_monitor_notifies_trigger_observers(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    raw = _raw_dump()
    observed = []
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=FakeRadar(raw),
        button_factory=FakeButton,
        trigger_observers=[observed.append],
    )
    monitor.start()

    edge = time.time()
    assert monitor.notify_trigger(edge)
    capture = monitor.capture_for_shot(edge, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert observed == [edge]
    monitor.stop()


def test_capture_monitor_records_temperature_report_from_dump_header(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    report = _temperature_report()
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=FakeRadar(_raw_dump(temperature_report=report)),
        button_factory=FakeButton,
    )
    monitor.start()

    edge = time.time()
    assert monitor.notify_trigger(edge)
    capture = monitor.capture_for_shot(edge, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert capture.temperature_report == report
    monitor.stop()


def test_capture_monitor_can_configure_before_arming_gpio(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    radar = FakeRadar(_raw_dump())
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=radar,
        button_factory=FakeButton,
    )
    monitor.start(armed=False)

    edge = time.time()
    assert not monitor.notify_trigger(edge)
    assert monitor._button.when_pressed is None  # pylint: disable=protected-access

    monitor.arm()
    assert monitor._button.when_pressed == monitor.notify_trigger  # pylint: disable=protected-access
    assert monitor.notify_trigger(edge)
    assert monitor.capture_for_shot(edge, timeout_s=1.0).valid
    monitor.stop()


def test_capture_monitor_finishes_active_dump_before_closing_serial(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")

    class BlockingRadar(FakeRadar):
        def __init__(self, raw):
            super().__init__(raw)
            self.read_started = threading.Event()
            self.release_read = threading.Event()
            self.closed_before_read_finished = False

        def read_dump(self):
            self.read_started.set()
            self.release_read.wait(timeout=1.0)
            return self.raw

        def close(self):
            self.closed_before_read_finished = not self.release_read.is_set()
            # Unblock the old close-before-join implementation so this test fails fast.
            self.release_read.set()
            super().close()

    radar = BlockingRadar(_raw_dump())
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=radar,
        button_factory=FakeButton,
    )
    monitor.start()
    assert monitor.notify_trigger(time.time())
    assert radar.read_started.wait(timeout=0.5)

    stopper = threading.Thread(target=monitor.stop)
    stopper.start()
    time.sleep(0.05)
    radar.release_read.set()
    stopper.join(timeout=1.0)

    assert not stopper.is_alive()
    assert not radar.closed_before_read_finished
    assert radar.closed
    assert radar.shutdown_events == ["sensorStop", "close"]


def test_capture_monitor_closes_serial_when_sensor_stop_fails(tmp_path):
    """A failed firmware stop must not leak the host serial descriptor."""
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")

    class StopFailingRadar(FakeRadar):
        def stop_sensor(self):
            self.shutdown_events.append("sensorStop")
            raise RuntimeError("firmware remained active")

    radar = StopFailingRadar(_raw_dump())
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=radar,
        button_factory=FakeButton,
    )
    monitor.start()

    monitor.stop()

    assert radar.shutdown_events == ["sensorStop", "close"]
    assert radar.closed


def test_capture_monitor_discards_stale_false_trigger(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=FakeRadar(_raw_dump()),
        button_factory=FakeButton,
        match_tolerance_s=0.1,
    )
    monitor.start()
    assert monitor.notify_trigger(100.0)

    assert monitor.capture_for_shot(101.0, timeout_s=0.1) is None
    monitor.stop()


def test_capture_monitor_returns_quickly_when_matching_trigger_is_absent(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=FakeRadar(_raw_dump()),
        button_factory=FakeButton,
        match_tolerance_s=0.1,
    )
    monitor.start()

    start = time.monotonic()
    capture = monitor.capture_for_shot(time.time() - 1.0, timeout_s=1.0)

    assert capture is None
    assert time.monotonic() - start < 0.2
    monitor.stop()


def test_capture_monitor_surfaces_dump_failure_without_hanging(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=FakeRadar(b"", error=OSError("serial disconnected")),
        button_factory=FakeButton,
    )
    monitor.start()
    edge = time.time()
    assert monitor.notify_trigger(edge)

    capture = monitor.capture_for_shot(edge, timeout_s=1.0)

    assert capture is not None
    assert not capture.valid
    assert capture.error == "serial disconnected"
    monitor.stop()


def test_capture_monitor_closes_serial_when_gpio_setup_fails(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    radar = FakeRadar(_raw_dump())

    def failing_button(*_args, **_kwargs):
        raise RuntimeError("GPIO unavailable")

    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=radar,
        button_factory=failing_button,
    )

    try:
        monitor.start()
    except RuntimeError as error:
        assert str(error) == "GPIO unavailable"
    else:
        raise AssertionError("expected GPIO setup to fail")
    assert radar.shutdown_events == ["sensorStop", "close"]
    assert radar.closed


class SelfTriggerRadar(FakeRadar):
    """FakeRadar that also speaks the CLI and reports firmware notices."""

    def __init__(self, raw: bytes, *, cmd_reply: str = "Done\n"):
        super().__init__(raw)
        self.cmd_reply = cmd_reply
        self.commands: list[tuple[str, str]] = []
        self.notices: list[bytes] = []
        self.sparse = None
        self.sparse_error: Exception | None = None
        self.result = None
        self.result_error: Exception | None = None
        self.result_reads = 0

    def cmd(self, line: str, window: float = 1.5) -> str:
        del window
        self.commands.append((line, threading.current_thread().name))
        return self.cmd_reply

    def shot_result(self):
        self.result_reads += 1
        if self.result_error is not None:
            raise self.result_error
        return self.result

    def wait_trigger_notice(self, pending: bytes = b"") -> tuple[bool, bytes]:
        if not self.notices:
            time.sleep(0.002)
            return False, pending
        pending += self.notices.pop(0)
        if b"Triggered" in pending:
            return True, b""
        return False, pending

    def read_sparse(self, planner):
        del planner
        if self.sparse_error is not None:
            raise self.sparse_error
        return self.sparse


def _self_trigger_monitor(tmp_path, radar, **kwargs) -> IWR6843CaptureMonitor:
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    # A short RESULT wait: most fakes never have a result ready.
    kwargs.setdefault("result_wait_s", 0.02)
    return IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=radar,
        button_factory=FakeButton,
        self_trigger=SelfTriggerConfig(tee_bin=12, snr=6.0),
        **kwargs,
    )


def _wait_until(predicate, timeout_s: float = 1.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()


def test_self_trigger_notice_starts_the_shot_listeners(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    heard = []
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.add_trigger_observer(heard.append)
    monitor.start(armed=False)
    monitor.arm()
    radar.notices.append(b"Triggered\n")

    capture = monitor.capture_for_shot(None, timeout_s=1.0)

    assert monitor._button is None  # pylint: disable=protected-access
    assert capture is not None and capture.valid
    assert len(heard) == 1
    assert heard[0] == capture.trigger_timestamp
    monitor.stop()


def test_self_trigger_capture_carries_the_firmware_result(tmp_path):
    """The result packet is read before the readback (which rearms the ring
    and resets it) and rides on the capture for the shot pipeline."""
    radar = SelfTriggerRadar(_raw_dump())
    radar.result = SimpleNamespace(shot_id=3, verdict="valid", club_points=4, ball_points=9)
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start(armed=False)
    monitor.arm()
    radar.notices.append(b"Triggered\n")

    capture = monitor.capture_for_shot(None, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert capture.onboard_result is radar.result
    assert radar.result_reads == 1
    assert radar.read_started_at is not None
    monitor.stop()


def test_unreadable_firmware_result_never_costs_the_capture(tmp_path, caplog):
    radar = SelfTriggerRadar(_raw_dump())
    radar.result_error = RuntimeError("serial timeout")
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start(armed=False)
    monitor.arm()
    radar.notices.append(b"Triggered\n")

    with caplog.at_level(logging.WARNING):
        capture = monitor.capture_for_shot(None, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert capture.onboard_result is None
    assert any("Onboard result unreadable" in r.getMessage() for r in caplog.records)
    monitor.stop()


class TailRadar(SelfTriggerRadar):
    """The board as it is after a self-trigger: ready=0 until the tail has landed."""

    def __init__(self, raw: bytes, *, not_ready_reads: int):
        super().__init__(raw)
        self.not_ready_reads = not_ready_reads
        self.result_read_times: list[float] = []
        self.shot_line = "shot state=ball_track since=40 impact=40 source=range post=6"

    def shot_result(self):
        self.result_read_times.append(time.monotonic())
        self.result_reads += 1
        if self.result_reads <= self.not_ready_reads:
            return None
        return self.result

    def shot_status(self):
        return f"triggerLog shot\n{self.shot_line}\nDone\n"

    def read_dump(self):
        assert self.result_read_times, "the result is read before the readback"
        return super().read_dump()


def test_self_trigger_waits_for_the_board_to_reach_result(tmp_path, caplog):
    """2026-12-01: every self-triggered shot read ``triggerLog result`` within ms of
    the notice, during the post-impact tail, and got ready=0, so the kiosk had no
    onboard angles or club path. The read is now repeated until RESULT."""
    radar = TailRadar(_raw_dump(), not_ready_reads=3)
    radar.result = SimpleNamespace(shot_id=3, verdict="valid", club_points=4, ball_points=9)
    monitor = _started(tmp_path, radar, result_wait_s=1.0)

    with caplog.at_level(logging.INFO):
        capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture is not None and capture.valid
    assert capture.onboard_result is radar.result
    assert radar.result_reads == 4
    assert radar.read_started_at > radar.result_read_times[-1], "then the readback"
    assert any("4 reads" in r.getMessage() for r in caplog.records)


def test_the_wait_for_result_is_bounded_and_logs_the_machine(tmp_path, caplog):
    radar = TailRadar(_raw_dump(), not_ready_reads=10**6)
    monitor = _started(tmp_path, radar, result_wait_s=0.05)

    with caplog.at_level(logging.WARNING):
        started = time.monotonic()
        capture = _self_triggered_capture(monitor, radar)
        elapsed = time.monotonic() - started
    monitor.stop()

    assert capture is not None and capture.valid, "a missing result never costs the capture"
    assert capture.onboard_result is None
    assert radar.result_reads > 1
    assert elapsed < 0.5
    warning = next(r.getMessage() for r in caplog.records if "No onboard result" in r.getMessage())
    assert "after the trigger" in warning and "shot state=ball_track" in warning


def test_firmware_without_the_result_command_is_read_once(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    radar.result_error = UnsupportedCommand("IWR6843 firmware has no triggerLog result")
    monitor = _started(tmp_path, radar, result_wait_s=1.0)

    started = time.monotonic()
    capture = _self_triggered_capture(monitor, radar)
    elapsed = time.monotonic() - started
    monitor.stop()

    assert capture is not None and capture.onboard_result is None
    assert radar.result_reads == 1
    assert elapsed < 0.5


def test_a_gpio_edge_reads_the_result_once_without_waiting(tmp_path):
    """Without triggerCfg the board's shot machine never runs: nothing to wait for."""
    radar = TailRadar(_raw_dump(), not_ready_reads=10**6)
    monitor = _started(tmp_path, radar, self_trigger=False, result_wait_s=1.0)
    edge = time.time()
    assert monitor.notify_trigger(edge)
    capture = monitor.capture_for_shot(edge, timeout_s=2.0)
    monitor.stop()

    assert capture is not None and capture.onboard_result is None
    assert radar.result_reads == 1


def test_result_wait_covers_the_cfg_post_tail():
    """Twice the tail plus a margin: 15 post frames at 2 ms on the default profile."""
    summary = read_capture_config(DEFAULT_IWR6843_CONFIG)
    assert summary.post_frames == 15
    assert summary.post_stride == 1
    assert summary.post_tail_s == pytest.approx(0.030)
    assert onboard_result_wait_s(DEFAULT_IWR6843_CONFIG) == pytest.approx(0.160)
    assert onboard_result_wait_s(
        "config/iwr6843_l3dump_dense_54f2ms_32prebin_iq8.cfg"
    ) == pytest.approx(2 * 0.092 + 0.1)


def test_result_wait_falls_back_without_a_phased_plan(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    assert onboard_result_wait_s(config) == RESULT_WAIT_FALLBACK_S
    assert onboard_result_wait_s(tmp_path / "missing.cfg") == RESULT_WAIT_FALLBACK_S


def test_result_wait_must_not_be_negative(tmp_path):
    with pytest.raises(ValueError, match="result_wait_s"):
        _self_trigger_monitor(tmp_path, SelfTriggerRadar(_raw_dump()), result_wait_s=-1.0)


def test_sound_triggered_captures_carry_the_firmware_result(tmp_path):
    """The onboard result is the shot's angle source, so a GPIO edge reads it too."""
    radar = SelfTriggerRadar(_raw_dump())
    radar.result = SimpleNamespace(shot_id=3, verdict="valid", club_points=4, ball_points=9)
    monitor = _started(tmp_path, radar, self_trigger=False)
    edge = time.time()
    assert monitor.notify_trigger(edge)
    capture = monitor.capture_for_shot(edge, timeout_s=1.0)
    monitor.stop()

    assert capture is not None and capture.valid
    assert capture.onboard_result is radar.result
    assert radar.result_reads == 1


@pytest.mark.parametrize("self_trigger", [True, False])
def test_without_readback_the_result_is_the_whole_capture(tmp_path, self_trigger):
    """Not --debug: no l3track/l3sparse/l3dump traffic; the frozen ring is released."""
    radar = SelfTriggerRadar(_raw_dump())
    radar.result = SimpleNamespace(shot_id=3, verdict="valid", club_points=4, ball_points=9)
    radar.stats_replies = [FROZEN_STATS]
    monitor = _started(tmp_path, radar, self_trigger=self_trigger, readback=False)

    if self_trigger:
        capture = _self_triggered_capture(monitor, radar)
    else:
        edge = time.time()
        assert monitor.notify_trigger(edge)
        capture = monitor.capture_for_shot(edge, timeout_s=1.0)

    assert capture is not None
    assert capture.onboard_only
    assert capture.raw is None and capture.path is None and capture.error is None
    assert not capture.valid, "valid still means a complete dump"
    assert capture.onboard_result is radar.result
    assert radar.read_started_at is None, "no readback"
    assert _wait_until(lambda: radar.releases == 1)
    assert not list((tmp_path / "dumps").glob("*.l3dump"))
    monitor.stop()


def test_without_readback_and_without_a_result_the_capture_is_still_onboard_only(tmp_path):
    """No RESULT this shot (ready=0): nothing to read back either, so the shot has no angles."""
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _started(tmp_path, radar, readback=False)

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.onboard_only
    assert capture.onboard_result is None
    assert radar.read_started_at is None
    monitor.stop()


def test_readback_is_on_by_default_and_marks_nothing_onboard_only(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _started(tmp_path, radar)

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.valid and not capture.onboard_only
    assert radar.read_started_at is not None
    monitor.stop()


def test_full_capture_reads_the_whole_ring_even_with_the_firmware_tracker(tmp_path):
    """--debug: every sample, though trackCfg stays on for the onboard result."""
    radar = SelfTriggerRadar(_raw_dump())
    radar.read_tracked = lambda: pytest.fail("full capture must not read tracked cells")
    radar.read_sparse = lambda planner: pytest.fail("full capture must not read sparse cells")
    monitor = _started(tmp_path, radar, full_capture=True)
    monitor.onboard_tracking = True
    monitor.slice_planner = object()

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.valid
    assert radar.read_started_at is not None
    monitor.stop()


def test_full_capture_needs_the_readback(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    with pytest.raises(ValueError, match="full_capture needs the readback"):
        IWR6843CaptureMonitor(
            config_path=config,
            output_dir=tmp_path / "dumps",
            radar=FakeRadar(_raw_dump()),
            button_factory=FakeButton,
            full_capture=True,
            readback=False,
        )


def test_saving_dumps_needs_the_readback(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    with pytest.raises(ValueError, match="save_dumps needs the readback"):
        IWR6843CaptureMonitor(
            config_path=config,
            output_dir=tmp_path / "dumps",
            radar=FakeRadar(_raw_dump()),
            button_factory=FakeButton,
            save_dumps=True,
            readback=False,
        )


def test_self_trigger_config_is_sent_before_the_worker_owns_the_port(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start(armed=False)
    monitor.stop()

    assert radar.commands[0] == ("triggerCfg 12 6.0 1", threading.current_thread().name)


def test_measure_trigger_level_reads_p95_and_stops_if_the_probe_is_rejected():
    class _Radar:
        def __init__(self, reply: str):
            self.reply = reply
            self.commands: list[str] = []

        def cmd(self, line: str, window: float = 1.5) -> str:
            del window
            self.commands.append(line)
            if line == "stats":
                return "trig phase=tee-low tee=200000 latched=0 enabled=1\nDone\n"
            return self.reply

        def stats(self) -> str:
            return self.cmd("stats")

    clock = {"t": 0.0}
    radar = _Radar("Done\n")
    floor, level = measure_trigger_level(
        radar,
        14,
        clock=lambda: clock["t"],
        pause=lambda seconds: clock.__setitem__("t", clock["t"] + seconds),
    )

    assert radar.commands[0] == f"triggerCfg 14 {SELF_TRIGGER_DEFAULT_SNR} 1", (
        "the real arm, at the default snr"
    )
    assert floor == pytest.approx(200000.0)
    assert level == pytest.approx(SELF_TRIGGER_DEFAULT_SNR * 200000.0), "threshold = floor x snr"

    rejected = _Radar("Error: trigger power\n")
    with pytest.raises(RuntimeError, match="background probe rejected"):
        measure_trigger_level(rejected, 14, clock=lambda: 0.0, pause=lambda _seconds: None)


def test_rejected_self_trigger_config_fails_start_and_releases_the_radar(tmp_path):
    radar = SelfTriggerRadar(_raw_dump(), cmd_reply="Error: trigger bin\n")
    monitor = _self_trigger_monitor(tmp_path, radar)

    with pytest.raises(RuntimeError, match="self-trigger rejected"):
        monitor.start(armed=False)
    assert radar.closed
    assert "sensorStop" in radar.shutdown_events


def test_notice_while_disarmed_releases_the_ring_and_never_captures(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    heard = []
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.add_trigger_observer(heard.append)
    monitor.start(armed=False)
    radar.notices.append(b"Triggered\n")
    assert _wait_until(lambda: radar.releases == 1)

    monitor.arm()
    capture = monitor.capture_for_shot(None, timeout_s=0.2)

    assert capture is None
    assert heard == []
    assert radar.read_started_at is None
    monitor.stop()


class _FlakyReleaseRadar(SelfTriggerRadar):
    """Release fails ``failures`` times before succeeding."""

    def __init__(self, raw: bytes, failures: int):
        super().__init__(raw)
        self.failures = failures
        self.attempts = 0

    def release_sparse_freeze(self) -> None:
        self.attempts += 1
        if self.attempts <= self.failures:
            raise RuntimeError("l3sparse release timed out")
        self.releases += 1


def test_a_failed_release_is_retried_until_the_ring_rearms(tmp_path, monkeypatch):
    """One failed release must not leave the firmware frozen for the rest of the session."""
    monkeypatch.setattr(iwr_monitor, "_LISTENER_ERROR_BACKOFF_S", 0.0)
    radar = _FlakyReleaseRadar(_raw_dump(), failures=2)
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start(armed=False)
    radar.notices.append(b"Triggered\n")

    assert _wait_until(lambda: radar.releases == 1)
    assert radar.attempts == 3
    monitor.stop()


def test_a_rejected_notice_while_armed_releases_the_ring(tmp_path, monkeypatch):
    """A duplicate/busy rejection still froze the firmware; somebody must release it."""
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start()
    monkeypatch.setattr(monitor, "notify_trigger", lambda *_args, **_kwargs: False)
    radar.notices.append(b"Triggered\n")

    assert _wait_until(lambda: radar.releases == 1)
    assert radar.read_started_at is None
    monitor.stop()


def test_an_accepted_notice_is_not_released(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start()
    radar.notices.append(b"Triggered\n")

    capture = monitor.capture_for_shot(None, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert radar.releases == 0
    monitor.stop()


def test_notice_split_across_reads_still_triggers(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start()
    radar.notices.extend([b"Trig", b"gered\n"])

    capture = monitor.capture_for_shot(None, timeout_s=1.0)

    assert capture is not None and capture.valid
    monitor.stop()


def test_submitted_job_runs_on_the_capture_worker(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start()
    ran = []
    done = threading.Event()

    def job(job_radar):
        ran.append((job_radar, threading.current_thread().name))
        done.set()

    assert monitor.submit("probe", job)
    assert done.wait(1.0)
    assert ran == [(radar, "iwr6843-capture")]
    monitor.stop()


def test_submit_is_refused_when_the_monitor_is_not_running(tmp_path):
    monitor = _self_trigger_monitor(tmp_path, SelfTriggerRadar(_raw_dump()))

    assert monitor.submit("probe", lambda _radar: None) is False


def test_other_profile_turns_the_trigger_off_and_back_on_even_on_failure(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start()
    done = threading.Event()

    def job(_radar):
        try:
            monitor.run_on_other_profile(lambda _r: (_ for _ in ()).throw(OSError("retune")))
        finally:
            done.set()

    monitor.submit("late-window", job)
    assert done.wait(1.0)
    monitor.stop()

    lines = [line for line, _thread in radar.commands]
    assert lines == ["triggerCfg 12 6.0 1", SELF_TRIGGER_OFF_COMMAND, "triggerCfg 12 6.0 1"]


def test_trigger_during_a_serial_job_is_rejected(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=FakeRadar(_raw_dump()),
        button_factory=FakeButton,
    )
    monitor.start()
    started = threading.Event()
    release = threading.Event()

    def job(_radar):
        started.set()
        release.wait(1.0)

    monitor.submit("late-window", job)
    assert started.wait(1.0)
    try:
        assert monitor.notify_trigger(time.time()) is False
    finally:
        release.set()
    monitor.stop()


def test_job_waits_behind_an_in_flight_capture(tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    order = []

    class SlowRadar(FakeRadar):
        def read_dump(self):
            time.sleep(0.05)
            order.append("capture")
            return super().read_dump()

    monitor = IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=SlowRadar(_raw_dump()),
        button_factory=FakeButton,
    )
    monitor.start()
    done = threading.Event()
    assert monitor.notify_trigger(time.time())
    monitor.submit("late-window", lambda _radar: (order.append("job"), done.set()))

    assert done.wait(1.0)
    assert order == ["capture", "job"]
    monitor.stop()


def test_sparse_capture_carries_its_noise_floor(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    radar.sparse = SparseCapture(
        raw=_raw_dump(), noise_power=4.5, requested_cells=10, sent_cells=10
    )
    monitor = _self_trigger_monitor(tmp_path, radar, slice_planner=lambda _summary: None)
    monitor.start()
    radar.notices.append(b"Triggered\n")

    capture = monitor.capture_for_shot(None, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert capture.noise_power == 4.5
    assert radar.read_started_at is None
    monitor.stop()


def test_sparse_rejected_before_freeze_falls_back_to_full_dump(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    radar.sparse = None
    monitor = _self_trigger_monitor(tmp_path, radar, slice_planner=lambda _summary: None)
    monitor.start()
    radar.notices.append(b"Triggered\n")

    capture = monitor.capture_for_shot(None, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert capture.noise_power is None
    assert radar.read_started_at is not None
    monitor.stop()


def test_sparse_failure_after_freeze_is_a_capture_error_not_a_fallback(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    radar.sparse_error = TimeoutError("ILS1 packet incomplete")
    monitor = _self_trigger_monitor(tmp_path, radar, slice_planner=lambda _summary: None)
    monitor.start()
    radar.notices.append(b"Triggered\n")

    capture = monitor.capture_for_shot(None, timeout_s=1.0)

    assert capture is not None
    assert not capture.valid
    assert "ILS1" in capture.error
    assert radar.read_started_at is None
    monitor.stop()


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"tee_bin": -1, "snr": 6.0}, "bin"),
        ({"tee_bin": 3, "snr": 0.5}, "snr"),
        ({"tee_bin": 3, "snr": float("nan")}, "snr"),
    ],
)
def test_self_trigger_config_rejects_values_the_firmware_would_misread(kwargs, message):
    with pytest.raises(ValueError, match=message):
        SelfTriggerConfig(**kwargs)


def test_self_trigger_command_is_the_firmware_triggercfg_line():
    assert SelfTriggerConfig(tee_bin=14, snr=6.0).command == "triggerCfg 14 6.0 1"


# --- self_trigger_from_flags: the kiosk's and the calibration session's flags ---


def _from_flags(**overrides):
    values = {
        "enabled": True,
        "tee_from_front_m": 1.575,
        "config_path": DEFAULT_IWR6843_CONFIG,
        "flag": "--x-self-trigger",
    }
    values.update(overrides)
    return self_trigger_from_flags(**values)


def test_from_flags_is_off_without_the_switch():
    assert _from_flags(enabled=False) is None


def test_from_flags_names_every_stray_tuning_flag_with_the_callers_prefix():
    with pytest.raises(ValueError) as excinfo:
        _from_flags(enabled=False, bin_index=34, snr=2.0, offset_m=0.1)
    assert str(excinfo.value) == (
        "--x-self-trigger-bin, --x-self-trigger-snr, --x-self-trigger-offset-m "
        "requires --x-self-trigger"
    )


def test_from_flags_defaults_to_the_tape_bin_at_the_default_snr():
    config = _from_flags()
    assert config.tee_bin == self_trigger_bin(1.575, DEFAULT_IWR6843_CONFIG)
    assert config.aim.offset_m == 0.0
    assert config.snr == SELF_TRIGGER_DEFAULT_SNR


def test_from_flags_offset_moves_the_default_bin():
    assert _from_flags(offset_m=0.0).tee_bin == self_trigger_bin(
        1.575, DEFAULT_IWR6843_CONFIG, offset_m=0.0
    )


def test_from_flags_explicit_bin_and_snr_win():
    assert (_from_flags(bin_index=34, snr=4.5).tee_bin, _from_flags(snr=4.5).snr) == (34, 4.5)


def test_from_flags_refuses_an_offset_with_an_explicit_bin():
    with pytest.raises(ValueError, match="--x-self-trigger-offset-m.*--x-self-trigger-bin"):
        _from_flags(bin_index=34, offset_m=0.2)


def test_from_flags_refuses_an_explicit_bin_outside_the_first_window():
    with pytest.raises(ValueError, match="outside the first capture window"):
        _from_flags(bin_index=9)
    # Zero is the firmware's "off"; the on-line never sends it.
    assert SELF_TRIGGER_OFF_COMMAND == "triggerCfg 0 0 0"


def _cfg(tmp_path, *lines: str):
    path = tmp_path / "capture.cfg"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_capture_config_summary_reads_masks_and_first_window(tmp_path):
    path = _cfg(
        tmp_path,
        "chirpCfg 0 0 0 0 0 0 0 1",
        "chirpCfg 1 1 0 0 0 0 0 4",
        "phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1",
    )

    summary = read_capture_config(path)

    assert summary.chirp_tx_masks == ("1", "4")
    assert summary.first_window_start == 20
    assert summary.first_window_bins == 53
    assert tx_order_from_config(path) == "normal"


def test_tee_global_bin_is_the_absolute_fft_bin_inside_the_first_window(tmp_path):
    path = _cfg(tmp_path, "phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1")

    # 1.575 m / (6 m / 128) = bin 33.6 -> 34: global, not 34 - 20 = 14 as the
    # window offset. The firmware speaks global bins everywhere now.
    assert tee_global_bin(1.575, path) == 34


def test_self_trigger_bin_is_the_ball_bin_for_a_face_tape(tmp_path):
    """Stock tee 1.575 m from the front → array 1.602 m (27 mm behind the face)
    → ball bin 34; + the typical 0.03 m correction → watch 35 (34.82): no lead,
    no default offset."""
    from openflight.iwr6843.calibration import ARRAY_DEPTH_M
    from openflight.iwr6843.monitor import self_trigger_bin

    path = _cfg(tmp_path, "phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1")
    assert ARRAY_DEPTH_M == pytest.approx(0.027)
    assert self_trigger_bin(1.575, path) == 35
    assert self_trigger_bin(1.575, path, range_bias_m=0.066) == 36  # 36.22


@pytest.mark.parametrize("tee_m", [0.5, 4.0])
def test_tee_outside_the_first_window_is_an_error(tmp_path, tee_m):
    path = _cfg(tmp_path, "phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1")

    with pytest.raises(ValueError, match="outside the first capture window"):
        tee_global_bin(tee_m, path)


def test_tee_bin_needs_a_capture_window(tmp_path):
    with pytest.raises(ValueError, match="no phaseCaptureCfg"):
        tee_global_bin(1.5, _cfg(tmp_path, "sensorStart"))


def test_listener_serial_error_does_not_kill_the_worker(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    failures = {"left": 1}
    original = radar.wait_trigger_notice

    def flaky(pending=b""):
        if failures["left"]:
            failures["left"] -= 1
            raise OSError("device reports readiness to read but returned no data")
        return original(pending)

    radar.wait_trigger_notice = flaky
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start()
    radar.notices.append(b"Triggered\n")

    capture = monitor.capture_for_shot(None, timeout_s=2.0)

    assert capture is not None and capture.valid
    monitor.stop()


# --- read order: l3track, then l3sparse, then l3dump ------------------------

from openflight.iwr6843.sparse import OnboardTrack  # noqa: E402

_ONBOARD = OnboardTrack(True, 40, 960.0, 49.0, 0.2, 0.001, 0.03)


class SparseRadar(FakeRadar):
    """Records which read path the monitor took."""

    def __init__(self, raw: bytes, *, tracked=None, sparse=None):
        super().__init__(raw)
        self.tracked = tracked
        self.sparse = sparse
        self.calls = []

    def read_tracked(self):
        self.calls.append("l3track")
        if isinstance(self.tracked, Exception):
            raise self.tracked
        return self.tracked

    def read_sparse(self, planner):
        self.calls.append("l3sparse")
        assert callable(planner)
        if self.sparse is None:
            return None
        raw, noise = self.sparse
        return SparseCapture(raw=raw, noise_power=noise, requested_cells=1, sent_cells=1)

    def read_dump(self):
        self.calls.append("l3dump")
        return super().read_dump()


def _monitor(tmp_path, radar, *, onboard=True, planner=True):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    return IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=radar,
        button_factory=FakeButton,
        slice_planner=(lambda _summary: []) if planner else None,
        onboard_tracking=onboard,
    )


def test_firmware_tracked_cells_are_read_first(tmp_path):
    radar = SparseRadar(b"full", tracked=(b"tracked", 2.5, _ONBOARD), sparse=(b"sparse", 1.0))
    monitor = _monitor(tmp_path, radar)

    raw, noise, track = monitor._read_capture()  # pylint: disable=protected-access

    assert (raw, noise, track) == (b"tracked", 2.5, _ONBOARD)
    assert radar.calls == ["l3track"]


def test_old_firmware_turns_onboard_tracking_off_for_the_session(tmp_path):
    radar = SparseRadar(b"full", tracked=UnsupportedCommand("not recognized"), sparse=(b"s", 1.0))
    monitor = _monitor(tmp_path, radar)

    first = monitor._read_capture()  # pylint: disable=protected-access
    second = monitor._read_capture()  # pylint: disable=protected-access

    assert first == (b"s", 1.0, None) == second
    assert monitor.onboard_tracking is False
    assert radar.calls == ["l3track", "l3sparse", "l3sparse"]


def test_firmware_refusal_falls_back_to_host_planned_cells(tmp_path):
    """No trackCfg or IQ8 storage: try l3sparse, keep trying l3track later."""
    radar = SparseRadar(b"full", tracked=None, sparse=(b"s", 1.0))
    monitor = _monitor(tmp_path, radar)

    assert monitor._read_capture() == (b"s", 1.0, None)  # pylint: disable=protected-access
    assert monitor.onboard_tracking is True
    assert radar.calls == ["l3track", "l3sparse"]


def test_full_dump_is_the_last_resort(tmp_path):
    radar = SparseRadar(_raw_dump(), tracked=None, sparse=None)
    monitor = _monitor(tmp_path, radar)

    raw, noise, track = monitor._read_capture()  # pylint: disable=protected-access

    assert raw == _raw_dump() and noise is None and track is None
    assert radar.calls == ["l3track", "l3sparse", "l3dump"]


def test_onboard_tracking_off_skips_l3track(tmp_path):
    radar = SparseRadar(b"full", tracked=(b"t", 1.0, _ONBOARD), sparse=(b"s", 1.0))
    monitor = _monitor(tmp_path, radar, onboard=False)

    assert monitor._read_capture() == (b"s", 1.0, None)  # pylint: disable=protected-access
    assert radar.calls == ["l3sparse"]


def test_broken_track_stream_fails_the_capture_instead_of_falling_back(tmp_path):
    """After the firmware rearms, l3sparse would read a different window."""
    radar = SparseRadar(b"full", tracked=RuntimeError("l3track cell packet ended early"))
    monitor = _monitor(tmp_path, radar)
    monitor.start()

    edge = time.time()
    assert monitor.notify_trigger(edge)
    capture = monitor.capture_for_shot(edge, timeout_s=1.0)

    assert capture is not None and not capture.valid
    assert "ended early" in capture.error
    assert radar.calls == ["l3track"]
    monitor.stop()


def test_capture_carries_the_firmware_track(tmp_path):
    radar = SparseRadar(b"full", tracked=(_raw_dump(), 0.0, _ONBOARD))
    monitor = _monitor(tmp_path, radar)
    monitor.start()

    edge = time.time()
    assert monitor.notify_trigger(edge)
    capture = monitor.capture_for_shot(edge, timeout_s=1.0)

    assert capture is not None and capture.valid
    assert capture.onboard_track == _ONBOARD
    monitor.stop()


# Data UART rate for `l3dump` readback (firmware/iwr6843/l3_dump.c).
_DUMP_BAUD = 1_041_667
_DUMP_BYTES_PER_SECOND = _DUMP_BAUD / 10  # 8N1: 10 bits on the wire per byte
_MAX_CAPTURE_FRAMES = 64  # firmware L3_MAX_CAPTURE_FRAMES cap
# Raw IQ16 samples per frame: 3 TX x 12 loops x 4 RX x 53 bins x 2 B.
_RAW_FRAME_BYTES = 3 * 12 * 4 * 53 * 2
# On-the-wire overhead (see firmware/iwr6843/dump_format.h and l3_dump.c):
# l3_dump_header_t (20 B) + l3_temperature_report_t (24 B) once per dump,
# plus a 4 B per-frame descriptor and a 2 B per-frame IQ8 scale byte pair.
_DUMP_HEADER_BYTES = 20 + 24
_PER_FRAME_OVERHEAD_BYTES = 4 + 2
_REQUIRED_MARGIN_S = 2.0


def test_dump_fallback_timeout_covers_the_frame_cap():
    """The host's shot-matching deadline must outlast the slowest possible
    `l3dump` diagnostic fallback (the full 64-frame cap) with margin, so a
    future profile can't silently outgrow it."""
    default = (
        inspect.signature(IWR6843CaptureMonitor.capture_for_shot).parameters["timeout_s"].default
    )

    worst_case_bytes = _DUMP_HEADER_BYTES + _MAX_CAPTURE_FRAMES * (
        _RAW_FRAME_BYTES + _PER_FRAME_OVERHEAD_BYTES
    )
    worst_case_s = worst_case_bytes / _DUMP_BYTES_PER_SECOND

    assert default >= worst_case_s + _REQUIRED_MARGIN_S, (
        f"timeout {default}s leaves under {_REQUIRED_MARGIN_S}s over a "
        f"{worst_case_s:.2f}s worst-case {_MAX_CAPTURE_FRAMES}-frame dump"
    )


# --- cadence acceptance soak: stats parsing, no hardware ---------------------


def _load_cadence_soak():
    """Import the hardware-test script's parser without a serial port."""
    import importlib.util
    from pathlib import Path

    script_path = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "hardware-test"
        / "iwr6843_cadence_soak.py"
    )
    spec = importlib.util.spec_from_file_location("iwr6843_cadence_soak", script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cadence_soak_parses_firmware_stats():
    """The real `stats` line (firmware/iwr6843/l3_dump.c, l3_cli_stats),
    including the compound `plan=`/`used=` fields the regex partially
    matches -- those extra matches must not break parsing."""
    soak = _load_cadence_soak()

    line = (
        "frames=112345 wraps=0 active=1 calib=0x0 rf_faults=0 "
        "hwa_frames=112345 hwa_out=112345 hwa_rearms=112344 hwa_rearm_err=0 "
        "hwa_missed=10 freeze_req=0 freeze_done=0 freeze_to=0 "
        "format=iq8 plan=51pre/0post loops=12 used=100/200\n"
        "iq8_packed=112345 iq8_overrun=0 iq8_clipped=0 pending=0 pre_seen=112345 "
        "post_kept=0 post_seen=0 stride=1 iq8_edma_done=112345 iq8_edma_err=0 "
        "iq8_edma_wait=0 iq8_busy=0/1 iq8_scale=7\n"
    )
    stats = soak.parse_stats(line)

    assert stats["hwa_frames"] == 112345
    assert stats["hwa_missed"] == 10
    assert stats["iq8_overrun"] == 0
    assert stats["iq8_edma_err"] == 0


def test_cadence_soak_reports_rearm_latency_against_the_frame_period():
    soak = _load_cadence_soak()
    stats = soak.parse_stats("hwa_frames=10 rearm_last_us=120 rearm_max_us=310 rearm_timed=9\n")

    summary = soak.rearm_summary(stats, 0.002)

    assert summary == "rearm_last_us=120 rearm_max_us=310 (15.5% of the 2000 us frame) timed=9"


def test_cadence_soak_rearm_latency_is_optional_for_older_firmware():
    soak = _load_cadence_soak()

    assert soak.rearm_summary(soak.parse_stats("hwa_frames=10\n"), 0.003) is None


def test_cadence_soak_fails_closed_on_missing_field():
    """A firmware image that doesn't report a required counter (e.g. an
    older build without L3_IQ8_EDMA_PACK) must not be silently treated as
    zero missed/overrun/error counts."""
    soak = _load_cadence_soak()

    stats = soak.parse_stats("hwa_frames=100 hwa_missed=0\n")

    missing = [f for f in soak.REQUIRED_STAT_FIELDS if f not in stats]
    assert missing == ["iq8_overrun", "iq8_edma_err"]


def test_cadence_soak_frame_period_from_cfg(tmp_path):
    """Frame periodicity is read from the profile, not hardcoded -- the
    wide/iq16 default (3 ms) and dense/iq8 profile (2 ms) differ."""
    soak = _load_cadence_soak()
    cfg = tmp_path / "profile.cfg"
    cfg.write_text("dfeDataOutputMode 1\nframeCfg 0 2 12 0 3 1 0\nsensorStart\n")

    assert soak.frame_period_s(str(cfg)) == pytest.approx(0.003)


def test_cadence_soak_miss_rate_threshold_exceeds_baseline():
    """The pass/fail threshold must be a materiality band above the
    recorded baseline, not equal to it (any real miss would then fail)."""
    soak = _load_cadence_soak()

    assert soak.MAX_MISS_RATE > soak.BASELINE_MISS_RATE


def test_self_trigger_does_not_allocate_a_gpio(tmp_path):
    monitor = _self_trigger_monitor(tmp_path, SelfTriggerRadar(_raw_dump()))
    monitor._button_factory = lambda *a, **k: pytest.fail("self-trigger allocated GPIO")
    monitor.start()
    monitor.stop()


def test_tracker_configuration_precedes_trigger_and_listener(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start(armed=False, onboard_track_config="trackCfg 0.000135 0.046875 4 1 1.6")
    monitor.stop()
    assert [command for command, _ in radar.commands] == [
        "trackCfg 0.000135 0.046875 4 1 1.6",
        "triggerCfg 12 6.0 1",
    ]
    assert all(thread == threading.current_thread().name for _, thread in radar.commands)
    assert monitor.onboard_tracking


class TeeBandRadar(FakeRadar):
    """Records the config and the tee band in the order the monitor sends them."""

    def __init__(
        self,
        raw: bytes,
        band_error: Exception | None = None,
        band_supported: bool = True,
        cal_supported: bool = True,
    ):
        super().__init__(raw)
        self.events: list[tuple[str, object]] = []
        self.band_error = band_error
        self.band_supported = band_supported
        self.cal_supported = cal_supported

    def send_config(self, path: str, lines=None):
        super().send_config(path, lines)
        self.events.append(("config", path))

    def set_tee_band(self, bins: float) -> bool:
        self.events.append(("band", bins))
        if self.band_error is not None:
            raise self.band_error
        return self.band_supported

    def set_radar_cal(self, args):
        self.events.append(("cal", tuple(args)))
        return self.cal_supported

    def set_elements(self, phases, gains):
        self.events.append(("elem", tuple(phases)))
        return self.cal_supported

    def set_ball_fit_heights(self, radar_height_m, tee_ball_height_m):
        self.events.append(("fitGeom", (radar_height_m, tee_ball_height_m)))
        return self.cal_supported


def _tee_band_monitor(tmp_path, radar, **kwargs):
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    return IWR6843CaptureMonitor(
        config_path=config,
        output_dir=tmp_path / "dumps",
        radar=radar,
        button_factory=FakeButton,
        **kwargs,
    )


@pytest.mark.parametrize("bins", [6.0, 0.5, 64.0])
def test_tee_band_is_sent_after_the_config(tmp_path, bins):
    radar = TeeBandRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar, tee_band_bins=bins)

    monitor.start(armed=False)
    try:
        assert radar.events[:2] == [("config", str(tmp_path / "radar.cfg")), ("band", bins)]
    finally:
        monitor.stop()


def test_tee_band_off_is_still_sent_so_a_restart_clears_a_stale_band(tmp_path):
    """The firmware keeps the band across sensorStart: a Pi restarted without
    the flag must send 0, or the band a previous run set stays live."""
    radar = TeeBandRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar, tee_band_bins=0.0)

    monitor.start(armed=False)
    try:
        assert monitor.tee_band_bins == 0.0
        assert radar.events[:2] == [("config", str(tmp_path / "radar.cfg")), ("band", 0.0)]
    finally:
        monitor.stop()


def test_tee_band_off_on_older_firmware_is_logged_and_start_continues(tmp_path, caplog):
    radar = TeeBandRadar(_raw_dump(), band_supported=False)
    monitor = _tee_band_monitor(tmp_path, radar, tee_band_bins=0.0)

    with caplog.at_level(logging.INFO, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        assert monitor._running  # pylint: disable=protected-access
        assert any(
            r.levelno == logging.INFO and "tee band" in r.getMessage() for r in caplog.records
        )
    finally:
        monitor.stop()


@pytest.mark.parametrize("bins", [-0.5, -6.0, float("nan"), 64.5, float("inf")])
def test_tee_band_must_be_within_the_firmware_limits(tmp_path, bins):
    with pytest.raises(ValueError, match="tee band"):
        _tee_band_monitor(tmp_path, TeeBandRadar(_raw_dump()), tee_band_bins=bins)


def test_rejected_tee_band_stops_the_configured_sensor(tmp_path):
    radar = TeeBandRadar(_raw_dump(), band_error=RuntimeError("config rejected"))
    monitor = _tee_band_monitor(tmp_path, radar, tee_band_bins=6.0)

    with pytest.raises(RuntimeError, match="config rejected"):
        monitor.start(armed=False)

    assert radar.shutdown_events[0] == "sensorStop"
    assert radar.closed


def test_ball_snr_restores_the_firmware_default_when_unset(tmp_path):
    """The firmware keeps the ball snr across sensorStart: without the flag
    the Pi sends 0 so a stale value from a previous run is cleared."""
    radar = TeeBandRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar)

    monitor.start(armed=False)
    try:
        assert monitor.ball_snr is None
        assert radar.ball_snrs == [0.0]
    finally:
        monitor.stop()


def test_ball_snr_is_sent_when_set(tmp_path):
    radar = TeeBandRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar, ball_snr=4.5)

    monitor.start(armed=False)
    try:
        assert radar.ball_snrs == [4.5]
    finally:
        monitor.stop()


@pytest.mark.parametrize("snr", [0.0, 0.5, -1.0, float("nan"), float("inf")])
def test_ball_snr_must_be_at_least_the_floor(tmp_path, snr):
    with pytest.raises(ValueError, match="ball snr"):
        _tee_band_monitor(tmp_path, TeeBandRadar(_raw_dump()), ball_snr=snr)


def test_ball_snr_default_on_older_firmware_is_logged_and_start_continues(tmp_path, caplog):
    class OldRadar(TeeBandRadar):
        def set_ball_snr(self, snr: float) -> bool:
            self.ball_snrs.append(snr)
            return False

    radar = OldRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar)

    with caplog.at_level(logging.INFO, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        assert monitor._running  # pylint: disable=protected-access
        assert any("ball snr" in r.getMessage() for r in caplog.records)
    finally:
        monitor.stop()


# --- how strict the fire rules are (firmware 1.1.0, #491) ---------------------------
#
# Firmware 1.0.7 made both rules stricter. On a rig where that loses real shots
# the kiosk sends the board back to the rules before it, without another image.


def test_the_trigger_rules_are_left_to_the_firmware_by_default(tmp_path, caplog):
    """The firmware keeps both across sensorStart: without the flags the Pi asks
    for its defaults, so a value from a previous run is cleared."""
    radar = TeeBandRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar)

    with caplog.at_level(logging.INFO, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        assert radar.club_min_points == [None]
        assert radar.leave_confirms == [None]
        assert monitor.trigger_rules["minPoints"] == 4.0
        (record,) = [r for r in caplog.records if "Trigger rules in force" in r.getMessage()]
        assert record.levelno == logging.INFO
        assert "minPoints=4 confirmFrames=3 confirmHits=2" in record.getMessage()
    finally:
        monitor.stop()


def test_the_rules_before_1_0_7_are_sent_when_asked_for(tmp_path, caplog):
    radar = TeeBandRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar, club_min_points=3, leave_confirm=[0])

    with caplog.at_level(logging.INFO, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        assert radar.club_min_points == [3]
        assert radar.leave_confirms == [(0,)]
        (record,) = [r for r in caplog.records if "Trigger rules in force" in r.getMessage()]
        assert record.levelno == logging.WARNING
        assert "changed from the firmware's" in record.getMessage()
    finally:
        monitor.stop()


@pytest.mark.parametrize("points", [2, 9, 3.5, float("nan")])
def test_club_points_outside_what_the_board_takes_are_refused(tmp_path, points):
    with pytest.raises(ValueError, match="club points"):
        _tee_band_monitor(tmp_path, TeeBandRadar(_raw_dump()), club_min_points=points)


@pytest.mark.parametrize(
    "values", [[], [9], [1, 2], [3, 2, 0.1], [3, 2, 1.5, 101], [3, 2, 1, 4, 5]]
)
def test_a_leave_confirmation_the_board_would_refuse_is_refused(tmp_path, values):
    with pytest.raises(ValueError, match="leave confirmation"):
        _tee_band_monitor(tmp_path, TeeBandRadar(_raw_dump()), leave_confirm=values)


def test_firmware_without_the_rule_settings_is_logged_and_start_continues(tmp_path, caplog):
    class OldRadar(TeeBandRadar):
        def set_club_min_points(self, points) -> bool:
            return False

        def set_leave_confirm(self, values) -> bool:
            return False

        def trigger_rules(self):
            raise AssertionError("not read on firmware that refused the settings")

    monitor = _tee_band_monitor(tmp_path, OldRadar(_raw_dump()))

    with caplog.at_level(logging.INFO, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        assert monitor._running  # pylint: disable=protected-access
        assert monitor.trigger_rules == {}
        assert any("cannot change its trigger rules" in r.getMessage() for r in caplog.records)
    finally:
        monitor.stop()


def test_rules_the_board_cannot_report_do_not_stop_the_start(tmp_path, caplog):
    class MuteRadar(TeeBandRadar):
        def trigger_rules(self):
            raise RuntimeError("no reply")

    monitor = _tee_band_monitor(tmp_path, MuteRadar(_raw_dump()))

    with caplog.at_level(logging.WARNING, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        assert monitor._running  # pylint: disable=protected-access
        assert monitor.trigger_rules == {}
        assert any("in force unreadable" in r.getMessage() for r in caplog.records)
    finally:
        monitor.stop()


def test_tee_band_is_on_at_the_firmware_default_width_by_default(tmp_path):
    radar = TeeBandRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar)

    monitor.start(armed=False)
    try:
        assert TEE_BAND_DEFAULT_BINS == 6.0
        assert radar.events[1] == ("band", TEE_BAND_DEFAULT_BINS)
    finally:
        monitor.stop()


def test_board_calibration_is_sent_after_band_and_ball_snr_before_the_trigger(tmp_path):
    radar = TeeBandRadar(_raw_dump())
    board = BoardCalibration.from_file("config/iwr6843_calibration_reference.json")
    monitor = _tee_band_monitor(tmp_path, radar, board_calibration=board)
    monitor.start(armed=False)
    try:
        kinds = [kind for kind, _ in radar.events]
        assert kinds.index("band") < kinds.index("cal") < kinds.index("elem")
        assert radar.events[kinds.index("cal")][1] == board.cal_args
        assert monitor.calibration_applied is True
    finally:
        monitor.stop()


def test_no_calibration_sends_identity_so_a_restart_clears_it(tmp_path):
    radar = TeeBandRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar)
    monitor.start(armed=False)
    try:
        cal = next(args for kind, args in radar.events if kind == "cal")
        assert cal == BoardCalibration.identity().cal_args
    finally:
        monitor.stop()


def test_old_firmware_refusing_a_real_calibration_warns_doubts_and_continues(tmp_path, caplog):
    radar = TeeBandRadar(_raw_dump(), cal_supported=False)
    board = BoardCalibration.from_file("config/iwr6843_calibration_reference.json")
    monitor = _tee_band_monitor(tmp_path, radar, board_calibration=board)
    with caplog.at_level(logging.WARNING, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        assert monitor._running  # pylint: disable=protected-access
        assert monitor.calibration_applied is False
        assert any("calibration" in r.getMessage() for r in caplog.records)
    finally:
        monitor.stop()


def test_old_firmware_refusing_identity_is_not_a_warning_or_a_doubt(tmp_path, caplog):
    radar = TeeBandRadar(_raw_dump(), cal_supported=False)
    monitor = _tee_band_monitor(tmp_path, radar)
    with caplog.at_level(logging.WARNING, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        assert monitor.calibration_applied is True
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    finally:
        monitor.stop()


class _FakePacket:
    """Stands in for a ShotResultPacket: records whether it was doubted."""

    shot_id = 1
    verdict = "ok"
    club_points = 0
    ball_points = 0
    doubted = False

    def with_onboard_angles_doubted(self):
        doubted = _FakePacket()
        doubted.doubted = True
        return doubted


@pytest.mark.parametrize("applied, doubted", [(True, False), (False, True)])
def test_onboard_result_is_doubted_only_when_the_board_is_uncalibrated(tmp_path, applied, doubted):
    radar = TeeBandRadar(_raw_dump())
    radar.shot_result = _FakePacket
    monitor = _tee_band_monitor(tmp_path, radar)
    monitor.calibration_applied = applied
    result = monitor._read_onboard_result(time.time())  # pylint: disable=protected-access
    assert result.doubted is doubted


# --- every capture ends with the board armed ------------------------------------
#
# 2026-09-30 17:43: a self-trigger fired, l3dump answered 18 bytes, the capture
# failed, and nothing released or restarted the board: it sat frozen and none
# of the next swings fired. After every capture the worker checks the board
# (``stats``: a capture running, the self-trigger not latched) and rearms it:
# l3release, else the radar restarted as start() configured it, retried until
# it runs.


def _started(tmp_path, radar, *, self_trigger=True, **kwargs) -> IWR6843CaptureMonitor:
    if self_trigger:
        monitor = _self_trigger_monitor(tmp_path, radar, **kwargs)
        monitor.start(armed=False)
    else:
        config = tmp_path / "radar.cfg"
        config.write_text("sensorStart\n", encoding="utf-8")
        monitor = IWR6843CaptureMonitor(
            config_path=config,
            output_dir=tmp_path / "dumps",
            radar=radar,
            button_factory=FakeButton,
            **kwargs,
        )
        monitor.start(armed=False)
    monitor.arm()
    return monitor


def _self_triggered_capture(monitor, radar):
    radar.notices.append(b"Triggered\n")
    return monitor.capture_for_shot(None, timeout_s=1.0)


def test_a_failed_dump_releases_the_frozen_ring(tmp_path):
    radar = SelfTriggerRadar(b"x" * 18)
    radar.stats_replies = [FROZEN_STATS]
    monitor = _started(tmp_path, radar)

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and not capture.valid
    assert "short IWR6843 dump" in capture.error
    assert _wait_until(lambda: radar.releases == 1)
    assert len(radar.configs) == 1, "released, not restarted"
    monitor.stop()


def test_a_board_that_refuses_the_release_is_restarted_as_it_was_started(tmp_path):
    """Stopped and not latched, l3release refuses: the whole start-up runs again
    (config, band, ball snr, calibration, triggerCfg) on the worker thread."""
    radar = SelfTriggerRadar(b"x" * 18)
    radar.stats_replies = [STOPPED_STATS]
    radar.release_error = RuntimeError("IWR6843 did not release the frozen ring: Error")
    monitor = _started(tmp_path, radar)

    _self_triggered_capture(monitor, radar)

    assert _wait_until(lambda: len(radar.configs) == 2)
    assert _wait_until(
        lambda: len([c for c, _t in radar.commands if c.startswith("triggerCfg")]) == 2
    )
    arms = [thread for line, thread in radar.commands if line == "triggerCfg 12 6.0 1"]
    assert arms[1] == "iwr6843-capture", "the worker owns the port after start"
    assert radar.ball_snrs == [0.0, 0.0]
    monitor.stop()


def test_restart_hooks_run_after_a_restart(tmp_path):
    """What the server sets after start (the ball detector's ball cfg) is set again."""
    radar = SelfTriggerRadar(b"x" * 18)
    radar.stats_replies = [STOPPED_STATS]
    radar.release_error = RuntimeError("refused")
    monitor = _self_trigger_monitor(tmp_path, radar)
    hooked = []
    monitor.add_restart_hook(hooked.append)
    monitor.start(armed=False)
    monitor.arm()

    _self_triggered_capture(monitor, radar)

    assert _wait_until(lambda: hooked == [radar])
    monitor.stop()


def test_a_capture_that_left_the_board_armed_is_not_disturbed(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    monitor = _started(tmp_path, radar)

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.valid
    assert _wait_until(lambda: radar.stats_reads >= 1), "checked"
    time.sleep(0.05)
    assert radar.releases == 0 and len(radar.configs) == 1
    monitor.stop()


def test_unreadable_stats_count_as_not_armed(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    radar.stats_replies = [RuntimeError("serial timeout")]
    monitor = _started(tmp_path, radar)

    _self_triggered_capture(monitor, radar)

    assert _wait_until(lambda: radar.releases == 1)
    monitor.stop()


def test_a_failing_restart_is_retried_until_the_board_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(iwr_monitor, "_REARM_RETRY_BACKOFF_S", 0.0)
    radar = SelfTriggerRadar(b"x" * 18)
    radar.stats_replies = [STOPPED_STATS]
    radar.release_error = RuntimeError("refused")
    monitor = _started(tmp_path, radar)
    radar.config_errors = [RuntimeError("config rejected"), RuntimeError("config rejected")]

    _self_triggered_capture(monitor, radar)

    assert _wait_until(lambda: len(radar.configs) == 2)
    assert radar.config_errors == []
    monitor.stop()


def test_a_failed_gpio_capture_rearms_the_board_too(tmp_path):
    """Sound-triggered, a failed l3dump can leave the capture stopped as well."""
    radar = FakeRadar(_raw_dump(), error=RuntimeError("IWR6843 dump stalled"))
    radar.stats_replies = [STOPPED_STATS]
    radar.release_error = RuntimeError("refused")
    monitor = _started(tmp_path, radar, self_trigger=False)
    edge = time.time()
    assert monitor.notify_trigger(edge)

    capture = monitor.capture_for_shot(edge, timeout_s=1.0)

    assert capture is not None and not capture.valid
    assert _wait_until(lambda: len(radar.configs) == 2)
    monitor.stop()


def test_an_edge_while_the_board_is_being_rearmed_is_rejected_as_busy(tmp_path):
    release = threading.Event()

    class SlowRestart(FakeRadar):
        def send_config(self, path: str, lines=None):
            if self.configs:  # the restart, not the start
                release.wait(timeout=1.0)
            super().send_config(path, lines)

    radar = SlowRestart(_raw_dump(), error=RuntimeError("stalled"))
    radar.stats_replies = [STOPPED_STATS]
    radar.release_error = RuntimeError("refused")
    monitor = _started(tmp_path, radar, self_trigger=False)
    assert monitor.notify_trigger(time.time())
    try:
        assert _wait_until(lambda: monitor._rearming)  # pylint: disable=protected-access
        assert monitor.notify_trigger(time.time() + 1.0) is False
    finally:
        release.set()
    assert _wait_until(lambda: len(radar.configs) == 2)
    monitor.stop()


# --- ready again (#474) -----------------------------------------------------------
#
# A --debug readback takes 7-9 s in which the board sees no swing, and nothing
# told the golfer when it was over (studio session, 2026-12-25). The worker
# tells its ready observers, with the capture, once the board is armed again.


def test_ready_observers_hear_of_a_capture_once_the_board_is_checked(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    ready = []
    monitor = _started(
        tmp_path,
        radar,
        ready_observers=[lambda capture: ready.append((capture, radar.stats_reads))],
    )

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.valid
    assert _wait_until(lambda: len(ready) == 1)
    assert ready == [(capture, 1)], "told after the armed check, with the capture"
    monitor.stop()


def test_a_failed_readback_is_ready_only_after_the_rearm(tmp_path):
    """A trigger that gave no usable dump blinds the board just as long."""
    radar = SelfTriggerRadar(b"x" * 18)
    radar.stats_replies = [FROZEN_STATS]
    ready = []
    monitor = _started(
        tmp_path, radar, ready_observers=[lambda capture: ready.append((capture, radar.releases))]
    )

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and not capture.valid
    assert _wait_until(lambda: len(ready) == 1)
    assert ready == [(capture, 1)], "the ring was released first"
    monitor.stop()


def test_a_capture_without_readback_is_reported_ready_too(tmp_path):
    """The monitor reports every capture; who listens decides what to do with it."""
    radar = SelfTriggerRadar(_raw_dump())
    ready = []
    monitor = _started(tmp_path, radar, readback=False, ready_observers=[ready.append])

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.onboard_only
    assert _wait_until(lambda: ready == [capture])
    monitor.stop()


def test_a_failing_ready_observer_costs_neither_the_others_nor_the_next_capture(tmp_path, caplog):
    def failing(_capture):
        raise RuntimeError("socket closed")

    radar = SelfTriggerRadar(_raw_dump())
    ready = []
    monitor = _started(tmp_path, radar, ready_observers=[failing, ready.append])

    with caplog.at_level(logging.WARNING, logger="openflight.iwr6843.monitor"):
        first = _self_triggered_capture(monitor, radar)
        assert _wait_until(lambda: ready == [first])
        # Past the 0.1 s in which a second edge counts as ringing.
        time.sleep(0.12)
        second = _self_triggered_capture(monitor, radar)

    assert second is not None and second.sequence == first.sequence + 1
    assert _wait_until(lambda: ready == [first, second])
    assert "Ready observer failed" in caplog.text
    monitor.stop()


def test_a_monitor_stopped_before_the_board_ran_again_is_not_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(iwr_monitor, "_REARM_RETRY_BACKOFF_S", 0.0)

    class NeverRestarts(SelfTriggerRadar):
        def send_config(self, path: str, lines=None):
            if self.configs:  # the restart, not the start
                raise RuntimeError("config rejected")
            super().send_config(path, lines)

    radar = NeverRestarts(b"x" * 18)
    radar.stats_replies = [STOPPED_STATS]
    radar.release_error = RuntimeError("refused")
    ready = []
    monitor = _started(tmp_path, radar, ready_observers=[ready.append])

    _self_triggered_capture(monitor, radar)
    assert _wait_until(lambda: monitor._rearming)  # pylint: disable=protected-access
    monitor.stop()

    assert ready == []


# --- the no-ball veto (2026-10-01) ------------------------------------------------
#
# Raking a ball onto the tee or a waggle fired the self-trigger 8 times in 10 on
# 2026-10-01; each cost a ~7 s readback with no ball in it. With veto_no_ball the
# board's own result decides: no ball flight, no readback, the ring is released.
# It is off by default until the ball search finds the ball reliably (it missed
# 26 of 39 labelled shots in replay that day).


class _ResultPacket:
    """Stands in for a ShotResultPacket with or without a ball flight."""

    shot_id = 4
    verdict = "partial"
    club_points = 6

    def __init__(self, ball_flight: bool):
        self.ball_flight = ball_flight
        self.ball_points = 6 if ball_flight else 0

    def with_onboard_angles_doubted(self):
        return self


def _vetoing(tmp_path, radar, **kwargs) -> IWR6843CaptureMonitor:
    radar.stats_replies = [FROZEN_STATS]
    return _started(tmp_path, radar, veto_no_ball=True, **kwargs)


def test_veto_no_ball_is_off_by_default(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    radar.result = _ResultPacket(ball_flight=False)
    monitor = _started(tmp_path, radar)

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.valid and not capture.vetoed
    assert radar.read_started_at is not None
    monitor.stop()


def test_a_result_without_a_ball_flight_skips_the_readback_and_releases(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    radar.result = _ResultPacket(ball_flight=False)
    monitor = _vetoing(tmp_path, radar, save_dumps=True)

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.vetoed
    assert not capture.valid and capture.raw is None and capture.path is None
    assert capture.error == "vetoed: no ball flight"
    assert capture.onboard_result is radar.result
    assert radar.read_started_at is None, "no readback"
    assert _wait_until(lambda: radar.releases == 1)
    assert not list((tmp_path / "dumps").glob("*.l3dump")), "nothing saved"
    monitor.stop()


def test_a_result_with_a_ball_flight_is_read_back(tmp_path):
    radar = SelfTriggerRadar(_raw_dump())
    radar.result = _ResultPacket(ball_flight=True)
    monitor = _vetoing(tmp_path, radar)

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.valid and not capture.vetoed
    assert radar.read_started_at is not None
    monitor.stop()


@pytest.mark.parametrize("why", ["not_ready", "unreadable"])
def test_without_a_result_the_veto_keeps_the_capture(tmp_path, why):
    """No RESULT yet, or a packet the host cannot read: fail safe, read it back."""
    radar = SelfTriggerRadar(_raw_dump())
    if why == "unreadable":
        radar.result_error = RuntimeError("triggerLog result timed out")
    monitor = _vetoing(tmp_path, radar)

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.valid and not capture.vetoed
    monitor.stop()


def test_the_veto_needs_the_self_trigger(tmp_path):
    """Sound-triggered captures read no onboard result, so nothing could veto them."""
    config = tmp_path / "radar.cfg"
    config.write_text("sensorStart\n", encoding="utf-8")
    with pytest.raises(ValueError, match="veto_no_ball needs the self-trigger"):
        IWR6843CaptureMonitor(
            config_path=config,
            output_dir=tmp_path / "dumps",
            radar=FakeRadar(_raw_dump()),
            button_factory=FakeButton,
            veto_no_ball=True,
        )


def _measured_board(radar_height_m=0.0525, tee_ball_height_m=0.061):
    from dataclasses import replace

    from openflight.iwr6843.board_calibration import BoardCalibration

    return replace(
        BoardCalibration.identity(),
        radar_height_m=radar_height_m,
        tee_ball_height_m=tee_ball_height_m,
    )


def test_the_ball_fit_heights_go_to_the_board_with_the_calibration(tmp_path):
    """firmware 1.0.5: the measured heights replace the ball fit's 0.152 / 0.04 m
    defaults, sent next to trackCfg cal (before triggerCfg copies them in)."""
    radar = TeeBandRadar(_raw_dump())
    monitor = _tee_band_monitor(tmp_path, radar, board_calibration=_measured_board())

    monitor.start(armed=False)
    try:
        kinds = [kind for kind, _ in radar.events]
        assert ("fitGeom", (0.0525, 0.061)) in radar.events
        assert kinds.index("cal") < kinds.index("fitGeom")
    finally:
        monitor.stop()


def test_ball_fit_heights_on_firmware_before_1_0_5_warn_and_start_continues(tmp_path, caplog):
    radar = TeeBandRadar(_raw_dump(), cal_supported=False)
    monitor = _tee_band_monitor(tmp_path, radar, board_calibration=_measured_board())

    with caplog.at_level(logging.WARNING, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        assert monitor._running  # pylint: disable=protected-access
        assert any(
            "fitGeom" in r.getMessage() and "0.152" in r.getMessage() for r in caplog.records
        )
    finally:
        monitor.stop()


# --- the required firmware: fire records and fitGeom (1.0.5, #387), the aim (1.0.6, #386),
# --- the trigger rules (1.0.7, #426) ---------------------------------------------------


def _version(text):
    return FirmwareVersion(version=text, git="abc123", variant="hybrid-cadence", built="x")


def _firmware_warnings(tmp_path, caplog, version) -> list[str]:
    caplog.clear()
    radar = SelfTriggerRadar(_raw_dump())
    radar.version_reply = _version(version)
    monitor = _self_trigger_monitor(tmp_path, radar)
    with caplog.at_level(logging.WARNING, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
    try:
        return [
            r.getMessage()
            for r in caplog.records
            if r.levelno >= logging.WARNING and "older than" in r.getMessage()
        ]
    finally:
        monitor.stop()


def test_the_required_firmware_is_the_release_firmware_version_names():
    """The kiosk asks for the image firmware/releases/ ships, never one not built."""
    version = (Path(__file__).parents[1] / "firmware" / "VERSION").read_text().strip()
    assert str(iwr_monitor.REQUIRED_FIRMWARE) == version


@pytest.mark.parametrize("version", ["1.0.5", "1.0.4", "1.0.2", "0.9.9"])
def test_firmware_before_1_0_6_is_told_to_flash(tmp_path, caplog, version):
    (message,) = _firmware_warnings(tmp_path, caplog, version)
    assert version in message and "openflight_iwr6843_v1.1.1.bin" in message
    assert "no follow lead and no aim in the fire record" in message


def test_firmware_1_0_6_is_told_about_the_trigger_rules_only(tmp_path, caplog):
    """1.0.6 runs, with the rules that fired in the backswing and early (#426)."""
    (message,) = _firmware_warnings(tmp_path, caplog, "1.0.6")
    assert "1.0.6" in message and "openflight_iwr6843_v1.1.1.bin" in message
    assert "fires on three club points and on a ball it has not seen again" in message
    assert "follow lead" not in message


def test_the_required_firmware_is_the_release_in_the_repo():
    """REQUIRED_FIRMWARE moves with firmware/VERSION and its shipped image."""
    root = Path(__file__).parents[1] / "firmware"
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    assert str(iwr_monitor.REQUIRED_FIRMWARE) == version == "1.1.1"
    assert (root / "releases" / f"openflight_iwr6843_v{version}.bin").is_file()


def test_a_feature_past_the_required_firmware_is_not_asked_for(tmp_path, caplog, monkeypatch):
    """A feature listed for a later version is not named until REQUIRED_FIRMWARE says it."""
    monkeypatch.setattr(iwr_monitor, "REQUIRED_FIRMWARE", iwr_monitor.FIRMWARE_FEATURES[-5][0])
    (message,) = _firmware_warnings(tmp_path, caplog, "1.0.4")
    assert "follow lead" not in message and "three club points" not in message


def test_the_warning_names_every_feature_up_to_the_required_one(tmp_path, caplog):
    """With REQUIRED_FIRMWARE at 1.1.1, a 1.0.5 board is told about the aim, the
    trigger rules and their settings, not about what it already has."""
    assert iwr_monitor.REQUIRED_FIRMWARE == iwr_monitor.FIRMWARE_FEATURES[-1][0]
    (message,) = _firmware_warnings(tmp_path, caplog, "1.0.5")
    assert "openflight_iwr6843_v1.1.1.bin" in message
    assert "no follow lead and no aim in the fire record" in message
    assert "three club points" in message
    assert "cannot be relaxed from the kiosk" in message
    assert "scrambled channels" in message
    assert "fitGeom" not in message
    (older,) = _firmware_warnings(tmp_path, caplog, "1.0.4")
    assert "no fire record in the dumps" in older and "no follow lead" in older


def test_firmware_1_1_0_is_told_about_the_angles_only(tmp_path, caplog):
    """1.1.0 has every rule and setting; its angle estimate was miscompiled."""
    (message,) = _firmware_warnings(tmp_path, caplog, "1.1.0")
    assert "1.1.0" in message and "openflight_iwr6843_v1.1.1.bin" in message
    assert "scrambled channels" in message
    assert "cannot be relaxed from the kiosk" not in message


def test_firmware_1_0_7_is_told_about_the_rule_settings(tmp_path, caplog):
    """1.0.7 runs the current rules; it cannot be sent back to the ones before (#491)."""
    (message,) = _firmware_warnings(tmp_path, caplog, "1.0.7")
    assert "1.0.7" in message and "openflight_iwr6843_v1.1.1.bin" in message
    assert "cannot be relaxed from the kiosk" in message
    assert "three club points" not in message


@pytest.mark.parametrize("version", ["1.1.1", "1.1.2", "1.2.3", "2.0.0", "dev-build"])
def test_the_required_firmware_or_later_or_unparseable_is_not_told_to_flash(
    tmp_path, caplog, version
):
    assert not _firmware_warnings(tmp_path, caplog, version)


def _fire_dump(record):
    from openflight.iwr6843 import dump as d

    cube = np.zeros((2, 4, 4, 8), dtype=complex)
    return pack_dump(
        cube,
        n_tx=2,
        version=d.DUMP_VERSION_FIRE,
        frame_period_us=6000,
        temperature_report={key: 40 for key in d.TEMP_REPORT_KEYS},
        clutter_map={"first_bin": 20, "count": 0, "updates": 0, "avg": (), "dev": (), "seen": ()},
        fire_record=record,
    )


def _fire():
    return {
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
        "band": None,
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
        "max_stat": [100.0],
        "points": [],
    }


def test_a_capture_carries_the_dumps_fire_record(tmp_path):
    """Why it fired, from the board's own record, rides on the capture to the session log."""
    radar = SelfTriggerRadar(_fire_dump(_fire()))
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start(armed=False)
    monitor.arm()
    try:
        radar.notices.append(b"Triggered\n")
        capture = monitor.capture_for_shot(None, timeout_s=1.0)
        assert capture is not None and capture.valid
        assert capture.fire_record["valid"] is True
        assert capture.fire_record["dest_bin"] == 36
    finally:
        monitor.stop()


@pytest.mark.parametrize("raw", ["old", "cleared"])
def test_a_capture_without_a_fire_record_has_none(tmp_path, raw):
    """An older dump, or a cleared record (no fire since the rearm)."""
    radar = SelfTriggerRadar(_raw_dump() if raw == "old" else _fire_dump(None))
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start(armed=False)
    monitor.arm()
    try:
        radar.notices.append(b"Triggered\n")
        capture = monitor.capture_for_shot(None, timeout_s=1.0)
        assert capture is not None
        assert capture.fire_record is None
    finally:
        monitor.stop()


# --- the board's no-ball verdict (#425) -------------------------------------------------


class OutwardRadar(TailRadar):
    """The board after a self-trigger with ``triggerLog outward``: the verdict
    is asked after the result and before the readback."""

    def __init__(self, raw: bytes, *, verdicts):
        super().__init__(raw, not_ready_reads=0)
        self.result = SimpleNamespace(shot_id=3, verdict="valid", club_points=4, ball_points=9)
        self.verdicts = list(verdicts)
        self.outward_times: list[float] = []

    def outward_verdict(self):
        self.outward_times.append(time.monotonic())
        answer = self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def read_dump(self):
        self.read_started_at = time.monotonic()
        return super().read_dump()


_READY = OutwardVerdict(ready=True, no_ball=True, score_db=1.2, shot_id=3, cost_us=41000)


def test_the_no_ball_verdict_is_read_after_the_result_and_before_the_readback(tmp_path):
    radar = OutwardRadar(_raw_dump(), verdicts=[_READY])
    monitor = _started(tmp_path, radar, result_wait_s=1.0)
    capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture is not None and capture.valid
    assert capture.outward is _READY
    assert radar.result_read_times[-1] < radar.outward_times[0] < radar.read_started_at


def test_the_verdict_waits_for_the_freeze_to_land(tmp_path):
    waiting = OutwardVerdict(ready=False, why="freeze")
    radar = OutwardRadar(_raw_dump(), verdicts=[waiting, waiting, _READY])
    monitor = _started(tmp_path, radar, result_wait_s=1.0)
    capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture.outward is _READY
    assert len(radar.outward_times) == 3


def test_a_verdict_that_never_gets_ready_is_bounded_and_kept_as_not_ready(tmp_path):
    waiting = OutwardVerdict(ready=False, why="freeze")
    radar = OutwardRadar(_raw_dump(), verdicts=[waiting])
    monitor = _started(tmp_path, radar, result_wait_s=1.0)
    started = time.monotonic()
    capture = _self_triggered_capture(monitor, radar)
    elapsed = time.monotonic() - started
    monitor.stop()

    assert capture is not None and capture.valid, "a missing verdict never costs the capture"
    assert capture.outward is waiting
    assert elapsed < iwr_monitor._OUTWARD_WAIT_S + 0.5


def test_a_not_ready_reason_other_than_the_freeze_is_not_retried(tmp_path):
    radar = OutwardRadar(_raw_dump(), verdicts=[OutwardVerdict(ready=False, why="iq8")])
    monitor = _started(tmp_path, radar, result_wait_s=1.0)
    capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture.outward.why == "iq8" and len(radar.outward_times) == 1


def test_an_image_without_the_verdict_is_asked_once(tmp_path):
    radar = OutwardRadar(
        _raw_dump(), verdicts=[UnsupportedCommand("IWR6843 firmware has no triggerLog outward")]
    )
    monitor = _started(tmp_path, radar, result_wait_s=1.0)
    capture = _self_triggered_capture(monitor, radar)
    assert capture is not None and capture.valid and capture.outward is None
    assert monitor.outward_supported is False
    capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert len(radar.outward_times) == 1


def test_an_unreadable_verdict_is_logged_and_the_capture_kept(tmp_path, caplog):
    radar = OutwardRadar(_raw_dump(), verdicts=[RuntimeError("serial timeout")])
    monitor = _started(tmp_path, radar, result_wait_s=1.0)
    with caplog.at_level(logging.WARNING):
        capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture is not None and capture.valid and capture.outward is None
    assert monitor.outward_supported is True, "a glitch is not an old image"
    assert any("No-ball verdict unreadable" in r.getMessage() for r in caplog.records)


def test_no_result_no_verdict(tmp_path):
    radar = OutwardRadar(_raw_dump(), verdicts=[_READY])
    radar.result = None
    monitor = _started(tmp_path, radar, result_wait_s=0.02)
    capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture is not None and capture.outward is None
    assert radar.outward_times == []


# --- the board's ball search at RESULT (#389) --------------------------------------------
#
# "triggerLog outward" may give the shot another ball track: its reply then says
# launch=1, and the result the kiosk read before it is the live tracker's, not
# the shot's.

_REPLACED = OutwardVerdict(
    ready=True,
    no_ball=False,
    score_db=9.1,
    shot_id=3,
    cost_us=52000,
    line_why="adopt",
    line_points=14,
    line_coherent=13,
    line_speed_mps=48.2,
    launch_replaced=True,
)


class BallSearchRadar(OutwardRadar):
    """The board's result is another once its ball search has adopted the line."""

    def __init__(self, raw: bytes, *, verdicts, after):
        super().__init__(raw, verdicts=verdicts)
        self.before = self.result
        self.after = after

    def outward_verdict(self):
        verdict = super().outward_verdict()
        if getattr(verdict, "launch_replaced", False):
            self.result = self.after
        return verdict

    def shot_result(self):
        result = super().shot_result()
        if isinstance(result, Exception):
            raise result
        return result


def _line_result():
    return SimpleNamespace(shot_id=3, verdict="valid", club_points=4, ball_points=13)


def test_the_result_is_read_again_when_the_board_replaced_the_launch(tmp_path, caplog):
    radar = BallSearchRadar(_raw_dump(), verdicts=[_REPLACED], after=_line_result())
    monitor = _started(tmp_path, radar, result_wait_s=1.0)
    with caplog.at_level(logging.INFO):
        capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture is not None and capture.valid
    assert capture.onboard_result is radar.after, "the line's result, not the live tracker's"
    assert capture.outward is _REPLACED
    assert len(radar.result_read_times) == 2
    # The second read is after the verdict and still before the readback rearms the ring.
    assert radar.outward_times[0] < radar.result_read_times[1] < radar.read_started_at
    assert any("after the ball search" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    "verdict",
    [
        _READY,
        OutwardVerdict(ready=True, no_ball=False, score_db=6.0, shot_id=3, line_why="live"),
        OutwardVerdict(ready=False, why="iq8"),
    ],
)
def test_the_result_is_read_once_when_nothing_was_replaced(tmp_path, verdict):
    radar = BallSearchRadar(_raw_dump(), verdicts=[verdict], after=_line_result())
    monitor = _started(tmp_path, radar, result_wait_s=1.0)
    capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture.onboard_result is radar.before
    assert len(radar.result_read_times) == 1


@pytest.mark.parametrize("after", [None, RuntimeError("serial timeout")])
def test_a_second_read_that_fails_keeps_the_first_result(tmp_path, caplog, after):
    """Never worse than before the search: the capture and the first result stay."""
    radar = BallSearchRadar(_raw_dump(), verdicts=[_REPLACED], after=after)
    monitor = _started(tmp_path, radar, result_wait_s=1.0)
    with caplog.at_level(logging.WARNING):
        capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture is not None and capture.valid
    assert capture.onboard_result is radar.before
    assert any("after the ball search" in r.getMessage() for r in caplog.records)


def test_the_veto_judges_the_result_after_the_ball_search(tmp_path):
    """The live tracker saw no ball flight, the search found the ball: no veto."""
    radar = BallSearchRadar(
        _raw_dump(), verdicts=[_REPLACED], after=_ResultPacket(ball_flight=True)
    )
    radar.result = radar.before = _ResultPacket(ball_flight=False)
    monitor = _vetoing(tmp_path, radar, result_wait_s=1.0)
    capture = _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert capture is not None and capture.valid and not capture.vetoed
    assert capture.onboard_result is radar.after


# --- the near-miss log after every capture (#492) -----------------------------------
#
# Without a sound detector the OPS243 is frozen only by the IWR's own fire, so
# a shot the IWR missed never reaches the kiosk and nothing asked the board
# about it. The monitor reads the log after every capture and when it stops,
# and tells its observers of the swings recorded since the read before.


def _near_miss_report(count: int, ages: list[float], *, going_on: bool = False):
    """A ``triggerLog nearmiss`` reply as a report: ``count`` swings recorded
    since boot, the held ones newest first at these armed-time ages."""
    lines = [f"nearmiss n={count} held={len(ages)}"]
    opens = [going_on] + [False] * (len(ages) - 1) if ages else []
    for index, (age, is_open) in enumerate(zip(ages, opens)):
        lines += [
            f"nearmiss i={index} open={int(is_open)} agems={age:g} rule=range",
            f"nearrange i={index} why=few_points fit=ok points=3 bin=39.67 snr=5.20 need=2.00 "
            "mps=31.20 offsetms=0.00",
            f"nearleave i={index} why=none points=0 hits=0 bin=0.00 snr=0.00 need=0.00 mps=0.00",
        ]
    return parse_near_miss_reply("\n".join(lines) + "\nDone\n")


class NearMissRadar(SelfTriggerRadar):
    """Answers ``triggerLog nearmiss`` from a queue; the last answer repeats."""

    def __init__(self, raw: bytes, reports: list):
        super().__init__(raw)
        self.reports = list(reports)
        self.near_miss_reads = 0

    def near_misses(self):
        self.near_miss_reads += 1
        report = self.reports.pop(0) if len(self.reports) > 1 else self.reports[0]
        if isinstance(report, Exception):
            raise report
        return report


def _near_miss_monitor(tmp_path, radar, told):
    return _self_trigger_monitor(
        tmp_path,
        radar,
        near_miss_observers=[lambda records, recorded, seq: told.append((records, recorded, seq))],
    )


def test_swings_without_a_fire_are_reported_with_the_next_capture(tmp_path):
    """What the board held at start is from before the session; the swing it
    records after that is told with the capture that follows it."""
    radar = NearMissRadar(
        _raw_dump(),
        [_near_miss_report(3, [9000.0, 20000.0]), _near_miss_report(4, [850.0, 9900.0, 20900.0])],
    )
    told = []
    monitor = _near_miss_monitor(tmp_path, radar, told)
    monitor.start(armed=False)
    monitor.arm()
    assert radar.near_miss_reads == 1 and told == []

    capture = _self_triggered_capture(monitor, radar)

    assert capture is not None and capture.valid
    assert _wait_until(lambda: len(told) == 1)
    records, recorded, sequence = told[0]
    assert [record.age_ms for record in records] == [850.0]
    assert (recorded, sequence) == (4, capture.sequence)
    monitor.stop()


def test_a_capture_with_no_swing_missed_before_it_tells_nothing(tmp_path):
    radar = NearMissRadar(_raw_dump(), [_near_miss_report(3, [9000.0])])
    told = []
    monitor = _near_miss_monitor(tmp_path, radar, told)
    monitor.start(armed=False)
    monitor.arm()

    _self_triggered_capture(monitor, radar)

    assert _wait_until(lambda: radar.near_miss_reads >= 2)
    monitor.stop()
    assert told == []


def test_the_swing_still_going_on_waits_for_the_next_read(tmp_path):
    radar = NearMissRadar(
        _raw_dump(),
        [_near_miss_report(0, []), _near_miss_report(0, [12.0], going_on=True)],
    )
    told = []
    monitor = _near_miss_monitor(tmp_path, radar, told)
    monitor.start(armed=False)
    monitor.arm()

    _self_triggered_capture(monitor, radar)

    assert _wait_until(lambda: radar.near_miss_reads >= 2)
    monitor.stop()
    assert told == []


def test_the_swings_since_the_last_capture_are_reported_at_stop(tmp_path):
    radar = NearMissRadar(
        _raw_dump(), [_near_miss_report(1, [5000.0]), _near_miss_report(2, [300.0, 5600.0])]
    )
    told = []
    monitor = _near_miss_monitor(tmp_path, radar, told)
    monitor.start(armed=False)
    monitor.arm()

    monitor.stop()

    ((records, recorded, sequence),) = told
    assert [record.age_ms for record in records] == [300.0]
    assert (recorded, sequence) == (2, None)
    assert radar.shutdown_events[0] == "sensorStop" or radar.closed


def test_the_board_is_not_asked_without_an_observer(tmp_path):
    radar = NearMissRadar(_raw_dump(), [_near_miss_report(1, [5000.0])])
    monitor = _self_trigger_monitor(tmp_path, radar)
    monitor.start(armed=False)
    monitor.arm()

    _self_triggered_capture(monitor, radar)
    monitor.stop()

    assert radar.near_miss_reads == 0


def test_an_image_without_the_log_is_asked_once(tmp_path, caplog):
    radar = NearMissRadar(_raw_dump(), [UnsupportedCommand("no triggerLog nearmiss")])
    told = []
    monitor = _near_miss_monitor(tmp_path, radar, told)

    with caplog.at_level(logging.INFO, logger="openflight.iwr6843.monitor"):
        monitor.start(armed=False)
        monitor.arm()
        capture = _self_triggered_capture(monitor, radar)
        monitor.stop()

    assert capture is not None and capture.valid
    assert radar.near_miss_reads == 1 and told == []
    assert not monitor.near_miss_supported
    assert any("no triggerLog nearmiss" in r.getMessage() for r in caplog.records)


def test_a_near_miss_read_that_fails_never_costs_the_capture(tmp_path, caplog):
    radar = NearMissRadar(
        _raw_dump(), [_near_miss_report(0, []), TimeoutError("no reply"), TimeoutError("no reply")]
    )
    told = []
    monitor = _near_miss_monitor(tmp_path, radar, told)
    monitor.start(armed=False)
    monitor.arm()

    with caplog.at_level(logging.WARNING, logger="openflight.iwr6843.monitor"):
        capture = _self_triggered_capture(monitor, radar)
        assert _wait_until(lambda: radar.near_miss_reads >= 2)
        monitor.stop()

    assert capture is not None and capture.valid
    assert told == []
    assert any("Near-miss read failed" in r.getMessage() for r in caplog.records)


def test_a_read_for_a_shot_without_a_capture_is_not_reported_again(tmp_path):
    """The shot's own read (IWR6843Runtime.read_near_misses) wrote every swing
    held: the read after the next capture starts from there."""
    radar = NearMissRadar(
        _raw_dump(), [_near_miss_report(0, []), _near_miss_report(2, [400.0, 3000.0])]
    )
    told = []
    monitor = _near_miss_monitor(tmp_path, radar, told)
    monitor.start(armed=False)
    monitor.arm()
    monitor.mark_near_misses_seen(2)

    _self_triggered_capture(monitor, radar)

    assert _wait_until(lambda: radar.near_miss_reads >= 2)
    monitor.stop()
    assert told == []
